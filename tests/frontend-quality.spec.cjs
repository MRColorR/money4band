const { test, expect } = require("@playwright/test");
const { AxeBuilder } = require("@axe-core/playwright");
const { servedPage, origin } = require("./browser_dashboard_flows.cjs");
const fs = require("node:fs");
const path = require("node:path");

const widths = [320, 375, 768, 1024, 1440];
const locales = ["en", "de", "zh-Hans"];
const themes = ["light", "dark"];
const baselineDir = path.join(__dirname, "frontend-quality.spec.cjs-snapshots");
const isLinux = process.platform === "linux";
const updating = process.env.M4B_UPDATE_BASELINES === "1";
const required = process.env.M4B_REQUIRE_BASELINES === "1";
const compare = isLinux && (fs.existsSync(baselineDir) || updating);
if (updating && (!isLinux || required)) {
  throw new Error("Update visual baselines only on Linux, outside the required CI gate.");
}
if (required && !compare) {
  throw new Error("Approved visual baselines are required but missing.");
}

test.describe.configure({ mode: "parallel" });

for (const locale of locales) {
  for (const theme of themes) {
    for (const width of widths) {
      test(`overview ${locale} ${theme} ${width}`, async ({ browser }, testInfo) => {
        const page = await servedPage(browser, undefined, origin, {
          viewport: { width, height: 900 }, locale, colorScheme: theme,
          reducedMotion: "reduce",
        });
        try {
          await page.goto(origin);
          await page.getByText("test-container", { exact: true }).waitFor();
          await expect(page.locator("html")).toHaveAttribute("lang", locale);
          await expect(page.locator("#theme-select")).toHaveValue("system");
          expect(await page.evaluate(() => matchMedia("(prefers-color-scheme: dark)").matches)).toBe(theme === "dark");
          expect(await page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor))
            .toBe(theme === "dark" ? "rgb(12, 22, 34)" : "rgb(243, 248, 252)");
          await expect(page.locator('meta[name="robots"]')).toHaveAttribute("content", "noindex,nofollow");
          expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
          for (const id of ["#language-select", "#theme-select"]) {
            const box = await page.locator(id).boundingBox();
            expect(box.height).toBeGreaterThanOrEqual(44);
            expect(box.width).toBeGreaterThanOrEqual(44);
            if (width >= 741) {
              const bounds = await page.locator(id).evaluate(node => {
                const sidebar = node.closest(".sidebar");
                const outer = sidebar.getBoundingClientRect();
                const padding = parseFloat(getComputedStyle(sidebar).paddingRight);
                return { right: node.getBoundingClientRect().right, limit: outer.right - padding };
              });
              expect(bounds.right).toBeLessThanOrEqual(bounds.limit + 1);
            }
          }
          if (locale === "de") {
            // Hosted Linux revealed awkward mid-word German wrapping.
            for (const selector of ['[data-i18n="overview.attention"]', '#refresh']) {
              const intact = await page.locator(selector).evaluate(node => {
                const text = node.firstChild;
                return Array.from(text.textContent.matchAll(/\S+/g)).every(word => {
                  const range = document.createRange();
                  range.setStart(text, word.index);
                  range.setEnd(text, word.index + word[0].length);
                  return range.getClientRects().length === 1;
                });
              });
              expect(intact, selector).toBe(true);
            }
          }
          if (width === 320 || width === 1440) {
            const result = await new AxeBuilder({ page })
              .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
            await testInfo.attach("axe", { body: JSON.stringify(result, null, 2), contentType: "application/json" });
            expect(result.violations.filter(v => ["serious", "critical"].includes(v.impact))).toEqual([]);
          }
          const name = `overview-${locale}-${theme}-${width}.png`;
          // Capture all 30 cases even during initial baseline review. Once the
          // reviewed Linux baselines are committed, changed pixels fail CI.
          if (compare) await expect(page).toHaveScreenshot(name, { animations: "disabled", fullPage: true });
          await testInfo.attach(name, { body: await page.screenshot({ animations: "disabled", fullPage: true }), contentType: "image/png" });
        } finally { await page.close(); }
      });
    }
  }
}

for (const locale of locales) {
  for (const theme of themes) {
    test(`setup ${locale} ${theme} 320`, async ({ browser }, testInfo) => {
      const page = await servedPage(browser, undefined, origin, { locale, colorScheme: theme });
      try {
        await page.goto(origin + "/#setup");
        await expect(page.locator("#setup-form")).toBeVisible();
        await page.locator("#setup-connection button[type=submit]").click();
        const checkbox = page.locator("#setup-app-list input[type=checkbox]").first();
        await expect(checkbox).toBeVisible();
        const box = await checkbox.boundingBox();
        expect(box.height).toBeGreaterThanOrEqual(44);
        expect(box.width).toBeGreaterThanOrEqual(44);
        await checkbox.check();
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
        const result = await new AxeBuilder({ page })
          .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
        await testInfo.attach("axe", { body: JSON.stringify(result, null, 2), contentType: "application/json" });
        expect(result.violations.filter(v => ["serious", "critical"].includes(v.impact))).toEqual([]);
      } finally { await page.close(); }
    });
  }
}

test("localized errors preserve unknown diagnostic text; controls meet 44px", async ({ browser }) => {
  const page = await servedPage(browser, undefined, origin, { locale: "it" });
  try {
    await page.goto(origin + "/#setup");
    const direct = page.locator('input[name="connection"][value="direct"]');
    await expect(direct).toBeVisible();
    const box = await direct.boundingBox();
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(box.width).toBeGreaterThanOrEqual(44);
    const errors = await page.evaluate(() => [
      window.m4bI18n.apiDetail("Invalid setup request."),
      window.m4bI18n.apiDetail("<unknown diagnostic>"),
    ]);
    expect(errors).toEqual(["Richiesta di configurazione non valida.", "<unknown diagnostic>"]);
  } finally { await page.close(); }
});
