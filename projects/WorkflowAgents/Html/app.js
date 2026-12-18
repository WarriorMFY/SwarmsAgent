/* Prompt Atelier frontend */
'use strict';

const state = { prompts: [], models: [], members: [], workflow: [], runs: [] };
let currentView = 'models';
let selectedNodeId = null;
let nodePageId = null;
let activeModal = null;
let detailRunId = null;
let lastViewKey = '';
let runsReqSeq = 0;
let renderScheduled = false;
let liveUpdateScheduled = false;
const revealedKeys = new Set();
let availableTools = [];
const run = {
  state: 'idle', // idle | awaiting_input | running | done | error
  runId: null,
  live: null, // 当前运行的本地实时记录（与服务端 runs 合并展示）
  activeNodeId: null,
  nodeStatus: {},
  toolEvents: {},
  order: [],
  doneCount: 0,
  total: 0,
  result: null,
};

const USER_INPUT = 'UserInput';
const SHOW_USER = 'ShowUser';

const VIEW_META = {
  models: {
    eyebrow: '01 / MODEL CONFIG',
    title: '模型配置',
    desc: '接入模型与厂商 API 密钥，作为成员推理的底层能力。',
  },
  members: {
    eyebrow: '02 / MEMBER MANAGEMENT',
    title: '成员管理',
    desc: '维护成员角色，为每个角色绑定提示词与模型。',
  },
  workflow: {
    eyebrow: '03 / WORKFLOW',
    title: '工作流编排',
    desc: '以节点编排工作流：定义成员、任务提示词与上下游流向。',
  },
};

const FIELDS = ['prompts', 'models', 'members', 'workflow'];

/* ---------- helpers ---------- */
const esc = (value) =>
  String(value ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));

const $ = (sel, root = document) => root.querySelector(sel);

function applyState(data) {
  FIELDS.forEach((field) => {
    state[field] = Array.isArray(data[field]) ? data[field] : [];
  });
  if (selectedNodeId && !state.workflow.some((n) => n.id === selectedNodeId)) {
    selectedNodeId = null;
  }
  if (nodePageId && !state.workflow.some((n) => n.id === nodePageId)) {
    nodePageId = null;
  }
  Object.keys(run.nodeStatus).forEach((id) => {
    if (!state.workflow.some((n) => n.id === id)) delete run.nodeStatus[id];
  });
}

function setSync(status) {
  const el = document.getElementById('server-status');
  if (!el) return;
  const labels = { ok: '已同步', syncing: '同步中…', error: '连接失败' };
  el.dataset.status = status;
  el.innerHTML = `<span class="dot"></span><span>${labels[status] || ''}</span>`;
}

function dismissToast(el) {
  if (!el || !el.isConnected) return;
  el.classList.remove('show');
  setTimeout(() => el.remove(), 300);
}

function clearErrorToasts() {
  document.querySelectorAll('#toast-root .toast-persistent').forEach((el) => el.remove());
}

function toast(message, type = 'ok') {
  const root = document.getElementById('toast-root');
  if (!root) return;
  const isError = type === 'error';
  const el = document.createElement('div');
  el.className = `toast${isError ? ' toast-error toast-persistent' : ''}`;
  if (isError) {
    el.innerHTML = `<span class="toast-mark"></span><span class="toast-text">${esc(message)}</span><button type="button" class="toast-dismiss">知道了</button>`;
    el.querySelector('.toast-dismiss').addEventListener('click', () => dismissToast(el));
  } else {
    el.innerHTML = `<span class="toast-mark"></span><span class="toast-text">${esc(message)}</span>`;
  }
  root.appendChild(el);
  requestAnimationFrame(() => el.classList.add('show'));
  if (!isError) {
    setTimeout(() => dismissToast(el), 2800);
  }
}

function maskKey(key) {
  const value = String(key || '');
  if (value.length <= 6) return '•'.repeat(Math.max(4, value.length));
  return `${value.slice(0, 3)}${'•'.repeat(10)}${value.slice(-3)}`;
}

function shortId(id) {
  return `${id.slice(0, 10)}…${id.slice(-4)}`;
}

function promptContent(id) {
  const found = state.prompts.find((p) => p.id === id);
  return found ? found.content : '';
}

function compactText(value, limit = 48) {
  const text = String(value || '').replace(/\s+/g, ' ').trim();
  const chars = Array.from(text);
  return chars.length > limit ? `${chars.slice(0, limit).join('')}…` : text;
}

function toolOptionsHTML(selected) {
  const chosen = Array.isArray(selected) ? selected : [];
  if (!availableTools.length) return '<div class="field-hint">暂无可用工具</div>';
  return `<div class="tool-options">${availableTools.map((tool) => `
    <label class="tool-option" title="${esc(tool.description || '')}">
      <input type="checkbox" name="toolNames" value="${esc(tool.name)}" ${chosen.includes(tool.name) ? 'checked' : ''}>
      <span class="tool-option-body">
        <span class="tool-option-name">${esc(tool.name)}</span>
        <span class="tool-option-desc">${esc(tool.description || '')}</span>
      </span>
    </label>`).join('')}</div>`;
}

function toolTraceHTML(toolCalls) {
  if (!Array.isArray(toolCalls) || !toolCalls.length) return '';
  return `
    <div class="run-block">
      <span class="field-label">工具调用 TOOL CALLS · ${String(toolCalls.length).padStart(2, '0')}</span>
      <div class="tool-trace-list">${toolCalls.map((call) => {
        const ok = call.ok !== false;
        const argsPreview = compactText(call.arguments, 44);
        return `
        <details class="tool-trace-item${ok ? '' : ' is-error'}">
          <summary class="tool-trace-head">
            <span class="tool-trace-main">
              <span class="tool-trace-meta">ROUND ${esc(call.round ?? 1)}</span>
              <span class="tool-trace-name">${esc(call.name || '')}</span>
              <span class="tool-trace-summary" title="${esc(call.arguments || '')}">${esc(argsPreview)}</span>
            </span>
            <span class="tool-trace-meta">${ok ? 'OK' : 'FAILED'} · ${Number(call.latencyMs || 0)} ms</span>
          </summary>
          <div class="tool-trace-body">
            <div class="tool-trace-row"><span class="tool-trace-tag">ARGS</span><code>${esc(call.arguments || '')}</code></div>
            <div class="tool-trace-row"><span class="tool-trace-tag">RESULT</span><code>${esc(call.result || '')}</code></div>
          </div>
        </details>`;
      }).join('')}</div>
    </div>`;
}

async function loadTools() {
  try {
    const data = await api('GET', '/api/tools');
    availableTools = Array.isArray(data) ? data : [];
  } catch {
    availableTools = [];
  }
}

async function refreshRuns() {
  const seq = ++runsReqSeq;
  try {
    const data = await api('GET', '/api/log');
    if (seq !== runsReqSeq) return; // 丢弃乱序返回的旧响应
    state.runs = data && Array.isArray(data.runs) ? data.runs : [];
  } catch {
    // 初始化或刷新失败时保留已有缓存
  }
}

function displayRuns() {
  const list = [...state.runs];
  const live = run.live;
  if (live && live.runId) {
    const idx = list.findIndex((item) => item.runId === live.runId);
    if (idx >= 0) list[idx] = live;
    else list.push(live);
  }
  return list;
}

function scheduleRender() {
  if (renderScheduled) return;
  renderScheduled = true;
  requestAnimationFrame(() => {
    renderScheduled = false;
    render();
    refreshDetailModal();
  });
}

function scheduleLiveUpdate() {
  if (liveUpdateScheduled) return;
  liveUpdateScheduled = true;
  requestAnimationFrame(() => {
    liveUpdateScheduled = false;
    updateWorkflowLive();
  });
}

function updateWorkflowLive() {
  refreshDetailModal();
  if (currentView !== 'workflow' || nodePageId) return;
  const hud = document.querySelector('#view-root .graph-hud');
  if (hud) {
    const html = runHUDHTML();
    if (html) hud.outerHTML = html;
  }
  const historyCard = document.querySelector('#view-root .run-history-card');
  if (historyCard) historyCard.outerHTML = runHistoryHTML();
}

function finishLiveRun() {
  refreshRuns().then(() => {
    run.live = null;
    scheduleRender();
  });
}

async function copyText(text, okMessage) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    toast(okMessage || '已复制');
  } catch {
    toast('复制失败，请手动复制', 'error');
  }
}

/* ---------- api ---------- */
async function api(method, path, body) {
  setSync('syncing');
  let res;
  try {
    res = await fetch(path, {
      method,
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    setSync('error');
    throw new Error('无法连接服务器，请确认服务已启动');
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    setSync('ok');
    throw new Error((data && data.error) || `请求失败 (${res.status})`);
  }
  setSync('ok');
  return data;
}

async function mutate(method, path, body, okMessage) {
  try {
    const data = await api(method, path, body);
    applyState(data);
    render();
    if (okMessage) toast(okMessage);
    return true;
  } catch (err) {
    toast(err.message, 'error');
    return false;
  }
}

/* ---------- modal ---------- */
function closeModal() {
  const overlay = activeModal;
  if (!overlay) return;
  activeModal = null;
  detailRunId = null;
  overlay.remove();
  if (overlay._dismiss) {
    const fn = overlay._dismiss;
    overlay._dismiss = null;
    fn();
  }
}

function showModal({ title, kicker = 'EDITOR', contentHTML, footerHTML = '', wide = false }) {
  closeModal();
  const overlay = document.createElement('div');
  overlay.className = 'modal-overlay';
  overlay.innerHTML = `
    <div class="modal ${wide ? 'wide' : ''}" role="dialog" aria-modal="true" aria-label="${esc(title)}">
      <div class="modal-head">
        <div>
          <div class="section-label">${esc(kicker)}</div>
          <h2 class="modal-title serif">${esc(title)}</h2>
        </div>
        <button type="button" class="modal-close" data-modal-close aria-label="关闭">×</button>
      </div>
      <div class="modal-body">${contentHTML}</div>
      ${footerHTML}
    </div>`;
  document.getElementById('modal-root').appendChild(overlay);
  overlay.addEventListener('mousedown', (e) => {
    if (e.target === overlay) closeModal();
  });
  overlay.querySelectorAll('[data-modal-close]').forEach((btn) => {
    btn.addEventListener('click', () => closeModal());
  });
  activeModal = overlay;
  const first = overlay.querySelector('input, textarea, select');
  if (first) setTimeout(() => first.focus(), 40);
  return overlay;
}

function confirmDialog({ title, message, confirmText = '确认删除' }) {
  return new Promise((resolve) => {
    const overlay = showModal({
      kicker: 'CONFIRM',
      title,
      contentHTML: `<p class="confirm-text">${esc(message)}</p>`,
      footerHTML: `
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" data-modal-close>取消</button>
          <button type="button" class="btn btn-danger" id="confirm-ok">${esc(confirmText)}</button>
        </div>`,
    });
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
      closeModal();
    };
    overlay._dismiss = () => finish(false);
    overlay.querySelectorAll('[data-modal-close]').forEach((btn) => {
      btn.addEventListener('click', () => finish(false));
    });
    overlay.querySelector('#confirm-ok').addEventListener('click', () => finish(true));
    overlay.querySelector('#confirm-ok').focus();
  });
}

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && activeModal) closeModal();
});

