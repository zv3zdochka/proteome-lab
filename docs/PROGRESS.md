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
