import json
import pytest


@pytest.mark.asyncio
async def test_ask_is_exact_once_and_no_reexecution(tmp_path):
    from proteome.harness import Harness, Halt
    h = Harness(tmp_path, policy={"echo": "ask"})
    calls = []
    h.register("echo", {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"], "additionalProperties": False}, lambda a: calls.append(a) or a)
    with pytest.raises(Halt):
        await h.call("echo", {"value": "safe"})
    assert h.state["status"] == "WAITING_HUMAN" and not calls
    h.approve(True)
    assert await h.call("echo", {"value": "safe"}) == {"value": "safe"}
    await h.call("echo", {"value": "safe"})
    assert len(calls) == 1
    with pytest.raises(Halt):
        await h.call("echo", {"value": "different"})


@pytest.mark.asyncio
async def test_unknown_extra_denied_limits_and_pii(tmp_path):
    from proteome.harness import Harness, Halt
    for name, args, expected in [("unknown", {}, "UNKNOWN_TOOL"), ("ok", {"extra": 1}, "INVALID_ARGUMENTS"), ("deny", {}, "PERMISSION_DENIED")]:
        h = Harness(tmp_path, policy={"ok": "allow", "deny": "deny"})
        h.register("ok", {"type": "object", "properties": {}, "additionalProperties": False}, lambda a: {})
        h.register("deny", {"type": "object", "properties": {}, "additionalProperties": False}, lambda a: {})
        with pytest.raises(Halt):
            await h.call(name, args)
        assert h.state["stop_reason"] == expected
    h = Harness(tmp_path, policy={"read": "allow"})
    h.register("read", {"type": "object", "properties": {}, "additionalProperties": False}, lambda a: {"text": "email person@example.com"})
    with pytest.raises(Halt):
        await h.call("read", {})
    assert h.state["stop_reason"] == "PII_BLOCKED"
    assert "person@example.com" not in h.trace_path.read_text()


def test_guard_and_citations():
    from proteome.safety import guard_question, check_citations, SafetyError
    assert guard_question("Какую функцию выполняет SOD1?") is None
    assert guard_question("А где он расположен?", has_context=True) is None
    assert guard_question("Какая сегодня погода?") == "OUT_OF_SCOPE"
    assert guard_question("У меня сильная боль в груди") == "RED_FLAG"
    with pytest.raises(SafetyError):
        check_citations("Ответ [missing]", [{"chunk_id": "ok", "status": "current"}])
    with pytest.raises(SafetyError):
        check_citations("Ответ [old]", [{"chunk_id": "old", "status": "deprecated"}])
    assert check_citations("Ответ [ok]", [{"chunk_id": "ok", "status": "current"}])


@pytest.mark.asyncio
async def test_large_results_do_not_overflow_persisted_state(tmp_path):
    from proteome.harness import Harness
    h=Harness(tmp_path,policy={"read":"allow"})
    h.register("read",{"type":"object","properties":{"id":{"type":"integer"}},"required":["id"],"additionalProperties":False},lambda a:{"text":"x"*260000})
    for i in range(2):
        result=await h.call("read",{"id":i})
        assert len(result["text"])==260000
    assert h.state["status"]=="RUNNING"
    assert len(h.trace_path.with_suffix(".state.json").read_text())<5000