/* ---------- views ---------- */
function viewFromHash() {
  const view = window.location.hash.replace(/^#/, '');
  return VIEW_META[view] ? view : 'models';
}

function switchView(view) {
  if (!VIEW_META[view]) return;
  if (view !== currentView) {
    selectedNodeId = null;
    nodePageId = null;
  }
  currentView = view;
  if (window.location.hash !== `#${view}`) {
    history.replaceState(null, '', `#${view}`);
  }
  render();
}

window.addEventListener('hashchange', () => {
  const view = viewFromHash();
  if (view !== currentView) {
    currentView = view;
    selectedNodeId = null;
    nodePageId = null;
    render();
  }
});

function render() {
  renderNav();
  renderHeader();
  renderView();
}

function renderNav() {
  document.querySelectorAll('.nav-item').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.view === currentView);
  });
  const counts = {
    'count-models': state.models.length,
    'count-members': state.members.length,
    'count-workflow': state.workflow.length,
  };
  Object.entries(counts).forEach(([id, value]) => {
    const el = document.getElementById(id);
    if (el) el.textContent = String(value);
  });
}

function renderHeader() {
  const meta = VIEW_META[currentView];
  const actions = $('#topbar-actions');
  const node = currentView === 'workflow' && nodePageId
    ? state.workflow.find((n) => n.id === nodePageId)
    : null;
  if (node) {
    $('#page-eyebrow').textContent = `03 / NODE · ${node.id.toUpperCase()}`;
    $('#page-title').textContent = `${node.memberId} · 节点`;
    $('#page-desc').textContent = '在此配置节点成员、流向与任务提示词。';
    actions.innerHTML = `<button type="button" class="btn btn-ghost" data-action="close-node-page">← 返回工作流</button>`;
    return;
  }
  $('#page-eyebrow').textContent = meta.eyebrow;
  $('#page-title').textContent = meta.title;
  $('#page-desc').textContent = meta.desc;
  if (currentView === 'models') {
    actions.innerHTML = `<button type="button" class="btn btn-gold" data-action="add-model">＋ 新增模型</button>`;
  } else if (currentView === 'members') {
    actions.innerHTML = `<button type="button" class="btn btn-gold" data-action="add-member">＋ 新增成员</button>`;
  } else {
    actions.innerHTML = '';
  }
}

function renderView() {
  const root = $('#view-root');
  const viewKey = `${currentView}:${nodePageId || ''}`;
  // 仅在切换视图/进入或退出节点页时播放入场动画，避免运行中重绘时整页闪烁
  if (viewKey !== lastViewKey) {
    lastViewKey = viewKey;
    root.classList.remove('view');
    void root.offsetWidth;
    root.classList.add('view');
  }
  if (currentView === 'models') {
    root.innerHTML = modelsHTML();
  } else if (currentView === 'members') {
    root.innerHTML = membersHTML();
  } else {
    const node = nodePageId ? state.workflow.find((n) => n.id === nodePageId) : null;
    if (node) {
      root.innerHTML = nodePageHTML(node);
    } else {
      nodePageId = null;
      root.innerHTML = workflowHTML();
    }
  }
}

/* ---------- models ---------- */
function modelsHTML() {
  if (!state.models.length) {
    return `
      <div class="empty">
        <div class="empty-diamond"></div>
        <h2 class="empty-title serif">尚未配置模型</h2>
        <p class="empty-desc">添加模型名称与 API 密钥，供成员引用。</p>
        <button type="button" class="btn btn-gold" data-action="add-model">＋ 新增第一个模型</button>
      </div>`;
  }
  const cards = state.models.map((model) => {
    const refs = state.members.filter((m) => m.modelId === model.name).length;
    const revealed = revealedKeys.has(model.name);
    return `
      <article class="card model-card">
        <div class="card-top">
          <div>
            <div class="card-kicker">MODEL</div>
            <h3 class="card-title serif">${esc(model.name)}</h3>
          </div>
          <div class="card-pills">
            <span class="ref-pill">${refs} 位成员引用</span>
            <span class="ref-pill ${model.supportsFunctionCall ? '' : 'subtle'}" title="由连通测试自动探测并保存到模型配置">${model.supportsFunctionCall ? '支持工具调用' : '不支持工具调用'}</span>
          </div>
        </div>
        <div class="key-row">
          <span class="field-tag">API KEY</span>
          <code class="key-value" title="${revealed ? esc(model.key) : '密钥已隐藏'}">${revealed ? esc(model.key) : esc(maskKey(model.key))}</code>
          <button type="button" class="icon-btn" data-action="toggle-key" data-name="${esc(model.name)}">${revealed ? '隐藏' : '显示'}</button>
        </div>
        <div class="card-foot">
          <span class="foot-meta">NAME · ${esc(model.name)}</span>
          <div class="card-actions">
            <button type="button" class="btn btn-ghost btn-sm" data-action="edit-model" data-name="${esc(model.name)}">编辑</button>
            <button type="button" class="btn btn-ghost-danger btn-sm" data-action="delete-model" data-name="${esc(model.name)}">删除</button>
          </div>
        </div>
      </article>`;
  }).join('');
  return `
    <div class="section-head">
      <div class="section-label">MODELS <span class="count">${String(state.models.length).padStart(2, '0')}</span></div>
    </div>
    <div class="card-grid models-grid">${cards}</div>`;
}

function openModelModal(existing) {
  const isEdit = Boolean(existing);
  const initialSig = isEdit ? `${existing.name}\0${existing.key}` : null;
  const overlay = showModal({
    kicker: isEdit ? 'EDIT MODEL' : 'NEW MODEL',
    title: isEdit ? '编辑模型' : '新增模型',
    wide: true,
    contentHTML: `
      <form id="modal-form" class="form-stack" autocomplete="off">
        <label class="field">
          <span class="field-label">模型名称 NAME</span>
          <input class="input" name="name" type="text" required maxlength="64"
                 placeholder="例如 deepseek-flash" value="${isEdit ? esc(existing.name) : ''}">
        </label>
        <label class="field">
          <span class="field-label">API 密钥 KEY</span>
          <input class="input" name="key" type="text" required maxlength="256"
                 placeholder="厂商提供的 API Key" value="${isEdit ? esc(existing.key) : ''}">
        </label>
        <div class="test-box" id="test-box" data-state="idle">
          <div class="test-head">
            <span class="field-label">连通测试 CONNECTIVITY</span>
            <span class="test-status" id="test-status">未测试</span>
          </div>
          <div class="test-dialog">
            <div class="test-line"><span class="test-role">USER</span><span class="test-text">请只回复两个字：通过</span></div>
            <div class="test-line test-line-reply" id="test-reply-line" hidden><span class="test-role">MODEL</span><span class="test-text" id="test-reply"></span></div>
            <div class="test-line test-line-fc" id="test-fc-line" hidden><span class="test-role">TOOLS</span><span class="test-text" id="test-fc"></span></div>
          </div>
          <button type="button" class="btn btn-ghost btn-block" id="btn-test">进行对话-回复</button>
          <span class="field-hint" id="test-hint">${isEdit ? '修改模型名称或密钥后，需重新通过连通测试才能保存。' : '只有「进行对话-回复」测试通过后，才能添加模型配置。'}</span>
        </div>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" data-modal-close>取消</button>
          <button type="submit" class="btn btn-gold" id="model-submit" disabled>${isEdit ? '保存修改' : '添加模型'}</button>
        </div>
      </form>`,
  });
  const form = overlay.querySelector('#modal-form');
  const box = overlay.querySelector('#test-box');
  const statusEl = overlay.querySelector('#test-status');
  const replyLine = overlay.querySelector('#test-reply-line');
  const replyEl = overlay.querySelector('#test-reply');
  const fcLine = overlay.querySelector('#test-fc-line');
  const fcEl = overlay.querySelector('#test-fc');
  const testBtn = overlay.querySelector('#btn-test');
  const submitBtn = overlay.querySelector('#model-submit');
  const hintEl = overlay.querySelector('#test-hint');

  let testToken = null;
  let testedSig = null;
  let testing = false;

  const defaultHint = isEdit
    ? '修改模型名称或密钥后，需重新通过连通测试才能保存。'
    : '只有「进行对话-回复」测试通过后，才能添加模型配置。';
  const signature = () => `${form.elements.name.value.trim()}\0${form.elements.key.value.trim()}`;
  const isDirty = () => (isEdit ? signature() !== initialSig : true);

  const syncSubmit = () => {
    if (testing) { submitBtn.disabled = true; return; }
    if (isEdit && !isDirty()) { submitBtn.disabled = false; return; }
    submitBtn.disabled = !testToken;
  };

  const resetTest = (statusText) => {
    testToken = null;
    testedSig = null;
    replyLine.hidden = true;
    replyEl.textContent = '';
    fcLine.hidden = true;
    fcEl.textContent = '';
    box.dataset.state = 'idle';
    statusEl.textContent = statusText || '未测试';
    hintEl.textContent = defaultHint;
    syncSubmit();
  };

  const onInput = () => {
    if (testing) return;
    if (testedSig && signature() !== testedSig) {
      resetTest('配置已变更，需重新测试');
    } else {
      syncSubmit();
    }
  };
  form.elements.name.addEventListener('input', onInput);
  form.elements.key.addEventListener('input', onInput);

  testBtn.addEventListener('click', async () => {
    const name = form.elements.name.value.trim();
    const key = form.elements.key.value.trim();
    if (!name || !key) {
      box.dataset.state = 'fail';
      statusEl.textContent = '请先填写模型名称与 API 密钥';
      toast('请先填写模型名称与 API 密钥', 'error');
      return;
    }
    const sig = signature();
    testing = true;
    testToken = null;
    testedSig = null;
    replyLine.hidden = true;
    fcLine.hidden = true;
    fcEl.textContent = '';
    box.dataset.state = 'testing';
    statusEl.textContent = '测试中…';
    hintEl.textContent = '正在向模型发送对话并等待回复…';
    testBtn.disabled = true;
    testBtn.textContent = '等待模型回复…';
    submitBtn.disabled = true;
    try {
      const data = await api('POST', '/api/models/test', { name, key });
      if (!overlay.isConnected) return;
      if (signature() !== sig) {
        testing = false;
        testBtn.disabled = false;
        testBtn.textContent = '进行对话-回复';
        resetTest('配置已变更，需重新测试');
        return;
      }
      testToken = data.testToken;
      testedSig = sig;
      box.dataset.state = 'pass';
      statusEl.textContent = `测试通过 · ${data.latencyMs} ms`;
      replyLine.hidden = false;
      replyEl.textContent = data.reply;
      fcLine.hidden = false;
      fcEl.textContent = data.supportsFunctionCall
        ? '支持 function calling（已记录到模型配置）'
        : '不支持 function calling';
      hintEl.textContent = isEdit
        ? '连通测试已通过，现在可以保存修改。'
        : '连通测试已通过，现在可以添加模型配置。';
    } catch (err) {
      if (!overlay.isConnected) return;
      if (signature() !== sig) {
        testing = false;
        resetTest('配置已变更，需重新测试');
        return;
      }
      testedSig = sig;
      box.dataset.state = 'fail';
      statusEl.textContent = '测试失败';
      replyLine.hidden = true;
      hintEl.textContent = err.message;
    } finally {
      testing = false;
      testBtn.disabled = false;
      testBtn.textContent = '进行对话-回复';
      syncSubmit();
    }
  });

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const payload = {
      name: form.elements.name.value.trim(),
      key: form.elements.key.value.trim(),
    };
    if (!payload.name || !payload.key) {
      toast('模型名称与 API 密钥均不能为空', 'error');
      return;
    }
    if (!isEdit || isDirty()) {
      if (!testToken) {
        toast('请先完成「进行对话-回复」连通测试并通过', 'error');
        return;
      }
      payload.testToken = testToken;
    } else if (testToken) {
      // 配置未变但重新测试过：携带令牌刷新 function calling 能力标记
      payload.testToken = testToken;
    }
    submitBtn.disabled = true;
    const ok = isEdit
      ? await mutate('PUT', `/api/models/${encodeURIComponent(existing.name)}`, payload, '模型已更新')
      : await mutate('POST', '/api/models', payload, '模型已添加');
    if (ok) {
      if (isEdit && existing.name !== payload.name) {
        revealedKeys.delete(existing.name);
      }
      closeModal();
    } else {
      submitBtn.disabled = false;
      syncSubmit();
    }
  });

  syncSubmit();
}

