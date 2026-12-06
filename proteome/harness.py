"""Один исполнитель для UI, агентов, скриптов и MCP. Состояние переживает ask."""
import hashlib
import inspect
import json
import time
import uuid
import contextvars
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from proteome.safety import clean, SafetyError
from proteome.mcp_client import strict_schema
from proteome.operation import Operation,CURRENT

ROOT = Path(__file__).resolve().parents[1]


class Halt(Exception):
    pass


class Harness:
    def __init__(self, data_dir, policy=None, state=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.policy = policy if policy is not None else yaml.safe_load((ROOT / "config/permissions.yaml").read_text())
        self.state = state or {"run_id": uuid.uuid4().hex, "status": "RUNNING", "step": 0, "tools": 0, "llm": 0, "active_seconds": 0, "cache": {}, "pending": None, "approval": None, "stop_reason": None}
        self.registry = {}
        self.trace_path = self.data_dir / "traces" / (self.state["run_id"] + ".jsonl")
        self.trace_path.parent.mkdir(exist_ok=True)
        self.artifacts = self.trace_path.with_suffix(".artifacts")
        self.artifacts.mkdir(exist_ok=True)
        self.started=time.monotonic()
        self.previous_seconds=self.state['active_seconds']

    def register(self, name, schema, function, actor="harness", kind="internal"):
        self.registry[name] = (strict_schema(schema), function, actor, kind)

    def save(self):
        target = self.trace_path.with_suffix(".state.json")
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(clean(self.state, max_chars=1_100_000), ensure_ascii=False), encoding="utf-8")
        temp.replace(target)

    def record(self, name, args, result, actor, permission, duration=0):
        self.state["step"] += 1
        row = {"run_id": self.state["run_id"], "step": self.state["step"], "timestamp": time.time(), "actor": actor, "tool": name, "arguments": args, "result": result, "permission": permission, "duration": round(duration, 3), "stop_reason": self.state["stop_reason"]}
        with self.trace_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(clean(row, block_pii=False, max_chars=1_100_000), ensure_ascii=False) + "\n")
        self.save()

    def stop(self, reason, actor="harness", name="stop", args=None):
        self.state.update(status="WAITING_HUMAN" if reason == "PERMISSION_REQUIRED" else "STOPPED", stop_reason=reason, stop_actor=actor, stop_step=self.state["step"] + 1)
        self.record(name, args or {}, {"status": "stopped"}, actor, "blocked")
        raise Halt(reason)

    def approve(self, accepted):
        if self.state["status"] != "WAITING_HUMAN" or not self.state["pending"]:
            raise ValueError("Нет ожидающего действия")
        if not accepted:
            self.stop("PERMISSION_DENIED", name=self.state["pending"]["name"])
        self.state.update(approval=self.state["pending"]["key"], pending=None, status="RUNNING", stop_reason=None)
        self.save()

    async def call(self, name, args):
        self.state['active_seconds']=self.previous_seconds+time.monotonic()-self.started
        if self.state["status"] != "RUNNING":
            raise Halt(self.state["stop_reason"])
        if name not in self.registry:
            self.stop("UNKNOWN_TOOL", name=name)
        schema, fn, actor, kind = self.registry[name]
        try:
            safe_args = clean(args)
        except SafetyError as e:
            self.stop(str(e), actor, name)
        if not Draft202012Validator(schema).is_valid(safe_args):
            self.stop("INVALID_ARGUMENTS", actor, name)
        key = hashlib.sha256(json.dumps([name, safe_args], sort_keys=True).encode()).hexdigest()
        if key in self.state["cache"]:
            cached = self.state["cache"][key]
            if isinstance(cached,dict) and set(cached)=={"artifact"}:
                if not __import__("re").fullmatch(r"[a-f0-9]{64}\.json",cached["artifact"]):
                    self.stop("INVALID_STATE")
                return clean(json.loads((self.artifacts / cached["artifact"]).read_text()))
            return cached  # совместимость с трассами до выделения артефактов
        if self.state["step"] >= 24 or self.state["active_seconds"] >= 120 or (kind == "tool" and self.state["tools"] >= 10) or (kind == "llm" and self.state["llm"] >= 8):
            self.stop("STEP_LIMIT", actor, name)
        permission = self.policy.get(name, "deny")
        if permission == "deny" or permission not in {"allow", "ask"}:
            self.stop("PERMISSION_DENIED", actor, name)
        if permission == "ask" and self.state["approval"] != key:
            self.state["pending"] = {"name": name, "arguments": safe_args, "key": key}
            self.stop("PERMISSION_REQUIRED", actor, name, safe_args)
        if self.state["approval"] == key:
            self.state["approval"] = None
        start = time.monotonic()
        operation=Operation(start+max(.01,120-self.state['active_seconds']))
        token=CURRENT.set(operation)
        if kind in {"tool", "llm"}:
            self.state["tools" if kind == "tool" else "llm"] += 1
        try:
            # Блокирующие encoder/HTTP/скрипты выполняются в рабочем потоке.
            import asyncio
            remaining = max(.01, 120 - self.state["active_seconds"])
            async with asyncio.timeout(remaining):
                if inspect.iscoroutinefunction(fn):
                    result = await fn(safe_args)
                else:
                    executor = ThreadPoolExecutor(max_workers=1)
                    try:
                        ctx=contextvars.copy_context()
                        result = await asyncio.get_running_loop().run_in_executor(executor, ctx.run,fn,safe_args)
                    finally:
                        executor.shutdown(wait=False, cancel_futures=True)
            result = clean(result)
        except SafetyError as e:
            self.state["active_seconds"] += time.monotonic() - start
            self.stop(str(e), actor, name)
        except TimeoutError:
            operation.cancel()
            self.state["active_seconds"] += time.monotonic() - start
            self.stop("EXTERNAL_TIMEOUT", actor, name)
        except ValueError as error:
            self.state["active_seconds"] += time.monotonic() - start
            if getattr(error,'details',None):
                self.state['error_details']=clean(error.details)
            self.stop("INVALID_ARGUMENTS", actor, name)
        except Exception:
            self.state["active_seconds"] += time.monotonic() - start
            # Не записываем сырой exception: он может содержать URL с секретом/PII.
            self.stop("TOOL_ERROR", actor, name)
        finally:
            CURRENT.reset(token)
        duration = time.monotonic() - start
        self.state["active_seconds"] += duration
        if self.state["active_seconds"] > 120:
            self.stop("STEP_LIMIT", actor, name)
        artifact = key + ".json"
        (self.artifacts / artifact).write_text(json.dumps(result,ensure_ascii=False),encoding="utf-8")
        self.state["cache"][key] = {"artifact":artifact}
        trace_result = {"artifact":artifact,"status":"stored"} if len(json.dumps(result))>100_000 else result
        self.record(name, safe_args, trace_result, actor, permission, duration)
        return result

    def complete(self):
        self.state.update(status="COMPLETED", stop_reason=None)
        self.save()
