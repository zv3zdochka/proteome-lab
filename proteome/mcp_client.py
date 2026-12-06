"""Настоящие MCP-транспорты и наблюдение сообщений на границе клиента."""
import asyncio
import json
import os
import sys
import time
import ssl
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import truststore
from jsonschema import Draft202012Validator
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.message import SessionMessage
from proteome.safety import clean

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {"proteome", "stdio", "sse", "pubmed"}
SSE_ENDPOINTS = {
    "sse": ("CLINICAL_SSE_URL", "http://127.0.0.1:8000/sse"),
    "proteome": ("PROTEOME_SSE_URL", "http://127.0.0.1:8001/sse"),
}
PUBMED_TOOLS = {"pubmed_search_articles", "pubmed_fetch_articles"}


class MCPCallError(ValueError):
    def __init__(self,message,packets):
        super().__init__(message)
        self.details=clean({'error':message,'packets':packets})


def strict_schema(schema):
    schema = json.loads(json.dumps(schema))
    def visit(value):
        if isinstance(value, dict):
            if value.get("type") == "object":
                value["additionalProperties"] = False
            for child in list(value.values()):
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(schema)
    return schema


class ObservedRead:
    def __init__(self, stream, packets):
        self.stream, self.packets = stream, packets
    async def __aenter__(self):
        await self.stream.__aenter__()
        return self
    async def __aexit__(self, *args):
        return await self.stream.__aexit__(*args)
    async def __aiter__(self):
        async for message in self.stream:
            if isinstance(message, SessionMessage):
                self.packets.append({"direction": "in", "message": message.message.model_dump(mode="json", by_alias=True, exclude_unset=True)})
            yield message


class ObservedWrite:
    def __init__(self, stream, packets):
        self.stream, self.packets = stream, packets
    async def __aenter__(self):
        await self.stream.__aenter__()
        return self
    async def __aexit__(self, *args):
        return await self.stream.__aexit__(*args)
    async def send(self, message):
        self.packets.append({"direction": "out", "message": message.message.model_dump(mode="json", by_alias=True, exclude_unset=True)})
        await self.stream.send(message)


class MCPRouter:
    def __init__(self):
        self.catalog = {}
        self.cache = {}

    @asynccontextmanager
    async def transport(self, source):
        if source not in SOURCES:
            raise ValueError("Неизвестный MCP-источник")
        if source == "stdio":
            async with stdio_client(StdioServerParameters(command=sys.executable, args=["-m", "proteome.clinical_server"], cwd=ROOT, env=dict(os.environ))) as streams:
                yield streams
        elif source in SSE_ENDPOINTS:
            env_var, default_url = SSE_ENDPOINTS[source]
            async with sse_client(os.getenv(env_var, default_url), timeout=2, sse_read_timeout=7) as streams:
                yield streams
        else:
            async with httpx2.AsyncClient(timeout=httpx2.Timeout(10, connect=5), verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)) as http:
                async with streamable_http_client(os.getenv("PUBMED_MCP_URL", "https://pubmed.caseyjhand.com/mcp"), http_client=http) as streams:
                    yield streams

    async def execute(self, source, operation):
        if source not in SOURCES:
            raise ValueError("Неизвестный MCP-источник")
        packets = []
        async with asyncio.timeout(12 if source == "pubmed" else 8):
            for attempt in range(3 if source in SSE_ENDPOINTS else 1):
                connected = False
                try:
                    @asynccontextmanager
                    async def observed():
                        async with self.transport(source) as streams:
                            yield ObservedRead(streams[0], packets), ObservedWrite(streams[1], packets)
                    async with Client(observed(), mode="legacy", cache=None) as client:
                            connected = True
                            return await operation(client), packets
                except Exception:
                    if connected or source not in SSE_ENDPOINTS or attempt == 2:
                        raise
                    await asyncio.sleep(.25 * 2**attempt)

    async def discover(self, source):
        if source not in SOURCES:
            raise ValueError("Неизвестный MCP-источник")
        if source in self.catalog:
            return self.catalog[source]
        result, _ = await self.execute(source, lambda client: client.list_tools())
        tools = []
        for tool in result.tools:
            if source == "pubmed" and tool.name not in PUBMED_TOOLS:
                continue
            tools.append({"name": tool.name, "title": tool.title or tool.name, "description": tool.description or "", "inputSchema": strict_schema(tool.input_schema)})
        tools=clean(tools)
        self.catalog[source] = tools
        return tools

    async def call(self, source, name, arguments):
        tools = await self.discover(source)
        tool = next((t for t in tools if t["name"] == name), None)
        if tool is None:
            raise ValueError("Неизвестный MCP-инструмент")
        # Нормализуем только явно введённые числа, измерения не добавляем.
        args = dict(arguments)
        for key, spec in tool["inputSchema"].get("properties", {}).items():
            if isinstance(args.get(key), str) and spec.get("type") in {"number", "integer"}:
                value = args[key].strip().replace(",", ".")
                args[key] = int(value) if spec["type"] == "integer" else float(value)
        error = next(Draft202012Validator(tool["inputSchema"]).iter_errors(args), None)
        if error:
            raise ValueError("Параметры не соответствуют схеме: " + str(error.validator))
        key = (source, name, json.dumps(args, sort_keys=True))
        if source == "pubmed" and key in self.cache and self.cache[key][0] > time.monotonic():
            return {"result": self.cache[key][1], "packets": [], "cached": True}
        result, packets = await self.execute(source, lambda client: client.call_tool(name, args))
        if result.is_error:
            message=' '.join(c.text for c in result.content if getattr(c,'type',None)=='text')[:1500]
            raise MCPCallError(message or 'MCP отклонил параметры',packets)
        body = result.structured_content
        if body is None:
            texts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
            try:
                body = json.loads("\n".join(texts))
            except json.JSONDecodeError:
                body = {"text": "\n".join(texts)}
        if source == "pubmed":
            body=clean(body)
            packets=clean(packets)
            self.cache[key] = (time.monotonic() + 600, body)
        return clean({"result": body, "packets": packets, "cached": False})
