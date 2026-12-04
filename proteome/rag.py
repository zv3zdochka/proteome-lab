"""Локальные эмбеддинги E5 и Qdrant. Без незаметных запасных алгоритмов."""
import hashlib
import json
import os
import uuid
import time
from pathlib import Path
from threading import RLock

import yaml
from qdrant_client import QdrantClient, models
from proteome.safety import clean
from proteome.sources import snapshot_sections

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = yaml.safe_load((ROOT / "config/settings.yaml").read_text())


def resolve_active_sections(docs):
    latest = {}
    for doc in docs:
        for section in doc["sections"]:
            if section.get("accession") and section.get("snapshot_id"):
                candidate = (section.get("retrieved_at", ""), section["snapshot_id"])
                key = section["accession"]
                latest[key] = max(latest.get(key, ("", "")), candidate)
    for doc in docs:
        for section in doc["sections"]:
            if section.get("accession") in latest and section.get("snapshot_id"):
                active = latest[section["accession"]][1]
                if section["snapshot_id"] != active:
                    section.update(status="deprecated", superseded_by_snapshot=active)
    return docs


def split_text(text, tokenizer, size=350, overlap=60):
    # Короткая строка таблицы/аннотации неделима. Длинные абзацы режем
    # по токенам; перекрытие между строками состоит из целых строк.
    units = []
    for line in text.splitlines():
        ids = tokenizer.encode(line, add_special_tokens=False, verbose=False)
        if len(ids) > size:
            units.extend(tokenizer.decode(ids[i:i+size], skip_special_tokens=True) for i in range(0,len(ids),size-overlap) if i == 0 or i+overlap<len(ids))
        elif ids:
            units.append(line)
    chunks, current = [], []
    def length(lines):
        return len(tokenizer.encode("\n".join(lines), add_special_tokens=False, verbose=False))
    for unit in units:
        if current and length([*current,unit]) > size:
            chunks.append("\n".join(current))
            tail = []
            for old in reversed(current):
                if length([old,*tail]) > overlap:
                    break
                tail.insert(0,old)
            current = tail if length([*tail,unit]) <= size else []
        current.append(unit)
    if current:
        chunks.append("\n".join(current))
    return chunks


def select_hits(hits, threshold):
    accepted = []
    for hit in hits:
        hit["excluded_reason"] = "Устаревшая редакция" if hit["status"] != "current" else ("Ниже порога" if hit["score"] < threshold else "")
        if not hit["excluded_reason"]:
            accepted.append(hit)
    return accepted


class RAG:
    def __init__(self, data_dir, client=None, encoder=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.client = client or QdrantClient(url=os.getenv("QDRANT_URL", "http://127.0.0.1:6333"), timeout=15)
        self._encoder = encoder
        self.lock = RLock()
        namespace=hashlib.sha256(str(self.data_dir.resolve()).encode()).hexdigest()[:8]
        self.collection = "proteome_" + hashlib.sha256(json.dumps(SETTINGS, sort_keys=True).encode()).hexdigest()[:10] + "_" + namespace

    @property
    def encoder(self):
        if self._encoder is None:
            from sentence_transformers import SentenceTransformer
            self._encoder = SentenceTransformer(SETTINGS["embedding_model"], revision=SETTINGS["embedding_revision"], device="cpu", trust_remote_code=False)
            self._encoder.max_seq_length = 512
        return self._encoder

    def documents(self):
        docs = [json.loads(p.read_text()) for p in sorted((ROOT / "data/documents").glob("*.json"))]
        for path in sorted((self.data_dir / "admitted").glob("*.json")):
            docs.append(json.loads(path.read_text()))
        return resolve_active_sections([clean(d) for d in docs])

    def chunks(self):
        chunks = []
        tokenizer = self.encoder.tokenizer
        for doc in self.documents():
            for section in doc["sections"]:
                for i, part in enumerate(split_text(section["text"], tokenizer, SETTINGS["chunk_tokens"], SETTINGS["overlap_tokens"])):
                    base = {**section, "text": part, "document_id": doc["document_id"], "document_version": doc["version"]}
                    cid = section.get("stable_id")
                    base["chunk_id"] = cid if cid and i == 0 else "c-" + hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest()[:14]
                    base["content_hash"] = hashlib.sha256(part.encode()).hexdigest()
                    chunks.append(base)
        return chunks

    def manifest(self):
        return {"settings": SETTINGS, "documents_hash": hashlib.sha256(json.dumps(self.documents(), sort_keys=True).encode()).hexdigest(), "collection": self.collection}

    def build_index(self, force=False, deadline=None):
        with self.lock:
            manifest = self.manifest()
            manifest_path = self.data_dir / "index-manifest.json"
            exists = self.client.collection_exists(self.collection)
            if not force and exists and manifest_path.exists() and json.loads(manifest_path.read_text()) == manifest:
                return {"status": "ready", "reused": True, "collection": self.collection}
            chunks = self.chunks()
            vectors = self.encoder.encode(["passage: " + c["text"] for c in chunks], normalize_embeddings=True, show_progress_bar=False)
            if deadline and time.monotonic() >= deadline:
                raise TimeoutError("Index deadline")
            if not exists:
                self.client.create_collection(self.collection, vectors_config=models.VectorParams(size=len(vectors[0]), distance=models.Distance.COSINE))
            points = [models.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL, c["chunk_id"])), vector=v.tolist(), payload=c) for c, v in zip(chunks, vectors, strict=True)]
            self.client.upsert(self.collection, points, wait=True)
            # Удаляем исчезнувшие фрагменты только после успешного upsert.
            ids = [p.id for p in points]
            self.client.delete(self.collection, points_selector=models.FilterSelector(filter=models.Filter(must_not=[models.HasIdCondition(has_id=ids)])), wait=True)
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
            return {"status": "ready", "reused": False, "chunks": len(chunks), "collection": self.collection}

    def search(self, query, top_k=5, threshold=.8, accession=None, source=None):
        with self.lock:
            vector = self.encoder.encode("query: " + query, normalize_embeddings=True, show_progress_bar=False).tolist()
            must = []
            if accession:
                must.append(models.FieldCondition(key="accession", match=models.MatchValue(value=accession)))
            if source:
                must.append(models.FieldCondition(key="source_name", match=models.MatchValue(value=source)))
            response = self.client.query_points(self.collection, query=vector, query_filter=models.Filter(must=must) if must else None, limit=top_k, with_payload=True)
            hits = clean([{**p.payload, "score": p.score} for p in response.points])
            return {"query": query, "top_k": top_k, "threshold": threshold, "candidates": hits, "accepted": select_hits(hits, threshold)}

    def admit(self, snapshot, deadline=None):
        from proteome.sources import write_snapshot
        snapshot = clean(snapshot)
        if deadline and time.monotonic() >= deadline:
            raise TimeoutError("Admission deadline")
        write_snapshot(self.data_dir / "snapshots", snapshot)
        target = self.data_dir / "admitted"
        target.mkdir(exist_ok=True)
        doc = {"document_id": "snapshot-" + snapshot["snapshot_id"], "version": str(snapshot["source_version"]), "sections": snapshot_sections(snapshot)}
        path = target / (snapshot["snapshot_id"] + ".json")
        if not path.exists():
            path.write_text(json.dumps(doc, ensure_ascii=False, indent=2))
        return self.build_index(deadline=deadline)
