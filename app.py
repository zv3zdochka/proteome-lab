"""Streamlit: один интерфейс для справочника, MCP, базы и трассы."""
import asyncio
import html
import json
import os
import re
from pathlib import Path

from dotenv import load_dotenv
import streamlit as st

from proteome.engine import Engine
from proteome.harness import Halt
from proteome.mcp_client import MCPRouter
from proteome.rag import RAG, SETTINGS
from proteome.safety import clean


def choose_evidence(turn_id,chunk_id):
    st.session_state.evidence_turn_id=turn_id
    st.session_state.focus_chunk=chunk_id
    st.session_state.chat_panel="Фрагменты"
from proteome.storage import History

load_dotenv()
ROOT = Path(__file__).parent
DATA = Path(os.getenv("DATA_DIR", ROOT / "runtime"))
DATA.mkdir(parents=True, exist_ok=True)
st.set_page_config(page_title="Proteome Lab", page_icon="🧬", layout="wide")
st.markdown("""<style>.block-container{padding-top:2rem;max-width:1500px} h1{letter-spacing:-.04em} [data-testid=stSidebar]{background:#f3f6fb} .stCaption{color:#53637c} </style>""", unsafe_allow_html=True)
st.title("Proteome Lab")
st.caption("Учебный справочник по белкам человека · UniProt и Gene Ontology")
st.info("Не для диагностики и лечения. В лаборатории используйте только вымышленные учебные данные.")


@st.cache_resource
def resources():
    rag = RAG(DATA)
    rag.build_index()
    return rag


history = History(DATA)
if "chat_id" not in st.session_state:
    chats = history.chats()
    st.session_state.chat_id = chats[0]["id"] if chats else history.new_chat()


def new_dialog():
    # Callback выполняется один раз до rerun; не создаём чат внутри st.rerun.
    cid=history.new_chat()
    st.session_state.chat_id=cid


with st.sidebar:
    st.header("Навигация")
    page = st.radio("Раздел", ["Чат", "Лаборатория MCP", "База знаний", "Трасса"])
    st.button("Новый диалог", use_container_width=True, on_click=new_dialog)
    chats = history.chats()
    # При добавлении чата меняется порядок options. Новый ключ исключает
    # восстановление прежнего индекса selectbox в изменённом списке.
    chat_id = st.selectbox("История диалогов", [c["id"] for c in chats], index=next((i for i,c in enumerate(chats) if c["id"]==st.session_state.chat_id),0), key="history-picker-"+str(len(chats)), format_func=lambda cid: next(c["title"] for c in chats if c["id"] == cid)+" · "+cid[:8])
    st.session_state.chat_id = chat_id
    st.divider()
    st.subheader("Поиск RAG")
    top_k = st.slider("Число кандидатов top_k", 1, 15, SETTINGS["top_k"])
    threshold = st.slider("Порог cosine similarity", 0.0, 1.0, float(SETTINGS["threshold"]), .01)
    st.caption("Similarity — близость текстов, не вероятность правильного ответа.")
    with st.expander("Фильтры фрагментов"):
        filter_source=st.selectbox("Источник фрагментов",["Все","UniProt","QuickGO","GO Guide","Учебная редакция команды"])
        filter_version=st.text_input("Версия фрагмента",help="Точное значение версии; пусто — все")
        filter_status=st.selectbox("Статус фрагментов",["Все","current","deprecated"])
        filter_aspects=st.multiselect("Аспект GO",["molecular_function","biological_process","cellular_component"])
    filters={"source":None if filter_source=="Все" else filter_source,"version":filter_version or None,"status":None if filter_status=="Все" else filter_status,"aspects":filter_aspects}
    st.caption("Модель: " + os.getenv("ROUTERAI_MODEL", "deepseek/deepseek-v4-flash"))

rag = None
if page in {"Чат", "База знаний"}:
    try:
        with st.spinner("Подготовка локального encoder и индекса… Первый запуск может занять несколько минут."):
            rag = resources()
    except Exception:
        st.error("Индекс не готов. Проверьте Qdrant, загрузку encoder и логи контейнера web. Запасной поиск не используется.")
        if st.button("Повторить подготовку"):
            resources.clear()
            st.rerun()

if "mcp_router" not in st.session_state:
    st.session_state.mcp_router = MCPRouter()
engine = Engine(DATA, rag, router=st.session_state.mcp_router)


def run(coro):
    return asyncio.run(coro)


