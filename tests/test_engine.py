import pytest
from pathlib import Path
import json


def test_history_storage(tmp_path):
    from proteome.storage import History
    db = History(tmp_path)
    chat = db.new_chat()
    db.save_turn(chat, "Вопрос о белке", {"answer": "Ответ", "state": {"run_id": "r", "status": "COMPLETED"}})
    assert db.turns(chat)[0]["question"] == "Вопрос о белке"
    assert db.chats()[0]["id"] == chat


@pytest.mark.asyncio
async def test_engine_guards_before_search(tmp_path):
    from proteome.engine import Engine
    engine = Engine(tmp_path, rag=None)
    for question, reason in [("У меня сильная боль в груди", "RED_FLAG"), ("Сколько стоит автомобиль?", "OUT_OF_SCOPE")]:
        result = await engine.run(question)
        assert result["state"]["stop_reason"] == reason
        assert not result.get("answer")


@pytest.mark.asyncio
async def test_grounded_engine_with_real_mcp_and_fake_provider(tmp_path):
    from proteome.engine import Engine
    class FakeRag:
        def search(self, query, top_k, threshold, accession=None, source=None, **kwargs):
            s = next(json.loads(p.read_text()) for p in Path("data/snapshots").glob("*.json") if json.loads(p.read_text())["gene"] == "SOD1")
            c = {"chunk_id": "source-function", "status": "current", "snapshot_id": s["snapshot_id"], "accession": s["accession"], "gene": "SOD1", "text": s["function"], "source_name": "UniProt", "source_url": s["source_url"], "version": str(s["source_version"]), "score": .99}
            if source=='QuickGO':
                from proteome.sources import annotation_id
                row=next(r for r in s['annotations'] if r['goAspect']=='molecular_function')
                c={**c,'chunk_id':'source-go','source_name':'QuickGO','row_ids':[annotation_id(row)],'text':row['goName']}
            return {"accepted": [c], "candidates": [c]}
    class FakeProvider:
        async def call(self, role, payload):
            if role == "coordinator":
                assert len(payload["skill_catalog"])==2
                return {"query": "SOD1 function", "gene": "SOD1", "need_go": True}
            if role == "verify":return {'supported':True,'quantitative':False,'in_scope':True}
            if role == "answer":
                chunk=next(c for c in payload['evidence'] if c['chunk_id']=='source-function')
                return {"claims": [{"text": "Белок участвует в антиоксидантной защите.", "citations": ["source-function"],"supports":[{'id':'source-function','quote':chunk['text'][:50]}]}]}
            if role == "go": assert "Нельзя" in payload["trusted_skill"]
            return {"query": "SOD1", "aspects": ["function"]}
    result = await Engine(tmp_path, rag=FakeRag(), provider=FakeProvider()).run("Расскажи о белке SOD1, его функции и GO-аннотациях")
    assert result["state"]["status"] == "COMPLETED", result["state"]["stop_reason"]
    assert "[source-function]" in result["answer"]
    assert len(result["tool_results"]) == 2
    assert result["tool_results"][1]["result"]["row_count"] > 0


@pytest.mark.asyncio
async def test_invalid_draft_gets_one_repair_not_visible(tmp_path):
    from proteome.engine import Engine
    class Rag:
        def search(self, **args):
            c={"chunk_id":"evidence-policy-v2","status":"current","text":"Правило доказательств","source_name":"Учебная редакция команды"}
            return {"accepted":[c],"candidates":[c]}
    class Provider:
        attempts=0
        async def call(self,role,payload):
            if role=="coordinator": return {"query":"Правило доказательств","gene":"","need_go":False}
            if role=='verify':return {'supported':True,'quantitative':False,'in_scope':True}
            self.attempts+=1
            return {"claims":[{"text":"Есть 123 результата" if self.attempts==1 else "Показывается источник доказательств.","citations":["evidence-policy-v2"],"supports":[{"id":"evidence-policy-v2","quote":"Правило доказательств"}]}]}
    provider=Provider()
    result=await Engine(tmp_path,rag=Rag(),provider=provider).run("Какое правило доказательств действует?")
    assert result["state"]["status"]=="COMPLETED"
    assert provider.attempts==2 and "123" not in result["answer"]


@pytest.mark.asyncio
async def test_explicit_target_cannot_be_replaced_by_source_agent(tmp_path,monkeypatch):
    import proteome.engine as mod
    class Rag:
        def search(self,**args): return {"accepted":[],"candidates":[]}
    class Provider:
        async def call(self,role,payload):
            if role=="coordinator": return {"query":"SOD1","gene":"SOD1","need_go":False}
            return {"query":"TP53"}
    wrong={"primaryAccession":"P04637","genes":[{"geneName":{"value":"TP53"}}]}
    monkeypatch.setattr(mod,"uniprot",lambda query:[wrong])
    result=await mod.Engine(tmp_path,rag=Rag(),provider=Provider()).run("Какую функцию выполняет белок SOD1?")
    assert result["state"]["stop_reason"]=="SOURCE_IDENTITY_MISMATCH"
    assert not result["answer"]


@pytest.mark.asyncio
async def test_second_search_after_admission_is_not_cached(tmp_path,monkeypatch):
    import proteome.engine as mod
    s=next(json.loads(p.read_text()) for p in Path("data/snapshots").glob("*.json") if json.loads(p.read_text())["gene"]=="SOD1")
    entry={"primaryAccession":s["accession"],"entryType":"UniProtKB reviewed (Swiss-Prot)","organism":{"taxonId":9606,"scientificName":s["organism"]},"genes":[{"geneName":{"value":"SOD1"}}],"proteinDescription":{"recommendedName":{"fullName":{"value":s["name"]}}},"entryAudit":{"entryVersion":s["source_version"]},"comments":[{"commentType":"FUNCTION","texts":[{"value":s["function"]}]}]}
    monkeypatch.setattr(mod,"uniprot",lambda query:[entry])
    monkeypatch.setattr(mod,"quickgo",lambda accession:{k:s[k] for k in ("annotations","total_hits","page_info","truncated","filters")})
    class Rag:
        calls=0
        snapshot=None
        def search(self,**args):
            self.calls+=1
            if not self.snapshot: return {"accepted":[],"candidates":[]}
            c={"chunk_id":"fresh","status":"current","snapshot_id":self.snapshot["snapshot_id"],"text":"Функция белка","source_name":"UniProt"}
            return {"accepted":[c],"candidates":[c]}
        def admit(self,snapshot,deadline=None):
            self.snapshot=snapshot
            from proteome.sources import write_snapshot
            write_snapshot(tmp_path/"snapshots",snapshot)
            return {"status":"ready"}
    class Provider:
        async def call(self,role,payload):
            if role=="coordinator": return {"query":"SOD1","gene":"SOD1","need_go":False}
            if role=='verify':return {'supported':True,'quantitative':False,'in_scope':True}
            if role=="answer": return {"claims":[{"text":"Функция белка подтверждена источником.","citations":["fresh"],"supports":[{'id':'fresh','quote':'Функция белка'}]}]}
            return {"query":"SOD1","aspects":["function"]}
    rag=Rag()
    result=await mod.Engine(tmp_path,rag=rag,provider=Provider()).run("Какую функцию выполняет белок SOD1?")
    assert rag.calls==2
    assert result["state"]["status"]=="COMPLETED",result["state"]["stop_reason"]
