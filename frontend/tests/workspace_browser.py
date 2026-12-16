"""Browser regression with a fresh storage directory and no model calls."""

import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]


def check_node_conversation(page, store, project_ids, graph, budget):
    """Replay persisted conversation events without invoking a provider or worker."""
    project_id = project_ids[0]
    run = store.create(
        "run", {"status": "paused", "budget": budget, "graph": graph},
        project_id=project_id,
    )
    nodes = []
    sessions = []
    for stage in graph["nodes"][:2]:
        node = store.create(
            "node",
            {"stage_id": stage["id"], "definition": stage, "status": "completed"},
            project_id=project_id, parent_id=run["id"],
        )
        session = store.create(
            "node_session", {"node_id": node["id"]},
            project_id=project_id, parent_id=run["id"],
        )
        store.patch(node["id"], {"session_id": session["id"]})
        nodes.append(node)
        sessions.append(session["id"])

    def message(index, role, content, kind, **extra):
        return store.event(
            run["id"], "node.session_message",
            {"session_id": sessions[index], "role": role, "content": content,
             "kind": kind, **extra}, node_id=nodes[index]["id"],
        )

    message(0, "assistant", "原问题：应使用哪个公开定义？", "question",
            decision_id="session-definition")
    message(0, "user", "工具提供资料，不代表用户授权", "tool_result")
    for index in range(48):
        message(0, "assistant", f"分页模型记录 {index}", "response")
    message(0, "user", "用户回答：确认采用公开定义 <img src=x onerror=alert(1)>",
            "human_reply", decision_id="session-definition")
    message(1, "assistant", "另一个节点的独立会话", "response")
    store.create('clarification', {
        'node_id': nodes[0]['id'], 'target_id': nodes[1]['id'], 'question': '澄清距离单位',
        'status': 'answered', 'answer': {'status': 'answered', 'answer': '单位为米 <script>not executable</script>',
                                        'source_refs': ['session:fixture:1']},
        'call_id': 'fixture-answer',
    }, project_id=project_id, parent_id=run['id'])
    unknown_call = store.create('call', {
        'node_id': nodes[0]['id'], 'status': 'interrupted', 'output': 'partial',
        'usage_known': False, 'reservation_tokens': 128,
    }, project_id=project_id, parent_id=run['id'])
    unknown = store.create('clarification', {
        'node_id': nodes[0]['id'], 'target_id': nodes[1]['id'],
        'question': '核查未知响应', 'status': 'unknown', 'call_ids': [unknown_call['id']],
    }, project_id=project_id, parent_id=run['id'])
    from mas.upstream_error_audit import scope_hash_state
    reported = store.create('clarification', {
        'node_id': nodes[0]['id'], 'target_id': nodes[1]['id'],
        'question': '原成果是否有误', 'status': 'answered',
        'answer': {'status': 'upstream_error', 'answer': '可能有误',
                   'source_refs': ['session:fixture:1']},
    }, project_id=project_id, parent_id=run['id'])
    scope = scope_hash_state(run['data'], store.get(project_id)['data'], reported)
    auditor = store.create('node', {
        'stage_id': 'upstream_audit_fixture', 'round': 1,
        'definition': {'id': 'upstream_audit_fixture', 'kind': 'report',
                       'title': '独立核查上游报告', 'agent_id': 'auditor', 'depends_on': []},
        'status': 'completed', 'audited_scope': scope,
    },
                           project_id=project_id, parent_id=run['id'])
    store.patch(run['id'], {'upstream_audits': {reported['id']: {
        'classification': 'no_error', 'scope': scope, 'audit_node_id': auditor['id'],
    }}})
    requests = []
    page.on("request", lambda request: requests.append(request.url)
            if "/session?" in request.url else None)
    page.reload()
    expect(page.get_by_label("选择运行记录")).to_have_value(run["id"])
    page.get_by_title("通信拓扑", exact=True).click()

    def select_node(index):
        page.locator(f'.vue-flow__node[data-id="{graph["nodes"][index]["id"]}"]').click()

    select_node(0)
    conversation = page.get_by_role("region", name="节点会话", exact=True)
    expect(conversation.get_by_role("button", name="展开节点会话")).to_be_visible()
    assert requests == [], requests
    conversation.get_by_role("button", name="展开节点会话").click()
    clarification = page.get_by_role('region', name='节点间澄清', exact=True)
    question_pattern = '**/nodes/' + nodes[0]['id'] + '/clarifications'
    page.route(question_pattern, lambda route: route.fulfill(status=503, body='temporary failure'))
    clarification.get_by_role('button', name='查看内部澄清').click()
    expect(clarification.get_by_role('alert')).to_be_visible()
    page.unroute(question_pattern)
    clarification.get_by_role('button', name='重试加载', exact=True).click()
    expect(clarification.get_by_text('澄清距离单位', exact=True)).to_be_visible()
    unknown_article = clarification.locator('article').filter(has_text='核查未知响应')
    unknown_article.get_by_role('button', name='核查未知调用').click()
    expect(unknown_article.get_by_text('部分响应', exact=False)).to_be_visible()
    expect(unknown_article.get_by_text('用量未知', exact=False)).to_be_visible()
    expect(clarification.get_by_text('独立核查（当前范围）', exact=False)).to_be_visible()
    assert store.get(unknown['id'])['data']['status'] == 'unknown'
    expect(clarification.get_by_text('向上游提问', exact=True).first).to_be_visible()
    expect(clarification.get_by_text('来源：session:fixture:1', exact=True).first).to_be_visible()
    expect(clarification.locator('script')).to_have_count(0)
    expect(clarification.get_by_text('单位为米 <script>not executable</script>', exact=True)).to_be_visible()
    expect(conversation.get_by_text("原问题：应使用哪个公开定义？", exact=True)).to_be_visible()
    expect(conversation.get_by_text("平台工具结果", exact=True)).to_be_visible()
    expect(conversation.locator("li")).to_have_count(50)
    expect(conversation.get_by_text("用户回答：", exact=False)).to_have_count(0)
    assert len(requests) == 1 and "after=0&limit=50" in requests[0]
    conversation.get_by_role("button", name="加载更多", exact=True).click()
    expect(conversation.get_by_text("用户答复", exact=True)).to_be_visible()
    expect(conversation.get_by_text("用户回答：确认采用公开定义", exact=False)).to_be_visible()
    expect(conversation.get_by_text(sessions[0], exact=True)).to_be_visible()
    expect(conversation.locator("img, script")).to_have_count(0)
    expect(conversation.locator("li")).to_have_count(51)
    assert len(requests) == 2 and "after=0&" not in requests[1]
    conversation.get_by_role("button", name="收起节点会话").click()
    conversation.get_by_role("button", name="展开节点会话").click()
    expect(conversation.locator("li")).to_have_count(51)
    assert len(requests) == 2

    # Hold an actual session response until after switching nodes.
    pending = []
    pattern = "**/nodes/" + nodes[0]["id"] + "/session?*"
    message(0, "assistant", "旧节点延迟消息不得串入", "response")
    page.route(pattern, lambda route: pending.append((route, route.fetch())))
    conversation.get_by_role("button", name="检查新消息").click()
    for _ in range(100):
        if pending:
            break
        page.wait_for_timeout(20)
    assert len(pending) == 1
    select_node(1)
    expect(conversation.get_by_role("button", name="展开节点会话")).to_be_visible()
    route, response = pending.pop()
    route.fulfill(response=response)
    page.unroute(pattern)
    conversation.get_by_role("button", name="展开节点会话").click()
    expect(conversation.get_by_text("另一个节点的独立会话", exact=True)).to_be_visible()
    expect(conversation.get_by_text(sessions[1], exact=True)).to_be_visible()
    expect(conversation.get_by_text("原问题：", exact=False)).to_have_count(0)
    expect(conversation.get_by_text("旧节点延迟消息不得串入", exact=True)).to_have_count(0)
    expect(conversation.locator("li")).to_have_count(1)

    clarification = page.get_by_role('region', name='节点间澄清', exact=True)
    expect(clarification.get_by_role('button', name='查看内部澄清')).to_be_visible()
    incoming_pattern = '**/nodes/' + nodes[1]['id'] + '/clarifications'
    page.route(incoming_pattern, lambda route: route.fulfill(
        status=200, content_type='application/json', body='{"items":[],"truncated":false}'))
    clarification.get_by_role('button', name='查看内部澄清').click()
    expect(clarification.get_by_text('此节点暂无内部澄清记录。', exact=True)).to_be_visible()
    page.unroute(incoming_pattern)
    clarification.get_by_role('button', name='刷新澄清记录', exact=True).click()
    expect(clarification.get_by_text('收到下游提问', exact=True).first).to_be_visible()
    expect(clarification.get_by_text('澄清距离单位', exact=True)).to_be_visible()

    message(1, "assistant", "旧项目延迟消息不得串入", "response")
    project_pattern = "**/nodes/" + nodes[1]["id"] + "/session?*"
    page.route(project_pattern, lambda route: pending.append((route, route.fetch())))
    conversation.get_by_role("button", name="检查新消息").click()
    for _ in range(100):
        if pending:
            break
        page.wait_for_timeout(20)
    assert len(pending) == 1
    page.get_by_role("button", name="工作区乙", exact=False).click()
    expect(page.get_by_role("heading", name="工作区乙")).to_be_visible()
    route, response = pending.pop()
    route.fulfill(response=response)
    page.unroute(project_pattern)
    expect(page.get_by_text("旧项目延迟消息不得串入", exact=True)).to_have_count(0)
    expect(page.get_by_text(sessions[1], exact=True)).to_have_count(0)
    page.get_by_role("button", name="工作区甲", exact=False).click()
    expect(page.get_by_role("heading", name="工作区甲")).to_be_visible()
    expect(page.get_by_label("选择运行记录")).to_have_value(run["id"])
    select_node(0)
    expect(conversation.get_by_role("button", name="展开节点会话")).to_be_visible()
    expect(conversation.locator("li")).to_have_count(0)
    conversation.get_by_role("button", name="展开节点会话").click()
    expect(conversation.get_by_text("原问题：应使用哪个公开定义？", exact=True)).to_be_visible()
    expect(conversation.locator("li")).to_have_count(50)


