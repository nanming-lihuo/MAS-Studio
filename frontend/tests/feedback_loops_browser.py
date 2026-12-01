"""Isolated UI fixtures only; no provider or workflow execution."""

import re

from playwright.sync_api import expect


def check_feedback_loops(page, url, store, headers):
    response = page.request.post(url + '/api/projects', headers=headers, data={
        'name': '文档复核循环验收', 'task': '编写并核对报告', 'profile': 'adaptive',
    })
    assert response.ok, response.text()
    project = response.json()
    pid = project['id']
    graph = {'complexity': 'simple', 'rationale': '独立文档复核', 'uses_database': False,
             'engineering_standards': '以原件为准', 'nodes': [
                 {'id': 'draft', 'kind': 'document', 'title': '报告编写', 'role': '写报告', 'agent_id': 'author',
                  'depends_on': [], 'owned_files': [], 'mode': 'single', 'reason': '产物'},
                 {'id': 'verify', 'kind': 'artifact_review', 'title': '事实校核', 'role': '校核报告', 'agent_id': 'auditor',
                  'depends_on': ['draft'], 'review_of': ['draft'], 'owned_files': [], 'mode': 'single', 'reason': '独立核对'},
             ]}
    previous = page.request.get(url + f'/api/projects/{pid}/graph').json()
    saved = page.request.put(url + f'/api/projects/{pid}/graph', headers=headers, data={'version': previous['version'], 'graph': graph})
    assert saved.ok, saved.text()
    page.reload()
    page.get_by_role('button', name='文档复核循环验收', exact=False).click()
    page.get_by_title('通信拓扑', exact=True).click()
    page.locator('.vue-flow__node[data-id="verify"]').click()
    targets = page.locator('.artifact-targets')
    expect(targets.get_by_role('checkbox', name='报告编写', exact=True)).to_be_checked()
    targets.get_by_role('checkbox', name='报告编写', exact=True).uncheck()
    targets.get_by_role('checkbox', name='报告编写', exact=True).check()
    page.get_by_role('button', name='添加文档复核循环', exact=True).click()
    loops = page.locator('.feedback-loops')
    expect(loops).to_contain_text('报告编写')
    expect(loops).to_contain_text('事实校核')
    loops.get_by_label('最多轮次（含初轮）', exact=True).fill('4')
    loops.get_by_label('最多轮次（含初轮）', exact=True).press('Tab')
    loops.get_by_label('本循环 Token 预算（可选）', exact=True).fill('50')
    loops.get_by_label('本循环 Token 预算（可选）', exact=True).press('Tab')
    with page.expect_response(lambda response: response.request.method == 'PUT' and response.url.endswith(f'/projects/{pid}/graph')) as put:
        page.get_by_role('button', name='保存', exact=True).click()
    assert put.value.ok, put.value.text()
    graph = put.value.json()['data']['graph']
    assert graph['loops'][0]['max_rounds'] == 4
    assert graph['loops'][0]['max_tokens'] == 50000
    assert graph['nodes'][1]['review_of'] == ['draft']

    loop_id = graph['loops'][0]['id']
    run = store.create('run', {'status': 'needs_input', 'round': 3, 'graph': graph,
                              'budget': project['data']['budget'], 'project_snapshot': project['data'],
                              'document_ids': [], 'loop_states': {loop_id: {
                                  'status': 'needs_input', 'round': 3, 'max_rounds': 4, 'open_issues': 2,
                                  'reason': '连续两轮没有内容或问题签名变化',
                              }}}, project_id=pid)
    for node in graph['nodes']:
        store.create('node', {'stage_id': node['id'], 'definition': node, 'status': 'completed', 'round': 1},
                     project_id=pid, parent_id=run['id'])
    page.reload()
    expect(page.get_by_label('选择运行记录')).to_have_value(run['id'])
    page.get_by_title('通信拓扑', exact=True).click()
    loops = page.locator('.feedback-loops')
    expect(loops).to_contain_text(re.compile(r'第\s*3/4\s*轮'))
    expect(loops).to_contain_text('2 项待核对')
    expect(loops).to_contain_text('连续两轮没有内容或问题签名变化')
    from run_history_browser import check_run_history
    check_run_history(page, url, store, pid)