async function handleDeleteModel(name) {
  const refs = state.members.filter((m) => m.modelId === name).map((m) => m.role);
  if (refs.length) {
    toast(`模型正被成员 ${refs.join('、')} 引用，请先调整成员配置`, 'error');
    return;
  }
  const ok = await confirmDialog({
    title: '删除模型',
    message: `确认删除模型「${name}」？该操作会立即写入 data.json，且无法撤销。`,
  });
  if (ok) await mutate('DELETE', `/api/models/${encodeURIComponent(name)}`, undefined, '模型已删除');
}

/* ---------- prompts & members ---------- */
function membersHTML() {
  return `
    <div class="members-layout">
      <section class="panel">
        <div class="panel-head">
          <div class="panel-title-wrap">
            <div class="section-label">ROLES <span class="count">${String(state.members.length).padStart(2, '0')}</span></div>
            <h2 class="panel-title">成员</h2>
          </div>
          <button type="button" class="btn btn-ghost btn-sm" data-action="add-member">＋ 新增成员</button>
        </div>
        ${state.members.length ? `<div class="member-list">${state.members.map(memberCardHTML).join('')}</div>` : `
          <div class="empty empty-sm">
            <div class="empty-diamond"></div>
            <h3 class="empty-title serif">尚未创建成员</h3>
            <p class="empty-desc">为角色绑定提示词与模型。</p>
          </div>`}
      </section>
    </div>`;
}

function promptItemHTML(prompt) {
  const refs = state.members.filter((m) => (m.rolePrompts || []).includes(prompt.id)).length;
  return `
    <div class="prompt-item">
      <div class="prompt-body">
        <div class="prompt-content" title="${esc(prompt.content)}">${esc(prompt.content)}</div>
        <div class="prompt-meta">
          <code class="hash" title="${esc(prompt.id)}">${esc(shortId(prompt.id))}</code>
          <button type="button" class="link-btn" data-action="copy-id" data-id="${esc(prompt.id)}">复制 ID</button>
          <span class="ref-pill subtle">${refs} 引用</span>
        </div>
      </div>
      <div class="prompt-actions">
        <button type="button" class="icon-text" data-action="edit-prompt" data-id="${esc(prompt.id)}">编辑</button>
        <button type="button" class="icon-text danger" data-action="delete-prompt" data-id="${esc(prompt.id)}">删除</button>
      </div>
    </div>`;
}

function memberCardHTML(member) {
  const firstChar = Array.from(member.role || '?')[0] || '?';
  return `
    <article class="member-card">
      <div class="member-head">
        <div class="member-identity">
          <div class="avatar serif">${esc(firstChar)}</div>
          <div>
            <h3 class="card-title serif">${esc(member.role)}</h3>
            <div class="member-model"><span class="dot-gold"></span>${esc(member.modelId)}</div>
          </div>
        </div>
        <div class="card-actions">
          <button type="button" class="btn btn-ghost btn-sm" data-action="edit-member" data-role="${esc(member.role)}">编辑</button>
          <button type="button" class="btn btn-ghost-danger btn-sm" data-action="delete-member" data-role="${esc(member.role)}">删除</button>
        </div>
      </div>
    </article>`;
}

function openPromptModal(existing) {
  const isEdit = Boolean(existing);
  const overlay = showModal({
    kicker: isEdit ? 'EDIT PROMPT' : 'NEW PROMPT',
    title: isEdit ? '编辑提示词' : '新建提示词',
    wide: true,
    contentHTML: `
      <form id="modal-form" class="form-stack" autocomplete="off">
        <label class="field">
          <span class="field-label">提示词内容 CONTENT</span>
          <textarea class="input" name="content" required rows="8"
                    placeholder="输入系统提示词或角色设定...">${isEdit ? esc(existing.content) : ''}</textarea>
          <span class="field-hint">修改内容会生成新 ID，并同步已引用它的成员。</span>
        </label>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" data-modal-close>取消</button>
          <button type="submit" class="btn btn-gold">${isEdit ? '保存修改' : '保存提示词'}</button>
        </div>
      </form>`,
  });
  const form = overlay.querySelector('#modal-form');
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const content = form.elements.content.value.trim();
    if (!content) {
      toast('提示词内容不能为空', 'error');
      return;
    }
    const submitBtn = form.querySelector('button[type="submit"]');
    submitBtn.disabled = true;
    const ok = isEdit
      ? await mutate('PUT', `/api/prompts/${existing.id}`, { content }, '提示词已更新')
      : await mutate('POST', '/api/prompts', { content }, '提示词已添加');
    if (ok) closeModal();
    else submitBtn.disabled = false;
  });
}

async function handleDeletePrompt(id) {
  const refs = state.members.filter((m) => (m.rolePrompts || []).includes(id)).map((m) => m.role);
  if (refs.length) {
    toast(`提示词正被成员 ${refs.join('、')} 引用，请先解除引用`, 'error');
    return;
  }
  const ok = await confirmDialog({
    title: '删除提示词',
    message: `确认删除提示词「${shortId(id)}」？该操作无法撤销。`,
  });
  if (ok) await mutate('DELETE', `/api/prompts/${id}`, undefined, '提示词已删除');
}

function openMemberModal(existing) {
  if (!state.models.length) {
    toast('请先在「模型配置」中添加模型', 'error');
    switchView('models');
    return;
  }
  const isEdit = Boolean(existing);
  const modelOptions = state.models.map((m) =>
    `<option value="${esc(m.name)}" ${isEdit && existing.modelId === m.name ? 'selected' : ''}>${esc(m.name)}</option>`
  ).join('');
  const initialPrompt = isEdit
    ? (existing.rolePrompts || []).map(promptContent).filter(Boolean).join('\n\n')
    : '';

  const overlay = showModal({
    kicker: isEdit ? 'EDIT MEMBER' : 'NEW MEMBER',
    title: isEdit ? '编辑成员' : '新增成员',
    wide: true,
    contentHTML: `
      <form id="modal-form" class="form-stack" autocomplete="off">
        <label class="field">
          <span class="field-label">角色名称 ROLE</span>
          <input class="input" name="role" type="text" required maxlength="32"
                 placeholder="例如 导演 / 产品经理" value="${isEdit ? esc(existing.role) : ''}">
          <span class="field-hint">重命名将同步工作流节点引用。</span>
        </label>
        <label class="field">
          <span class="field-label">绑定模型 MODEL</span>
          <select class="input" name="modelId" required>${modelOptions}</select>
        </label>
        <label class="field">
          <span class="field-label">角色提示词 PROMPT</span>
          <textarea class="input" name="promptContent" rows="4"
                    placeholder="输入该角色的系统提示词...">${esc(initialPrompt)}</textarea>
        </label>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" data-modal-close>取消</button>
          <button type="submit" class="btn btn-gold">${isEdit ? '保存修改' : '添加成员'}</button>
        </div>
      </form>`,
  });
  const form = overlay.querySelector('#modal-form');
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const role = form.elements.role.value.trim();
    if (!role) {
      toast('角色名称不能为空', 'error');
      return;
    }
    const promptValue = form.elements.promptContent.value.trim();
    const payload = {
      role,
      modelId: form.elements.modelId.value,
    };
    if (!isEdit || promptValue !== initialPrompt.trim()) {
      payload.promptContent = promptValue;
    } else {
      payload.rolePrompts = existing.rolePrompts || [];
    }
    const submitBtn = form.querySelector('button[type="submit"]');
    submitBtn.disabled = true;
    const ok = isEdit
      ? await mutate('PUT', `/api/members/${encodeURIComponent(existing.role)}`, payload, '成员已更新')
      : await mutate('POST', '/api/members', payload, '成员已添加');
    if (ok) closeModal();
    else submitBtn.disabled = false;
  });
}

