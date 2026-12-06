"""Exercise real cursor requests with a deliberately shortened initial UI page."""

from playwright.sync_api import expect


def check_run_history(page, url, store, project_id):
    original = store.page('run', project_id=project_id)['items'][0]
    for _ in range(2):
        store.create('run', {**original['data'], 'status': 'failed', 'loop_states': {}}, project_id=project_id)
    initial = store.page('run', project_id=project_id, limit=2)
    older = store.page('run', project_id=project_id, cursor=initial['next_cursor'])['items'][0]
    route_url = url + f'/api/projects/{project_id}'

    def small_initial_page(route):
        response = route.fetch()
        detail = response.json()
        detail['runs'] = initial['items']
        detail['runs_page'] = {key: initial[key] for key in ('has_more', 'next_cursor', 'limit')}
        detail['recommended_run_id'] = older['id']
        route.fulfill(response=response, json=detail)

    page.route(route_url, small_initial_page)
    try:
        page.reload()
        selector = page.get_by_label('选择运行记录')
        expect(selector.locator('option')).to_have_count(2)
        assert older['id'] != initial['items'][0]['id']
        expect(selector).to_have_value(initial['items'][0]['id'])
        with page.expect_response(lambda response: '/runs/page?' in response.url) as loaded:
            page.get_by_role('button', name='加载更早运行', exact=True).click()
        assert loaded.value.ok, loaded.value.text()
        expect(selector.locator('option')).to_have_count(3)
        expect(page.get_by_role('button', name='加载更早运行', exact=True)).to_have_count(0)
        selector.select_option(older['id'])
        expect(selector).to_have_value(older['id'])
        page.reload()
        expect(selector).to_have_value(initial['items'][0]['id'])
    finally:
        page.unroute(route_url, small_initial_page)
