// Browser check of the truncated-output label on decision cards (issue #9 item 3).
// Runs against an isolated gateway started by tests/test_outputs_truncation_ui.py;
// needs node with playwright resolvable (set NODE_PATH to a node_modules that has it).
// Reads GW_UI_URL, GW_UI_TOKEN, GW_UI_META ({decisions:[{job, decision, outputs}]}),
// GW_UI_SHOTS (optional folder for screenshots) and prints one JSON line.
const { chromium } = require('playwright');
const BASE = process.env.GW_UI_URL, TOKEN = process.env.GW_UI_TOKEN;
const META = JSON.parse(process.env.GW_UI_META || '{}');
const SHOTS = process.env.GW_UI_SHOTS || '';
const ROW = '.body[style*="border-left:3px solid var(--line)"]';

function read(page, decision) {
  return page.evaluate(([decision, ROW]) => {
    const cards = [...document.querySelectorAll(`[id="dec-card-${decision}"]`)];
    const card = cards.find((c) => c.offsetParent !== null) || cards[0];
    if (!card) return { card: false };
    const more = card.querySelector('.output-more');
    return { card: true, open: card.classList.contains('open'),
      rows: card.querySelectorAll(ROW).length,
      label: more ? more.querySelector('span').textContent.trim() : null,
      button: more ? more.querySelector('button').textContent.trim() : null,
      overflows: card.scrollWidth > card.clientWidth + 1 };
  }, [decision, ROW]);
}
async function bringIntoView(page, selector) {
  // The inbox re-renders on its periodic refresh; a handle can go stale in between.
  for (let attempt = 0; attempt < 4; attempt++) {
    try {
      await page.locator(selector).first().scrollIntoViewIfNeeded({ timeout: 3000 });
      return true;
    } catch (e) { /* stale handle: wait for the refresh to finish and retry */ }
    await page.waitForTimeout(1200);
  }
  return false;
}
async function openCard(page, decision) {
  if (!(await read(page, decision)).open) {
    await page.evaluate((d) => toggleDecision(d), decision);
    await page.waitForTimeout(500);
  }
  await bringIntoView(page, `#dec-card-${decision}`);
  await page.waitForTimeout(300);
}
async function clickMore(page, decision) {
  for (let attempt = 0; attempt < 4; attempt++) {
    try {
      await page.locator(`#dec-card-${decision} .output-more button`).first().click({ timeout: 3000 });
      return true;
    } catch (e) { /* stale handle */ }
    await page.waitForTimeout(1200);
  }
  throw new Error('could not click the output toggle for decision ' + decision);
}
async function shot(page, name) {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

(async () => {
  const out = { decisions: {}, errors: [], csp: [] };
  const browser = await chromium.launch();
  try {
    for (const [device, viewport] of [['desktop', { width: 1280, height: 900 }], ['phone', { width: 390, height: 844 }]]) {
      const ctx = await browser.newContext({ viewport });
      await ctx.addInitScript((tk) => {
        try { localStorage.setItem('gw_token', tk); } catch (e) { /* ignore */ }
        document.addEventListener('securitypolicyviolation', (e) => {
          (window.__v = window.__v || []).push((e.violatedDirective || '') + ' ' + (e.blockedURI || '').slice(0, 80));
        });
      }, TOKEN);
      const page = await ctx.newPage();
      page.on('pageerror', (e) => out.errors.push(device + ': ' + String(e).slice(0, 200)));
      await page.goto(BASE + '/', { waitUntil: 'load', timeout: 40000 });
      await page.waitForTimeout(3500);
      out.csp.push(...(await page.evaluate(() => window.__v || [])).map((v) => device + ': ' + v));
      for (const d of META.decisions || []) {
        const key = `${device}:${d.outputs}`;
        await openCard(page, d.decision);
        const closed = await read(page, d.decision);
        await shot(page, `${device}-${d.outputs}-closed`);
        let opened = null, reclosed = null, kept = null;
        if (closed.button) {
          await clickMore(page, d.decision);
          await page.waitForTimeout(600);
          opened = await read(page, d.decision);
          await bringIntoView(page, `#dec-card-${d.decision} .output-more`);
          await shot(page, `${device}-${d.outputs}-open`);
          await page.evaluate(() => render());          // the periodic refresh re-renders the inbox
          await page.waitForTimeout(600);
          kept = (await read(page, d.decision)).rows;
          await clickMore(page, d.decision);
          await page.waitForTimeout(600);
          reclosed = await read(page, d.decision);
        }
        out.decisions[key] = { closed, opened, reclosed, keptAfterRender: kept };
      }
      out[device + 'PageOverflows'] = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
      await ctx.close();
    }
  } catch (e) {
    out.fatal = String(e && e.stack || e).slice(0, 600);
  } finally {
    await browser.close();
  }
  process.stdout.write(JSON.stringify(out) + '\n');
  process.exit(out.fatal ? 2 : 0);
})();
