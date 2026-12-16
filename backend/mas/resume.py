"""Resume a run, its interrupted nodes and its queue entry in one transaction."""

import json

from .config import DomainError
from .store import now


ACTIVE = {'queued', 'running', 'paused'}
RETRYABLE = {'failed', 'interrupted', 'waiting_provider', 'environment_required',
             'budget_exhausted', 'needs_input'}
UNKNOWN_TOOL_WAIT = '需要用户确认：有副作用的工具结果仍未知'


def retry_only_unknown_waiters(nodes, retry_steps):
    """A checked tool retry may replace text only for its own blocked nodes."""
    waiting = [node for node in nodes if node['data'].get('status') == 'needs_input'
               and not node['data'].get('member_of')]
    return bool(waiting) and all(
        not node['data'].get('decision_request')
        and str(node['data'].get('error') or '').startswith(UNKNOWN_TOOL_WAIT)
        and (node['data'].get('interrupted_tool_step') or {}).get('id') in retry_steps
        for node in waiting
    )


def instruction_for_node(data, record):
    instruction = data.get('instruction') or ''
    scoped = data.get('retry_instruction') or {}
    owner = record['data'].get('member_of') or record['id']
    if owner in scoped.get('node_ids', []):
        return '\n\n'.join(filter(None, (instruction, scoped['text'])))
    return instruction


def _expert_node(state):
    """Read-only expert nodes are run inside a delegate call, not scheduled."""
    return bool(
        state.get("delegated_by")
        or state.get("coordination_source")
        or str(state.get("stage_id", "")).startswith(("delegate_", "consult_"))
    )


def budget_exhausted(data):
    """A run whose finite call or token allowance is fully used cannot make
    progress; resuming it would only fail again without a budget amendment.
    Unlimited (None) or missing limits are not blocked."""
    budget = data.get('budget')
    if not isinstance(budget, dict):
        return False
    for limit_key, used_key in (('max_calls', 'calls_reserved'),
                                ('max_tokens', 'tokens_charged')):
        limit = budget.get(limit_key)
        if type(limit) is int and limit >= 0:
            used = data.get(used_key, 0)
            used = used if type(used) is int and used >= 0 else 0
            if used >= limit:
                return True
    return False


