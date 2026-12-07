"""Streamlit: один интерфейс для справочника, MCP, базы и трассы."""
import asyncio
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
from proteome.storage import History

load_dotenv()
ROOT = Path(__file__).parent
DATA = Path(os.getenv("DATA_DIR", ROOT / "runtime"))
DATA.mkdir(parents=True, exist_ok=True)

SUPERSCRIPT_DIGITS = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")

MOLECULE_MARK = (
    '<svg viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="2" '
    'aria-hidden="true"><path d="m9 21 6-7m3-2 5-4m-5 7 6 6"/>'
    '<circle cx="7" cy="24" r="3"/><circle cx="16" cy="13" r="4"/>'
    '<circle cx="25" cy="6" r="3"/><circle cx="25" cy="23" r="3"/></svg>'
)

PAGES = {
    "Чат": ("chat", "chat_bubble", "Справочник по белкам человека"),
    "Фрагменты": ("evidence", "article", "Источники и совпадения для выбранного запроса"),
    "Лаборатория MCP": ("lab", "science", "Инструменты, учебные примеры и обмен сообщениями"),
    "База знаний": ("library", "layers", "Документы, версии и состояние индекса"),
    "Шаги выполнения": ("trace", "account_tree", "Действия, решения и причины остановки"),
}

st.set_page_config(page_title="Proteome Lab", page_icon="🧬", layout="wide")
st.html(ROOT / ".streamlit" / "workspace.css")


@st.cache_resource
def resources():
    rag = RAG(DATA)
    rag.build_index()
    return rag


history = History(DATA)
if "chat_id" not in st.session_state:
    chats = history.chats()
    st.session_state.chat_id = chats[0]["id"] if chats else history.new_chat()


def navigate(page):
    if page == "Лаборатория MCP":
        st.session_state.pop("lab_catalog", None)
    st.session_state.workspace_page = page


def select_dialog(chat_id):
    st.session_state.chat_id = chat_id
    st.session_state.pop("evidence_turn_id", None)
    st.session_state.pop("focus_chunk", None)
    navigate("Чат")


def new_dialog():
    select_dialog(history.new_chat())


def choose_evidence(turn_id, chunk_id):
    st.session_state.evidence_turn_id = turn_id
    st.session_state.focus_chunk = chunk_id
    navigate("Фрагменты")


page = st.session_state.get("workspace_page", "Чат")
page_id, page_icon, page_description = PAGES[page]
chat_id = st.session_state.chat_id
with st.sidebar:
    st.markdown(
        f'<div class="workspace-brand"><span class="brand-mark" aria-hidden="true">{MOLECULE_MARK}</span>'
        '<div><strong>Proteome Lab</strong><small>UniProt · Gene Ontology</small></div></div>',
        unsafe_allow_html=True,
    )
    st.button(
        "Новый диалог", icon=":material/add:", type="primary", width="stretch",
        key="new-dialog", on_click=new_dialog,
    )
    with st.container(key="workspace-nav"):
        for title, (slug, icon, _) in PAGES.items():
            st.button(
                title, icon=f":material/{icon}:", width="stretch", key=f"nav-{slug}",
                type="secondary" if page == title else "tertiary",
                on_click=navigate, args=(title,),
            )
    st.markdown('<div class="rail-label">История диалогов</div>', unsafe_allow_html=True)
    with st.container(height=220, border=False, key="dialog-history"):
        for chat in history.chats():
            cid = chat["id"]
            title = "Пустой диалог" if chat["title"] == "Новый диалог" else chat["title"]
            st.button(
                title, icon=":material/chat_bubble_outline:", key=f"dialog-{cid}",
                type="secondary" if cid == chat_id else "tertiary", width="stretch",
                on_click=select_dialog, args=(cid,), help=chat["title"] + " · " + cid[:8],
            )
    with st.popover("Настройки поиска", icon=":material/tune:", width="stretch"):
        top_k = st.slider("Число кандидатов top_k", 1, 15, SETTINGS["top_k"])
        threshold = st.slider("Порог cosine similarity", 0.0, 1.0, float(SETTINGS["threshold"]), .01)
        st.caption("Similarity показывает близость текстов.")
        filter_source = st.selectbox("Источник фрагментов", ["Все", "UniProt", "QuickGO", "GO Guide", "Учебная редакция команды"])
        filter_version = st.text_input("Версия фрагмента", help="Точное значение версии. Пустое поле оставляет все версии.")
        filter_status = st.selectbox("Статус фрагментов", ["Все", "current", "deprecated"])
        filter_aspects = st.multiselect("Аспект GO", ["molecular_function", "biological_process", "cellular_component"])
        st.caption("Модель · " + os.getenv("ROUTERAI_MODEL", "deepseek/deepseek-v4-flash"))
    st.markdown(
        '<p class="rail-note">Учебный справочник. Не для диагностики и лечения.</p>',
        unsafe_allow_html=True,
    )

