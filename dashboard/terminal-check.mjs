import { chromium } from "playwright";
import assert from "node:assert/strict";
const browser = await chromium.launch({ channel: "chrome" });
try {
  const p = await browser.newPage({ viewport: { width: 1440, height: 1080 } });
  const errors = [];
  p.on("pageerror", (e) => errors.push(e.message));
  p.setDefaultTimeout(6000);
  await p.addInitScript(() => {
    window.voices = [];
    window.speechSynthesis.speak = (x) => window.voices.push(x.text);
  });
  const btn = (name) => p.getByRole("button", { name, exact: true });
  const click = async (name) => btn(name).click();
  const tab = (name) => p.getByRole("tab", { name }).click();
  await p.goto("http://127.0.0.1:8799");
  await p.locator(".candles canvas").first().waitFor();
  await p.waitForTimeout(400);
  await p.screenshot({ path: "../docs/terminal.png" });
  await click("BTC");
  await click("30D");
  await click("180D");
  await click("90D");
  await click("SPY");
  await click("Play");
  await btn("Pause").waitFor();
  await p.waitForTimeout(2600);
  await click("Pause");
  await click("Step");
  await click("Kill switch");
  assert(await btn("Step").isDisabled());
  await click("Reset replay");
  await click("Speak trade thesis");
  assert.equal(await p.evaluate(() => window.voices.length), 1);
  for (const name of ["T+0", "T+7", "Expiry"]) {
    const b = p.locator(".legend").getByText(name);
    await b.click();
    await b.click();
  }
  await click("Inspect decision");
  await p.getByRole("dialog").waitFor();
  assert.match(await p.locator("code").first().textContent(), /^[a-f0-9]{64}$/);
  await p.waitForTimeout(280);
  await p.screenshot({ path: "../docs/audit.png" });
  await click("Close audit");
  for (const row of [0, 1]) {
    await p
      .locator(".ledger")
      .getByRole("button", { name: /^Audit / })
      .nth(row)
      .click();
    await p.keyboard.press("Escape");
  }
  console.log(
    "PASS symbols, ranges, playback, kill/reset, speech dispatch, payoff toggles, open and closed audit",
  );
  await tab("Backtest & proof");
  await p.getByText("Underwater drawdown · %").waitFor();
  await p.evaluate(() => scrollTo(0, 0));
  await p.waitForTimeout(250);
  await p.screenshot({ path: "../docs/proof.png" });
  for (const b of await p.locator(".legend button").all()) {
    await b.click();
    await b.click();
  }
  await tab("Execution desk");
  await click("Restart");
  await p.context().setOffline(true);
  await click("Step");
  await click("BTC");
  await tab("Backtest & proof");
  await tab("Execution desk");
  await p.context().setOffline(false);
  await p.route("**/replay_session.json", (r) =>
    r.fulfill({ json: { events: [] } }),
  );
  await p.reload();
  await btn("Retry").waitFor();
  await p.unroute("**/replay_session.json");
  await click("Retry");
  await btn("Play").waitFor();
  assert.deepEqual(errors, []);
  console.log(
    "PASS proof, restart, backend-free playback, offline after load, empty session and retry",
  );
} finally {
  await browser.close();
}
