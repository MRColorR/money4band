"use strict";

(() => {
  const get = (selector) => document.querySelector(selector);
  const draft = new Map();
  const views = ["connection", "apps", "review"];
  const formatNames = {
    "m4b-4.11": "Money4Band 4.11",
    cashfactory: "CashFactory",
    internetincome: "InternetIncome",
    cashpilot: "CashPilot",
  };
  const maxImportCharacters = 256 * 1024;
  let step = "connection";
  let loaded = false;
  let loading = false;
  let importLoaded = false;
  let activePreview;
  let baseSetup;
  let pendingSetup = false;
  let pendingImport = false;

  function element(tag, value, className) {
    const node = document.createElement(tag);
    if (value) node.textContent = value;
    if (className) node.className = className;
    return node;
  }

  function display(selector, value, warning = false) {
    const node = get(selector);
    node.hidden = !value;
    node.textContent = value;
    node.classList.toggle("warning", warning);
  }

  function proxyMode() {
    return get('input[name="connection"]:checked').value === "proxy";
  }

  function toggleProxySection() {
    get("#setup-proxy-options").hidden = !proxyMode();
  }

  function moveTo(next, focus = true) {
    step = next;
    for (const view of views) get("#setup-" + view).hidden = view !== next;
    if (focus) get("#setup-" + next + " h2").focus();
  }

  function addProxyInput(value = "", focus = true) {
    const row = element("div", "", "proxy-field");
    const list = get("#setup-proxy-list");
    const label = element("label");
    const input = document.createElement("input");
    input.type = "password";
    input.autocomplete = "new-password";
    input.spellcheck = false;
    input.value = value;
    input.placeholder = "socks5://host:port";
    const remove = element("button", "Remove", "secondary");
    remove.type = "button";
    row.append(label, remove);
    label.append(element("span"), input);
    list.append(row);

    function numberProxies() {
      [...list.children].forEach((item, index) => {
        item.querySelector("span").textContent = "Proxy address " + (index + 1);
        item.querySelector("button").setAttribute("aria-label", "Remove proxy address " + (index + 1));
      });
    }

    numberProxies();
    remove.addEventListener("click", () => {
      row.remove();
      numberProxies();
      get("#add-proxy").focus();
    });
    if (focus) input.focus();
  }

  async function getJson(path, data) {
    const response = await window.m4bFetch(path, data === undefined ? undefined : {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const parsed = await response.json().catch(() => undefined);
    if (!response.ok || !parsed) {
      const error = new Error("Money4Band could not complete this request.");
      if ([400, 409, 422].includes(response.status) && typeof parsed?.detail === "string") {
        error.message = parsed.detail;
      }
      if (response.status === 401) error.message = "Sign in to continue.";
      throw error;
    }
    return parsed;
  }

  function setupPayload() {
    const payload = {
      mode: proxyMode() ? "proxy" : "direct",
      exit_ip_type: get("#setup-exit-type").value,
      filter: get("#setup-filter").value,
      device_name: get("#setup-device").value.trim() || undefined,
      apps: Object.fromEntries(draft),
    };
    if (proxyMode()) {
      const addresses = [...get("#setup-proxy-list").querySelectorAll("input")]
        .map((input) => input.value.trim()).filter(Boolean);
      if (addresses.length || !baseSetup?.connection?.proxy_count) payload.proxy_urls = addresses;
    }
    return payload;
  }

  function appFields(app, checked, settings) {
    const fields = element("div", "", "form-grid");
    if (!checked || !app.fields?.length) {
      fields.hidden = true;
      return fields;
    }
    fields.setAttribute("role", "group");
    fields.setAttribute("aria-label", (app.display_name || app.name) + " credentials");
    const saved = baseSetup?.apps?.find((item) => item.name === app.name)?.fields || [];
    for (const field of app.fields || []) {
      const configured = saved.some((item) => item.key === field.key && item.configured);
      const wrapper = element("div");
      const label = element("label", field.label || field.key);
      const input = document.createElement("input");
      input.type = field.sensitive === false ? "text" : "password";
      input.autocomplete = field.sensitive === false ? "off" : "new-password";
      input.spellcheck = false;
      input.value = settings.credentials?.[field.key] || "";
      input.placeholder = configured ? "Saved value" : "";
      input.required = checked && field.required === true && !configured;
      input.addEventListener("input", () => {
        settings.credentials ||= {};
        if (input.value) settings.credentials[field.key] = input.value;
        else delete settings.credentials[field.key];
        draft.set(app.name, settings);
      });
      label.append(input);
      wrapper.append(label);
      if (configured) {
        const hint = element("small", "Leave blank to keep the saved value.");
        hint.id = "saved-" + (app.name + "-" + field.key).replace(/[^a-z0-9_-]/gi, "-");
        input.setAttribute("aria-describedby", hint.id);
        wrapper.append(hint);
      }
      fields.append(wrapper);
    }
    return fields;
  }

  function appChoice(app) {
    const item = element("div", "", "setup-app");
    const eligibility = app.eligibility || {};
    const settings = draft.get(app.name) || {};
    const label = element("label", "", "choice");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = settings.enabled ?? Boolean(app.enabled);
    label.append(input, document.createTextNode(app.display_name || app.name));
    item.append(label);
    if (eligibility.reason) {
      const prefix = eligibility.status === "unverified" ? "Unverified: " : "";
      item.append(element("p", prefix + eligibility.reason));
    }
    if (/^https?:\/\//i.test(eligibility.source || "")) {
      const source = element("a", "Provider rules");
      source.href = eligibility.source;
      source.rel = "noopener noreferrer";
      source.target = "_blank";
      item.append(source);
    }
    const fields = appFields(app, input.checked && eligibility.status !== "blocked", settings);
    item.append(fields);
    input.addEventListener("change", () => {
      settings.enabled = input.checked;
      draft.set(app.name, settings);
      const next = appFields(app, input.checked && eligibility.status !== "blocked", settings);
      item.lastElementChild.replaceWith(next);
    });
    return item;
  }

  function renderChoices(preview) {
    const apps = (preview.apps || []).filter((app) => app.visible !== false);
    const verifiedOnly = get("#setup-filter").value === "verified";
    get("#setup-app-list").replaceChildren(...apps.map(appChoice));
    display("#setup-app-info",
      apps.length ? "" : proxyMode() && verifiedOnly
        ? "No apps have verified permission for this route. Go back to choose another app filter."
        : "No apps are available for this setup.");
  }

  function infoList(parent, title, values) {
    if (!values?.length) return;
    const list = element("ul");
    for (const value of values) {
      const entry = typeof value === "string" ? value : [
        value.name || value.app || value.field || value.target || value.section,
        value.reason || value.description || value.action,
      ].filter(Boolean).join(" · ");
      if (entry) list.append(element("li", entry));
    }
    if (list.childElementCount) parent.append(element("h3", title), list);
  }

  function renderReview(preview) {
    const output = get("#setup-review-results");
    const connection = preview.connection || {};
    const count = connection.proxy_count;
    const route = connection.mode === "proxy"
      ? "Proxy connection" + (count ? " · " + count + (count === 1 ? " address" : " addresses") : "")
      : "Direct connection";
    output.replaceChildren(element("p", route));
    const excluded = new Set((preview.excluded || []).map((app) => app.name || app.app));
    const selected = (preview.apps || []).filter((app) => app.enabled && !excluded.has(app.name));
    if (selected.length) infoList(output, "Selected apps", selected.map((app) => app.display_name || app.name));
    else output.append(element("p", "No earning apps will be enabled for this route."));
    infoList(output, "Excluded from the proxy stack", preview.excluded);
    infoList(output, "Warnings", preview.warnings);
    output.append(element("p", "Saving does not start the stack. Use Overview when you are ready."));
  }

  async function loadSetup(force = false) {
    if ((!force && loaded) || loading) return;
    loading = true;
    display("#setup-status", "Loading your saved setup…");
    get("#retry-setup").hidden = true;
    try {
      baseSetup = await getJson("/api/setup");
      const connection = baseSetup.connection || {};
      const count = connection.proxy_count || 0;
      const isProxy = connection.mode === "proxy";
      get('input[name="connection"][value="' + (isProxy ? "proxy" : "direct") + '"]').checked = true;
      get("#setup-device").value = baseSetup.device_name || "";
      get("#setup-exit-type").value = connection.exit_ip_type || "mixed";
      get("#setup-filter").value = connection.filter || "all";
      display("#saved-proxy-count", count ? count + " saved. Leave the address fields blank to keep the saved list. Enter a replacement list to change it." : "");
      get("#setup-proxy-list").replaceChildren();
      addProxyInput("", false);
      toggleProxySection();
      get("#setup-form").hidden = false;
      moveTo("connection", false);
      display("#setup-status", "");
      loaded = true;
    } catch (error) {
      display("#setup-status", error.message + " You can also use the interactive menu or m4b setup.", true);
      get("#retry-setup").hidden = false;
    } finally {
      loading = false;
    }
  }

  async function submitSetup(event) {
    event.preventDefault();
    if (pendingSetup) return;
    for (const field of get("#setup-" + step).querySelectorAll("[required]")) {
      if (!field.reportValidity()) return;
    }
    const form = get("#setup-form");
    const buttons = [...form.querySelectorAll("button")];
    const request = setupPayload();
    const reviewing = step === "review";
    pendingSetup = true;
    buttons.forEach((button) => { button.disabled = true; });
    display("#setup-status", reviewing ? "Saving setup…" : "Checking your choices…");
    try {
      const result = await getJson("/api/setup/" + (reviewing ? "save" : "preview"), request);
      display("#setup-status", "");
      if (step === "connection") {
        renderChoices(result);
        moveTo("apps");
      } else if (step === "apps") {
        renderReview(result);
        moveTo("review");
      } else {
        draft.clear();
        await loadSetup(true);
        display("#setup-status", "Setup saved. Go to Overview to start the stack.");
        const link = element("a", "Open Overview");
        link.href = "#overview";
        get("#setup-status").append(" ", link);
        get("#setup-status").setAttribute("tabindex", "-1");
        get("#setup-status").focus();
      }
    } catch (error) {
      display("#setup-status", error.message, true);
    } finally {
      pendingSetup = false;
      buttons.forEach((button) => { button.disabled = false; });
    }
  }

  async function loadFormats() {
    if (importLoaded) return;
    importLoaded = true;
    try {
      const result = await getJson("/api/import/formats");
      if (!result.formats?.length) {
        display("#import-status", "No source formats are supported by this installation.");
        return;
      }
      for (const format of result.formats) {
        const option = element("option", formatNames[format] || format);
        option.value = format;
        get("#import-format").append(option);
      }
      get("#import-form").hidden = false;
      display("#import-status", "");
    } catch (error) {
      display("#import-status", error.message + " Return to Setup to try again.", true);
      importLoaded = false;
    }
  }

  function resetImport(clearFile = false) {
    activePreview = undefined;
    get("#import-review").hidden = true;
    if (clearFile) get("#import-file").value = "";
  }

  async function previewImport(event) {
    event.preventDefault();
    if (pendingImport) return;
    resetImport();
    const file = get("#import-file").files[0];
    if (!file || file.size > maxImportCharacters * 4) {
      display("#import-status", "Choose a smaller configuration file.", true);
      return;
    }
    const button = get("#preview-import");
    button.disabled = true;
    pendingImport = true;
    display("#import-status", "Reading your file…");
    try {
      const content = await file.text();
      if (content.length > maxImportCharacters) {
        display("#import-status", "Choose a smaller configuration file.", true);
        return;
      }
      const request = { source: get("#import-format").value, content };
      const result = await getJson("/api/import/preview", request);
      activePreview = request;
      const output = get("#import-results");
      output.replaceChildren();
      infoList(output, "Changes to review", result.changes);
      infoList(output, "Skipped settings", result.skipped);
      infoList(output, "Warnings", result.warnings);
      if (!output.childElementCount) output.append(element("p", "No settings could be matched."));
      get("#save-import").disabled = result.can_save === false;
      get("#import-review").hidden = false;
      display("#import-status", "Preview ready. Review the settings before saving.");
    } catch (error) {
      display("#import-status", error.message, true);
    } finally {
      pendingImport = false;
      button.disabled = false;
    }
  }

  async function saveImport() {
    if (!activePreview || pendingImport) return;
    const button = get("#save-import");
    pendingImport = true;
    button.disabled = true;
    display("#import-status", "Saving imported settings…");
    try {
      await getJson("/api/import/save", activePreview);
      resetImport(true);
      draft.clear();
      await loadSetup(true);
      display("#import-status", "Imported settings saved. Review them in Setup before starting the stack.");
    } catch (error) {
      display("#import-status", error.message, true);
    } finally {
      pendingImport = false;
      button.disabled = false;
    }
  }

  function openSetup() {
    if (window.location.hash === "#setup") {
      loadSetup();
      loadFormats();
    }
  }

  document.querySelectorAll('input[name="connection"]').forEach((input) => {
    input.addEventListener("change", toggleProxySection);
  });
  get("#add-proxy").addEventListener("click", () => addProxyInput());
  get("#back-to-connection").addEventListener("click", () => moveTo("connection"));
  get("#back-to-apps").addEventListener("click", () => moveTo("apps"));
  get("#retry-setup").addEventListener("click", () => loadSetup(true));
  get("#setup-form").addEventListener("submit", submitSetup);
  get("#import-form").addEventListener("submit", previewImport);
  get("#import-format").addEventListener("change", () => resetImport());
  get("#import-file").addEventListener("change", () => resetImport());
  get("#cancel-import").addEventListener("click", () => {
    resetImport(true);
    display("#import-status", "Import cancelled.");
    get("#import-file").focus();
  });
  get("#save-import").addEventListener("click", saveImport);
  window.addEventListener("hashchange", openSetup);
  openSetup();
})();
