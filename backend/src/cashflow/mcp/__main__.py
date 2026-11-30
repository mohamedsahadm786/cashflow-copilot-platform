"""`python -m cashflow.mcp` (`make mcp`): the MCP server on MCP_HOST:MCP_PORT (127.0.0.1:8001).

Bound to localhost by default (the Streamable HTTP spec: a local server SHOULD bind only to
localhost). Ctrl+C stops it.
"""

from __future__ import annotations

import uvicorn

from cashflow.config import load_settings
from cashflow.mcp.app import create_mcp_app


def main() -> None:
    settings = load_settings()
    app = create_mcp_app(settings)
    uvicorn.run(app, host=settings.mcp_host, port=settings.mcp_port, access_log=False)


if __name__ == "__main__":
    main()
