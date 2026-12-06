"""История диалогов в SQLite; ключи и сырые ошибки сюда не попадают."""
import json
import sqlite3
import time
import uuid
from pathlib import Path
from proteome.safety import clean


class History:
    def __init__(self, directory):
        Path(directory).mkdir(parents=True, exist_ok=True)
        self.path = Path(directory) / "history.sqlite3"
        with self.connect() as db:
            db.executescript("CREATE TABLE IF NOT EXISTS chats(id TEXT PRIMARY KEY, title TEXT, created REAL); CREATE TABLE IF NOT EXISTS turns(id INTEGER PRIMARY KEY, chat_id TEXT, question TEXT, result TEXT, created REAL);")
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db
    def new_chat(self):
        cid = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO chats VALUES(?,?,?)", (cid, "Новый диалог", time.time()))
        return cid
    def chats(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM chats ORDER BY created DESC")]
    def turns(self, cid):
        with self.connect() as db:
            return [{**dict(r), "result": json.loads(r["result"])} for r in db.execute("SELECT * FROM turns WHERE chat_id=? ORDER BY id", (cid,))]
    def save_turn(self, cid, question, result, turn_id=None):
        # Заблокированный ввод не сохраняется даже частично и не становится title.
        if result.get("state",{}).get("stop_reason")=="PII_BLOCKED":
            question="[Ввод заблокирован: персональные данные]"
        question = clean(question, block_pii=False)
        result = clean(result,max_chars=4_000_000)
        with self.connect() as db:
            if turn_id:
                db.execute("UPDATE turns SET result=? WHERE id=? AND chat_id=?", (json.dumps(result, ensure_ascii=False), turn_id, cid))
            else:
                db.execute("INSERT INTO turns(chat_id,question,result,created) VALUES(?,?,?,?)", (cid, question, json.dumps(result, ensure_ascii=False), time.time()))
                db.execute("UPDATE chats SET title=? WHERE id=? AND title='Новый диалог'", (question[:55], cid))