def check_model_progress(page, store, project_id, graph, budget):
    """Drive provider metadata through the actual SSE, canvas, call card and output dialog."""
    from mas.store import now
    run = store.create("run", {"status": "running", "budget": budget, "graph": graph}, project_id=project_id)
    nodes = [store.create("node", {"stage_id": stage["id"], "definition": stage, "status": "running", "attempt": 1},
             project_id=project_id, parent_id=run["id"]) for stage in graph["nodes"][:2]]
    calls = [store.create("call", {"node_id": n["id"], "node_attempt": 1, "status": "running",
             "started_at": now(), "model": "fixture-" + str(i), "provider_id": "fixture",
             "stream_requested": i == 0, "response_chunks": 0,
             "output": '{"summary":"MUST_NOT_APPEAR_WHILE_RUNNING"}'},
             project_id=project_id, parent_id=run["id"]) for i, n in enumerate(nodes)]
    page.reload()
    page.get_by_label("\u9009\u62e9\u8fd0\u884c\u8bb0\u5f55").select_option(run["id"])
    overview = page.locator('.overview-page [data-phase="waiting"]')
    expect(overview).to_be_visible()
    page.get_by_title("\u901a\u4fe1\u62d3\u6251", exact=True).click()
    canvas_nodes = [page.locator(f'.vue-flow__node[data-id="{s["id"]}"]') for s in graph["nodes"][:2]]
    expect(canvas_nodes[0].get_by_label("Model call progress")).to_contain_text("\u9996\u4e2a")
    expect(canvas_nodes[1].get_by_label("Model call progress")).to_contain_text("\u975e\u6d41\u5f0f")
    canvas_nodes[0].click()
    card = page.locator(".call-item").filter(has_text="fixture-0")
    expect(card.locator('[data-phase="waiting"]')).to_be_visible()
    card.get_by_role("button", name="\u53ef\u89c1\u8f93\u51fa", exact=True).click()
    output = page.locator(".context-modal")
    expect(output.locator('[data-phase="waiting"]')).to_be_visible()
    expect(output.get_by_text("MUST_NOT_APPEAR_WHILE_RUNNING")).to_have_count(0)
    first = now()
    store.patch(calls[0]["id"], {"response_chunks": 7, "first_response_at": first})
    store.event(run["id"], "call.delta", {"call_id": calls[0]["id"], "response_chunks": 7, "first_response_at": first}, nodes[0]["id"])
    expect(output.locator('[data-phase="receiving"]')).to_be_visible()
    expect(card.locator('[data-phase="receiving"]')).to_be_visible()
    expect(canvas_nodes[1].get_by_label("Model call progress")).to_contain_text("\u975e\u6d41\u5f0f")
    store.patch(calls[0]["id"], {"status": "completed", "ended_at": now(), "output": '{"summary":"Fixture validated final summary","files":{"notes.md":"# Note"}}'})
    store.event(run["id"], "node.session_message", {"call_id": calls[0]["id"], "kind": "response"}, nodes[0]["id"])
    store.event(run["id"], "call.completed", {"call_id": calls[0]["id"]}, nodes[0]["id"])
    expect(output.locator('[data-phase="completed"]')).to_be_visible()
    expect(output.get_by_text("Fixture validated final summary", exact=True)).to_be_visible()
    expect(output.get_by_text("MUST_NOT_APPEAR_WHILE_RUNNING")).to_have_count(0)
    # Elapsed-second ticks must not rebuild the parsed output or collapse opened details.
    details = output.locator(".model-activity details").filter(has_text="文件输出")
    expect(details).to_have_count(1)
    details.locator("summary").click()
    assert details.evaluate("el => el.open") is True
    output.evaluate("""() => {
      window.__modalRebuilds = 0;
      const target = document.querySelector('.context-modal .model-activity');
      window.__modalObserver = new MutationObserver((records) => {
        for (const record of records) {
          for (const node of [...record.addedNodes, ...record.removedNodes]) {
            if (node.nodeType === 1 && node.classList.contains('assistant-markdown')) window.__modalRebuilds += 1;
          }
        }
      });
      window.__modalObserver.observe(target, {childList: true, subtree: true});
    }""")
    page.wait_for_timeout(1300)
    assert output.evaluate("() => { window.__modalObserver.disconnect(); return window.__modalRebuilds; }") == 0
    assert details.evaluate("el => el.open") is True
    store.patch(calls[1]["id"], {"status": "interrupted", "ended_at": now()})
    for n in nodes:
        store.patch(n["id"], {"status": "completed"})
    store.patch(run["id"], {"status": "failed"})
    page.reload()


def check_navigator_recovery(page, url, store, headers):
    project_name = "Navigator recovery fixture"
    response = page.request.post(url + "/api/projects", headers=headers,
                                 data={"name": project_name, "task": "Synthetic read-only fixture", "profile": "patch"})
    assert response.ok, response.text()
    project_id = response.json()["id"]
    graph = store.get(store.get(project_id)["data"]["graph_id"])["data"]["graph"]
    run = store.create("run", {"status": "failed", "graph": graph, "budget": {"max_calls": 8, "max_tokens": 5000},
                                "calls_reserved": 2, "tokens_charged": 400},
                       project_id=project_id)
    node = store.create("node", {"status": "failed", "stage_id": "chief", "attempt": 1,
                                 "definition": {"kind": "implementation"}},
                        project_id=project_id, parent_id=run["id"])
    from mas.navigator_failures import recovery_card
    card = recovery_card(store, store.get(project_id), run, [node])
    assert card["state"] == "ready"
    store.create("chat", {"role": "assistant", "content": "Fixture failure summary.",
                          "actions": [], "recovery_card": card}, project_id=project_id)
    page.reload()
    page.get_by_role("button", name=project_name, exact=False).click()
    page.get_by_label("\u9009\u62e9\u8fd0\u884c\u8bb0\u5f55").select_option(run["id"])
    page.get_by_title("\u901a\u4fe1\u62d3\u6251", exact=True).click()
    page.locator(".inspector-tabs button").first.click(timeout=6000)
    panel = page.get_by_label("\u8fd0\u884c\u6062\u590d\u5efa\u8bae", exact=True)
    pill = panel.get_by_role("button", name="\u6253\u5f00\u6062\u590d\u786e\u8ba4")
    expect(pill).to_be_visible()
    expect(page.get_by_text("\u6b63\u5728\u6253\u5f00\u9879\u76ee\uff0c\u8bf7\u7a0d\u5019", exact=True)).to_have_count(0, timeout=8000)
    effects = []
    def never_dispatch(route):
        effects.append(route.request.url)
        route.abort()
    page.route("**/control", never_dispatch)
    page.route("**/budget", never_dispatch)
    try:
        with page.expect_response(lambda result: result.url.endswith("/navigator-recovery")
                                  and result.request.method == "GET") as preview:
            pill.click()
        assert preview.value.ok and preview.value.json()["state"] == "ready"
        restore = page.get_by_role("button", name="\u7ee7\u7eed\u8fd0\u884c", exact=True)
        expect(restore).to_be_visible()
        assert effects == []
        assert store.get(run["id"])["data"]["status"] == "failed"
        store.patch(run["id"], {"archived_at": "2026-01-01"})
        with page.expect_response(lambda result: result.url.endswith("/navigator-recovery")
                                  and result.request.method == "GET") as stale:
            restore.click()
        assert stale.value.ok and stale.value.json()["state"] == "archived"
        expect(restore).to_have_count(0)
        assert effects == []
    finally:
        page.unroute("**/control", never_dispatch)
        page.unroute("**/budget", never_dispatch)


