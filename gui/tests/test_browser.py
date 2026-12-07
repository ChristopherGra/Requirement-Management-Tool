"""The handful of behaviours only a real browser can judge.

Everything here depends on layout, CSS or JavaScript — things no amount of
server-side assertion can reach. Three of this session's bugs lived exactly
here and were invisible to reading the code:

  * a selector that matched the toggle button instead of the row it named
  * a script addressing table cells by position after the columns moved
  * <input> silently deleting line breaks

They are marked `browser` and excluded from the default run: each costs a
browser launch, so the fast suite stays fast and this layer is something you
invoke deliberately (see docs/testing.md).

A dedicated server is started on an unused port against the throwaway database
from conftest, so these never touch a running dev server or real project data.
"""
import socket
import threading
import time

import pytest
import uvicorn

from rm_sprint.main import app

pytestmark = pytest.mark.browser


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    """The app on a real port, in a background thread.

    Playwright drives a real browser, which needs a real HTTP server —
    TestClient's in-process transport is not reachable from Chromium.
    """
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def page():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.js_errors = errors
        yield page
        browser.close()


@pytest.fixture
def table(page, server, db, seed_project, make_requirement, make_link):
    """A document with enough rows to drag, hide and expand things in."""
    project, doc = seed_project(code="B", label="Browser")
    parent = make_requirement(
        doc, "B-1", title="Parent", definition="A definition long enough to wrap.",
        compliance="C", applicability="Y",
    )
    for n in range(2, 8):
        child = make_requirement(
            doc, f"B-{n}", title=f"Child {n}", definition="Child definition.",
            compliance="PC", applicability="Y",
        )
        make_link(parent, child)
    db.commit()
    page.goto(f"{server}/projects/{project.slug}/documents/{doc.id}/requirements",
              wait_until="networkidle")
    page.evaluate("localStorage.clear()")
    page.reload(wait_until="networkidle")
    page.wait_for_timeout(300)
    page.js_errors.clear()
    return {"project": project, "doc": doc, "parent": parent}


def _widths(page):
    return page.evaluate(
        "Object.fromEntries([...document.querySelectorAll('thead th[data-col]')]"
        ".filter(th => getComputedStyle(th).display !== 'none')"
        ".map(th => [th.dataset.col, Math.round(th.getBoundingClientRect().width)]))"
    )


# --------------------------------------------------------------- layout

def test_resizing_a_column_leaves_the_others_alone(page, table):
    """The headline requirement, and the one that cannot be checked any other
    way: it is a property of the CSS table layout algorithm, not of any code.

    Under the original `table-layout: auto` the table was pinned to its
    container, so every pixel added to one column was taken from the others.
    """
    before = _widths(page)
    handle = page.locator("thead th[data-col='definition'] .col-resize-handle")
    box = handle.bounding_box()
    page.mouse.move(box["x"] + 3, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + 253, box["y"] + box["height"] / 2, steps=10)
    page.mouse.up()
    page.wait_for_timeout(200)
    after = _widths(page)

    assert after["definition"] - before["definition"] > 200
    moved = {k for k in before if k != "definition" and abs(after[k] - before[k]) > 1}
    assert moved == set()


def test_hiding_columns_does_not_break_the_resize_isolation(page, table):
    """The subtle half of the same problem.

    With columns hidden the table no longer fills its container, and a table
    stretched to its container has the fixed layout redistribute that slack
    across the real columns — reintroducing the bug precisely when you have
    tidied the view down to the columns you care about. A trailing spacer column
    absorbs it instead. Measured with slack present, because with the default
    column set there is almost none.
    """
    page.click("button.dropdown-toggle:has-text('Columns')")
    for key in ("title", "notes", "compliance_notes", "subsys_applicability"):
        page.uncheck(f"#colcheck-{key}")
    page.wait_for_timeout(200)
    before = _widths(page)
    page.evaluate(
        "(() => {const th = document.querySelector(\"thead th[data-col='definition']\");"
        " th.style.width = (parseFloat(getComputedStyle(th).width) + 200) + 'px';})()"
    )
    page.wait_for_timeout(200)
    after = _widths(page)
    moved = {k for k in before if k != "definition" and abs(after[k] - before[k]) > 1}
    assert moved == set()


