"""Shared presentation layer for the CashFlow Engine UI."""
import re

from .brand import BRAND_LOGO_IMG

GLOBAL_STYLES = """<style id="cfe-ui-refresh">\n.cfe-site-brand{display:flex;align-items:center;margin:0 0 12px;padding:4px 2px}
.cfe-brand-lockup{max-width:100%;min-width:0}
.cfe-brand-logo{display:block;width:288px;max-width:100%;height:auto;aspect-ratio:72/11;object-fit:cover}
.cfe-auth-brand{margin-bottom:16px}
@media(max-width:600px){.cfe-site-brand{margin-bottom:8px}.cfe-brand-logo{width:248px}}
:root{font-family:Inter,system-ui,-apple-system,"Segoe UI",sans-serif;color:#173642;background:#f9fcfc;color-scheme:light;--ink:#173642;--muted:#526972;--line:#e1ebec;--card:#fff}
*,*::before,*::after{box-sizing:border-box}html{min-width:0;scroll-behavior:smooth}body{margin:0!important;color:var(--ink);background:radial-gradient(ellipse at top,#edf8f5,#f9fcfc 560px);line-height:1.55}main{width:min(1180px,100%);margin-inline:auto}
h1,h2,h3,h4{color:#153b47;line-height:1.25;letter-spacing:-.025em}h1{font-size:clamp(1.65rem,3vw,2.25rem)}h2{font-size:clamp(1.08rem,2vw,1.28rem)}a{color:#086d75;text-underline-offset:.18em}a:hover{color:#064e55}
button,input,select,textarea{font:inherit}button{min-height:42px;border:1px solid transparent;border-radius:10px;padding:9px 14px;background:#167d83;color:white;font-weight:750;cursor:pointer}button:hover{background:#11636a}button:disabled{opacity:.55;cursor:not-allowed}button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:3px solid #55bdb5;outline-offset:2px}
input,select,textarea{max-width:100%;min-height:44px;border:1px solid #c5d4d8;border-radius:9px;padding:9px 11px;color:#172b3a;background:white}label{display:block;margin-bottom:5px;color:#304b58;font-size:.9rem;font-weight:700}
table{width:100%;border-collapse:separate;border-spacing:0;overflow:hidden;border-radius:10px}th{background:#eaf3f2;color:#244651;font-size:.82rem;text-align:left}th,td{padding:11px 13px;border-bottom:1px solid var(--line);vertical-align:top}
.card,section.card,.metric{background:var(--card);border:1px solid #e0e9ea;border-radius:16px;box-shadow:0 5px 20px #1b454d0a}.card{padding:clamp(16px,2.5vw,24px);min-width:0}.grid{gap:16px}.metrics{gap:12px}.metric{padding:16px;min-width:0}.metric span{display:block;color:var(--muted);font-size:.86rem;font-weight:650}.metric strong{display:block;color:#0f6269;font-size:clamp(1.2rem,2.4vw,1.55rem);overflow-wrap:anywhere;margin-top:4px}
.muted,.detail,.item-detail{color:var(--muted)}.status{border:1px solid #b9e3df;background:#e8f8f5;color:#155a5a;border-radius:10px}.status.error,.error{border-color:#f1c7c7;background:#fff0ef;color:#a82f38}
.progress{height:9px;background:#e3ecec;border-radius:99px;overflow:hidden}.fill{height:100%;background:linear-gradient(90deg,#0f7779,#49a995);border-radius:inherit}
.cfe-global-nav{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:0 0 22px;padding:10px 12px;border:1px solid #dbe7e8;border-radius:14px;background:#ffffffeb;box-shadow:0 4px 16px #173d4409}
.cfe-global-nav>a,.cfe-more summary{display:inline-flex;align-items:center;justify-content:center;min-height:40px;padding:8px 11px;border:0;border-radius:9px;background:transparent;color:#355560;font-size:.88rem;font-weight:750;text-decoration:none;cursor:pointer;list-style:none}.cfe-global-nav>a:hover,.cfe-more summary:hover,.cfe-global-nav>a[aria-current=page]{background:#dff2ef;color:#104e53}
.cfe-more{position:relative}.cfe-more summary{width:100%}.cfe-more.is-current summary{color:#104e53;background:#dff2ef}.cfe-more summary::-webkit-details-marker{display:none}.cfe-more summary:after{content:"⌄";margin-left:7px}.cfe-more[open] .cfe-more-menu{position:absolute;z-index:20;right:0;top:calc(100% + 7px);display:grid;gap:3px;min-width:220px;padding:8px;border:1px solid var(--line);border-radius:12px;background:white;box-shadow:0 12px 30px #173d4420}.cfe-more-menu a{display:block;padding:9px 10px;border-radius:8px;color:#355560;text-decoration:none;font-size:.9rem}.cfe-more-menu a:hover,.cfe-more-menu a[aria-current=page]{background:#e5f4f1;color:#0e555d}
.cfe-forecast-warning{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin:0 0 16px;padding:14px 16px;border:1px solid #e8bd78;border-radius:12px;background:#fff4df;color:#75450a}.cfe-forecast-warning[hidden]{display:none}.cfe-forecast-warning strong{display:block;color:#75450a}.cfe-forecast-warning a{flex:0 0 auto;font-weight:800;color:#75450a}
@media(max-width:600px){body{padding:12px 12px 86px!important}main{width:100%}.cfe-global-nav{position:fixed;z-index:50;left:8px;right:8px;bottom:8px;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:2px;margin:0;padding:7px;border:1px solid #cddfdf;border-radius:16px;background:#fffffff5;box-shadow:0 8px 32px #173d4430}.cfe-global-nav>a,.cfe-more summary{min-width:0;min-height:46px;padding:7px 2px;font-size:.75rem;text-align:center}.cfe-more summary:after{display:none}.cfe-more[open] .cfe-more-menu{position:fixed;right:8px;bottom:68px;top:auto;max-height:60vh;overflow:auto;min-width:min(260px,calc(100vw - 16px))}.card{padding:16px}table{display:block;overflow-x:auto;white-space:nowrap}.grid{grid-template-columns:minmax(0,1fr)!important}}

@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;transition:none!important}}
[hidden]{display:none!important}
.cfe-shell{width:min(1180px,100%);margin-inline:auto}
.cfe-skip{position:absolute;top:8px;left:8px;z-index:60;transform:translateY(-150%);background:white;padding:8px}
.cfe-skip:focus{transform:none}
.cfe-section-header{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap}
.cfe-section-header h1,.cfe-section-header h2{margin:0}
.cfe-actions{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px}
.cfe-add-form{margin:12px 0}
.cfe-add-form>summary{width:max-content;max-width:100%;cursor:pointer;border:1px solid #a8c7c5;border-radius:10px;padding:8px 12px;color:#155752;font-weight:750}
.cfe-add-form>summary:hover,.cfe-add-form[open]>summary{background:#e8f5f1}
.cfe-add-form[open]>form{margin-top:10px}
.cfe-button,.cfe-secondary,.cfe-danger{display:inline-flex;align-items:center;justify-content:center;min-height:42px;padding:9px 14px;border-radius:10px;font-weight:750;text-decoration:none}
.cfe-button{background:#126960;border:1px solid #126960;color:white}
.cfe-button:hover{background:#0c554e;color:white}
button.cfe-secondary,a.cfe-secondary{background:#fff;border:1px solid #a8c7c5;color:#155752}
button.cfe-secondary:hover,a.cfe-secondary:hover{background:#e8f5f1;color:#104943}
button.cfe-danger{background:#9b3039;color:white}
button.cfe-danger:hover{background:#782630}
.cfe-more summary:focus-visible,summary:focus-visible{outline:3px solid #39a699;outline-offset:3px}
.cfe-more-menu a[aria-current=page]{font-weight:750}
.cfe-dialog{border:1px solid #b4cecc;border-radius:20px;padding:0;width:min(620px,calc(100% - 32px));max-width:none;max-height:calc(100dvh - 32px);color:var(--ink);background:#fff;box-shadow:0 18px 70px #102b3655;overscroll-behavior:contain}
.cfe-dialog::backdrop{background:#17374082}
body:has(.cfe-dialog[open]){overflow:hidden}
form.cfe-dialog-panel{display:flex;flex-direction:column;gap:0;align-items:stretch;min-width:0;margin:0;max-height:calc(100dvh - 34px)}
.cfe-dialog-header,.cfe-dialog-body,.cfe-dialog-actions{padding:16px 22px}
.cfe-dialog-header{margin:0;border-bottom:1px solid var(--line)}
.cfe-dialog-header h2{margin:0;font-size:1.32rem}
.cfe-dialog-header p{margin:8px 0 0;color:var(--muted)}
.cfe-dialog-body{min-height:0;overflow:auto}
.cfe-dialog-body:empty,.cfe-dialog-body:has(> .cfe-dialog-status[hidden]:only-child){padding:0}
.cfe-dialog-actions{display:flex;justify-content:flex-end;flex-wrap:wrap;gap:8px;border-top:1px solid var(--line);background:#f8fbfa}
.cfe-field-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.cfe-field-wide{grid-column:1/-1}
.cfe-dialog :is(input,select,textarea){width:100%;min-width:0;font-size:1rem}
.cfe-dialog label{overflow-wrap:anywhere;margin:0 0 5px}
.cfe-dialog button{margin:0}
.cfe-dialog .cfe-check{display:flex;align-items:flex-start;gap:9px}
.cfe-dialog input[type=checkbox]{width:1.15rem;min-height:0;height:1.15rem;margin:3px 0 0;flex:none}
.cfe-field small{display:block;margin-top:4px;line-height:1.4}
.cfe-field-error,.cfe-inline-error{color:#a82f38}.cfe-inline-error{display:block;margin:4px 0}
.cfe-dialog [aria-invalid=true]{border-color:#b53843}
.cfe-dialog-status{padding:12px;margin:14px 0 0}
.cfe-dialog [aria-disabled=true]{opacity:.55;cursor:wait}
.cfe-impact-list{padding-left:22px;margin:0}
.cfe-impact-list li+li{margin-top:6px}
@media(max-width:550px){.cfe-field-grid{grid-template-columns:minmax(0,1fr)}.cfe-dialog{width:calc(100% - 20px);max-height:calc(100dvh - 24px)}form.cfe-dialog-panel{max-height:calc(100dvh - 26px)}.cfe-dialog-header,.cfe-dialog-body,.cfe-dialog-actions{padding:13px 16px}.cfe-dialog-actions button{flex:1 1 auto}}
@media print{.cfe-shell,.cfe-skip,.cfe-dialog{display:none!important}}
</style>"""


