"""
职责：MCP 协议客户端、.mcp.json 配置加载与动态工具封装。

负责执行标准 MCP 握手（initialize → notifications/initialized → 分页 tools/list）、
tools/call 结果格式化、按 mcp__{server}__{tool} 规则归一化命名并转为 Anthropic input_schema，
以及通过 atexit 兜底在进程退出时关闭所有 MCP 连接与子进程。
"""

import atexit
import json
import re
from collections.abc import Callable
from typing import Any, TypedDict

from mini_claude_code.config import MCP_CONFIG_PATH, WORKDIR, MCP_CONFIG_FILE_NAME
from mini_claude_code.mcp.transport import HttpTransport, MCPTransport, expand_env, StdioTransport

MCP_PROTOCOL_VERSION = "2025-03-26"


class MCPClient:
    def __init__(self, name: str, transport: MCPTransport) -> None:
        self.name = name
        self.transport = transport
        self.tools: list[dict[str, Any]] = []
        self.server_info: dict[str, Any] = {}

    def connect(self) -> None:
        """执行标准 MCP 三步握手并拉取服务端工具清单。"""
        init_result = self.transport.send_request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mini-claude-code", "version": "0.1.0"},
            },
        )
        self.server_info = init_result.get("serverInfo", {})
        self.transport.send_notification("notifications/initialized")
        self.refresh_tools()

    def refresh_tools(self) -> list[dict[str, Any]]:
        discovered: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            params = {"cursor": cursor} if cursor else {}
            res = self.transport.send_request("tools/list", params)
            discovered.extend(res.get("tools") or [])
            cursor = res.get("nextCursor")
            if not cursor:
                break
        self.tools = discovered
        return self.tools

    @staticmethod
    def _format_content(content: Any) -> str:
        if not isinstance(content, list):
            return str(content)
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                parts.append(str(item))
                continue
            item_type = item.get("type")
            if item_type == "text":
                parts.append(str(item.get("text", "")))
            elif item_type == "image":
                parts.append(f"[image: {item.get('mimeType', 'unknown')}]")
            elif item_type == "resource":
                res = item.get("resource", {})
                parts.append(str(res.get("text") or res.get("uri") or res))
            else:
                parts.append(json.dumps(item, ensure_ascii=False))
        return "\n".join(parts) if parts else "(empty MCP tool result)"

    def call_tool(self, tool_name: str, args: dict[str, Any]) -> str:
        try:
            res: dict[str, Any] = self.transport.send_request(
                "tools/call", {"name": tool_name, "arguments": args}
            )
        except Exception as e:  # noqa: BLE001
            return f"MCP error: {e}"

        text = self._format_content(res.get("content", []))
        if res.get("isError"):
            return f"MCP error: {text}"
        return text

    def close(self) -> None:
        self.transport.close()


mcp_clients: dict[str, MCPClient] = {}
_DISALLOWED_CHARS = re.compile(r"[^a-zA-Z0-9_-]")


def normalize_mcp_name(name: str) -> str:
    return _DISALLOWED_CHARS.sub("_", name)


def load_mcp_config() -> dict[str, dict[str, Any]]:
    if not MCP_CONFIG_PATH.exists():
        return {}

    try:
        raw = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
        servers = raw.get("mcpServers", {})
        return servers if isinstance(servers, dict) else {}
    except Exception as e:  # noqa: BLE001
        print(f"  \033[31m[mcp] failed to load {MCP_CONFIG_PATH.name}: {e}\033[0m")
        return {}


def list_configured_mcp_servers() -> list[str]:
    return sorted(load_mcp_config().keys())


def list_connected_mcp_servers() -> list[str]:
    return sorted(mcp_clients.keys())


def _build_transport(cfg: dict[str, Any]) -> MCPTransport:
    timeout = float(cfg.get("timeout", 30.0))
    transport_type = str(cfg.get("transport_type", "")).lower()

    if transport_type in ("http", "streamable-http") or "url" in cfg:
        url = cfg.get("url")
        if not url:
            raise ValueError("HTTP MCP server config requires 'url'")
        return HttpTransport(url=str(url), headers=cfg.get("headers", {}), default_timeout=timeout)

    command = cfg.get("command")
    if not command:
        raise ValueError("Stdio MCP server config requires 'command'")
    args = [expand_env(str(a)) for a in cfg.get("args", [])]
    cwd = expand_env(str(cfg.get("cwd"))) if cfg.get("cwd") else str(WORKDIR)
    return StdioTransport(
        command=expand_env(str(command)),
        args=args,
        env=cfg.get("env"),
        cwd=cwd,
        default_timeout=timeout,
    )


