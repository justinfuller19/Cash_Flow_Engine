(() => {
  "use strict";

  const ui = window.CashFlowUI;
  const {element: el, dollars, dateLabel} = ui;
  const find = id => document.getElementById(id);
  const cashButton = find("confirm-cash");
  const status = find("status");
  let busy = false;

  function link(label, url, className = "") {
    const node = el("a", className, label);
    node.href = url;
    return node;
  }

  function list(id, rows, empty, render) {
    const root = find(id);
    root.replaceChildren();
    if (!rows.length) root.append(el("li", "muted", empty));
    for (const row of rows) {
      const item = el("li", "dashboard-row");
      render(item, row);
      root.append(item);
    }
  }

  function renderMetrics(report, settings) {
    const confirmed = report.cash_baseline_confirmed;
    const paused = !confirmed || report.warnings.some(row => row.type === "horizon_limit");
    find("cash-now").textContent = dollars(report.current_cash_cents);
    find("cash-label").textContent = confirmed ? "Current cash" : "Estimated cash";
    find("cash-source").textContent = confirmed ? "Snapshot " + dateLabel(report.cash_snapshot_date, true) +
      (settings.starting_cash_is_stale ? " · update recommended" : "") : "Confirm your cash balance";
    find("cash-source").classList.toggle("dashboard-attention", settings.starting_cash_is_stale || !confirmed);
    find("safe-cash").textContent = paused ? "—" : dollars(report.safe_to_spend_cents);
    find("safe-note").textContent = !confirmed ? "Confirm current cash to calculate a spending limit." :
      paused ? "A known item is outside the planning horizon." :
      "Available for spending or extra debt payments.";
    find("reserved-cash").textContent = confirmed ? dollars(report.reserved_cash_cents) : "—";
    find("buffer-cash").textContent = dollars(report.end_of_period_target_cents);
    find("horizon").textContent = "Checked through " + dateLabel(report.horizon_end, true);
    find("forecast-badge").textContent = paused ? "Needs review" : "Forecast";
  }

  function renderWarnings(report) {
    const warnings = report.warnings;
    const visible = warnings.slice(0, 3);
    find("cfe-forecast-warning").hidden = !warnings.length;
    const root = find("forecast-warning-list");
    root.replaceChildren(...visible.map(warning => el("li", "", ui.warningText(warning))));
    find("forecast-warning-link").textContent = warnings.length > visible.length ?
      "Review all " + warnings.length + " warnings" : "Review forecast";
    const old = report.unconfirmed_schedule_count;
    const reconcile = find("reconcile");
    reconcile.hidden = !old;
    if (old) {
      find("reconcile-copy").textContent = old + (old === 1 ? " legacy entry awaits " : " legacy entries await ") +
        "confirmation before counting toward current cash.";
    }
  }

  function renderUpcoming(summary, today) {
    const [year, month, day] = today.split("-").map(Number);
    const end = ui.localDate(new Date(year, month - 1, day + 30));
    const rows = [
      ...summary.next_paydays.map(item => ({...item, label: "Expected paycheck", kind: "income"})),
      ...summary.upcoming_bills.map(item => ({...item, label: "Bill due", kind: "required"})),
      ...summary.upcoming_debts.map(item => ({...item, amount_cents: item.minimum_payment_cents,
        label: "Debt minimum", kind: "required"}))
    ].filter(row => row.date <= end).sort((a, b) => a.date.localeCompare(b.date) || a.name.localeCompare(b.name));
    list("upcoming", rows.slice(0, 8), "No scheduled cash activity in the next 30 days.", (item, row) => {
      const description = el("div");
      description.append(el("strong", "", row.name), el("small", "muted", row.label + " · " + dateLabel(row.date) +
        (row.date < today && row.kind === "required" ? " · past due" : "")));
      item.append(description, el("strong", row.kind === "income" ? "dashboard-inflow" : "", dollars(row.amount_cents)));
    });
  }

  function renderSavings(summary, report) {
    const plans = new Map(report.savings_goals.map(goal => [goal.goal_id, goal]));
    list("goals", summary.savings_goals, "No active savings goals.", (item, row) => {
      const body = el("div");
      const plan = plans.get(row.id);
      const next = plan?.periods.find(period => period.planned_contribution_cents);
      const balance = dollars(row.current_balance_cents);
      body.append(el("strong", "", row.name), el("small", "muted",
        (row.target_amount_cents ? balance + " of " + dollars(row.target_amount_cents) : balance + " saved") +
        (row.target_date ? " · due " + dateLabel(row.target_date, true) : "")));
      if (next) body.append(el("small", "", dollars(next.planned_contribution_cents) + " planned by " + dateLabel(next.date)));
      else if (plan && !row.target_date && row.contribution_per_period_cents) {
        body.append(el("small", "muted", dollars(row.contribution_per_period_cents) + " goal per pay period; no contribution funded."));
      }
      if (plan?.deadline_shortfall_cents) {
        body.append(el("small", "dashboard-attention", dollars(plan.deadline_shortfall_cents) + " projected deadline shortfall"));
      } else if (plan?.deadline_beyond_horizon) {
        body.append(el("small", "dashboard-attention", "Deadline outside the current forecast"));
      }
      item.append(body);
    });
  }

  function renderExtras(report) {
    const extras = report.extra_debt_recommendations;
    list("extra-debt", extras, "No extra payment recommended from today’s cash.", (item, row) => {
      const body = el("div");
      body.append(el("strong", "", row.name), el("small", "muted", "Up to " + dollars(row.amount_cents)));
      item.append(body, link("Record payment", "/transactions?extra_debt=" + row.debt_id + "&amount=" + row.amount_cents));
    });
  }

  async function reload() {
    const [report, summary, settings] = await Promise.all([
      ui.request("/api/cash-flow/pay-periods"), ui.request("/api/dashboard"), ui.request("/api/household/settings")
    ]);
    renderMetrics(report, settings);
    renderWarnings(report);
    renderUpcoming(summary, report.generated_on);
    renderSavings(summary, report);
    renderExtras(report);
    list("transactions", summary.recent_transactions, "No recorded transactions yet.", (item, row) => {
      const body = el("div");
      body.append(el("strong", "", row.description),
        el("small", "muted", dateLabel(row.transaction_date) + " · " + row.category));
      item.append(body, el("strong", "", dollars(row.amount_cents)));
    });
    find("checklist-summary").textContent = summary.pending_checklist_count ?
      summary.pending_checklist_count + " to review" : "Up to date";
  }

  cashButton.addEventListener("click", async () => {
    if (busy) return;
    busy = true;
    try {
      const snapshot = await ui.snapshotDialog(cashButton);
      if (snapshot) {
        await reload();
        ui.feedback(status, "Cash confirmed for " + dateLabel(snapshot.starting_cash_as_of_date, true) + ".");
      }
    } catch (error) {
      ui.feedback(status, error.message, true);
    } finally {
      busy = false;
    }
  });
  if (location.hash === "#dashboard-cash-snapshot-form" || new URLSearchParams(location.search).has("confirm_cash")) {
    cashButton.click();
    history.replaceState(null, "", "/");
  }
  reload().catch(error => ui.feedback(status, "Dashboard unavailable. " + error.message, true));
})();
