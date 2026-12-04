# Источники и происхождение

Исходный пользовательский код: папки `multiagent-main` и `med-2-main`. Из первой работы использованы предметная тема и подход к UniProt/QuickGO; из второй адаптированы калькуляторы, жизненный цикл MCP и идеи интерфейса. Исходные папки не изменялись. Лицензия на дальнейшее распространение всего проекта владельцем пока не назначена.

## Биологические данные

- [UniProt REST API](https://www.uniprot.org/help/api): reviewed human records SOD1/P00441, TP53/P04637, INS/P01308. Сохранены нужные поля и функции, без ненужных больших references/features. Точная редакция и UTC-время находятся в каждом JSON-снимке.
- [QuickGO API](https://www.ebi.ac.uk/QuickGO/api/index.html): до 25 исходных строк на белок, кроме NOT. Никакой выборкой нельзя обосновывать отсутствие других аннотаций. Метаданные сохраняют исходное число результатов, пагинацию, фильтр и усечение.
- [UniProt: условия использования](https://www.uniprot.org/help/license) и [Gene Ontology: лицензирование](https://geneontology.org/docs/go-citation-policy/) — исходные условия следует учитывать при распространении.

Документы — сокращённые учебные материалы. Новая/старая редакция правила оформления доказательств принадлежит команде; это не утверждение об исторических изменениях научных баз.

## Методики калькуляторов

- BMI: [CDC adult BMI categories](https://www.cdc.gov/bmi/adult-calculator/bmi-categories.html), масса/рост²; категории для взрослых от двадцати лет. В форме возраст не вводится, поэтому область применения указана явно в описании инструмента.
- eGFR: [NKF CKD-EPI Creatinine Equation 2021](https://www.kidney.org/ckd-epi-creatinine-equation-2021), [публикация](https://doi.org/10.1056/NEJMoa2102953). Перевод креатинина и коэффициенты выполняются кодом.
- GCS: [Glasgow Coma Scale](https://www.glasgowcomascale.org/what-is-gcs/). При невозможности оценить компонент не вводить выдуманный балл.
- MAP: [NCBI Bookshelf](https://www.ncbi.nlm.nih.gov/books/NBK538226/), приближённая формула ДАД+(САД−ДАД)/3.
- Shock index: [PubMed](https://pubmed.ncbi.nlm.nih.gov/5633129/), отношение ЧСС/САД.

Пороговые категории не создаются для методик, где эта версия не хранит соответствующую справочную таблицу.

## Протоколы и модель

- [MCP](https://modelcontextprotocol.io/) — реальные transports, initialize, tools/list, tools/call.
- [PubMed MCP / Glama](https://glama.ai/mcp/servers/cyanheads/pubmed-mcp-server), [исходный проект](https://github.com/cyanheads/pubmed-mcp-server) — внешний сервер третьего транспортного сценария. Не подменяет UniProt и GO в основном чате.
- [Agent Skills](https://agentskills.io/specification) — формат SKILL.md и официальный reference validator.
- [RouterAI](https://routerai.ru/docs/guides) — облачная генерация; [выбор провайдера](https://routerai.ru/docs/guides/overview/provider-selection).
- [multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small), MIT; ревизия `614241f622f53c4eeff9890bdc4f31cfecc418b3`. Веса загружаются отдельно и в Git не включены.