def check_navigator_reanalysis(page, url, store, headers):
    project_name = "Navigator reanalysis fixture"
    response = page.request.post(url + "/api/projects", headers=headers,
                                 data={"name": project_name, "task": "Confirmed synthetic task", "profile": "patch"})
    assert response.ok, response.text()
    p = store.get(response.json()["id"])
    graph = store.get(p["data"]["graph_id"])["data"]["graph"]
    run = store.create("run", {"status": "failed", "graph": graph, "budget": {"max_calls": None, "max_tokens": None},
                                "calls_reserved": 2, "tokens_charged": 400},
                       project_id=p["id"])
    node = store.create("node", {"status": "failed", "stage_id": "chief", "attempt": 1,
                                 "definition": {"kind": "implementation"},
                                 "interrupted_edit_guard": {"revision": 2, "files_hash": "a" * 64}},
                        project_id=p["id"], parent_id=run["id"])
    from mas.navigator_failures import recovery_card
    card = recovery_card(store, p, run, [node])
    assert card["state"] == "unknown_edit" and "reanalysis_preview" in card["options"]
    store.create("chat", {"role": "assistant", "content": "Fixture uncertain state.",
                          "actions": [], "recovery_card": card}, project_id=p["id"])
    writes, reads = [], []
    def guard(route):
        if route.request.method in {"POST", "PATCH", "PUT", "DELETE"}:
            writes.append(route.request.url)
            route.abort()
        else:
            if "/reanalysis-preview?" in route.request.url and run["id"] in route.request.url:
                reads.append(route.request.url)
            route.continue_()
    page.route("**/api/**", guard)
    try:
        before = store.get(run["id"]), store.get(node["id"])
        with page.expect_response(lambda r: "/reanalysis-preview?" in r.url and run["id"] in r.url
                                  and r.request.method == "GET") as fetched:
            page.reload()
            page.get_by_role("button", name=project_name, exact=False).click()
            page.get_by_label("\u9009\u62e9\u8fd0\u884c\u8bb0\u5f55").select_option(run["id"])
        assert fetched.value.ok and fetched.value.json()["execution_allowed"] is False, fetched.value.text()
        page.get_by_title("\u901a\u4fe1\u62d3\u6251", exact=True).click()
        page.locator(".inspector-tabs button").first.click()
        automatic = page.locator(".navigator-auto-reanalysis")
        expect(automatic.get_by_text("\u672a\u6838\u5b9e\u53ef\u590d\u7528\u5feb\u7167", exact=False)).to_be_visible()
        expect(page.locator(".navigator-recovery-card").get_by_role("button", name="\u6253\u5f00\u6062\u590d\u786e\u8ba4")).to_have_count(0)
        assert len(reads) == 1 and writes == []
        automatic.get_by_role("button", name="\u67e5\u770b\u5206\u6790\u8be6\u60c5", exact=True).click()
        detail = page.locator(".navigator-reanalysis-preview")
        expect(detail).to_be_visible()
        page.get_by_role("button", name="\u586b\u5165\u9886\u822a\u95ee\u9898\uff08\u4e0d\u53d1\u9001\uff09", exact=True).click()
        expect(detail).to_have_count(0)
        expect(page.locator(".chat-composer textarea")).to_have_value(fetched.value.json()["prepared_instruction"])
        assert len(reads) == 1 and writes == [] and (store.get(run["id"]), store.get(node["id"])) == before
    finally:
        page.unroute("**/api/**", guard)


def check_compact_layout(page, url, store, headers):
    project_name = "Compact layout fixture"
    response = page.request.post(url + "/api/projects", headers=headers,
                                 data={"name": project_name, "task": "Synthetic compact layout fixture",
                                       "profile": "patch"})
    assert response.ok, response.text()
    p = store.get(response.json()["id"])
    graph = store.get(p["data"]["graph_id"])["data"]["graph"]
    run = store.create("run", {"status": "failed", "graph": graph,
                               "budget": {"max_calls": 8, "max_tokens": 5000},
                               "calls_reserved": 2, "tokens_charged": 400}, project_id=p["id"])
    node = store.create("node", {"status": "failed", "stage_id": "chief", "attempt": 1,
                                 "definition": {"kind": "implementation"},
                                 "interrupted_edit_guard": {"revision": 2, "files_hash": "a" * 64}},
                        project_id=p["id"], parent_id=run["id"])
    from mas.navigator_failures import recovery_card
    card = recovery_card(store, store.get(p["id"]), run, [node])
    assert card["state"] == "unknown_edit" and "reanalysis_preview" in card["options"]
    store.create("chat", {"role": "assistant", "content": "Fixture compact layout.",
                          "actions": [], "recovery_card": card}, project_id=p["id"])
    viewports = ((1920, 1020), (1440, 800), (1280, 720))
    try:
        page.reload()
        page.get_by_role("button", name=project_name, exact=False).click()
        page.get_by_label("\u9009\u62e9\u8fd0\u884c\u8bb0\u5f55").select_option(run["id"])
        expect(page.get_by_text("\u6b63\u5728\u6253\u5f00\u9879\u76ee\uff0c\u8bf7\u7a0d\u5019", exact=True)).to_have_count(0, timeout=8000)
        for width, height in viewports:
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(200)
            metrics = page.evaluate("""() => {
              const rect = (el) => { const r = el.getBoundingClientRect();
                return { top: r.top, bottom: r.bottom, left: r.left, right: r.right }; };
              const top = document.querySelector('.project-top');
              return {
                width: innerWidth, height: innerHeight,
                top: top ? rect(top) : null,
                controls: top ? [...top.querySelectorAll('button, select')].map(rect) : [],
                topScrollWidth: top ? top.scrollWidth : 0,
                topClientWidth: top ? top.clientWidth : 0,
              };
            }""")
            assert metrics["top"] and metrics["top"]["top"] >= 0, (width, height, metrics)
            assert metrics["topScrollWidth"] <= metrics["topClientWidth"] + 1, (width, height, metrics)
            for control in metrics["controls"]:
                assert control["top"] >= -0.5 and control["bottom"] <= metrics["height"] + 0.5, (width, height, control)
                assert control["left"] >= -0.5 and control["right"] <= metrics["width"] + 0.5, (width, height, control)
        page.set_viewport_size({"width": 1280, "height": 720})
        page.get_by_title("\u901a\u4fe1\u62d3\u6251", exact=True).click()
        page.locator(".inspector-tabs button").first.click()
        expect(page.locator(".navigator-auto-reanalysis")).to_be_visible()
        expect(page.locator(".navigator-recovery-card")).to_be_visible()
        for width, height in viewports:
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(200)
            metrics = page.evaluate("""() => {
              const rect = (sel) => { const el = document.querySelector(sel); if (!el) return null;
                const r = el.getBoundingClientRect();
                return { top: r.top, bottom: r.bottom, left: r.left, right: r.right }; };
              const messages = document.querySelector('.chat-messages');
              const auto = document.querySelector('.navigator-auto-reanalysis');
              return {
                width: innerWidth, height: innerHeight,
                messages: rect('.chat-messages'), composer: rect('.chat-composer'),
                send: rect('.chat-composer button[aria-label="\u53d1\u9001\u7ed9\u9886\u822a"]'),
                auto: rect('.navigator-auto-reanalysis'),
                recoveryButton: rect('.navigator-recovery-card button'),
                messagesOverflow: messages ? getComputedStyle(messages).overflowY : null,
                autoOverflow: auto ? getComputedStyle(auto).overflowY : null,
              };
            }""")
            assert metrics["messages"] and metrics["composer"] and metrics["send"], (width, height, metrics)
            assert metrics["messagesOverflow"] in ("auto", "scroll"), (width, height, metrics)
            assert metrics["messages"]["bottom"] <= metrics["composer"]["top"] + 0.5, (width, height, metrics)
            assert metrics["composer"]["top"] >= 0 and metrics["composer"]["bottom"] <= metrics["height"] + 0.5, (width, height, metrics)
            assert metrics["send"]["top"] >= 0 and metrics["send"]["bottom"] <= metrics["height"] + 0.5, (width, height, metrics)
            if metrics["auto"]:
                assert metrics["autoOverflow"] in ("auto", "scroll"), (width, height, metrics)
                assert metrics["auto"]["bottom"] <= metrics["composer"]["top"] + 0.5, (width, height, metrics)
            assert metrics["recoveryButton"], (width, height, metrics)
    finally:
        page.set_viewport_size({"width": 1440, "height": 950})


