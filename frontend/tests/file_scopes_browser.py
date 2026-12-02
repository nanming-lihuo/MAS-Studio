import re
from pathlib import Path

from playwright.sync_api import expect


def check_file_scopes(page, url, headers):
    project = page.request.post(url + '/api/projects', headers=headers,
                                data={'name': '文件分组验收', 'task': '显示当前源码与历史记录'}).json()
    root = Path(project['data']['root'])
    source = root / 'workspace/main.py'
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text('print("current")', encoding='utf-8')
    history = root / 'runs/legacy/artifacts/old-log.txt'
    history.parent.mkdir(parents=True)
    history.write_text('historical evidence', encoding='utf-8')
    page.reload()
    page.get_by_role('button', name='文件分组验收', exact=False).click()
    page.get_by_role('button', name=re.compile('文档与代码')).click()
    scope = page.get_by_label('文件分类')
    expect(scope).to_have_value('workspace')
    tree = page.get_by_role('tree', name='项目文件目录')
    expect(tree).to_contain_text('main.py')
    expect(tree).not_to_contain_text('old-log.txt')
    expect(page.locator('.files-count').first).to_contain_text('工作区文件 1')
    scope.select_option('')
    page.get_by_role('button', name='展开', exact=True).click()
    expect(tree).to_contain_text('old-log.txt')
    # Opening a linked report reveals its category rather than keeping a hidden scope.
    if page.get_by_role('button', name='打开总体报告', exact=True).count():
        scope.select_option('workspace')
        page.get_by_role('button', name='打开总体报告', exact=True).click()
        expect(scope).to_have_value('reports')