def connect_mcp(name: str) -> str:
    if name in mcp_clients:
        return f"MCP server '{name}' already connected"
    servers = load_mcp_config()
    cfg = servers.get(name)
    if not cfg:
        if not servers:
            return f"No MCP servers configured. Create {MCP_CONFIG_PATH.name} first."
        available = ", ".join(sorted(servers.keys()))
        return f"Unknown MCP server '{name}'. Configured: {available}"
    try:
        transport = _build_transport(cfg)
    except Exception as e:  # noqa: BLE001
        return f"Failed to initialize MCP server '{name}': {e}"

    mcp_client = MCPClient(name, transport)
    try:
        mcp_client.connect()
    except Exception as e:  # noqa: BLE001
        mcp_client.close()
        return f"Failed to connect MCP server '{name}': {e}"

    mcp_clients[name] = mcp_client
    tool_names = [t["name"] for t in mcp_client.tools]
    print(f"  \033[36m[mcp] connected: {name} → {tool_names}\033[0m")
    return (
        f"Connected to MCP server '{name}'. "
        f"Discovered {len(mcp_client.tools)} tools: {', '.join(tool_names)}"
    )


def disconnect_mcp(name: str) -> str:
    mcp_client = mcp_clients.pop(name, None)
    if not mcp_client:
        return f"MCP server '{name}' is not connected"
    mcp_client.close()
    print(f"  \033[36m[mcp] disconnected: {name}\033[0m")
    return f"Disconnected MCP server '{name}'"


def close_all_mcp_clients() -> None:
    for name in list(mcp_clients.keys()):
        mcp_client = mcp_clients.pop(name, None)
        if mcp_client is not None:
            try:
                mcp_client.close()
            except Exception:  # noqa: BLE001
                ...


atexit.register(close_all_mcp_clients)


def _make_mcp_handler(mcp_client: MCPClient, tool_name: str) -> Callable[..., str]:
    def handler(**kwargs) -> str:
        return mcp_client.call_tool(tool_name, kwargs)

    return handler


def get_mcp_tools_and_handlers() -> tuple[list[dict[str, Any]], dict[str, Callable[..., str]]]:
    """将全部已连接 MCP 服务的工具转为 Anthropic 工具定义（input_schema）及闭包派发函数。"""
    tools: list[dict[str, Any]] = []
    handlers: dict[str, Callable[..., str]] = {}
    for server_name, mcp_client in mcp_clients.items():
        safe_server = normalize_mcp_name(server_name)
        for tool_def in mcp_client.tools:
            raw_name = tool_def["name"]
            safe_tool = normalize_mcp_name(raw_name)
            prefixed = f"mcp__{safe_server}__{safe_tool}"
            raw_schema = tool_def.get("inputSchema")
            schema = (
                raw_schema
                if isinstance(raw_schema, dict) and raw_schema.get("type") == "object"
                else {"type": "object", "properties": {}}
            )
            tools.append(
                {
                    "name": prefixed,
                    "description": tool_def.get("description")
                                   or f"MCP tool '{raw_name}' from server '{server_name}'",
                    "input_schema": schema,
                }
            )
            handlers[prefixed] = _make_mcp_handler(mcp_client, raw_name)
    return tools, handlers


class MCPTool(TypedDict):
    name: str
    description: str
    input_schema: dict[str, Any]


CONNECT_MCP_TOOL: MCPTool = {
    "name": "connect_mcp",
    "description": f"Connect to a configured MCP server from {MCP_CONFIG_FILE_NAME} and discover its tools.",
    "input_schema": {
        "type": "object",
        "properties": {"name": {"type": "string", "description": f"Server name in {MCP_CONFIG_FILE_NAME}"}},
        "required": ["name"],
    },
}

DISCONNECT_MCP_TOOL: MCPTool = {
    "name": "disconnect_mcp",
    "description": "Disconnect a connected MCP server and remove its tools.",
    "input_schema": {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Connected server name"}},
        "required": ["name"],
    },
}

MCP_TOOLS = [CONNECT_MCP_TOOL, DISCONNECT_MCP_TOOL]
MCP_TOOL_HANDLERS: dict[str, Callable[..., str]] = {
    CONNECT_MCP_TOOL["name"]: connect_mcp,
    DISCONNECT_MCP_TOOL["name"]: disconnect_mcp,
}
