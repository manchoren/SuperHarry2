const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    await page.goto("file:///C:/SuperHarry2-worktrees/issue-317/docs/ui-components/index.html");
    const consent = page.getByLabel("Approve remote full-image inspection");
    await consent.waitFor();
    await consent.focus();
    await page.keyboard.press("Space");
    if (!(await consent.isChecked())) throw new Error("Desktop consent checkbox is not keyboard-operable.");
    await page.screenshot({
      path: "C:/SuperHarry2-worktrees/issue-317/playwright-artifacts/vision-consent-desktop.png",
      fullPage: true,
    });

    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    const narrowConsent = page.getByLabel("Approve remote full-image inspection");
    await narrowConsent.waitFor();
    const bounds = await narrowConsent.evaluate((element) =>
      (() => {
        const rect = element.closest("label").getBoundingClientRect();
        return { left: rect.left, right: rect.right };
      })()
    );
    if (bounds.left < 0 || bounds.right > 390) {
      throw new Error("Narrow consent control overflows the viewport.");
    }
    await narrowConsent.focus();
    await page.keyboard.press("Space");
    if (!(await narrowConsent.isChecked())) throw new Error("Narrow consent checkbox is not keyboard-operable.");
    await page.screenshot({
      path: "C:/SuperHarry2-worktrees/issue-317/playwright-artifacts/vision-consent-narrow.png",
      fullPage: true,
    });
    console.log("Vision consent desktop/narrow keyboard evidence passed");
  } finally {
    await browser.close();
  }
})();
