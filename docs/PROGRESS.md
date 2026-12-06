# Ход реализации

План: docs/PLAN.md. Исходное ТЗ: согласованный план в чате.

Pre-flight: MCP возвращает структурированные данные; harness единственный исполнитель; RAG отдаёт список допущенных фрагментов; UI не генерирует ответы самостоятельно.

Ruling: отдельный новый Git-репозиторий по указанному пользователем пути обеспечивает изоляцию; worktree родительского Camera не нужен.
Ruling: системный python3.12 неисправен (stdlib /install отсутствует); окружение создано bundled Python 3.12.

Task 1: complete — real stdio MCP tests passed, Docker CPU image built; services running.
Task 2: complete — real E5 embedding and Qdrant index built; 3 source documents, 3 snapshots.
Task 3: complete — policy, ask, PII, trace and limits covered by tests.
Task 4: complete — two bio tools and two skills validated; live RouterAI RAG MCP dialog passed.
Task 5: in progress — UI opens in real Chromium; interaction checks pending.
Ruling: skills-ref 0.1.1 publishes agentskills executable; scripts/skills-ref is a transparent alias to the same official CLI, not an alternative validator.
Ruling: use qdrant-client 1.17.1 with server 1.17.0 to remove actual compatibility warning.
Ruling: CPU PyTorch is installed explicitly; default Linux wheel unnecessarily pulled CUDA.

Final review: independent read-only review completed. Important findings fixed with regression tests: mutable search replay, active snapshots/subject identity, full evidence-code/table guard, correct GO provenance, lab ask resume, safe aggregate cache artifacts. PubMed cache now survives Streamlit reruns.
Final: fixed privacy hook before external cache — test_external_pii_is_rejected_before_cache RED→GREEN.
Final: fixed verification collection isolation — test_verification_index_does_not_replace_application_index RED→GREEN.
Final: fixed duplicate formatted chat labels reverting selected history — test_new_chat_and_two_messages_stay_in_same_history RED→GREEN. Callback and unique visible chat identifiers keep conversations distinct.
Ruling: synchronous operations use a dedicated executor and cooperative publication deadline; an already-sent remote write cannot be undone. After timeout no answer is published. This limitation is documented.
Ruling: skills instructions are passed to domain agents after level-2 loading, not only recorded in trace; coordinator sees level-1 catalog.

Task 5: complete — 10/10 real Chromium scenarios passed (RouterAI chat, guard, stdio/SSE/PubMed, cache, ask/deny, trace, persistent history).
Task 6: in progress — 30 tests pass inside Docker; 7/7 real questions pass; final restart check and reports pending.

Final: restart audit reproduced upstream Qdrant 1.17.0 WAL replay defect (#8455). Preserved volume in runtime/qdrant-before-patch.tgz; upgraded server to 1.17.1 (same SDK), added readiness dependency. Original data retained, no volume reset. Reference: https://github.com/qdrant/qdrant/releases/tag/v1.17.1

Task 6: complete — 30/30 Docker tests; 7/7 live questions; 6/6 API/model/protocol checks; 10/10 Chromium scenarios. Qdrant patched to 1.17.1; restart retained 9 chats, 12 turns, 19 chunks and identical manifest, index reused. Secret scan passed.

## Исправления по повторному аудиту, 2026-12-06
Авторизация: пользователь попросил устранить все несоответствия и проверить сам чат.
- PII_BLOCKED: исходный вопрос не записывается в SQLite или заголовок; поля PII скрываются целиком.
- source.snapshot журналируется, ask возобновляет неизменные аргументы.
- Общая терминология GO и служебное ID не считаются геном; добавлен справочный корпус GO.
- Аспект управляет поиском и MCP; только row_ids принятых фрагментов допускаются в таблицы/сводку.
- claims требуют точной цитаты supports, затем независимого LLM verify. Числа/коды остаются в MCP-карточках.
- Действующие и устаревшие кандидаты ищутся раздельно.
- Индексация создаёт staging generation; активирует атомарный manifest после checkpoint; активный снимок задан явно.
- MCP ошибки сохраняют очищенный текст и фактические пакеты.
- Цитаты выбирают исходный запрос и фрагмент; добавлены мобильные вкладки и фильтры.
- Повторная проверка нашла настройки reuse и A→B→A; оба случая покрыты регрессиями.

Повторная приёмка: 45 Docker-тестов, 44 + 1 skipped на хосте, 7/7 обязательных вопросов, 13/13 расширенных живых сценариев, 6/6 API/модель/протокол, 12/12 Chromium. Артефакты и ограничения обновлены в TEST_REPORT.
