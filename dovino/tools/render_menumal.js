// Renders a Menumal menu in a headless browser and prints JSON:
//   {"categories": {"<category>": ["line", "line", ...]}}
// Menumal streams its data from Firestore, so there is no page or API to download:
// each category has to be opened like a visitor would.
// Usage: node tools/render_menumal.js https://menu.menumal.com/<venue>
const { chromium, devices } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ ...devices['iPhone 13'], userAgent: 'DovinoBot/0.1 (prototype; daily wine-list check)' });
  const p = await ctx.newPage();
  await p.goto(process.argv[2], { waitUntil: 'domcontentloaded', timeout: 60000 }).catch(() => {});
  await p.waitForTimeout(7000);
  const count = await p.evaluate(() => {
    window.__cats = [...document.querySelectorAll('li')].filter(li => /^categoria menu:/.test(li.innerText.trim()));
    return window.__cats.length;
  });
  const out = {};
  for (let i = 0; i < count; i++) {
    const name = await p.evaluate(i => {
      const li = window.__cats[i];
      li.scrollIntoView({ block: 'center', inline: 'center' });
      li.click();
      return li.innerText.trim().replace(/^categoria menu:/, '').trim();
    }, i);
    await p.waitForTimeout(900);
    const lines = await p.evaluate(i => {
      // the menu block that owns this category: climb until the block also holds items
      let el = window.__cats[i].parentElement;
      while (el && el.parentElement && el.innerText.split('\n').length < window.__cats[i].parentElement.innerText.split('\n').length + 3) el = el.parentElement;
      return el.innerText.split('\n').map(s => s.trim()).filter(Boolean);
    }, i);
    out[name] = lines.filter(l => !/^categoria menu:/.test(l) && !/menumal|Privacy and Cookie|Terms and Conditions|Lista allergeni/.test(l));
  }
  console.log(JSON.stringify({ categories: out }));
  await b.close();
})();