def resume_run(store, original, updates, instruction, retry_steps, *, retry_only=False,
               scope_instruction=False, retry_artifact_review=None):
    run_id = original['id']
    with store.connect(transaction=True) as db:
        row = db.execute("SELECT * FROM objects WHERE id=? AND kind='run'", (run_id,)).fetchone()
        if not row or row['version'] != original['version']:
            raise DomainError('运行已变化，请刷新后继续', 409)
        data = json.loads(row['data'])
        if data.get('archived_at') or data.get('status') == 'passed':
            raise DomainError('当前运行不能原地恢复，请刷新后检查', 409)
        if budget_exhausted(data):
            raise DomainError('预算已无余量，请先追加预算，或从原任务准备新运行', 409)
        if db.execute(
            "SELECT 1 FROM objects WHERE kind='run' AND project_id=? AND id<>? "
            "AND json_extract(data,'$.status') IN ('queued','running','paused') LIMIT 1",
            (row['project_id'], run_id),
        ).fetchone():
            raise DomainError('本项目已有其他活动运行', 409)
        job = db.execute('SELECT * FROM jobs WHERE run_id=?', (run_id,)).fetchone()
        queue_repaired = data.get('status') == 'queued' and (not job or job['state'] not in {'queued', 'running'})
        requeue = data.get('status') not in ACTIVE or queue_repaired
        if requeue and job and job['state'] == 'running':
            raise DomainError('工作进程仍持有此运行，请等待收尾后继续', 409)
        if retry_steps and data.get('status') in ACTIVE:
            raise DomainError('请在运行停止后核对工具结果', 409)

        nodes = [store.decode(node) for node in db.execute(
            "SELECT * FROM objects WHERE kind='node' AND parent_id=? AND "
            "(json_extract(data,'$.status') IN ('failed','interrupted','waiting_provider',"
            "'environment_required','budget_exhausted','needs_input') "
            "OR json_extract(data,'$.interrupted_tool_step') IS NOT NULL)", (run_id,),
        )]
        if data.get('status') == 'needs_input' and any(
            node['data'].get('status') == 'needs_input' and not node['data'].get('member_of')
            and (node['data'].get('decision_request') or {}).get('id') for node in nodes
        ):
            raise DomainError('请在运行界面分别答复有编号的节点问题', 409)
        if retry_only and not retry_only_unknown_waiters(nodes, retry_steps):
            raise DomainError('待确认事项已变化，请刷新并补充答复', 409)
        interrupted = {(node['data'].get('interrupted_tool_step') or {}).get('id'): node['id'] for node in nodes}
        if set(retry_steps) - interrupted.keys():
            raise DomainError('部分工具记录已变化，请刷新', 409)
        review = None
        if retry_artifact_review is not None:
            row_review = db.execute(
                "SELECT * FROM objects WHERE id=? AND kind='node' AND parent_id=?",
                (retry_artifact_review, run_id),
            ).fetchone()
            review = store.decode(row_review) if row_review else None
            state = review['data'] if review else {}
            definition = state.get('definition', {})
            if (
                not requeue or nodes or not instruction or data.get('status') != 'needs_input'
                or data.get('message') != '产物审阅尚未通过：' + definition.get('title', '')
                or definition.get('kind') != 'artifact_review'
                or state.get('status') != 'completed' or state.get('verdict') != 'changes_requested'
                or not state.get('artifact_targets') or state.get('round', 1) != data.get('round', 1)
            ):
                raise DomainError('当前运行没有可单独复核的已完成产物审阅节点', 409)
            nodes.append(review)
            scope_instruction = True
        if instruction and scope_instruction:
            recipients = [
                node['id'] for node in nodes
                if requeue and (node is review or node['data'].get('status') in RETRYABLE)
                and not node['data'].get('member_of')
                and not _expert_node(node['data'])
            ]
            if not recipients:
                raise DomainError('没有可接收追加指令的中断节点', 409)
            updates = {**updates, 'instruction': data.get('instruction', ''),
                       'retry_instruction': {'node_ids': recipients, 'text': instruction}}
        elif instruction:
            updates = {**updates, 'retry_instruction': None}
        at = now()
        for node in nodes:
            state = node['data']
            changed = False
            step = state.get('interrupted_tool_step') or {}
            if step.get('id') in retry_steps:
                state['interrupted_tool_step'] = None
                changed = True
                db.execute('INSERT INTO events(run_id,node_id,type,at,data) VALUES(?,?,?,?,?)',
                           (run_id, node['id'], 'node.tool_retry_authorized', at,
                            json.dumps({'message': '用户核查后允许重试工具', 'id': step['id']}, ensure_ascii=False)))
            if requeue and (node is review or state.get('status') in RETRYABLE) and not _expert_node(state):
                state.update(status='pending', interrupt_requested=False, error='')
                changed = True
            if changed:
                db.execute('UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?',
                           (json.dumps(state, ensure_ascii=False), at, node['id']))
        data.update(updates)
        if requeue:
            data['status'] = 'queued'
        elif data.get('status') == 'paused':
            data['status'] = 'running'
        db.execute('UPDATE objects SET data=?,version=version+1,updated_at=? WHERE id=?',
                   (json.dumps(data, ensure_ascii=False), at, run_id))
        if requeue:
            db.execute("INSERT INTO jobs(run_id,state) VALUES(?,'queued') ON CONFLICT(run_id) "
                       "DO UPDATE SET state='queued',owner=NULL,lease_until=0", (run_id,))
        db.execute('INSERT INTO events(run_id,node_id,type,at,data) VALUES(?,NULL,?,?,?)',
                   (run_id, 'run.resume', at, json.dumps({'message': '用户继续执行', 'instruction': instruction,
                                                         'queue_repaired': queue_repaired}, ensure_ascii=False)))
    return store.get(run_id)
