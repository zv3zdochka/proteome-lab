"""Регрессии по аудиту: каждый случай ранее воспроизводил несоответствие."""
import asyncio
import json
import time
from pathlib import Path
import pytest


def test_blocked_question_never_enters_history(tmp_path):
    from proteome.storage import History
    db=History(tmp_path); cid=db.new_chat()
    db.save_turn(cid,'ФИО: Тестовый Персонаж',{'state':{'status':'STOPPED','stop_reason':'PII_BLOCKED'}})
    assert 'Персонаж' not in db.turns(cid)[0]['question']
    assert 'Персонаж' not in db.chats()[0]['title']


@pytest.mark.parametrize('text',['В выборке одиннадцать строк.','ИМТ равен двадцати двум.','Всего двенадцать аннотаций.'])
def test_written_quantities_rejected(text):
    from proteome.safety import check_draft,SafetyError
    with pytest.raises(SafetyError,match='VALUE_PROVENANCE'):
        check_draft({'claims':[{'text':text,'citations':['u']}]},[{'chunk_id':'u','status':'current'}])


def test_quote_must_be_in_cited_fragment():
    from proteome.safety import check_draft,SafetyError
    with pytest.raises(SafetyError,match='GROUNDING'):
        check_draft({'claims':[{'text':'Этот белок лечит болезнь.','citations':['u'],'supports':[{'id':'u','quote':'лечит болезнь'}]}]},[{'chunk_id':'u','status':'current','text':'antioxidant function'}],require_support=True)


def test_current_results_not_displaced_by_old(tmp_path):
    import numpy as np
    from qdrant_client import QdrantClient,models
    from proteome.rag import RAG
    class Encoder:
        def encode(self,*a,**kw): return np.array([1.,0.])
    client=QdrantClient(':memory:');r=RAG(tmp_path,client=client,encoder=Encoder())
    client.create_collection(r.collection,vectors_config=models.VectorParams(size=2,distance=models.Distance.COSINE))
    client.upsert(r.collection,[models.PointStruct(id=1,vector=[1.,0.],payload={'chunk_id':'old','status':'deprecated'}),models.PointStruct(id=2,vector=[.99,.1],payload={'chunk_id':'new','status':'current'})])
    result=r.search('q',top_k=1,threshold=.8)
    assert [c['chunk_id'] for c in result['accepted']]==['new']
    assert any(c['chunk_id']=='old' for c in result['candidates'])


def test_failed_admission_not_visible(tmp_path,monkeypatch):
    from proteome.rag import RAG
    from qdrant_client import QdrantClient
    r=RAG(tmp_path,client=QdrantClient(':memory:'))
    snapshot=json.loads(next(Path('data/snapshots').glob('*.json')).read_text())
    def fail(*a,**k): raise TimeoutError()
    monkeypatch.setattr(r,'build_index',fail)
    with pytest.raises(TimeoutError):r.admit(snapshot)
    assert not list((tmp_path/'admitted').glob('*.json'))
    assert not list((tmp_path/'snapshots').glob('*.json'))


def test_linked_scripts_directory_rejected(tmp_path,monkeypatch):
    import proteome.skills as mod
    trusted=tmp_path/'skills';skill=trusted/'inspect-go-evidence';skill.mkdir(parents=True)
    outside=tmp_path/'outside';outside.mkdir();(outside/'validate_annotations.py').write_text('print("{}")')
    (skill/'scripts').symlink_to(outside,target_is_directory=True)
    monkeypatch.setattr(mod,'ROOT',trusted)
    with pytest.raises(ValueError):mod.SkillCatalog().run_script('inspect-go-evidence','validate_annotations.py',{})


class GeneralProvider:
    async def call(self,role,payload):
        if role=='coordinator':return {'query':'Gene Ontology evidence','gene':'','need_go':False}
        if role=='verify':return {'supported':True,'quantitative':False,'in_scope':True}
        if role=='answer':return {'claims':[{'text':'Код указывает тип доказательства.','citations':['general'],'supports':[{'id':'general','quote':'Код указывает тип доказательства.'}]}]}


@pytest.mark.asyncio
@pytest.mark.parametrize('previous',[None,'P00441'])
async def test_general_go_question_searches_corpus(tmp_path,previous):
    from proteome.engine import Engine
    class Rag:
        calls=0
        def search(self,**kwargs):
            self.calls+=1
            c={'chunk_id':'general','status':'current','text':'Код указывает тип доказательства.','source_name':'GO Guide'}
            return {'accepted':[c],'candidates':[c]}
    rag=Rag();r=await Engine(tmp_path,rag,provider=GeneralProvider()).run('Что означает клеточный компонент GO?',previous_accession=previous)
    assert rag.calls and r['state']['status']=='COMPLETED',r['state']['stop_reason']