async function handleDeleteMember(role) {
  const refs = state.workflow.filter((n) => n.memberId === role).map((n) => n.id);
  if (refs.length) {
    toast(`成员正被节点 ${refs.join('、')} 引用，请先调整工作流`, 'error');
    return;
  }
  const ok = await confirmDialog({
    title: '删除成员',
    message: `确认删除成员「${role}」？该操作无法撤销。`,
  });
  if (ok) await mutate('DELETE', `/api/members/${encodeURIComponent(role)}`, undefined, '成员已删除');
}

/* ---------- workflow ---------- */
function nodeRefLabel(id) {
  if (id === USER_INPUT) return '用户输入';
  if (id === SHOW_USER) return '展示给用户';
  return String(id || '');
}

function workflowUsesUserInput() {
  return state.workflow.some((n) => n.from === USER_INPUT);
}

function workflowUsesShowUser() {
  return state.workflow.some((n) => n.to === SHOW_USER);
}

/* ---------- run history ---------- */
function runStatusLabel(status) {
  if (status === 'success') return '成功';
  if (status === 'failed') return '失败';
  if (status === 'running') return '运行中';
  return status || '未知';
}

function formatDateTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function runDurationMs(run) {
  const start = Date.parse(run.startedAt || '');
  const end = run.endedAt ? Date.parse(run.endedAt) : Date.now();
  if (Number.isNaN(start) || Number.isNaN(end)) return 0;
  return Math.max(0, end - start);
}

function runHistoryHTML() {
  const runs = displayRuns().reverse();
  const list = runs.length ? runs.map((run) => {
    const status = run.status || 'running';
    const failed = status === 'failed';
    const preview = failed
      ? compactText(`失败：${run.error || '运行失败'}`, 56)
      : compactText(run.output || run.input || '（无内容）', 56);
    const steps = Array.isArray(run.events) ? run.events.length : 0;
    const meta = `${formatDateTime(run.startedAt)} · ${status === 'running' ? '进行中' : `${(runDurationMs(run) / 1000).toFixed(1)} s`} · ${steps} 步`;
    return `
      <div class="conn-item run-history-item${failed ? ' is-error' : ''}" data-action="open-run" data-run-id="${esc(run.runId || '')}">
        <div class="run-history-head">
          <span class="conn-id">${esc(run.runId || '')}</span>
          <span class="run-status" data-status="${esc(status)}">${esc(runStatusLabel(status))}</span>
        </div>
        <div class="run-history-meta">${esc(meta)}</div>
        <div class="run-history-preview" title="${esc(preview)}">${esc(preview)}</div>
      </div>`;
  }).join('') : '<div class="field-hint">暂无运行记录，运行工作流后将在此归档。</div>';
  return `
    <section class="panel side-card run-history-card">
      <div class="side-head side-head-row">
        <div>
          <div class="section-label">RUN HISTORY <span class="count">${String(runs.length).padStart(2, '0')}</span></div>
          <h2 class="side-title serif">运行历史</h2>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" data-action="refresh-runs">刷新</button>
      </div>
      <div class="run-history-list">${list}</div>
    </section>`;
}

function messageSnapshotHTML(messages) {
  if (!Array.isArray(messages) || !messages.length) return '<div class="run-text run-muted">（无输入消息）</div>';
  return `<div class="run-msg-list">${messages.map((msg) => {
    const m = msg && typeof msg === 'object' ? msg : {};
    const role = String(m.role || 'unknown').toUpperCase();
    const calls = Array.isArray(m.tool_calls) ? m.tool_calls : [];
    const callText = calls.map((call) => {
      const fn = call && call.function ? call.function : {};
      return `→ tool_call ${fn.name || ''}(${fn.arguments || ''})`;
    }).join('\n');
    const content = [m.content == null ? '' : String(m.content), callText].filter(Boolean).join('\n');
    return `<div class="run-msg">
      <span class="run-msg-role" data-role="${esc(role)}">${esc(role)}</span>
      <pre class="run-msg-content">${esc(content || '（空）')}</pre>
    </div>`;
  }).join('')}</div>`;
}

function runEventHTML(event) {
  const seqRaw = String(event.seq ?? '');
  const seq = seqRaw.padStart(2, '0');
  const ok = event.ok !== false;
  const errorBlock = ok ? '' : `
    <div class="run-block">
      <span class="field-label">错误信息 ERROR</span>
      <div class="run-text run-error">${esc(event.error || '调用失败')}</div>
    </div>`;
  if (event.type === 'model_call') {
    const reasoning = event.reasoning
      ? `<div class="run-text">${esc(event.reasoning)}</div>`
      : '<div class="run-text run-muted">（模型未返回思考内容）</div>';
    const output = event.output
      ? `<div class="run-text run-output">${esc(event.output)}</div>`
      : '<div class="run-text run-muted">（无文本输出）</div>';
    return `
      <details class="run-item run-event${ok ? '' : ' is-error'}" data-seq="${esc(seqRaw)}">
        <summary class="run-head run-summary">
          <span class="run-index">#${seq} · MODEL</span>
          <span class="run-summary-preview">${esc(event.nodeId || '')} · ${esc(event.memberId || '')} · ROUND ${esc(event.round ?? 1)} · ${esc(event.model || '')}</span>
          <span class="run-summary-meta">${ok ? 'OK' : 'FAILED'} · ${Number(event.latencyMs || 0)} ms</span>
        </summary>
        <div class="run-body">
          <div class="run-block">
            <span class="field-label">输入 INPUT · ${Array.isArray(event.input) ? event.input.length : 0} 条消息</span>
            ${messageSnapshotHTML(event.input)}
          </div>
          <div class="run-block">
            <span class="field-label">思考 REASONING</span>
            ${reasoning}
          </div>
          <div class="run-block">
            <span class="field-label">输出 OUTPUT</span>
            ${output}
          </div>
          ${errorBlock}
        </div>
      </details>`;
  }
  return `
    <details class="run-item run-event${ok ? '' : ' is-error'}" data-seq="${esc(seqRaw)}">
      <summary class="run-head run-summary">
        <span class="run-index">#${seq} · TOOL</span>
        <span class="run-summary-preview">${esc(event.nodeId || '')} · ${esc(event.memberId || '')} · ROUND ${esc(event.round ?? 1)} · ${esc(event.name || '')}</span>
        <span class="run-summary-meta">${ok ? 'OK' : 'FAILED'} · ${Number(event.latencyMs || 0)} ms</span>
      </summary>
      <div class="run-body">
        <div class="run-block">
          <span class="field-label">输入 INPUT</span>
          <div class="run-text">${esc(event.input || '')}</div>
        </div>
        <div class="run-block">
          <span class="field-label">输出 OUTPUT</span>
          <div class="run-text run-output">${esc(event.output || '')}</div>
        </div>
        ${errorBlock}
      </div>
    </details>`;
}

function runDetailBodyHTML(runRecord) {
  const events = Array.isArray(runRecord.events) ? runRecord.events : [];
  const status = runRecord.status || 'running';
  const failed = status === 'failed';
  const timeline = events.length
    ? `<div class="run-list">${events.map(runEventHTML).join('')}</div>`
    : '<div class="field-hint">本次运行暂无调用记录。</div>';
  return `
      <div class="form-stack">
        <div class="run-detail-meta">
          <div class="run-meta-item"><span class="field-label">RUN ID</span><span class="run-meta-value mono">${esc(runRecord.runId || '')}</span></div>
          <div class="run-meta-item"><span class="field-label">状态 STATUS</span><span><span class="run-status" data-status="${esc(status)}">${esc(runStatusLabel(status))}</span></span></div>
          <div class="run-meta-item"><span class="field-label">开始 STARTED</span><span class="run-meta-value">${esc(formatDateTime(runRecord.startedAt))}</span></div>
          <div class="run-meta-item"><span class="field-label">结束 ENDED</span><span class="run-meta-value">${esc(formatDateTime(runRecord.endedAt))}</span></div>
          <div class="run-meta-item"><span class="field-label">耗时 DURATION</span><span class="run-meta-value">${esc(status === 'running' ? '进行中' : `${(runDurationMs(runRecord) / 1000).toFixed(2)} s`)}</span></div>
          <div class="run-meta-item"><span class="field-label">调用数 EVENTS</span><span class="run-meta-value">${esc(events.length)}</span></div>
        </div>
        <div class="run-block">
          <span class="field-label">运行输入 INPUT</span>
          <div class="run-text">${esc(runRecord.input || '')}</div>
        </div>
        ${failed ? `
        <div class="run-block">
          <span class="field-label">错误信息 ERROR</span>
          <div class="run-text run-error">${esc(runRecord.error || '运行失败')}</div>
        </div>` : `
        <div class="run-block">
          <span class="field-label">最终结果 OUTPUT</span>
          <div class="run-text run-output">${esc(runRecord.output || (status === 'running' ? '（运行中）' : '（无输出）'))}</div>
        </div>`}
        <div class="run-block">
          <span class="field-label">时间线 TIMELINE · ${String(events.length).padStart(2, '0')}</span>
          ${timeline}
        </div>
      </div>`;
}

