"""CashFlow Engine FastAPI entry point."""
import sqlite3
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from . import database
from .household_schemas import (
    IncomeAmountOverrideCreate, IncomeAmountOverrideOut,
    IncomeSourceCreate, IncomeSourceOut, IncomeSourceUpdate,
    PersonCreate, PersonOut, PersonUpdate,
)
from .obligations import router as obligations_router
from .savings import router as savings_router
from .planning import router as planning_router
from .dashboard import router as dashboard_router
from .transactions import router as transactions_router
from .categories import router as categories_router
from .cash_flow import router as cash_flow_router
from .settings_data import router as settings_data_router
from .application_update import router as application_update_router
from .household import router as household_router
from .security import remote_access_guard
from .auth import (household_auth_guard, initialize_auth_database, login_page, register_page, login_route, register_route, logout_route, account_page, account_update_route)
from .ui_refresh import enhance_html
from .brand import BRAND_LOGO_PATH, BRAND_LOGO_URL


@asynccontextmanager
async def lifespan(_app: FastAPI):
    initialize_auth_database()
    database.initialize_database()
    yield


app = FastAPI(
    title="CashFlow Engine",
    description="Self-hosted household cash-flow planning with SQLite-backed household setup.",
    version="0.8.0",
    lifespan=lifespan,
)

app.include_router(obligations_router)
app.include_router(savings_router)
app.include_router(planning_router)
app.include_router(dashboard_router)
app.include_router(transactions_router)
app.include_router(categories_router)
app.include_router(cash_flow_router)
app.include_router(settings_data_router)
app.include_router(application_update_router)
app.include_router(household_router)
app.middleware("http")(household_auth_guard)
app.middleware("http")(remote_access_guard)

@app.middleware("http")
async def refresh_html_pages(request: Request, call_next):
    """Apply the shared responsive design to browser pages only."""
    response = await call_next(request)
    if request.url.path in {"/docs", "/redoc", "/openapi.json"}:
        return response
    if "text/html" not in response.headers.get("content-type", ""):
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    try:
        html = body.decode("utf-8")
    except UnicodeDecodeError:
        # The original streaming iterator has been consumed, so rebuild the
        # response body rather than returning an exhausted response object.
        headers = {
            key: value for key, value in response.headers.items()
            if key.lower() not in {"content-length", "content-encoding"}
        }
        return Response(
            content=body,
            status_code=response.status_code,
            headers=headers,
            media_type=response.headers.get("content-type", "text/html"),
            background=response.background,
        )
    html = enhance_html(
        html, include_navigation=request.url.path not in {"/login", "/register"}, current_path=request.url.path
    )
    headers = {
        key: value for key, value in response.headers.items()
        if key.lower() not in {"content-length", "content-encoding"}
    }
    return HTMLResponse(
        content=html,
        status_code=response.status_code,
        headers=headers,
        background=response.background,
    )



@app.get("/login", response_class=HTMLResponse)
def login_page_route():
    return login_page()


@app.post("/login")
async def login_post(request: Request):
    return await login_route(request)


@app.get("/register", response_class=HTMLResponse)
def register_page_route():
    return register_page()


@app.post("/register")
async def register_post(request: Request):
    return await register_route(request)


@app.get("/logout")
async def logout_get(request: Request):
    return await logout_route(request)


@app.post("/logout")
async def logout_post(request: Request):
    return await logout_route(request)


@app.get("/account", response_class=HTMLResponse)
def account_get():
    return account_page()


@app.post("/account", response_class=HTMLResponse)
async def account_post(request: Request):
    return await account_update_route(request)


