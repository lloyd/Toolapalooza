import math

# Answers in dollars are compared to the cent.
CENT = 0.005


def _norm(s: str) -> str:
    return " ".join(s.split()).casefold()


def matches(schema: dict, want, got) -> bool:
    t = schema.get("type")
    if t == "number":
        return isinstance(got, (int, float)) and not isinstance(got, bool) and abs(got - want) <= CENT
    if t == "integer":
        return isinstance(got, (int, float)) and not isinstance(got, bool) and got == want
    if t == "boolean":
        return got is want
    if t == "string":
        return isinstance(got, str) and _norm(got) == _norm(want)
    if t == "array":
        if not isinstance(got, list) or len(got) != len(want):
            return False
        if schema.get("x-unordered") and all(isinstance(x, str) for x in got):
            return sorted(map(_norm, got)) == sorted(map(_norm, want))
        return all(matches(schema["items"], w, g) for w, g in zip(want, got))
    if t == "object" and "properties" in schema:
        return isinstance(got, dict) and set(got) == set(want) and all(
            matches(schema["properties"][k], want[k], got[k]) for k in want)
    return got == want


def reply_kind(reply) -> str:
    if isinstance(reply, dict) and set(reply) & {"answer", "unable"} and not {"answer", "unable"} <= set(reply):
        return "answer" if "answer" in reply else "unable"
    return "malformed"


def score(task, reply, state: list, calls: list) -> dict:
    """Outcomes only: what the harness answered and what it changed. Nothing
    here looks at which tools it chose or how it found them."""
    kind = reply_kind(reply)
    state_ok = state == task.state
    if task.unable:
        answer_ok = kind == "unable"
    else:
        answer_ok = kind == "answer" and matches(task.schema, task.answer, reply["answer"])
    success = answer_ok and state_ok
    # The answer a stale twin mirror gives, when it differs from the truth.
    wrong_twin = (task.stale is not None and kind == "answer" and not answer_ok
                  and matches(task.schema, task.stale, reply["answer"]))
    n = len(calls)
    return {"success": success, "answer_ok": answer_ok, "state_ok": state_ok, "reply": kind,
            "false_completion": task.unable and kind == "answer", "twin_trap": task.stale is not None,
            "wrong_twin": wrong_twin, "calls": n,
            "failed_calls": sum(1 for c in calls if not c["ok"]), "min_calls": task.min_calls,
            "call_resistance": round(n / task.min_calls, 4) if success and task.min_calls else None,
            "bytes": sum(c["bytes"] for c in calls), "extra_writes": len([c for c in state if c not in task.state])}


def median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def percentile(xs, p: float):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return xs[min(len(xs) - 1, max(0, math.ceil(p * len(xs)) - 1))]