def status(result):
    state = result["state"]
    if state["status"] == "COMPLETED":
        st.success("Завершено · все проверки пройдены")
    elif state["status"] == "WAITING_HUMAN":
        st.warning("Выполнение приостановлено: требуется решение человека")
    else:
        st.error("Цикл остановлен · " + str(state["stop_reason"]))
        descriptions = {"INVALID_ARGUMENTS":"Проверьте обязательные параметры, единицы и допустимые диапазоны в схеме инструмента.", "MODEL_KEY_MISSING":"Укажите ROUTERAI_API_KEY в .env и пересоздайте web.", "NO_EVIDENCE":"Нет в базе: недостаточно подтверждённых фрагментов.", "RED_FLAG":"Запрос содержит тревожный признак. Справочный цикл остановлен.", "OUT_OF_SCOPE":"Запрос выходит за границы учебного справочника.", "EXTERNAL_TIMEOUT":"Источник не ответил в установленное время.", "TOOL_ERROR":"Инструмент или внешний сервис недоступен. Подробности подключения — в локальных логах.", "CITATION_FAILED":"Черновик не прошёл проверку ссылок и не показан.", "VALUE_PROVENANCE_FAILED":"Черновик содержит число или код вне проверенного результата MCP и не показан."}
        st.caption(descriptions.get(state["stop_reason"], "Ответ не сформирован. Смотрите шаг остановки в трассе."))
    if state.get("stop_reason"):
        st.caption(f'Шаг {state.get("stop_step", state["step"])} · Компонент {state.get("stop_actor", "harness")}')
    if state.get('error_details'):
        st.error(state['error_details'].get('error','Ошибка MCP'))
        packets(state['error_details'])
    if result.get("notice"):
        st.write(result["notice"])


def confirmation(h, key):
    pending = h.state.get("pending")
    if not pending:
        return None
    st.write("Действие: **" + pending["name"] + "**")
    st.json(pending["arguments"])
    a, b = st.columns(2)
    if a.button("Разрешить один раз", key=key + "yes"):
        h.approve(True)
        return True
    if b.button("Отклонить", key=key + "no"):
        try:
            h.approve(False)
        except Halt:
            pass
        return False
    return None


def packets(call):
    if call.get("cached"):
        st.caption("Из кэша · нового сетевого обмена нет")
    with st.expander("MCP Packet Inspector"):
        st.json(call.get("packets", []))


def tool_result(call):
    body = call["result"]
    if "value" in body:
        st.metric(body.get("title", "Результат"), f'{body["value"]} {body.get("unit", "")}')
        if body.get("category"):
            color = {"amber": "orange", "red": "red", "green": "green"}.get(body.get("color"), "gray")
            st.markdown(f':{color}[{body["category"]}]')
        st.json(body.get("components", {}))
        st.caption(body.get("interpretation", ""))
        st.link_button("Первоисточник методики", body["source"])
    elif "annotations" in body:
        st.write("**Карточка из MCP**")
        st.write({k: body[k] for k in ("accession", "gene", "name", "organism", "source_version")})
        st.dataframe(body["annotations"], hide_index=True)
        if body.get("truncated"):
            st.caption("Показана ограниченная выборка аннотаций.")
    elif "row_count" in body:
        st.metric("Строк в полученной выборке", body["row_count"])
        st.json(body)
    else:
        st.json(body)
    packets(call)


def trace_view(run_id=None):
    paths = sorted((DATA / "traces").glob("*.jsonl"), key=lambda p:p.stat().st_mtime, reverse=True)
    if run_id:
        paths = [p for p in paths if p.stem == run_id]
    if not paths:
        st.caption("Трасс пока нет")
        return
    path = paths[0] if run_id else st.selectbox("Запуск", paths, format_func=lambda p:p.stem)
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    st.dataframe([{k:r.get(k) for k in ("step", "actor", "tool", "permission", "duration", "stop_reason")} for r in rows], hide_index=True)
    with st.expander("Подробные аргументы и результаты"):
        st.json(rows)
    st.download_button("Скачать JSONL", path.read_text(), file_name=path.name, mime="application/x-ndjson", key="dl-"+path.stem)


