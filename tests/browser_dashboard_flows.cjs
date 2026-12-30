// Optional headless browser checks. Run with Node and Playwright installed.
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const http = require("node:http");
const path = require("node:path");
const { chromium } = require("playwright");

const origin = "http://127.0.0.1:38187";
const root = path.join(__dirname, "..", "money4band", "resources", "www");
const fixtureApp = {
  name: "testapp",
  display_name: "Test provider",
  visible: true,
  enabled: false,
  fields: [{ key: "uuid", label: "UUID", configured: false, required: true, generated: true }],
  manual_instructions: ["Claim your new device in the provider account."],
  provider_url: "https://provider.example.invalid/account",
};
const registry = {
  "/api/status": {
    docker_available: true,
    containers: [{ name: "test-container", state: "running" }],
    capabilities: { portable_backups: true },
  },
  "/api/config/user": { settings: { setup_completed: true } },
  "/api/setup": {
    connection: { mode: "direct", proxy_count: 0, invalid_proxy_count: 1 },
    apps: [fixtureApp],
  },
  "/api/import/formats": { formats: ["cashfactory", "internetincome"] },
  "/api/backups/portable": { archives: [] },
};

async function servedPage(browser, respond = () => undefined, baseUrl = origin, options = {}) {
  const context = await browser.newContext({ viewport: { width: 320, height: 720 }, locale: "en", colorScheme: "light", ...options });
  const page = await context.newPage();
  page.once("close", () => context.close().catch(() => {}));
  page.setDefaultTimeout(5000);
  await page.route(baseUrl + "/**", async (route) => {
    const url = new URL(route.request().url()).pathname;
    const custom = await respond(url, route.request());
    if (custom !== undefined) return route.fulfill({ json: custom });
    if (url in registry) return route.fulfill({ json: registry[url] });
    if (url === "/api/setup/preview") {
      const current = route.request().postDataJSON().apps.testapp;
      return route.fulfill({ json: { ...registry["/api/setup"], apps: [{ ...fixtureApp, enabled: current?.enabled || false }] } });
    }
    if (url === "/.images/M4B_logo_small.png") {
      return route.fulfill({ path: path.join(root, "..", "assets", "M4B_logo_small.png"), contentType: "image/png" });
    }
    if (url === "/favicon.ico") {
      return route.fulfill({ path: path.join(root, "favicon.ico"), contentType: "image/x-icon" });
    }
    if (url === "/" || url === "/dashboard.css" || url.startsWith("/scripts/") || url.startsWith("/locales/")) {
      const file = url === "/" ? "index.html" : url.slice(1);
      const contentType = url === "/" ? "text/html" : url.endsWith(".css") ? "text/css" : "application/javascript";
      return route.fulfill({ body: await fs.readFile(path.join(root, file)), contentType });
    }
    return route.fulfill({ status: 404 });
  });
  return page;
}

async function startFromSkipFragment(browser) {
  const page = await servedPage(browser);
  try {
    await page.goto(origin + "/#main");
    await page.getByText("test-container", { exact: true }).waitFor();
    await page.getByRole("button", { name: "Stop", exact: true }).click();
    await page.getByRole("dialog", { name: "Stop stack" })
      .getByText(/stops and removes the containers/).waitFor();
    await page.getByText("Saved settings and named volumes are kept.", { exact: false }).waitFor();
  } finally {
    await page.close();
  }
}

