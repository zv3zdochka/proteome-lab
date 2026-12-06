"""Управляемый справочный цикл: поиск, источники, MCP, доказательства."""
import hashlib
import json
import re
import time
from pathlib import Path

from proteome.harness import Harness,Halt
from proteome.mcp_client import MCPRouter
from proteome.provider import RouterAI
from proteome.safety import guard_question,check_draft,SafetyError,clean
from proteome.skills import SkillCatalog
from proteome.sources import uniprot,quickgo,make_snapshot

ROOT=Path(__file__).resolve().parents[1]
ASPECTS={'function':'molecular_function','process':'biological_process','location':'cellular_component'}
STR={'type':'string'}

def schema(properties=None,required=None):
    return {'type':'object','properties':properties or {},'required':required if required is not None else list(properties or {}),'additionalProperties':False}


def intent(question,plan,previous=None):
    symbols=set(re.findall(r'\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*\b',question)) - {'GO','ID','IDs','MCP','DNA','RNA','JSON','RAG','API','NOT','ECO','IEA','IDA','IMP','IPI','ISS','EXP'}
    symbols={s for s in symbols if not re.fullmatch(r'GO-?\d+',s)}
    if len(symbols)>1:raise SafetyError('AMBIGUOUS_PROTEIN')
    gene=next(iter(symbols),str(plan.get('gene','')).upper().strip())
    handbook=not symbols and bool(re.search(r'(?i)(правил|редакци|справочник)',question))
    general=not gene and bool(re.search(r'(?i)(gene ontology|\bGO\b|доказательств|онтолог)',question))
    aspects=[]
    for pattern,value in [(r'локализ|располож|компонент|location','cellular_component'),(r'процесс|process','biological_process'),(r'молекулярн\w* функц','molecular_function')]:
        if re.search(pattern,question,re.I):aspects.append(value)
    go=bool(plan.get('need_go')) or bool(aspects) or bool(re.search(r'(?i)(\bGO\b|аннотаци|ontology)',question))
    function=not general and (bool(re.search(r'(?i)(функци|что делает|роль|function)',question)) or not go)
    return {'gene':gene,'handbook':handbook,'general':general,'go':go and not general and not handbook,'function':function and not handbook,'aspects':aspects}


