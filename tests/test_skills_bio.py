import json
import pytest


def test_skills_catalog_execution_and_traversal():
    from proteome.skills import SkillCatalog
    skills = SkillCatalog()
    assert len(skills.catalog()) == 2
    assert "Нельзя" in skills.read_skill("inspect-go-evidence")["instructions"]
    result = skills.run_script("inspect-go-evidence", "validate_annotations.py", {"annotations": [{"goId": "GO:0000001", "qualifier": "NOT"}, {"goId": "GO:0000002", "qualifier": ""}]})
    assert result["kept"] == 1 and result["excluded_not"] == 1
    with pytest.raises(ValueError):
        skills.run_script("inspect-go-evidence", "../../app.py", {})


@pytest.mark.asyncio
async def test_bio_mcp_exact_two_and_provenance():
    from proteome.mcp_client import MCPRouter
    from pathlib import Path
    paths = list(Path("data/snapshots").glob("*.json"))
    snapshot = next(json.loads(p.read_text()) for p in paths if json.loads(p.read_text())["gene"] == "SOD1")
    router = MCPRouter()
    tools = await router.discover("proteome")
    assert {t["name"] for t in tools} == {"protein_lookup", "annotation_summary"}
    args = {"snapshot_id": snapshot["snapshot_id"], "accession": snapshot["accession"]}
    lookup = (await router.call("proteome", "protein_lookup", args))["result"]
    stats = (await router.call("proteome", "annotation_summary", args))["result"]
    assert lookup["accession"] == snapshot["accession"]
    assert stats["row_count"] == len(snapshot["annotations"])
    assert stats["snapshot_id"] == lookup["snapshot_id"]
    with pytest.raises(ValueError):
        await router.call("proteome", "protein_lookup", {"snapshot_id": "../../secret", "accession": "P00441"})
