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
    await page.waitForFunction(() => document.querySelector('#file-editor').value === '');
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
      await page.locator('#composer-input').fill('请先使用工具列出项目文件，再读取其中一个文件，并用一句话解释它的用途。不要修改文件。');
      await page.locator('#mode-select').selectOption('plan');
      await page.locator('#composer-input').press('Control+Enter');
      await page.locator('#task-panel:not([hidden])').waitFor();
      await page.waitForFunction(() => ['已完成', '执行失败', '已取消'].some(value => document.querySelector('#task-status')?.textContent === value), null, { timeout: 240000 });
      assert.equal(await page.locator('#task-status').textContent(), '已完成');
      await page.locator('.message.assistant').last().waitFor();
      assert.ok(await page.locator('#trace .trace-entry').count() > 0);
      assert.ok(await page.locator('#trace .trace-kind').filter({ hasText: 'tool.started' }).count() > 0);
      await page.locator('#trace-toggle').click();
      assert.equal(await page.locator('#trace').isVisible(), true);
    }
    const archive = execFileSync('python3', ['-c', 'import io,sys,zipfile; b=io.BytesIO(); z=zipfile.ZipFile(b,"w"); z.writestr("src/imported.py","print(42)\\n"); z.writestr(".env","SECRET=skip\\n"); z.close(); sys.stdout.buffer.write(b.getvalue())']);
    const importName = `Imported smoke ${Date.now()}`;
    await page.locator('#import-project').click();
    await page.locator('#import-name').fill(importName);
    await page.locator('#import-zip').setInputFiles({ name: 'sample.zip', mimeType: 'application/zip', buffer: archive });
    await page.locator('#import-submit').click();
    await page.locator('#file-tree').getByRole('button', { name: 'src/imported.py' }).waitFor();
    assert.equal(await page.locator('#file-tree').getByRole('button', { name: '.env' }).count(), 0);

    // An unsaved editor must survive cancelled navigation and file creation.
    const otherName = `Other smoke ${Date.now()}`;
    await page.locator('#new-project').click();
    await page.locator('#project-name').fill(otherName);
    await page.locator('#create-project').click();
    await page.locator('#current-project-name').filter({ hasText: otherName }).waitFor();
    await page.locator('#project-list .nav-item').filter({ hasText: importName }).click();
    await page.locator('#file-tree').getByRole('button', { name: 'src/imported.py' }).click();
    await page.locator('#file-editor').fill('draft in project A');
    await page.locator('#file-tree').getByRole('button', { name: 'src/imported.py' }).click();
    assert.equal(await page.locator('#file-editor').inputValue(), 'draft in project A');
    page.once('dialog', dialog => dialog.dismiss());
    await page.locator('#project-list .nav-item').filter({ hasText: otherName }).click();
    await page.waitForTimeout(200);
    assert.equal(await page.locator('#current-project-name').textContent(), importName);
    assert.equal(await page.locator('#file-editor').inputValue(), 'draft in project A');
    await page.locator('#new-file').click();
    await page.locator('#file-path').fill('new.py');
    page.once('dialog', dialog => dialog.dismiss());
    await page.locator('#create-file').click();
    assert.equal(await page.locator('#file-editor').inputValue(), 'draft in project A');
    assert.equal(await page.locator('#file-tree').getByRole('button', { name: 'new.py' }).count(), 0);
    assert.equal(await page.evaluate(() => {
      const event = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    }), true);
    await page.locator('#file-dialog').evaluate(dialog => dialog.close());

    // A late mutation response from A must not rewrite B's visible project/session.
    await page.locator('#file-editor').fill('saved in project A');
    const allProjects = await (await page.request.get(`${base}/api/projects`)).json();
    const projectA = allProjects.find(project => project.name === importName);
    let releaseSave;
    const gate = new Promise(resolve => { releaseSave = resolve; });
    let sawSave;
    const saveStarted = new Promise(resolve => { sawSave = resolve; });
    await page.route(`**/api/projects/${projectA.id}/files`, async route => {
      if (route.request().method() !== 'PUT') return route.continue();
      const response = await route.fetch();
      sawSave();
      await gate;
      await route.fulfill({ response });
    });
    await page.locator('#save-file').click();
    await saveStarted;
    page.once('dialog', dialog => dialog.accept());
    await page.locator('#project-list .nav-item').filter({ hasText: otherName }).click();
    await page.locator('#current-project-name').filter({ hasText: otherName }).waitFor();
    // Project chrome renders before its session request finishes. Wait for the
    // selected session, not the temporary "开始工作" loading placeholder.
    await page.locator('#current-session-name').filter({ hasText: '新对话' }).waitFor();
    const visibleSession = await page.locator('#current-session-name').textContent();
    releaseSave();
    await page.waitForTimeout(100);
    assert.equal(await page.locator('#current-project-name').textContent(), otherName);
    assert.equal(await page.locator('#current-session-name').textContent(), visibleSession);

    // Inspecting a historical turn must leave the running task in control.
    const projectB = allProjects.find(project => project.name === otherName);
    const sessionsB = await (await page.request.get(`${base}/api/projects/${projectB.id}/sessions`)).json();
    const sessionB = await (await page.request.get(`${base}/api/sessions/${sessionsB[0].id}`)).json();
    const oldId = '00000000-0000-4000-8000-000000000001';
    const runningId = '00000000-0000-4000-8000-000000000002';
    const runningTask = { id: runningId, session_id: sessionB.id, status: 'running', mode: 'plan', prompt: 'active task', result: null };
    const oldTask = { id: oldId, session_id: sessionB.id, status: 'succeeded', mode: 'plan', prompt: 'old task', result: { changes: [], verification: { status: 'not_run' } } };
    const fakeSession = { ...sessionB, active_task: runningTask, messages: [
      { id: 1, task_id: oldId, role: 'user', content: 'Earlier request', created_at: Date.now() / 1000 },
      { id: 2, task_id: oldId, role: 'assistant', content: 'Earlier answer', created_at: Date.now() / 1000 },
    ] };
    await page.route(`**/api/sessions/${sessionB.id}`, route => route.fulfill({ json: fakeSession }));
    await page.route(`**/api/tasks/${runningId}`, route => route.fulfill({ json: runningTask }));
    await page.route(`**/api/tasks/${oldId}`, route => route.fulfill({ json: oldTask }));
    await page.route(`**/api/tasks/${runningId}/events?*`, route => route.fulfill({ json: [] }));
    await page.reload();
    await page.locator('#task-status').filter({ hasText: '执行中' }).waitFor();
    await page.locator('.message.assistant .message-task').click();
    assert.equal(await page.locator('#task-status').textContent(), '执行中');
    assert.equal(await page.locator('#stop-task').isVisible(), true);
    assert.equal(await page.locator('#composer-input').isDisabled(), true);
  }
  assert.deepEqual(errors, []);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  console.log(`Workbench browser smoke passed (${mutate ? 'project and file mutation' : 'read-only'}).`);
} finally {
  await browser.close();
}