filters = {
    "source": None if filter_source == "Все" else filter_source,
    "version": filter_version or None,
    "status": None if filter_status == "Все" else filter_status,
    "aspects": filter_aspects,
}
st.markdown(
    f'<header class="workspace-heading workspace-{page_id}">'
    f'<div><h1>{page}</h1><p>{page_description}</p></div></header>',
    unsafe_allow_html=True,
)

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
        st.caption(descriptions.get(state["stop_reason"], "Ответ не сформирован. Смотрите причину в разделе «Шаги выполнения»."))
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
        st.caption("Запусков пока нет")
        return
    path = paths[0] if run_id else st.selectbox("Запуск", paths, format_func=lambda p:p.stem)
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    columns = {
        "step": "Шаг",
        "actor": "Компонент",
        "tool": "Действие",
        "permission": "Разрешение",
        "duration": st.column_config.NumberColumn("Время, с", format="%.3f"),
        "stop_reason": "Причина остановки",
    }
    st.dataframe(
        [{key: row.get(key) for key in columns} for row in rows],
        hide_index=True, column_config=columns,
    )
    st.markdown(
        '<p class="trace-scroll-note">Таблицу можно прокручивать по горизонтали.</p>',
        unsafe_allow_html=True,
    )
    with st.expander("Подробные аргументы и результаты"):
        st.json(rows)
    st.download_button("Скачать JSONL", path.read_text(), file_name=path.name, mime="application/x-ndjson", key="dl-"+path.stem)


def show_chat():
    turns = history.turns(chat_id)
    waiting = any(t["result"]["state"]["status"] == "WAITING_HUMAN" for t in turns)
    question = st.chat_input("Вопрос о белке человека или Gene Ontology", disabled=rag is None or waiting)
    with st.container(key="conversation"):
        if not turns and not question:
            st.markdown(
                f"""<div class="chat-welcome">
                <span class="welcome-mark" aria-hidden="true">{MOLECULE_MARK}</span>
                <h2>Что хотите узнать о белке?</h2>
                <p>Спросите о функции, локализации или аннотациях Gene Ontology.
                Ответ будет связан с найденными источниками.</p>
                <div class="example-prompt">Например: «Какую функцию выполняет SOD1?»</div>
                </div>""",
                unsafe_allow_html=True,
            )
        for turn in turns:
            with st.chat_message("user"):
                st.write(turn["question"])
            result = turn["result"]
            with st.chat_message("assistant", avatar=":material/hub:"):
                state = result["state"]
                if state["status"] == "COMPLETED":
                    answer = result["answer"]
                    citation_pattern = r"\[([A-Za-z0-9_.:-]+)\]"
                    citations = list(dict.fromkeys(re.findall(citation_pattern, answer)))
                    citation_numbers = {cid: i for i, cid in enumerate(citations, 1)}
                    numbered_answer = re.sub(citation_pattern, lambda match: str(citation_numbers[match[1]]).translate(SUPERSCRIPT_DIGITS), answer)
                    st.markdown(numbered_answer)
                    if citations:
                        with st.expander(f"Фрагменты ответа · {len(citations)}", icon=":material/article:"):
                            for cid, number in citation_numbers.items():
                                st.button(
                                    f"Открыть фрагмент {number} · {cid}", key=f"cite-{turn['id']}-{cid}",
                                    type="tertiary", icon=":material/arrow_outward:",
                                    on_click=choose_evidence, args=(turn["id"], cid),
                                )
                    calls = result.get("tool_results", [])
                    if calls:
                        with st.expander(f"Данные MCP · {len(calls)}", icon=":material/science:"):
                            for call in calls:
                                st.markdown(f"**{call['name']}**")
                                tool_result(call)
                    with st.container(key=f"reply-status-{turn['id']}"):
                        status(result)
                else:
                    status(result)
                if state["status"] == "WAITING_HUMAN":
                    h = engine.harness(state)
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
        if question:
            with st.chat_message("user"):
                st.write(clean(question, block_pii=False))
            previous = next((t["result"].get("accession") for t in reversed(turns) if t["result"]["state"]["status"] == "COMPLETED"), None)
            request = {"previous_accession": previous, "top_k": top_k, "threshold": threshold, "filters": filters}
            with st.chat_message("assistant", avatar=":material/hub:"):
                with st.spinner("Ищу доказательства и выполняю проверки…"):
                    result = run(engine.run(question, **request))
            result["request"] = request
            history.save_turn(chat_id, question, result)
            st.rerun()


