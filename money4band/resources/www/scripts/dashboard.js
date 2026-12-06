"use strict";

(() => {
  const get = (selector) => document.querySelector(selector);
  const views = ["overview", "app-directory", "setup"];
  const controls = [...document.querySelectorAll("[data-action]")];
  const attentionStates = new Set(["dead", "paused", "restarting"]);
  const actionLabels = {
    start: "Start stack",
    stop: "Stop stack",
    restart: "Restart stack",
    remove: "Remove stack",
    update: "Install update",
  };
  const confirmationCopy = {
    stop: "This stops and removes the containers in this Money4Band installation. Saved settings and named volumes are kept.",
    restart: "Containers in this Money4Band installation may be briefly unavailable.",
    remove: "This removes the containers in this Money4Band installation. Saved settings and named volumes are kept.",
    update: "Money4Band will install the available release. Reopen the dashboard after it finishes.",
  };
  let currentView;
  let catalog;
  let status;
  let userConfig;
  let pendingRefresh;
  let pendingAction = false;
  let latestVersion;
  let catalogVisible = false;

  function element(tag, value, className) {
    const node = document.createElement(tag);
    if (value) node.textContent = value;
    if (className) node.className = className;
    return node;
  }

  function message(selector, value, warning = false) {
    const node = get(selector);
    node.textContent = value;
    node.hidden = !value;
    node.classList.toggle("warning", warning);
  }

  async function request(path, options) {
    const response = await window.m4bFetch(path, options);
    if (!response.ok) {
      const error = new Error("Money4Band could not complete this request.");
      error.status = response.status;
      if (response.status === 409 && (path.startsWith("/api/stack/") || path === "/api/update/apply")) {
        const payload = await response.json().catch(() => ({}));
        if (typeof payload.detail === "string") error.message = payload.detail;
      }
      throw error;
    }
    return response.json();
  }

  function post(path, payload) {
    return request(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: payload === undefined ? undefined : JSON.stringify(payload),
    });
  }

  function humanize(text) {
    return String(text || "").replaceAll(/[_-]+/g, " ").replace(/^./, (letter) => letter.toUpperCase());
  }

  function running(container) {
    return container.state === "running";
  }

  function needsAttention(container) {
    return attentionStates.has(container.state)
      || /unhealthy|exited\s*\([1-9][0-9]*\)/i.test(container.status || "");
  }

  function configured() {
    if (typeof status?.configured === "boolean") return status.configured;
    return userConfig?.settings?.setup_completed !== false
      && Boolean(userConfig?.settings?.setup_completed || Object.keys(userConfig?.apps || {}).length);
  }

  function updateControls() {
    const containers = status?.containers || [];
    const canControl = status?.docker_available && !status.error && !pendingAction;
    for (const button of controls) {
      const action = button.dataset.action;
      const removeSupported = status?.capabilities?.remove_stack === true;
      if (action === "remove") button.hidden = !removeSupported;
      button.disabled = !canControl
        || (action === "start" || action === "restart" ? !configured() : !containers.length);
    }
  }

  function renderContainer(container) {
    const row = element("div", "", "workload-row");
    const app = element("div");
    app.append(element("strong", container.name));
    if (container.project) app.append(element("p", container.project));
    const state = element("div");
    const display = humanize(container.state) || "Unknown";
    state.append(element("span", display, needsAttention(container) ? "tag warn" : running(container) ? "tag ok" : "tag"));
    if (container.status) state.append(element("p", container.status));
    const route = element("div");
    route.append(element("span", container.route || "Route unavailable"));
    if (container.ports) route.append(element("p", container.ports));
    row.append(app, state, route);
    return row;
  }

  function renderStatus() {
    const containers = status?.containers || [];
    const available = status?.docker_available && !status.error;
    const setupDone = configured();
    const overviewStatus = get("#workload-status");
    const list = get("#workload-list");
    const setupLink = get("#configure-stack");
    get("#running-count").textContent = available ? containers.filter(running).length : "—";
    get("#attention-count").textContent = available ? containers.filter(needsAttention).length : "—";
    get("#connection-status").textContent = !setupDone ? "Not configured"
      : userConfig?.proxies?.enabled ? "Proxy" : userConfig ? "Direct" : "Unavailable";

    let problem = "";
    if (!status) {
      problem = "Dashboard connection lost. Refresh status to reconnect.";
      overviewStatus.textContent = "Status unavailable.";
    } else if (!available) {
      problem = "Docker status is unavailable. Check that Docker is running, then refresh.";
      overviewStatus.textContent = "Container data unavailable.";
    } else if (!containers.length) {
      overviewStatus.textContent = setupDone ? "No containers have been started." : "Finish setup to start your stack.";
    } else {
      overviewStatus.textContent = containers.some(running)
        ? "Container status from Docker."
        : "No containers are running.";
    }
    const warnings = Array.isArray(status?.warnings) ? status.warnings.filter((item) => typeof item === "string") : [];
    message("#overview-problem", [problem, ...warnings].filter(Boolean).join(" "), true);
    list.hidden = !available || !containers.length;
    list.replaceChildren(...containers.map(renderContainer));
    setupLink.hidden = setupDone;
    updateControls();
  }

  function refreshStatus() {
    if (pendingRefresh) return pendingRefresh;
    const refresh = get("#refresh");
    refresh.disabled = true;
    pendingRefresh = Promise.allSettled([request("/api/status"), request("/api/config/user")])
      .then(([live, config]) => {
        status = live.status === "fulfilled" ? live.value : undefined;
        userConfig = config.status === "fulfilled" ? config.value : undefined;
        renderStatus();
      })
      .finally(() => {
        refresh.disabled = false;
        pendingRefresh = undefined;
      });
    return pendingRefresh;
  }

  function confirmAction(action) {
    const dialog = get("#action-dialog");
    get("#action-title").textContent = actionLabels[action];
    get("#action-description").textContent = confirmationCopy[action];
    get("#action-accept").textContent = actionLabels[action];
    dialog.returnValue = "";
    dialog.showModal();
    return new Promise((resolve) => {
      dialog.addEventListener("close", () => resolve(dialog.returnValue === "confirm"), { once: true });
    });
  }

  async function runAction(action) {
    if (pendingAction || (confirmationCopy[action] && !await confirmAction(action))) return;
    pendingAction = true;
    updateControls();
    message("#action-message", actionLabels[action] + " in progress…");
    try {
      const response = await post("/api/stack/" + action);
      const warnings = Array.isArray(response.warnings)
        ? response.warnings.filter((warning) => typeof warning === "string" && warning.trim())
        : [];
      message("#action-message", [response.message || "Stack action completed.", ...warnings].join(" "), warnings.length > 0);
    } catch (error) {
      message("#action-message", error.status === 409 ? error.message
        : actionLabels[action] + " failed. Check Docker and the Money4Band logs.", true);
    } finally {
      pendingAction = false;
      await refreshStatus();
    }
  }

  async function checkUpdate() {
    const button = get("#check-update");
    button.disabled = true;
    message("#update-status", "Checking for updates…");
    try {
      const release = await request("/api/update/check");
      latestVersion = release.update_available ? release.latest_version : undefined;
      message("#update-status", latestVersion
        ? "Version " + latestVersion + " is available."
        : "You are running version " + release.current_version + ". No update is available.");
      get("#install-update").hidden = !latestVersion;
    } catch {
      message("#update-status", "Could not check for updates. Try again.", true);
    } finally {
      button.disabled = false;
    }
  }

  async function installUpdate() {
    if (!latestVersion || !await confirmAction("update")) return;
    const button = get("#install-update");
    button.disabled = true;
    message("#update-status", "Installing Money4Band…");
    try {
      const updated = await post("/api/update/apply", { version: latestVersion });
      message("#update-status", "Installed version " + updated.updated_to + ". Reopen Money4Band to use the update.");
      button.hidden = true;
      latestVersion = undefined;
    } catch (error) {
      let detail = "The update failed. Check the Money4Band logs.";
      if (error.status === 409) detail = error.message;
      if (error.status === 403) detail = "Open the dashboard on the Money4Band host to install updates.";
      message("#update-status", detail, true);
    } finally {
      button.disabled = false;
    }
  }

  function webUrl(value) {
    if (typeof value !== "string") return;
    try {
      const url = new URL(value);
      if (["http:", "https:"].includes(url.protocol) && !url.username && !url.password) return url;
    } catch {
      // Ignore catalog placeholders.
    }
  }

  function appLink(label, url, referral = false) {
    const link = element("a", label);
    link.href = url.href;
    link.target = "_blank";
    link.rel = referral ? "noopener noreferrer nofollow sponsored" : "noopener noreferrer";
    return link;
  }

  function referralFor(app, summary) {
    const records = Array.isArray(summary?.referrals) ? summary.referrals
      : Array.isArray(app.referrals) ? app.referrals : [];
    const selectedUrl = summary?.picked_referral_url || app.picked_referral_url;
    const pinned = webUrl(selectedUrl);
    const selected = pinned
      ? records.find((item) => item?.url === selectedUrl)
      : records.find((item) => webUrl(item?.url));
    const url = pinned || webUrl(selected?.url);
    const code = typeof selected?.code === "string" ? selected.code.trim() : "";
    const urlCode = url?.searchParams.get("code");
    return { url, code: code || (urlCode?.length <= 10 ? urlCode : ""), contributor: selected?.contributor };
  }

  function stringDetail(value) {
    return typeof value === "string" && !["unknown", "undocumented", "n/a"].includes(value.toLowerCase()) ? value : "";
  }

  function catalogApp({ app, category, active, summary }) {
    const details = app.app_details || {};
    const card = element("article", "", "app-card");
    card.append(element("h3", details.official_name || app.name));
    const meta = element("div", "", "app-meta");
    meta.append(
      element("span", humanize(details.status) || "Status undocumented", "tag"),
      element("span", active ? humanize(category) : humanize(category) + " · inactive", "tag"),
      element("span", app._source || summary?.source || "builtin", "tag")
    );
    card.append(meta);
    if (app.additional_details) card.append(element("p", app.additional_details));
    const payout = stringDetail(details.earnings?.min_payout);
    const estimate = stringDetail(details.earnings?.avg_monthly_residential_usd);
    if (payout) card.append(element("p", "Catalog minimum payout · " + payout));
    if (estimate) card.append(element("p", "Catalog estimate per month (USD) · " + estimate));

    const links = element("div", "", "app-links");
    const dashboard = webUrl(app.dashboard);
    const website = webUrl(details.official_url);
    const terms = webUrl(details.tos_url);
    const referral = referralFor(app, summary);
    if (dashboard) links.append(appLink("Provider dashboard", dashboard));
    if (website) links.append(appLink("Official site", website));
    if (terms) links.append(appLink("Provider terms", terms));
    if (referral.url) links.append(appLink("Referral sign-up", referral.url, true));
    if (links.childElementCount) card.append(links);
    if (referral.code) card.append(element("p", "Referral code · " + referral.code));
    if (referral.contributor) card.append(element("p", "Referral contributed by " + referral.contributor));
    return card;
  }

  function showCatalog() {
    if (!catalog) return;
    const query = get("#app-search").value.trim().toLowerCase();
    const category = get("#app-category").value;
    const filtered = catalog.filter((entry) => (!category || entry.category === category)
      && [entry.app.name, entry.app.app_details?.official_name].some((name) => name?.toLowerCase().includes(query)));
    get("#app-cards").replaceChildren(...filtered.map(catalogApp));
    message("#directory-status", filtered.length ? filtered.length + (filtered.length === 1 ? " app" : " apps")
      : "No apps match. Clear search or choose another category.");
  }

  async function loadCatalog() {
    if (catalog || catalogVisible) return;
    catalogVisible = true;
    message("#directory-status", "Loading the app directory…");
    try {
      const [config, summaries] = await Promise.all([
        request("/api/config/app"), request("/api/apps").catch(() => []),
      ]);
      const categories = Object.entries(config.categories || config)
        .filter(([, value]) => Array.isArray(value?.entries));
      const summaryByApp = new Map(summaries.map((app) => [app.category + "/" + app.name, app]));
      catalog = categories
        .sort(([, a], [, b]) => Number(Boolean(b.active)) - Number(Boolean(a.active)))
        .flatMap(([category, value]) => value.entries.map((app) => ({
          app, category, active: value.active, summary: summaryByApp.get(category + "/" + app.name),
        })));
      for (const [category] of categories) {
        const option = element("option", humanize(category));
        option.value = category;
        get("#app-category").append(option);
      }
      showCatalog();
    } catch {
      message("#directory-status", "The app directory could not load. Return to this page to try again.", true);
    } finally {
      catalogVisible = false;
    }
  }

  function showView(focus = true) {
    const fragment = window.location.hash.slice(1);
    if (fragment === "main" && currentView) return;
    const next = views.includes(fragment) ? fragment : "overview";
    if (next === currentView) return;
    currentView = next;
    for (const view of views) get("#" + view).hidden = view !== next;
    for (const link of document.querySelectorAll("[data-view]")) {
      if (link.dataset.view === next) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    if (focus) get("#" + next + " h1").focus();
    if (next === "overview") refreshStatus();
    if (next === "app-directory") loadCatalog();
  }

  get("#refresh").addEventListener("click", refreshStatus);
  get("#check-update").addEventListener("click", checkUpdate);
  get("#install-update").addEventListener("click", installUpdate);
  get("#app-search").addEventListener("input", showCatalog);
  get("#app-category").addEventListener("change", showCatalog);
  for (const button of controls) {
    button.addEventListener("click", () => runAction(button.dataset.action));
  }
  window.addEventListener("hashchange", () => showView());
  window.setInterval(() => {
    if (currentView === "overview" && !document.hidden && !pendingAction) refreshStatus();
  }, 20000);
  showView(false);
})();