async function dashboardLoadsOnlyItsScripts(browser) {
  const page = await servedPage(browser);
  const scripts = [];
  const problems = [];
  page.on("request", (request) => {
    if (request.resourceType() === "script") scripts.push(request.url());
  });
  page.on("pageerror", (error) => problems.push(error.message));
  page.on("console", (message) => {
    if (["warning", "error"].includes(message.type())) problems.push(message.text());
  });
  try {
    await page.goto(origin);
    await page.getByText("test-container", { exact: true }).waitFor();
    await page.getByText("No portable backups yet.", { exact: true }).waitFor();
    assert.deepEqual(scripts.sort(), ["/scripts/auth.js", "/scripts/dashboard.js", "/scripts/setup.js", "/scripts/theme.js", "/scripts/i18n.js", ...["en", "it", "es", "pt-BR", "fr", "de", "zh-Hans"].map((locale) => "/locales/" + locale + ".js")].map((item) => origin + item).sort());
    assert.deepEqual(problems, []);
  } finally {
    await page.close();
  }
}

async function overviewSkipsPortableBackupsWithoutAccess(browser) {
  const page = await servedPage(browser, (url) => {
    if (url === "/api/status") return {
      ...registry[url],
      dashboard_access: "network",
      capabilities: { portable_backups: false },
    };
  });
  const requests = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/backups/portable")) requests.push(request.url());
  });
  try {
    await page.goto(origin);
    await page.getByText("Sign in with the API key to manage portable backups.").waitFor();
    assert.deepEqual(requests, []);
    assert.equal(await page.getByRole("button", { name: "Create portable backup" }).count(), 0);
    await page.getByRole("button", { name: "Refresh status" }).click();
    await page.getByText("test-container", { exact: true }).waitFor();
    assert.deepEqual(requests, []);
  } finally {
    await page.close();
  }
}

async function systemThemeDefaultsAndRemembersTheOverride(browser) {
  const page = await servedPage(browser);
  try {
    await page.goto(origin);
    const select = page.locator("#theme-select");
    assert.equal(await select.inputValue(), "system");
    assert.equal(await page.locator("html").getAttribute("data-theme"), null);
    await select.selectOption("dark");
    assert.equal(await page.locator("html").getAttribute("data-theme"), "dark");
    await page.reload();
    assert.equal(await select.inputValue(), "dark");
    assert.equal(await page.locator("html").getAttribute("data-theme"), "dark");
    await select.selectOption("light");
    assert.equal(await page.locator("html").getAttribute("data-theme"), "light");
    await select.selectOption("system");
    assert.equal(await page.locator("html").getAttribute("data-theme"), null);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
  } finally { await page.close(); }
}

async function dashboardDistinguishesOwnershipFromEmptyStack(browser) {
  let payload = {
    docker_available: true,
    dashboard_access: "network",
    containers: [],
    ownership_unverified: true,
    warnings: ["Some containers could not safely be attributed to this installation."],
  };
  const page = await servedPage(browser, (url) => url === "/api/status" ? payload : undefined);
  try {
    await page.goto(origin);
    const status = page.locator("#workload-status");
    const running = page.locator("#running-count");
    const notice = page.locator("#overview-problem");
    await status.getByText("Container ownership could not be verified.", { exact: true }).waitFor();
    await notice.getByText(payload.warnings[0], { exact: true }).waitFor();
    assert.equal(await running.textContent(), "—");
    await page.locator("#dashboard-access").getByText(/Remote access requires an API key/).waitFor();

    payload = { docker_available: true, dashboard_access: "local", containers: [] };
    await page.getByRole("button", { name: "Refresh status" }).click();
    await status.getByText("No containers were found for this installation.", { exact: true }).waitFor();
    assert.equal(await running.textContent(), "0");
    assert.equal(await notice.isVisible(), false);
    await page.locator("#dashboard-access").getByText("Dashboard access is local only.", { exact: true }).waitFor();

    payload = {
      ...payload, ownership_unverified: true,
      warnings: ["Some containers could not safely be attributed to this installation."],
      containers: [{ name: "test-container", state: "running" }],
    };
    await page.getByRole("button", { name: "Refresh status" }).click();
    await status.getByText("Showing verified containers only.", { exact: true }).waitFor();
    await page.getByText("test-container", { exact: true }).waitFor();
    assert.equal(await running.textContent(), "—");
  } finally {
    await page.close();
  }
}