@pytest.mark.asyncio
async def test_admission_ask_resumes_exact_snapshot_once(tmp_path,monkeypatch):
    import proteome.engine as mod
    from proteome.harness import Harness
    s=json.loads(next(p for p in Path('data/snapshots').glob('*.json') if json.loads(p.read_text())['gene']=='SOD1').read_text())
    entry={'primaryAccession':s['accession'],'organism':{'taxonId':9606,'scientificName':'Homo sapiens'},'entryType':'UniProtKB reviewed (Swiss-Prot)','genes':[{'geneName':{'value':'SOD1'}}],'entryAudit':{'entryVersion':s['source_version']},'comments':[{'commentType':'FUNCTION','texts':[{'value':s['function']}]}]}
    monkeypatch.setattr(mod,'uniprot',lambda query:[entry])
    class Rag:
        admitted=None
        calls=0
        def search(self,**kwargs):
            if not self.admitted:return {'accepted':[],'candidates':[]}
            c={'chunk_id':'fresh','status':'current','snapshot_id':self.admitted['snapshot_id'],'text':'Функция белка подтверждена источником.','source_name':'UniProt'}
            return {'accepted':[c],'candidates':[c]}
        def admit(self,snapshot,deadline=None):self.admitted=snapshot;self.calls+=1;return {'status':'ready'}
    class Provider:
        async def call(self,role,payload):
            if role=='coordinator':return {'query':'SOD1 function','gene':'SOD1','need_go':False}
            if role=='uniprot':return {'query':'SOD1'}
            if role=='verify':return {'supported':True,'quantitative':False,'in_scope':True}
            return {'claims':[{'text':'Функция белка подтверждена источником.','citations':['fresh'],'supports':[{'id':'fresh','quote':'Функция белка подтверждена источником.'}]}]}
    class Router:
        async def discover(self,source):
            return [{'name':'protein_lookup','inputSchema':{'type':'object','properties':{k:{} for k in ('snapshot_id','accession','aspects','row_ids','include_function')},'additionalProperties':False}}]
        async def call(self,*args):return {'result':{'name':'source record'},'packets':[]}
    rag=Rag();engine=mod.Engine(tmp_path,rag,provider=Provider(),router=Router())
    original=engine.harness
    def harness(state=None):
        h=original(state);h.policy={**h.policy,'source.admit':'ask'};return h
    monkeypatch.setattr(engine,'harness',harness)
    first=await engine.run('Какую функцию выполняет белок SOD1?')
    assert first['state']['status']=='WAITING_HUMAN'
    sid=json.loads(first['state']['pending']['arguments']['snapshot'])['retrieved_at']
    h=engine.harness(first['state']);h.approve(True)
    second=await engine.run('Какую функцию выполняет белок SOD1?',state=h.state)
    assert second['state']['status']=='COMPLETED',second['state']['stop_reason']
    assert rag.calls==1 and rag.admitted['retrieved_at']==sid


def test_cancelled_generation_cannot_publish(tmp_path):
    from proteome.operation import Operation,CURRENT,publication
    operation=Operation(time.monotonic()+10);token=CURRENT.set(operation)
    operation.cancel()
    try:
        with pytest.raises(TimeoutError):
            with publication(): (tmp_path/'active').write_text('must not publish')
        assert not (tmp_path/'active').exists()
    finally:CURRENT.reset(token)


def test_changed_embedding_settings_rebuild_index(tmp_path,monkeypatch):
    import numpy as np
    import proteome.rag as mod
    from qdrant_client import QdrantClient
    class Encoder:
        class Tokenizer:
            def encode(self,text,**kw):return text.split()
            def decode(self,ids,**kw):return ' '.join(ids)
        tokenizer=Tokenizer()
        def encode(self,text,**kw):return np.array([[1.,0.] for _ in text])
    r=mod.RAG(tmp_path,client=QdrantClient(':memory:'),encoder=Encoder())
    r.build_index();old=r.collection
    monkeypatch.setitem(mod.SETTINGS,'embedding_revision','different-revision')
    changed=r.build_index()
    assert changed['reused'] is False and r.collection!=old


def test_manifest_active_snapshot_wins_over_object_timestamp(tmp_path):
    from proteome.engine import Engine
    objects=tmp_path/'objects';objects.mkdir()
    old={'snapshot_id':'a'*20,'accession':'QTEST1','gene':'TEST','retrieved_at':'2026-01-01'}
    newer={**old,'snapshot_id':'b'*20,'retrieved_at':'2026-02-01'}
    for data in (old,newer):(objects/(data['snapshot_id']+'.json')).write_text(json.dumps(data))
    (tmp_path/'index-manifest.json').write_text(json.dumps({'published_snapshots':['a'*20,'b'*20],'active_snapshots':{'QTEST1':'a'*20}}))
    candidates=[s for s in Engine(tmp_path,None).snapshots() if s['accession']=='QTEST1']
    assert len(candidates)==1 and candidates[0]['snapshot_id']=='a'*20


def test_uniprot_prefers_exact_gene_before_protein_name(monkeypatch):
    import proteome.sources as mod
    queries=[]
    def get(url,params=None):queries.append(params['query']);return {'results':[{'primaryAccession':'P04040'}]}
    monkeypatch.setattr(mod,'get_json',get)
    assert mod.uniprot('CAT')[0]['primaryAccession']=='P04040'
    assert len(queries)==1 and 'protein_name' not in queries[0]


def test_colocalization_is_not_direct_location():
    from proteome.safety import check_draft, SafetyError
    chunk = {"chunk_id": "go", "status": "current",
             "text": "plasma membrane; aspect=cellular_component; qualifier=colocalizes_with; reference=PMID"}
    claim = {"text": "Этот белок локализуется в плазматической мембране.", "citations": ["go"],
             "supports": [{"id": "go", "quote": "plasma membrane"}]}
    with pytest.raises(SafetyError, match="GROUNDING_FAILED"):
        check_draft({"claims": [claim]}, [chunk], require_support=True)
    claim["text"] = "Этот белок колокализуется с плазматической мембраной."
    assert claim["text"] in check_draft({"claims": [claim]}, [chunk], require_support=True)
