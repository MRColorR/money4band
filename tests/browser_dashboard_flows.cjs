// Optional headless browser checks. Run with Node and Playwright installed.
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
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
  },
  "/api/config/user": { settings: { setup_completed: true } },
  "/api/setup": {
    connection: { mode: "direct", proxy_count: 0, invalid_proxy_count: 1 },
    apps: [fixtureApp],
  },
  "/api/import/formats": { formats: ["cashfactory", "internetincome"] },
};

async function servedPage(browser, respond = () => undefined) {
  const page = await browser.newPage({ viewport: { width: 320, height: 720 } });
  page.setDefaultTimeout(5000);
  await page.route(origin + "/**", async (route) => {
    const url = new URL(route.request().url()).pathname;
    const custom = await respond(url, route.request());
    if (custom !== undefined) return route.fulfill({ json: custom });
    if (url in registry) return route.fulfill({ json: registry[url] });
    if (url === "/api/setup/preview") {
      const current = route.request().postDataJSON().apps.testapp;
      return route.fulfill({ json: { ...registry["/api/setup"], apps: [{ ...fixtureApp, enabled: current?.enabled || false }] } });
    }
    if (url === "/" || url === "/dashboard.css" || url.startsWith("/scripts/")) {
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
  const browser = await chromium.launch({ executablePath: process.env.M4B_BROWSER_EXECUTABLE, headless: true });
  const tests = [startFromSkipFragment, setupProviderWithGeneratedId, fieldBoundariesMeetNonTextContrast,
    importReviewKeepsKeyboardFocus, staleImportPreviewIsDiscarded,
    updateCanBeRetriedAfterBusyResponse, pinnedReferralKeepsMatchingCredit];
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

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