async function dashboardDistinguishesDockerAndApiFailures(browser) {
  const page = await servedPage(browser);
  let failedRequest = false;
  await page.route(origin + "/api/status", (route) => route.fulfill(failedRequest
    ? { status: 503, json: { detail: "Fixture failure" } }
    : { json: {
      docker_available: true, error: "Failed to list containers", containers: [], dashboard_access: "local",
    } }));
  try {
    await page.goto(origin);
    const status = page.locator("#workload-status");
    await status.getByText("Container data unavailable.", { exact: true }).waitFor();
    await page.locator("#overview-problem").getByText(/could not list Docker containers/).waitFor();
    assert.equal(await page.locator("#running-count").textContent(), "—");
    assert.equal(await page.getByRole("button", { name: "Start stack", exact: true }).isEnabled(), false);
    await page.locator("#dashboard-access").getByText("Dashboard access is local only.", { exact: true }).waitFor();
    failedRequest = true;
    await page.getByRole("button", { name: "Refresh status" }).click();
    await status.getByText("Stack status unavailable.", { exact: true }).waitFor();
    await page.locator("#overview-problem").getByText(/could not load stack status/).waitFor();
    assert.equal(await page.locator("#running-count").textContent(), "—");
    assert.equal(await page.locator("#dashboard-access").isVisible(), false);
  } finally {
    await page.close();
  }
}

async function dashboardGroupsContainersByComposeProject(browser) {
  const running = ({ name, project, route }) => ({ name, project, route, state: "running" });
  const direct = running({ name: "Shared app", project: "fixture-main", route: "Direct" });
  let containers = [
    running({ name: "Shared app", project: "fixture-proxy-two", route: "Proxy 2" }),
    running({ name: "Shared app", project: "fixture-proxy-one", route: "Proxy 1" }),
    direct,
    running({ name: "Second provider", project: "fixture-proxy-one", route: "Proxy 1" }),
    { name: "Stopped provider", project: "fixture-proxy-two", route: "Proxy 2", state: "exited" },
  ];
  const page = await servedPage(browser, (url) => {
    if (url === "/api/status") return { docker_available: true, containers };
    if (url === "/api/config/user") return {
      settings: { setup_completed: true },
      proxies: { enabled: true, instance_projects: ["unverified-configured-project"] },
    };
  });
  const workload = page.locator("#workload-list");
  try {
    await page.goto(origin);
    const proxyTwo = workload.getByRole("region", { name: "Proxy 2 · fixture-proxy-two", exact: true });
    const proxyOne = workload.getByRole("region", { name: "Proxy 1 · fixture-proxy-one", exact: true });
    const main = workload.getByRole("region", { name: "Direct · fixture-main", exact: true });
    await proxyTwo.getByText("Stopped provider", { exact: true }).waitFor();
    await proxyTwo.getByText("Exited", { exact: true }).waitFor();
    await proxyOne.getByText("Second provider", { exact: true }).waitFor();
    assert.equal(await main.getByText("Shared app", { exact: true }).count(), 1);
    assert.equal(await proxyOne.getByText("Shared app", { exact: true }).count(), 1);
    assert.equal(await proxyTwo.getByText("Shared app", { exact: true }).count(), 1);
    assert.equal(await workload.getByText("unverified-configured-project", { exact: false }).count(), 0);
    assert.deepEqual(await workload.getByRole("heading", { level: 3 }).allTextContents(), [
      "Direct · fixture-main", "Proxy 1 · fixture-proxy-one", "Proxy 2 · fixture-proxy-two",
    ]);
    assert.equal(await page.locator("#running-count").textContent(), "4");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);

    containers = [direct];
    await page.getByRole("button", { name: "Refresh status" }).click();
    await page.getByRole("heading", { name: "Stack", exact: true }).waitFor();
    assert.equal(await workload.getByRole("region").count(), 0);
    assert.equal(await workload.getByText("Shared app", { exact: true }).count(), 1);
    assert.equal(await workload.getByText("Direct", { exact: true }).count(), 1);
  } finally {
    await page.close();
  }
}

