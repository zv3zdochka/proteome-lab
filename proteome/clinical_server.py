"""Run with python -m proteome.clinical_server [stdio|sse]."""

import argparse
import logging
import sys

import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from proteome.calculators import METHODS, SSE_TOOLS, STDIO_TOOLS


def make_server(network=False):
    server = MCPServer("Med MCP Lab SSE" if network else "Med MCP Lab stdio")
    functions = SSE_TOOLS if network else STDIO_TOOLS
    for function in functions:
        server.add_tool(function, title=METHODS[function.__name__][0])

    @server.tool()
    async def list_calculators() -> dict:
        """Описания, единицы, допустимые значения и источники методик."""
        tools = await server.list_tools()
        return {"calculators": [
            {
                "name": tool.name, "title": tool.title, "description": tool.description,
                "specialty": METHODS[tool.name][1], "source": METHODS[tool.name][2],
                "inputSchema": tool.input_schema,
            }
            for tool in tools if tool.name in METHODS
        ]}

    return server


async def health(_request):
    return PlainTextResponse("ok")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("transport", choices=("stdio", "sse"), nargs="?", default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

    if args.transport == "stdio":
        make_server().run()
        return

    app = make_server(network=True).sse_app(host=args.host)
    app.routes.append(Route("/health", health))
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