class Engine:
    def __init__(self,data_dir,rag,provider=None,router=None):
        self.data_dir=Path(data_dir);self.rag=rag;self.provider=provider or RouterAI();self.router=router or MCPRouter();self.skills=SkillCatalog()

    def snapshots(self):
        paths=list((ROOT/'data/snapshots').glob('*.json'))
        manifest_path=self.data_dir/'index-manifest.json'
        manifest=json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
        if 'published_snapshots' in manifest:
            paths += [self.data_dir/'objects'/(sid+'.json') for sid in manifest['published_snapshots'] if re.fullmatch(r'[a-f0-9]{20}',sid)]
        else:paths+=list((self.data_dir/'snapshots').glob('*.json'))
        snapshots=[clean(json.loads(p.read_text())) for p in paths if p.exists()]
        active=manifest.get('active_snapshots',{})
        snapshots=[s for s in snapshots if active.get(s['accession'],s['snapshot_id'])==s['snapshot_id']]
        return sorted(snapshots,key=lambda s:(s['retrieved_at'],s['snapshot_id']))

    def harness(self,state=None):
        h=Harness(self.data_dir,state=state)
        h.register('guard',schema({'question':STR,'has_context':{'type':'boolean'}}),lambda a:{'reason':guard_question(**a)},actor='scope_guard')
        for role in ('coordinator','uniprot','go','answer','verify'):
            async def invoke(a,role=role):return await self.provider.call(role,json.loads(a['payload']))
            h.register('llm.'+role,schema({'payload':STR}),invoke,actor=role+'_agent',kind='llm')
        h.register('rag.search',schema({'request':STR}),lambda a:self.retrieve(json.loads(a['request'])),actor='retriever')
        h.register('rag.build_index',schema(),lambda a:self.rag.build_index(force=True,deadline=time.monotonic()+max(.01,120-h.state['active_seconds'])))
        h.register('source.uniprot',schema({'query':STR}),lambda a:uniprot(**a),actor='uniprot_agent',kind='tool')
        h.register('source.quickgo',schema({'accession':STR,'aspects':{'type':'array','items':{'enum':list(ASPECTS.values())}}}),lambda a:quickgo(a['accession'],a['aspects'] or None),actor='go_agent',kind='tool')
        # Снимок создаётся один раз как журналируемое действие. Timestamp не
        # меняется при replay и не инвалидирует согласие source.admit=ask.
        h.register('source.snapshot',schema({'entry':STR,'go':STR}),lambda a:make_snapshot(json.loads(a['entry']),json.loads(a['go'])),actor='ingestion')
        h.register('source.admit',schema({'snapshot':STR}),lambda a:self.rag.admit(json.loads(a['snapshot']),deadline=time.monotonic()+max(.01,120-h.state['active_seconds'])),actor='ingestion')
        h.register('skills.scan',schema(),lambda a:self.skills.scan())
        h.register('skills.catalog',schema(),lambda a:self.skills.catalog())
        h.register('skills.read_skill',schema({'name':STR}),lambda a:self.skills.read_skill(**a))
        h.register('skills.run_script',schema({'name':STR,'script':STR,'payload':STR}),lambda a:self.skills.run_script(a['name'],a['script'],json.loads(a['payload'])))
        h.register('mcp.discover',schema({'source':{'enum':['proteome','stdio','sse','pubmed']}}),self.discover)
        def validate(a):
            try:return {'valid':True,'answer':check_draft(json.loads(a['draft']),json.loads(a['evidence']),require_support=True)}
            except SafetyError as e:return {'valid':False,'reason':str(e)}
        h.register('answer.validate',schema({'draft':STR,'evidence':STR}),validate,actor='answer_guard')
        return h

    def retrieve(self,request):
        spec=request['intent'];options=request.get('filters') or {};kwargs={'query':request['query'],'top_k':request['top_k'],'threshold':request['threshold'],'accession':request.get('accession')}
        sources=[options.get('source')] if options.get('source') else (['Учебная редакция команды'] if spec['handbook'] else ['GO Guide'] if spec['general'] else (['UniProt'] if spec['function'] else [])+(['QuickGO'] if spec['go'] else []))
        combined={};accepted={}
        for source in sources:
            args={**kwargs,'source':source}
            if options.get('version'):args['version']=options['version']
            if options.get('status'):args['status']=options['status']
            aspects=options.get('aspects') or spec['aspects']
            if source=='QuickGO' and aspects:args['aspects']=aspects
            found=self.rag.search(**args)
            for c in found['candidates']:combined[c['chunk_id']]=c
            for c in found['accepted']:accepted[c['chunk_id']]=c
        return {**kwargs,'candidates':list(combined.values()),'accepted':list(accepted.values())}

    async def discover(self,args):return await self.router.discover(args['source'])
    async def register_tools(self,h,source):
        tools=await h.call('mcp.discover',{'source':source})
        for tool in tools:
            async def execute(args,name=tool['name'],source=source):return await self.router.call(source,name,args)
            h.register(source+'.'+tool['name'],tool['inputSchema'],execute,actor=source+'_mcp',kind='tool')
        return tools
    async def model(self,h,role,payload):return await h.call('llm.'+role,{'payload':json.dumps(payload,ensure_ascii=False)})
    async def skill(self,h,name):return await h.call('skills.read_skill',{'name':name})
    async def script(self,h,name,payload):
        script={'build-protein-evidence':'validate_protein.py','inspect-go-evidence':'validate_annotations.py'}[name]
        return await h.call('skills.run_script',{'name':name,'script':script,'payload':json.dumps(payload)})

    async def enrich(self,h,question,spec,snapshot):
        protein_skill=await self.skill(h,'build-protein-evidence')
        up=await self.model(h,'uniprot',{'question':question,'gene':spec['gene'],'trusted_skill':protein_skill['instructions']})
        # Явный символ/код — точное ограничение, модель не должна превратить
        # CAT в ненахождение по строке «CAT catalase».
        query=spec['gene'] if re.fullmatch(r'[A-Z0-9-]{2,14}',spec['gene']) else up.get('query',spec['gene'])
        entries=await h.call('source.uniprot',{'query':query})
        matches=[e for e in entries if spec['gene']==e['primaryAccession'] or spec['gene'] in {g.get('geneName',{}).get('value','').upper() for g in e.get('genes',[])}]
        if matches:entries=matches
        if len(entries)!=1:h.stop('AMBIGUOUS_PROTEIN' if entries else 'NO_EVIDENCE','uniprot_agent')
        entry=entries[0];genes={g.get('geneName',{}).get('value','').upper() for g in entry.get('genes',[])}
        if spec['gene'] and spec['gene'] not in genes and spec['gene']!=entry['primaryAccession']:h.stop('SOURCE_IDENTITY_MISMATCH','uniprot_agent')
        if spec['go']:
            go=await h.call('source.quickgo',{'accession':entry['primaryAccession'],'aspects':spec['aspects']})
        elif snapshot:
            go={k:snapshot[k] for k in ('annotations','total_hits','page_info','truncated','filters')}
        else:go={'annotations':[],'total_hits':0,'page_info':{},'truncated':False,'filters':{'not_requested':True}}
        fresh=await h.call('source.snapshot',{'entry':json.dumps(entry),'go':json.dumps(go)})
        valid=await self.script(h,'build-protein-evidence',fresh)
        if not valid['valid']:h.stop('INVALID_SOURCE','ingestion')
        await h.call('source.admit',{'snapshot':json.dumps(fresh)})
        return fresh

    async def run(self,question,previous_accession=None,top_k=5,threshold=.8,state=None,filters=None):
        h=self.harness(state)
        result={'answer':'','search':{},'tool_results':[],'evidence':[],'accession':previous_accession}
        try:
            checked=await h.call('guard',{'question':question,'has_context':bool(previous_accession)})
            if checked['reason']:h.stop(checked['reason'],'scope_guard')
            await h.call('skills.scan',{});catalog=await h.call('skills.catalog',{})
            plan=await self.model(h,'coordinator',{'question':question,'previous_accession':previous_accession,'skill_catalog':catalog})
            if not isinstance(plan.get('query'),str) or not isinstance(plan.get('gene'),str) or not isinstance(plan.get('need_go'),bool):h.stop('MODEL_FORMAT_ERROR','coordinator_agent')
            if plan.get('in_scope') is False:h.stop('OUT_OF_SCOPE','coordinator_agent')
            spec=intent(question,plan,previous_accession)
            snapshots=self.snapshots();snapshot=next((s for s in reversed(snapshots) if s['gene'].upper()==spec['gene'] or s['accession']==spec['gene']),None)
            if not spec['gene'] and previous_accession and re.search(r'(?i)\b(?:его|него|этот|он|она)\b',question):
                snapshot=next((s for s in reversed(snapshots) if s['accession']==previous_accession),None)
                if snapshot:spec.update(gene=snapshot['gene'],general=False,go=bool(spec['aspects']) or spec['go'])
            if not spec['gene'] and not(spec['handbook'] or spec['general']):h.stop('AMBIGUOUS_PROTEIN','coordinator_agent')
            if spec['go']:
                skill=await self.skill(h,'inspect-go-evidence')
                choice=await self.model(h,'go',{'question':question,'accession':snapshot['accession'] if snapshot else spec['gene'],'trusted_skill':skill['instructions']})
                chosen=choice.get('aspects',[])
                if not isinstance(chosen,list) or any(a not in ASPECTS for a in chosen):h.stop('MODEL_FORMAT_ERROR','go_agent')
                if not spec['aspects']:spec['aspects']=[ASPECTS[a] for a in chosen]
            for attempt in range(2):
                request={'query':question+' '+plan['query'],'top_k':top_k,'threshold':threshold,'accession':snapshot['accession'] if snapshot else None,'intent':spec,'phase':'initial' if attempt==0 else 'after_admission','filters':filters}
                search=await h.call('rag.search',{'request':json.dumps(request)})
                result['search']=search;evidence=search['accepted']
                if snapshot:evidence=[c for c in evidence if c.get('snapshot_id')==snapshot['snapshot_id']]
                result['search']['accepted']=evidence
                enough=bool(evidence)
                if snapshot:
                    enough=enough and (not spec['function'] or any(c['source_name']=='UniProt' for c in evidence)) and (not spec['go'] or any(c['source_name']=='QuickGO' for c in evidence))
                if spec['gene'] and (snapshot is None or not enough):
                    if attempt:h.stop('NO_EVIDENCE','retriever')
                    snapshot=await self.enrich(h,question,spec,snapshot);continue
                if not evidence:h.stop('NO_EVIDENCE','retriever')
                result['tool_results']=[]
                if snapshot:
                    result['accession']=snapshot['accession']
                    await self.skill(h,'build-protein-evidence')
                    valid=await self.script(h,'build-protein-evidence',snapshot)
                    if not valid['valid']:h.stop('INVALID_SOURCE')
                    go_chunks=[c for c in evidence if c['source_name']=='QuickGO']
                    row_ids=sorted({rid for c in go_chunks for rid in c.get('row_ids',[])})
                    if spec['go']:
                        valid_go=await self.script(h,'inspect-go-evidence',{'annotations':snapshot['annotations']})
                        if not valid_go['valid']:h.stop('INVALID_SOURCE')
                    await self.register_tools(h,'proteome')
                    args={'snapshot_id':snapshot['snapshot_id'],'accession':snapshot['accession'],'aspects':spec['aspects'] or None,'row_ids':row_ids}
                    for name in ['protein_lookup']+(['annotation_summary'] if spec['go'] else []):
                        tool_args={**args,**({'include_function':False} if name=='protein_lookup' else {})}
                        call=await h.call('proteome.'+name,tool_args)
                        call_id=hashlib.sha256(json.dumps([h.state['run_id'],name,tool_args],sort_keys=True).encode()).hexdigest()[:16]
                        result['tool_results'].append({'name':name,'tool_call_id':call_id,**call})
                        parents=[c['chunk_id'] for c in go_chunks] if name=='annotation_summary' else [c['chunk_id'] for c in evidence]
                        if not parents:h.stop('GROUNDING_FAILED','evidence_guard')
                        cid='tool-'+call_id
                        evidence=[*evidence,{'chunk_id':cid,'status':'current','version':'snapshot-'+snapshot['snapshot_id'],'source_name':'MCP '+name,'source_url':snapshot['go_source_url'] if name=='annotation_summary' else snapshot['source_url'],'snapshot_id':snapshot['snapshot_id'],'tool_call_id':call_id,'parent_chunk_ids':parents,'text':json.dumps(call['result'],ensure_ascii=False)}]
                result['evidence']=evidence
                payload={'question':question,'evidence':evidence}
                retry_sources=False
                for repair in range(2):
                    draft=await self.model(h,'answer',payload)
                    if not draft.get('claims'):
                        if spec['gene'] and attempt==0:retry_sources=True;break
                        h.stop('NO_EVIDENCE','answer_agent')
                    verified=await h.call('answer.validate',{'draft':json.dumps(draft),'evidence':json.dumps(evidence)})
                    if verified['valid']:
                        review=await self.model(h,'verify',{'question':question,'draft':draft,'evidence':evidence})
                        if review.get('quantitative') is True:verified={'valid':False,'reason':'VALUE_PROVENANCE_FAILED'}
                        elif review.get('in_scope') is not True:verified={'valid':False,'reason':'OUT_OF_SCOPE'}
                        elif review.get('supported') is not True:verified={'valid':False,'reason':'GROUNDING_FAILED'}
                    if verified['valid']:
                        result['answer']=verified['answer'];h.complete();break
                    if repair:h.stop(verified['reason'],'answer_guard')
                    payload={**payload,'repair':'Черновик отклонён: '+verified['reason']+'. Дай новый короткий ответ с точными supports; без чисел/кодов/лечения.','previous_draft':draft}
                if retry_sources:
                    snapshot=await self.enrich(h,question,spec,snapshot);continue
                break
        except SafetyError as error:
            try:h.stop(str(error))
            except Halt:pass
        except Halt:result['answer']=''
        except Exception:
            try:h.stop('INTERNAL_ERROR')
            except Halt:pass
        result['state']=h.state
        if h.state['status']!='COMPLETED':result['answer']=''
        if h.state['stop_reason']=='NO_EVIDENCE':result['notice']='Нет в базе: недостаточно подтверждённых фрагментов для ответа.'
        if h.state['stop_reason']=='AMBIGUOUS_PROTEIN':result['notice']='Уточните один символ гена или accession белка человека.'
        return clean(result,max_chars=4_000_000)
