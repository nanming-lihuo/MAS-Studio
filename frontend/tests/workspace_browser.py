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
        page.get_by_role("button", name="工作区甲", exact=False).click()
        expect(page.get_by_label("任务需求")).to_have_value("甲项目尚未保存的独立需求")
        assert json.loads(config_field.input_value())["args"] == ["甲配置"]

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
