"""Browser regression with a fresh storage directory and no model calls."""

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

        expect(page.get_by_role("button", name="保存需求")).to_be_enabled()
        page.get_by_label("任务需求").fill("甲项目尚未保存的独立需求")
        page.get_by_role("button", name="工作区乙", exact=False).click()
        expect(page.get_by_role("heading", name="工作区乙")).to_be_visible()
        expect(page.get_by_label("项目名称")).to_have_value("工作区乙")
        expect(page.get_by_label("任务需求")).to_have_value(
            "为工作区乙完成修改并保留回归测试"
        )
        expect(page.get_by_label("文档模式")).to_have_value("standard")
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
        expect(page.get_by_role("button", name="保存需求")).to_be_enabled()
        page.get_by_role("button", name="工作区甲", exact=False).click()
        expect(page.get_by_label("任务需求")).to_have_value("甲项目尚未保存的独立需求")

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