function showRunDetail(runRecord) {
  showModal({
    kicker: 'RUN DETAIL',
    title: '运行详情',
    wide: true,
    contentHTML: runDetailBodyHTML(runRecord),
    footerHTML: `
      <div class="modal-actions">
        <button type="button" class="btn btn-gold" data-modal-close>关闭</button>
      </div>`,
  });
  detailRunId = runRecord.runId || null;
}

function refreshDetailModal() {
  if (!detailRunId || !activeModal) return;
  const record = displayRuns().find((item) => item.runId === detailRunId);
  if (!record) return;
  const body = activeModal.querySelector('.modal-body');
  if (!body) return;
  // 保留已展开的事件与滚动位置，避免实时刷新时干扰阅读
  const openSeqs = new Set(
    Array.from(body.querySelectorAll('details.run-event[open]')).map((el) => el.dataset.seq)
  );
  const scrollTop = body.scrollTop;
  body.innerHTML = runDetailBodyHTML(record);
  if (openSeqs.size) {
    body.querySelectorAll('details.run-event').forEach((el) => {
      if (openSeqs.has(el.dataset.seq)) el.setAttribute('open', '');
    });
  }
  body.scrollTop = scrollTop;
}

async function openRunDetail(runId) {
  await refreshRuns();
  const found = displayRuns().find((item) => item.runId === runId);
  if (!found) {
    toast('运行记录不存在或已刷新', 'error');
    return;
  }
  showRunDetail(found);
}

function runHUDHTML() {
  if (run.state === 'idle') return '';
  let status = '';
  let pct = 0;
  if (run.state === 'awaiting_input') {
    status = '待输入 · 等待用户输入';
  } else if (run.state === 'running') {
    const current = state.workflow.find((n) => n.id === run.activeNodeId);
    const events = current && Array.isArray(run.toolEvents[current.id]) ? run.toolEvents[current.id] : [];
    const lastTool = events[events.length - 1];
    status = current
      ? `运行中 · ${current.id} ${current.memberId}${lastTool ? ` · 工具 ${lastTool.name}` : ''}`
      : '运行中…';
    pct = run.total ? Math.round((run.doneCount / run.total) * 100) : 0;
  } else if (run.state === 'done') {
    status = '运行完毕';
    pct = 100;
  } else if (run.state === 'error') {
    status = '运行失败';
    pct = run.total ? Math.round((run.doneCount / run.total) * 100) : 0;
  }
  return `
    <div class="graph-hud" data-state="${run.state}">
      <div class="graph-hud-top">
        <span class="graph-hud-status">${esc(status)}</span>
        <span class="graph-hud-pct">${pct}%</span>
      </div>
      <div class="graph-hud-bar"><span style="width:${pct}%"></span></div>
    </div>`;
}

function workflowEdges() {
  const nodeIds = new Set(state.workflow.map((n) => n.id));
  const edges = [];
  const seen = new Set();
  const addEdge = (from, to) => {
    if (!from || !to || from === to) return;
    const key = `${from}\u0000${to}`;
    if (seen.has(key)) return;
    seen.add(key);
    edges.push({ from, to });
  };
  state.workflow.forEach((node) => {
    if (node.from === USER_INPUT) addEdge(USER_INPUT, node.id);
    else if (nodeIds.has(node.from)) addEdge(node.from, node.id);
    if (node.to === SHOW_USER) addEdge(node.id, SHOW_USER);
    else if (nodeIds.has(node.to)) addEdge(node.id, node.to);
  });
  return edges;
}

function workflowHTML() {
  if (!state.members.length) {
    return `
      <div class="empty">
        <div class="empty-diamond"></div>
        <h2 class="empty-title serif">等待成员就位</h2>
        <p class="empty-desc">请先在「成员管理」中创建成员，再回到这里编排节点。</p>
        <button type="button" class="btn btn-gold" data-action="goto-view" data-target="members">前往成员管理</button>
      </div>`;
  }

  const edges = workflowEdges();
  const nodeList = state.workflow.length ? state.workflow.map((node) => {
    return `
      <div class="conn-item node-item">
        <div class="node-item-main">
          <div class="node-item-top">
            <span class="conn-id">${esc(node.id)}</span>
            <span class="node-item-role">${esc(node.memberId)}</span>
          </div>
          <div class="node-item-flow">${esc(node.from ? nodeRefLabel(node.from) : '起点')} <span class="dash">→</span> ${esc(node.to ? nodeRefLabel(node.to) : '终点')}</div>
        </div>
        <div class="node-item-actions">
          <button type="button" class="icon-btn" data-action="open-node-page" data-id="${esc(node.id)}">打开</button>
          <button type="button" class="conn-remove" data-action="delete-node" data-id="${esc(node.id)}" title="删除节点">×</button>
        </div>
      </div>`;
  }).join('') : `<div class="field-hint">尚无节点，点击节点列表中的「新增节点」开始编排。</div>`;

  return `
    <div class="workflow-layout">
      <section class="panel graph-panel">
        <div class="graph-head">
          <div class="section-label">TOPOLOGY</div>
          <div class="graph-meta">${state.workflow.length} NODES · ${edges.length} EDGES</div>
        </div>
        <div class="graph-wrap" data-run-state="${run.state}">
          ${state.workflow.length ? `
            <button type="button" class="btn btn-gold graph-run-btn" data-action="run-workflow"
                    ${run.state === 'running' ? 'disabled' : ''}>${run.state === 'running' ? '运行中…' : '▶ 运行工作流'}</button>
            ${runHUDHTML()}
            ${buildGraphSVG()}
          ` : '<div class="graph-empty-note">尚无节点 · 点击「新增节点」开始编排</div>'}
        </div>
        <div class="graph-legend">
          <span class="legend-item"><span class="legend-line"></span>消息流向</span>
          <span>单击高亮 · 双击进入节点页</span>
        </div>
      </section>
      <div class="workflow-side">
        <section class="panel side-card">
          <div class="side-head side-head-row">
            <div>
              <div class="section-label">NODES <span class="count">${String(state.workflow.length).padStart(2, '0')}</span></div>
              <h2 class="side-title serif">节点列表</h2>
            </div>
            <button type="button" class="btn btn-ghost btn-sm" data-action="add-node">＋ 新增节点</button>
          </div>
          <div class="conn-list">${nodeList}</div>
        </section>
        ${runHistoryHTML()}
      </div>
    </div>`;
}

