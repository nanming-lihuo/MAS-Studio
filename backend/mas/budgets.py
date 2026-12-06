"""Explicit budget amendments preserve consumed usage and original configuration evidence."""

from .config import DomainError


def amend(store, id, values):
    with store.connect(transaction=True) as db:
        import json

        row = db.execute(
            "SELECT * FROM objects WHERE id=? AND kind='run'", (id,)
        ).fetchone()
        if not row:
            raise DomainError("运行不存在", 404)
        r = store.decode(row)
        d = r["data"]
        old = d["budget"]
        new = {**old}
        for key, upper in [
            ("max_calls", 10000),
            ("max_tokens", 50000000),
            ("max_rounds", 20),
            ("max_node_steps", 120),
            ("max_resource_rounds", 60),
            ("max_node_checks", 20),
        ]:
            if key in values:
                value = values[key]
                if value is None and key in {"max_calls", "max_tokens"}:
                    new[key] = None
                    continue
                previous = old.get(key, {
                    "max_node_steps": 10,
                    "max_resource_rounds": 4,
                    "max_node_checks": 6,
                }.get(key)) or 0
                if (
                    not isinstance(value, int)
                    or isinstance(value, bool)
                    or value < max(1 if key == "max_node_checks" else 0, previous)
                    or value > upper
                ):
                    raise DomainError(f"{key} 必须不小于当前上限且不能超过 {upper}")
                new[key] = value
        if (
            new["max_calls"] is not None
            and new["max_calls"] < d.get("calls_reserved", 0)
        ) or (
            new["max_tokens"] is not None
            and new["max_tokens"] < d.get("tokens_charged", 0)
        ):
            raise DomainError("新的上限不能低于已用额度")
        d["budget"] = new
        limits_before = {}
        limits_after = {}
        execution = (
            d.get("delivery_supplement") or d.get("project_snapshot") or {}
        ).get("execution_config") or {}
        for suffix, ceiling in (("max_seconds", 604800), ("max_evaluations", 10**15)):
            key = "delivery_" + suffix
            if key not in values:
                continue
            previous = d.get(
                key,
                execution.get(suffix),
            )
            proposed = values[key]
            used = d.get("delivery_batches", {}).get(suffix.removeprefix("max_"), 0)
            if suffix == "max_seconds":
                used += (
                    d.get("delivery_batches", {})
                    .get("pending", {})
                    .get("reserved_seconds", 0)
                )
            if (
                type(proposed) is not int
                or not max(1, previous or 0, used) <= proposed <= ceiling
            ):
                raise DomainError(f"{key} 必须为不小于当前上限和已用量的整数")
            limits_before[key] = previous
            limits_after[key] = proposed
            d[key] = proposed
        from .store import now

        db.execute(
            "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
            (json.dumps(d, ensure_ascii=False), now(), id),
        )
    store.create(
        "budget_amendment",
        {
            "before": old,
            "after": new,
            "calls_used": d.get("calls_reserved", 0),
            "tokens_used": d.get("tokens_charged", 0),
            "experiment_before": limits_before,
            "experiment_after": limits_after,
        },
        project_id=r["project_id"],
        parent_id=id,
    )
    store.event(
        id,
        "budget.amended",
        {"message": "用户追加运行上限；已用额度不清零", "budget": new},
    )
    return store.get(id)
