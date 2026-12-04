import os
import pytest

pytestmark=pytest.mark.skipif(not os.getenv("CLINICAL_SSE_URL"),reason="Нужен работающий сетевой MCP; проверяется внутри Compose")


@pytest.mark.asyncio
async def test_real_sse_five_calculators_and_boundaries():
    from proteome.mcp_client import MCPRouter
    router=MCPRouter()
    tools=await router.discover("sse")
    assert {t["name"] for t in tools}=={"bmi","gcs","egfr","mean_arterial_pressure","shock_index","list_calculators"}
    async def value(name,args): return (await router.call("sse",name,args))["result"]["value"]
    assert await value("bmi",{"weight_kg":70,"height_cm":175})==22.86
    assert await value("gcs",{"eye":4,"verbal":5,"motor":6})==15
    a={"age_years":40,"sex":"male","creatinine":1.0,"creatinine_unit":"mg/dL"}
    x=await value("egfr",a)
    assert 95<x<100
    assert x==await value("egfr",{**a,"creatinine":88.4,"creatinine_unit":"umol/L"})
    assert await value("mean_arterial_pressure",{"systolic":120,"diastolic":80})==93.33
    assert await value("shock_index",{"heart_rate":70,"systolic":120})==.58
    with pytest.raises(ValueError):
        await router.call("sse","mean_arterial_pressure",{"systolic":120,"diastolic":130})
