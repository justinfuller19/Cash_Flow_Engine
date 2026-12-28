/* Shared dialogs and form utilities for CashFlow Engine. */
(() => {
  "use strict";

  let dialogId = 0;
  const cancelled = Symbol("cancelled");
  const currency = new Intl.NumberFormat(undefined, {style: "currency", currency: "USD"});

  function element(tag, className, text) {
    const result = document.createElement(tag);
    if (className) result.className = className;
    if (text !== undefined) result.textContent = text;
    return result;
  }

  function localDate(day = new Date()) {
    return [day.getFullYear(), String(day.getMonth() + 1).padStart(2, "0"),
      String(day.getDate()).padStart(2, "0")].join("-");
  }

  function dateLabel(value, includeYear = false) {
    if (!value) return "";
    const [year, month, day] = value.split("-").map(Number);
    return new Date(year, month - 1, day).toLocaleDateString(undefined, {
      month: "short", day: "numeric", ...(includeYear && {year: "numeric"})
    });
  }

  function warningText(warning) {
    const day = dateLabel(warning.start_date, true);
    const amount = currency.format((warning.shortfall_cents ?? 0) / 100);
    switch (warning.type) {
      case "bill_underfunded": return warning.name + " due " + day + " needs " + amount + " more.";
      case "debt_minimum_underfunded": return warning.name + " minimum due " + day + " needs " + amount + " more.";
      case "negative_cash": return "Projected cash is " + amount + " below zero on " + day + ".";
      case "buffer_shortfall": return "Cash on " + day + " is " + amount + " below your period-end buffer.";
      case "savings_shortfall": return warning.name + " is projected to miss its " + day + " deadline by " + amount + ".";
      case "savings_beyond_horizon": return warning.name + " has a deadline beyond the planning horizon.";
      case "horizon_limit": return "An item is outside the planning horizon. Safe spending is paused.";
      default: return "Review the forecast around " + day + ".";
    }
  }

  function cents(value, {negative = false, zero = true} = {}) {
    const match = String(value).trim().match(/^(-?)(\d*)(?:\.(\d{1,2}))?$/);
    if (!match || (!match[2] && !match[3]) || (!negative && match[1])) {
      throw Error("Enter a dollar amount with up to two decimal places.");
    }
    const amount = Number(match[2]) * 100 + Number((match[3] || "").padEnd(2, "0"));
    if (!Number.isSafeInteger(amount) || (!zero && !amount)) {
      throw Error(!zero && !amount ? "Enter an amount greater than zero." : "Enter a smaller dollar amount.");
    }
    return match[1] ? -amount : amount;
  }

  function money(name, label, amount, settings = {}) {
    return {
      name, label, type: "text", inputMode: "decimal", required: true,
      value: amount === undefined || amount === null ? "" : (amount / 100).toFixed(2),
      parse: value => cents(value, settings), help: settings.help,
    };
  }

  function feedback(target, text, error = false) {
    target.textContent = text;
    target.classList.toggle("error", error);
    target.hidden = !text;
    if (text && document.activeElement === document.body && target.getAttribute("role") === "status") {
      target.tabIndex = -1;
      target.focus({preventScroll: true});
    }
  }

  async function refreshAfterSave(refresh, target, success) {
    try {
      await refresh();
      feedback(target, success);
    } catch (error) {
      feedback(target, success + " Reload this page to see the latest data. " + error.message, true);
    }
  }

  async function request(url, {method = "GET", data, ...options} = {}) {
    const response = await fetch(url, {
      ...options, method, headers: {"Accept": "application/json", ...(data !== undefined &&
        {"Content-Type": "application/json"})}, body: data === undefined ? undefined : JSON.stringify(data)
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = body.detail;
      const message = typeof detail === "string" ? detail : detail?.message ||
        (Array.isArray(detail) ? detail.map(issue => issue.msg).join(" ") : "The request could not be completed.");
      throw Object.assign(Error(message), {status: response.status, detail});
    }
    return body;
  }

  function fillOptions(select, options, value) {
    select.replaceChildren(...options.map(option => {
      if (typeof option === "string") return new Option(option, option);
      return new Option(option.label, option.value);
    }));
    if (options.some(option => String(typeof option === "string" ? option : option.value) === String(value))) {
      select.value = value;
    }
  }

  function createField(field, prefix) {
    const {name, label, type = "text", help, options, value, full, parse} = field;
    const row = element("div", "cfe-field" + (full || type === "checkbox" ? " cfe-field-wide" : ""));
    const input = element(type === "select" ? "select" : type === "textarea" ? "textarea" : "input");
    input.id = prefix + "-field-" + name;
    input.name = name;
    if (input.tagName === "INPUT") input.type = type;
    if (options) fillOptions(input, options, value);
    else if (type === "checkbox") input.checked = Boolean(value);
    else input.value = value ?? "";
    for (const attr of ["required", "min", "max", "step", "maxLength", "minLength", "placeholder", "inputMode", "autocomplete"]) {
      if (field[attr] !== undefined) input[attr] = field[attr];
    }
    const title = element("label", type === "checkbox" ? "cfe-check" : "", label);
    title.htmlFor = input.id;
    if (type === "checkbox") title.prepend(input);
    row.append(title);
    if (type !== "checkbox") row.append(input);
    const problem = element("small", "cfe-field-error");
    problem.id = input.id + "-problem";
    problem.hidden = true;
    problem.setAttribute("aria-live", "polite");
    let describedBy = problem.id;
    if (help) {
      const hint = element("small", "muted", help);
      hint.id = input.id + "-help";
      row.append(hint);
      describedBy = hint.id + " " + describedBy;
    }
    input.setAttribute("aria-describedby", describedBy);
    row.append(problem);
    function setError(message) {
      problem.textContent = message;
      problem.hidden = !message;
      if (message) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    }
    input.addEventListener("input", () => setError(""));
    return {row, input, setError, parse};
  }

  function dialog({title, description, items = [], fields = [], submitLabel = "Save changes",
                   cancelLabel = "Cancel", destructive = false, focus, onMount, onSubmit}, trigger = document.activeElement) {
    const prefix = "cfe-dialog-" + ++dialogId;
    const pane = element("dialog", "cfe-dialog");
    const panel = element("form", "cfe-dialog-panel");
    panel.noValidate = true;
    const heading = element("h2", "", title);
    heading.id = prefix + "-title";
    pane.setAttribute("aria-labelledby", heading.id);
    const header = element("header", "cfe-dialog-header");
    header.append(heading);
    if (description) {
      const paragraph = element("p", "", description);
      paragraph.id = prefix + "-context";
      pane.setAttribute("aria-describedby", paragraph.id);
      header.append(paragraph);
    }
    const body = element("div", "cfe-dialog-body");
    if (items.length) {
      const list = element("ul", "cfe-impact-list");
      list.append(...items.map(item => element("li", "", item)));
      body.append(list);
    }
    const grid = element("div", "cfe-field-grid");
    const controls = Object.fromEntries(fields.map(field => {
      const control = createField(field, prefix);
      grid.append(control.row);
      return [field.name, control];
    }));
    if (fields.length) body.append(grid);
    const status = element("p", "status cfe-dialog-status");
    status.hidden = true;
    status.setAttribute("role", "alert");
    body.append(status);
    const footer = element("footer", "cfe-dialog-actions");
    const dismiss = element("button", "cfe-secondary", cancelLabel);
    dismiss.type = "button";
    const submit = element("button", destructive ? "cfe-danger" : "", submitLabel);
    submit.type = "submit";
    footer.append(dismiss, submit);
    panel.append(header, body, footer);
    pane.append(panel);

    return new Promise(resolve => {
      let busy = false;
      let result = null;
      dismiss.addEventListener("click", () => { if (!busy) pane.close(); });
      pane.addEventListener("cancel", event => {
        event.preventDefault();
        if (!busy) pane.close();
      });
      pane.addEventListener("keydown", event => {
        if (event.key !== "Tab") return;
        const candidates = Array.from(pane.querySelectorAll("button, input, select, textarea, a[href]"))
          .filter(node => !node.disabled && node.getClientRects().length);
        const first = candidates[0];
        const last = candidates.at(-1);
        if ((event.shiftKey && document.activeElement === first) || (!event.shiftKey && document.activeElement === last)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      });
      pane.addEventListener("close", () => {
        pane.remove();
        const restore = trigger?.isConnected && !trigger.disabled ? trigger :
          document.querySelector("dialog[open] button:not([disabled]), main h1, main button");
        if (restore) {
          if (/^H[1-6]$/.test(restore.tagName)) restore.tabIndex = -1;
          restore.focus({preventScroll: true});
        }
        resolve(result);
      }, {once: true});

      panel.addEventListener("submit", async event => {
        event.preventDefault();
        if (busy) return;
        feedback(status, "");
        const values = {};
        let firstInvalid;
        for (const [name, control] of Object.entries(controls)) {
          const {input, setError, parse} = control;
          if (control.row.hidden || input.disabled) continue;
          try {
            if (!input.validity.valid) throw Error(input.validationMessage);
            if (input.required && input.type === "text" && !input.value.trim()) throw Error("Enter a value.");
            values[name] = input.type === "checkbox" ? input.checked : parse ? parse(input.value) : input.value.trim();
            setError("");
          } catch (error) {
            setError(error.message);
            firstInvalid ||= input;
          }
        }
        if (firstInvalid) {
          firstInvalid.focus();
          return;
        }
        busy = true;
        submit.setAttribute("aria-disabled", "true");
        dismiss.setAttribute("aria-disabled", "true");
        panel.setAttribute("aria-busy", "true");
        try {
          const outcome = onSubmit ? await onSubmit(values) : true;
          result = outcome ?? true;
          pane.close();
        } catch (error) {
          if (error !== cancelled) feedback(status, error.message || "The request could not be completed.", true);
        } finally {
          busy = false;
          submit.removeAttribute("aria-disabled");
          dismiss.removeAttribute("aria-disabled");
          panel.removeAttribute("aria-busy");
        }
      });
      document.body.append(pane);
      if (onMount) onMount(controls);
      pane.showModal();
      const firstField = Object.values(controls).find(control => !control.row.hidden && !control.input.disabled);
      (focus === "cancel" || !firstField ? dismiss : controls[focus]?.input || firstField.input).focus();
    });
  }

  function confirmAction(options, trigger) {
    return dialog({...options, focus: "cancel"}, trigger);
  }

  async function saveWithImpact(url, method, payload, action = "Save anyway") {
    try {
      return await request(url, {method, data: payload});
    } catch (error) {
      const impact = error.detail;
      if (error.status !== 409 || !Array.isArray(impact?.underfunded_bills)) throw error;
      const dollars = money => currency.format(money / 100);
      const items = impact.underfunded_bills.map(row =>
        row.name + " due " + dateLabel(row.due_date, true) + " · " + dollars(row.unfunded_cents) + " more needed");
      if (impact.new_buffer_shortfall_cents) {
        items.push("Period-end buffer · " + dollars(impact.new_buffer_shortfall_cents) + " more needed");
      }
      if (impact.new_savings_shortfall_cents) {
        items.push("Savings deadline · " + dollars(impact.new_savings_shortfall_cents) + " more needed");
      }
      if (!items.length && impact.exceeds_max_spendable_cents) {
        items.push("Additional forecast shortfall · " + dollars(impact.exceeds_max_spendable_cents));
      }
      const confirmed = await confirmAction({
        title: "This changes your forecast",
        description: error.message,
        items, submitLabel: action, cancelLabel: "Go back", destructive: true,
        onSubmit: () => request(url, {method, data: {...payload, confirm_reserved_bill_impact: true}})
      });
      if (confirmed === null) throw cancelled;
      return confirmed;
    }
  }

  function snapshotDialog(trigger) {
    const today = localDate();
    return dialog({
      title: "Confirm cash on hand",
      description: "Use the cash balance you can verify for the date you select. Entries already saved for that date are included in the snapshot.",
      fields: [
        money("amount", "Cash on hand ($)", undefined, {negative: true}),
        {name: "as_of", label: "As-of date", type: "date", value: today, max: today, required: true},
        {name: "settled", label: "This balance includes all scheduled income and payments for that date",
          type: "checkbox", help: "Leave this clear if any scheduled activity is still pending."}
      ],
      submitLabel: "Confirm balance",
      onSubmit: values => request("/api/household/settings", {method: "PATCH", data: {
        starting_cash_cents: values.amount,
        starting_cash_as_of_date: values.as_of,
        starting_cash_includes_scheduled_activity: values.settled
      }})
    }, trigger);
  }

  function focusShell() {
    const more = document.querySelector(".cfe-more");
    if (!more) return;
    document.addEventListener("click", event => {
      if (!more.contains(event.target)) more.open = false;
    });
    more.addEventListener("keydown", event => {
      if (event.key === "Escape" && more.open) {
        more.open = false;
        more.querySelector("summary").focus();
      }
    });
  }

  const validation = new WeakMap();
  const pendingFocus = new WeakSet();
  document.addEventListener("invalid", event => {
    const input = event.target;
    if (!input.form || input.closest("dialog")) return;
    event.preventDefault();
    let hint = validation.get(input);
    if (!hint) {
      hint = element("small", "cfe-inline-error");
      hint.id = "cfe-validation-" + ++dialogId;
      hint.setAttribute("aria-live", "polite");
      input.after(hint);
      validation.set(input, hint);
      input.setAttribute("aria-describedby", [input.getAttribute("aria-describedby"), hint.id].filter(Boolean).join(" "));
    }
    hint.textContent = input.validationMessage;
    hint.hidden = false;
    input.setAttribute("aria-invalid", "true");
    if (!pendingFocus.has(input.form)) {
      pendingFocus.add(input.form);
      queueMicrotask(() => {
        pendingFocus.delete(input.form);
        input.focus();
      });
    }
  }, true);
  function clearValidField(event) {
    const input = event.target;
    const hint = validation.get(input);
    if (hint && input.validity.valid) {
      hint.hidden = true;
      input.removeAttribute("aria-invalid");
    }
  }
  document.addEventListener("input", clearValidField);
  document.addEventListener("change", clearValidField);

  document.addEventListener("DOMContentLoaded", focusShell);
  window.CashFlowUI = Object.freeze({
    dialog, confirmAction, snapshotDialog, saveWithImpact, request, fillOptions, feedback, refreshAfterSave,
    element, localDate, dateLabel, warningText, cents, money, cancelled, dollars: value => currency.format(value / 100)
  });
})();
