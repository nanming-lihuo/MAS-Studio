import re
from pathlib import Path

from playwright.sync_api import expect
from PIL import Image


def check_file_scopes(page, url, headers):
    project = page.request.post(url + '/api/projects', headers=headers,
                                data={'name': '文件分组验收', 'task': '显示当前源码与历史记录'}).json()
    root = Path(project['data']['root'])
    source = root / 'workspace/main.py'
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text('print("current")', encoding='utf-8')
    (root / 'workspace/chart.svg').write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12">'
        '<circle cx="6" cy="6" r="5"/></svg>', encoding='utf-8',
    )
    Image.new('RGB', (12, 12), '#2563eb').save(root / 'workspace/chart.png')
    history = root / 'runs/legacy/artifacts/old-log.txt'
    history.parent.mkdir(parents=True)
    history.write_text('historical evidence', encoding='utf-8')
    for index in range(1005):
        (history.parent / f'history-{index:04d}.txt').write_text('record', encoding='utf-8')
    file_requests = []
    page.on('request', lambda request: file_requests.append(request.url)
            if request.url.split('?')[0].endswith('/files') and request.method == 'GET' else None)
    page.reload()
    page.get_by_role('button', name='文件分组验收', exact=False).click()
    assert not file_requests, 'Full file scan should wait until the file tab opens'
    with page.expect_request(lambda request: request.url.split('?')[0].endswith('/files')):
        page.get_by_role('button', name=re.compile('文档与代码')).click()
    scope = page.get_by_label('文件分类')
    expect(scope).to_have_value('workspace')
    tree = page.get_by_role('tree', name='项目文件目录')
    expect(tree).to_contain_text('main.py')
    expect(tree).not_to_contain_text('old-log.txt')
    expect(page.locator('.files-count').first).to_contain_text('工作区文件 3')
    scope.select_option('')
    search = page.get_by_placeholder('搜索项目文件')
    search.fill('history-1004.txt')
    expect(tree).to_contain_text('history-1004.txt')
    expect(page.locator('.files-count').first).to_contain_text('全目录匹配 1 项')
    search.fill('')
    scope.select_option('workspace')
    expect(page.get_by_role('button', name='加载更多文件')).to_be_visible()
    page.get_by_role('button', name='加载更多文件').click()
    expect(page.locator('.files-count').first).to_contain_text('已载入 1009 / 1009 项')
    expect(page.get_by_role('button', name='加载更多文件')).to_have_count(0)
    page.get_by_role('button', name='检查遗留临时目录', exact=True).click()
    expect(page.get_by_text('没有已登记的遗留临时目录。', exact=True)).to_be_visible()
    page.get_by_role('treeitem', name='chart.svg').click()
    expect(page.get_by_alt_text('SVG 预览：workspace/chart.svg')).to_be_visible()
    page.get_by_role('button', name='放大', exact=True).click()
    expect(page.locator('.svg-controls')).to_contain_text('125%')
    page.get_by_role('button', name='适应宽度', exact=True).click()
    expect(page.locator('.svg-controls')).to_contain_text('100%')
    page.get_by_role('treeitem', name='chart.png').click()
    image = page.get_by_alt_text('PNG 预览：workspace/chart.png')
    expect(image).to_be_visible()
    expect(image).to_have_js_property('naturalWidth', 12)
    expect(page.locator('.document-area').get_by_role('button', name='存为资料', exact=True)).to_be_disabled()
    scope.select_option('')
    page.get_by_role('button', name='展开', exact=True).click()
    expect(tree).to_contain_text('old-log.txt')
    # Opening a linked report reveals its category rather than keeping a hidden scope.
    if page.get_by_role('button', name='打开总体报告', exact=True).count():
        scope.select_option('workspace')
        page.get_by_role('button', name='打开总体报告', exact=True).click()
        expect(scope).to_have_value('reports')
