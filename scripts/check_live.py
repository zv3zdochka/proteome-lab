"""Отдельная проверка внешних API и настоящего encoder; секреты не печатаются."""
import asyncio
import json
import os
import time
from pathlib import Path
from dotenv import load_dotenv
from qdrant_client import QdrantClient
from proteome.engine import Engine
from proteome.mcp_client import MCPRouter
from proteome.provider import RouterAI
from proteome.rag import RAG
from proteome.sources import uniprot, quickgo

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
DATA = Path(os.getenv("DATA_DIR", ROOT / "runtime"))


async def main():
    report = {"checks": [], "time": time.time()}
    async def check(name, fn):
        start = time.monotonic()
        try:
            value = fn()
            if hasattr(value, "__await__"):
                value = await value
            report["checks"].append({"name": name, "status": "passed", "seconds": round(time.monotonic()-start,2), "result": value})
        except Exception as e:
            report["checks"].append({"name": name, "status": "failed", "error_type": type(e).__name__})
        print(name, report["checks"][-1]["status"], flush=True)
    await check("UniProt live", lambda: {"matches": len(uniprot("SOD1"))})
    await check("QuickGO live", lambda: {"rows": len(quickgo("P00441")["annotations"])})
    router = MCPRouter()
    async def pubmed():
        tools = await router.discover("pubmed")
        response = await router.call("pubmed", "pubmed_search_articles", {"query": "SOD1 protein", "maxResults": 2})
        cached = await router.call("pubmed", "pubmed_search_articles", {"query": "SOD1 protein", "maxResults": 2})
        assert cached["cached"] and not cached["packets"]
        return {"tools": [t["name"] for t in tools], "result": response["result"], "cache_verified": True}
    await check("PubMed MCP live + cache", pubmed)
    if os.getenv("ROUTERAI_API_KEY"):
        await check("RouterAI structured plan", lambda: RouterAI().call("coordinator", {"question": "Функция белка SOD1", "previous_accession": None}))
        async def dialog():
            # Вне Docker — реальная embedded Qdrant, в Docker — сетевой сервис.
            client = None if os.getenv("QDRANT_URL") else QdrantClient(":memory:")
            rag = RAG(DATA / "live", client=client)
            rag.build_index()
            engine = Engine(DATA, rag)
            result = await engine.run("Расскажи о белке SOD1, его функции и GO-аннотациях")
            assert result["state"]["status"] == "COMPLETED", result["state"]["stop_reason"]
            assert len(result["tool_results"]) == 2
            return {"answer": result["answer"], "run_id": result["state"]["run_id"], "status": result["state"]["status"], "tools": [c["name"] for c in result["tool_results"]]}
        await check("Full RouterAI RAG MCP dialog", dialog)
    else:
        report["checks"].append({"name": "RouterAI", "status": "not_checked", "reason": "ROUTERAI_API_KEY missing"})
    out = DATA / "live-report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print("Report:", out)


if __name__ == "__main__":
    asyncio.run(main())