function buildGraphSVG() {
  const W_MIN = 640;
  const H_MIN = 440;
  const colGap = 230;
  const rowGap = 136;
  const padX = 100;
  const padY = 88;
  const RADIUS = { node: 44, terminal: 36 };
  const edges = workflowEdges();
  const edgeIds = new Set();
  edges.forEach((edge) => { edgeIds.add(edge.from); edgeIds.add(edge.to); });

  const items = state.workflow.map((node) => ({ id: node.id, kind: 'node', label: node.memberId || '?' }));
  if (edgeIds.has(USER_INPUT)) items.unshift({ id: USER_INPUT, kind: 'terminal', label: '用户输入' });
  if (edgeIds.has(SHOW_USER)) items.push({ id: SHOW_USER, kind: 'terminal', label: '展示给用户' });
  const itemMap = new Map(items.map((it) => [it.id, it]));

  // 层级计算（从左到右）：沿箭头逐层推进，含环时最多松弛 n-1 轮
  const layer = new Map(items.map((it) => [it.id, 0]));
  for (let i = 0; i < Math.max(0, items.length - 1); i += 1) {
    let changed = false;
    edges.forEach((edge) => {
      if (!layer.has(edge.from) || !layer.has(edge.to)) return;
      const next = layer.get(edge.from) + 1;
      if (next > layer.get(edge.to)) {
        layer.set(edge.to, next);
        changed = true;
      }
    });
    if (!changed) break;
  }

  // 按层级分列，同层节点纵向居中排列
  const columns = [];
  items.forEach((it) => {
    const l = layer.get(it.id) || 0;
    if (!columns[l]) columns[l] = [];
    columns[l].push(it);
  });
  const maxLayer = Math.max(0, ...items.map((it) => layer.get(it.id) || 0));
  const maxRows = columns.reduce((max, col) => Math.max(max, col ? col.length : 0), 1);
  const W = Math.max(W_MIN, padX * 2 + maxLayer * colGap);
  const H = Math.max(H_MIN, padY * 2 + (maxRows - 1) * rowGap);
  const left = (W - maxLayer * colGap) / 2;

  const positions = new Map();
  columns.forEach((col, l) => {
    if (!col) return;
    const colHeight = (col.length - 1) * rowGap;
    const top = (H - colHeight) / 2;
    col.forEach((it, rowIndex) => {
      positions.set(it.id, { x: left + l * colGap, y: top + rowIndex * rowGap });
    });
  });

  const PIPE_HALF = 4;
  const completedNodes = new Set();
  if (run.state === 'running' || run.state === 'error' || run.state === 'done') {
    completedNodes.add(USER_INPUT);
  }
  Object.entries(run.nodeStatus).forEach(([nid, st]) => {
    if (st === 'done') completedNodes.add(nid);
  });
  if (run.state === 'done') completedNodes.add(SHOW_USER);
  const edgeStateOf = (edge) => {
    if (run.state === 'done') return 'done';
    if (run.state === 'running') {
      if (run.activeNodeId && edge.to === run.activeNodeId
        && (edge.from === USER_INPUT || completedNodes.has(edge.from))) return 'flow';
      if (completedNodes.has(edge.from) && completedNodes.has(edge.to)) return 'done';
      return 'idle';
    }
    if (run.state === 'error') {
      if (completedNodes.has(edge.from) && completedNodes.has(edge.to)) return 'done';
      return 'idle';
    }
    return 'idle';
  };
  const bubbleSVG = (radius, text, kind) => {
    const textWidth = Array.from(text).reduce((w, ch) => w + (/[\x00-\xff]/.test(ch) ? 6.4 : 10.8), 0);
    const width = Math.max(56, textWidth + 20);
    const height = 22;
    const x = -width / 2;
    const y = -radius - 14 - height;
    return `
      <g class="node-bubble bubble-${kind}">
        <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${width.toFixed(1)}" height="${height}" rx="11"/>
        <text x="0" y="${(y + height / 2 + 0.5).toFixed(1)}" text-anchor="middle" dominant-baseline="central">${esc(text)}</text>
      </g>`;
  };
  const edgeDefs = [];
  const edgeEls = edges.map((edge, index) => {
    const a = positions.get(edge.from);
    const b = positions.get(edge.to);
    if (!a || !b) return '';
    const ra = (itemMap.get(edge.from) || {}).kind === 'terminal' ? RADIUS.terminal : RADIUS.node;
    const rb = (itemMap.get(edge.to) || {}).kind === 'terminal' ? RADIUS.terminal : RADIUS.node;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const dist = Math.hypot(dx, dy) || 1;
    const ux = dx / dist;
    const uy = dy / dist;
    // 直线细管道：沿线方向从节点边缘出发，法线方向做柔和圆柱渐变
    const startX = a.x + ux * (ra + 0.5);
    const startY = a.y + uy * (ra + 0.5);
    const endX = b.x - ux * (rb + 0.5);
    const endY = b.y - uy * (rb + 0.5);
    const nx = -uy;
    const ny = ux;
    const midX = (startX + endX) / 2;
    const midY = (startY + endY) / 2;
    const gradId = `pipe-grad-${index}`;
    edgeDefs.push(`
        <linearGradient id="${gradId}" gradientUnits="userSpaceOnUse"
          x1="${(midX - nx * PIPE_HALF).toFixed(1)}" y1="${(midY - ny * PIPE_HALF).toFixed(1)}"
          x2="${(midX + nx * PIPE_HALF).toFixed(1)}" y2="${(midY + ny * PIPE_HALF).toFixed(1)}">
          <stop offset="0" stop-color="#191712"/>
          <stop offset="0.24" stop-color="#6e5f3e"/>
          <stop offset="0.46" stop-color="#c6ab76"/>
          <stop offset="0.56" stop-color="#e9d4a3"/>
          <stop offset="0.7" stop-color="#b79c68"/>
          <stop offset="0.88" stop-color="#514329"/>
          <stop offset="1" stop-color="#15130f"/>
        </linearGradient>`);
    const hl = Boolean(selectedNodeId) && (edge.from === selectedNodeId || edge.to === selectedNodeId);
    const edgeState = edgeStateOf(edge);
    const d = `M ${startX.toFixed(1)} ${startY.toFixed(1)} L ${endX.toFixed(1)} ${endY.toFixed(1)}`;
    return `
      <g class="edge-group state-${edgeState}" data-from="${esc(edge.from)}" data-to="${esc(edge.to)}">
        <path class="pipe-casing" d="${d}"/>
        <path class="pipe-body ${hl ? 'hl' : ''}" d="${d}" stroke="url(#${gradId})"/>
      </g>`;
  }).join('');

  const nodeEls = items.map((it) => {
    const pos = positions.get(it.id);
    if (!pos) return '';
    const active = selectedNodeId === it.id;
    const radius = RADIUS[it.kind];
    let nodeState = '';
    let bubble = '';
    let titleText = `${it.id} · ${it.label}`;
    if (it.kind === 'terminal' && it.id === USER_INPUT) {
      if (run.state === 'awaiting_input') {
        nodeState = 'state-waiting';
        bubble = bubbleSVG(radius, '待输入 · 阻塞中', 'waiting');
        titleText = '点击输入';
      }
    } else if (it.kind === 'terminal' && it.id === SHOW_USER) {
      if (run.state === 'done') {
        nodeState = 'state-ready';
        bubble = bubbleSVG(radius, '待接收 · 运行完毕', 'ready');
        titleText = '点击查看结果';
      }
    } else {
      const st = run.nodeStatus[it.id];
      if (st === 'running') {
        nodeState = 'state-running';
        bubble = bubbleSVG(radius, '运行中', 'running');
      } else if (st === 'error') {
        nodeState = 'state-error';
        bubble = bubbleSVG(radius, '运行失败', 'error');
      } else if (st === 'done') {
        nodeState = 'state-done';
        if (run.state !== 'done') bubble = bubbleSVG(radius, '已完成', 'done');
      }
    }
    const stateClass = nodeState ? ` ${nodeState}` : '';
    if (it.kind === 'terminal') {
      return `
        <g class="node terminal ${active ? 'active' : ''}${stateClass}" data-action="select-node" data-id="${esc(it.id)}" transform="translate(${pos.x.toFixed(1)}, ${pos.y.toFixed(1)})">
          <title>${esc(titleText)}</title>
          <circle class="node-circle" r="${radius}"/>
          <text class="node-role" x="0" y="0" text-anchor="middle" dominant-baseline="central">${esc(it.label)}</text>
          ${bubble}
        </g>`;
    }
    const chars = Array.from(it.label);
    const shortLabel = chars.length > 5 ? `${chars.slice(0, 4).join('')}…` : chars.join('');
    return `
      <g class="node graph-node ${active ? 'active' : ''}${stateClass}" data-action="select-node" data-id="${esc(it.id)}" data-node-id="${esc(it.id)}" transform="translate(${pos.x.toFixed(1)}, ${pos.y.toFixed(1)})">
        <title>${esc(it.id)} · ${esc(it.label)}（双击进入节点页面）</title>
        <circle class="node-circle" r="${radius}"/>
        <circle class="node-ring" r="${radius - 5}"/>
        <text class="node-index" x="0" y="-15" text-anchor="middle">${esc(it.id)}</text>
        <text class="node-role" x="0" y="8" text-anchor="middle" dominant-baseline="central">${esc(shortLabel)}</text>
        ${bubble}
      </g>`;
  }).join('');

  return `
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="工作流拓扑图">
      <defs>
        ${edgeDefs.join('')}
      </defs>
      <g>${edgeEls}</g>
      <g>${nodeEls}</g>
    </svg>`;
}

function applyGraphSelection() {
  document.querySelectorAll('.graph-wrap .node').forEach((nodeEl) => {
    nodeEl.classList.toggle('active', nodeEl.dataset.id === selectedNodeId);
  });
  document.querySelectorAll('.edge-group').forEach((group) => {
    const hl = Boolean(selectedNodeId)
      && (group.dataset.from === selectedNodeId || group.dataset.to === selectedNodeId);
    const path = group.querySelector('.pipe-body');
    if (path) path.classList.toggle('hl', hl);
  });
}

function openNodePage(id) {
  if (!state.workflow.some((n) => n.id === id)) return;
  selectedNodeId = id;
  nodePageId = id;
  render();
}

function nodePageHTML(node) {
  const member = state.members.find((m) => m.role === node.memberId);
  const nodePrompts = (node.nodePromptIds || [])
    .map((pid) => ({ id: pid, content: promptContent(pid) }))
    .filter((p) => p.content);
  const inbound = [
    ...(node.from === USER_INPUT ? ['用户输入'] : []),
    ...state.workflow.filter((n) => n.to === node.id).map((n) => n.id),
  ];
  const outbound = [
    ...state.workflow.filter((n) => n.from === node.id).map((n) => n.id),
    ...(node.to === SHOW_USER ? ['展示给用户'] : []),
  ];
  const budget = Number.isInteger(node.taskMaxTokens) && node.taskMaxTokens > 0 ? node.taskMaxTokens : 10000;
  const toolRounds = Number.isInteger(node.toolMaxRounds) && node.toolMaxRounds > 0 ? node.toolMaxRounds : 8;
  const selectedTools = Array.isArray(node.toolNames) ? node.toolNames : [];
  const memberOptions = state.members.map((m) =>
    `<option value="${esc(m.role)}" ${m.role === node.memberId ? 'selected' : ''}>${esc(m.role)}</option>`
  ).join('');
  const otherNodes = state.workflow.filter((n) => n.id !== node.id);
  const fromOptions = [
    `<option value="" ${!node.from ? 'selected' : ''}>无（作为起点）</option>`,
    `<option value="${USER_INPUT}" ${node.from === USER_INPUT ? 'selected' : ''}>用户输入</option>`,
    ...otherNodes.map((n) => `<option value="${esc(n.id)}" ${node.from === n.id ? 'selected' : ''}>${esc(n.id)} · ${esc(n.memberId)}</option>`),
  ].join('');
  const toOptions = [
    `<option value="" ${!node.to ? 'selected' : ''}>无（作为终点）</option>`,
    `<option value="${SHOW_USER}" ${node.to === SHOW_USER ? 'selected' : ''}>展示给用户</option>`,
    ...otherNodes.map((n) => `<option value="${esc(n.id)}" ${node.to === n.id ? 'selected' : ''}>${esc(n.id)} · ${esc(n.memberId)}</option>`),
  ].join('');
  return `
    <div class="node-page">
      <section class="panel node-card">
        <div class="node-page-head">
          <div>
            <div class="section-label">NODE <span class="count">${esc(node.id)}</span></div>
            <h2 class="panel-title serif">${esc(node.memberId)}</h2>
            <div class="node-page-model">模型 ${esc(member ? member.modelId : '成员已不存在')} · 预算 ${esc(budget)} tokens · 工具 ${selectedTools.length} 个</div>
          </div>
        </div>
        <form id="node-config-form" class="form-stack" data-id="${esc(node.id)}" autocomplete="off">
          <div class="node-config-row">
            <label class="field">
              <span class="field-label">成员 MEMBER</span>
              <select class="input" name="memberId" required>${memberOptions}</select>
            </label>
            <label class="field">
              <span class="field-label">起点 FROM</span>
              <select class="input" name="from">${fromOptions}</select>
            </label>
            <label class="field">
              <span class="field-label">终点 TO</span>
              <select class="input" name="to">${toOptions}</select>
            </label>
          </div>
          <div class="node-budget-row">
            <label class="field node-budget-field">
              <span class="field-label">任务最大token预算 MAX TOKENS</span>
              <input class="input" name="taskMaxTokens" type="number" min="1" step="1" required value="${esc(budget)}">
            </label>
            <label class="field node-budget-field">
              <span class="field-label">工具最大轮数 TOOL ROUNDS</span>
              <input class="input" name="toolMaxRounds" type="number" min="1" step="1" required value="${esc(toolRounds)}">
            </label>
            <div class="node-config-actions">
              <button type="submit" class="btn btn-gold btn-sm">保存节点配置</button>
            </div>
          </div>
          <div class="node-tools-block">
            <span class="field-label">工具 TOOLS</span>
            ${toolOptionsHTML(selectedTools)}
            <span class="field-hint">工具由服务端注册表提供；节点绑定工具后运行时进入对话-工具循环，直到模型给出最终回复。</span>
          </div>
        </form>
        <div class="node-prompt-block">
          <span class="field-label">任务提示词 NODE PROMPTS</span>
          ${nodePrompts.length
            ? `<div class="node-prompt-list">${nodePrompts.map((p) => `
                <div class="node-prompt-item">
                  <div class="node-prompt-content">${esc(p.content)}</div>
                  <button type="button" class="icon-btn" data-action="remove-node-prompt" data-id="${esc(node.id)}" data-prompt-id="${esc(p.id)}" title="从该节点移除">移除</button>
                </div>`).join('')}</div>`
            : '<div class="field-hint">暂无任务提示词</div>'}
          <div class="node-prompt-add">
            <label class="field">
              <span class="field-label">添加任务提示词 ADD PROMPT</span>
              <textarea class="input compact" id="node-prompt-input" rows="3"
                        placeholder="输入新的任务提示词..."></textarea>
            </label>
            <div class="node-prompt-add-actions">
              <button type="button" class="btn btn-gold btn-sm" data-action="add-node-prompt" data-id="${esc(node.id)}">添加</button>
            </div>
          </div>
        </div>
        <div class="node-links">
          <div class="node-link-row">${inbound.length ? `上游节点：${inbound.map(esc).join('、')}` : '无节点指向该节点'}</div>
          <div class="node-link-row">${outbound.length ? `下游节点：${outbound.map(esc).join('、')}` : '该节点未指向其他节点'}</div>
        </div>
      </section>
    </div>`;
}

