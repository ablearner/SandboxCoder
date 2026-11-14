// Requires `npm install --no-save playwright` and `npx playwright install chromium`.
// Default is read-only. --run-case submits a real task and consumes model credits.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(process.env.SANDBOXCODER_URL || 'http://127.0.0.1:58100/benchmarks');
    await page.waitForFunction(() => document.querySelectorAll('#cases option').length === 10);
    const submitted = process.argv.includes('--run-case');
    if (submitted) {
      await page.locator('#cases').selectOption('retry');
      await page.locator('#submit').click();
    } else {
      await page.locator('#tasks button').filter({ hasText: 'succeeded' }).first().click();
    }
    await page.waitForFunction(() => document.querySelector('#detail').textContent.includes('succeeded'), null, { timeout: 210000 });
    await page.locator('#events li').first().waitFor();
    assert.equal(await page.locator('#cancel').isDisabled(), true);
    assert.equal(await page.locator('#retry').isEnabled(), true);
    for (const id of ['patch', 'result', 'trajectory', 'verification']) {
      assert.equal(await page.locator('#' + id).isVisible(), true);
      const url = new URL(await page.locator('#' + id).getAttribute('href'), page.url()).href;
      const response = await page.request.get(url);
      assert.equal(response.status(), 200);
    }
    fs.mkdirSync('.data/acceptance', { recursive: true });
    await page.screenshot({ path: '.data/acceptance/browser.png', fullPage: true });
    assert.deepEqual(errors, []);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    fs.writeFileSync(`.data/acceptance/browser${submitted ? '-live' : ''}.json`, JSON.stringify({
      passed: true, cases: 10, selected: await page.locator('#detail').textContent(),
      artifacts: 4, submitted_real_task: submitted, page_errors: errors, utc_time: new Date().toISOString()
    }, null, 2) + '\n');
    console.log('Browser smoke passed: catalog, task details, events, controls, 4 artifact downloads.');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