async function setupProviderWithGeneratedId(browser) {
  const page = await servedPage(browser);
  try {
    await page.goto(origin + "/#setup");
    const chooseApps = page.getByRole("button", { name: "Choose apps" });
    await chooseApps.waitFor();
    await page.getByLabel("Through proxies").check();
    await page.getByText(/Enter a complete replacement list/).waitFor();
    await page.getByLabel("Direct", { exact: true }).check();
    await chooseApps.click();
    await page.getByLabel("Test provider", { exact: true }).check();
    const uuid = page.getByRole("group", { name: "Test provider credentials" }).getByLabel("UUID");
    assert.equal(await uuid.evaluate((input) => input.required), false);
    await page.getByText("Leave blank to generate an ID.", { exact: true }).waitFor();
    await page.getByText(fixtureApp.manual_instructions[0], { exact: true }).waitFor();
    assert.equal(await page.getByRole("link", { name: "Provider account" }).getAttribute("href"), fixtureApp.provider_url);
    await page.getByRole("button", { name: "Review setup" }).click();
    await page.getByRole("heading", { name: "Review setup" }).waitFor();
    await page.locator("#setup-review").getByText(fixtureApp.manual_instructions[0], { exact: true }).waitFor();
  } finally {
    await page.close();
  }
}

async function fieldBoundariesMeetNonTextContrast(browser) {
  const page = await servedPage(browser);
  try {
    await page.goto(origin + "/#setup");
    const device = page.getByLabel("Device name");
    await device.waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
    const ratio = await device.evaluate((input) => {
      function luminance(rgb) {
        const channels = rgb.match(/\d+/g).slice(0, 3).map((value) => {
          const s = Number(value) / 255;
          return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
        });
        return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722;
      }
      const border = luminance(getComputedStyle(input).borderTopColor);
      const background = luminance(getComputedStyle(input.closest("form")).backgroundColor);
      return (Math.max(border, background) + 0.05) / (Math.min(border, background) + 0.05);
    });
    assert.ok(ratio >= 3, "The device input boundary should have 3:1 contrast, got " + ratio);
  } finally {
    await page.close();
  }
}

async function importReviewKeepsKeyboardFocus(browser) {
  const page = await servedPage(browser, (url) => {
    if (url === "/api/import/preview") return { changes: ["Dummy settings"], can_save: true };
  });
  let saves = 0;
  await page.route(origin + "/api/import/save", (route) => {
    saves += 1;
    return route.fulfill(saves === 1
      ? { status: 409, json: { detail: "Setup is busy. Try again." } }
      : { json: { changes: ["Dummy settings"] } });
  });
  try {
    await page.goto(origin + "/#setup");
    const file = page.getByLabel("Configuration file");
    await file.setInputFiles({ name: "fixture.env", mimeType: "text/plain", buffer: Buffer.from("FIXTURE=1") });
    await page.getByRole("button", { name: "Preview import" }).press("Enter");
    await page.getByText("Preview ready.", { exact: false }).waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.id), "import-review-title");
    await page.keyboard.press("Tab");
    assert.equal(await page.evaluate(() => document.activeElement.id), "cancel-import");
    await page.keyboard.press("Tab");
    assert.equal(await page.evaluate(() => document.activeElement.id), "save-import");
    await page.keyboard.press("Enter");
    await page.getByText("Setup is busy. Try again.", { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.id), "import-status");
    await page.getByRole("button", { name: "Save imported settings" }).press("Enter");
    await page.getByText("Imported settings saved.", { exact: false }).waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.id), "import-status");
    assert.equal(saves, 2);
  } finally {
    await page.close();
  }
}

