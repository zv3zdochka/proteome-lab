"""Фильтр NOT. Итоги алгоритма не заменяют статистику предметного MCP."""
import json
import re
import sys

data = json.load(sys.stdin)
rows = data.get("annotations", [])
kept = [r for r in rows if "NOT" not in re.split(r"[|,]", r.get("qualifier", ""))]
print(json.dumps({"kept": len(kept), "excluded_not": len(rows) - len(kept), "valid": all(re.fullmatch(r"GO:\d{7}", r.get("goId", "")) for r in kept)}))
