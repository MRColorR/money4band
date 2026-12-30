const { defineConfig } = require("@playwright/test");
module.exports = defineConfig({
  testDir: "./tests",
  testMatch: "frontend-quality.spec.cjs",
  fullyParallel: true,
  workers: 2,
  updateSnapshots: process.env.M4B_UPDATE_BASELINES === "1" ? "all" : "none",
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    browserName: "chromium",
    launchOptions: { executablePath: process.env.M4B_BROWSER_EXECUTABLE },
  },
  snapshotPathTemplate: "{testDir}/{testFilePath}-snapshots/{arg}{ext}",
});
