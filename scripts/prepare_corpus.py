"""Разовая подготовка открытых исходных данных; не вызывается моделью."""
import json
from pathlib import Path
from proteome.sources import get_json, quickgo, make_snapshot, write_snapshot, snapshot_sections

root = Path(__file__).resolve().parents[1]
uniprot_sections, go_sections = [], []
guide_path=root/'data/documents/go-current.json'
if guide_path.exists():
    go_sections=[s for s in json.loads(guide_path.read_text())['sections'] if s.get('source_name')=='GO Guide']
for accession in ("P00441", "P04637", "P01308"):
    cached = [json.loads(p.read_text()) for p in (root / "data/snapshots").glob("*.json")]
    snapshot = next((s for s in cached if s["accession"] == accession), None)
    if snapshot is None:
        entry = get_json(f"https://rest.uniprot.org/uniprotkb/{accession}.json")
        snapshot = make_snapshot(entry, quickgo(accession))
    write_snapshot(root / "data/snapshots", snapshot)
    sections = snapshot_sections(snapshot)
    uniprot_sections.extend(s for s in sections if s['source_name']=='UniProt')
    go_sections.extend(s for s in sections if s['source_name']=='QuickGO')

policy = {"section": "Правило представления доказательств", "source_name": "Учебная редакция команды", "source_url": "local:proteome-handbook", "version": "2", "status": "current", "text": "Правило представления доказательств: каждая GO-аннотация показывается с evidence code, источником и qualifier. Отрицательные NOT-аннотации не включаются в положительную сводку. Число найденных аннотаций не определяет достоверность и полноту знания о белке.", "stable_id": "evidence-policy-v2", "supersedes": "evidence-policy-v1"}
uniprot_sections.append(policy)
uniprot_sections.append({"section": "Учебные методики MCP", "source_name": "Сокращённая справка команды", "source_url": "https://www.kidney.org/ckd-epi-creatinine-equation-2021", "version": "1", "status": "current", "text": "Калькуляторы работают только с вымышленными учебными примерами. ИМТ: масса в килограммах делится на квадрат роста в метрах; категории CDC для взрослых от двадцати лет. СКФ: методика CKD-EPI Creatinine Equation, редакция 2021, единицы и коэффициенты возвращает MCP. GCS суммирует наблюдаемые компоненты. MAP и shock index демонстрируют детерминированный расчёт. Методики и ссылки доступны через list_calculators. Результаты не являются назначениями лечения."})
old = {**policy, "version": "1", "status": "deprecated", "stable_id": "evidence-policy-v1", "superseded_by": "evidence-policy-v2", "text": "Правило представления доказательств, устаревшая учебная редакция: GO-аннотации показываются общей сводкой без обязательного evidence code и qualifier. Это вымышленная предыдущая редакция учебного справочника команды, а не историческая версия UniProt или GO."}
old.pop("supersedes", None)
for name, doc_id, version, sections in [("handbook-current.json", "handbook", "2", uniprot_sections), ("go-current.json", "go-guide", "1", go_sections), ("handbook-old.json", "handbook", "1", [old])]:
    (root / "data/documents" / name).write_text(json.dumps({"document_id": doc_id, "version": version, "sections": sections}, ensure_ascii=False, indent=2), encoding="utf-8")
print("Подготовлены три документа и три исходных снимка")