function openNodeModal() {
  if (!state.members.length) {
    toast('请先在「成员管理」中创建成员', 'error');
    switchView('members');
    return;
  }
  const beforeIds = new Set(state.workflow.map((n) => n.id));
  const memberOptions = state.members.map((m) =>
    `<option value="${esc(m.role)}">${esc(m.role)}</option>`
  ).join('');
  const fromOptions = [
    `<option value="">无（作为起点）</option>`,
    `<option value="${USER_INPUT}">用户输入</option>`,
    ...state.workflow.map((n) => `<option value="${esc(n.id)}">${esc(n.id)} · ${esc(n.memberId)}</option>`),
  ].join('');
  const toOptions = [
    `<option value="">无（作为终点）</option>`,
    `<option value="${SHOW_USER}">展示给用户</option>`,
    ...state.workflow.map((n) => `<option value="${esc(n.id)}">${esc(n.id)} · ${esc(n.memberId)}</option>`),
  ].join('');

  const overlay = showModal({
    kicker: 'NEW NODE',
    title: '新增节点',
    wide: true,
    contentHTML: `
      <form id="modal-form" class="form-stack" autocomplete="off">
        <label class="field">
          <span class="field-label">成员 MEMBER</span>
          <select class="input" name="memberId" required>${memberOptions}</select>
        </label>
        <div class="conn-form-row">
          <label class="field">
            <span class="field-label">起点 FROM</span>
            <select class="input" name="from">${fromOptions}</select>
          </label>
          <div class="conn-arrow">→</div>
          <label class="field">
            <span class="field-label">终点 TO</span>
            <select class="input" name="to">${toOptions}</select>
          </label>
        </div>
        <label class="field">
          <span class="field-label">任务最大token预算 MAX TOKENS</span>
          <input class="input" name="taskMaxTokens" type="number" min="1" step="1" required value="10000">
        </label>
        <label class="field">
          <span class="field-label">工具最大轮数 TOOL ROUNDS</span>
          <input class="input" name="toolMaxRounds" type="number" min="1" step="1" required value="8">
        </label>
        <div class="node-tools-block">
          <span class="field-label">工具 TOOLS</span>
          ${toolOptionsHTML([])}
        </div>
        <label class="field">
          <span class="field-label">添加任务提示词 ADD PROMPT</span>
          <textarea class="input compact" name="nodePromptContent" rows="3"
                    placeholder="可选：输入任务提示词..."></textarea>
        </label>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" data-modal-close>取消</button>
          <button type="submit" class="btn btn-gold">添加节点</button>
        </div>
      </form>`,
  });
  const form = overlay.querySelector('#modal-form');
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const budgetRaw = form.elements.taskMaxTokens.value.trim();
    const budget = Number(budgetRaw);
    if (!budgetRaw || !Number.isInteger(budget) || budget <= 0) {
      toast('任务最大token预算必须是正整数', 'error');
      return;
    }
    const roundsRaw = form.elements.toolMaxRounds.value.trim();
    const rounds = Number(roundsRaw);
    if (!roundsRaw || !Number.isInteger(rounds) || rounds <= 0) {
      toast('工具最大轮数必须是正整数', 'error');
      return;
    }
    const payload = {
      memberId: form.elements.memberId.value,
      from: form.elements.from.value,
      to: form.elements.to.value,
      taskMaxTokens: budget,
      toolMaxRounds: rounds,
      toolNames: Array.from(form.querySelectorAll('input[name="toolNames"]:checked')).map((el) => el.value),
      nodePromptContent: form.elements.nodePromptContent.value,
    };
    const submitBtn = form.querySelector('button[type="submit"]');
    submitBtn.disabled = true;
    const ok = await mutate('POST', '/api/workflow', payload, '节点已添加');
    if (ok) {
      closeModal();
      const fresh = state.workflow.find((n) => !beforeIds.has(n.id));
      if (fresh) openNodePage(fresh.id);
    } else {
      submitBtn.disabled = false;
    }
  });
}

async function handleDeleteNode(id) {
  const node = state.workflow.find((n) => n.id === id);
  if (!node) return;
  const refs = state.workflow
    .filter((n) => n.id !== id && (n.from === id || n.to === id))
    .map((n) => n.id);
  if (refs.length) {
    toast(`节点正被节点 ${refs.join('、')} 引用，请先调整工作流`, 'error');
    return;
  }
  const ok = await confirmDialog({
    title: '删除节点',
    message: `确认删除节点「${node.id} · ${node.memberId}」？`,
  });
  if (ok) await mutate('DELETE', `/api/workflow/${encodeURIComponent(id)}`, undefined, '节点已删除');
}

function resetRunState() {
  run.state = 'idle';
  run.runId = null;
  run.live = null;
  run.activeNodeId = null;
  run.nodeStatus = {};
  run.toolEvents = {};
  run.order = [];
  run.doneCount = 0;
  run.total = 0;
  run.result = null;
}

function startRunFlow() {
  clearErrorToasts();
  if (!state.workflow.length) {
    toast('工作流中尚无节点，请先添加节点', 'error');
    return;
  }
  if (run.state === 'running') return;
  resetRunState();
  if (!workflowUsesUserInput()) {
    // 未连接 UserInput：不弹输入框，源节点直接以空输入运行
    selectedNodeId = null;
    render();
    runWorkflowStream('');
    return;
  }
  run.state = 'awaiting_input';
  selectedNodeId = USER_INPUT;
  render();
  openUserInputModal();
}

function openUserInputModal() {
  clearErrorToasts();
  const overlay = showModal({
    kicker: 'USER INPUT',
    title: '用户输入',
    wide: true,
    contentHTML: `
      <form id="modal-form" class="form-stack" autocomplete="off">
        <label class="field">
          <span class="field-label">输入提示词 USER INPUT</span>
          <textarea class="input" name="input" required rows="5"
                    placeholder="输入交给工作流的任务或问题..."></textarea>
          <span class="field-hint">依次执行 ${state.workflow.length} 个节点</span>
        </label>
        <div class="modal-actions">
          <button type="button" class="btn btn-ghost" data-modal-close>取消</button>
          <button type="submit" class="btn btn-gold" id="run-submit">发送</button>
        </div>
      </form>`,
  });
  const form = overlay.querySelector('#modal-form');
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const input = form.elements.input.value.trim();
    if (!input) {
      toast('输入提示词不能为空', 'error');
      return;
    }
    closeModal();
    runWorkflowStream(input);
  });
}

function handleRunEvent(event) {
  if (!event || typeof event !== 'object') return;
  switch (event.type) {
    case 'start':
      run.runId = event.runId || null;
      run.order = Array.isArray(event.order) ? event.order : [];
      run.total = Number(event.total) || run.order.length || state.workflow.length;
      run.live = {
        runId: run.runId,
        startedAt: event.startedAt || new Date().toISOString(),
        endedAt: null,
        status: 'running',
        input: event.input || '',
        output: '',
        error: '',
        events: [],
      };
      scheduleRender();
      break;
    case 'run_event': {
      const item = event.event;
      if (run.live && item && typeof item === 'object') {
        run.live.events.push(item);
        scheduleLiveUpdate();
      }
      break;
    }
    case 'node_start':
      run.activeNodeId = event.id;
      run.nodeStatus[event.id] = 'running';
      if (event.total) run.total = Number(event.total);
      scheduleRender();
      break;
    case 'node_tool_call':
      if (event.id) {
        if (!Array.isArray(run.toolEvents[event.id])) run.toolEvents[event.id] = [];
        run.toolEvents[event.id].push({
          round: event.round,
          callId: event.callId,
          name: event.name,
          arguments: event.arguments || '',
          result: '',
          ok: null,
          latencyMs: 0,
        });
        scheduleLiveUpdate();
      }
      break;
    case 'node_tool_result':
      if (event.id) {
        if (!Array.isArray(run.toolEvents[event.id])) run.toolEvents[event.id] = [];
        const list = run.toolEvents[event.id];
        let entry = list.find((item) => item.callId && item.callId === event.callId);
        if (!entry) {
          entry = {
            round: event.round, callId: event.callId, name: event.name,
            arguments: '', result: '', ok: null, latencyMs: 0,
          };
          list.push(entry);
        }
        entry.result = event.result || '';
        entry.ok = event.ok !== false;
        entry.error = event.error || '';
        entry.latencyMs = Number(event.latencyMs || 0);
        scheduleLiveUpdate();
      }
      break;
    case 'node_done':
      run.nodeStatus[event.id] = 'done';
      if (event.index) run.doneCount = Number(event.index);
      if (event.total) run.total = Number(event.total);
      run.activeNodeId = null;
      scheduleRender();
      break;
    case 'node_error':
      run.nodeStatus[event.id] = 'error';
      run.activeNodeId = null;
      scheduleRender();
      break;
    case 'error':
      if (run.live) {
        run.live.status = 'failed';
        run.live.error = event.error || '运行失败';
        run.live.endedAt = run.live.endedAt || new Date().toISOString();
      }
      run.state = 'error';
      run.activeNodeId = null;
      scheduleRender();
      toast(event.error || '工作流运行失败', 'error');
      finishLiveRun();
      break;
    case 'done':
      if (run.live) {
        run.live.status = 'success';
        run.live.output = event.output || '';
        run.live.endedAt = event.endedAt || new Date().toISOString();
      }
      run.state = 'done';
      run.activeNodeId = null;
      run.result = {
        ok: true,
        runId: event.runId || run.runId,
        output: event.output || '',
        steps: Array.isArray(event.steps) ? event.steps : [],
      };
      run.total = run.result.steps.length || run.total;
      run.doneCount = run.total;
      scheduleRender();
      finishLiveRun();
      // 连接了 ShowUser 时才弹框向页面输出结果
      if (workflowUsesShowUser() && run.result) showRunResult(run.result);
      break;
    default:
      break;
  }
}

