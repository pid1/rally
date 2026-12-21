"""static/network_retry.js in a real browser.

A request can die on a keep-alive connection the server is closing: fetch()
rejects with a TypeError, Rally never sees it, and the page says "Failed to
save item" with nothing in the server's logs. The wrapper resends
such a request once, but only when sending it twice changes nothing. Each test
drops the network for a request with page.route() and counts what reached the
server.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def page(browser, live_server):
    context = browser.new_context()
    page = context.new_page()
    try:
        # Any page: base.html loads network_retry.js on every one.
        page.goto(f"{live_server}/styleguide", wait_until="domcontentloaded")
        yield page
    finally:
        context.close()


def drop_first(page, pattern, method, status=200, body="{}"):
    """Drop the first `method` request to `pattern` on the wire, answer the rest."""
    seen = []

    def handle(route):
        if route.request.method != method:
            route.continue_()
            return
        seen.append(route.request.post_data)
        if len(seen) == 1:
            route.abort("failed")
        else:
            route.fulfill(status=status, content_type="application/json", body=body)

    page.route(pattern, handle)
    return seen


SEND = """async ([method, url, body]) => {
    try {
        const init = { method, headers: { 'Content-Type': 'application/json' } };
        if (body !== null) init.body = body;
        const r = await fetch(url, init);
        return 'status ' + r.status;
    } catch (e) {
        return e.name;
    }
}"""


@pytest.mark.parametrize("method", ["PUT", "DELETE", "GET"])
def test_a_dropped_idempotent_request_is_sent_again(page, method):
    seen = drop_first(page, "**/api/todos/1", method)
    body = '{"completed": true}' if method == "PUT" else None
    assert page.evaluate(SEND, [method, "/api/todos/1", body]) == "status 200"
    assert len(seen) == 2
    # The resend carries the same body: checking off a task still checks it off.
    assert seen[0] == seen[1] == body


def test_a_dropped_post_is_not_sent_again(page):
    # A POST that failed after the server answered would add a second item.
    seen = drop_first(page, "**/api/shopping/items", "POST", status=201)
    got = page.evaluate(SEND, ["POST", "/api/shopping/items", '{"name": "Milk"}'])
    assert got == "TypeError"
    assert len(seen) == 1


def test_a_request_dropped_twice_still_fails(page):
    # One resend, not a loop: the page still says it failed.
    seen = []

    def handle(route):
        seen.append(1)
        route.abort("failed")

    page.route("**/api/todos/1", handle)
    assert page.evaluate(SEND, ["PUT", "/api/todos/1", "{}"]) == "TypeError"
    assert len(seen) == 2


def test_an_error_status_is_not_sent_again(page):
    # The server saw it and said no; sending it again would only repeat that.
    seen = []

    def handle(route):
        seen.append(1)
        route.fulfill(status=500, body="no")

    page.route("**/api/todos/1", handle)
    assert page.evaluate(SEND, ["PUT", "/api/todos/1", "{}"]) == "status 500"
    assert len(seen) == 1


def test_an_aborted_request_is_not_sent_again(page):
    seen = []
    page.route("**/api/todos/1", lambda route: seen.append(1))  # never answers
    got = page.evaluate(
        """async () => {
            const controller = new AbortController();
            const pending = fetch('/api/todos/1', { method: 'PUT', body: '{}',
                                                    signal: controller.signal });
            setTimeout(() => controller.abort(), 200);
            try { await pending; return 'resolved'; } catch (e) { return e.name; }
        }"""
    )
    assert got == "AbortError"
    assert len(seen) <= 1


@pytest.fixture(scope="module")
def own_server(tmp_path_factory):
    """A server of its own: the end-to-end test checks off a task, and the
    session's shared server is measured by other tests."""
    from .conftest import serve_rally

    with serve_rally(tmp_path_factory.mktemp("network-retry") / "rally.db") as base:
        yield base


def test_checking_off_a_task_survives_a_dropped_request(browser, own_server):
    """End to end on /todo: the first PUT is dropped, the task is still done."""
    context = browser.new_context()
    page = context.new_page()
    try:
        page.goto(f"{own_server}/todo", wait_until="networkidle")
        seen = []

        def handle(route):
            if route.request.method != "PUT":
                route.continue_()
                return
            seen.append(1)
            if len(seen) == 1:
                route.abort("failed")
            else:
                route.continue_()

        page.route("**/api/todos/*", handle)
        item = page.locator(".editable-item:not(.completed)").first
        task_id = item.get_attribute("data-id")
        # The resend is the PUT that gets an answer; then the list reloads.
        with page.expect_response(lambda r: r.request.method == "PUT"):
            item.locator("input[type=checkbox]").check()
        page.wait_for_load_state("networkidle")
        assert len(seen) == 2
        assert page.get_by_text("Failed to update task").count() == 0
        done = page.evaluate(
            "async (id) => (await (await fetch('/api/todos')).json())"
            ".find(t => String(t.id) === id).completed",
            task_id,
        )
        assert done is True
    finally:
        context.close()
