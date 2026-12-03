import pytest


@pytest.mark.asyncio
async def test_stdio_protocol_and_invalid_arguments():
    from proteome.mcp_client import MCPRouter
    router = MCPRouter()
    tools = await router.discover("stdio")
    assert {t["name"] for t in tools} == {"bmi", "gcs", "egfr", "list_calculators"}
    call = await router.call("stdio", "bmi", {"weight_kg": 70, "height_cm": 175})
    assert call["result"]["value"] == 22.86
    packets = call["packets"]
    req = next(p["message"] for p in packets if p["direction"] == "out" and p["message"].get("method") == "tools/call")
    assert any(p["direction"] == "in" and p["message"].get("id") == req["id"] for p in packets)
    with pytest.raises(ValueError):
        await router.call("stdio", "bmi", {"weight_kg": 70, "height_cm": 0})
    with pytest.raises(ValueError):
        await router.call("stdio", "bmi", {"weight_kg": 70, "height_cm": 175, "extra": 1})


@pytest.mark.asyncio
async def test_unknown_source_and_tool():
    from proteome.mcp_client import MCPRouter
    router = MCPRouter()
    with pytest.raises(ValueError):
        await router.discover("unknown")
    with pytest.raises(ValueError):
        await router.call("stdio", "unknown", {})
