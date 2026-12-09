"""Collect timings and selected business fields for one web request."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

_current: ContextVar[list[dict] | None] = ContextVar("execution_steps", default=None)


@contextmanager
def execution_trace():
    report = {"calls": []}
    token = _current.set(report["calls"])
    started = perf_counter()
    try:
        yield report
    finally:
        report["elapsed_ms"] = round((perf_counter() - started) * 1000, 2)
        _current.reset(token)


@contextmanager
def trace_call(tool: str, arguments: dict):
    calls = _current.get()
    entry = {"tool": tool, "arguments": arguments}
    if calls is None:
        yield entry
        return
    calls.append(entry)
    started = perf_counter()
    try:
        yield entry
    except BaseException as error:
        entry["status"] = "error"
        entry["result"] = {"錯誤類型": type(error).__name__}
        raise
    else:
        entry["status"] = "ok"
    finally:
        entry["elapsed_ms"] = round((perf_counter() - started) * 1000, 2)


def dinner_result(plan: dict) -> dict:
    dishes = plan.get("matched") or ([plan["closest"]] if plan.get("closest") else [])
    return {"菜色": [{"名稱": dish["name"], "缺料": dish.get("missing", [])} for dish in dishes],
            "公開食譜": len(plan.get("public_suggestions", []))}
