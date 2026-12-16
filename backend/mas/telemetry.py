"""Measured call usage and timing; unknown usage remains explicitly reserved."""

from datetime import datetime, timezone

from .run_config import delivery_complete

ACTIVE = {"queued", "running", "paused"}
ATTEMPT_END = {"node.completed", "node.interrupted", "node.failed"}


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


def settled_tokens(protocol, usage):
    """Return the platform's settlement count, or None for an unknown call.

    Anthropic cache reads/writes are separate counters. Keep them separate from
    the existing input + output budget, including for historical TeleAI calls
    that mirror cache reads in prompt_tokens_details.
    """
    incoming, outgoing = usage.get("input_tokens"), usage.get("output_tokens")
    if protocol == "anthropic" and type(incoming) is int and type(outgoing) is int:
        return incoming + outgoing
    return usage.get("total_tokens", usage.get("totalTokenCount"))


def usage(calls):
    result = {
        "calls": len(calls),
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "separate_cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
        "actual_tokens": 0,
        "reserved_tokens": 0,
        "unknown_calls": 0,
        "missing_reservations": 0,
    }
    for r in calls:
        d = r["data"]
        u = d.get("usage") or {}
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
            total = settled_tokens(d.get("protocol"), u)
            # Older known calls may lack a protocol or a supplier total.
            if total is None:
                total = int(u.get("input_tokens") or 0) + int(u.get("output_tokens") or 0)
            result["actual_tokens"] += int(total)
            input_details = u.get("input_tokens_details") or u.get("prompt_tokens_details") or {}
            output_details = u.get("output_tokens_details") or u.get("completion_tokens_details") or {}
            cached = int(u.get("cache_read_input_tokens", input_details.get(
                "cached_tokens", u.get("cachedContentTokenCount", 0)
            )) or 0)
            result["cached_input_tokens"] += cached
            if d.get("protocol") == "anthropic" or "cache_read_input_tokens" in u:
                result["separate_cache_read_tokens"] += cached
            result["cache_write_tokens"] += int(u.get("cache_creation_input_tokens") or 0)
            result["reasoning_tokens"] += int(output_details.get("reasoning_tokens", u.get("thoughtsTokenCount", 0)) or 0)
        else:
            result["unknown_calls"] += 1
            result["reserved_tokens"] += d.get("reservation_tokens", 0)
            if "reservation_tokens" not in d:
                result["missing_reservations"] += 1
    result["budget_tokens"] = result["actual_tokens"] + result["reserved_tokens"]
    return result


def node_attempts(store, run_id):
    """Recover attempt boundaries from execution events, including historical runs."""
    attempts = {}
    with store.connect() as db:
        events = db.execute(
            "SELECT node_id,type,at FROM events WHERE run_id=? AND type IN "
            "('node.started','node.completed','node.interrupted','node.failed') ORDER BY seq",
            (run_id,),
        ).fetchall()
    for event in events:
        series = attempts.setdefault(event["node_id"], [])
        if event["type"] == "node.started":
            series.append(
                {
                    "started_at": event["at"],
                    "number": len(series) + 1,
                    "ended_at": None,
                    "status": "running",
                }
            )
        elif event["type"] in ATTEMPT_END and series and not series[-1]["ended_at"]:
            series[-1].update(ended_at=event["at"], status=event["type"].split(".")[1])
    return attempts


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
    histories = node_attempts(store, run["id"]) if nodes else {}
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
        attempts = histories.get(node["id"], [])
        if attempts:
            for i, attempt in enumerate(attempts):
                next_start = (
                    attempts[i + 1]["started_at"] if i + 1 < len(attempts) else None
                )
                interval_calls = [
                    c
                    for c in own
                    if (at := c["data"].get("started_at"))
                    and attempt["started_at"] <= at
                    and (not next_start or at < next_start)
                ]
                if not attempt["ended_at"] and (
                    next_start or nd.get("status") != "running"
                ):
                    attempt["ended_at"] = max(
                        (
                            c["data"]["ended_at"]
                            for c in interval_calls
                            if c["data"].get("ended_at")
                        ),
                        default=None if next_start else en,
                    )
                    attempt["status"] = (
                        "interrupted" if next_start else nd.get("status", "interrupted")
                    )
                attempt.update(usage(interval_calls))
                if attempt["ended_at"] or attempt["status"] == "running":
                    attempt["elapsed_seconds"] = seconds(
                        attempt["started_at"], attempt["ended_at"]
                    )
                else:
                    attempt["elapsed_seconds"] = None
            st = attempts[0]["started_at"]
            en = attempts[-1]["ended_at"] or en
            # Do not include idle time between attempts in the node's cumulative duration.
            elapsed = round(sum(a["elapsed_seconds"] or 0 for a in attempts), 2)
        else:
            elapsed = seconds(st, en)
        m.update(
            started_at=st,
            ended_at=en,
            elapsed_seconds=elapsed,
            attempts=attempts,
            attempt_count=max(len(attempts), nd.get("attempt") or 0),
        )
        nd["telemetry"] = m
    return totals, nodes


def preferred_run(store, project):
    runs = [
        r
        for r in store.list("run", project_id=project["id"], limit=1000)
        if not r["data"].get("archived_at")
    ]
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
        if status == "passed" and not delivery_complete(run["data"], project["data"]):
            return "delivery_pending"
        return (
            "ready"
            if status == "passed" and project["data"].get("current_version")
            else status
        )
    return project["data"].get("status", "draft")
