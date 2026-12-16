"""An audited model override for subsequent requests in an existing run."""

import json

from .config import DomainError
from .model_options import request_parameters, validate_effort
from .store import now

SWITCHABLE = {
    "queued",
    "running",
    "paused",
    "interrupted",
    "waiting_provider",
    "environment_required",
    "needs_input",
    "failed",
    "budget_exhausted",
    "limit_reached",
    "cancelled",
}


def amend(
    store,
    run_id,
    provider_id,
    model,
    reasoning_effort,
    allow_fallback,
    context_input_tokens=None,
    output_tokens=None,
):
    if output_tokens not in (None, 0) and not 512 <= output_tokens <= 262144:
        raise DomainError("单次输出上限须为 512 至 262,144 Token，或选择不限")
    with store.connect(transaction=True) as db:
        row = db.execute(
            "SELECT * FROM objects WHERE id=? AND kind='run'", (run_id,)
        ).fetchone()
        if not row:
            raise DomainError("运行不存在", 404)
        run = store.decode(row)
        data = run["data"]
        if data.get("archived_at") or data["status"] not in SWITCHABLE:
            raise DomainError("当前运行状态不允许修改后续请求的模型", 409)
        if data["status"] not in {"queued", "running"} and db.execute(
            "SELECT 1 FROM objects WHERE parent_id=? AND kind IN ('node','call') "
            "AND json_extract(data,'$.status')='running' LIMIT 1",
            (run_id,),
        ).fetchone():
            raise DomainError("仍有节点或调用在执行，请稍后再切换模型", 409)
        row = db.execute(
            "SELECT data FROM objects WHERE id=? AND kind='provider'", (provider_id,)
        ).fetchone()
        provider = json.loads(row[0]) if row else {}
        if (
            provider.get("deleted")
            or not provider.get("enabled", True)
            or not provider.get("secret")
        ):
            raise DomainError("请选择已启用且已配置密钥的供应商")
        model = model.strip() or provider.get("model", "")
        if not model:
            raise DomainError("请选择或填写模型")
        effort = validate_effort(
            reasoning_effort or provider.get("reasoning_effort") or "auto"
        )
        request_parameters(provider["protocol"], model, effort)
        context_limit = (
            context_input_tokens or provider.get("context_input_tokens") or 16000
        )
        # An explicit zero selects automatic sizing. Only an omitted override
        # inherits the frozen project limit, which may exceed the new window.
        reserved_output = (data.get("budget", {}).get("output_tokens", 0)
                           if output_tokens is None else output_tokens)
        if context_limit <= reserved_output:
            raise DomainError(
                f"上下文窗口须大于该运行预留的 {reserved_output:,} Token 输出"
            )
        config = {
            "provider_id": provider_id,
            "model": model,
            "reasoning_effort": effort,
            "allow_fallback": allow_fallback,
            "context_input_tokens": context_limit,
        }
        if output_tokens is not None:
            config["output_tokens"] = output_tokens
        previous = data.get("runtime_model_override") or {
            key: data[key]
            for key in ("provider_id", "model", "reasoning_effort")
            if key in data
        }
        if config == previous:
            return run
        at = now()
        data["runtime_model_override"] = config
        db.execute(
            "UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?",
            (json.dumps(data, ensure_ascii=False), at, run_id),
        )
        db.execute(
            "INSERT INTO events(run_id,node_id,type,at,data) VALUES(?,NULL,?,?,?)",
            (
                run_id,
                "run.model_changed",
                at,
                json.dumps(
                    {
                        "message": "用户切换本次运行后续调用的模型",
                        "before": previous,
                        "after": config,
                    },
                    ensure_ascii=False,
                ),
            ),
        )
    return store.get(run_id)
