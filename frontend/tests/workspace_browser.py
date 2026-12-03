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
        page.reload()
        page.get_by_title("设置", exact=True).click()
        page.get_by_role("button", name="工作区乙", exact=False).click()
        expect(page.get_by_role("heading", name="工作区乙")).to_be_visible()
        page.get_by_role("button", name="工作区甲", exact=False).click()
        expect(page.get_by_role("heading", name="工作区甲")).to_be_visible()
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
        page.reload()
        selector = page.get_by_label("选择运行记录")
        expect(selector).to_have_value(runs[0])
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
        expect(page.get_by_label("额度追加后继续执行")).to_be_checked()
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
        from feedback_loops_browser import check_feedback_loops
        check_feedback_loops(page, url, store, headers)
        from file_scopes_browser import check_file_scopes
        check_file_scopes(page, url, headers)
        assert not errors, errors
        browser.close()


def main():
    assert (ROOT / "frontend/dist/index.html").is_file(), "Run npm run build first"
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
            service = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "mas.api:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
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
