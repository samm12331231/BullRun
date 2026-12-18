import { chromium } from "playwright";
import assert from "node:assert/strict";
(async () => {
  const browser = await chromium.launch({ channel: "chrome" });
  try {
    const page = await browser.newPage({
      viewport: { width: 390, height: 844 },
    });
    await page.addInitScript(() => {
      window.voiceChecks = [];
      speechSynthesis.speak = (phrase) => window.voiceChecks.push(phrase.text);
      speechSynthesis.cancel = () => window.voiceChecks.push("stop");
    });
    await page.goto("http://127.0.0.1:8799");
    const run = page.getByRole("button", { name: "Run risk replay" });
    await run.click();
    await page.getByText("Order blocked", { exact: true }).waitFor();
    await page.getByText("Audit proof", { exact: true }).click();
    assert.match(await page.locator("code").innerText(), /^[0-9a-f]{64}$/);
    await page.getByRole("button", { name: "Listen", exact: true }).click();
    await page.getByRole("button", { name: "Stop voice", exact: true }).click();
    assert.match(
      (await page.evaluate(() => window.voiceChecks)).join(" "),
      /2% RULE/,
    );
    assert(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    await page.screenshot({ path: "../replay-redesign.png", fullPage: true });
    await page.getByLabel("Scenario").selectOption({ label: "Control" });
    await page.getByText("Risk checks passed", { exact: true }).waitFor();
    assert.equal(await page.getByRole("tab").count(), 3);
    console.log(
      "PASS replay, audit hash, Listen/Stop, scenario switch, mobile width and unified navigation",
    );
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