PRIMARY_LINKS = (("/", "Home"), ("/checklist", "Checklist"), ("/transactions", "Activity"))
MORE_LINKS = (
    ("/pay-periods", "Pay-period forecast"),
    ("/setup", "Household &amp; income"),
    ("/bills", "Bills &amp; debt"),
    ("/savings", "Savings goals"),
    ("/pay-period-settings", "Pay period settings"),
    ("/settings-data", "Settings &amp; data"),
    ("/account", "Account settings"),
    ("/logout", "Log out"),
)
SHARED_SCRIPT = '<script src="/ui/interface.js" id="cfe-ui-interactions"></script>'


def _navigation(current_path: str) -> str:
    def link(destination: str, name: str) -> str:
        current = ' aria-current="page"' if destination == current_path else ""
        return f'<a href="{destination}"{current}>{name}</a>'

    primary = "".join(link(*item) for item in PRIMARY_LINKS)
    more = "".join(link(*item) for item in MORE_LINKS)
    more_class = "cfe-more is-current" if any(path == current_path for path, _ in MORE_LINKS) else "cfe-more"
    return (
        '<a class="cfe-skip" href="#main-content">Skip to content</a>'
        f'<div class="cfe-shell"><header class="cfe-site-brand">{BRAND_LOGO_IMG}</header>'
        '<nav class="cfe-global-nav" aria-label="Main navigation">'
        f'{primary}<details class="{more_class}"><summary>More</summary>'
        f'<div class="cfe-more-menu">{more}</div></details></nav></div>'
    )


def enhance_html(html: str, *, include_navigation: bool = True, current_path: str = "") -> str:
    """Add the shared style, dialog script and navigation to app HTML."""
    if 'id="cfe-ui-refresh"' not in html:
        assets = GLOBAL_STYLES + "\n" + SHARED_SCRIPT + "\n"
        head = re.search(r"</head\\s*>", html, re.I)
        style = re.search(r"<style(?:\\s[^>]*)?>", html, re.I)
        tag = re.search(r"<(?:html|body)(?:\\s[^>]*)?>", html, re.I)
        insertion = head.start() if head else style.start() if style else tag.end() if tag else 0
        html = html[:insertion] + assets + html[insertion:]
    if include_navigation and 'aria-label="Main navigation"' not in html:
        body = re.search(r"<body(?:\\s[^>]*)?>", html, re.I)
        if body:
            html = html[:body.end()] + "\n" + _navigation(current_path) + "\n" + html[body.end():]
            html = re.sub(r"<main(?=[\\s>])", '<main id="main-content" tabindex="-1"', html, count=1)
    return html
