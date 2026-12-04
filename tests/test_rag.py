import pytest


def test_chunking_versions_and_snapshot_paths(tmp_path):
    from proteome.rag import split_text, select_hits
    class Tokenizer:
        def encode(self, text, **kwargs): return text.split()
        def decode(self, tokens, **kwargs): return " ".join(tokens)
    text = " ".join("word" for _ in range(800))
    parts = split_text(text, Tokenizer())
    assert len(parts) == 3 and all(len(p.split()) <= 350 for p in parts)
    hits = [{"chunk_id": "old", "status": "deprecated", "score": .99}, {"chunk_id": "new", "status": "current", "score": .9}]
    accepted = select_hits(hits, .8)
    assert [c["chunk_id"] for c in accepted] == ["new"]
    assert hits[0]["excluded_reason"] == "Устаревшая редакция"


def test_chunking_keeps_annotation_rows_intact():
    from proteome.rag import split_text
    class Tokenizer:
        def encode(self, text, **kwargs): return text.split()
        def decode(self, tokens, **kwargs): return " ".join(tokens)
    rows = [f"GO:{i:07d} " + "term " * 24 + f"evidence-{i}" for i in range(25)]
    parts = split_text("\n".join(rows), Tokenizer(), size=100, overlap=20)
    for row in rows:
        assert any(row.strip() in p for p in parts)


def test_draft_rejects_numbers_and_fake_citations():
    from proteome.safety import check_draft, SafetyError
    chunks = [{"chunk_id": "u-current", "status": "current"}]
    with pytest.raises(SafetyError, match="VALUE_PROVENANCE"):
        check_draft({"claims": [{"text": "Есть 42 аннотации", "citations": ["u-current"]}]}, chunks)
    with pytest.raises(SafetyError, match="CITATION"):
        check_draft({"claims": [{"text": "Функция белка", "citations": ["fake"]}]}, chunks)
    assert "[u-current]" in check_draft({"claims": [{"text": "Функция белка", "citations": ["u-current"]}]}, chunks)
    assert check_draft({"claims": [{"text": "GO-аннотации показываются с источником.", "citations": ["u-current"]}]}, chunks)


def test_new_snapshot_supersedes_old_sections():
    from proteome.rag import resolve_active_sections
    docs=[{"sections":[{"accession":"P00441","snapshot_id":"old","retrieved_at":"2026-01-01","status":"current"},{"accession":"P00441","snapshot_id":"new","retrieved_at":"2026-02-01","status":"current"}]}]
    result=resolve_active_sections(docs)
    assert result[0]["sections"][0]["status"]=="deprecated"
    assert result[0]["sections"][0]["superseded_by_snapshot"]=="new"
    assert result[0]["sections"][1]["status"]=="current"


def test_verification_index_does_not_replace_application_index(tmp_path):
    from qdrant_client import QdrantClient
    from proteome.rag import RAG
    client=QdrantClient(":memory:")
    app=RAG(tmp_path/"application",client=client)
    check=RAG(tmp_path/"verification",client=client)
    assert app.collection!=check.collection
