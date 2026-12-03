"""Предметный MCP, ровно два инструмента. stdout занят протоколом."""
import hashlib
import json
import logging
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field
from proteome.safety import clean

ROOT = Path(__file__).resolve().parents[1]
server = MCPServer("Proteome evidence")
SnapshotID = Annotated[str, Field(pattern=r"^[a-f0-9]{20}$")]
Accession = Annotated[str, Field(pattern=r"^[A-Z0-9]{6,10}$")]


def load_snapshot(snapshot_id, accession):
    if not re.fullmatch(r"[a-f0-9]{20}", snapshot_id):
        raise ValueError("Некорректный снимок")
    paths = [ROOT / "data/snapshots" / (snapshot_id + ".json"), Path(os.getenv("DATA_DIR", ROOT / "runtime")) / "snapshots" / (snapshot_id + ".json")]
    path = next((p for p in paths if p.is_file()), None)
    if not path:
        raise ValueError("Снимок не принят")
    data = clean(json.loads(path.read_text()))
    base = {k: v for k, v in data.items() if k not in {"snapshot_id", "retrieved_at"}}
    digest = hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest()[:20]
    if data["accession"] != accession or digest != snapshot_id:
        raise ValueError("Снимок не соответствует запросу или повреждён")
    return data


@server.tool()
def protein_lookup(snapshot_id: SnapshotID, accession: Accession) -> dict:
    """Карточка белка и точные строки GO из проверенного снимка."""
    data = load_snapshot(snapshot_id, accession)
    keys = ("snapshot_id", "accession", "gene", "name", "organism", "function", "annotations", "source_version", "retrieved_at", "source_url", "go_source_url", "filters", "truncated")
    return {k: data[k] for k in keys}


@server.tool()
def annotation_summary(snapshot_id: SnapshotID, accession: Accession) -> dict:
    """Детерминированная статистика полученной выборки; не оценка достоверности."""
    data = load_snapshot(snapshot_id, accession)
    rows = data["annotations"]
    return {"snapshot_id": snapshot_id, "accession": accession, "source_version": data["source_version"], "source_url": data["go_source_url"], "row_count": len(rows), "unique_go_ids": len({r["goId"] for r in rows}), "by_aspect": dict(Counter(r["goAspect"] for r in rows)), "by_evidence": dict(Counter(r["goEvidence"] for r in rows)), "filters": data["filters"], "truncated": data["truncated"], "total_hits_before_filter": data["total_hits"], "page_info": data["page_info"], "note": "Статистика полученной выборки. Количество не означает полноту или достоверность."}


if __name__ == "__main__":
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    server.run()
