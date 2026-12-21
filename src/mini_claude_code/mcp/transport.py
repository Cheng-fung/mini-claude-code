"""
职责：纯标准库实现的真实 MCP JSON-RPC 2.0 传输层（零额外依赖）。

提供两种标准传输实现：
- StdioTransport：拉起本地 MCP 子进程；Windows 下先用 shutil.which 解析 .CMD/.EXE，
  用独立守护线程排空 stderr（防管道死锁）并按 JSON-RPC id 分发 stdout 响应（支持超时与崩溃秒唤醒）
- HttpTransport：实现 MCP Streamable HTTP，支持 Mcp-Session-Id 会话保持与 JSON / SSE 实时流解析
"""

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import urllib.request
import urllib.error
from abc import ABC, abstractmethod
from collections import deque
from typing import Any

_ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)}")


def expand_env(value: str) -> str:
    return _ENV_VAR_PATTERN.sub(lambda m: os.environ.get(m.group(1), ""), value)


class MCPTransport(ABC):
    @abstractmethod
    def send_request(
            self,
            method: str,
            params: dict[str, Any] | None = None,
            timeout: float | None = None,
    ) -> dict[str, Any]: ...

    @abstractmethod
    def send_notification(self, method: str, params: dict[str, Any] | None = None): ...

    @abstractmethod
    def close(self): ...


