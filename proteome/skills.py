"""Два уровня загрузки skills; ограниченный запуск разрешённых scripts."""
import json
import re
import subprocess
import sys
from pathlib import Path
import yaml
from proteome.safety import clean

ROOT = Path(__file__).resolve().parents[1] / "skills"
SCRIPTS = {"build-protein-evidence": "validate_protein.py", "inspect-go-evidence": "validate_annotations.py"}


class SkillCatalog:
    def scan(self):
        return sorted(name for name in SCRIPTS if (ROOT / name / "SKILL.md").is_file())

    def catalog(self):
        result = []
        for name in self.scan():
            text = (ROOT / name / "SKILL.md").read_text()
            meta = yaml.safe_load(text.split("---", 2)[1])
            result.append({"name": meta["name"], "description": meta["description"]})
        return clean(result)

    def read_skill(self, name):
        if name not in SCRIPTS:
            raise ValueError("Неизвестный skill")
        return clean({"name": name, "instructions": (ROOT / name / "SKILL.md").read_text()})

    def run_script(self, name, script, payload):
        if name not in SCRIPTS or script != SCRIPTS[name]:
            raise ValueError("Скрипт не разрешён")
        trusted=ROOT.resolve()
        raw=ROOT/name/"scripts"/script
        for component in (ROOT/name,ROOT/name/"scripts",raw):
            if component.is_symlink():
                raise ValueError("Символические ссылки запрещены")
        root = (ROOT / name / "scripts").resolve()
        target = raw.resolve()
        if not target.is_relative_to(trusted):
            raise ValueError("Путь вне skills")
        if target.parent != root or target.is_symlink() or not target.is_file():
            raise ValueError("Путь вне scripts")
        process = subprocess.run([sys.executable, "-I", str(target)], input=json.dumps(clean(payload)), capture_output=True, text=True, timeout=5, cwd=root)
        if process.returncode or len(process.stdout) > 100_000:
            raise ValueError("Скрипт отклонил данные")
        return clean(json.loads(process.stdout))
