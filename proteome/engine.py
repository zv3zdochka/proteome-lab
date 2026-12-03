"""Короткий управляемый workflow. Все предметные действия — через harness."""
import hashlib
import json
import os
import re
from pathlib import Path

from proteome.harness import Harness, Halt
from proteome.mcp_client import MCPRouter
from proteome.provider import RouterAI
from proteome.safety import guard_question, check_draft, SafetyError, clean
from proteome.skills import SkillCatalog
from proteome.sources import uniprot, quickgo, make_snapshot

ROOT = Path(__file__).resolve().parents[1]


def schema(properties=None, required=None):
    return {"type": "object", "properties": properties or {}, "required": required if required is not None else list(properties or {}), "additionalProperties": False}


STR = {"type": "string"}


class Engine:
    def __init__(self, data_dir, rag, provider=None, router=None):
        self.data_dir = Path(data_dir)
        self.rag = rag
        self.provider = provider or RouterAI()
        self.router = router or MCPRouter()
        self.skills = SkillCatalog()

    def snapshots(self):
        paths = list((ROOT / "data/snapshots").glob("*.json")) + list((self.data_dir / "snapshots").glob("*.json"))
        return clean([json.loads(p.read_text()) for p in paths])

    def harness(self, state=None):
        h = Harness(self.data_dir, state=state)
        h.register("guard", schema({"question": STR, "has_context": {"type": "boolean"}}), lambda a: {"reason": guard_question(**a)}, actor="scope_guard")
        for role in ("coordinator", "uniprot", "go", "answer"):
            async def invoke(a, role=role):
                return await self.provider.call(role, a["payload"])
            # payload — JSON-строка, чтобы не открывать произвольную объектную схему.
            async def decode_invoke(a, invoke=invoke):
                return await invoke({"payload": json.loads(a["payload"])})
            h.register("llm." + role, schema({"payload": STR}), decode_invoke, actor=role + "_agent", kind="llm")
        h.register("rag.search", schema({"query": STR, "top_k": {"type": "integer", "minimum": 1, "maximum": 15}, "threshold": {"type": "number", "minimum": 0, "maximum": 1}, "accession": {"type": ["string", "null"]}}), lambda a: self.rag.search(**a), actor="retriever")
        h.register("rag.build_index", schema(), lambda a: self.rag.build_index(force=True))
        h.register("source.uniprot", schema({"query": STR}), lambda a: uniprot(**a), actor="uniprot_agent", kind="tool")
        h.register("source.quickgo", schema({"accession": STR}), lambda a: quickgo(**a), actor="go_agent", kind="tool")
        h.register("source.admit", schema({"snapshot": STR}), lambda a: self.rag.admit(json.loads(a["snapshot"])), actor="ingestion")
        h.register("skills.scan", schema(), lambda a: self.skills.scan())
        h.register("skills.catalog", schema(), lambda a: self.skills.catalog())
        h.register("skills.read_skill", schema({"name": STR}), lambda a: self.skills.read_skill(**a))
        h.register("skills.run_script", schema({"name": STR, "script": STR, "payload": STR}), lambda a: self.skills.run_script(a["name"], a["script"], json.loads(a["payload"])))
        h.register("mcp.discover", schema({"source": {"enum": ["proteome", "stdio", "sse", "pubmed"]}}), self.discover)
        h.register("answer.validate", schema({"draft": STR, "evidence": STR}), lambda a: {"answer": check_draft(json.loads(a["draft"]), json.loads(a["evidence"]))}, actor="answer_guard")
        return h

    async def discover(self, args):
        return await self.router.discover(args["source"])

    async def register_tools(self, h, source):
        tools = await h.call("mcp.discover", {"source": source})
        for tool in tools:
            async def execute(args, name=tool["name"], source=source):
                return await self.router.call(source, name, args)
            h.register(source + "." + tool["name"], tool["inputSchema"], execute, actor=source + "_mcp", kind="tool")
        return tools

    async def model(self, h, role, payload):
        return await h.call("llm." + role, {"payload": json.dumps(payload, ensure_ascii=False)})

    async def run(self, question, previous_accession=None, top_k=5, threshold=.8, state=None):
        h = self.harness(state)
        result = {"answer": "", "search": {}, "tool_results": [], "evidence": [], "accession": previous_accession}
        try:
            checked = await h.call("guard", {"question": question, "has_context": bool(previous_accession)})
            if checked["reason"]:
                h.stop(checked["reason"], actor="scope_guard")
            plan = await self.model(h, "coordinator", {"question": question, "previous_accession": previous_accession})
            if not isinstance(plan.get("query"), str) or not isinstance(plan.get("gene"), str) or not isinstance(plan.get("need_go"), bool):
                h.stop("MODEL_FORMAT_ERROR", "coordinator_agent")
            snapshots = self.snapshots()
            gene = plan["gene"].upper().strip()
            snapshot = next((s for s in reversed(snapshots) if s["gene"].upper() == gene or s["accession"] == gene), None)
            if not gene and previous_accession and re.search(r"(?i)(его|него|этот|он)", question):
                snapshot = next((s for s in reversed(snapshots) if s["accession"] == previous_accession), None)
            search_args = {"query": question + " " + plan["query"], "top_k": top_k, "threshold": threshold, "accession": snapshot["accession"] if snapshot else None}
            search = await h.call("rag.search", search_args)
            result["search"] = search
            # Отсутствие нужного белка в снимках требует поиска даже при случайно
            # близком фрагменте о другом белке.
            if not search["accepted"] or (gene and snapshot is None):
                await h.call("skills.scan", {})
                await h.call("skills.catalog", {})
                await h.call("skills.read_skill", {"name": "build-protein-evidence"})
                up = await self.model(h, "uniprot", {"question": question, "gene": gene})
                entries = await h.call("source.uniprot", {"query": up.get("query", gene)})
                if len(entries) != 1:
                    h.stop("AMBIGUOUS_PROTEIN" if entries else "NO_EVIDENCE", "uniprot_agent")
                await self.model(h, "go", {"question": question, "accession": entries[0]["primaryAccession"]})
                annotations = await h.call("source.quickgo", {"accession": entries[0]["primaryAccession"]})
                snapshot = make_snapshot(entries[0], annotations)
                valid = await h.call("skills.run_script", {"name": "build-protein-evidence", "script": "validate_protein.py", "payload": json.dumps(snapshot)})
                if not valid["valid"]:
                    h.stop("INVALID_SOURCE", "ingestion")
                await h.call("source.admit", {"snapshot": json.dumps(snapshot)})
                search_args["accession"] = snapshot["accession"]
                search = await h.call("rag.search", search_args)
                result["search"] = search
            evidence = search["accepted"]
            if not evidence:
                h.stop("NO_EVIDENCE", "retriever")
            if snapshot:
                result["accession"] = snapshot["accession"]
                await h.call("skills.scan", {})
                await h.call("skills.catalog", {})
                await h.call("skills.read_skill", {"name": "build-protein-evidence"})
                valid = await h.call("skills.run_script", {"name": "build-protein-evidence", "script": "validate_protein.py", "payload": json.dumps(snapshot)})
                if not valid["valid"]:
                    h.stop("INVALID_SOURCE")
                await self.register_tools(h, "proteome")
                args = {"snapshot_id": snapshot["snapshot_id"], "accession": snapshot["accession"]}
                names = ["protein_lookup"]
                if plan["need_go"]:
                    await self.model(h, "go", {"question": question, "accession": snapshot["accession"]})
                    await h.call("skills.read_skill", {"name": "inspect-go-evidence"})
                    checked_go = await h.call("skills.run_script", {"name": "inspect-go-evidence", "script": "validate_annotations.py", "payload": json.dumps({"annotations": snapshot["annotations"]})})
                    if not checked_go["valid"]:
                        h.stop("INVALID_SOURCE")
                    names.append("annotation_summary")
                for name in names:
                    call = await h.call("proteome." + name, args)
                    result["tool_results"].append({"name": name, **call})
                    # Инструментальный фрагмент создаёт только код из MCP-ответа.
                    cid = "tool-" + hashlib.sha256(json.dumps(call["result"], sort_keys=True).encode()).hexdigest()[:14]
                    evidence = [*evidence, {"chunk_id": cid, "status": "current", "version": str(snapshot["source_version"]), "source_name": "MCP " + name, "source_url": snapshot["source_url"], "snapshot_id": snapshot["snapshot_id"], "parent_chunk_ids": [c["chunk_id"] for c in search["accepted"]], "text": json.dumps(call["result"], ensure_ascii=False)}]
            result["evidence"] = evidence
            draft = await self.model(h, "answer", {"question": question, "evidence": evidence})
            verified = await h.call("answer.validate", {"draft": json.dumps(draft), "evidence": json.dumps(evidence)})
            result["answer"] = verified["answer"]
            h.complete()
        except Halt:
            result["answer"] = ""
        except Exception:
            try:
                h.stop("INTERNAL_ERROR")
            except Halt:
                pass
        result["state"] = h.state
        if h.state["stop_reason"] == "NO_EVIDENCE":
            result["notice"] = "Нет в базе: недостаточно подтверждённых фрагментов для ответа."
        return clean(result)