async function staleImportPreviewIsDiscarded(browser) {
  let delayFirstPreview;
  let releaseSave;
  let saved;
  const held = new Promise((resolve) => { delayFirstPreview = resolve; });
  const saving = new Promise((resolve) => { releaseSave = resolve; });
  const page = await servedPage(browser, async (url, request) => {
    if (url === "/api/import/preview") {
      if (request.postDataJSON().source === "cashfactory") await held;
      return { changes: ["Dummy settings"], skipped: [] };
    }
    if (url === "/api/import/save") {
      saved = request.postDataJSON();
      await saving;
      return { changes: ["Dummy settings"] };
    }
  });
  try {
    await page.goto(origin + "/#setup");
    const source = page.getByLabel("Source format");
    const file = page.getByLabel("Configuration file");
    const preview = page.getByRole("button", { name: "Preview import" });
    const save = page.getByRole("button", { name: "Save imported settings" });
    await source.selectOption("cashfactory");
    await file.setInputFiles({ name: "first.env", mimeType: "text/plain", buffer: Buffer.from("FIRST_FIXTURE=1") });
    const waiting = page.waitForRequest((request) => request.url().endsWith("/api/import/preview"));
    await preview.click();
    await waiting;
    await source.selectOption("internetincome");
    await file.setInputFiles({ name: "second.conf", mimeType: "text/plain", buffer: Buffer.from("SECOND_FIXTURE=1") });
    delayFirstPreview();
    await page.waitForFunction(() => !document.querySelector("#preview-import").disabled);
    assert.equal(await save.isVisible(), false, "The first result must not arm Save");
    assert.equal(saved, undefined);
    await preview.click();
    await page.getByText("second.conf · InternetIncome", { exact: true }).waitFor();
    const waitingForSave = page.waitForRequest((request) => request.url().endsWith("/api/import/save"));
    await save.click();
    await waitingForSave;
    assert.equal(await source.isDisabled(), true);
    assert.equal(await file.isDisabled(), true);
    assert.equal(await page.getByRole("button", { name: "Cancel", exact: true }).isDisabled(), true);
    releaseSave();
    await page.getByText("Imported settings saved.", { exact: false }).waitFor();
    assert.deepEqual(saved, { source: "internetincome", content: "SECOND_FIXTURE=1" });
  } finally {
    delayFirstPreview();
    releaseSave();
    await page.close();
  }
}

async function updateCanBeRetriedAfterBusyResponse(browser) {
  const page = await servedPage(browser, (url) => {
    if (url === "/api/update/check") return { update_available: true, latest_version: "5.1.3" };
  });
  const busy = "Another Money4Band operation is changing this installation. Wait for it to finish, then retry.";
  let attempts = 0;
  await page.route(origin + "/api/update/apply", (route) => {
    attempts += 1;
    return route.fulfill(attempts === 1
      ? { status: 409, json: { detail: busy } }
      : { json: { updated_to: "5.1.3" } });
  });
  try {
    await page.goto(origin);
    await page.getByRole("button", { name: "Check for updates" }).click();
    const install = page.getByRole("button", { name: "Install update", exact: true });
    const confirm = page.getByRole("dialog", { name: "Install update" })
      .getByRole("button", { name: "Install update", exact: true });
    await install.click();
    await confirm.click();
    await page.getByText(busy, { exact: true }).waitFor();
    await install.click();
    await confirm.click();
    await page.getByText(/Installed version 5\.1\.3/).waitFor();
    assert.equal(attempts, 2);
  } finally {
    await page.close();
  }
}

