from app.ui_refresh import enhance_html


def _markup_before_script(html: str) -> str:
    return html.split('<script id="cfe-ui-interactions">', 1)[0]


def test_enhance_html_injects_shared_styles_and_primary_navigation():
    html = "<!doctype html><html><head><title>Page</title></head><body><main>Hello</main></body></html>"
    refreshed = enhance_html(html)
    markup = _markup_before_script(refreshed)
    assert 'id="cfe-ui-refresh"' in markup
    assert 'aria-label="Main navigation"' in markup
    assert 'href="/checklist"' in markup
    assert 'href="/transactions"' in markup
    assert markup.index('id="cfe-ui-refresh"') < markup.index("</head>")


def test_enhance_html_is_idempotent():
    html = "<html><head></head><body><main>Page</main></body></html>"
    refreshed = enhance_html(enhance_html(html))
    markup = _markup_before_script(refreshed)
    assert markup.count('id="cfe-ui-refresh"') == 1
    assert refreshed.count('id="cfe-ui-interactions"') == 1
    assert markup.count('class="cfe-global-nav"') == 1


def test_enhance_html_can_skip_navigation_for_auth_pages():
    html = "<html><head></head><body><form>Login</form></body></html>"
    refreshed = enhance_html(html, include_navigation=False)
    markup = _markup_before_script(refreshed)
    assert 'id="cfe-ui-refresh"' in markup
    assert 'class="cfe-global-nav"' not in markup
    assert 'id="cfe-ui-interactions"' in refreshed


def test_enhance_html_does_not_duplicate_existing_main_navigation():
    html = '<html><head></head><body><nav aria-label="Main navigation">Existing</nav></body></html>'
    refreshed = enhance_html(html)
    markup = _markup_before_script(refreshed)
    assert markup.count('aria-label="Main navigation"') == 1
    assert 'aria-label="Main navigation">Existing' in markup


def test_enhance_html_without_head_gets_styles():
    html = "<body><main>Fragment</main></body>"
    refreshed = enhance_html(html)
    markup = _markup_before_script(refreshed)
    assert markup.startswith("<body>")
    assert 'id="cfe-ui-refresh"' in markup
    assert 'aria-label="Main navigation"' in markup


def test_auth_page_without_head_gets_styles_but_no_navigation():
    html = '<!doctype html><html lang="en"><meta charset="utf-8"><title>Login</title><style>body{color:black}</style><body><main>Login</main></body></html>'
    refreshed = enhance_html(html, include_navigation=False)
    markup = _markup_before_script(refreshed)
    assert 'id="cfe-ui-refresh"' in markup
    assert markup.index('id="cfe-ui-refresh"') < markup.index("<style>")
    assert 'class="cfe-global-nav"' not in markup


def test_dashboard_exposes_cash_overview_and_forecast_warning():
    from app.main import home

    html = enhance_html(home())
    assert 'id="cfe-ui-interactions"' in html
    assert "actions.id='cfe-home-actions'" in html
    assert "Maximum spendable" in html
    assert "Estimated current cash" in html
    assert "Spendable while keeping target" in html
    assert 'id="cfe-forecast-warning"' in html
    assert 'href="/pay-periods#forecast-warnings"' in html
    assert "warningBox.hidden=!warnings.length" in html
    assert "firstBill.shortfall_cents" in html
    assert "x.paid_amount_cents" in html
    assert "free_to_spend_cents" not in html


def test_global_navigation_avoids_duplicate_brand_and_account_actions():
    from app.ui_refresh import GLOBAL_NAV, INTERACTION_SCRIPT

    assert 'CashFlow Engine</span>' not in GLOBAL_NAV
    assert 'cfe-nav-brand' not in GLOBAL_NAV
    more_menu = GLOBAL_NAV.split('class="cfe-more-menu">', 1)[1]
    assert 'href="/account">Account settings</a>' in more_menu
    assert 'href="/logout">Log out</a>' in more_menu
    assert 'Account settings' not in GLOBAL_NAV.split('class="cfe-more-menu">', 1)[0]
    assert 'Log out' not in GLOBAL_NAV.split('class="cfe-more-menu">', 1)[0]
    assert 'CashFlow Engine</span>' not in INTERACTION_SCRIPT


def test_enhance_html_keeps_top_title_but_removes_duplicate_account_header_links():
    html = '''<html><head></head><body><header class="app-header"><h1 class="brand">CashFlow Engine</h1><div class="account-links"><a href="/account">Account settings</a><a href="/logout">Log out</a></div></header><main>Page</main></body></html>'''
    refreshed = enhance_html(html)
    markup = _markup_before_script(refreshed)

    assert '<h1 class="brand">CashFlow Engine</h1>' in markup
    assert 'class="account-links"' not in markup
    assert 'href="/account">Account settings</a>' in markup
    assert 'href="/logout">Log out</a>' in markup
    nav = markup.split('aria-label="Main navigation"', 1)[1].split('</nav>', 1)[0]
    assert 'CashFlow Engine' not in nav
    assert nav.index('class="cfe-more-menu"') < nav.index('Account settings')
    assert nav.index('class="cfe-more-menu"') < nav.index('Log out')


def test_shared_styles_include_responsive_brand_logo():
    from app.ui_refresh import GLOBAL_STYLES

    assert ".cfe-brand-lockup" in GLOBAL_STYLES
    assert "max-width:100%" in GLOBAL_STYLES
    assert ".cfe-brand-logo{width:248px}" in GLOBAL_STYLES


def test_brand_logo_route_serves_transparent_png_and_redirects_old_url():
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    response = client.get("/brand/cash-flow-engine-logo.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert response.content[25] == 6  # PNG IHDR color type for RGBA.
    legacy = client.get("/brand/logo.svg", follow_redirects=False)
    assert legacy.status_code == 307
    assert legacy.headers["location"] == "/brand/cash-flow-engine-logo.png"


def test_dashboard_uses_the_brand_logo_in_its_header():
    from fastapi.testclient import TestClient
    from app.main import app

    response = TestClient(app).get("/")

    assert response.status_code == 200
    assert 'class="cfe-brand-lockup"' in response.text
    assert 'src="/brand/cash-flow-engine-logo.png"' in response.text


def test_non_dashboard_pages_get_shared_brand_header():
    html = "<html><head></head><body><main>Page</main></body></html>"
    refreshed = enhance_html(html)

    assert 'class="cfe-site-brand"' in refreshed
    assert 'src="/brand/cash-flow-engine-logo.png"' in refreshed

def test_shared_theme_stays_light_even_when_device_prefers_dark_mode():
    from app.ui_refresh import GLOBAL_STYLES

    assert "prefers-color-scheme:dark" not in GLOBAL_STYLES
    assert "color-scheme:light" in GLOBAL_STYLES
    assert "background:#f9fcfc" in GLOBAL_STYLES
    assert "#edf8f5" in GLOBAL_STYLES


def test_global_navigation_no_longer_exposes_legacy_weekly_workflow():
    from app.ui_refresh import GLOBAL_NAV, INTERACTION_SCRIPT

    assert 'href="/pay-periods"' in GLOBAL_NAV
    assert 'href="/weekly"' not in GLOBAL_NAV
    assert 'href="/weekly"' not in INTERACTION_SCRIPT