def show_evidence():
    turns = history.turns(chat_id)
    if not turns:
        st.info("Сначала отправьте вопрос в чате. Здесь появятся найденные фрагменты.")
        return

    questions = {t["id"]: t["question"] for t in turns}
    ids = list(questions)
    chosen = st.session_state.get("evidence_turn_id")
    index = ids.index(chosen) if chosen in ids else len(ids) - 1
    selected_id = st.selectbox(
        "Результат запроса", ids, index=index,
        format_func=lambda tid: questions[tid][:100] + " · " + str(tid),
        key=f"evidence-picker-{chat_id}-{chosen}",
    )
    result = next(t["result"] for t in turns if t["id"] == selected_id)
    search = result.get("search", {})
    candidates = search.get("candidates", [])
    tool_evidence = [e for e in result.get("evidence", []) if e["chunk_id"].startswith("tool-")]
    focus = st.session_state.get("focus_chunk") if chosen == selected_id else None
    st.caption(f"Кандидатов: {len(candidates)} · Принято: {len(search.get('accepted', []))}")
    if not candidates and not tool_evidence:
        st.info("Для этого запроса нет найденных фрагментов.")
    for chunk in sorted([*candidates, *tool_evidence], key=lambda item: item["chunk_id"] != focus):
        cid = chunk["chunk_id"]
        with st.expander(f'{chunk.get("source_name", "")} · {cid}', expanded=cid == focus):
            score = chunk.get("score", "MCP")
            st.caption(f'Версия: {chunk.get("version")} · Статус: {chunk["status"]} · Similarity: {score}')
            if chunk.get("excluded_reason"):
                st.warning(chunk["excluded_reason"])
            if cid == focus:
                st.success("Выбранный фрагмент ответа")
            st.write(chunk["text"])
            if chunk.get("source_url", "").startswith("https://"):
                st.link_button("Открыть источник", chunk["source_url"], key="src-" + cid)
    with st.expander("Ход работы запроса", icon=":material/account_tree:"):
        trace_view(result["state"]["run_id"])


if page == "Чат":
    show_chat()
elif page == "Фрагменты":
    show_evidence()

elif page == "Лаборатория MCP":
    labels = {"sse": "Калькуляторы · SSE", "proteome": "Proteome · SSE", "pubmed": "PubMed"}
    if "lab_catalog" not in st.session_state:
        async def load_catalog(source):
            h = engine.harness()
            try:
                tools = await engine.register_tools(h, source)
                h.complete()
                return [{**tool, "source": source} for tool in tools], None
            except Halt:
                return [], h.state["stop_reason"]

        async def load_catalogs():
            return await asyncio.gather(*(load_catalog(source) for source in labels))

        with st.spinner("Подключаю инструменты MCP…"):
            st.session_state.lab_catalog = run(load_catalogs())

    tools = {}
    for source, (catalog, error) in zip(labels, st.session_state.lab_catalog):
        if error:
            st.warning(f"{labels[source]}: {error}. Откройте лабораторию снова для повторной попытки.")
        tools.update({(source, tool["name"]): tool for tool in catalog})

    if tools:
        form_column, result_column = st.columns([1, 1], gap="medium")
        with form_column, st.container(border=True, key="lab-form"):
            st.subheader("Параметры вызова")
            def tool_label(key):
                title = tools[key]["title"]
                name = key[1]
                display = f"{title} · {name}" if title != name else name
                return f"{display} · {labels[key[0]]}"

            source, name = st.selectbox("Найти инструмент · русское / латинское название", list(tools), format_func=tool_label)
            tool = tools[source, name]
            if source == "sse":
                st.caption("Используйте вымышленные учебные данные.")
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
        with result_column, st.container(border=True, key="lab-result"):
            st.subheader("Результат")
            result = st.session_state.get("lab_result")
            if result and (result["action"]["source"], result["action"]["name"]) == (source, name):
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
                with st.expander("Шаги выполнения вызова"):
                    trace_view(result["state"]["run_id"])
            else:
                st.caption("Выберите инструмент и выполните вызов. Здесь появятся результат и пакеты MCP.")


elif page == "База знаний" and rag:
    with st.container(border=True, key="library-docs"):
        st.subheader("Документы")
        titles = {"go-guide": "Справочник Gene Ontology", "handbook": "Справочник по белкам"}
        for doc in rag.documents():
            title = titles.get(doc["document_id"], doc["document_id"])
            with st.expander(f'{title} · версия {doc["version"]}', icon=":material/description:"):
                st.json(doc)
        with st.expander("Все фрагменты", icon=":material/article:"):
            st.json(rag.chunks())
    with st.container(border=True, key="library-index"):
        st.subheader("Поисковый индекс")
        st.caption("Обычный поиск использует готовый индекс. Ручная пересборка нужна для обслуживания и демонстрации подтверждения.")
        with st.expander("Состояние индекса", icon=":material/database:"):
            st.json(rag.manifest())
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

elif page == "Шаги выполнения":
    trace_view()
