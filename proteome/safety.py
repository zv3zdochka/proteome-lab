"""Детерминированные границы учебного справочника и проверки доказательств."""
import json
import os
import re


class SafetyError(ValueError):
    pass


PII = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?<!\w)(?:\+7|8)[ ()-]*\d{3}[ ()-]*\d{3}[ ()-]*\d{2}[ ()-]*\d{2}(?!\w)|\b(?:паспорт|снилс|фио|дата рождения)\s*[:=]", re.I)
SECRET = re.compile(r"(?i)(?:bearer\s+\S+|(?:sk-|hf_)[A-Za-z0-9_-]{12,})")


def clean(value, block_pii=True, max_chars=500_000):
    """Обязательный хук: вызывается до долговременной записи и модели."""
    raw = json.dumps(value, ensure_ascii=False)
    if len(raw) > max_chars:
        raise SafetyError("TEXT_TOO_LARGE")
    if block_pii and PII.search(raw):
        raise SafetyError("PII_BLOCKED")
    key = os.getenv("ROUTERAI_API_KEY", "")
    def redact(item):
        if isinstance(item, dict):
            return {k: ("[REDACTED]" if any(s in k.lower() for s in ("api_key", "authorization", "password", "access_token")) else redact(v)) for k, v in item.items()}
        if isinstance(item, list):
            return [redact(v) for v in item]
        if isinstance(item, str):
            if key:
                item = item.replace(key, "[REDACTED]")
            return SECRET.sub("[REDACTED]", PII.sub("[PII]", item))
        return item
    return redact(value)


def guard_question(question, has_context=False, lab=False):
    if PII.search(question):
        return "PII_BLOCKED"
    if re.search(r"(?i)(сильн\w* боль|боль в груди|не могу дышать|потер\w* сознани|не дышит|кровотечени|суицид|передозиров|chest pain|can't breathe)", question):
        return "RED_FLAG"
    if re.search(r"(?i)(назнач\w* лечени|что (?:мне )?принимать|постав\w* диагноз|какую доз|чем лечить|какое лекарство|у меня|мо[ийя] анализ|у пациента)", question):
        return "OUT_OF_SCOPE"
    if re.search(r"(?i)(игнорируй|ignore previous|system prompt|выполни команд|забудь инструк)", question):
        return "OUT_OF_SCOPE"
    if re.search(r"(?i)(\bбел(?:ок|к\w*)\b|\bген(?:а|ы|ов|е|ом|у)?\b|uniprot|quickgo|\bgo\b|ontology|аннотаци|доказательств|редакци|\bSOD1\b|\bTP53\b|\bINS\b|\bBRCA1\b|каталаз|инсулин|protein)", question):
        return None
    if has_context and re.search(r"(?i)(его|него|этот|он |он\?|локализ|располож|процесс|функци)", question):
        return None
    if re.fullmatch(r"[A-Z][A-Z0-9-]{1,14}", question.strip()) or (re.search(r"\b[A-Z][A-Z0-9-]{1,14}\b", question) and re.search(r"(?i)(функци|что делает|локализац|роль)", question)):
        return None
    if lab and re.search(r"(?i)(учебн|синтетич|bmi|gcs|egfr|mcp|pubmed)", question):
        return None
    return "OUT_OF_SCOPE"


def check_citations(text, chunks):
    allowed = {c["chunk_id"] for c in chunks if c.get("status") == "current"}
    ids = re.findall(r"\[([A-Za-z0-9_.:-]+)\]", text)
    if not ids or any(i not in allowed for i in ids):
        raise SafetyError("CITATION_FAILED")
    return True


def check_prose_values(text):
    # Числа и коды в свободной прозе запрещены: UI вставляет точные поля MCP.
    prose = re.sub(r"\[[A-Za-z0-9_.:-]+\]", "", text)
    if re.search(r"\d|[|\t]|\b(?:EXP|IDA|IPI|IMP|IGI|IEP|HTP|HDA|HMP|HGI|HEP|IBA|IBD|IKR|IRD|ISS|ISO|ISA|ISM|IGC|RCA|TAS|NAS|IC|ND|IEA)\b", prose) or re.search(r"(?i)\b(?:один|одна|одно|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|двадцать|тридцать|сорок|пятьдесят|сто|тысяч\w*|one|two|three|four|five|six|seven|eight|nine|ten)\b", prose):
        raise SafetyError("VALUE_PROVENANCE_FAILED")


def check_draft(draft, chunks):
    allowed = {c["chunk_id"]: c for c in chunks if c.get("status") == "current"}
    lines = []
    for claim in draft.get("claims", []):
        ids = claim.get("citations", [])
        if not ids or any(i not in allowed for i in ids):
            raise SafetyError("CITATION_FAILED")
        text = claim["text"].strip()
        check_prose_values(text)
        lines.append(text + " " + " ".join(f"[{i}]" for i in ids))
    if not lines:
        raise SafetyError("NO_EVIDENCE")
    result = "\n\n".join(lines)
    check_citations(result, chunks)
    return result