def test_hidden_columns_leave_header_and_body_aligned(page, table):
    """Hiding is a class toggle applied to header and body cells separately;
    if the two ever disagree, every value in the row shifts one heading over."""
    page.click("button.dropdown-toggle:has-text('Columns')")
    page.uncheck("#colcheck-definition")
    page.wait_for_timeout(200)
    headers = page.evaluate("document.querySelectorAll('thead th:not(.hide-me)').length")
    per_row = page.evaluate(
        "(() => {const rows = [...document.querySelectorAll('tbody.req-group tr:not(.link-row)')];"
        " return [...new Set(rows.map(r => r.querySelectorAll('td:not(.hide-me)').length))];})()"
    )
    assert per_row == [headers]


def test_the_id_column_stays_put_when_scrolling_sideways(page, table):
    """The table is deliberately wider than the viewport once resized, and a
    Compliance value is meaningless without the requirement it belongs to.

    The overflow has to be created first: with the default column set the table
    fits, nothing scrolls, and the assertion would pass or fail on where the
    column happens to sit rather than on whether it is sticky.
    """
    page.evaluate(
        "(() => {const th = document.querySelector(\"thead th[data-col='definition']\");"
        " th.style.width = '900px';})()"
    )
    page.evaluate("document.querySelector('.table-responsive').scrollLeft = 400")
    page.wait_for_timeout(200)
    assert page.evaluate("document.querySelector('.table-responsive').scrollLeft") > 0

    offset = page.evaluate(
        "document.querySelector('tbody td.c-req_key').getBoundingClientRect().left"
        " - document.querySelector('.table-responsive').getBoundingClientRect().left"
    )
    assert abs(offset) < 2


# ------------------------------------------------------- Direct Links

def test_expanding_a_link_fetches_the_row(page, table):
    """Rows are not pre-rendered hidden — on the largest real document, that was 2730 rows and
    29% of a 5.4 MB page, nearly all never opened.

    This also pins the bug where the lookup for "already expanded?" matched the
    toggle button (both carried data-row), so the first click silently took the
    collapse branch and no row ever appeared.
    """
    assert page.evaluate("document.querySelectorAll('tr.link-row').length") == 0
    page.locator("tbody .link-toggle").first.click()
    page.wait_for_selector("tr.link-row", timeout=8000)
    assert page.evaluate("document.querySelectorAll('tr.link-row').length") == 1


def test_expanding_twice_collapses_rather_than_refetching(page, table):
    button = page.locator("tbody .link-toggle").first
    button.click()
    page.wait_for_selector("tr.link-row", timeout=8000)
    button.click()
    page.wait_for_timeout(200)
    assert page.evaluate("document.querySelectorAll('tr.link-row:not(.d-none)').length") == 0


# ---------------------------------------------------------- editing

def test_clicking_a_definition_opens_it_for_editing(page, table):
    """Opening the full text and editing it are one state, so the clamped cell
    has to become a textarea holding exactly what was stored."""
    cell = page.locator("td.c-definition .cell-editable").first
    original = cell.inner_text().strip()
    cell.click()
    page.wait_for_timeout(200)
    assert page.locator("td.c-definition textarea").first.input_value().strip() == original


def test_saving_a_row_does_not_reload_the_page(page, table):
    """The whole reason the save is a background fetch: a plain form post
    rebuilds a page that is megabytes on a real document."""
    page.evaluate("window.__stillHere = true")
    cell = page.locator("td.c-definition .cell-editable").first
    cell.click()
    page.wait_for_timeout(200)
    page.locator("td.c-definition textarea").first.fill("Edited in the browser.")
    row = page.locator("tbody.req-group tr:not(.link-row)").filter(
        has=page.locator("td.c-definition textarea")
    ).first
    row.locator("button:has-text('Save')").click()
    page.wait_for_timeout(900)
    assert page.evaluate("window.__stillHere") is True
    assert "Edited in the browser." in page.locator(
        "td.c-definition .cell-editable"
    ).first.inner_text()


def test_typing_N_echoes_the_compliance_rule(page, table):
    """The rule is enforced on the server; the echo exists so you see it happen
    rather than discovering it after a save."""
    row = page.locator("tbody.req-group tr:not(.link-row)").first
    row.locator("input[name='applicability']").fill("N")
    page.wait_for_timeout(200)
    assert row.locator("input[name='compliance']").input_value() == "-"


def test_no_javascript_errors_anywhere(page, table):
    """A blanket check. JS fails silently in a way Python does not — a broken
    handler leaves the page looking fine and simply not working."""
    page.locator("tbody .link-toggle").first.click()
    page.wait_for_timeout(600)
    page.locator("td.c-definition .cell-editable").first.click()
    page.wait_for_timeout(200)
    assert [e for e in page.js_errors if "favicon" not in e.lower()] == []
