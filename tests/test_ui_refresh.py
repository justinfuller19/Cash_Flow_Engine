import re

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.ui_refresh import GLOBAL_STYLES, enhance_html


def test_enhance_html_adds_one_navigation_and_dialog_script():
    html = "<!doctype html><html><head><title>Page</title></head><body><main>Hello</main></body></html>"
    rendered = enhance_html(html, current_path="/checklist")
    assert rendered.count('aria-label="Main navigation"') == 1
    assert rendered.count('src="/ui/interface.js"') == 1
    assert 'href="/checklist" aria-current="page"' in rendered
    assert 'href="#main-content"' in rendered
    assert '<main id="main-content" tabindex="-1">' in rendered
    assert rendered.index('id="cfe-ui-refresh"') < rendered.index("</head>")
    assert enhance_html(rendered) == rendered


def test_enhance_html_preserves_explicit_navigation_and_auth_pages():
    html = '<html><head></head><body><nav aria-label="Main navigation">Existing</nav></body></html>'
    assert enhance_html(html).count('aria-label="Main navigation"') == 1
    fragment = '<html><style>body{color:black}</style><body><main>Login</main></body></html>'
    auth = enhance_html(fragment, include_navigation=False)
    assert 'aria-label="Main navigation"' not in auth
    assert 'src="/ui/interface.js"' in auth
    assert auth.index('id="cfe-ui-refresh"') < auth.index("<style>")
    assert 'id="cfe-ui-refresh"' in enhance_html("<body><main>Fragment</main></body>")


def test_home_has_one_shared_header_and_prioritizes_cash_actions():
    html = TestClient(app).get("/").text
    assert html.count('aria-label="Main navigation"') == 1
    assert html.count('src="/brand/cash-flow-engine-logo.png"') == 1
    assert html.count('href="/account"') == html.count('href="/logout"') == 1
    assert html.count('id="confirm-cash"') == 1
    assert 'href="/transactions?record=expense"' in html
    assert 'href="/transactions?record=income"' in html
    assert 'id="safe-cash"' in html
    assert 'id="cash-now"' in html
    assert 'id="reserved-cash"' in html
    assert 'id="buffer-cash"' in html
    assert 'href="/pay-periods#forecast-warnings"' in html
    assert 'href="/transactions?filter=review"' in html
    for retired in ("href=\"/weekly\"", "href=\"/planner\"", 'class="nav-group"', 'id="dashboard-cash-snapshot-form"'):
        assert retired not in html


def test_cash_confirmation_lives_in_shared_dialog():
    client = TestClient(app)
    setup = client.get("/setup").text
    shared = client.get("/ui/interface.js")
    assert 'href="/?confirm_cash=1"' in setup
    assert 'id="settings-form"' not in setup
    assert shared.status_code == 200
    assert 'element("dialog"' in shared.text
    assert 'showModal()' in shared.text
    assert "starting_cash_includes_scheduled_activity" in shared.text
    assert "confirm_reserved_bill_impact" in shared.text


@pytest.mark.parametrize("path", [
    "/", "/login", "/register", "/account", "/setup", "/bills", "/savings",
    "/checklist", "/transactions", "/categories", "/pay-periods", "/pay-period-settings", "/settings-data",
    "/ui/interface.js", "/ui/dashboard.js", "/ui/transactions.js",
])
def test_reachable_app_ui_has_no_native_javascript_message_boxes(path):
    page = TestClient(app).get(path, follow_redirects=False)
    assert page.status_code == 200
    assert not re.search(r"\b(?:alert|confirm|prompt)\s*\(", page.text)
    if path in {"/login", "/register"}:
        assert 'aria-label="Main navigation"' not in page.text
    elif not path.startswith("/ui/"):
        assert page.text.count('aria-label="Main navigation"') == 1


def test_brand_asset_and_legacy_logo_redirect():
    client = TestClient(app)
    response = client.get("/brand/cash-flow-engine-logo.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert response.content[25] == 6
    legacy = client.get("/brand/logo.svg", follow_redirects=False)
    assert legacy.status_code == 307
    assert legacy.headers["location"] == "/brand/cash-flow-engine-logo.png"


def test_shared_theme_is_light_and_includes_dialog_focus_styles():
    assert "prefers-color-scheme:dark" not in GLOBAL_STYLES
    assert "color-scheme:light" in GLOBAL_STYLES
    assert ".cfe-dialog::backdrop" in GLOBAL_STYLES
    assert ":focus-visible" in GLOBAL_STYLES