async function runWorkflowStream(input) {
  run.state = 'running';
  run.live = null;
  run.activeNodeId = null;
  run.nodeStatus = {};
  run.toolEvents = {};
  run.order = [];
  run.doneCount = 0;
  run.total = state.workflow.length;
  run.result = null;
  render();
  setSync('syncing');
  let res;
  try {
    res = await fetch('/api/workflow/run/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ input }),
    });
  } catch {
    setSync('error');
    run.state = 'error';
    render();
    toast('无法连接服务器，请确认服务已启动', 'error');
    return;
  }
  if (!res.ok) {
    let message = `请求失败 (${res.status})`;
    try {
      const data = await res.json();
      if (data && data.error) message = data.error;
    } catch {
      // 保留默认错误提示
    }
    setSync('ok');
    run.state = 'error';
    run.activeNodeId = null;
    render();
    toast(message, 'error');
    return;
  }
  try {
    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    const consume = (line) => {
      const text = line.trim();
      if (!text) return;
      let event;
      try {
        event = JSON.parse(text);
      } catch {
        return;
      }
      handleRunEvent(event);
    };
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx = buffer.indexOf('\n');
      while (idx >= 0) {
        consume(buffer.slice(0, idx));
        buffer = buffer.slice(idx + 1);
        idx = buffer.indexOf('\n');
      }
    }
    buffer += decoder.decode();
    consume(buffer);
    setSync('ok');
  } catch (err) {
    setSync('ok');
    run.state = 'error';
    run.activeNodeId = null;
    render();
    toast(err.message || '工作流运行中断', 'error');
  }
}

function showRunResult(result) {
  const steps = Array.isArray(result.steps) ? result.steps : [];
  const stepHTML = steps.length
    ? `<div class="run-list">${steps.map((step) => `
        <article class="run-item">
          <div class="run-head">
            <span class="run-index">${esc(step.id)} · ${esc(step.memberId || '')}</span>
            <span class="run-index">${Number(step.latencyMs || 0)} ms</span>
          </div>
          <div class="run-block">
            <span class="field-label">输出提示词 OUTPUT</span>
            <div class="run-text run-output">${esc(step.outputPrompt || '')}</div>
          </div>
          ${toolTraceHTML(step.toolCalls)}
        </article>`).join('')}</div>`
    : '<div class="field-hint">该工作流未产生节点输出。</div>';
  showModal({
    kicker: 'RUN COMPLETE',
    title: '运行完成',
    wide: true,
    contentHTML: `
      <div class="form-stack">
        ${result.runId ? `<div class="run-meta-item"><span class="field-label">RUN ID</span><span class="run-meta-value mono">${esc(result.runId)}</span></div>` : ''}
        <div class="run-block">
          <span class="field-label">最终输出 SHOW USER</span>
          <div class="run-text run-output">${esc(result.output || '')}</div>
        </div>
        <div class="run-block">
          <span class="field-label">执行步骤 STEPS · ${String(steps.length).padStart(2, '0')}</span>
          ${stepHTML}
        </div>
      </div>`,
    footerHTML: `
      <div class="modal-actions">
        <button type="button" class="btn btn-gold" data-modal-close>完成</button>
      </div>`,
  });
}

/* ---------- node page inline config ---------- */
document.addEventListener('submit', async (e) => {
  const form = e.target;
  if (!form || form.id !== 'node-config-form') return;
  e.preventDefault();
  const budgetRaw = form.elements.taskMaxTokens.value.trim();
  const budget = Number(budgetRaw);
  if (!budgetRaw || !Number.isInteger(budget) || budget <= 0) {
    toast('任务最大token预算必须是正整数', 'error');
    return;
  }
  const roundsRaw = form.elements.toolMaxRounds.value.trim();
  const rounds = Number(roundsRaw);
  if (!roundsRaw || !Number.isInteger(rounds) || rounds <= 0) {
    toast('工具最大轮数必须是正整数', 'error');
    return;
  }
  const id = form.dataset.id;
  const payload = {
    memberId: form.elements.memberId.value,
    from: form.elements.from.value,
    to: form.elements.to.value,
    taskMaxTokens: budget,
    toolMaxRounds: rounds,
    toolNames: Array.from(form.querySelectorAll('input[name="toolNames"]:checked')).map((el) => el.value),
  };
  const submitBtn = form.querySelector('button[type="submit"]');
  if (submitBtn) submitBtn.disabled = true;
  const ok = await mutate('PUT', `/api/workflow/${encodeURIComponent(id)}`, payload, '节点配置已保存');
  if (!ok && submitBtn && submitBtn.isConnected) submitBtn.disabled = false;
});

/* ---------- global click delegation ---------- */
document.addEventListener('click', async (e) => {
  const navBtn = e.target.closest('[data-view]');
  if (navBtn) {
    switchView(navBtn.dataset.view);
    return;
  }
  const el = e.target.closest('[data-action]');
  if (!el) return;
  const action = el.dataset.action;

  switch (action) {
    case 'add-model':
      openModelModal(null);
      break;
    case 'edit-model': {
      const model = state.models.find((m) => m.name === el.dataset.name);
      if (model) openModelModal(model);
      break;
    }
    case 'delete-model':
      await handleDeleteModel(el.dataset.name);
      break;
    case 'toggle-key': {
      const name = el.dataset.name;
      if (revealedKeys.has(name)) revealedKeys.delete(name);
      else revealedKeys.add(name);
      renderView();
      break;
    }
    case 'add-prompt':
      openPromptModal(null);
      break;
    case 'edit-prompt': {
      const prompt = state.prompts.find((p) => p.id === el.dataset.id);
      if (prompt) openPromptModal(prompt);
      break;
    }
    case 'delete-prompt':
      await handleDeletePrompt(el.dataset.id);
      break;
    case 'copy-id':
      await copyText(el.dataset.id, '提示词 ID 已复制');
      break;
    case 'add-member':
      openMemberModal(null);
      break;
    case 'edit-member': {
      const member = state.members.find((m) => m.role === el.dataset.role);
      if (member) openMemberModal(member);
      break;
    }
    case 'delete-member':
      await handleDeleteMember(el.dataset.role);
      break;
    case 'goto-view':
      switchView(el.dataset.target);
      break;
    case 'select-node': {
      const id = el.dataset.id;
      if (id === USER_INPUT && run.state === 'awaiting_input') {
        selectedNodeId = USER_INPUT;
        applyGraphSelection();
        openUserInputModal();
        break;
      }
      if (id === SHOW_USER && run.state === 'done') {
        selectedNodeId = SHOW_USER;
        applyGraphSelection();
        if (run.result) showRunResult(run.result);
        break;
      }
      selectedNodeId = selectedNodeId === id ? null : id;
      applyGraphSelection();
      break;
    }
    case 'add-node':
      openNodeModal();
      break;
    case 'open-node-page':
      openNodePage(el.dataset.id);
      break;
    case 'add-node-prompt': {
      const id = el.dataset.id;
      const input = document.getElementById('node-prompt-input');
      const content = input ? input.value.trim() : '';
      if (!content) {
        toast('请输入任务提示词内容', 'error');
        break;
      }
      el.disabled = true;
      const ok = await mutate('PUT', `/api/workflow/${encodeURIComponent(id)}`, { nodePromptContent: content }, '任务提示词已添加');
      if (!ok && el.isConnected) el.disabled = false;
      break;
    }
    case 'remove-node-prompt': {
      const id = el.dataset.id;
      const pid = el.dataset.promptId;
      const node = state.workflow.find((n) => n.id === id);
      if (!node) break;
      const remaining = (node.nodePromptIds || []).filter((x) => x !== pid);
      el.disabled = true;
      const ok = await mutate('PUT', `/api/workflow/${encodeURIComponent(id)}`, { nodePromptIds: remaining }, '已移除任务提示词');
      if (!ok && el.isConnected) el.disabled = false;
      break;
    }
    case 'delete-node':
      await handleDeleteNode(el.dataset.id);
      break;
    case 'close-node-page':
      nodePageId = null;
      render();
      break;
    case 'run-workflow':
      startRunFlow();
      break;
    case 'open-run':
      await openRunDetail(el.dataset.runId);
      break;
    case 'refresh-runs':
      await refreshRuns();
      render();
      break;
    default:
      break;
  }
});

document.addEventListener('dblclick', (e) => {
  const nodeEl = e.target.closest('.graph-node[data-node-id]');
  if (!nodeEl) return;
  openNodePage(nodeEl.dataset.nodeId);
});

/* ---------- boot ---------- */
async function init() {
  currentView = viewFromHash();
  try {
    const data = await api('GET', '/api/state');
    applyState(data);
    await Promise.all([refreshRuns(), loadTools()]);
    render();
  } catch (err) {
    toast(err.message, 'error');
    render();
  }
}

init();
