"""One real, bounded Gemini clarification on synthetic evidence, outside user runs."""

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from mas.clarifications import dispatch
from mas.providers import Providers
from mas.resources import Resources
from mas.store import Store


async def main():
    output = ROOT / 'data/clarification-probes' / uuid.uuid4().hex
    output.mkdir(parents=True)
    live = Store()
    try:
        provider = live.get('gemini', 'provider')['data']
    finally:
        live.close()
    store = Store(output / 'studio.sqlite3')
    # Keep credentials encrypted in a server-side provider record; never print them.
    store.create('provider', {**provider, 'fallback_provider': None}, id='gemini')
    project = store.create('project', {'name': 'Synthetic clarification probe'})
    run = store.create('run', {
        'status': 'running', 'graph': {}, 'provider_id': 'gemini',
        'model': 'gemini-4-hydrogen', 'budget': {'max_calls': 1, 'max_tokens': 12000},
        'runtime_model_override': {'provider_id': 'gemini', 'model': 'gemini-4-hydrogen',
                                   'reasoning_effort': 'low', 'output_tokens': 1024},
    }, project_id=project['id'])
    source = store.create('node', {'stage_id': 'design', 'status': 'completed', 'attempt': 1,
                                   'round': 1, 'session_id': 'synthetic-source',
                                   'summary': '已确定距离单位', 'definition': {'depends_on': []}},
                          project_id=project['id'], parent_id=run['id'])
    seq = store.event(run['id'], 'node.session_message', {
        'session_id': 'synthetic-source',
        'content': '本合成案例的明确约定：距离单位为米（metres），不是厘米。不涉及真实项目。',
    }, source['id'])
    node = store.create('node', {'stage_id': 'implementation', 'status': 'running', 'attempt': 1,
                                 'round': 1, 'definition': {'depends_on': ['design']}},
                        project_id=project['id'], parent_id=run['id'])
    runner = SimpleNamespace(store=store, id=run['id'], project=project, providers=Providers(store),
                             model_slots=asyncio.Semaphore(1), data=lambda: store.get(run['id'])['data'])
    resources = Resources()
    resources.add('doc:probe', 'Synthetic source reference', lambda: '距离单位是什么？')
    arguments = {'target_id': source['id'], 'question': '距离单位是米还是厘米？仅依据原上游证据回答。',
                 'evidence': ['doc:probe']}
    started = time.monotonic()
    receipt = {'synthetic_evidence': True, 'original_png_run_modified': False,
               'scope': 'real provider dispatch and cache; not task accuracy or collaboration benefit'}
    try:
        answer = await asyncio.wait_for(dispatch(runner, node, resources, arguments), timeout=60)
        assert answer.get('status') == 'answered', answer
        assert f'session:synthetic-source:{seq}' in answer['source_refs']
        assert '米' in answer['answer'] or 'metr' in answer['answer'].lower()
        before = store.get(run['id'])['data'].get('calls_reserved', 0)
        reused = await dispatch(runner, node, resources, arguments)
        after = store.get(run['id'])['data'].get('calls_reserved', 0)
        assert reused == answer and before == after == 1
        assert store.get(source['id'])['data']['status'] == 'completed'
        receipt.update(passed=True, answer=answer, cache_verified=True)
    except Exception as error:
        receipt.update(passed=False, error_type=type(error).__name__, error=str(error))
    finally:
        calls = store.list('call', parent_id=run['id'])
        receipt.update(seconds=round(time.monotonic() - started, 2),
                       calls=[{'id': c['id'], 'model': c['data'].get('model'),
                               'status': c['data'].get('status'), 'usage': c['data'].get('usage'),
                               'usage_known': c['data'].get('usage_known')} for c in calls])
        (output / 'receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
        store.close()
    print(json.dumps({'receipt': str(output / 'receipt.json'), **receipt}, ensure_ascii=True))


if __name__ == '__main__':
    asyncio.run(main())