async function updateCheckReportsGitHubRateLimit(browser) {
  const page = await servedPage(browser);
  const detail = "Could not check for updates. GitHub API rate limit reached. Try again later.";
  let attempts = 0;
  await page.route(origin + "/api/update/check", (route) => {
    attempts += 1;
    return route.fulfill(attempts === 2
      ? { status: 503, json: { detail } }
      : { json: { current_version: "5.2.0", update_available: true, latest_version: "5.2.1" } });
  });
  try {
    await page.goto(origin);
    const check = page.getByRole("button", { name: "Check for updates" });
    const install = page.getByRole("button", { name: "Install update", exact: true });
    await check.click();
    await install.waitFor({ state: "visible" });
    await check.click();
    await page.getByText(detail, { exact: true }).waitFor();
    await install.waitFor({ state: "hidden" });
    await check.click();
    await install.waitFor({ state: "visible" });
  } finally {
    await page.close();
  }
}

async function rollbackRequiresConfirmation(browser) {
  const page = await servedPage(browser);
  const versions = [];
  await page.route(origin + "/api/update/apply", (route) => {
    versions.push(route.request().postDataJSON().version);
    return route.fulfill({ json: { status: "ok", updated_to: "5.1.2" } });
  });
  try {
    await page.goto(origin);
    const version = page.getByLabel("Release version");
    const start = page.getByRole("button", { name: "Roll back to release", exact: true });
    const dialog = page.getByRole("dialog", { name: "Roll back to release" });
    await version.fill("latest");
    await start.click();
    await page.getByText("Enter a release version like 5.1.2.", { exact: true }).waitFor();
    assert.deepEqual(versions, []);
    await version.fill("5.1.2");
    await start.click();
    await dialog.getByText(/5\.1\.2/).waitFor();
    await page.keyboard.press("Escape");
    assert.deepEqual(versions, []);
    await start.click();
    await dialog.getByRole("button", { name: "Roll back to release", exact: true }).click();
    await page.getByText(/Installed version 5\.1\.2/).waitFor();
    assert.deepEqual(versions, ["5.1.2"]);
  } finally {
    await page.close();
  }
}

