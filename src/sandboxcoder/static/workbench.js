/* SandboxCoder's local, text-only workbench. Every server value enters the DOM as text. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const TERMINAL = new Set(['succeeded', 'failed', 'cancelled']);
  const STATUS = { idle: '空闲', queued: '排队中', preparing: '准备容器', running: '执行中', verifying: '验证中', succeeded: '已完成', failed: '执行失败', cancelled: '已取消' };
  const state = { projects: [], project: null, sessions: [], session: null, task: null, selectedFile: null, savedContent: '', editorRevision: 0, revisions: [], events: [], cursor: 0, stream: null, pollTimer: null, loadToken: 0, taskToken: 0, noticeTimer: null };

  function el(tag, className, content) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (content !== undefined) node.textContent = String(content);
    return node;
  }
  function showNotice(message, success = false) {
    const node = $('notice');
    node.textContent = String(message);
    node.classList.toggle('success', success);
    node.hidden = false;
    clearTimeout(state.noticeTimer);
    state.noticeTimer = setTimeout(() => { node.hidden = true; }, 8000);
  }
  function errorMessage(error) {
    return error instanceof Error ? error.message : String(error);
  }
  async function request(path, options = {}) {
    const response = await fetch(path, options);
    const type = response.headers.get('content-type') || '';
    const result = type.includes('application/json') ? await response.json() : await response.text();
    if (!response.ok) {
      const detail = result && typeof result === 'object' ? result.detail : result;
      throw new Error(typeof detail === 'string' ? detail : `HTTP ${response.status}`);
    }
    return result;
  }
  function json(path, method, value) {
    return request(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value) });
  }
  function date(seconds) { return new Date(seconds * 1000).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }); }
  function active() { return state.task && !TERMINAL.has(state.task.status); }
  function dirtyEditor() { return !!state.selectedFile && $('file-editor').value !== state.savedContent; }
  function viewStamp() { return { projectId: state.project?.id, sessionId: state.session?.id, token: state.loadToken }; }
  function sameView(stamp) { return state.project?.id === stamp.projectId && state.session?.id === stamp.sessionId && state.loadToken === stamp.token; }
  function confirmDiscard(action) { return !dirtyEditor() || confirm(`当前文件有未保存的修改。放弃修改并${action}？`); }
  function draftKey() { return state.session ? `sandboxcoder:draft:${state.session.id}` : null; }
  function saveDraft() { const key = draftKey(); if (key) localStorage.setItem(key, $('composer-input').value); }
  function selectTab(tab) {
    for (const button of document.querySelectorAll('.workspace-tabs .tab')) {
      const chosen = button.dataset.tab === tab;
      button.classList.toggle('active', chosen);
      button.setAttribute('aria-selected', chosen ? 'true' : 'false');
      $(`tab-${button.dataset.tab}`).hidden = !chosen;
    }
  }
  function renderProjects() {
    $('project-count').textContent = state.projects.length;
    const list = $('project-list'); list.replaceChildren();
    if (!state.projects.length) { list.append(el('div', 'aside-empty', '还没有项目')); return; }
    for (const project of state.projects) {
      const button = el('button', `nav-item${state.project?.id === project.id ? ' active' : ''}`);
      button.type = 'button';
      button.append(el('span', 'nav-icon', '▣'), el('span', 'nav-text', project.name), el('span', 'nav-meta', `${project.file_count} 文件`));
      button.title = project.name;
      button.addEventListener('click', () => selectProject(project.id).catch(report));
      list.append(button);
    }
  }
  function renderSessions() {
    const list = $('session-list'); list.replaceChildren();
    if (!state.project) return;
    if (!state.sessions.length) { list.append(el('div', 'aside-empty', '还没有对话')); return; }
    for (const session of state.sessions) {
      const button = el('button', `nav-item${state.session?.id === session.id ? ' active' : ''}`);
      button.type = 'button';
      button.append(el('span', 'nav-icon', '◌'), el('span', 'nav-text', session.title));
      button.title = session.title;
      button.addEventListener('click', () => selectSession(session.id).catch(report));
      list.append(button);
    }
  }
  function renderChrome() {
    $('current-project-name').textContent = state.project?.name || '选择或新建项目';
    $('current-session-name').textContent = state.session?.title || '开始工作';
    $('revision-badge').textContent = `rev ${state.project?.revision ?? 0}`;
    $('export-project').disabled = !state.project;
    $('new-session').disabled = !state.project;
    $('new-file').disabled = !state.project || !!active();
    $('refresh-history').disabled = !state.project;
    $('test-command').disabled = !state.project || !!active();
    if (document.activeElement !== $('test-command')) $('test-command').value = state.project?.test_command || '';
    $('save-settings').disabled = !state.project || !!active();
    $('composer-input').disabled = !state.session || !!active();
    $('send-message').disabled = !state.session || !!active();
    $('file-editor').disabled = !state.selectedFile || !!active();
    $('delete-file').disabled = !state.selectedFile || !!active();
    $('save-file').disabled = !state.selectedFile || !!active() || $('file-editor').value === state.savedContent;
    $('stop-task').hidden = !active();
    $('retry-task').hidden = !state.task || !TERMINAL.has(state.task.status);
    const status = state.task?.status || 'idle';
    $('task-status').textContent = STATUS[status] || status;
    $('task-status').className = `status-pill ${status}`;
  }
  async function loadProjects() { state.projects = await request('/api/projects'); renderProjects(); }
  async function selectProject(projectId, discardConfirmed = false) {
    if (!projectId) return;
    if (!discardConfirmed && !confirmDiscard('切换项目')) return;
    saveDraft(); closeTask();
    const token = ++state.loadToken;
    const [project, sessions] = await Promise.all([request(`/api/projects/${projectId}`), request(`/api/projects/${projectId}/sessions`)]);
    if (token !== state.loadToken) return;
    state.project = project; state.sessions = sessions; state.session = null; state.selectedFile = null; state.task = null;
    localStorage.setItem('sandboxcoder:project', projectId);
    renderProjects(); renderChrome(); renderFiles(); renderSessions(); renderTranscript([]); renderTask();
    await loadRevisions();
    if (token !== state.loadToken) return;
    if (!sessions.length) {
      const created = await json(`/api/projects/${projectId}/sessions`, 'POST', { title: '新对话' });
      if (token !== state.loadToken) return;
      state.sessions = [created];
    }
    const saved = localStorage.getItem(`sandboxcoder:session:${projectId}`);
    const selected = state.sessions.find(item => item.id === saved) || state.sessions[0];
    renderSessions();
    if (selected) await selectSession(selected.id);
  }
  async function selectSession(sessionId) {
    saveDraft(); closeTask();
    const token = ++state.loadToken;
    const session = await request(`/api/sessions/${sessionId}`);
    if (token !== state.loadToken || session.project_id !== state.project?.id) return;
    state.session = session;
    localStorage.setItem(`sandboxcoder:session:${state.project.id}`, sessionId);
    $('composer-input').value = localStorage.getItem(draftKey()) || '';
    renderSessions(); renderChrome(); renderTranscript(session.messages || []);
    if (session.active_task) {
      await inspectTask(session.active_task.id, true);
    } else {
      const last = [...(session.messages || [])].reverse().find(message => message.role === 'assistant' && message.task_id);
      if (last) await inspectTask(last.task_id);
      else { state.task = null; renderTask(); renderChrome(); }
    }
  }
  function renderTranscript(messages) {
    const view = $('transcript'); view.replaceChildren();
    if (!messages.length) {
      const welcome = el('div', 'welcome');
      welcome.append(el('div', 'welcome-icon', '✳'), el('p', 'eyebrow', 'YOUR LOCAL CODING SPACE'), el('h1', '', '让想法在隔离工作区里落地。'), el('p', '', '描述你要实现、修改或理解的代码。每次对话都会接着当前文件和历史继续。'));
      const steps = el('div', 'welcome-steps');
      for (const step of ['01 · 描述任务', '02 · 查看执行', '03 · 检查改动']) steps.append(el('span', '', step));
      welcome.append(steps); view.append(welcome); return;
    }
    for (const message of messages) {
      const article = el('article', `message ${message.role}`);
      article.append(el('div', 'message-avatar', message.role === 'user' ? '你' : '✳'));
      const body = el('div', 'message-body');
      const head = el('div', 'message-head', message.role === 'user' ? '你' : 'SandboxCoder');
      head.append(el('span', 'message-time', date(message.created_at)));
      body.append(head, el('div', 'message-content', message.content));
      if (message.role === 'assistant' && message.task_id) {
        const inspect = el('button', 'message-task', '查看这次执行 ↗');
        inspect.addEventListener('click', () => inspectTask(message.task_id).catch(report));
        body.append(inspect);
      }
      article.append(body); view.append(article);
    }
    view.scrollTop = view.scrollHeight;
  }
  function renderFiles(preserveDirty = false) {
    const list = $('file-tree'); list.replaceChildren();
    const files = state.project?.files || {};
    const paths = Object.keys(files).sort((a, b) => a.localeCompare(b));
    $('file-count').textContent = `${paths.length} 个文件`;
    if (!paths.length) list.append(el('div', 'aside-empty', '暂无文件。可以让代理创建，也可以手动添加。'));
    for (const path of paths) {
      const button = el('button', `file-entry${state.selectedFile === path ? ' active' : ''}`, path);
      button.type = 'button'; button.title = path;
      button.addEventListener('click', () => selectFile(path));
      list.append(button);
    }
    const selected = state.selectedFile && Object.hasOwn(files, state.selectedFile) ? state.selectedFile : null;
    state.selectedFile = selected;
    $('editor-panel').hidden = !selected;
    $('file-empty').hidden = !!selected;
    if (selected) {
      $('editor-path').textContent = selected;
      const keepDraft = preserveDirty && dirtyEditor();
      if (!keepDraft) {
        state.savedContent = files[selected];
        state.editorRevision = state.project.revision;
        $('file-editor').value = files[selected];
      }
      $('file-editor').disabled = !!active();
      $('delete-file').disabled = !!active();
      $('save-file').disabled = !keepDraft || !!active();
      $('editor-dirty').hidden = !keepDraft;
    }
  }
  function selectFile(path) {
    if (state.selectedFile === path) { selectTab('files'); return; }
    if (!confirmDiscard('切换文件')) return;
    state.selectedFile = path; renderFiles(); selectTab('files');
  }
  function renderRevisions() {
    const list = $('revision-list'); list.replaceChildren();
    if (!state.revisions.length) { list.append(el('div', 'aside-empty', '暂无修订。')); return; }
    for (const revision of state.revisions) {
      const item = el('div', 'revision-item'); const left = el('div');
      left.append(el('strong', '', `修订 ${revision.revision}${revision.revision === state.project?.revision ? ' · 当前' : ''}`), el('small', '', `${date(revision.created_at)} · ${revision.file_count} 个文件`));
      item.append(left);
      if (revision.revision !== state.project?.revision) {
        const restore = el('button', 'quiet small', '恢复');
        restore.disabled = !!active();
        restore.addEventListener('click', () => restoreRevision(revision.revision).catch(report));
        item.append(restore);
      }
      list.append(item);
    }
  }
  async function loadRevisions() {
    if (!state.project) return;
    const projectId = state.project.id;
    const token = state.loadToken;
    const revisions = await request(`/api/projects/${projectId}/revisions`);
    if (state.project?.id === projectId && token === state.loadToken) { state.revisions = revisions; renderRevisions(); }
  }
  async function refreshProject() {
    if (!state.project) return;
    const projectId = state.project.id;
    const token = state.loadToken;
    const project = await request(`/api/projects/${projectId}`);
    if (state.project?.id !== projectId || token !== state.loadToken) return;
    state.project = project;
    renderChrome(); renderFiles(true); await loadRevisions(); await loadProjects();
  }
  function eventLabel(event) {
    const payload = event.payload || {};
    if (event.kind === 'status') return STATUS[payload.status] || payload.status || '状态更新';
    if (event.kind === 'assistant.progress') return payload.text || '代理正在处理';
    if (event.kind === 'assistant.delta') return payload.text || '正在生成回复';
    if (event.kind === 'tool.started') return `运行 ${payload.tool || '工具'}`;
    if (event.kind === 'tool.finished') return `${payload.tool || '工具'} 完成`;
    if (event.kind === 'tool.output') return `${payload.tool || '工具'} 输出`;
    if (event.kind === 'cancel_requested') return '正在停止任务';
    return event.kind;
  }
  function renderEvents() {
    const trace = $('trace'); trace.replaceChildren();
    for (const event of state.events) {
      const detail = el('details', 'trace-entry');
      const summary = el('summary');
      summary.append(el('span', 'trace-kind', event.kind), el('span', '', eventLabel(event)));
      detail.append(summary, el('pre', '', JSON.stringify(event.payload || {}, null, 2)));
      trace.append(detail);
    }
    const latest = [...state.events].reverse().find(event => event.kind !== 'tool.output');
    $('task-progress').textContent = latest ? eventLabel(latest) : '';
  }
  function renderChanges(result) {
    const changes = Array.isArray(result?.changes) ? result.changes : [];
    const list = $('change-list'); list.replaceChildren();
    const verification = result?.verification;
    let summary = changes.length ? `${changes.length} 个文件有改动` : '没有文件改动';
    if (verification) {
      const outcomes = { passed: '验证通过', failed: '验证失败', not_configured: '未配置验证命令', not_run: '未执行验证' };
      summary += ` · ${outcomes[verification.status] || verification.status || '验证状态未知'}`;
    }
    $('change-summary').textContent = summary;
    for (const change of changes) {
      const row = el('div', 'change-item');
      row.append(el('span', 'change-status', change.status || '修改'), el('span', 'path', change.path || '未知文件'));
      const stat = el('span', 'change-stat');
      stat.append(el('span', '', `+${change.additions ?? 0} `), el('span', 'minus', `−${change.deletions ?? 0}`));
      row.append(stat); list.append(row);
    }
    if (verification?.output) list.append(el('pre', 'diff-preview', verification.output));
  }
  async function loadDiff(taskId) {
    const preview = $('diff-preview'); preview.hidden = true; preview.textContent = '';
    try {
      const text = await request(`/api/tasks/${taskId}/artifacts/patch.diff`);
      if (state.task?.id === taskId && text) { preview.textContent = text; preview.hidden = false; }
    } catch { /* A plan or failed run may have no patch. */ }
  }
  function renderTask() {
    const task = state.task;
    $('task-panel').hidden = !task;
    if (!task) { renderChrome(); renderChanges(null); return; }
    $('task-panel-title').textContent = `${task.mode === 'plan' ? '规划' : '代码'}任务 · ${STATUS[task.status] || task.status}`;
    $('task-outcome').hidden = !TERMINAL.has(task.status);
    if (TERMINAL.has(task.status)) {
      const verification = task.result?.verification;
      const status = verification ? ({ passed: '验证通过', failed: '验证失败', not_configured: '未配置验证命令', not_run: '未执行验证' }[verification.status] || verification.status) : '未执行验证';
      $('task-outcome').textContent = `${task.status === 'succeeded' ? '任务已完成' : STATUS[task.status] || task.status} · ${status}${task.error ? ` · ${task.error}` : ''}`;
    }
    $('download-patch').hidden = !task.result?.changes?.length;
    $('download-patch').href = `/api/tasks/${task.id}/artifacts/patch.diff`;
    renderEvents(); renderChanges(task.result); renderChrome();
  }
  function closeTask(preserveEvents = false) {
    ++state.taskToken;
    if (state.stream) { state.stream.close(); state.stream = null; }
    if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
    if (!preserveEvents) { state.events = []; state.cursor = 0; }
  }
  async function inspectTask(taskId, allowProjectTask = false) {
    if (active() && state.task.id !== taskId) { showNotice('当前任务仍在执行，请结束后查看历史任务。'); return; }
    closeTask();
    const token = state.taskToken;
    const task = await request(`/api/tasks/${taskId}`);
    if (token !== state.taskToken || (!allowProjectTask && task.session_id !== state.session?.id)) return;
    state.task = task; renderTask();
    await fetchEvents(taskId, token);
    if (TERMINAL.has(task.status)) await loadDiff(taskId);
    else if (!TERMINAL.has(state.task?.status)) beginWatch(taskId, token);
  }
  async function fetchEvents(taskId, token) {
    const events = await request(`/api/tasks/${taskId}/events?after=${state.cursor}`);
    if (token !== state.taskToken || state.task?.id !== taskId) return;
    for (const event of events) addEvent(event);
  }
  function addEvent(event) {
    if (!event || !Number.isInteger(event.id) || event.id <= state.cursor) return;
    state.cursor = event.id;
    state.events.push(event);
    if (state.events.length > 500) state.events.shift();
    renderEvents();
    if (event.kind === 'status' && TERMINAL.has(event.payload?.status)) refreshTask().catch(report);
  }
  function beginWatch(taskId, token) {
    if (typeof EventSource !== 'undefined') {
      try {
        const stream = new EventSource(`/api/tasks/${taskId}/stream?after=${state.cursor}`);
        state.stream = stream;
        stream.onmessage = message => {
          if (token !== state.taskToken) return;
          try { addEvent(JSON.parse(message.data)); } catch { /* Ignore malformed record, polling will recover. */ }
        };
        stream.onerror = () => { stream.close(); if (state.stream === stream) state.stream = null; };
      } catch { /* Polling remains available. */ }
    }
    state.pollTimer = setInterval(() => {
      if (token !== state.taskToken) return;
      refreshTask().catch(report);
      if (!state.stream) fetchEvents(taskId, token).catch(report);
    }, 2000);
  }
  async function refreshTask() {
    const old = state.task;
    if (!old) return;
    const task = await request(`/api/tasks/${old.id}`);
    if (state.task?.id !== old.id) return;
    const finishedNow = !TERMINAL.has(old.status) && TERMINAL.has(task.status);
    state.task = task; renderTask();
    if (finishedNow) {
      closeTask(true);
      state.task = task;
      renderTask();
      const stamp = viewStamp();
      const sessionId = state.session?.id;
      const [session] = await Promise.all([request(`/api/sessions/${sessionId}`), refreshProject()]);
      if (sameView(stamp)) { state.session = session; renderTranscript(session.messages || []); renderSessions(); renderChrome(); await loadDiff(task.id); }
    }
  }
  async function submit(content) {
    if (!state.session || active()) return;
    content = content.trim();
    if (!content) return;
    if (dirtyEditor() && !confirm('当前文件有未保存的修改，代理只会看到已保存的版本。仍要发送？')) return;
    const sessionId = state.session.id;
    const stamp = viewStamp();
    $('send-message').disabled = true;
    try {
      const task = await json(`/api/sessions/${sessionId}/messages`, 'POST', { content, mode: $('mode-select').value });
      if (!sameView(stamp)) return;
      $('composer-input').value = ''; saveDraft();
      const session = await request(`/api/sessions/${sessionId}`);
      if (!sameView(stamp)) return;
      state.session = session; renderTranscript(session.messages || []);
      await inspectTask(task.id);
      if (!sameView(stamp)) return;
      const sessions = await request(`/api/projects/${stamp.projectId}/sessions`);
      if (!sameView(stamp)) return;
      state.sessions = sessions;
      renderSessions();
    } finally { renderChrome(); }
  }
  async function saveFile() {
    if (!state.project || !state.selectedFile || active()) return;
    if (state.editorRevision !== state.project.revision && !confirm('项目修订已变化。覆盖当前版本中的这个文件？')) return;
    const stamp = viewStamp();
    const content = $('file-editor').value;
    const path = state.selectedFile;
    $('save-file').disabled = true;
    try {
      const project = await json(`/api/projects/${stamp.projectId}/files`, 'PUT', { path, content, expected_revision: state.project.revision });
      if (!sameView(stamp)) return;
      if (state.selectedFile !== path) { await refreshProject(); return; }
      state.project = project; state.savedContent = content; state.editorRevision = project.revision;
      renderChrome(); renderFiles(true); await loadRevisions(); await loadProjects();
      showNotice(`${path} 已保存 · 修订 ${project.revision}`, true);
    } finally { if (sameView(stamp)) renderChrome(); }
  }
  async function deleteFile() {
    if (!state.project || !state.selectedFile || active()) return;
    const path = state.selectedFile;
    if (!confirm(`删除 ${path}？${dirtyEditor() ? '未保存的修改会丢失。' : ''}此操作会创建新修订，可从历史恢复。`)) return;
    const stamp = viewStamp();
    const query = new URLSearchParams({ path, expected_revision: String(state.project.revision) });
    const project = await request(`/api/projects/${stamp.projectId}/files?${query}`, { method: 'DELETE' });
    if (!sameView(stamp)) return;
    state.project = project;
    state.selectedFile = null; renderChrome(); renderFiles(); await loadRevisions(); await loadProjects();
    showNotice(`${path} 已删除`, true);
  }
  async function restoreRevision(revision) {
    if (!state.project || active()) return;
    if (!confirm(`将项目恢复到修订 ${revision}？${dirtyEditor() ? '未保存的修改会丢失。' : ''}当前状态会保存在修订历史中。`)) return;
    const stamp = viewStamp();
    const project = await json(`/api/projects/${stamp.projectId}/restore`, 'POST', { revision, expected_revision: state.project.revision });
    if (!sameView(stamp)) return;
    state.project = project;
    renderChrome(); renderFiles(); await loadRevisions(); await loadProjects();
    showNotice(`已恢复修订 ${revision}，当前为修订 ${state.project.revision}`, true);
  }
  function report(error) {
    const message = errorMessage(error);
    showNotice(message.includes('conflict') || message.includes('busy') ? `${message}。请刷新项目后重试。` : message);
  }
  function wire() {
    window.addEventListener('beforeunload', event => {
      if (dirtyEditor()) { event.preventDefault(); event.returnValue = ''; }
    });
    $('new-project').addEventListener('click', () => $('project-dialog').showModal());
    $('import-project').addEventListener('click', () => $('import-dialog').showModal());
    $('new-session').addEventListener('click', () => $('session-dialog').showModal());
    $('new-file').addEventListener('click', () => $('file-dialog').showModal());
    for (const button of document.querySelectorAll('[data-close]')) button.addEventListener('click', () => button.closest('dialog').close());
    for (const button of document.querySelectorAll('.workspace-tabs .tab')) button.addEventListener('click', () => selectTab(button.dataset.tab));
    $('project-form').addEventListener('submit', async event => {
      event.preventDefault();
      if (!confirmDiscard('创建并切换到新项目')) return;
      try {
        const project = await json('/api/projects', 'POST', { name: $('project-name').value.trim(), files: {} });
        $('project-dialog').close(); $('project-form').reset(); await loadProjects(); await selectProject(project.id, true);
        showNotice('项目已创建。现在可以发送第一条消息。', true);
      } catch (error) { report(error); }
    });
    $('import-form').addEventListener('submit', async event => {
      event.preventDefault();
      if (!confirmDiscard('导入并切换到新项目')) return;
      try {
        const file = $('import-zip').files[0];
        if (!file || file.size > 4 * 1024 * 1024) throw new Error('请选择不超过 4 MiB 的 ZIP 文件');
        const query = new URLSearchParams({ name: $('import-name').value.trim() });
        const response = await request(`/api/projects/import?${query}`, { method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file });
        $('import-dialog').close(); $('import-form').reset(); await loadProjects(); await selectProject(response.project.id, true);
        showNotice(response.skipped?.length ? `已导入副本，跳过 ${response.skipped.length} 个不符合限制的文件。` : '已导入项目副本。', true);
      } catch (error) { report(error); }
    });
    $('session-form').addEventListener('submit', async event => {
      event.preventDefault();
      if (!state.project) return;
      const stamp = viewStamp();
      try {
        const session = await json(`/api/projects/${stamp.projectId}/sessions`, 'POST', { title: $('session-title').value.trim() });
        if (!sameView(stamp)) return;
        $('session-dialog').close(); $('session-form').reset(); $('session-title').value = '新对话';
        const sessions = await request(`/api/projects/${stamp.projectId}/sessions`);
        if (!sameView(stamp)) return;
        state.sessions = sessions;
        await selectSession(session.id);
      } catch (error) { report(error); }
    });
    $('file-form').addEventListener('submit', async event => {
      event.preventDefault();
      if (!state.project) return;
      const path = $('file-path').value.trim();
      if (Object.hasOwn(state.project.files, path)) { report(new Error('文件已存在')); return; }
      if (!confirmDiscard('创建文件')) return;
      const stamp = viewStamp();
      try {
        const project = await json(`/api/projects/${stamp.projectId}/files`, 'PUT', { path, content: '', expected_revision: state.project.revision });
        if (!sameView(stamp)) return;
        state.project = project;
        $('file-dialog').close(); $('file-form').reset(); state.selectedFile = path;
        renderChrome(); renderFiles(); selectTab('files'); await loadRevisions(); await loadProjects();
        $('file-editor').focus();
      } catch (error) { report(error); }
    });
    $('composer-input').addEventListener('input', saveDraft);
    $('composer-input').addEventListener('keydown', event => {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); submit($('composer-input').value).catch(report); }
    });
    $('send-message').addEventListener('click', () => submit($('composer-input').value).catch(report));
    $('stop-task').addEventListener('click', async () => {
      if (!active()) return;
      try { await request(`/api/tasks/${state.task.id}/cancel`, { method: 'POST' }); showNotice('已请求停止任务。', true); await refreshTask(); } catch (error) { report(error); }
    });
    $('retry-task').addEventListener('click', () => { if (state.task?.prompt) submit(state.task.prompt).catch(report); });
    $('trace-toggle').addEventListener('click', () => {
      const open = $('trace').hidden;
      $('trace').hidden = !open;
      $('trace-toggle').textContent = open ? '收起执行记录' : '展开执行记录';
      $('trace-toggle').setAttribute('aria-expanded', String(open));
    });
    $('file-editor').addEventListener('input', () => {
      const dirty = $('file-editor').value !== state.savedContent;
      $('editor-dirty').hidden = !dirty;
      $('save-file').disabled = !dirty || !!active();
    });
    $('save-file').addEventListener('click', () => saveFile().catch(report));
    $('delete-file').addEventListener('click', () => deleteFile().catch(report));
    $('save-settings').addEventListener('click', async () => {
      if (!state.project || active()) return;
      const stamp = viewStamp();
      try {
        const project = await json(`/api/projects/${stamp.projectId}`, 'PATCH', { expected_revision: state.project.revision, test_command: $('test-command').value });
        if (!sameView(stamp)) return;
        state.project = project;
        renderChrome(); await loadRevisions(); await loadProjects(); showNotice('验证命令已保存。', true);
      } catch (error) { report(error); }
    });
    $('refresh-history').addEventListener('click', () => loadRevisions().catch(report));
    $('export-project').addEventListener('click', () => {
      if (!state.project) return;
      const link = el('a'); link.href = `/api/projects/${state.project.id}/export.zip`; link.download = `${state.project.name}.zip`; link.click();
    });
  }
  async function boot() {
    wire(); renderChrome(); await loadProjects();
    const saved = localStorage.getItem('sandboxcoder:project');
    const selected = state.projects.find(item => item.id === saved) || state.projects[0];
    if (selected) await selectProject(selected.id);
  }
  boot().catch(report);
})();
