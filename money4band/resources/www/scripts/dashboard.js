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
    rollback: "Roll back to release",
    restore: "Restore portable backup",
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
  let pendingRelease = false;
  let pendingPortable = false;
  let portableArchives = [];
  const portablePath = "/api/backups/portable";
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
      const operationConflict = response.status === 409
        && (path.startsWith("/api/stack/") || path === "/api/update/apply");
      const portableError = path.startsWith(portablePath)
        && [400, 409, 413, 415, 422, 503].includes(response.status);
      const updateCheckUnavailable = path === "/api/update/check" && response.status === 503;
      if (operationConflict || portableError || updateCheckUnavailable) {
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

  function renderContainer(container, grouped = false) {
    const row = element("div", "", "workload-row");
    const app = element("div");
    app.append(element("strong", container.name));
    if (!grouped && container.project) app.append(element("p", container.project));
    const state = element("div");
    const display = humanize(container.state) || "Unknown";
    state.append(element("span", display, needsAttention(container) ? "tag warn" : running(container) ? "tag ok" : "tag"));
    if (container.status) state.append(element("p", container.status));
    const route = element("div");
    if (!grouped) route.append(element("span", container.route || "Route unavailable"));
    if (container.ports) route.append(element("p", container.ports));
    row.append(app, state, route);
    return row;
  }

  function renderWorkloads(list, containers) {
    const projects = new Map();
    for (const container of containers) {
      const project = container.project || "";
      if (!projects.has(project)) projects.set(project, []);
      projects.get(project).push(container);
    }
    get("#workloads-title").textContent = projects.size > 1 ? "Stacks" : "Stack";
    if (projects.size < 2 && !containers.some((container) => container.route?.startsWith("Proxy "))) {
      list.replaceChildren(...containers.map((container) => renderContainer(container)));
      return;
    }

    const groups = [...projects].map(([project, rows]) => ({
      project: project || "Project unavailable", route: rows[0].route || "", rows,
    }));
    groups.sort((left, right) => left.route.localeCompare(right.route, undefined, { numeric: true })
      || left.project.localeCompare(right.project));
    list.replaceChildren(...groups.map(({ project, route, rows }, index) => {
      const group = element("section", "", "workload-group");
      const heading = element("h3", route ? route + " · " + project : project);
      heading.id = "workload-project-" + (index + 1);
      group.setAttribute("aria-labelledby", heading.id);
      group.append(heading, ...rows.map((container) => renderContainer(container, true)));
      return group;
    }));
  }

  function renderStatus(requestError) {
    const containers = status?.containers || [];
    const available = status?.docker_available && !status.error;
    const ownershipUnverified = status?.ownership_unverified === true;
    const countsAvailable = available && !ownershipUnverified;
    const setupDone = configured();
    const setupKnown = typeof status?.configured === "boolean" || Boolean(userConfig);
    const overviewStatus = get("#workload-status");
    const list = get("#workload-list");
    const setupLink = get("#configure-stack");
    get("#running-count").textContent = countsAvailable ? containers.filter(running).length : "—";
    get("#attention-count").textContent = countsAvailable ? containers.filter(needsAttention).length : "—";
    get("#connection-status").textContent = !setupKnown ? "Unavailable" : !setupDone ? "Not configured"
      : userConfig?.proxies?.enabled ? "Proxy" : userConfig ? "Direct" : "Unavailable";

    const accessMessages = {
      local: "Dashboard access is local only.",
      network: "Dashboard network access is enabled. Remote access requires an API key.",
    };
    message("#dashboard-access", accessMessages[status?.dashboard_access] || "");
    const portableAccess = status?.capabilities?.portable_backups;
    get("#portable-controls").hidden = portableAccess !== true;
    message("#portable-access", portableAccess === true ? "" : portableAccess === false
      ? "Sign in with the API key to manage portable backups."
      : "Refresh status to check access to portable backups.");

    let problem = "";
    if (!status) {
      problem = requestError?.status === 401
        ? "Sign in with the API key to view stack status. Refresh status to sign in again."
        : "The dashboard could not load stack status. Refresh status to try again.";
      overviewStatus.textContent = "Stack status unavailable.";
    } else if (!available) {
      problem = status.docker_available
        ? "Money4Band could not list Docker containers. Check your Docker context and permissions, then refresh."
        : "Docker is unavailable. Check that Docker is running and accessible to Money4Band, then refresh.";
      overviewStatus.textContent = "Container data unavailable.";
    } else if (ownershipUnverified) {
      overviewStatus.textContent = containers.length
        ? "Showing verified containers only."
        : "Container ownership could not be verified.";
    } else if (!containers.length) {
      overviewStatus.textContent = setupKnown && !setupDone
        ? "Finish setup to start your stack."
        : "No containers were found for this installation.";
    } else {
      overviewStatus.textContent = containers.some(running)
        ? "Container status from Docker."
        : "No containers are running.";
    }
    const warnings = Array.isArray(status?.warnings) ? status.warnings.filter((item) => typeof item === "string") : [];
    message("#overview-problem", [problem, ...warnings].filter(Boolean).join(" "), true);
    list.hidden = !available || !containers.length;
    renderWorkloads(list, available ? containers : []);
    setupLink.hidden = !setupKnown || setupDone;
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
        renderStatus(live.status === "rejected" ? live.reason : undefined);
      })
      .finally(() => {
        refresh.disabled = false;
        pendingRefresh = undefined;
      });
    return pendingRefresh;
  }

  function confirmAction(action, description = confirmationCopy[action]) {
    const dialog = get("#action-dialog");
    get("#action-title").textContent = actionLabels[action];
    get("#action-description").textContent = description;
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

  function setReleaseBusy(busy) {
    pendingRelease = busy;
    for (const selector of ["#check-update", "#install-update", "#rollback-release", "#rollback-version"]) {
      get(selector).disabled = busy;
    }
  }

  async function checkUpdate() {
    if (pendingRelease) return;
    setReleaseBusy(true);
    message("#update-status", "Checking for updates…");
    try {
      const release = await request("/api/update/check");
      latestVersion = release.update_available ? release.latest_version : undefined;
      message("#update-status", latestVersion
        ? "Version " + latestVersion + " is available."
        : "You are running version " + release.current_version + ". No update is available.");
      get("#install-update").hidden = !latestVersion;
    } catch (error) {
      latestVersion = undefined;
      get("#install-update").hidden = true;
      message("#update-status", error.status === 503
        ? error.message
        : "Could not check for updates. Try again.", true);
    } finally {
      setReleaseBusy(false);
    }
  }

  async function applyRelease(action, version, confirmation) {
    if (pendingRelease || !await confirmAction(action, confirmation)) return;
    setReleaseBusy(true);
    message("#update-status", "Installing Money4Band…");
    try {
      const updated = await post("/api/update/apply", { version });
      message("#update-status", "Installed version " + updated.updated_to + ". Reopen Money4Band to use the update.");
      get("#install-update").hidden = true;
      latestVersion = undefined;
    } catch (error) {
      let detail = "The update failed. Check the release version and the Money4Band logs.";
      if (error.status === 409) detail = error.message;
      if (error.status === 401) detail = "Sign in with the API key to install a release.";
      message("#update-status", detail, true);
    } finally {
      setReleaseBusy(false);
      if (document.activeElement === document.body) get("#update-status").focus();
    }
  }

  function rollbackRelease(event) {
    event.preventDefault();
    const versionField = get("#rollback-version");
    const version = versionField.value.trim();
    if (!/^v?[0-9]+\.[0-9]+\.[0-9]+$/.test(version)) {
      message("#update-status", "Enter a release version like 5.1.2.", true);
      versionField.focus();
      return;
    }
    return applyRelease("rollback", version,
      "Install Money4Band " + version + "? Check that your configuration is compatible with that release. Reopen the dashboard after it finishes.");
  }

  function setPortableBusy(busy) {
    pendingPortable = busy;
    for (const selector of ["#create-portable", "#refresh-portable", "#portable-file", "#restore-portable"]) {
      get(selector).disabled = busy;
    }
  }

  function portableError(error) {
    if (error.status === 401) return "Sign in to manage portable backups.";
    return error.status ? error.message : "The dashboard could not reach Money4Band. Try again.";
  }

  function renderArchives(archives) {
    portableArchives = archives.filter((entry) => typeof entry?.name === "string"
      && /^m4b-portable-[a-zA-Z0-9._-]+\.zip$/.test(entry.name));
    const list = get("#portable-archives");
    list.replaceChildren(...portableArchives.map((entry) => {
      const item = element("li");
      const link = element("a", "Download " + entry.name);
      link.href = portablePath + "/" + encodeURIComponent(entry.name);
      link.download = entry.name;
      item.append(link);
      if (Number.isSafeInteger(entry.size) && entry.size >= 0) {
        item.append(" · " + new Intl.NumberFormat().format(entry.size) + " bytes");
      }
      return item;
    }));
    list.hidden = !portableArchives.length;
    message("#portable-list-status", portableArchives.length ? "" : "No portable backups yet.");
  }

  async function refreshPortable() {
    if (pendingPortable || status?.capabilities?.portable_backups !== true) return;
    setPortableBusy(true);
    message("#portable-list-status", "Loading portable backups…");
    try {
      const result = await request(portablePath);
      renderArchives(result.archives || []);
    } catch (error) {
      message("#portable-list-status", portableError(error), true);
    } finally {
      setPortableBusy(false);
    }
  }

  async function createPortable() {
    if (pendingPortable || status?.capabilities?.portable_backups !== true) return;
    setPortableBusy(true);
    message("#portable-status", "Creating portable backup…");
    try {
      const archive = await post(portablePath, {});
      renderArchives([archive, ...portableArchives.filter((entry) => entry.name !== archive.name)]);
      message("#portable-status", "Portable backup created. Download it from the list and keep it private.");
    } catch (error) {
      message("#portable-status", portableError(error), true);
    } finally {
      setPortableBusy(false);
      if (document.activeElement === document.body) get("#portable-status").focus();
    }
  }

  async function restorePortable(event) {
    event.preventDefault();
    if (pendingPortable || status?.capabilities?.portable_backups !== true) return;
    const field = get("#portable-file");
    const file = field.files[0];
    if (!file?.size || !/\.zip$/i.test(file.name)) {
      message("#portable-status", "Choose a portable ZIP backup first.", true);
      field.focus();
      return;
    }
    if (!await confirmAction("restore",
      "Restore " + file.name + "? Restore requires a stopped stack and a fresh installation. The ZIP contains credentials and Docker data.")) return;
    setPortableBusy(true);
    message("#portable-status", "Uploading and restoring portable backup…");
    try {
      const result = await request(portablePath + "/restore", {
        method: "POST",
        headers: { "Content-Type": "application/zip" },
        body: file,
      });
      if (result.status !== "ok") throw new Error("Could not restore the portable backup.");
      field.value = "";
      message("#portable-status", "Portable backup restored. Restart the dashboard to load the restored API key and settings. Review the saved setup before starting the stack.");
      refreshStatus();
    } catch (error) {
      message("#portable-status", portableError(error), true);
    } finally {
      setPortableBusy(false);
      if (document.activeElement === document.body) get("#portable-status").focus();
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
    if (next === "overview") refreshOverview();
    if (next === "app-directory") loadCatalog();
  }

  function refreshOverview() {
    return refreshStatus().then(refreshPortable);
  }

  get("#refresh").addEventListener("click", refreshOverview);
  get("#check-update").addEventListener("click", checkUpdate);
  get("#install-update").addEventListener("click", () => {
    if (latestVersion) applyRelease("update", latestVersion);
  });
  get("#rollback-form").addEventListener("submit", rollbackRelease);
  get("#refresh-portable").addEventListener("click", refreshPortable);
  get("#create-portable").addEventListener("click", createPortable);
  get("#portable-restore-form").addEventListener("submit", restorePortable);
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
