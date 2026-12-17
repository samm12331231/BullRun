import { chromium } from "playwright";
import assert from "node:assert/strict";

(async () => {
  const browser = await chromium.launch({ channel: "chrome" });
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.addInitScript(() => {
      window.speechCalls = [];
      window.speechSynthesis.speak = (entry) =>
        window.speechCalls.push(entry.text);
      window.speechSynthesis.cancel = () => window.speechCalls.push("cancel");
    });
    await page.goto("http://127.0.0.1:8799");
    await page.getByText("Load replay from server", { exact: true }).click();
    const replay = page.getByRole("button", { name: "Load red-team replay" });
    await replay.click();
    await page
      .getByRole("heading", { name: "Oversized paper order · REJECT" })
      .waitFor();
    assert.equal(
      await page.getByRole("button", { name: "Listen", exact: true }).count(),
      4,
    );
    await page
      .getByRole("button", { name: "Listen", exact: true })
      .nth(1)
      .click();
    await page.getByRole("button", { name: "Stop voice" }).nth(1).click();
    const calls = await page.evaluate(() => window.speechCalls);
    assert.match(calls[1], /2% RULE/);
    assert.equal(calls[2], "cancel");
    console.log("Recorded debrief:", calls[1]);
    await page.screenshot({ path: "replay-browser.png", fullPage: true });
    await context.setOffline(true);
    await replay.click();
    await page.getByText(/Could not load replay/).waitFor();
    console.log(await page.getByText(/Could not load replay/).innerText());
    await context.setOffline(false);
    await page.route("**/api/replay", (route) => route.fulfill({ json: [] }));
    await replay.click();
    await page.getByText("No replay results are available.").waitFor();
    console.log(
      await page.getByText("No replay results are available.").innerText(),
    );
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
