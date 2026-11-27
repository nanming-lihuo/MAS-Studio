"""Measured call usage and timing; unknown usage remains explicitly reserved."""

from datetime import datetime, timezone

ACTIVE = {"queued", "running", "paused"}


def seconds(start, end=None):
    if not start:
        return None
    try:
        return max(
            0,
            round(
                (
                    (datetime.fromisoformat(end) if end else datetime.now(timezone.utc))
                    - datetime.fromisoformat(start)
                ).total_seconds(),
                2,
            ),
        )
    except (ValueError, TypeError):
        return None


def usage(calls):
    result = {
        "calls": len(calls),
        "input_tokens": 0,
        "output_tokens": 0,
        "actual_tokens": 0,
        "reserved_tokens": 0,
        "unknown_calls": 0,
        "missing_reservations": 0,
    }
    for r in calls:
        d = r["data"]
        u = d.get("usage", {})
        if d.get("usage_known"):
            result["input_tokens"] += int(
                u.get(
                    "input_tokens", u.get("prompt_tokens", u.get("promptTokenCount", 0))
                )
                or 0
            )
            result["output_tokens"] += int(
                u.get(
                    "output_tokens",
                    u.get("completion_tokens", u.get("candidatesTokenCount", 0)),
                )
                or 0
            )
            result["actual_tokens"] += int(
                u.get("total_tokens", u.get("totalTokenCount", 0)) or 0
            )
        else:
            result["unknown_calls"] += 1
            result["reserved_tokens"] += d.get("reservation_tokens", 0)
            if "reservation_tokens" not in d:
                result["missing_reservations"] += 1
    result["budget_tokens"] = result["actual_tokens"] + result["reserved_tokens"]
    return result


def run_metrics(store, run, nodes=None, calls=None):
    nodes = (
        nodes
        if nodes is not None
        else list(reversed(store.list("node", parent_id=run["id"], limit=10000)))
    )
    calls = (
        calls
        if calls is not None
        else store.list("call", parent_id=run["id"], limit=10000)
    )
    d = run["data"]
    starts = [c["data"].get("started_at") for c in calls if c["data"].get("started_at")]
    ends = [c["data"].get("ended_at") for c in calls if c["data"].get("ended_at")]
    start = d.get("started_at") or (min(starts) if starts else None)
    end = (
        None
        if d.get("status") in ACTIVE
        else d.get("ended_at")
        or (max(ends) if ends and d.get("status") not in ACTIVE else None)
    )
    totals = usage(calls)
    totals.update(
        started_at=start,
        ended_at=end,
        estimated_timing=bool(
            (start and not d.get("started_at")) or (end and not d.get("ended_at"))
        ),
        elapsed_seconds=seconds(start, end),
        budget_tokens=d.get("tokens_charged", totals["budget_tokens"]),
        completed_nodes=sum(
            n["data"].get("status") == "completed"
            for n in nodes
            if not n["data"].get("member_of")
        ),
    )
    for node in nodes:
        ids = {node["id"]}
        for child in nodes:
            if child["data"].get("member_of") in ids:
                ids.add(child["id"])
        own = [c for c in calls if c["data"].get("node_id") in ids]
        m = usage(own)
        nd = node["data"]
        st = nd.get("started_at") or min(
            (c["data"]["started_at"] for c in own if c["data"].get("started_at")),
            default=None,
        )
        en = nd.get("ended_at") or max(
            (c["data"]["ended_at"] for c in own if c["data"].get("ended_at")),
            default=None,
        )
        if nd.get("status") == "running":
            en = None
        m.update(started_at=st, ended_at=en, elapsed_seconds=seconds(st, en))
        nd["telemetry"] = m
    return totals, nodes


def preferred_run(store, project):
    runs = store.list("run", project_id=project["id"], limit=1000)
    active = next((r for r in runs if r["data"].get("status") in ACTIVE), None)
    if active:
        return active
    if project["data"].get("current_version"):
        passed = next((r for r in runs if r["data"].get("status") == "passed"), None)
        if passed:
            return passed

    def completed(run):
        return sum(
            n["data"].get("status") == "completed" and not n["data"].get("member_of")
            for n in store.list("node", parent_id=run["id"], limit=1000)
        )

    return max(runs, key=completed, default=None)


def project_status(store, project):
    run = preferred_run(store, project)
    if run:
        status = run["data"].get("status", "draft")
        return (
            "ready"
            if status == "passed" and project["data"].get("current_version")
            else status
        )
    return project["data"].get("status", "draft")
