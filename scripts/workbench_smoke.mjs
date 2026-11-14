// Browser acceptance for the local conversational workbench.
// BASE_URL defaults to the chat server. --mutate creates a small project without running an agent.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { chromium } from 'playwright';

const base = process.env.BASE_URL || 'http://127.0.0.1:58101';
const mutate = process.argv.includes('--mutate');
const runTurn = process.argv.includes('--run-turn');
if (runTurn && !mutate) throw new Error('--run-turn requires --mutate so the task stays in an isolated smoke project');
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base, { waitUntil: 'domcontentloaded' });
  await page.locator('#project-list').waitFor();
  await page.locator('#composer-input').waitFor();
  await page.locator('#mode-select').selectOption('plan');
  assert.equal(await page.locator('#mode-select').inputValue(), 'plan');
  if (mutate) {
    const name = `Browser smoke ${Date.now()}`;
    await page.locator('#new-project').click();
    await page.locator('#project-name').fill(name);
    await page.locator('#create-project').click();
    await page.locator('#current-project-name').filter({ hasText: name }).waitFor();
    await page.locator('#new-file').click();
    await page.locator('#file-path').fill('src/hello.py');
    await page.locator('#create-file').click();
    await page.locator('#file-editor').fill('print("hello")\n');
    await page.locator('#save-file').click();
    await page.locator('#file-tree').getByRole('button', { name: 'src/hello.py' }).waitFor();
    assert.match(await page.locator('#file-editor').inputValue(), /hello/);
    await page.reload();
    await page.locator('#file-tree').getByRole('button', { name: 'src/hello.py' }).click();
    assert.match(await page.locator('#file-editor').inputValue(), /hello/);
    await page.locator('#test-command').fill('python -m unittest');
    await page.locator('#save-settings').click();
    await page.locator('.workspace-tabs [data-tab="history"]').click();
    await page.locator('#revision-list').getByText('修订 3').waitFor();
    page.once('dialog', dialog => dialog.accept());
    await page.locator('#revision-list .revision-item').filter({ hasText: '修订 1' }).getByRole('button', { name: '恢复' }).click();
    await page.locator('.workspace-tabs [data-tab="files"]').click();
    assert.equal(await page.locator('#file-editor').inputValue(), '');
    await page.locator('#new-session').click();
    await page.locator('#session-title').fill('第二段对话');
    await page.locator('#create-session').click();
    await page.locator('#current-session-name').filter({ hasText: '第二段对话' }).waitFor();
    await page.reload();
    await page.locator('#current-session-name').filter({ hasText: '第二段对话' }).waitFor();
    const download = page.waitForEvent('download');
    await page.locator('#export-project').click();
    assert.match((await download).suggestedFilename(), /\.zip$/);
    if (runTurn) {
      await page.locator('#composer-input').fill('请列出项目中的文件并用一句话解释用途。不要修改文件。');
      await page.locator('#mode-select').selectOption('plan');
      await page.locator('#composer-input').press('Control+Enter');
      await page.locator('#task-panel:not([hidden])').waitFor();
      await page.waitForFunction(() => ['已完成', '执行失败', '已取消'].some(value => document.querySelector('#task-status')?.textContent === value), null, { timeout: 240000 });
      await page.locator('.message.assistant').last().waitFor();
      assert.ok(await page.locator('#trace .trace-entry').count() > 0);
      await page.locator('#trace-toggle').click();
      assert.equal(await page.locator('#trace').isVisible(), true);
    }
    const archive = execFileSync('python3', ['-c', 'import io,sys,zipfile; b=io.BytesIO(); z=zipfile.ZipFile(b,"w"); z.writestr("src/imported.py","print(42)\\n"); z.writestr(".env","SECRET=skip\\n"); z.close(); sys.stdout.buffer.write(b.getvalue())']);
    await page.locator('#import-project').click();
    await page.locator('#import-name').fill(`Imported smoke ${Date.now()}`);
    await page.locator('#import-zip').setInputFiles({ name: 'sample.zip', mimeType: 'application/zip', buffer: archive });
    await page.locator('#import-submit').click();
    await page.locator('#file-tree').getByRole('button', { name: 'src/imported.py' }).waitFor();
    assert.equal(await page.locator('#file-tree').getByRole('button', { name: '.env' }).count(), 0);
  }
  assert.deepEqual(errors, []);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  console.log(`Workbench browser smoke passed (${mutate ? 'project and file mutation' : 'read-only'}).`);
} finally {
  await browser.close();
}