def check_navigator_new_run(page, url, store, headers):
    project_name = "Navigator exhausted budget fixture"
    response = page.request.post(url + "/api/projects", headers=headers,
                                 data={"name": project_name, "task": "Synthetic original task requirement",
                                       "profile": "patch"})
    assert response.ok, response.text()
    project_id = response.json()["id"]
    store.patch(project_id, {"current_version": "fixture", "status": "ready"})
    p = store.get(project_id)
    graph = store.get(p["data"]["graph_id"])["data"]["graph"]
    run = store.create("run", {"status": "failed", "graph": graph,
                               "budget": {"max_calls": 2, "max_tokens": 5000},
                               "calls_reserved": 2, "tokens_charged": 5000}, project_id=project_id)
    node = store.create("node", {"status": "failed", "stage_id": "chief", "attempt": 1,
                                 "definition": {"kind": "implementation"}},
                        project_id=project_id, parent_id=run["id"])
    from mas.navigator_failures import recovery_card
    card = recovery_card(store, store.get(project_id), run, [node])
    assert card["state"] == "budget" and "revision_preview" in card["options"]
    store.create("chat", {"role": "assistant", "content": "Fixture exhausted budget.",
                          "actions": [], "recovery_card": card}, project_id=project_id)
    page.reload()
    page.get_by_role("button", name=project_name, exact=False).click()
    page.get_by_label("\u9009\u62e9\u8fd0\u884c\u8bb0\u5f55").select_option(run["id"])
    page.get_by_title("\u901a\u4fe1\u62d3\u6251", exact=True).click()
    page.locator(".inspector-tabs button").first.click()
    trigger = page.locator(".navigator-recovery-card").get_by_role(
        "button", name="\u51c6\u5907\u65b0\u5f00\u53d1\u7248\u672c", exact=True)
    expect(trigger).to_be_visible()
    trigger.click()
    modal = page.locator(".modal")
    expect(modal).to_be_visible()
    expect(modal.locator("textarea").first).to_have_value("Synthetic original task requirement")
    expect(modal.get_by_text("\u4e0d\u4f1a\u81ea\u52a8\u542f\u52a8", exact=False)).to_be_visible()
    confirm = modal.get_by_role("button", name="\u51c6\u5907\u65b0\u8fd0\u884c\u8349\u7a3f", exact=True)
    expect(confirm).to_be_enabled()
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/revise")) as saved:
        confirm.click()
    assert saved.value.ok, saved.value.text()
    body = saved.value.request.post_data_json
    assert body["keep_task"] is True
    assert body["patch"]["task"] == "Synthetic original task requirement"
    project_budget = p["data"]["budget"]
    assert body["patch"]["budget"] == {
        "max_calls": project_budget["max_calls"],
        "max_tokens": project_budget["max_tokens"],
    }
    assert body["patch"]["budget"]["max_calls"] > 0 and body["patch"]["budget"]["max_tokens"] > 0
    assert body["feedback"]
    expect(modal).to_have_count(0, timeout=8000)
    assert store.get(run["id"])["data"]["status"] == "failed"