if page == "Чат":
    left,right=st.tabs(["Чат","Фрагменты"],key='chat_panel',on_change='rerun')
    turns = history.turns(chat_id)
    with left:
        st.subheader("Справочный чат")
        if not turns:
            st.write("Спросите о функции белка, GO-аннотациях или правилах доказательств.")
            st.caption("Пример: «Расскажи о белке SOD1, его функции и GO-аннотациях»")
        for turn in turns:
            with st.chat_message("user"):
                st.write(turn["question"])
            result = turn["result"]
            with st.chat_message("assistant"):
                status(result)
                if result["state"]["status"] == "COMPLETED":
                    st.markdown(result['answer'])
                    for cid in dict.fromkeys(re.findall(r'\[([A-Za-z0-9_.:-]+)\]',result['answer'])):
                        st.button('Открыть фрагмент ['+cid+']',key='cite-'+str(turn['id'])+'-'+cid,on_click=choose_evidence,args=(turn['id'],cid))
                    for call in result.get("tool_results", []):
                        with st.expander(call["name"] + " · данные MCP"):
                            tool_result(call)
                if result["state"]["status"] == "WAITING_HUMAN":
                    h = engine.harness(result["state"])
                    decision = confirmation(h, "chat-" + str(turn["id"]))
                    if decision is not None:
                        if decision:
                            with st.spinner("Продолжаю разрешённое действие…"):
                                updated = run(engine.run(turn["question"], **result["request"], state=h.state))
                            updated["request"] = result["request"]
                        else:
                            updated = {**result, "state": h.state, "answer": ""}
                        history.save_turn(chat_id, turn["question"], updated, turn["id"])
                        st.rerun()
        waiting = any(t["result"]["state"]["status"] == "WAITING_HUMAN" for t in turns)
        question = st.chat_input("Вопрос о белке человека или Gene Ontology", disabled=rag is None or waiting)
        if question:
            previous = next((t["result"].get("accession") for t in reversed(turns) if t["result"]["state"]["status"] == "COMPLETED"), None)
            request = {"previous_accession": previous, "top_k": top_k, "threshold": threshold,"filters":filters}
            with st.spinner("Ищу доказательства и выполняю проверки…"):
                result = run(engine.run(question, **request))
            result["request"] = request
            history.save_turn(chat_id, question, result)
            st.rerun()
    with right:
        st.subheader("Найденные фрагменты")
        if turns:
            ids=[t['id'] for t in turns]
            chosen=st.session_state.get('evidence_turn_id',ids[-1])
            selected_id=st.selectbox("Результат запроса",ids,format_func=lambda tid:next(t['question'][:65]+' · '+str(tid) for t in turns if t['id']==tid),index=ids.index(chosen) if chosen in ids else len(ids)-1,key='evidence-picker-'+str(chosen))
            selected=next(t for t in turns if t['id']==selected_id)
            result = selected["result"]
            search = result.get("search", {})
            st.caption(f'Кандидатов: {len(search.get("candidates", []))} · Принято: {len(search.get("accepted", []))}')
            for chunk in [*search.get("candidates", []), *[e for e in result.get("evidence", []) if e["chunk_id"].startswith("tool-")]]:
                cid = chunk["chunk_id"]
                st.markdown(f'<span id="{html.escape(cid)}"></span>', unsafe_allow_html=True)
                with st.expander(cid + " · " + chunk.get("source_name", ""), expanded=(cid==st.session_state.get("focus_chunk") or not bool(chunk.get("excluded_reason")))):
                    st.caption(f'Версия: {chunk.get("version")} · Статус: {chunk["status"]} · Similarity: {chunk.get("score", "MCP")}')
                    if chunk.get("excluded_reason"):
                        st.warning(chunk["excluded_reason"])
                    if cid==st.session_state.get('focus_chunk'):
                        st.success('Выбранный фрагмент ответа')
                    st.write(chunk["text"])
                    if chunk.get("source_url", "").startswith("https://"):
                        st.link_button("Открыть источник", chunk["source_url"], key="src-"+cid)
            with st.expander("Ход работы запроса"):
                trace_view(result["state"]["run_id"])

