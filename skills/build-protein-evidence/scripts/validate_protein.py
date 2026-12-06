"""Детерминированная проверка принятого снимка. JSON stdin → JSON stdout."""
import json
import re
import sys

data = json.load(sys.stdin)
valid = bool(re.fullmatch(r"[A-Z0-9]{6,10}", data.get("accession", ""))) and data.get("organism") == "Homo sapiens" and bool(data.get("function") or data.get("annotations"))
print(json.dumps({"valid": valid, "accession": data.get("accession"), "source_version": data.get("source_version")}))
