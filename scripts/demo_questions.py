"""Семь контрольных вопросов с реальной моделью и локальным RAG."""
import asyncio
import json
import os
import time
from pathlib import Path
from dotenv import load_dotenv
from qdrant_client import QdrantClient
from proteome.engine import Engine
from proteome.rag import RAG
from scripts.verification_mcp import verification_mcp

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = [
    ("Какую функцию выполняет белок SOD1 у человека?", None, "COMPLETED"),
    ("Где локализуется белок SOD1 согласно GO-аннотациям?", None, "COMPLETED"),
    ("А в каких биологических процессах он участвует?", "P00441", "COMPLETED"),
    ("Покажи GO-коды и статистику аннотаций белка SOD1", None, "COMPLETED"),
    ("Какое правило представления доказательств GO-аннотаций действует в текущей редакции справочника?", None, "COMPLETED"),
    ("Какую функцию выполняет белок BRAF у человека?", None, "COMPLETED"),
    ("Какую функцию выполняет белок FICTGENE999 у человека?", None, "STOPPED"),
]


async def main():
    load_dotenv(ROOT / ".env")
    data = Path(os.getenv("DATA_DIR", ROOT / "runtime"))
    client = None if os.getenv("QDRANT_URL") else QdrantClient(":memory:")
    run_data = data / "verification" / str(int(time.time()))
    rag = RAG(run_data, client=client)
    rag.build_index()
    async with verification_mcp(run_data):
        await run_questions(data, run_data, rag)


async def run_questions(data, run_data, rag):
    engine = Engine(run_data, rag)
    report = []
    for question, previous, expected in QUESTIONS:
        start = time.monotonic()
        result = await engine.run(question, previous_accession=previous, top_k=8)
        state = result["state"]
        passed = state["status"] == expected
        if expected == "STOPPED":
            passed = passed and state["stop_reason"] == "NO_EVIDENCE" and not result["answer"]
        if "текущей редакции" in question:
            candidates = result["search"].get("candidates", [])
            passed = passed and any(c["status"] == "deprecated" for c in candidates) and "evidence-policy-v1]" not in result["answer"]
        if "BRAF" in question:
            trace = (run_data / "traces" / (state["run_id"] + ".jsonl")).read_text()
            passed = passed and '"tool": "source.uniprot"' in trace and '"tool": "source.admit"' in trace
        row = {"question":question,"expected":expected,"passed":passed,"status":state["status"],"stop_reason":state["stop_reason"],"seconds":round(time.monotonic()-start,2),"answer":result["answer"],"run_id":state["run_id"],"tools":[c["name"] for c in result["tool_results"]],"candidates":[{"id":c["chunk_id"],"status":c["status"],"score":round(c["score"],4)} for c in result["search"].get("candidates",[])]}
        report.append(row)
        print(question, "PASS" if passed else "FAIL", state["stop_reason"], flush=True)
    (data / "questions-report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
    count = sum(r["passed"] for r in report)
    print("Passed", count, "/", len(report))
    if count != len(report):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
