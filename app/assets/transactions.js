(() => {
  "use strict";

  const ui = window.CashFlowUI;
  const {element: el, dollars, dateLabel} = ui;
  const find = id => document.getElementById(id);
  const feedback = (text, error) => ui.feedback(find("status"), text, error);
  const types = [
    {value: "expense", label: "Expense"},
    {value: "income", label: "Income"},
    {value: "transfer", label: "Transfer"}
  ];
  const filters = {recorded: "Recorded", future: "Future-dated", review: "Needs confirmation"};
  const params = new URLSearchParams(location.search);
  let activeFilter = filters[params.get("filter")] ? params.get("filter") : "recorded";
  let rows = [];
  let catalog;

  function action(text, handler, className = "cfe-secondary") {
    const button = el("button", className, text);
    button.type = "button";
    button.addEventListener("click", async () => {
      try {
        await handler(button);
      } catch (error) {
        if (error !== ui.cancelled) feedback(error.message, true);
      }
    });
    return button;
  }

  function classify(row) {
    if (row.is_unconfirmed_schedule) return "review";
    return row.transaction_date > ui.localDate() ? "future" : "recorded";
  }

  function typeName(type) {
    return types.find(option => option.value === type)?.label || type;
  }

  function savingsMarker(notes) {
    return (notes || "").split(";").find(part => /^cashflow_savings_goal_id=\d+$/.test(part));
  }

  function visibleNotes(row) {
    if (!row.notes || row.is_unconfirmed_schedule) return "";
    return row.notes.split(";").filter(part => !/^cashflow_savings_goal_id=\d+$/.test(part)).join(";").trim();
  }

  async function fetchCatalog() {
    const [categories, income, bills, debt] = await Promise.all([
      ui.request("/api/categories"), ui.request("/api/income-sources"),
      ui.request("/api/bills"), ui.request("/api/debts")
    ]);
    catalog = {categories, income, bill: bills, debt};
    return catalog;
  }

  function categoryOptions(type) {
    return catalog.categories.filter(row => row.transaction_type === type)
      .map(row => ({value: row.name, label: row.name}));
  }

  function linkedOptions(type, originalLink) {
    const eligible = type === "income" ? ["income"] : type === "expense" ? ["bill", "debt"] : [];
    const labels = {income: "Paycheck", bill: "Bill", debt: "Debt"};
    return [{value: "", label: "Unlinked"}, ...eligible.flatMap(kind => catalog[kind]
      .filter(row => row.active || originalLink === kind + ":" + row.id)
      .map(row => ({value: kind + ":" + row.id, label: labels[kind] + " · " + row.name})))];
  }

  function linkedName(row) {
    if (!row.linked_obligation_type) return savingsMarker(row.notes) ? "Savings contribution" : "";
    const kind = row.linked_obligation_type;
    const item = catalog?.[kind]?.find(record => record.id === row.linked_obligation_id);
    return item ? "Linked to " + item.name : "Linked " + kind;
  }

  async function transactionDialog({row, initial = {}, trigger}) {
    if (!catalog) await fetchCatalog();
    const type = row?.transaction_type ?? initial.type ?? "expense";
    const originalLink = row?.linked_obligation_type ? row.linked_obligation_type + ":" + row.linked_obligation_id : "";
    const currentLink = originalLink || initial.link || "";
    const marker = savingsMarker(row?.notes);
    const title = row ? "Edit transaction" : initial.extra ? "Record extra debt payment" :
      type === "income" ? "Record income" : "Record transaction";
    const description = row?.is_unconfirmed_schedule ?
      "Editing this legacy entry does not confirm it as actual. Review the details and confirm it separately." :
      initial.extra ? "Enter the payment you already made. The suggested amount is a planning limit." :
      "Enter what moved in or out of cash. A future date is shown as planned activity.";
    const response = await ui.dialog({
      title, description, focus: initial.extra ? "amount" : undefined, submitLabel: row ? "Save transaction" : "Record transaction",
      fields: [
        {name: "type", label: "Type", type: "select", value: type, options: types},
        {name: "date", label: "Date", type: "date", value: row?.transaction_date ?? ui.localDate(), required: true},
        {name: "description", label: "Description", value: row?.description ?? initial.description, maxLength: 200,
          required: true, full: true},
        ui.money("amount", "Amount ($)", row ?
          (type === "transfer" ? row.amount_cents : Math.abs(row.amount_cents)) : initial.amount,
          {negative: true, zero: false, help: "Expenses are saved as outflows. Transfers can be signed."}),
        {name: "category", label: "Category", type: "select", value: row?.category ?? "other", required: true,
          options: categoryOptions(type)},
        {name: "link", label: "Scheduled item", type: "select", value: currentLink, options: linkedOptions(type, originalLink),
          full: true, help: "Link a paycheck, bill, or debt to reconcile it with the forecast."},
        {name: "extra", label: "Extra principal only", type: "checkbox",
          value: row?.extra_debt_payment ?? initial.extra, help: "Keep the scheduled minimum due."},
        {name: "account", label: "Account (optional)", maxLength: 120, value: row?.account_name},
        {name: "notes", label: "Notes (optional)", maxLength: 1000, value: row ? visibleNotes(row) : ""}
      ],
      onMount(controls) {
        controls.type.input.disabled = Boolean(marker);
        const showExtra = () => {
          controls.extra.row.hidden = !controls.link.input.value.startsWith("debt:");
        };
        const fillForType = () => {
          const newType = controls.type.input.value;
          ui.fillOptions(controls.category.input, categoryOptions(newType), controls.category.input.value || "other");
          ui.fillOptions(controls.link.input, linkedOptions(newType, originalLink), controls.link.input.value);
          showExtra();
        };
        if (marker) controls.link.row.hidden = true;
        controls.type.input.addEventListener("change", fillForType);
        controls.link.input.addEventListener("change", showExtra);
        showExtra();
      },
      async onSubmit(values) {
        const kind = values.type || type;
        const [link = null, id] = (values.link || "").split(":").filter(Boolean);
        const amount = kind === "expense" ? -Math.abs(values.amount) :
          kind === "income" ? Math.abs(values.amount) : values.amount;
        const notes = marker ? marker + ";" + values.notes : values.notes || null;
        const payload = {
          transaction_type: kind, category: values.category, transaction_date: values.date,
          description: values.description, linked_obligation_type: link, linked_obligation_id: id ? Number(id) : null,
          extra_debt_payment: Boolean(values.extra), amount_cents: amount, account_name: values.account || null, notes
        };
        return ui.saveWithImpact("/api/transactions" + (row ? "/" + row.id : ""), row ? "PATCH" : "POST",
          payload, row ? "Save edit anyway" : "Record anyway");
      }
    }, trigger);

    if (response) {
      activeFilter = classify(response);
      await ui.refreshAfterSave(refresh,find("status"),row ? "Transaction updated." : "Transaction recorded.");
    }
  }

  async function validateLegacy(row, trigger) {
    const confirmed = await ui.confirmAction({
      title: "Confirm this entry as actual?",
      description: row.description + " · " + dollars(row.amount_cents) + " · " + dateLabel(row.transaction_date, true) +
        ". Confirm only if the amount and date match your account.",
      submitLabel: "Confirm actual entry",
      onSubmit: () => ui.saveWithImpact("/api/transactions/" + row.id, "PATCH",
        {confirm_scheduled_entry: true}, "Confirm anyway")
    }, trigger);
    if (confirmed) {
      await ui.refreshAfterSave(refresh,find("status"),"Actual entry confirmed.");
    }
  }

  async function deleteTransaction(row, trigger) {
    const deleted = await ui.confirmAction({
      title: "Delete this transaction?",
      description: row.description + " · " + dollars(row.amount_cents) + " · " + dateLabel(row.transaction_date, true) +
        ". This removes the entry from your ledger and reverses any linked balance change.",
      submitLabel: "Delete transaction", destructive: true,
      onSubmit: () => ui.request("/api/transactions/" + row.id, {method: "DELETE"})
    }, trigger);
    if (deleted) {
      await ui.refreshAfterSave(refresh,find("status"),"Transaction deleted.");
    }
  }

  function render() {
    const root = find("transactions");
    root.replaceChildren();
    for (const button of document.querySelectorAll("[data-filter]")) {
      const kind = button.dataset.filter;
      button.textContent = filters[kind] + " (" + rows.filter(row => classify(row) === kind).length + ")";
      button.setAttribute("aria-pressed", String(kind === activeFilter));
    }
    const visible = rows.filter(row => classify(row) === activeFilter);
    if (!visible.length) {
      const empty = {recorded: "No recorded transactions.", future: "No future-dated entries.",
        review: "No legacy entries need confirmation."};
      root.append(el("li", "muted", empty[activeFilter]));
    }
    for (const row of visible) {
      const item = el("li", "activity-row");
      const header = el("div", "activity-row-head");
      header.append(el("strong", "", row.description), el("strong",
        row.amount_cents < 0 ? "negative" : "positive", dollars(row.amount_cents)));
      const details = [dateLabel(row.transaction_date, true), typeName(row.transaction_type), row.category,
        linkedName(row), row.extra_debt_payment ? "Extra principal only" : "", row.account_name].filter(Boolean);
      item.append(header, el("div", "muted", details.join(" · ")));
      if (visibleNotes(row)) item.append(el("p", "activity-note muted", visibleNotes(row)));
      const controls = el("div", "cfe-actions");
      if (row.is_unconfirmed_schedule) {
        controls.append(action("Confirm actual", button => validateLegacy(row, button), ""));
      }
      controls.append(action("Edit", button => transactionDialog({row, trigger: button})),
        action("Delete", button => deleteTransaction(row, button)));
      item.append(controls);
      root.append(item);
    }
  }

  async function renderMatches() {
    const root = find("match-list");
    root.replaceChildren();
    let count = 0;
    for (const type of ["debt", "bill"]) {
      const path = "/api/" + type + "-payment-suggestions";
      const suggestions = await ui.request(path);
      for (const match of suggestions) {
        count++;
        const obligation = match[type + "_name"];
        const item = el("li", "activity-row");
        item.append(el("strong", "", match.description + " → " + obligation), el("div", "muted",
          dollars(Math.abs(match.amount_cents)) + " recorded " + dateLabel(match.transaction_date) +
          " · due " + dateLabel(match.due_date)), el("p", "activity-note muted", match.reason));
        const controls = el("div", "cfe-actions");
        controls.append(action("Confirm match", async button => {
          const saved = await ui.confirmAction({
            title: "Link this recorded payment?",
            description: match.description + " will be linked to " + obligation + " due " +
              dateLabel(match.due_date, true) + ". This reconciles the existing entry in the forecast.",
            submitLabel: "Link payment",
            onSubmit: () => ui.request(path + "/" + match.id + "/confirm", {method: "POST"})
          }, button);
          if (saved) {
            await ui.refreshAfterSave(refresh,find("status"),"Payment linked to " + obligation + ".");
          }
        }), action("Dismiss", async button => {
          button.disabled = true;
          try {
            await ui.request(path + "/" + match.id + "/dismiss", {method: "POST"});
            await renderMatches();
            feedback("Match dismissed.");
          } finally {
            button.disabled = false;
          }
        }));
        item.append(controls);
        root.append(item);
      }
    }
    find("payment-matches").hidden = !count;
  }

  async function refresh() {
    rows = await ui.request("/api/transactions");
    render();
    await renderMatches().catch(error => feedback("Payment matches could not load. " + error.message, true));
  }

  async function start() {
    await fetchCatalog();
    await refresh();
    const extra = Number(params.get("extra_debt"));
    const amount = Number(params.get("amount"));
    const record = params.get("record");
    if (extra > 0 && catalog.debt.some(row => row.id === extra && row.active)) {
      history.replaceState(null, "", "/transactions");
      await transactionDialog({initial: {extra: true, link: "debt:" + extra,
        amount: amount > 0 ? amount : undefined, description: "Extra debt payment"}, trigger: find("add-transaction")});
    } else if (types.some(option => option.value === record)) {
      history.replaceState(null, "", "/transactions");
      await transactionDialog({initial: {type: record, description: params.get("description")},
        trigger: find("add-transaction")});
    }
  }

  find("add-transaction").addEventListener("click", event => {
    transactionDialog({trigger: event.currentTarget}).catch(error => feedback(error.message, true));
  });
  for (const button of document.querySelectorAll("[data-filter]")) {
    button.addEventListener("click", () => {
      activeFilter = button.dataset.filter;
      render();
    });
  }
  start().catch(error => feedback("Activity could not load. " + error.message, true));
})();