def run_browser(url, storage):
    from mas.store import Store

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel=os.environ.get("MAS_TEST_BROWSER", "msedge")
        )
        page = browser.new_page(viewport={"width": 1440, "height": 950})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        colors = page.evaluate("""() => {
          const fixture = document.createElement('section');
          fixture.className = 'context-modal';
          fixture.innerHTML = '<div class="model-activity"><div class="live-call-preview"><pre>模型候选文档正文</pre></div></div>';
          document.body.append(fixture);
          const style = getComputedStyle(fixture.querySelector('pre'));
          const result = { color: style.color, background: style.backgroundColor, wrap: style.whiteSpace };
          fixture.remove();
          return result;
        }""")
        assert colors == {
            "color": "rgb(38, 55, 82)",
            "background": "rgb(255, 255, 255)",
            "wrap": "pre-wrap",
        }
        config = page.request.get(url + "/api/bootstrap").json()
        headers = {"Origin": url, "X-CSRF-Token": config["csrf"]}
        page.get_by_title("设置", exact=True).click()
        page.get_by_role('button', name='检查演示文稿工具').click()
        expect(page.get_by_text('平台后端 python-pptx：', exact=False)).to_be_visible()
        expect(page.get_by_text('软件存在不代表 PPTX 已制作或逐页渲染成功', exact=False)).to_be_visible()
        ids = []
        for name in ("工作区甲", "工作区乙"):
            response = page.request.post(
                url + "/api/projects",
                headers=headers,
                data={
                    "name": name,
                    "task": f"为{name}完成修改并保留回归测试",
                    "profile": "patch" if name.endswith("甲") else "standard",
                },
            )
            assert response.ok, response.text()
            ids.append(response.json()["id"])
        source = page.request.post(
            url + f"/api/projects/{ids[0]}/documents/text", headers=headers,
            data={"name": "知识来源.md", "text": "可核对的来源"},
        )
        assert source.ok, source.text()
        other_source = page.request.post(
            url + f'/api/projects/{ids[1]}/documents/text', headers=headers,
            data={'name': '另一项目资料.md', 'text': '不得跨项目选择'},
        )
        assert other_source.ok, other_source.text()
        page.reload()
        expect(page.get_by_role("heading", level=1)).to_be_visible()
        page.get_by_role("button", name="工作区乙", exact=False).click()
        expect(page.get_by_role("heading", name="工作区乙")).to_be_visible()
        page.get_by_role("button", name="工作区甲", exact=False).click()
        expect(page.get_by_role("heading", name="工作区甲")).to_be_visible()
        page.get_by_role("button", name="项目知识", exact=True).click()
        panel = page.locator(".knowledge-panel")
        expect(panel.get_by_text("暂无运行观察。", exact=False)).to_be_visible()
        expect(panel.get_by_role("button", name="保存候选")).to_have_count(0)
        legacy = page.request.post(
            url + f"/api/projects/{ids[0]}/knowledge", headers=headers,
            data={"document_id": source.json()["id"], "text": "隔离浏览器历史候选"},
        )
        assert legacy.ok, legacy.text()
        store = Store(Path(storage) / "studio.sqlite3")
        run = store.create("run", {"status": "needs_input", "delivery_check": {
            "passed": False, "code_version": "fixture-v1"}}, project_id=ids[0])
        node = store.create("node", {"status": "completed", "attempt": 2,
            "code_version": "fixture-v1", "test_result": {"passed": True}},
            project_id=ids[0], parent_id=run["id"])
        for _ in range(20):
            store.create("node", {"status": "failed"}, project_id=ids[0], parent_id=run["id"])
        panel.get_by_role("button", name="刷新观察").click()
        expect(panel.get_by_role("button", name="加载更多观察")).to_be_visible()
        panel.get_by_role("button", name="加载更多观察").click()
        expect(panel.get_by_text("节点 ID：" + node["id"], exact=False)).to_be_visible()
        expect(panel.get_by_text("运行 ID：" + run["id"], exact=False).first).to_be_visible()
        expect(panel.get_by_text("测试结果：通过；代码版本：fixture-v1；结果尝试：未知")).to_be_visible()
        expect(panel.get_by_text("交付检查：未通过；代码版本：fixture-v1")).to_be_visible()
        expect(panel.get_by_text("未独立核验，不自动复用").first).to_be_visible()
        expect(panel.get_by_text("当前状态：completed")).to_be_visible()
        observation = panel.locator('article').filter(has_text='节点 ID：' + node['id'])
        observation.get_by_text('保存为候选', exact=True).click()
        draft = observation.get_by_label('候选文本')
        assert node['id'] in draft.input_value() and '当前尝试：2' in draft.input_value()
        assert '测试结果：通过' in draft.input_value() and '结果尝试：未知' in draft.input_value()
        draft.fill('观察到测试通过，可进一步核查。')
        observation.get_by_role('button', name='保存候选').click()
        candidates = panel.get_by_role('region', name='观察候选')
        candidate = candidates.locator('article').filter(has_text='观察到测试通过，可进一步核查。')
        expect(candidate.get_by_text('来源版本有效', exact=False)).to_be_visible()
        uploaded = page.request.post(
            url + f'/api/projects/{ids[0]}/documents', headers=headers,
            multipart={'file': {'name': '上传资料.txt', 'mimeType': 'text/plain', 'buffer': b'uploaded'}},
        )
        assert uploaded.ok, uploaded.text()
        candidate.get_by_text('核验记录', exact=True).click()
        expect(candidate.get_by_text('系统只检查候选、来源和资料的绑定', exact=False)).to_be_visible()
        evidence = candidate.get_by_label('依据资料')
        expect(evidence.locator('option')).to_have_count(2)
        expect(evidence.locator('option').filter(has_text='另一项目资料')).to_have_count(0)
        evidence.select_option(source.json()['id'])
        candidate.get_by_label('适用范围').fill('本次测试范围')
        candidate.get_by_label('核验说明').fill('人工核对记录')
        candidate.get_by_role('button', name='保存核验记录').click()
        expect(candidate.get_by_text('绑定当前', exact=False)).to_be_visible()
        saved_id = page.request.get(url + f'/api/projects/{ids[0]}/knowledge/observation-candidates').json()['items'][0]['id']
        review_url = url + f'/api/projects/{ids[0]}/knowledge/observation-candidates/{saved_id}/reviews'
        for index in range(10):
            result = page.request.post(review_url, headers=headers, data={
                'candidate_version': 1, 'evidence_id': source.json()['id'],
                'evidence_version': source.json()['version'], 'scope': f'分页范围 {index}', 'note': '人工记录',
            })
            assert result.ok, result.text()
        candidate.get_by_role('button', name='刷新核验历史').click()
        candidate.get_by_role('button', name='加载更多核验记录').click()
        expect(candidate.get_by_text('本次测试范围', exact=False)).to_be_visible()
        candidate.get_by_role('button', name='纠正', exact=True).click()
        candidate.get_by_label('纠正文本').fill('纠正后的观察文本')
        candidate.get_by_role('button', name='提交纠正').click()
        candidate = candidates.locator('article').filter(has_text='纠正后的观察文本')
        expect(candidate.get_by_text('版本 2', exact=False).first).to_be_visible()
        expect(candidate.get_by_text('绑定失效', exact=False).first).to_be_visible()
        saved = page.request.get(url + f'/api/projects/{ids[0]}/knowledge/observation-candidates').json()['items'][0]
        assert saved['version'] == 2
        external = page.request.post(
            url + f"/api/projects/{ids[0]}/knowledge/observation-candidates/{saved['id']}/correct",
            headers=headers, data={'version': 2, 'text': '外部更新'})
        assert external.ok, external.text()
        candidate.get_by_label('适用范围').fill('冲突范围')
        candidate.get_by_label('核验说明').fill('冲突说明')
        candidate.get_by_role('button', name='保存核验记录').click()
        expect(panel.get_by_role('alert')).to_contain_text('刷新后')
        candidate = candidates.locator('article').filter(has_text='外部更新')
        expect(candidate.get_by_text('版本 3', exact=False).first).to_be_visible()
        assert candidate.get_by_label('核验说明').input_value() == '冲突说明'
        assert len(page.request.get(review_url).json()['items']) == 10
        replacement = page.request.post(
            url + f'/api/projects/{ids[0]}/documents/text', headers=headers,
            data={'name': '知识来源.md', 'text': '更新后的依据'},
        )
        assert replacement.ok, replacement.text()
        candidate.get_by_role('button', name='保存核验记录').click()
        expect(panel.get_by_role('alert')).to_contain_text('刷新后')
        expect(candidate.get_by_role('button', name='保存核验记录')).to_be_disabled()
        expect(candidate.get_by_text('绑定失效', exact=False).first).to_be_visible()
        candidate.get_by_label('依据资料').select_option(replacement.json()['id'])
        candidates.get_by_role('button', name='刷新候选').click()
        candidate = candidates.locator('article').filter(has_text='外部更新')
        expect(candidate).to_be_visible()
        candidate.get_by_text('修订历史', exact=True).click()
        expect(candidate.get_by_text('观察到测试通过，可进一步核查。', exact=True)).to_be_visible()
        store.patch(node['id'], {'status': 'failed'})
        candidates.get_by_role('button', name='刷新候选').click()
        expect(candidate.get_by_text('来源已变化或不可核查', exact=False)).to_be_visible()
        expect(candidate.get_by_role('button', name='保存核验记录')).to_be_disabled()
        candidate.get_by_role('button', name='刷新核验历史').click()
        expect(candidate.get_by_text('绑定失效', exact=False).first).to_be_visible()
        page.once('dialog', lambda dialog: dialog.accept())
        candidate.get_by_role('button', name='撤回候选').click()
        expect(candidate.get_by_text('已撤回', exact=False).first).to_be_visible()
        expect(candidate.get_by_text('版本 4', exact=False).first).to_be_visible()
        # Populate a second page through the real API, without invoking a worker.
        from mas import knowledge
        extra_ids = []
        for index in range(11):
            extra = store.create('run', {'status': 'completed'}, project_id=ids[0])
            extra_ids.append(extra['id'])
            knowledge.save_observation(store, ids[0], extra['id'], None, extra['version'], None, f'分页候选 {index}')
        candidates.get_by_role('button', name='刷新候选').click()
        expect(candidates.get_by_role('button', name='加载更多候选')).to_be_visible()
        candidates.get_by_role('button', name='加载更多候选').click()
        expect(candidates.locator('article')).to_have_count(12)
        candidates.get_by_label('搜索观察候选').fill('分页候选 10')
        candidates.get_by_role('button', name='搜索', exact=True).click()
        expect(candidates.locator('article')).to_have_count(1)
        expect(candidates.get_by_text('分页候选 10', exact=True).first).to_be_visible()
        candidates.get_by_role('button', name='查看全部').click()
        expect(candidates.get_by_role('button', name='加载更多候选')).to_be_visible()
        candidates.get_by_role('button', name='加载更多候选').click()
        expect(candidates.locator('article')).to_have_count(12)
        panel.get_by_role("button", name="查看历史").click()
        history = panel.locator(".knowledge-history")
        expect(history.get_by_text("隔离浏览器历史候选")).to_be_visible()
        page.once("dialog", lambda dialog: dialog.accept())
        history.get_by_role("button", name="撤回").click()
        expect(history.get_by_text("已撤回", exact=False)).to_be_visible()
        assert store.get(legacy.json()["id"])["data"]["status"] == "withdrawn"
        # Opening the details starts an asynchronous history fetch. Wait for that
        # exact response before holding the next fetch with a route.
        with page.expect_response(lambda response: '/observation-candidates/' + saved_id + '/reviews?' in response.url):
            candidate.get_by_text('核验记录', exact=True).click()
        expect(candidate.get_by_text('绑定失效', exact=False).first).to_be_visible()
        expect(candidate.get_by_role('button', name='刷新核验历史')).to_be_enabled()
        pending_reviews = []
        review_pattern = f'**/projects/{ids[0]}/knowledge/observation-candidates/{saved_id}/reviews?*'
        page.route(review_pattern, lambda route: pending_reviews.append((route, route.fetch())))
        candidate.get_by_role('button', name='刷新核验历史').click()
        for _ in range(100):
            if pending_reviews:
                break
            page.wait_for_timeout(20)
        assert pending_reviews
        pending = []
        candidate_pattern = f'**/projects/{ids[0]}/knowledge/observation-candidates?*'
        page.route(candidate_pattern, lambda route: pending.append((route, route.fetch())))
        candidates.get_by_role('button', name='刷新候选').click()
        for _ in range(100):
            if pending:
                break
            page.wait_for_timeout(20)
        assert pending
        page.get_by_role("button", name="工作区乙", exact=False).click()
        expect(page.get_by_role("heading", name="工作区乙")).to_be_visible()
        route, delayed = pending.pop()
        route.fulfill(response=delayed)
        route, delayed = pending_reviews.pop()
        route.fulfill(response=delayed)
        page.unroute(review_pattern)
        page.unroute(candidate_pattern)
        page.get_by_role("button", name="项目知识", exact=True).click()
        expect(page.locator(".knowledge-panel").get_by_text("暂无运行观察。", exact=False)).to_be_visible()
        expect(page.locator(".knowledge-panel").get_by_text(run["id"], exact=False)).to_have_count(0)
        expect(page.locator('.knowledge-panel').get_by_text('分页候选', exact=False)).to_have_count(0)
        page.get_by_role("button", name="工作区甲", exact=False).click()
        expect(page.get_by_role("heading", name="工作区甲")).to_be_visible()
        if os.environ.get("MAS_TEST_KNOWLEDGE_ONLY") == "1":
            assert not errors, errors
            browser.close()
            return
        # Keep observation fixtures from affecting the remaining workspace scenarios.
        with store.connect() as db:
            db.execute("DELETE FROM objects WHERE id=? OR parent_id=?", (run["id"], run["id"]))
            db.executemany("DELETE FROM objects WHERE id=? OR parent_id=?", [(id, id) for id in extra_ids])
        approved = page.request.post(
            url + f"/api/projects/{ids[0]}/graph/approve", headers=headers, data={}
        )
        assert approved.ok, approved.text()
        page.reload()
        expect(page.get_by_role("button", name="开始运行")).to_be_enabled()
        page.get_by_text("需求与资料", exact=True).click()
        expect(page.get_by_label("文档模式")).to_have_value("patch")
        page.get_by_text("交付实跑与必交产物", exact=True).click()
        page.get_by_label("运行入口").fill("run.py")
        page.get_by_label("必交产物（每行一个相对路径）").fill("result.csv")
        page.get_by_text("运行环境、批次和成果校验", exact=True).click()
        page.get_by_text("高级 JSON（批次与成果校验）", exact=True).click()
        config_field = page.get_by_label("运行配置 JSON")
        config_field.fill('{"max_seconds":')
        config_field.press("Tab")
        expect(page.get_by_text("请输入有效的配置对象。")).to_be_visible()
        expect(page.get_by_role("button", name="保存需求")).to_be_disabled()
        config_field.fill('{"batch_timeout":0}')
        config_field.press("Tab")
        with page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith(ids[0])
        ) as invalid:
            page.get_by_role("button", name="保存需求").click()
        assert invalid.value.status == 422
        valid_config = {"max_seconds": 60, "max_evaluations": 100, "args": ["甲配置"]}
        config_field.fill(json.dumps(valid_config, ensure_ascii=False))
        config_field.press("Tab")
        expect(page.get_by_label("实验总时长（秒）")).to_have_value("60")
        expect(page.get_by_label("正式运行参数（每行一个）")).to_have_value("甲配置")
        cwd = page.get_by_label("工作目录", exact=True)
        cwd.fill("experiments")
        cwd.press("Tab")
        valid_config["cwd"] = "experiments"
        assert json.loads(config_field.input_value()) == valid_config
        with page.expect_response(
            lambda response: response.request.method == "PUT"
            and response.url.endswith(ids[0])
        ) as first_save:
            page.get_by_role("button", name="保存需求").click()
        assert first_save.value.ok
        expect(page.get_by_role("button", name="开始运行")).to_be_disabled()
        response = page.request.get(url + "/api/projects/" + ids[0])
        data = response.json()["project"]["data"]
        assert data["delivery_entry"] == "run.py" and data["delivery_outputs"] == [
            "result.csv"
        ]
        assert not response.json()["graph"]["data"]["approved"]
        assert all(
            data["execution_config"][key] == value
            for key, value in valid_config.items()
        )

        expect(page.get_by_role("button", name="保存需求")).to_be_enabled()
        page.get_by_label("任务需求").fill("甲项目尚未保存的独立需求")
        page.get_by_role("button", name="工作区乙", exact=False).click()
        expect(page.get_by_role("heading", name="工作区乙")).to_be_visible()
        expect(page.get_by_label("项目名称")).to_have_value("工作区乙")
        expect(page.get_by_label("任务需求")).to_have_value(
            "为工作区乙完成修改并保留回归测试"
        )
        expect(page.get_by_label("文档模式")).to_have_value("standard")
        expect(config_field).to_have_value("")
        with page.expect_response(
            lambda response: response.request.method == "PUT"
            and response.url.endswith(ids[1])
        ) as save:
            page.get_by_role("button", name="保存需求").click()
        assert save.value.ok
        saved = page.request.get(url + "/api/projects/" + ids[1]).json()["project"][
            "data"
        ]
        assert (saved["name"], saved["task"], saved["profile"]) == (
            "工作区乙",
            "为工作区乙完成修改并保留回归测试",
            "standard",
        )
        assert not saved["delivery_entry"]
        assert saved["execution_config"] is None
        expect(page.get_by_role("button", name="保存需求")).to_be_enabled()
        from mas.store import Store

        store = Store(Path(storage) / "studio.sqlite3")
        before = store.get(ids[1], "project")
        action = store.create(
            "assistant_action",
            {
                "kind": "update_project",
                "status": "pending",
                "title": "补齐成果配置",
                "summary": "设置入口、参数和必交文件",
                "args": {"patch": {
                    "delivery_mode": "required",
                    "delivery_entry": "run_report.py",
                    "delivery_outputs": ["results/report.csv"],
                    "execution_config": {"args": ["--publish"]},
                }},
                "project_id": ids[1],
                "project_version": before["version"],
                "graph_version": store.get(before["data"]["graph_id"])["version"],
            },
            project_id=ids[1],
        )
        store.create(
            "chat",
            {"role": "assistant", "content": "已拟定成果配置。", "actions": [action["id"]]},
            project_id=ids[1],
        )
        page.reload()
        page.get_by_text("需求与资料", exact=True).click()
        page.get_by_label("任务需求").fill("乙项目还没有保存的补充需求")
        page.get_by_text("交付实跑与必交产物", exact=True).click()
        expect(page.get_by_label("运行入口", exact=True)).to_have_value("")
        card = page.locator(".assistant-action-card").filter(has_text="补齐成果配置")
        card.get_by_role("button", name="检查并确认").click()
        page.get_by_role("button", name="确认执行", exact=True).click()
        expect(page.get_by_label("运行入口", exact=True)).to_have_value("run_report.py")
        expect(page.get_by_label("必交产物（每行一个相对路径）", exact=True)).to_have_value("results/report.csv")
        expect(page.get_by_label("正式运行参数（每行一个）", exact=True)).to_have_value("--publish")
        expect(page.get_by_label("任务需求")).to_have_value("乙项目还没有保存的补充需求")
        with page.expect_response(
            lambda response: response.request.method == "PUT" and response.url.endswith(ids[1])
        ) as saved_after_action:
            page.get_by_role("button", name="保存需求").click()
        assert saved_after_action.value.ok, saved_after_action.value.text()
        expect(page.get_by_role("button", name="保存需求")).to_be_enabled()
        page.get_by_role("button", name="工作区甲", exact=False).click()
        expect(page.get_by_label("任务需求")).to_have_value("甲项目尚未保存的独立需求")
        assert json.loads(config_field.input_value())["args"] == ["甲配置"]

        import io
        from PIL import Image, ImageDraw

        pdf_buffer = io.BytesIO()
        original_page = Image.new("RGB", (700, 500), "white")
        ImageDraw.Draw(original_page).text(
            (40, 40), "Original formula: x squared + y squared", fill="black"
        )
        original_page.save(
            pdf_buffer, format="PDF", save_all=True, append_images=[original_page]
        )
        original_bytes = pdf_buffer.getvalue()
        uploaded = page.request.post(
            url + f"/api/projects/{ids[0]}/documents",
            headers=headers,
            multipart={
                "file": {
                    "name": "visual-reference.pdf",
                    "mimeType": "application/pdf",
                    "buffer": original_bytes,
                }
            },
        )
        assert uploaded.ok, uploaded.text()
        doc_id = uploaded.json()["id"]
        page.reload()
        page.get_by_text("需求与资料", exact=True).click()
        page.get_by_text("visual-reference.pdf", exact=True).first.click()
        original_image = page.get_by_alt_text("第 1 页原图")
        expect(original_image).to_be_visible()
        page.wait_for_function(
            "img => img.complete && img.naturalWidth > 500",
            arg=original_image.element_handle(),
        )
        expect(page.get_by_text("共 2 页", exact=True)).to_be_visible()
        page.get_by_role("button", name="下一页", exact=True).click()
        expect(page.get_by_alt_text("第 2 页原图")).to_be_visible()
        page.get_by_role("button", name="可检索文本", exact=True).click()
        expect(
            page.get_by_role("textbox", name="可检索文本", exact=False)
        ).to_be_visible()
        with page.expect_download() as original_download:
            page.get_by_role("link", name="下载原件", exact=True).click()
        assert original_download.value.path().read_bytes() == original_bytes
        page.locator(".modal footer").get_by_role(
            "button", name="关闭", exact=True
        ).click()
        from mas.document_evidence import publish, source_hash
        from mas.store import Store

        evidence_store = Store(Path(storage) / "studio.sqlite3")
        document = evidence_store.get(doc_id)
        publish(
            evidence_store,
            document,
            source_hash(Path(document["data"]["source_path"])),
            1,
            "Shared checked formula",
            "fixture",
        )
        page.get_by_text("visual-reference.pdf", exact=True).first.click()
        expect(page.get_by_text("Shared checked formula", exact=True)).to_be_visible()
        page.locator(".modal footer").get_by_role(
            "button", name="关闭", exact=True
        ).click()

        source = Path(data["root"]) / "workspace" / "sample.py"
        source.write_text("VALUE = 1\n", encoding="utf-8")
        page.reload()
        page.get_by_role("button", name="文档与代码", exact=False).click()
        page.get_by_role("button", name="展开", exact=True).click()
        page.get_by_role("treeitem", name="sample.py", exact=True).click()
        editor = page.locator(".cm-content")
        expect(editor).to_be_visible()
        editor.press("End")
        editor.press("Enter")
        page.keyboard.insert_text("SECOND = 2")
        with page.expect_event(
            "dialog", predicate=lambda dialog: "未保存" in dialog.message
        ) as prompt:
            page.once("dialog", lambda dialog: dialog.dismiss())
            page.get_by_role("button", name="工作区乙", exact=False).click()
        assert "未保存" in prompt.value.message
        expect(page.get_by_role("heading", name="工作区甲")).to_be_visible()
        page.get_by_role("button", name="保存", exact=True).click()
        expect(page.get_by_role("button", name="保存", exact=True)).to_be_disabled()
        assert "SECOND = 2" in source.read_text(encoding="utf-8")

        store = Store(Path(storage) / "studio.sqlite3")
        graph = response.json()["graph"]["data"]["graph"]
        runs = [
            store.create(
                "run",
                {"status": state, "budget": data["budget"], "graph": graph},
                project_id=ids[0],
            )["id"]
            for state in ("cancelled", "waiting_provider")
        ][::-1]
        definition = graph["nodes"][0]
        waiting_model = store.create("node", {
            "stage_id": definition["id"], "definition": definition, "round": 1,
            "status": "waiting_provider", "attempt": 2,
        }, project_id=ids[0], parent_id=runs[0])
        uncertain_calls = [
            store.create("call", {
                "node_id": waiting_model["id"], "node_attempt": attempt,
                "provider_id": "fixture", "model": "fixture", "status": "failed",
                "error_category": "provider_outcome_unknown", "error": "模型调用结果未知",
                "output": "partial output", "usage_known": False, "reservation_tokens": 512,
            }, project_id=ids[0], parent_id=runs[0])
            for attempt in (1, 2)
        ]
        page.reload()
        selector = page.get_by_label("选择运行记录")
        expect(selector).to_have_value(runs[0])
        page.get_by_role("button", name="恢复运行 " + runs[0][:8]).click()
        expect(page.get_by_role("button", name="查看原调用 " + uncertain_calls[0]["id"][:8])).to_have_count(0)
        page.get_by_role("button", name="查看原调用 " + uncertain_calls[1]["id"][:8]).click()
        context = page.locator(".context-modal")
        expect(context.get_by_text("已保留部分输出", exact=False)).to_be_visible()
        expect(context.get_by_text("512 Token", exact=False)).to_be_visible()
        context.locator("header button").click()
        page.locator(".modal footer").get_by_role("button", name="关闭", exact=True).click()
        selector.select_option(runs[1])
        expect(
            page.get_by_role("button", name="恢复运行 " + runs[1][:8])
        ).to_be_visible()
        page.get_by_role("button", name="移除当前运行").click()
        page.locator(".modal").get_by_role(
            "button", name="确认移除", exact=True
        ).click()
        expect(selector).to_have_value(runs[0])
        page.get_by_role("button", name="已移除的运行", exact=False).click()
        page.get_by_role("button", name="恢复到列表", exact=True).click()
        expect(selector.locator(f"option[value='{runs[1]}']")).to_have_count(1)
        page.locator(".modal footer").get_by_role(
            "button", name="关闭", exact=True
        ).click()

        store.patch(runs[0], {"status": "paused"})
        store.event(
            runs[0], "run.paused", {"message": "fixture reached stage boundary"}
        )
        page.get_by_role("button", name="追加运行预算", exact=True).click()
        checks = page.get_by_label("每个节点的累计草稿检查次数")
        expect(checks).to_have_value(str(data["budget"].get("max_node_checks", 6)))
        expect(checks).to_have_attribute("min", "1")
        expect(checks).to_have_attribute("max", "20")
        expect(page.get_by_text("草稿检查次数按节点跨尝试累计", exact=False)).to_be_visible()
        expect(page.get_by_role("checkbox", name="额度追加后继续执行")).not_to_be_checked()
        checks.fill("21")
        expect(page.get_by_role("button", name="确认追加预算")).to_be_disabled()
        checks.fill("0")
        expect(page.get_by_role("button", name="确认追加预算")).to_be_disabled()
        checks.fill("9")
        page.get_by_label("新的请求总上限").fill(str(data["budget"]["max_calls"]))
        page.get_by_label("新的 Token 总上限").fill(str(data["budget"]["max_tokens"]))
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/budget")) as increased_checks:
            page.get_by_role("button", name="确认追加预算").click()
        assert increased_checks.value.ok, increased_checks.value.text()
        payload = increased_checks.value.request.post_data_json
        assert payload["max_node_checks"] == 9 and payload["resume"] is False
        assert store.get(runs[0])["data"]["budget"]["max_node_checks"] == 9
        assert store.get(runs[0])["data"]["status"] == "paused"
        page.get_by_role("button", name="继续", exact=True).click()
        page.locator(".modal").get_by_role(
            "button", name="继续运行", exact=True
        ).click()
        expect(page.get_by_role("button", name="暂停", exact=True)).to_be_visible()
        page.get_by_role("button", name="追加运行预算", exact=True).click()
        page.locator(".modal").get_by_role(
            "button", name="确认追加", exact=False
        ).click()
        expect(page.locator(".modal")).to_have_count(0)
        expect(page.get_by_role("button", name="暂停", exact=True)).to_be_visible()
        assert (
            store.get(runs[0])["data"]["budget"]["max_calls"]
            == data["budget"]["max_calls"] + 20
        )
        with page.expect_response(
            lambda response: response.url.endswith("/control")
        ) as paused:
            page.get_by_role("button", name="暂停", exact=True).click()
        assert paused.value.ok and store.get(runs[0])["data"]["pause_requested"]

        check = {
            "entry": "run.py",
            "passed": False,
            "missing": [],
            "blocking": "experiment_budget",
            "outputs": [],
        }
        resources = {
            "chart.png": base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO/aNOsAAAAASUVORK5CYII="
            ),
            "large.csv": b"value\n" + b"1\n" * 1_100_000,
        }
        for name, content in resources.items():
            path = f"runs/{runs[0]}/artifacts/fixture/attempt-1/outputs/{name}"
            target = Path(data["root"]) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            check["outputs"].append(
                {
                    "path": name,
                    "artifact": path,
                    "bytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "download": True,
                }
            )
        store.patch(
            runs[0],
            {
                "status": "needs_input",
                "project_snapshot": {"execution_config": valid_config},
                "delivery_batches": {
                    "completed": {"first": []},
                    "seconds": 60,
                    "evaluations": 100,
                },
                "delivery_check": check,
            },
        )
        page.reload()
        expect(selector).to_have_value(runs[0])
        page.get_by_role("button", name="查看运行诊断").click()
        for name, content in resources.items():
            with page.expect_download() as download:
                page.get_by_role("link", name=f"{name} · 下载").click()
            assert download.value.suggested_filename == name
            assert download.value.path().read_bytes() == content
        page.locator(".modal footer").get_by_role(
            "button", name="关闭", exact=True
        ).click()
        page.get_by_role("button", name="追加运行预算").click()
        page.get_by_label("实验总时长（秒）").fill("120")
        page.get_by_label("声明求值总上限").fill("200")
        expect(page.get_by_label("额度追加后继续执行")).not_to_be_checked()
        page.get_by_label("额度追加后继续执行").check()
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/budget")
        ) as increased:
            page.get_by_role("button", name="确认追加预算").click()
        assert increased.value.ok, increased.value.text()
        resumed = store.get(runs[0])["data"]
        assert resumed["status"] == "queued"
        assert (
            resumed["delivery_max_seconds"],
            resumed["delivery_max_evaluations"],
        ) == (120, 200)
        assert resumed["delivery_batches"] == {
            "completed": {"first": []},
            "seconds": 60,
            "evaluations": 100,
        }
        store.patch(runs[0], {"status": "running", "delivery_check": {}})
        store.create(
            "node",
            {
                "stage_id": "requirements",
                "round": 1,
                "status": "needs_input",
                "definition": {
                    "id": "requirements",
                    "kind": "requirements",
                    "title": "需求分析",
                },
                "decision_request": {
                    "id": "levy-definition",
                    "requested_by": "需求分析",
                    "question": "应使用哪个公开定义？",
                    "reason": "课程摘录没有给出定义。",
                    "options": ["采用公开定义", "补充原始资料"],
                },
            },
            project_id=ids[0],
            parent_id=runs[0],
        )
        page.reload()
        page.get_by_role("button", name="回答待确认事项", exact=True).click()
        modal = page.locator(".modal")
        expect(modal.get_by_text("应使用哪个公开定义？", exact=False)).to_be_visible()
        expect(modal.get_by_text("采用公开定义", exact=True)).to_be_visible()
        submit = modal.get_by_role("button", name="提交答复", exact=True)
        expect(submit).to_be_disabled()
        modal.get_by_label("答复", exact=True).fill("确认采用公开定义")
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/control")
        ) as confirmation:
            submit.click()
        assert confirmation.value.ok, confirmation.value.text()
        assert (
            store.get(runs[0])["data"]["confirmed_decisions"][0]["answer"]
            == "确认采用公开定义"
        )
        assert (
            store.get(runs[0])["data"]["confirmed_decisions"][0]["id"]
            == "levy-definition"
        )
        assert store.get(runs[0])["data"]["status"] == "running"
        store.patch(runs[0], {"status": "needs_input", "document_ids": [doc_id]})
        waiting = store.create(
            "node",
            {
                "stage_id": "feasibility",
                "round": 1,
                "status": "needs_input",
                "definition": {
                    "id": "feasibility",
                    "kind": "feasibility",
                    "title": "可行性",
                },
                "error": "必要资料尚未读取",
                "required_unread": ["课程 PDF 第1、2页：没有可目视核对的原页内容。"],
            },
            project_id=ids[0],
            parent_id=runs[0],
        )
        page.reload()
        page.get_by_role("button", name="回答待确认事项", exact=True).click()
        with page.expect_response(
            lambda r: r.request.method == "POST"
            and r.url.endswith("/read-local-document")
        ) as local_read:
            page.get_by_role(
                "button", name="让节点读取已有原页（2 页）", exact=True
            ).click()
        assert local_read.value.ok, local_read.value.text()
        assert store.get(waiting["id"])["data"]["document_evidence_request"][
            "pages"
        ] == [1, 2]
        assert len(store.get(runs[0])["data"]["confirmed_decisions"]) == 1
        assert store.get(runs[0])["data"]["status"] == "queued"
        check_node_conversation(page, store, ids, graph, data["budget"])
        check_model_progress(page, store, ids[0], graph, data["budget"])
        from feedback_loops_browser import check_feedback_loops
        check_feedback_loops(page, url, store, headers)
        from file_scopes_browser import check_file_scopes
        check_file_scopes(page, url, headers)
        check_navigator_recovery(page, url, store, headers)
        check_navigator_reanalysis(page, url, store, headers)
        check_navigator_new_run(page, url, store, headers)
        check_compact_layout(page, url, store, headers)
        assert not errors, errors
        browser.close()


