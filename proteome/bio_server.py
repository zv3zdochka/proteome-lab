"""Предметный SSE-сервер MCP с двумя инструментами."""
import argparse
import hashlib
import json
import logging
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Annotated,Literal
from proteome.sources import annotation_id

from mcp.server.mcpserver import MCPServer
from pydantic import Field
from starlette.responses import PlainTextResponse
from starlette.routing import Route
import uvicorn
from proteome.safety import clean

ROOT = Path(__file__).resolve().parents[1]
server = MCPServer("Proteome evidence")
SnapshotID = Annotated[str, Field(pattern=r"^[a-f0-9]{20}$")]
Accession = Annotated[str, Field(pattern=r"^[A-Z0-9]{6,10}$")]


def load_snapshot(snapshot_id, accession):
    if not re.fullmatch(r"[a-f0-9]{20}", snapshot_id):
        raise ValueError("Некорректный снимок")
    data_dir=Path(os.getenv('DATA_DIR',ROOT/'runtime'))
    manifest_path=data_dir/'index-manifest.json'
    manifest=json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    paths=[ROOT/'data/snapshots'/(snapshot_id+'.json')]
    if snapshot_id in manifest.get('published_snapshots',[]):paths.insert(0,data_dir/'objects'/(snapshot_id+'.json'))
    if 'published_snapshots' not in manifest:paths.append(data_dir/'snapshots'/(snapshot_id+'.json'))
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
def protein_lookup(snapshot_id: SnapshotID, accession: Accession, aspects: list[Literal['molecular_function','biological_process','cellular_component']] | None = None, row_ids: list[str] | None = None, include_function: bool = True) -> dict:
    """Карточка белка и точные строки GO из проверенного снимка."""
    data = load_snapshot(snapshot_id, accession)
    keys = ("snapshot_id", "accession", "gene", "name", "organism", "function", "annotations", "source_version", "retrieved_at", "source_url", "go_source_url", "filters", "truncated")
    result={k:data[k] for k in keys}
    result['annotations']=select_rows(data,aspects,row_ids)
    if not include_function:result.pop('function',None)
    result['selection']={'aspects':aspects,'row_ids':[annotation_id(r) for r in result['annotations']]}
    return result


def select_rows(data,aspects,row_ids):
    rows=[r for r in data['annotations'] if 'NOT' not in re.split(r'[|,]',r.get('qualifier',''))]
    if aspects is not None:rows=[r for r in rows if r['goAspect'] in aspects]
    if row_ids is not None:
        known={annotation_id(r) for r in rows}
        if not set(row_ids)<=known:raise ValueError('Строка не принадлежит снимку/аспекту')
        rows=[r for r in rows if annotation_id(r) in row_ids]
    return rows


@server.tool()
def annotation_summary(snapshot_id: SnapshotID, accession: Accession, aspects: list[Literal['molecular_function','biological_process','cellular_component']] | None = None, row_ids: list[str] | None = None) -> dict:
    """Детерминированная статистика полученной выборки; не оценка достоверности."""
    data = load_snapshot(snapshot_id, accession)
    rows = select_rows(data,aspects,row_ids)
    return {"snapshot_id": snapshot_id, "accession": accession, "source_version": data["source_version"], "source_url": data["go_source_url"], "selected_row_ids":[annotation_id(r) for r in rows], "selection_aspects":aspects, "selection_scope":"retrieved fragments" if row_ids is not None else "stored snapshot", "row_count": len(rows), "unique_go_ids": len({r["goId"] for r in rows}), "by_aspect": dict(Counter(r["goAspect"] for r in rows)), "by_evidence": dict(Counter(r["goEvidence"] for r in rows)), "filters": data["filters"], "truncated": data["truncated"], "total_hits_before_filter": data["total_hits"], "page_info": data["page_info"], "note": "Статистика полученной выборки. Количество не означает полноту или достоверность."}


async def health(_request):
    return PlainTextResponse("ok")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Proteome MCP")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    app = server.sse_app(host=args.host)
    app.routes.append(Route("/health", health))
    uvicorn.run(app, host=args.host, port=args.port)