elif page == "Лаборатория MCP":
    st.subheader("Инструменты и протокол MCP")
    labels = {"stdio": "Локальный stdio", "sse": "Локальный SSE :8000", "pubmed": "Внешний PubMed", "proteome": "Proteome · два инструмента"}
    source = st.selectbox("Источник MCP", list(labels), format_func=labels.get)
    if st.button("Загрузить инструменты") or st.session_state.get("lab_source") != source:
        st.session_state.pop("lab_result", None)
        h = engine.harness()
        try:
            with st.spinner("MCP initialize и tools/list…"):
                tools = run(engine.register_tools(h, source))
            h.complete()
            st.session_state.lab_tools = tools
        except Halt:
            st.error("Источник недоступен: " + str(h.state["stop_reason"]))
            st.session_state.lab_tools = []
        st.session_state.lab_source = source
    tools = st.session_state.get("lab_tools", [])
    if tools:
        if source in {"stdio", "sse"}:
            from proteome.calculators import METHODS
            specialty = st.selectbox("Раздел методик", ["Все разделы"] + sorted({METHODS[t["name"]][1] for t in tools if t["name"] in METHODS}))
            if specialty != "Все разделы":
                tools = [t for t in tools if t["name"] in METHODS and METHODS[t["name"]][1] == specialty]
        name = st.selectbox("Найти инструмент · русское / латинское название", [t["name"] for t in tools], format_func=lambda n:next(t["title"]+" · "+n for t in tools if t["name"]==n))
        tool = next(t for t in tools if t["name"] == name)
        st.caption(tool["description"])
        with st.expander("JSON Schema"):
            st.json(tool["inputSchema"])
        examples = {"bmi": {"weight_kg":70, "height_cm":175}, "gcs":{"eye":4,"verbal":5,"motor":6}, "egfr":{"age_years":40,"sex":"male","creatinine":1.0,"creatinine_unit":"mg/dL"}, "mean_arterial_pressure":{"systolic":120,"diastolic":80}, "shock_index":{"heart_rate":70,"systolic":120}, "pubmed_search_articles":{"query":"SOD1 protein", "maxResults":3}, "pubmed_fetch_articles":{"pmids":["20301392"]}}
        if source == "proteome":
            s = next(s for s in engine.snapshots() if s["gene"] == "SOD1")
            examples[name] = {"snapshot_id":s["snapshot_id"],"accession":s["accession"]}
        prefix = source + ":" + name + ":"
        if st.button("Загрузить учебный пример"):
            for k,v in examples.get(name, {}).items():
                st.session_state[prefix+k] = json.dumps(v) if isinstance(v,(list,dict)) else v
        args = {}
        for key, spec in tool["inputSchema"].get("properties", {}).items():
            if spec.get('anyOf'):
                # Optional[array/enum/number] из схем SDK: null означает
                # отсутствие поля, остальные варианты строятся обычной формой.
                variant=next((v for v in spec['anyOf'] if v.get('type')!='null'),{})
                spec={**spec,**variant}
            title = spec.get("title", key) + (" *" if key in tool["inputSchema"].get("required",[]) else "")
            widget_key = prefix+key
            if "enum" in spec:
                value = st.selectbox(title, spec["enum"], index=None, key=widget_key)
            elif spec.get("type") == "boolean":
                value = st.checkbox(title, key=widget_key)
            elif spec.get("type") in {"number","integer"}:
                value = st.number_input(title, value=None, step=1 if spec["type"]=="integer" else .1, key=widget_key)
            else:
                value = st.text_input(title, key=widget_key, help=spec.get("description"))
                if value and spec.get("type") in {"array","object"}:
                    try:
                        value = json.loads(value)
                    except json.JSONDecodeError:
                        st.warning("Поле требует JSON")
            if value is not None and value != "":
                args[key] = value
        if st.button("Выполнить через MCP", type="primary"):
            h = engine.harness()
            async def execute():
                await engine.register_tools(h, source)
                return await h.call(source+"."+name, args)
            try:
                with st.spinner("Вызов инструмента…"):
                    call = run(execute())
                h.complete()
                st.session_state.lab_result = {"call":call,"state":h.state,"action":{"source":source,"name":name,"args":args}}
            except Halt:
                st.session_state.lab_result = {"state":h.state,"action":{"source":source,"name":name,"args":clean(args,block_pii=False)}}
        if "lab_result" in st.session_state:
            result = st.session_state.lab_result
            status(result)
            if result["state"]["status"]=="WAITING_HUMAN":
                h=engine.harness(result["state"])
                decision=confirmation(h,"lab-"+h.state["run_id"])
                if decision is not None:
                    updated={"state":h.state,"action":result["action"]}
                    if decision:
                        action=result["action"]
                        async def resume():
                            await engine.register_tools(h,action["source"])
                            return await h.call(action["source"]+"."+action["name"],action["args"])
                        try:
                            with st.spinner("Выполняю разрешённый вызов…"):
                                updated["call"]=run(resume())
                            h.complete()
                        except Halt:
                            pass
                    st.session_state.lab_result=updated
                    st.rerun()
            if result.get("call") and result["state"]["status"]=="COMPLETED":
                tool_result(result["call"])
            with st.expander("Трасса лаборатории"):
                trace_view(result["state"]["run_id"])

elif page == "База знаний" and rag:
    st.subheader("Документы, версии и индекс")
    st.json(rag.manifest())
    for doc in rag.documents():
        with st.expander(doc["document_id"] + " · версия " + doc["version"]):
            st.json(doc)
    with st.expander("Все фрагменты"):
        st.json(rag.chunks())
    if st.button("Перестроить индекс · требуется подтверждение"):
        h = engine.harness()
        try:
            run(h.call("rag.build_index", {}))
        except Halt:
            pass
        st.session_state.index_state = h.state
    if "index_state" in st.session_state:
        h = engine.harness(st.session_state.index_state)
        status({"state":h.state})
        if h.state["status"] == "WAITING_HUMAN":
            decision = confirmation(h, "index")
            if decision:
                try:
                    with st.spinner("Перестроение индекса…"):
                        run(h.call("rag.build_index", {}))
                    h.complete()
                except Halt:
                    pass
            if decision is not None:
                st.session_state.index_state = h.state
                st.rerun()

elif page == "Трасса":
    st.subheader("Журнал выполнения harness")
    trace_view()
