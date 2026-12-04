"""Короткий управляемый workflow. Все предметные действия — через harness."""
import hashlib
import json
import os
import re
from pathlib import Path
import time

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
        return sorted([clean(json.loads(p.read_text())) for p in paths], key=lambda s:(s["retrieved_at"],s["snapshot_id"]))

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
        h.register("rag.search", schema({"query": STR, "top_k": {"type": "integer", "minimum": 1, "maximum": 15}, "threshold": {"type": "number", "minimum": 0, "maximum": 1}, "accession": {"type": ["string", "null"]}, "source": {"type":["string","null"]}, "phase": STR}), lambda a: self.rag.search(**{k:v for k,v in a.items() if k!="phase"}), actor="retriever")
        h.register("rag.build_index", schema(), lambda a: self.rag.build_index(force=True, deadline=time.monotonic()+max(.01,120-h.state["active_seconds"])))
        h.register("source.uniprot", schema({"query": STR}), lambda a: uniprot(**a), actor="uniprot_agent", kind="tool")
        h.register("source.quickgo", schema({"accession": STR}), lambda a: quickgo(**a), actor="go_agent", kind="tool")
        h.register("source.admit", schema({"snapshot": STR}), lambda a: self.rag.admit(json.loads(a["snapshot"]), deadline=time.monotonic()+max(.01,120-h.state["active_seconds"])), actor="ingestion")
        h.register("skills.scan", schema(), lambda a: self.skills.scan())
        h.register("skills.catalog", schema(), lambda a: self.skills.catalog())
        h.register("skills.read_skill", schema({"name": STR}), lambda a: self.skills.read_skill(**a))
        h.register("skills.run_script", schema({"name": STR, "script": STR, "payload": STR}), lambda a: self.skills.run_script(a["name"], a["script"], json.loads(a["payload"])))
        h.register("mcp.discover", schema({"source": {"enum": ["proteome", "stdio", "sse", "pubmed"]}}), self.discover)
        def validate(a):
            try:
                return {"valid": True, "answer": check_draft(json.loads(a["draft"]), json.loads(a["evidence"]))}
            except SafetyError as error:
                return {"valid": False, "reason": str(error)}
        h.register("answer.validate", schema({"draft": STR, "evidence": STR}), validate, actor="answer_guard")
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
            await h.call("skills.scan", {})
            catalog=await h.call("skills.catalog", {})
            plan = await self.model(h, "coordinator", {"question": question, "previous_accession": previous_accession, "skill_catalog":catalog})
            if not isinstance(plan.get("query"), str) or not isinstance(plan.get("gene"), str) or not isinstance(plan.get("need_go"), bool):
                h.stop("MODEL_FORMAT_ERROR", "coordinator_agent")
            snapshots = self.snapshots()
            gene = plan["gene"].upper().strip()
            explicit = set(re.findall(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*\b", question)) - {"GO","MCP","DNA","RNA","JSON","RAG","API"}
            if len(explicit)>1:
                h.stop("AMBIGUOUS_PROTEIN", "coordinator_agent")
            if explicit:
                gene = next(iter(explicit))
            handbook = not explicit and bool(re.search(r"(?i)(правил|редакци|справочник)",question))
            snapshot = next((s for s in reversed(snapshots) if s["gene"].upper() == gene or s["accession"] == gene), None)
            if not gene and previous_accession and re.search(r"(?i)(его|него|этот|он)", question):
                snapshot = next((s for s in reversed(snapshots) if s["accession"] == previous_accession), None)
                if snapshot:
                    gene=snapshot["gene"]
            if not gene and not handbook:
                h.stop("AMBIGUOUS_PROTEIN", "coordinator_agent")
            search_args = {"query": question + " " + plan["query"], "top_k": top_k, "threshold": threshold, "accession": snapshot["accession"] if snapshot else None, "source":"Учебная редакция команды" if handbook else None, "phase":"initial"}
            search = await h.call("rag.search", search_args)
            result["search"] = search
            # Отсутствие нужного белка в снимках требует поиска даже при случайно
            # близком фрагменте о другом белке.
            if not search["accepted"] or (gene and snapshot is None):
                await h.call("skills.scan", {})
                await h.call("skills.catalog", {})
                protein_skill=await h.call("skills.read_skill", {"name": "build-protein-evidence"})
                up = await self.model(h, "uniprot", {"question": question, "gene": gene, "trusted_skill":protein_skill["instructions"]})
                entries = await h.call("source.uniprot", {"query": up.get("query", gene)})
                if len(entries) != 1:
                    h.stop("AMBIGUOUS_PROTEIN" if entries else "NO_EVIDENCE", "uniprot_agent")
                entry_genes={g.get("geneName",{}).get("value","").upper() for g in entries[0].get("genes",[])}
                if gene and gene not in entry_genes and gene != entries[0]["primaryAccession"]:
                    h.stop("SOURCE_IDENTITY_MISMATCH", "uniprot_agent")
                go_skill=await h.call("skills.read_skill", {"name": "inspect-go-evidence"})
                await self.model(h, "go", {"question": question, "accession": entries[0]["primaryAccession"],"trusted_skill":go_skill["instructions"]})
                annotations = await h.call("source.quickgo", {"accession": entries[0]["primaryAccession"]})
                snapshot = make_snapshot(entries[0], annotations)
                valid = await h.call("skills.run_script", {"name": "build-protein-evidence", "script": "validate_protein.py", "payload": json.dumps(snapshot)})
                if not valid["valid"]:
                    h.stop("INVALID_SOURCE", "ingestion")
                await h.call("source.admit", {"snapshot": json.dumps(snapshot)})
                search_args["accession"] = snapshot["accession"]
                search_args["phase"] = "after_admission"
                search = await h.call("rag.search", search_args)
                result["search"] = search
            evidence = search["accepted"]
            if snapshot:
                evidence = [c for c in evidence if c.get("snapshot_id")==snapshot["snapshot_id"]]
                result["search"]["accepted"] = evidence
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
                    go_skill=await h.call("skills.read_skill", {"name": "inspect-go-evidence"})
                    await self.model(h, "go", {"question": question, "accession": snapshot["accession"],"trusted_skill":go_skill["instructions"]})
                    checked_go = await h.call("skills.run_script", {"name": "inspect-go-evidence", "script": "validate_annotations.py", "payload": json.dumps({"annotations": snapshot["annotations"]})})
                    if not checked_go["valid"]:
                        h.stop("INVALID_SOURCE")
                    names.append("annotation_summary")
                for name in names:
                    call = await h.call("proteome." + name, args)
                    result["tool_results"].append({"name": name, **call})
                    # Инструментальный фрагмент создаёт только код из MCP-ответа.
                    cid = "tool-" + hashlib.sha256(json.dumps(call["result"], sort_keys=True).encode()).hexdigest()[:14]
                    is_go=name=="annotation_summary"
                    parents=[c["chunk_id"] for c in search["accepted"] if c.get("snapshot_id")==snapshot["snapshot_id"] and (not is_go or c.get("source_name")=="QuickGO")]
                    evidence = [*evidence, {"chunk_id": cid, "status": "current", "version": "snapshot-"+snapshot["snapshot_id"] if is_go else str(snapshot["source_version"]), "source_name": "MCP " + name, "source_url": snapshot["go_source_url"] if is_go else snapshot["source_url"], "snapshot_id": snapshot["snapshot_id"], "parent_chunk_ids": parents, "text": json.dumps(call["result"], ensure_ascii=False)}]
            result["evidence"] = evidence
            payload = {"question": question, "evidence": evidence}
            for attempt in range(2):
                draft = await self.model(h, "answer", payload)
                verified = await h.call("answer.validate", {"draft": json.dumps(draft), "evidence": json.dumps(evidence)})
                if verified["valid"]:
                    result["answer"] = verified["answer"]
                    break
                if attempt:
                    h.stop(verified["reason"], "answer_guard")
                payload = {**payload, "repair": "Предыдущий черновик отклонён: " + verified["reason"] + ". Убери все цифры и коды из прозы, замени обозначения белков словами. Используй точные ID только внутри citations. Не добавляй утверждения без доказательств.", "previous_draft": draft}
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
        return clean(result,max_chars=4_000_000)