async function portableBackupUsesSessionAndConfirmsRestore(browser) {
  const name = "m4b-portable-test.zip";
  const zip = Buffer.from([80, 75, 3, 4, 1, 2]);
  const downloadPath = "/api/backups/portable/" + name;
  const server = http.createServer((request, response) => {
    if (request.url !== downloadPath || !request.headers.cookie?.includes("fixture_session=active")) {
      response.writeHead(401).end();
      return;
    }
    response.writeHead(200, {
      "Content-Type": "application/zip",
      "Content-Disposition": 'attachment; filename="' + name + '"',
    }).end(zip);
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const baseUrl = "http://127.0.0.1:" + server.address().port;
  const page = await servedPage(browser, (url) => {
    if (url === "/api/status") return { ...registry[url], dashboard_access: "network" };
  }, baseUrl);
  let created = false;
  const restores = [];
  await page.context().addCookies([{ name: "fixture_session", value: "active", url: baseUrl, httpOnly: true }]);
  await page.route(baseUrl + "/api/backups/portable", (route) => {
    if (route.request().method() === "POST") {
      created = true;
      return route.fulfill({ json: { name, size: zip.length } });
    }
    return route.fulfill({ json: { archives: created ? [{ name, size: zip.length }] : [] } });
  });
  await page.route(baseUrl + downloadPath, (route) => route.continue());
  await page.route(baseUrl + "/api/backups/portable/restore", (route) => {
    restores.push(route.request().postDataBuffer());
    assert.equal(route.request().headers()["content-type"], "application/zip");
    return route.fulfill(restores.length === 1
      ? { status: 409, json: { detail: "Stop the stack before restoring." } }
      : { json: { status: "ok" } });
  });
  try {
    await page.goto(baseUrl);
    await page.getByText("No portable backups yet.", { exact: true }).waitFor();
    await page.getByRole("button", { name: "Create portable backup" }).click();
    const link = page.getByRole("link", { name: "Download " + name });
    assert.equal(await link.getAttribute("href"), downloadPath);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
    const downloaded = page.waitForEvent("download");
    await link.click();
    const archive = await downloaded;
    assert.equal(archive.suggestedFilename(), name);
    assert.deepEqual(await fs.readFile(await archive.path()), zip);
    const file = page.getByLabel("Portable ZIP file");
    await file.setInputFiles({ name, mimeType: "application/zip", buffer: zip });
    const start = page.getByRole("button", { name: "Restore portable backup", exact: true });
    const dialog = page.getByRole("dialog", { name: "Restore portable backup" });
    await start.click();
    await dialog.getByText(name, { exact: false }).waitFor();
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    assert.equal(restores.length, 0);
    await start.click();
    await dialog.getByRole("button", { name: "Restore portable backup", exact: true }).click();
    await page.getByText("Stop the stack before restoring.", { exact: true }).waitFor();
    await start.click();
    await dialog.getByRole("button", { name: "Restore portable backup", exact: true }).click();
    await page.getByText(/Restart the dashboard to load the restored API key and settings/).waitFor();
    assert.deepEqual(restores, [zip, zip]);
    assert.equal(await file.inputValue(), "");
  } finally {
    await page.close();
    await new Promise((resolve) => server.close(resolve));
  }
}

async function pinnedReferralKeepsMatchingCredit(browser) {
  const pinned = "https://provider.example.invalid/old-referral";
  const listed = "https://provider.example.invalid/new-referral";
  const referral = { url: listed, code: "LISTED", contributor: "Listed contributor" };
  const page = await servedPage(browser, (url) => {
    if (url === "/api/config/app") return { supported: { active: true, entries: [
      { name: "Old pin" }, { name: "Current pin" },
    ] } };
    if (url === "/api/apps") return [
      { category: "supported", name: "Old pin", picked_referral_url: pinned, referrals: [referral] },
      { category: "supported", name: "Current pin", picked_referral_url: listed, referrals: [referral] },
    ];
  });
  try {
    await page.goto(origin + "/#app-directory");
    const old = page.locator("article").filter({ has: page.getByRole("heading", { name: "Old pin" }) });
    const current = page.locator("article").filter({ has: page.getByRole("heading", { name: "Current pin" }) });
    await old.waitFor();
    assert.equal(await old.getByRole("link", { name: "Referral sign-up" }).getAttribute("href"), pinned);
    assert.equal(await old.getByText(/LISTED|Listed contributor/).count(), 0);
    assert.equal(await current.getByRole("link", { name: "Referral sign-up" }).getAttribute("href"), listed);
    assert.equal(await current.getByText("Referral code · LISTED", { exact: true }).count(), 1);
    assert.equal(await current.getByText("Referral contributed by Listed contributor", { exact: true }).count(), 1);
  } finally {
    await page.close();
  }
}

async function run() {
  const browser = await chromium.launch({
    executablePath: process.env.M4B_BROWSER_EXECUTABLE, headless: true, args: ["--disable-extensions"],
  });
  const tests = [startFromSkipFragment, dashboardLoadsOnlyItsScripts, dashboardDistinguishesOwnershipFromEmptyStack,
    dashboardDistinguishesDockerAndApiFailures, dashboardGroupsContainersByComposeProject, setupProviderWithGeneratedId, fieldBoundariesMeetNonTextContrast,
    importReviewKeepsKeyboardFocus, staleImportPreviewIsDiscarded,
    updateCanBeRetriedAfterBusyResponse, updateCheckReportsGitHubRateLimit, rollbackRequiresConfirmation,
    portableBackupUsesSessionAndConfirmsRestore, overviewSkipsPortableBackupsWithoutAccess,
    systemThemeDefaultsAndRemembersTheOverride, pinnedReferralKeepsMatchingCredit];
  try {
    for (const test of tests) {
      try {
        await test(browser);
        console.log("PASS", test.name);
      } catch (error) {
        console.error("FAIL", test.name, error);
        process.exitCode = 1;
      }
    }
  } finally {
    await browser.close();
  }
}

module.exports = { servedPage, origin };
if (require.main === module) run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