@app.get(BRAND_LOGO_URL, include_in_schema=False)
def brand_logo():
    return FileResponse(
        BRAND_LOGO_PATH,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/brand/logo.svg", include_in_schema=False)
def legacy_brand_logo():
    return RedirectResponse(BRAND_LOGO_URL)


@app.get("/ui/{asset}", include_in_schema=False)
def ui_script(asset: str):
    if asset not in {"interface.js", "dashboard.js", "transactions.js"}:
        raise HTTPException(status_code=404)
    return FileResponse(BRAND_LOGO_PATH.parent / asset, media_type="application/javascript")


@app.get("/health")
def health():
    return {"status": "ok", "app": "CashFlow Engine"}


@app.get("/", response_class=HTMLResponse)
def home():
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cash overview · CashFlow Engine</title>
<style>
body{padding:24px 18px 48px}.dashboard{max-width:1180px}
.dashboard h1{margin:0 0 18px}.dashboard h2{margin:0}.dashboard p{margin:7px 0}
.dashboard .metrics{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);margin:0 0 16px;gap:14px}
.dashboard-metrics{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.dashboard-metrics .dashboard-current{grid-column:1/-1}
.dashboard-hero{padding:clamp(20px,3vw,32px);background:#e4f4eb;border-color:#bcded0;display:flex;flex-direction:column}
.dashboard-hero>strong{font-size:clamp(2.65rem,6vw,4rem);line-height:1.1;color:#165a45}
.dashboard-hero .cfe-actions{margin-top:auto;padding-top:16px}
.dashboard-hero .cfe-actions a{width:auto}
.dashboard-hero .dashboard-badge{width:max-content;color:#205a4a;background:#d1eadf;padding:2px 9px;border-radius:20px}
.dashboard-metrics small{display:block;margin-top:4px;font-size:.85rem}
.dashboard-balance-heading{display:flex;align-items:flex-start;justify-content:space-between;gap:10px;flex-wrap:wrap}
.dashboard-balance-heading button{font-size:.86rem;min-height:36px}
.dashboard-grid{display:grid;grid-template-columns:minmax(0,1.28fr) minmax(0,1fr);gap:16px;align-items:start}
.dashboard-stack{display:grid;gap:16px}.dashboard-list{list-style:none;padding:0;margin:8px 0 0}
.dashboard-list li{padding:10px 0;border-top:1px solid #e1ebec;overflow-wrap:anywhere}
.dashboard-list li:first-child{border-top:0}
.dashboard-row{display:flex;justify-content:space-between;gap:10px;align-items:flex-start}
.dashboard-row small{display:block;margin-top:2px}.dashboard-row>strong{flex:none;font-variant-numeric:tabular-nums}
.dashboard-row a{white-space:nowrap;font-size:.89rem}.dashboard-inflow{color:#17654e}
.dashboard-attention{color:#85500b!important}.dashboard .cfe-forecast-warning ul{padding-left:20px;margin:5px 0 0}
.dashboard section article{min-width:0}.dashboard .status{padding:12px;margin:0 0 14px}
.dashboard-review{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap}
@media(max-width:720px){.dashboard .metrics,.dashboard-grid{grid-template-columns:minmax(0,1fr)}
.dashboard h1{margin-bottom:12px}.dashboard-hero .cfe-actions a{flex:1 1 auto}}
</style></head><body><main class="dashboard">
<h1>Cash overview</h1>
<div id="status" class="status" role="status" hidden></div>
<section class="metrics" id="metrics" aria-label="Cash and reserves">
<article class="metric dashboard-hero">
<div class="cfe-section-header"><h2>Safe to spend</h2><span class="dashboard-badge" id="forecast-badge">Forecast</span></div>
<strong id="safe-cash">—</strong><p id="safe-note" class="muted">Calculating your spending limit…</p>
<div class="cfe-actions"><a class="cfe-button" href="/transactions?record=expense">Record spending</a>
<a class="cfe-secondary" href="/transactions?record=income">Record income</a></div>
</article>
<div class="dashboard-metrics">
<article class="metric dashboard-current"><div class="dashboard-balance-heading"><div><span id="cash-label">Current cash</span>
<strong id="cash-now">—</strong></div><button class="cfe-secondary" type="button" id="confirm-cash">Confirm cash</button></div>
<small class="muted" id="cash-source"></small></article>
<article class="metric"><span>Cash to keep</span><strong id="reserved-cash">—</strong>
<small class="muted">Protected for forecast commitments.</small></article>
<article class="metric"><span>Period-end buffer</span><strong id="buffer-cash">—</strong>
<small><a href="/pay-period-settings">Change buffer</a></small></article>
</div></section>
<section id="cfe-forecast-warning" class="cfe-forecast-warning" aria-live="polite" hidden>
<div><strong>Forecast needs attention</strong><ul id="forecast-warning-list"></ul></div>
<a href="/pay-periods#forecast-warnings" id="forecast-warning-link">Review forecast</a></section>
<section id="reconcile" class="cfe-forecast-warning" hidden>
<p id="reconcile-copy"></p><a href="/transactions?filter=review">Review legacy entries</a></section>
<div class="dashboard-grid">
<div class="dashboard-stack">
<section class="card"><div class="cfe-section-header"><h2>Upcoming cash activity</h2><a href="/pay-periods">View forecast</a></div>
<p class="muted" id="horizon"></p><ul id="upcoming" class="dashboard-list"><li class="muted">Loading…</li></ul></section>
<section class="card"><div class="cfe-section-header"><h2>Recently recorded</h2><a href="/transactions">View activity</a></div>
<ul id="transactions" class="dashboard-list"><li class="muted">Loading…</li></ul></section>
</div>
<div class="dashboard-stack">
<section class="card dashboard-review"><div><h2>Payday checklist</h2><p id="checklist-summary" class="muted">Loading…</p></div>
<a class="cfe-secondary" href="/checklist">Review actions</a></section>
<section class="card"><div class="cfe-section-header"><h2>Savings goals</h2><a href="/savings">Manage goals</a></div>
<ul id="goals" class="dashboard-list"><li class="muted">Loading…</li></ul></section>
<section class="card"><h2>Extra debt payments</h2><p class="muted">Extra payments use the same cash as discretionary spending.</p>
<ul id="extra-debt" class="dashboard-list"></ul><a href="/pay-period-settings">Change payment order</a></section>
</div></div>
</main><script src="/ui/dashboard.js"></script></body></html>"""


@app.get("/setup", response_class=HTMLResponse)
def household_setup():
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Household Setup · CashFlow Engine</title>
<style>
:root{font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#172033;background:#f3f6fa;font-synthesis:none}
*{box-sizing:border-box}body{margin:0;padding:24px 16px 48px}main{max-width:1050px;margin:0 auto}
header{margin:0 0 24px}h1{margin:0;color:#155e75;font-size:clamp(1.8rem,4vw,2.4rem)}h2{margin-top:0;font-size:1.2rem}
p{line-height:1.5}.muted{color:#5c687a}
.layout{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));gap:18px}
.card{background:white;border-radius:16px;padding:22px;box-shadow:0 8px 28px #172b4d0d;min-width:0}
label{display:block;font-size:.92rem;font-weight:650;margin:13px 0 6px}input,select{width:100%;padding:11px 12px;border:1px solid #cbd5e1;border-radius:9px;font:inherit;background:white;color:inherit}
button{margin-top:16px;border:0;border-radius:9px;background:#0e7490;color:white;padding:11px 16px;font:inherit;font-weight:700;cursor:pointer}
button:hover{background:#155e75}button:focus-visible,input:focus-visible,select:focus-visible,a:focus-visible{outline:3px solid #67e8f9;outline-offset:2px}
.status{margin:0 0 18px;padding:12px 14px;border-radius:10px;background:#e0f2fe;color:#075985}.status.error{background:#fee2e2;color:#991b1b}.status[hidden]{display:none}
.list{list-style:none;padding:0;margin:14px 0 0}.list li{border-top:1px solid #e5eaf0;padding:12px 0;overflow-wrap:anywhere}.list li:first-child{border-top:0}
.item-title{font-weight:700}.item-detail{font-size:.9rem;color:#5c687a;margin-top:3px}.empty{color:#64748b;font-style:italic}.small-button{margin:8px 8px 0 0;padding:7px 10px;font-size:.88rem}
@media(max-width:480px){body{padding:16px 10px 32px}.card{padding:17px}}
</style></head><body><main>
<header class="cfe-section-header"><div><h1>Household &amp; income</h1>
<p class="muted">Set up the people and paychecks used by your forecast.</p></div><a class="cfe-secondary" href="/?confirm_cash=1">Confirm cash on Home</a></header>
<div id="status" class="status" role="status" aria-live="polite" hidden></div>
<div class="layout">
<section class="card"><h2>Household members</h2><p class="muted">Add the people in your household. Income sources are linked to a member below.</p>
<form id="person-form">
<label for="person-name">Name</label><input id="person-name" name="name" maxlength="120" autocomplete="name" required>
<button type="submit">Add household member</button></form>
<ul id="people-list" class="list" aria-label="Saved household members"><li class="empty">Loading members…</li></ul>
</section>
<section class="card"><h2>Income sources</h2><p class="muted">Record net take-home pay and the next expected payday.</p>
<details class="cfe-add-form"><summary>Add an income source</summary><form id="income-form">
<label for="income-person">Household member</label><select id="income-person" name="person_id" required><option value="">Add a member first</option></select>
<label for="income-name">Income source</label><input id="income-name" name="name" maxlength="120" placeholder="e.g. Main paycheck" required>
<label for="income-amount">Net amount per paycheck ($)</label><input id="income-amount" name="amount" type="number" min="0" step="0.01" inputmode="decimal" required>
<label for="income-frequency">Pay frequency</label><select id="income-frequency" name="frequency" required>
<option value="weekly">Weekly</option><option value="biweekly" selected>Every two weeks</option><option value="semimonthly">1st and 15th</option><option value="twice_monthly_last">15th and last calendar day</option><option value="first_third_friday">1st and 3rd Friday</option><option value="last_business_day">Last business day</option><option value="monthly">Monthly (same date)</option><option value="irregular">One-time / irregular</option></select>
<label for="income-next">Next payday</label><input id="income-next" name="next_payday" type="date" required>
<label for="income-end">Last payday (optional)</label><input id="income-end" name="end_date" type="date"><p class="muted">Leave blank if this income is expected to continue indefinitely.</p>
<label><input id="income-active" name="active" type="checkbox" checked style="width:auto;margin-right:8px">This income is active</label>
<button type="submit">Add income source</button></form></details>
<ul id="income-list" class="list" aria-label="Saved income sources"><li class="empty">Loading income sources…</li></ul>
</section></div>
<p class="muted">Continue with Bills & Debt, Savings Goals, or your automatically generated Checklist. This screen does not connect to your bank or move money.</p>
</main>
<script>
const ui = window.CashFlowUI;
const statusBox = document.getElementById("status");
const peopleList = document.getElementById("people-list");
const incomeList = document.getElementById("income-list");
const personSelect = document.getElementById("income-person");
let people = [];
function showStatus(message, isError = false) {
  statusBox.textContent = message;
  statusBox.classList.toggle("error", isError);
  statusBox.hidden = false;
}
function dollars(cents) {
  return new Intl.NumberFormat(undefined, {style:"currency", currency:"USD"}).format(cents / 100);
}
function centsFromInput(value) {
  const amount = Number(value);
  if (!Number.isFinite(amount) || amount < 0) throw new Error("Enter a valid non-negative dollar amount.");
  return Math.round((amount + Number.EPSILON) * 100);
}
async function api(url, options = {}) {
  const response = await fetch(url, {headers:{"Content-Type":"application/json"}, ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "Please check the form and try again.";
    throw new Error(detail);
  }
  return data;
}
function addText(parent, tag, className, value) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.textContent = value;
  parent.appendChild(element);
  return element;
}
function emptyList(list, message) {
  list.replaceChildren();
  addText(list, "li", "empty", message);
}
function addSmallButton(parent, label, onClick, secondary = false) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "small-button";
  if (secondary) button.classList.add("cfe-secondary");
  button.textContent = label;
  button.addEventListener("click", event => {
    Promise.resolve(onClick(event)).catch(error => showStatus(error.message, true));
  });
  parent.appendChild(button);
  return button;
}
function renderPeople() {
  peopleList.replaceChildren();
  const selectedPerson = personSelect.value;
  personSelect.replaceChildren();
  const activePeople = people.filter((person) => person.active);
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = activePeople.length ? "Choose a member" : "Add an active member first";
  personSelect.appendChild(placeholder);
  for (const person of people) {
    const item = document.createElement("li");
    addText(item, "div", "item-title", person.name + (person.active ? "" : " · inactive"));
    addSmallButton(item, "Edit member", async (event) => {
      const saved = await ui.dialog({
        title:"Edit household member",
        fields:[{name:"name", label:"Name", value:person.name, maxLength:120, required:true, full:true}],
        onSubmit:values => ui.request("/api/people/" + person.id, {method:"PATCH", data:values})
      }, event.currentTarget);
      if (saved) await ui.refreshAfterSave(refresh,statusBox,"Household member updated.");
    }, true);
    addSmallButton(item, person.active ? "Deactivate member" : "Reactivate member", async () => {
      try {
        await api("/api/people/" + person.id, {method:"PATCH", body:JSON.stringify({active:!person.active})});
        await refresh(); showStatus("Household member status updated.");
      } catch (error) { showStatus(error.message, true); }
    }, true);
    addSmallButton(item, "Delete member", async (event) => {
      const deleted = await ui.confirmAction({
        title:"Delete " + person.name + "?",
        description:"This removes the household member and their income sources. Recorded transactions and saved plans remain.",
        submitLabel:"Delete member", destructive:true,
        onSubmit:() => ui.request("/api/people/" + person.id, {method:"DELETE"})
      }, event.currentTarget);
      if (deleted) await ui.refreshAfterSave(refresh,statusBox,"Household member deleted.");
    }, true);
    peopleList.appendChild(item);
    if (person.active) {
      const option = document.createElement("option");
      option.value = String(person.id);
      option.textContent = person.name;
      personSelect.appendChild(option);
    }
  }
  if (activePeople.some(person => String(person.id) === selectedPerson)) personSelect.value = selectedPerson;
  else if (activePeople.length === 1) personSelect.value = String(activePeople[0].id);
  if (!people.length) emptyList(peopleList, "No household members yet.");
}
function renderIncome(incomes) {
  incomeList.replaceChildren();
  for (const income of incomes) {
    const person = people.find((item) => item.id === income.person_id);
    const item = document.createElement("li");
    addText(item, "div", "item-title", income.name + " · " + dollars(income.net_amount_cents));
    addText(item, "div", "item-detail", (person ? person.name : "Unknown member") + " · " +
      income.frequency + " · next payday " + income.next_payday +
      (income.end_date ? " · ends " + income.end_date : " · no end date") + (income.active ? "" : " · inactive"));
    const endpoint = "/api/income-sources/" + income.id;
    const overridesEndpoint = endpoint + "/amount-overrides";
    addSmallButton(item, "Edit income", async (event) => {
      const frequencies = Array.from(document.getElementById("income-frequency").options,
        option => ({value:option.value, label:option.textContent}));
      const saved = await ui.dialog({
        title:"Edit income source",
        fields:[
          {name:"name", label:"Income source", value:income.name, maxLength:120, required:true, full:true},
          ui.money("net_amount_cents", "Net amount per paycheck ($)", income.net_amount_cents),
          {name:"frequency", label:"Pay frequency", type:"select", value:income.frequency, options:frequencies},
          {name:"next_payday", label:"Next payday", type:"date", value:income.next_payday, required:true},
          {name:"end_date", label:"Last scheduled payday (optional)", type:"date", value:income.end_date}
        ],
        onSubmit:values => ui.request(endpoint, {method:"PATCH", data:{...values, end_date:values.end_date || null}})
      }, event.currentTarget);
      if (saved) await ui.refreshAfterSave(refresh,statusBox,"Income source updated.");
    }, true);
    addSmallButton(item, "Temporary amount override", async (event) => {
      const saved = await ui.dialog({
        title:"Set a temporary paycheck amount",
        description:income.name + ". Use the same start and end date for one paycheck.",
        fields:[
          {name:"start_date", label:"Start date", type:"date", required:true},
          {name:"end_date", label:"End date (inclusive)", type:"date", required:true},
          ui.money("amount_cents", "Temporary amount ($)", income.net_amount_cents),
          {name:"reason", label:"Reason (optional)", maxLength:200}
        ],
        onMount:controls => controls.start_date.input.addEventListener("change", () => {
          const start = controls.start_date.input.value;
          controls.end_date.input.min = start;
          if (!controls.end_date.input.value) controls.end_date.input.value = start;
        }),
        onSubmit:values => ui.request(overridesEndpoint, {method:"POST", data:values})
      }, event.currentTarget);
      if (saved) await ui.refreshAfterSave(refresh,statusBox,"Temporary amount override saved.");
    }, true);
    addSmallButton(item, "Manage overrides", async (event) => {
      const button = event.currentTarget;
      const overrides = await ui.request(overridesEndpoint);
      if (!overrides.length) {
        showStatus("No temporary overrides are set for " + income.name + ".");
        return;
      }
      const deleted = await ui.dialog({
        title:"Remove a temporary override",
        description:"The regular paycheck amount will apply for the selected dates.",
        fields:[{name:"id", label:"Saved override", type:"select", required:true, full:true,
          options:[{value:"", label:"Choose an override"}, ...overrides.map(row => ({
            value:row.id, label:row.start_date + " to " + row.end_date + " · " + dollars(row.amount_cents) +
              (row.reason ? " · " + row.reason : "")
          }))]}],
        submitLabel:"Remove override", destructive:true,
        onSubmit:values => ui.request(overridesEndpoint + "/" + values.id, {method:"DELETE"})
      }, button);
      if (deleted) await ui.refreshAfterSave(refresh,statusBox,"Temporary amount override removed.");
    }, true);
    addSmallButton(item, income.active ? "Deactivate income" : "Reactivate income", async () => {
      try {
        await api("/api/income-sources/" + income.id, {method:"PATCH", body:JSON.stringify({active:!income.active})});
        await refresh(); showStatus("Income source status updated.");
      } catch (error) { showStatus(error.message, true); }
    }, true);
    addSmallButton(item, "Delete income", async (event) => {
      const deleted = await ui.confirmAction({
        title:"Delete " + income.name + "?",
        description:"This removes future paychecks from the forecast. Existing ledger entries remain.",
        submitLabel:"Delete income", destructive:true,
        onSubmit:() => ui.request(endpoint, {method:"DELETE"})
      }, event.currentTarget);
      if (deleted) await ui.refreshAfterSave(refresh,statusBox,"Income source deleted.");
    }, true);
    incomeList.appendChild(item);
  }
  if (!incomes.length) emptyList(incomeList, "No income sources yet.");
}
async function refresh() {
  const [members, incomes] = await Promise.all([api("/api/people"), api("/api/income-sources")]);
  people = members;
  renderPeople();
  renderIncome(incomes);
}
document.getElementById("person-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button");
  button.disabled = true;
  try {
    await api("/api/people", {method:"POST", body:JSON.stringify({
      name:form.elements.name.value.trim()
    })});
    form.reset();
    await refresh();
    showStatus("Household member saved.");
  } catch (error) { showStatus(error.message, true); }
  finally { button.disabled = false; }
});
document.getElementById("income-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button");
  button.disabled = true;
  try {
    await api("/api/income-sources", {method:"POST", body:JSON.stringify({
      person_id:Number(form.elements.person_id.value),
      name:form.elements.name.value.trim(),
      net_amount_cents:centsFromInput(form.elements.amount.value),
      frequency:form.elements.frequency.value,
      next_payday:form.elements.next_payday.value,
      end_date:form.elements.end_date.value || null,
      active:form.elements.active.checked
    })});
    const active = form.elements.active.checked;
    form.reset();
    form.elements.frequency.value = "biweekly";
    form.elements.active.checked = active;
    form.closest("details").open = false;
    await ui.refreshAfterSave(refresh,statusBox,"Income source saved.");
  } catch (error) { showStatus(error.message, true); }
  finally { button.disabled = false; }
});
document.getElementById("income-next").value = ui.localDate();
refresh().catch((error) => showStatus("Could not load saved household data: " + error.message, true));
</script></body></html>"""


@app.get("/api/people", response_model=list[PersonOut])
def list_people():
    with database.connect() as db:
        rows = db.execute(
            "SELECT id, name, active, created_at "
            "FROM persons ORDER BY id"
        ).fetchall()
    return [_person_out(row) for row in rows]


@app.post("/api/people", response_model=PersonOut, status_code=status.HTTP_201_CREATED)
def create_person(body: PersonCreate):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="name cannot be blank")
    with database.connect() as db:
        cursor = db.execute(
            "INSERT INTO persons (name) VALUES (?)",
            (name,)
        )
        row = db.execute(
            "SELECT id, name, active, created_at "
            "FROM persons WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
    return _person_out(row)


def _person_out(row) -> dict:
    return dict(row) | {"active": bool(row["active"])}


@app.patch("/api/people/{person_id}", response_model=PersonOut)
def update_person(person_id: int, body: PersonUpdate):
    updates = body.model_dump(exclude_unset=True)
    if "name" in updates:
        name = updates["name"].strip()
        if not name:
            raise HTTPException(status_code=422, detail="name cannot be blank")
        updates["name"] = name
    if "active" in updates:
        updates["active"] = int(updates["active"])
    if not updates:
        raise HTTPException(status_code=422, detail="no fields to update")
    try:
        with database.connect() as db:
            existing = db.execute(
                "SELECT id FROM persons WHERE id = ?", (person_id,)
            ).fetchone()
            if existing is None:
                raise HTTPException(status_code=404, detail="Household member not found")
            set_clause = ", ".join(f"{column} = ?" for column in updates)
            db.execute(
                f"UPDATE persons SET {set_clause} WHERE id = ?",
                (*updates.values(), person_id),
            )
            row = db.execute(
                "SELECT id, name, active, created_at "
                "FROM persons WHERE id = ?",
                (person_id,),
            ).fetchone()
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=422, detail="Update violates a database constraint"
        ) from exc
    return _person_out(row)


@app.delete("/api/people/{person_id}")
def delete_person(person_id: int):
    with database.connect() as db:
        cursor = db.execute("DELETE FROM persons WHERE id = ?", (person_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Household member not found")
    return {"deleted": True, "id": person_id}


@app.get("/api/income-sources", response_model=list[IncomeSourceOut])
def list_income_sources():
    with database.connect() as db:
        rows = db.execute(
            """SELECT id, person_id, name, net_amount_cents, frequency,
                      next_payday, active, end_date, created_at
               FROM income_sources ORDER BY next_payday, id"""
        ).fetchall()
    return [dict(row) | {"active": bool(row["active"])} for row in rows]


@app.post(
    "/api/income-sources",
    response_model=IncomeSourceOut,
    status_code=status.HTTP_201_CREATED,
)
def create_income_source(body: IncomeSourceCreate):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="name cannot be blank")
    try:
        with database.connect() as db:
            person = db.execute(
                "SELECT id FROM persons WHERE id = ?", (body.person_id,)
            ).fetchone()
            if person is None:
                raise HTTPException(status_code=404, detail="Household member not found")
            cursor = db.execute(
                """INSERT INTO income_sources
                   (person_id, name, net_amount_cents, frequency, next_payday, active, end_date)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    body.person_id, name, body.net_amount_cents, body.frequency,
                    body.next_payday.isoformat(), int(body.active),
                    body.end_date.isoformat() if body.end_date else None,
                ),
            )
            row = db.execute(
                """SELECT id, person_id, name, net_amount_cents, frequency,
                          next_payday, active, end_date, created_at
                   FROM income_sources WHERE id = ?""",
                (cursor.lastrowid,),
            ).fetchone()
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=422, detail="Income source violates a database constraint") from exc
    return dict(row) | {"active": bool(row["active"])}


@app.patch("/api/income-sources/{income_id}", response_model=IncomeSourceOut)
def update_income_source(income_id: int, body: IncomeSourceUpdate):
    updates = body.model_dump(exclude_unset=True)
    if "name" in updates:
        name = updates["name"].strip()
        if not name:
            raise HTTPException(status_code=422, detail="name cannot be blank")
        updates["name"] = name
    if "next_payday" in updates:
        updates["next_payday"] = updates["next_payday"].isoformat()
    if "end_date" in updates and updates["end_date"] is not None:
        updates["end_date"] = updates["end_date"].isoformat()
    if "active" in updates:
        updates["active"] = int(updates["active"])
    if not updates:
        raise HTTPException(status_code=422, detail="no fields to update")
    try:
        with database.connect() as db:
            existing = db.execute(
                "SELECT id FROM income_sources WHERE id = ?", (income_id,)
            ).fetchone()
            if existing is None:
                raise HTTPException(status_code=404, detail="Income source not found")
            if "person_id" in updates:
                person = db.execute(
                    "SELECT id FROM persons WHERE id = ?", (updates["person_id"],)
                ).fetchone()
                if person is None:
                    raise HTTPException(
                        status_code=404, detail="Household member not found"
                    )
            set_clause = ", ".join(f"{column} = ?" for column in updates)
            db.execute(
                f"UPDATE income_sources SET {set_clause} WHERE id = ?",
                (*updates.values(), income_id),
            )
            row = db.execute(
                """SELECT id, person_id, name, net_amount_cents, frequency,
                          next_payday, active, end_date, created_at
                   FROM income_sources WHERE id = ?""",
                (income_id,),
            ).fetchone()
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=422, detail="Update violates a database constraint"
        ) from exc
    return dict(row) | {"active": bool(row["active"])}



@app.get("/api/income-sources/{income_id}/amount-overrides", response_model=list[IncomeAmountOverrideOut])
def list_income_amount_overrides(income_id: int):
    with database.connect() as db:
        exists = db.execute("SELECT id FROM income_sources WHERE id = ?", (income_id,)).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail="Income source not found")
        rows = db.execute(
            """SELECT id, income_source_id, start_date, end_date, amount_cents, reason, created_at
               FROM income_amount_overrides WHERE income_source_id = ?
               ORDER BY start_date, end_date, id""",
            (income_id,),
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/api/income-sources/{income_id}/amount-overrides", response_model=IncomeAmountOverrideOut, status_code=status.HTTP_201_CREATED)
def create_income_amount_override(income_id: int, body: IncomeAmountOverrideCreate):
    try:
        with database.connect() as db:
            exists = db.execute("SELECT id FROM income_sources WHERE id = ?", (income_id,)).fetchone()
            if exists is None:
                raise HTTPException(status_code=404, detail="Income source not found")
            overlap = db.execute(
                """SELECT id FROM income_amount_overrides
                   WHERE income_source_id = ? AND start_date <= ? AND end_date >= ?""",
                (income_id, body.end_date.isoformat(), body.start_date.isoformat()),
            ).fetchone()
            if overlap:
                raise HTTPException(status_code=409, detail="This date range overlaps an existing amount override")
            cursor = db.execute(
                """INSERT INTO income_amount_overrides
                   (income_source_id, start_date, end_date, amount_cents, reason)
                   VALUES (?, ?, ?, ?, ?)""",
                (income_id, body.start_date.isoformat(), body.end_date.isoformat(),
                 body.amount_cents, body.reason.strip()),
            )
            row = db.execute(
                """SELECT id, income_source_id, start_date, end_date, amount_cents, reason, created_at
                   FROM income_amount_overrides WHERE id = ?""", (cursor.lastrowid,)
            ).fetchone()
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=422, detail="Amount override violates a database constraint") from exc
    return dict(row)


@app.delete("/api/income-sources/{income_id}/amount-overrides/{override_id}")
def delete_income_amount_override(income_id: int, override_id: int):
    with database.connect() as db:
        cursor = db.execute(
            "DELETE FROM income_amount_overrides WHERE id = ? AND income_source_id = ?",
            (override_id, income_id),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Amount override not found")
    return {"deleted": True, "id": override_id}


@app.delete("/api/income-sources/{income_id}")
def delete_income_source(income_id: int):
    with database.connect() as db:
        cursor = db.execute("DELETE FROM income_sources WHERE id = ?", (income_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Income source not found")
    return {"deleted": True, "id": income_id}


@app.post("/api/plan/preview")
def retired_plan_preview():
    """Reject previews from the retired single-payday allocation engine."""
    raise HTTPException(
        status_code=410,
        detail="Single-payday allocation previews were retired. Use the rolling three-month pay-period forecast.",
    )