class StdioTransport(MCPTransport):
    def __init__(
            self,
            command: str,
            args: list[str] | None = None,
            env: dict[str, str] | None = None,
            cwd: str | None = None,
            default_timeout: float = 30.0,
    ) -> None:
        # Windows 下 npx/uvx 实为 .CMD 脚本，Popen(shell=False) 必须先经 shutil.which 解析完整路径
        resolved = shutil.which(command)
        if not resolved:
            raise FileNotFoundError(f"MCP command not found: {command}")

        merged_env = os.environ.copy()
        if env:
            for k, v in env.items():
                merged_env[k] = expand_env(str(v))

        self._default_timeout = default_timeout
        self._next_id = 0
        self._id_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._stderr_tail: deque[str] = deque(maxlen=20)
        self._closed = False

        self._proc = subprocess.Popen(
            [resolved, *(args or [])],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=merged_env,
            cwd=cwd,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=0,
        )

        threading.Thread(target=self._drain_stderr, daemon=True).start()
        threading.Thread(target=self._read_stdout, daemon=True).start()

    def _drain_stderr(self) -> None:
        if self._proc.stderr is None:
            return
        try:
            for line in self._proc.stderr:
                stripped = line.strip()
                if stripped:
                    self._stderr_tail.append(stripped)
        except Exception:  # noqa: BLE001
            ...

    def _format_exit_error(self, prefix: str) -> str:
        code = self._proc.poll()
        code_part = f" (exit code {code})" if code is not None else ""
        tail = " | ".join(list(self._stderr_tail)[-5:])
        stderr_part = f" | stderr: {tail}" if tail else ""
        return f"{prefix}{code_part}{stderr_part}"

    def _write_message(self, payload: dict[str, Any]) -> None:
        if self._closed or self._proc.poll() is not None or self._proc.stdin is None:
            raise RuntimeError(self._format_exit_error("MCP server process is not running"))
        data = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._write_lock:
            self._proc.stdin.write(data)
            self._proc.stdin.flush()

    def _handle_server_request(self, msg: dict[str, Any]) -> None:
        req_id = msg["id"]
        method = msg["method"]
        if method == "ping":
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "result": {}}
        else:
            reply: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
            }

        try:
            self._write_message(reply)
        except Exception:  # noqa: BLE001
            ...

    def _read_stdout(self) -> None:
        try:
            if self._proc.stdout is None:
                return
            for line in self._proc.stdout:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    msg = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "method" in msg and "id" in msg:
                    self._handle_server_request(msg)
                elif "id" in msg:
                    with self._pending_lock:
                        resp_q = self._pending.get(msg["id"])
                    if resp_q is not None:
                        resp_q.put(msg)
        finally:
            prefix = (
                "MCP transport closed" if self._closed else "MCP server closed stdout unexpectedly"
            )
            err_msg = self._format_exit_error(prefix)
            with self._pending_lock:
                for resp_q in self._pending.values():
                    try:
                        resp_q.put_nowait(
                            {
                                "error": {
                                    "code": -32000,
                                    "message": err_msg,
                                }
                            }
                        )
                    except queue.Full:
                        pass

    def send_request(
            self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None
    ) -> dict[str, Any]:
        with self._id_lock:
            self._next_id += 1
            req_id = self._next_id

        # 必须在写 stdin 前先注册等待队列，避免高速本地服务抢先回包导致竞态丢消息
        resp_q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._pending_lock:
            self._pending[req_id] = resp_q

        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}

        if params is not None:
            payload["params"] = params

        wait_sec = timeout if timeout is not None else self._default_timeout
        try:
            self._write_message(payload)
            msg = resp_q.get(timeout=wait_sec)
        except queue.Empty as e:
            raise TimeoutError(
                self._format_exit_error(f"MCP request '{method}' timed out after {wait_sec}s")
            ) from e
        finally:
            with self._pending_lock:
                self._pending.pop(req_id, None)
        if "error" in msg:
            err = msg["error"]
            raise RuntimeError(f"MCP JSON-RPC error ({err.get('code')}): {err.get('message')}")
        return msg.get("result", {})

    def send_notification(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._write_message(payload)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        # 按 MCP stdio 规范先关闭 stdin 发送 EOF 让子进程优雅退出，超时后再逐步升级 terminate / kill
        try:
            if self._proc.stdin and not self._proc.stdin.closed:
                self._proc.stdin.close()
        except Exception:
            pass
        if self._proc.poll() is None:
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._proc.kill()


class HttpTransport(MCPTransport):
    def __init__(
            self,
            url: str,
            headers: dict[str, str] | None = None,
            default_timeout: float = 30.0,
    ) -> None:
        self._url = expand_env(url)
        self._custom_headers = {
            k: expand_env(str(v))
            for k, v in (headers or {}).items()
        }
        self._default_timeout = default_timeout
        self._session_id: str | None = None
        self._next_id: int = 0
        self._id_lock = threading.Lock()
        self._session_lock = threading.Lock()

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._custom_headers,
        }
        with self._session_lock:
            if self._session_id:
                headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _save_session_id(self, resp: Any) -> None:
        session_id = resp.headers.get("Mcp-Session-Id")
        if session_id:
            with self._session_lock:
                self._session_id = session_id

    @staticmethod
    def _handle_sse_chunk(chunk: str, expected_id: int) -> dict[str, Any] | None:
        if not chunk:
            return None

        try:
            msg = json.loads(chunk)
        except json.JSONDecodeError:
            return None

        if not isinstance(msg, dict):
            return None

        method = msg.get("method")
        if method == "notifications/progress":
            p = msg.get("params", {})
            total = p.get("total")
            progress = p.get("progress")
            ratio = f"{progress}/{total}" if total is not None else str(progress)
            extra = f" {p['message']}" if p.get("message") else ""
            print(f"  \033[90m[mcp progress] {ratio}{extra}\033[0m")
        elif method == "notifications/message":
            p = msg.get("params", {})
            print(f"  \033[90m[mcp log] {p.get('data', '')}\033[0m")
        elif msg.get("id") == expected_id and "method" not in msg:
            return msg
        return None

    @classmethod
    def _read_sse_stream(cls, resp: Any, expected_id: int) -> dict[str, Any]:
        data_lines: list[str] = []
        # 边读 SSE 流边实时打印 progress/message 通知，直到匹配到对应 req_id 的最终 JSON-RPC 响应
        for raw_bytes in resp:
            line = raw_bytes.decode("utf-8", errors="replace").rstrip("\r\n")
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip(" "))
                continue
            if line or not data_lines:
                continue

            chunk = "\n".join(data_lines).strip()
            data_lines.clear()
            matched = cls._handle_sse_chunk(chunk, expected_id)
            if matched is not None:
                return matched

        if data_lines:
            matched = cls._handle_sse_chunk("\n".join(data_lines).strip(), expected_id)
            if matched is not None:
                return matched

        raise RuntimeError(f"MCP SSE stream ended without response for id={expected_id}")

    def send_request(
            self,
            method: str,
            params: dict[str, Any] | None = None,
            timeout: float | None = None,
    ) -> dict[str, Any]:
        with self._id_lock:
            self._next_id += 1
            req_id = self._next_id

        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            req_params = dict(params)
            if method == "tools/call":
                meta = dict(req_params.get("_meta") or {})
                meta.setdefault("progressToken", f"req-{req_id}")
                req_params["_meta"] = meta
            payload["params"] = req_params

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self._url,
            data=body,
            headers=self._build_headers(),
            method="POST",
        )
        wait_sec = timeout if timeout is not None else self._default_timeout

        try:
            with urllib.request.urlopen(req, timeout=wait_sec) as resp:
                self._save_session_id(resp)
                content_type = (resp.getheader("Content-Type") or "").lower()
                if "text/event-stream" in content_type:
                    msg = self._read_sse_stream(resp, req_id)
                else:
                    raw_body = resp.read().decode("utf-8", errors="replace")
                    msg = json.loads(raw_body) if raw_body.strip() else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"MCP HTTP {e.code}: {detail}") from e

        if "error" in msg:
            err = msg["error"]
            raise RuntimeError(f"MCP JSON-RPC error ({err.get('code')}): {err.get('message')}")

        return msg.get("result", {})

    def send_notification(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url=self._url,
            data=body,
            headers=self._build_headers(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._default_timeout) as resp:
                self._save_session_id(resp)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"MCP HTTP {e.code}: {detail}") from e

    def close(self) -> None:
        with self._session_lock:
            session_id = self._session_id
            self._session_id = None
        if not session_id:
            return
        req = urllib.request.Request(
            url=self._url,
            headers={**self._custom_headers, "Mcp-Session-Id": session_id},
            method="DELETE",
        )

        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                pass
        except Exception:
            pass


print(HttpTransport.__abstractmethods__)