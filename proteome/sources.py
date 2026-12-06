"""Только выбранные API. Получение, проверка и неизменяемые снимки."""
import hashlib
import json
import re
import ssl
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import truststore
from proteome.safety import clean


def get_json(url, params=None):
    # URL задаёт код, пользователь и модель передают только параметры.
    with httpx.Client(timeout=12, follow_redirects=False, verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)) as client:
        for attempt in range(2):
            try:
                response = client.get(url, params=params, headers={"Accept": "application/json"})
                break
            except httpx.TransportError:
                if attempt:
                    raise
                time.sleep(.25)
        response.raise_for_status()
        if len(response.content) > 2_000_000:
            raise ValueError("Ответ источника слишком большой")
        data = response.json()
        # UniProt full entry содержит огромные references/features. Они не нужны
        # справочнику и не попадают ни в модель, ни в хранилища.
        def compact(entry):
            if "primaryAccession" not in entry:
                return entry
            keys = ("primaryAccession", "organism", "entryType", "genes", "proteinDescription", "entryAudit")
            return {**{k: entry[k] for k in keys if k in entry}, "comments": [c for c in entry.get("comments", []) if c.get("commentType") == "FUNCTION"]}
        if "rest.uniprot.org" in url:
            data = {**data, "results": [compact(e) for e in data["results"]]} if "results" in data else compact(data)
        return clean(data)


def uniprot(query):
    if not re.fullmatch(r"[A-Za-z0-9 _-]{1,80}", query):
        raise ValueError("Некорректный запрос UniProt")
    target = f'gene_exact:"{query}"'
    if re.fullmatch(r"[A-Z0-9]{6,10}", query) and any(c.isdigit() for c in query):
        target += f' OR accession:"{query}"'
    data = get_json("https://rest.uniprot.org/uniprotkb/search", {"query": f'organism_id:9606 AND reviewed:true AND ({target})', "size": 5})
    if not data.get('results'):
        data=get_json("https://rest.uniprot.org/uniprotkb/search",{'query':f'organism_id:9606 AND reviewed:true AND protein_name:"{query}"','size':5})
    return data.get("results", [])


def quickgo(accession, aspects=None):
    if not re.fullmatch(r"[A-Z0-9]{6,10}", accession):
        raise ValueError("Некорректный accession")
    params={"geneProductId":"UniProtKB:"+accession,"limit":100}
    if aspects:params["aspect"]=",".join(aspects)
    data=get_json("https://www.ebi.ac.uk/QuickGO/services/annotation/search",params)
    rows = []
    for row in data.get("results", []):
        qualifiers = re.split(r"[|,]", row.get("qualifier", ""))
        if "NOT" in qualifiers:
            continue
        rows.append({k: row.get(k) for k in ("goId", "goName", "goAspect", "goEvidence", "evidenceCode", "qualifier", "reference", "date", "assignedBy")})
    ids = sorted({r["goId"] for r in rows})
    if ids:
        terms = get_json("https://www.ebi.ac.uk/QuickGO/services/ontology/go/terms/" + ",".join(ids))
        names = {t["id"]: t["name"] for t in terms.get("results", [])}
        for row in rows:
            row["goName"] = names.get(row["goId"], row["goId"])
    return {"annotations": rows, "total_hits": data.get("numberOfHits"), "page_info": data.get("pageInfo"), "truncated": data.get("numberOfHits", 0) > 100, "filters": {"geneProductId": "UniProtKB:" + accession, "aspects":aspects or [], "limit": 100, "exclude_qualifier": "NOT"}}


def make_snapshot(entry, go):
    if entry["organism"]["taxonId"] != 9606 or entry["entryType"] != "UniProtKB reviewed (Swiss-Prot)":
        raise ValueError("Нужна reviewed-запись человека")
    accession = entry["primaryAccession"]
    functions = [t["value"] for c in entry.get("comments", []) if c.get("commentType") == "FUNCTION" for t in c.get("texts", [])]
    base = {"accession": accession, "gene": entry.get("genes", [{}])[0].get("geneName", {}).get("value", accession), "name": entry.get("proteinDescription", {}).get("recommendedName", {}).get("fullName", {}).get("value", accession), "organism": entry["organism"]["scientificName"], "function": " ".join(functions), "source_version": entry.get("entryAudit", {}).get("entryVersion"), "source_url": f"https://www.uniprot.org/uniprotkb/{accession}/entry", "go_source_url": f"https://www.ebi.ac.uk/QuickGO/annotations?geneProductId=UniProtKB:{accession}", **go}
    base = clean(base)
    base["snapshot_id"] = hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest()[:20]
    base["retrieved_at"] = datetime.now(timezone.utc).isoformat()
    return base


def write_snapshot(directory, snapshot):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    sid = snapshot["snapshot_id"]
    if not re.fullmatch(r"[a-f0-9]{20}", sid):
        raise ValueError("Некорректный snapshot ID")
    path = directory / (sid + ".json")
    if not path.exists():
        path.write_text(json.dumps(clean(snapshot), ensure_ascii=False, indent=2), encoding="utf-8")
    return sid


def annotation_id(row):
    return 'row-'+hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()[:16]


def snapshot_sections(s):
    common={'version':str(s['source_version']),'snapshot_id':s['snapshot_id'],'accession':s['accession'],'gene':s['gene'],'retrieved_at':s['retrieved_at'],'status':'current'}
    result=[]
    if s.get('function'):
        result.append({**common,'section':s['gene']+' функция','source_name':'UniProt','source_url':s['source_url'],'text':f"{s['gene']}. {s['name']}. Функция белка человека / human protein function: {s['function']}"})
    for row in s.get('annotations',[]):
        rid=annotation_id(row)
        result.append({**common,'version':'snapshot-'+s['snapshot_id'],'section':s['gene']+' Gene Ontology '+str(row['goAspect']),'source_name':'QuickGO','source_url':s['go_source_url'],'aspect':row['goAspect'],'row_ids':[rid],'text':f"{s['gene']} Gene Ontology: {row['goId']}: {row['goName']}; aspect={row['goAspect']}; evidence={row['goEvidence']}; qualifier={row['qualifier']}; reference={row['reference']}"})
    return result