def main():
    dist = Path(os.environ.get("MAS_TEST_FRONTEND_DIST", ROOT / "frontend/dist"))
    assert (dist / "index.html").is_file(), "Build the frontend first"
    with tempfile.TemporaryDirectory(prefix="mas-browser-") as directory:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        env = {
            **os.environ,
            "MAS_DATA_DIR": directory,
            "MAS_PORT": str(port),
            "MAS_DISABLE_WORKER": "1",
        }
        os.environ["MAS_DATA_DIR"] = directory
        sys.path.insert(0, str(ROOT / "backend"))
        with (Path(directory) / "server.log").open("w+", encoding="utf-8") as log:
            dist_override = os.environ.get("MAS_TEST_FRONTEND_DIST")
            command = [sys.executable, "-m", "uvicorn", "mas.api:app", "--host", "127.0.0.1", "--port", str(port)]
            if dist_override:
                env["MAS_TEST_FRONTEND_DIST"] = dist_override
                command = [sys.executable, "-c", (
                    "import os; from pathlib import Path; import uvicorn; import mas.api as m; "
                    "m.DIST=Path(os.environ['MAS_TEST_FRONTEND_DIST']); "
                    "r=next(r for r in m.app.routes if getattr(r, 'name', None)=='assets'); "
                    "r.app.directory=str(m.DIST/'assets'); r.app.all_directories=[str(m.DIST/'assets')]; "
                    "uvicorn.run(m.app, host='127.0.0.1', port=int(os.environ['MAS_PORT']))"
                )]
            service = subprocess.Popen(
                command,
                cwd=ROOT / "backend",
                env=env,
                stdout=log,
                stderr=log,
            )
            try:
                for _ in range(80):
                    try:
                        with urlopen(url + "/api/health", timeout=0.5) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(0.25)
                else:
                    log.seek(0)
                    raise RuntimeError(log.read())
                run_browser(url, directory)
            finally:
                service.terminate()
                service.wait(timeout=10)
    print("Browser regression passed")


if __name__ == "__main__":
    main()
