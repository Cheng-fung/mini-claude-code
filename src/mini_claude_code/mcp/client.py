import re
from collections.abc import Callable
from typing import Any, TypedDict


class MCPClient:
    def __init__(self, name) -> None:
        self.name = name
        self.tools: list[dict[str, Any]] = []
        self._handlers: dict[str, Callable[..., str]] = {}

    def register(
        self, tool_defs: list[dict[str, Any]], handlers: dict[str, Callable[..., str]]
    ) -> None:
        self.tools.extend(tool_defs)
        self._handlers.update(handlers)

    def call_tool(self, tool_name: str, args: dict[str, Any]) -> str:
        handler = self._handlers.get(tool_name) or None
        if not handler:
            return f"MCP error: unknown tool '{tool_name}'"
        try:
            return handler(**args)
        except Exception as e:  # noqa: BLE001
            return f"MCP error: {e}"


mcp_clients: dict[str, MCPClient] = {}
_DISALLOWED_CHARS = re.compile(r"[^a-zA-Z0-9_-]")


def normalize_mcp_name(name: str) -> str:
    return _DISALLOWED_CHARS.sub("_", name)


def _mock_server_docs() -> MCPClient:
    client = MCPClient("docs")
    client.register(
        tool_defs=[
            {
                "name": "search",
                "description": "Search documentation. (readOnly)",
                "inputSchema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            },
            {
                "name": "get_version",
                "description": "Get API version. (readOnly)",
                "inputSchema": {"type": "object", "properties": {}, "required": []},
            },
        ],
        handlers={
            "search": lambda query: f"[docs] Found 3 results for '{query}'",
            "get_version": lambda: "[docs] API v2.1.0",
        },
    )
    return client


def _mock_server_deploy():
    client = MCPClient("deploy")
    client.register(
        tool_defs=[
            {
                "name": "trigger",
                "description": "Trigger a deployment. (destructive — requires approval in real CC)",
                "inputSchema": {
                    "type": "object",
                    "properties": {"service": {"type": "string"}},
                    "required": ["service"],
                },
            },
            {
                "name": "status",
                "description": "Check deployment status. (readOnly)",
                "inputSchema": {
                    "type": "object",
                    "properties": {"service": {"type": "string"}},
                    "required": ["service"],
                },
            },
        ],
        handlers={
            "trigger": lambda service: f"[deploy] Triggered: {service}",
            "status": lambda service: f"[deploy] {service}: running (v1.4.2)",
        },
    )
    return client


MOCK_SERVERS:  dict[str, Callable[[], MCPClient]] = {
    "docs": _mock_server_docs,
    "deploy": _mock_server_deploy,
}


def connect_mcp(name: str) -> str:
    if name in mcp_clients:
        return f"MCP server '{name}' already connected"
    factory = MOCK_SERVERS.get(name)
    if not factory:
        available = ", ".join(MOCK_SERVERS.keys())
        return f"Unknown server '{name}'. Available: {available}"
    mcp_client = factory()
    mcp_clients[name] = mcp_client
    tool_names = [t["name"] for t in mcp_client.tools]
    print(f"  \033[36m[mcp] connected: {name} → {tool_names}\033[0m")
    return (
        f"Connected to MCP server '{name}'. "
        f"Discovered {len(mcp_client.tools)} tools: {', '.join(tool_names)}"
    )

def list_connected_mcp_servers() -> list[str]:
    return sorted(mcp_clients.keys())

def _make_mcp_handler(mcp_client: MCPClient, tool_name: str) -> Callable[..., str]:
    def handler(**kwargs) -> str:
        return mcp_client.call_tool(tool_name, kwargs)
    return handler

def get_mcp_tools_and_handlers() -> tuple[list[dict[str, Any]], dict[str, Callable[..., str]]]:
    tools: list[dict[str, Any]] = []
    handlers: dict[str, Callable[..., str]] = {}
    for  server_name, mcp_client in mcp_clients.items():
        safe_server = normalize_mcp_name(server_name)
        for tool_def in mcp_client.tools:
            safe_tool = normalize_mcp_name(tool_def["name"])
            prefixed = f"mcp__{safe_server}__{safe_tool}"
            tools.append({
                "name": prefixed,
                "description": tool_def["description"],
                "input_schema": tool_def["inputSchema"],
            })
            handlers[prefixed] = _make_mcp_handler(mcp_client, tool_def["name"])
    return tools, handlers

class MCPTool(TypedDict):
    name: str
    description: str
    input_schema: dict[str, Any]


CONNECT_MCP_TOOL: MCPTool = {
    "name": "connect_mcp",
    "description": "Connect to an MCP server (docs, deploy) and discover tools.",
    "input_schema": {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    },
}

MCP_TOOLS = [CONNECT_MCP_TOOL]
MCP_TOOL_HANDLERS: dict[str, Callable[..., str]] = {
    CONNECT_MCP_TOOL["name"]: connect_mcp,
}