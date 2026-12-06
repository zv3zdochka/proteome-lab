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
from proteome.operation import checkpoint,publication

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

    def active_manifest(self):
        path=self.data_dir / "index-manifest.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def documents(self):
        docs = [json.loads(p.read_text()) for p in sorted((ROOT / "data/documents").glob("*.json"))]
        manifest=self.active_manifest()
        if "admitted_documents" in manifest:
            docs.extend(manifest["admitted_documents"])
        else:  # Однократная совместимость с прежним локальным форматом.
            for path in sorted((self.data_dir / "admitted").glob("*.json")):
                docs.append(json.loads(path.read_text()))
        return resolve_active_sections([clean(d) for d in docs])

    def chunks(self,documents=None):
        chunks = []
        tokenizer = self.encoder.tokenizer
        for doc in (documents if documents is not None else self.documents()):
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

    def build_index(self, force=False, deadline=None, extra_snapshot=None):
        with self.lock:
            docs=self.documents()
            active=self.active_manifest()
            admitted=list(active.get('admitted_documents',[d for d in docs if d['document_id'].startswith('snapshot-')]))
            snapshot_ids=list(active.get('published_snapshots',sorted({s['snapshot_id'] for d in admitted for s in d['sections'] if s.get('snapshot_id')})))
            if extra_snapshot:
                sid=extra_snapshot['snapshot_id']
                doc={'document_id':'snapshot-'+sid,'version':str(extra_snapshot['source_version']),'sections':snapshot_sections(extra_snapshot)}
                admitted=[d for d in admitted if d['document_id']!=doc['document_id']]+[doc]
                docs=[d for d in docs if not d['document_id'].startswith('snapshot-')]+admitted
                docs=resolve_active_sections(docs)
                snapshot_ids=sorted(set(snapshot_ids+[sid]))
            corpus_hash=hashlib.sha256(json.dumps(docs,sort_keys=True).encode()).hexdigest()
            if not force and not extra_snapshot and 'active_snapshots' in active and active.get('settings')==SETTINGS and active.get('documents_hash')==corpus_hash and self.client.collection_exists(active.get('collection',self.collection)):
                self.collection=active['collection']
                return {'status':'ready','reused':True,'collection':self.collection}
            chunks=self.chunks(docs)
            vectors=self.encoder.encode(['passage: '+c['text'] for c in chunks],normalize_embeddings=True,show_progress_bar=False)
            checkpoint(deadline)
            # Записи выполняются в НОВУЮ коллекцию. Активный индекс не меняется
            # при сбое, отмене или неполной индексации.
            staging=self.collection.split('_generation_')[0]+'_generation_'+uuid.uuid4().hex[:12]
            self.client.create_collection(staging,vectors_config=models.VectorParams(size=len(vectors[0]),distance=models.Distance.COSINE))
            points=[models.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL,c['chunk_id'])),vector=v.tolist(),payload=c) for c,v in zip(chunks,vectors,strict=True)]
            self.client.upsert(staging,points,wait=True)
            checkpoint(deadline)
            active_snapshots={s['accession']:s['snapshot_id'] for d in docs for s in d['sections'] if s.get('snapshot_id') and s.get('status')=='current'}
            manifest={'settings':SETTINGS,'documents_hash':corpus_hash,'collection':staging,'admitted_documents':admitted,'published_snapshots':snapshot_ids,'active_snapshots':active_snapshots}
            # Локальная атомарная точка активации. Только этот manifest разрешает
            # чтение новых снимков; незавершённые staging-коллекции не используются.
            with publication(deadline):
                from proteome.sources import write_snapshot
                for sid in snapshot_ids:
                    legacy=self.data_dir/'snapshots'/(sid+'.json')
                    if legacy.exists():write_snapshot(self.data_dir/'objects',json.loads(legacy.read_text()))
                if extra_snapshot:
                    write_snapshot(self.data_dir/'objects',extra_snapshot)
                target=self.data_dir/'index-manifest.json'
                temp=target.with_suffix('.tmp')
                temp.write_text(json.dumps(clean(manifest,max_chars=4_000_000),ensure_ascii=False,indent=2))
                temp.replace(target)
                self.collection=staging
            return {'status':'ready','reused':False,'chunks':len(chunks),'collection':self.collection}

    def search(self, query, top_k=5, threshold=.8, accession=None, source=None, aspects=None, version=None, status=None):
        with self.lock:
            active=self.active_manifest()
            collection=active.get('collection',self.collection)
            vector=self.encoder.encode('query: '+query,normalize_embeddings=True,show_progress_bar=False).tolist()
            must=[]
            for key,value in [('accession',accession),('source_name',source),('version',version)]:
                if value:must.append(models.FieldCondition(key=key,match=models.MatchValue(value=value)))
            if aspects:must.append(models.FieldCondition(key='aspect',match=models.MatchAny(any=aspects)))
            def find(filters):
                result=self.client.query_points(collection,query=vector,query_filter=models.Filter(must=filters),limit=top_k,with_payload=True)
                return [{**p.payload,'score':p.score} for p in result.points]
            current=find(must+[models.FieldCondition(key='status',match=models.MatchValue(value='current'))]) if status!='deprecated' else []
            history=find(must+[models.FieldCondition(key='status',match=models.MatchValue(value='deprecated'))]) if status!='current' else []
            hits=clean(sorted(current+history,key=lambda c:c['score'],reverse=True))
            return {'query':query,'top_k':top_k,'threshold':threshold,'candidates':hits,'accepted':select_hits(hits,threshold)}

    def admit(self, snapshot, deadline=None):
        return self.build_index(deadline=deadline,extra_snapshot=clean(snapshot))
