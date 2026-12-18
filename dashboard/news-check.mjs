import {chromium} from "playwright";
import assert from "node:assert/strict";
const browser=await chromium.launch({channel:"chrome"});
try {
 for(const viewport of [{width:1440,height:1080},{width:390,height:844}]){
  const page=await browser.newPage({viewport});
  const errors=[];page.on("pageerror",e=>errors.push(e.message));
  await page.goto("http://127.0.0.1:8801");
  await page.getByRole("tab",{name:"News research"}).click();
  await page.getByRole("heading",{name:"News signal research"}).waitFor();
  await page.getByText("0.462", {exact:false}).count();
  assert(await page.getByText("497 scored sessions",{exact:false}).isVisible());
  assert.equal(await page.locator("table").count()>=3,true);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  assert.deepEqual(errors,[]);
  if(viewport.width===1440)await page.screenshot({path:"../docs/news-research.png",fullPage:true});
  await page.getByRole("tab",{name:"Execution desk"}).click();
  await page.getByRole("tab",{name:"Backtest & proof"}).click();
  await page.close();
  console.log("PASS news research, original tabs, tables and width",viewport.width);
 }
} finally {await browser.close()}
