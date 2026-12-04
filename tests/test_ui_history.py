from pathlib import Path
from unittest.mock import patch
from streamlit.testing.v1 import AppTest


def test_new_chat_and_two_messages_stay_in_same_history(tmp_path,monkeypatch):
    monkeypatch.setenv("DATA_DIR",str(tmp_path))
    class Rag:
        def __init__(self,*args): pass
        def build_index(self,*args,**kwargs): return {"status":"ready"}
    with patch("proteome.rag.RAG",Rag):
        app=AppTest.from_file(str(Path(__file__).resolve().parents[1]/"app.py"),default_timeout=15).run()
        next(b for b in app.button if b.label=="Новый диалог").click().run()
        cid=app.session_state["chat_id"]
        app.chat_input[0].set_value("Какая сегодня погода?").run()
        assert not app.exception
        assert app.session_state["chat_id"]==cid
        app.chat_input[0].set_value("У меня сильная боль в груди").run()
        assert not app.exception
        assert app.session_state["chat_id"]==cid
        from proteome.storage import History
        db=History(tmp_path)
        assert len(db.chats())==2
        assert len(db.turns(cid))==2
        assert len(app.chat_message)==4
