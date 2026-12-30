"use strict";

(() => {
  const get = (selector) => document.querySelector(selector);
  const t = window.m4bI18n?.t ?? ((key) => key);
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
  let importRevision = 0;
  let baseSetup;
  let pendingSetup = false;
  let pendingImport = false;
  // Last server previews, kept so a language change can re-render the
  // visible step without another request or losing the draft.
  let lastChoicesPreview;
  let lastReviewPreview;
  let lastImportPreview;
  let savedProxyHelp = { invalid: 0, count: 0 };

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

  function numberProxies() {
    [...get("#setup-proxy-list").children].forEach((item, index) => {
      item.querySelector("span").textContent =
        t("setup.proxyAddress", { number: index + 1 });
      const remove = item.querySelector("button");
      remove.textContent = t("common.remove");
      remove.setAttribute("aria-label",
        t("setup.removeProxyAddress", { number: index + 1 }));
    });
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
    const remove = element("button", t("common.remove"), "secondary");
    remove.type = "button";
    row.append(label, remove);
    label.append(element("span"), input);
    list.append(row);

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
      const error = new Error(t("common.requestFailed"));
      if ([400, 409, 422].includes(response.status) && typeof parsed?.detail === "string") {
        error.message = window.m4bI18n?.apiDetail(parsed.detail) ?? parsed.detail;
      }
      if (response.status === 401) error.message = t("auth.signInToContinue");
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

  function appFields(app, settings) {
    const fields = element("div", "", "form-grid");
    if (!app.fields?.length) {
      fields.hidden = true;
      return fields;
    }
    fields.setAttribute("role", "group");
    fields.setAttribute("aria-label",
      t("setup.credentialsLabel", { app: app.display_name || app.name }));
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
      input.placeholder = configured ? t("setup.savedValue") : "";
      input.required = field.required === true && !field.generated && !configured;
      input.addEventListener("input", () => {
        settings.credentials ||= {};
        if (input.value) settings.credentials[field.key] = input.value;
        else delete settings.credentials[field.key];
        draft.set(app.name, settings);
      });
      label.append(input);
      wrapper.append(label);
      if (configured || field.generated) {
        const hint = element("small", configured ? t("setup.keepSavedValue") : t("setup.generateId"));
        hint.id = "credential-hint-" + (app.name + "-" + field.key).replace(/[^a-z0-9_-]/gi, "-");
        input.setAttribute("aria-describedby", hint.id);
        wrapper.append(hint);
      }
      fields.append(wrapper);
    }
    return fields;
  }

  function externalLink(value, label) {
    if (typeof value !== "string") return;
    try {
      const url = new URL(value);
      if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return;
      const link = element("a", label);
      link.href = url.href;
      link.rel = "noopener noreferrer";
      link.target = "_blank";
      return link;
    } catch {
      return;
    }
  }

  function enrollmentDetails(parent, app, heading) {
    const instructions = Array.isArray(app.manual_instructions)
      ? app.manual_instructions.filter((line) => typeof line === "string" && line.trim())
      : [];
    infoList(parent, heading, instructions);
    const link = externalLink(app.provider_url, t("setup.providerAccount"));
    if (link) {
      link.setAttribute("aria-label",
        t("setup.providerAccountFor", { app: app.display_name || app.name }));
      const row = element("p");
      row.append(link);
      parent.append(row);
    }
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
      item.append(element("p", eligibility.status === "unverified"
        ? t("setup.unverifiedReason", { reason: eligibility.reason })
        : eligibility.reason));
    }
    const source = externalLink(eligibility.source, t("setup.providerRules"));
    if (source) item.append(source);
    const details = element("div", "", "form-grid");
    function renderDetails() {
      details.hidden = !input.checked || eligibility.status === "blocked";
      details.replaceChildren();
      if (details.hidden) return;
      enrollmentDetails(details, app, t("setup.providerSetup"));
      details.append(appFields(app, settings));
    }
    renderDetails();
    item.append(details);
    input.addEventListener("change", () => {
      settings.enabled = input.checked;
      draft.set(app.name, settings);
      renderDetails();
    });
    return item;
  }

  function renderChoices(preview) {
    lastChoicesPreview = preview;
    const apps = (preview.apps || []).filter((app) => app.visible !== false);
    const verifiedOnly = get("#setup-filter").value === "verified";
    get("#setup-app-list").replaceChildren(...apps.map(appChoice));
    display("#setup-app-info",
      apps.length ? "" : proxyMode() && verifiedOnly
        ? t("setup.noVerifiedApps")
        : t("setup.noAppsAvailable"));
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
    lastReviewPreview = preview;
    const output = get("#setup-review-results");
    const connection = preview.connection || {};
    const count = connection.proxy_count;
    const route = connection.mode === "proxy"
      ? (count
          ? t(count === 1 ? "review.proxyConnectionOne" : "review.proxyConnectionOther",
              { count })
          : t("review.proxyConnection"))
      : t("review.directConnection");
    output.replaceChildren(element("p", route));
    const excluded = new Set((preview.excluded || []).map((app) => app.name || app.app));
    const selected = (preview.apps || []).filter((app) => app.enabled && !excluded.has(app.name));
    if (selected.length) infoList(output, t("review.selectedApps"), selected.map((app) => app.display_name || app.name));
    else output.append(element("p", t("review.noAppsEnabled")));
    infoList(output, t("review.excluded"), preview.excluded);
    infoList(output, t("common.warnings"), preview.warnings);
    for (const app of selected) {
      if (app.manual_instructions?.length) enrollmentDetails(output, app,
        t("review.enrollment", { app: app.display_name || app.name }));
    }
    output.append(element("p", t("review.savingNote")));
  }

  function renderProxyHelp() {
    const { invalid, count } = savedProxyHelp;
    display("#saved-proxy-count", invalid
      ? t(invalid === 1 ? "setup.invalidProxiesOne" : "setup.invalidProxiesOther",
          { count: invalid })
      : count ? t("setup.savedProxies", { count }) : "");
  }

  async function loadSetup(force = false) {
    if ((!force && loaded) || loading) return;
    loading = true;
    display("#setup-status", t("setup.loading"));
    get("#retry-setup").hidden = true;
    try {
      baseSetup = await getJson("/api/setup");
      const connection = baseSetup.connection || {};
      const count = connection.proxy_count || 0;
      const invalid = connection.invalid_proxy_count || 0;
      const isProxy = connection.mode === "proxy";
      get('input[name="connection"][value="' + (isProxy ? "proxy" : "direct") + '"]').checked = true;
      get("#setup-device").value = baseSetup.device_name || "";
      get("#setup-exit-type").value = connection.exit_ip_type || "mixed";
      get("#setup-filter").value = connection.filter || "all";
      savedProxyHelp = { invalid, count };
      renderProxyHelp();
      get("#setup-proxy-list").replaceChildren();
      addProxyInput("", false);
      toggleProxySection();
      get("#setup-form").hidden = false;
      moveTo("connection", false);
      display("#setup-status", "");
      loaded = true;
    } catch (error) {
      display("#setup-status", t("setup.loadFailed", { message: error.message }), true);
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
    display("#setup-status", reviewing ? t("setup.saving") : t("setup.checkingChoices"));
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
        display("#setup-status", t("setup.saved"));
        const link = element("a", t("setup.openOverview"));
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
    display("#import-status", t("import.checkingFormats"));
    try {
      const result = await getJson("/api/import/formats");
      if (!result.formats?.length) {
        display("#import-status", t("import.noFormats"));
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
      display("#import-status", t("import.loadFailed", { message: error.message }), true);
      importLoaded = false;
    }
  }

  function resetImport(clearFile = false) {
    importRevision += 1;
    activePreview = undefined;
    lastImportPreview = undefined;
    get("#import-review").hidden = true;
    get("#import-results").replaceChildren();
    if (clearFile) get("#import-file").value = "";
  }

  function changeImport() {
    resetImport();
    display("#import-status", t("import.previewBeforeSaving"));
  }

  function renderImportReview() {
    if (!lastImportPreview) return;
    const { result, fileName, sourceLabel } = lastImportPreview;
    const output = get("#import-results");
    output.replaceChildren();
    infoList(output, t("import.changes"), result.changes);
    infoList(output, t("import.skipped"), result.skipped);
    infoList(output, t("common.warnings"), result.warnings);
    if (!output.childElementCount) output.append(element("p", t("import.noSettingsMatched")));
    output.prepend(element("p", fileName + " · " + sourceLabel));
  }

  async function previewImport(event) {
    event.preventDefault();
    if (pendingImport) return;
    resetImport();
    const file = get("#import-file").files[0];
    const format = get("#import-format");
    const source = format.value;
    const sourceLabel = format.selectedOptions[0]?.textContent || source;
    const revision = importRevision;
    if (!file || file.size > maxImportCharacters * 4) {
      display("#import-status", t("import.chooseSmaller"), true);
      return;
    }
    const button = get("#preview-import");
    button.disabled = true;
    pendingImport = true;
    display("#import-status", t("import.reading"));
    try {
      const content = await file.text();
      if (revision !== importRevision) return;
      if (content.length > maxImportCharacters) {
        display("#import-status", t("import.chooseSmaller"), true);
        return;
      }
      const request = { source, content };
      const result = await getJson("/api/import/preview", request);
      if (revision !== importRevision) return;
      activePreview = { request, file };
      lastImportPreview = { result, fileName: file.name, sourceLabel };
      renderImportReview();
      get("#save-import").disabled = result.can_save === false;
      get("#import-review").hidden = false;
      display("#import-status", t("import.previewReady"));
      if (document.activeElement === document.body) get("#import-review-title").focus();
    } catch (error) {
      if (revision === importRevision) {
        display("#import-status", error.message, true);
        if (document.activeElement === document.body) get("#import-status").focus();
      }
    } finally {
      pendingImport = false;
      button.disabled = false;
    }
  }

  async function saveImport() {
    if (!activePreview || pendingImport) return;
    const { request, file } = activePreview;
    const formatField = get("#import-format");
    const fileField = get("#import-file");
    if (file !== fileField.files[0] || request.source !== formatField.value) {
      changeImport();
      return;
    }
    const controls = [formatField, fileField, get("#preview-import"), get("#cancel-import"), get("#save-import")];
    pendingImport = true;
    for (const control of controls) control.disabled = true;
    display("#import-status", t("import.saving"));
    try {
      await getJson("/api/import/save", request);
      resetImport(true);
      draft.clear();
      await loadSetup(true);
      display("#import-status", t("import.saved"));
    } catch (error) {
      display("#import-status", error.message, true);
    } finally {
      pendingImport = false;
      for (const control of controls) control.disabled = false;
      if (document.activeElement === document.body) get("#import-status").focus();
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
  get("#import-format").addEventListener("change", changeImport);
  get("#import-file").addEventListener("change", changeImport);
  get("#cancel-import").addEventListener("click", () => {
    resetImport(true);
    display("#import-status", t("import.cancelled"));
    get("#import-file").focus();
  });
  get("#save-import").addEventListener("click", saveImport);
  window.addEventListener("hashchange", openSetup);
  document.addEventListener("m4b:languagechange", () => {
    numberProxies();
    renderProxyHelp();
    if (lastChoicesPreview && !get("#setup-apps").hidden) {
      renderChoices(lastChoicesPreview);
    }
    if (lastReviewPreview && !get("#setup-review").hidden) {
      renderReview(lastReviewPreview);
    }
    if (lastImportPreview && !get("#import-review").hidden) renderImportReview();
  });
  openSetup();
})();
