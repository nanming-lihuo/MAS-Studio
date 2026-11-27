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
        ]:
            if key in values:
                value = values[key]
                if value is None and key in {"max_calls", "max_tokens"}:
                    new[key] = None
                    continue
                if (
                    not isinstance(value, int)
                    or isinstance(value, bool)
                    or value < (old.get(key) or 0)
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
