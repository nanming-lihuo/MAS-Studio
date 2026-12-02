"""Capture real delivery screenshots for the completed optimization run.

Read-only against the live platform; no model calls and no workflow execution.
"""

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from mas.store import Store  # noqa: E402

BASE = "http://127.0.0.1:8877"
RUN_ID = "900cda241cb9401c"
OUT = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)

store = Store(Path(__file__).resolve().parents[1] / "data" / "studio.sqlite3")
pid = store.get(RUN_ID, "run")["project_id"]


def shot(page, name):
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    print("saved", name)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(channel="msedge")
    page = browser.new_page(viewport={"width": 1600, "height": 1000})
    page.goto(BASE)
    page.wait_for_timeout(1500)
    page.get_by_role("button", name="最优化作业", exact=False).first.click()
    page.wait_for_timeout(1500)
    shot(page, "01-project-overview")
    page.get_by_role("button", name="项目交付总览", exact=True).click()
    page.wait_for_timeout(1200)
    page.keyboard.press("Escape")
    page.wait_for_timeout(600)
    shot(page, "02-delivery-overview")
    page.keyboard.press("Escape")
    page.wait_for_timeout(600)
    page.get_by_role("button", name="查看运行总报告", exact=True).click()
    page.wait_for_timeout(1500)
    shot(page, "03-run-report")
    page.keyboard.press("Escape")
    page.wait_for_timeout(600)
    page.get_by_role("button", name="文档与代码", exact=False).first.click()
    page.wait_for_timeout(1200)
    shot(page, "04-files")
    browser.close()
print("PID", pid)
