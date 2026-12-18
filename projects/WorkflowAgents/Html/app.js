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
let batchState = null;
const run = {
  state: 'idle', // idle | awaiting_input | running | done | error | cancelled
  runId: null,
  live: null, // 当前运行的本地实时记录（与服务端 runs 合并展示）
  nodeStatus: {},
  reused: new Set(), // 续跑时沿用旧输出快照的节点 ID
  toolEvents: {},
  order: [],
  doneCount: 0,
  total: 0,
  result: null,
};

const detailView = {
  type: 'all',
  node: 'all',
  search: '',
  errorsOnly: false,
  groupByNode: false,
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

// 兼容旧数据：连接字段统一为数组
function asLinks(value) {
  if (!value) return [];
  if (Array.isArray(value)) return value.filter((item) => typeof item === 'string' && item);
  return typeof value === 'string' ? [value] : [];
}

function linkOptionsHTML(name, options, selected) {
  const chosen = new Set(asLinks(selected));
  if (!options.length) return '<div class="field-hint">暂无可选连接</div>';
  return `<div class="link-options">${options.map((opt) => `
    <label class="link-option">
      <input type="checkbox" name="${esc(name)}" value="${esc(opt.value)}" ${chosen.has(opt.value) ? 'checked' : ''}>
      <span>${esc(opt.label)}</span>
    </label>`).join('')}</div>`;
}

function checkedLinkValues(form, name) {
  return Array.from(form.querySelectorAll(`input[name="${name}"]:checked`)).map((el) => el.value);
}

function workflowUsesUserInput() {
  return state.workflow.some((n) => asLinks(n.from).includes(USER_INPUT));
}

function workflowUsesShowUser() {
  return state.workflow.some((n) => asLinks(n.to).includes(SHOW_USER));
}

/* ---------- run history ---------- */
function runStatusLabel(status) {
  if (status === 'success') return '成功';
  if (status === 'failed') return '失败';
  if (status === 'cancelled') return '已取消';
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
    const cancelled = status === 'cancelled';
    const failed = status === 'failed' || cancelled;
    const preview = cancelled
      ? compactText(run.error || '运行已取消', 56)
      : failed
        ? compactText(`失败：${run.error || '运行失败'}`, 56)
        : compactText(run.output || run.input || '（无内容）', 56);
    const kindPrefix = run.kind === 'node-rerun'
      ? `[重跑 ${run.rerunNodeId || ''}] `
      : (run.resumedFrom ? '[续跑] ' : '');
    const batchPrefix = run.batchId
      ? `[批次 ${run.batchName || run.batchId} #${run.batchIndex || 1}/${run.batchTotal || '?'}] `
      : '';
    const previewText = `${batchPrefix}${kindPrefix}${preview}`;
    const steps = Array.isArray(run.events) ? run.events.length : 0;
    const meta = `${formatDateTime(run.startedAt)} · ${status === 'running' ? '进行中' : `${(runDurationMs(run) / 1000).toFixed(1)} s`} · ${steps} 步`;
    return `
      <div class="conn-item run-history-item${failed ? ' is-error' : ''}" data-action="open-run" data-run-id="${esc(run.runId || '')}">
        <div class="run-history-head">
          <span class="conn-id">${esc(run.runId || '')}</span>
          <span class="run-status" data-status="${esc(status)}">${esc(runStatusLabel(status))}</span>
        </div>
        <div class="run-history-meta">${esc(meta)}</div>
        <div class="run-history-preview" title="${esc(previewText)}">${esc(previewText)}</div>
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
          <span class="run-summary-preview">${esc(event.nodeId || '')} · ${esc(event.memberId || '')} · ROUND ${esc(event.round ?? 1)}${Number(event.iteration) > 1 ? ` · ITER ${esc(event.iteration)}` : ''} · ${esc(event.model || '')}</span>
          <span class="run-summary-meta">${ok ? 'OK' : 'FAILED'}${Number(event.attempt) > 1 ? ` · TRY ${esc(event.attempt)}` : ''} · ${Number(event.latencyMs || 0)} ms</span>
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

function runNodeIdsInOrder(runRecord) {
  const snapshots = (runRecord && runRecord.nodeOutputs) || {};
  const snapIds = Object.keys(snapshots);
  const ordered = state.workflow.map((n) => n.id).filter((id) => snapIds.includes(id));
  const extras = snapIds.filter((id) => !ordered.includes(id));
  return [...ordered, ...extras];
}

function canRerunNode(runRecord, nodeId) {
  if (!runRecord || !runRecord.runId || runRecord.status === 'running') return false;
  const node = state.workflow.find((n) => n.id === nodeId);
  if (!node) return false;
  const snapshots = runRecord.nodeOutputs || {};
  const upstream = asLinks(node.from).filter((ref) => ref !== USER_INPUT && ref !== SHOW_USER);
  return upstream.every((src) => Object.prototype.hasOwnProperty.call(snapshots, src));
}

function resetDetailView() {
  detailView.type = 'all';
  detailView.node = 'all';
  detailView.search = '';
  detailView.errorsOnly = false;
  detailView.groupByNode = false;
}

function runEventHaystack(event) {
  if (!event || typeof event !== 'object') return '';
  const parts = [
    event.type, event.nodeId, event.memberId, event.model, event.name,
    event.error, event.output, event.reasoning,
  ];
  if (event.input !== undefined) {
    parts.push(typeof event.input === 'string' ? event.input : JSON.stringify(event.input));
  }
  if (event.round !== undefined) parts.push(`round ${event.round}`);
  if (event.iteration !== undefined) parts.push(`iter ${event.iteration}`);
  if (event.attempt !== undefined) parts.push(`try ${event.attempt}`);
  return parts.filter((p) => p !== undefined && p !== null && p !== '').join(' ').toLowerCase();
}

function filteredRunEvents(events) {
  const keyword = detailView.search.trim().toLowerCase();
  return events.filter((ev) => {
    if (!ev || typeof ev !== 'object') return false;
    if (detailView.type !== 'all' && ev.type !== detailView.type) return false;
    if (detailView.node !== 'all' && ev.nodeId !== detailView.node) return false;
    if (detailView.errorsOnly && ev.ok !== false) return false;
    if (keyword && !runEventHaystack(ev).includes(keyword)) return false;
    return true;
  });
}

function timelineRegionHTML(runRecord, events) {
  const filtered = filteredRunEvents(events);
  if (!events.length) return '<div class="field-hint">本次运行暂无调用记录。</div>';
  if (!filtered.length) return '<div class="field-hint">没有符合筛选条件的事件。</div>';
  if (!detailView.groupByNode) {
    return `<div class="run-list">${filtered.map(runEventHTML).join('')}</div>`;
  }
  const nodeOrder = [];
  events.forEach((ev) => {
    if (ev && ev.nodeId && !nodeOrder.includes(ev.nodeId)) nodeOrder.push(ev.nodeId);
  });
  const wfOrder = state.workflow.map((n) => n.id).filter((id) => nodeOrder.includes(id));
  const orderedNodes = [...wfOrder, ...nodeOrder.filter((id) => !wfOrder.includes(id))];
  const groups = new Map();
  filtered.forEach((ev) => {
    const key = ev.nodeId || '（未知节点）';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(ev);
  });
  const keys = [...groups.keys()].sort((a, b) => {
    const ia = orderedNodes.indexOf(a);
    const ib = orderedNodes.indexOf(b);
    return (ia === -1 ? 999 : ia) - (ib === -1 ? 999 : ib);
  });
  return `<div class="timeline-groups">${keys.map((key) => {
    const list = groups.get(key);
    const errCount = list.filter((ev) => ev.ok === false).length;
    const member = list[0] && list[0].memberId ? list[0].memberId : '';
    return `
      <details class="timeline-group" open>
        <summary class="timeline-group-head">
          <span class="run-index">${esc(key)}${member ? ` · ${esc(member)}` : ''}</span>
          <span class="run-summary-meta">${list.length} 条${errCount ? ` · ${errCount} 失败` : ''}</span>
        </summary>
        <div class="timeline-group-body"><div class="run-list">${list.map(runEventHTML).join('')}</div></div>
      </details>`;
  }).join('')}</div>`;
}

function refreshRunTimeline() {
  if (!detailRunId || !activeModal) return;
  const record = displayRuns().find((item) => item.runId === detailRunId);
  const region = activeModal.querySelector('#run-timeline-region');
  if (!record || !region) return;
  const rawEvents = Array.isArray(record.events) ? record.events : [];
  const events = rawEvents.slice().sort((a, b) => Number((a && a.seq) || 0) - Number((b && b.seq) || 0));
  region.innerHTML = timelineRegionHTML(record, events);
  const count = activeModal.querySelector('.timeline-count');
  if (count) {
    const filtered = filteredRunEvents(events);
    count.textContent = `时间线 TIMELINE · ${String(filtered.length).padStart(2, '0')}/${String(events.length).padStart(2, '0')}`;
  }
}

function currentDetailRecord() {
  if (!detailRunId) return null;
  return displayRuns().find((item) => item.runId === detailRunId) || null;
}

function safeCodeBlock(text) {
  const value = String(text ?? '');
  const fence = value.includes('```') ? '````' : '```';
  return `${fence}text\n${value}\n${fence}`;
}

function messagePlainText(messages) {
  if (!Array.isArray(messages)) return String(messages ?? '');
  return messages.map((m) => {
    const role = String((m && m.role) || 'unknown').toUpperCase();
    const calls = Array.isArray(m && m.tool_calls) ? m.tool_calls : [];
    const callText = calls.map((call) => `tool_call ${call && call.function ? call.function.name : ''}(${call && call.function ? call.function.arguments : ''})`).join('\n');
    const content = [m && m.content != null ? String(m.content) : '', callText].filter(Boolean).join('\n');
    return `[${role}]\n${content || '（空）'}`;
  }).join('\n\n');
}

function buildRunReportMarkdown(record) {
  const events = (Array.isArray(record.events) ? record.events : [])
    .slice().sort((a, b) => Number((a && a.seq) || 0) - Number((b && b.seq) || 0));
  const steps = Array.isArray(record.steps) ? record.steps : [];
  const snapshots = record.nodeOutputs && typeof record.nodeOutputs === 'object' ? record.nodeOutputs : {};
  const skipped = steps.filter((s) => s && s.skipped);
  const reusedIds = new Set(Array.isArray(record.reusedNodeIds) ? record.reusedNodeIds : []);
  const workflowById = new Map(state.workflow.map((n) => [n.id, n]));
  const status = record.status || 'running';
  const sumLatencyMs = events.reduce((sum, ev) => sum + Number((ev && ev.latencyMs) || 0), 0);
  const lines = [];
  lines.push(`# 运行报告 · ${record.runId || '（未知）'}`, '');
  lines.push('## 概要', '', '| 项目 | 值 |', '| --- | --- |');
  lines.push(`| 状态 | ${runStatusLabel(status)} (${status}) |`);
  const kindLabel = record.kind === 'node-rerun'
    ? `节点重跑 · ${record.rerunNodeId || ''}`
    : (record.resumedFrom ? `续跑（来源 ${record.resumedFrom}）` : '工作流运行');
  lines.push(`| 记录类型 | ${kindLabel} |`);
  lines.push(`| 开始时间 | ${formatDateTime(record.startedAt)} |`);
  lines.push(`| 结束时间 | ${formatDateTime(record.endedAt)} |`);
  lines.push(`| 总耗时 | ${(runDurationMs(record) / 1000).toFixed(2)} s |`);
  lines.push(`| 事件数 | ${events.length} |`);
  lines.push(`| 累计调用耗时 | ${(sumLatencyMs / 1000).toFixed(2)} s |`);
  if (record.sourceRunId) lines.push(`| 来源运行 | ${record.sourceRunId} |`);
  lines.push('', '### 运行输入', '', safeCodeBlock(record.input || ''), '');
  if (status === 'failed' || status === 'cancelled') {
    lines.push(`### ${status === 'cancelled' ? '取消原因' : '错误信息'}`, '', safeCodeBlock(record.error || '运行失败'), '');
  } else {
    lines.push('### 最终输出', '', safeCodeBlock(record.output || ''), '');
  }
  const snapIds = runNodeIdsInOrder(record);
  lines.push(`## 节点输出快照（${snapIds.length}）`, '');
  if (!snapIds.length) lines.push('（无节点输出快照）', '');
  snapIds.forEach((nid) => {
    const node = workflowById.get(nid);
    const member = node ? `${node.label || node.memberId}（${node.memberId}）` : '已删除节点';
    lines.push(`### ${nid} · ${member}${reusedIds.has(nid) ? ' · 复用' : ''}`, '', safeCodeBlock(snapshots[nid] ?? ''), '');
  });
  if (skipped.length) {
    lines.push(`## 已跳过节点（${skipped.length}）`, '');
    skipped.forEach((s) => lines.push(`- ${s.id} · ${s.memberId || ''}：${s.reason || '条件分支未命中'}`));
    lines.push('');
  }
  lines.push(`## 时间线（${events.length}）`, '');
  if (!events.length) lines.push('（无调用记录）', '');
  events.forEach((ev) => {
    const seq = String(ev.seq ?? '').padStart(2, '0');
    const kind = ev.type === 'model_call' ? 'MODEL' : 'TOOL';
    const flags = [];
    if (ev.ok === false) flags.push('FAILED');
    if (Number(ev.round) > 1) flags.push(`ROUND ${ev.round}`);
    if (Number(ev.iteration) > 1) flags.push(`ITER ${ev.iteration}`);
    if (Number(ev.attempt) > 1) flags.push(`TRY ${ev.attempt}`);
    lines.push(`### #${seq} · ${kind} · ${ev.nodeId || ''} · ${ev.memberId || ''}${flags.length ? ` · ${flags.join(' · ')}` : ''}`, '');
    lines.push(`- 时间：${ev.at || '—'} · 耗时：${Number(ev.latencyMs || 0)} ms · 状态：${ev.ok === false ? '失败' : '成功'}`);
    if (ev.type === 'model_call') {
      lines.push(`- 模型：${ev.model || ''}`, '');
      lines.push('**输入消息**', '', safeCodeBlock(messagePlainText(ev.input)), '');
      lines.push('**思考**', '', safeCodeBlock(ev.reasoning || '（无）'), '');
      lines.push('**输出**', '', safeCodeBlock(ev.output || '（无）'), '');
    } else {
      lines.push(`- 工具：${ev.name || ''}`, '', '**参数**', '', safeCodeBlock(ev.input || ''), '', '**输出**', '', safeCodeBlock(ev.output || ''), '');
    }
    if (ev.ok === false && ev.error) lines.push(`- 错误：${ev.error}`, '');
  });
  return lines.join('\n');
}

function downloadTextFile(filename, content, mime) {
  const blob = new Blob([content], { type: mime || 'text/plain;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/* ---------- batch run ---------- */
function openBatchModal() {
  if (!state.workflow.length) {
    toast('工作流中尚无节点，请先添加节点', 'error');
    return;
  }
  if (run.state === 'running') {
    toast('当前有工作流正在运行，请等待完成', 'error');
    return;
  }
  batchState = null;
  showModal({
    kicker: 'BATCH RUN',
    title: '批量运行',
    wide: true,
    contentHTML: `
      <div class="form-stack">
        <label class="field">
          <span class="field-label">批次名称 BATCH NAME（可选）</span>
          <input class="input" id="batch-name" maxlength="40" placeholder="留空自动命名，例如：回归测试 12-18">
        </label>
        <label class="field">
          <span class="field-label">输入列表 INPUTS（每行一条）</span>
          <textarea class="input import-json-area" id="batch-inputs" rows="8" placeholder="每行一条用户输入；也可粘贴 JSON 字符串数组，如 [&quot;输入A&quot;, &quot;输入B&quot;]"></textarea>
        </label>
        <div class="field-hint">最多 50 条，按顺序逐条运行当前工作流；单条失败不会中断后续输入；每条结果都会写入运行历史并标注批次。</div>
        <div id="batch-progress"></div>
      </div>`,
    footerHTML: `
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" data-modal-close>关闭</button>
        <button type="button" class="btn btn-gold" data-action="start-batch">开始批量运行</button>
      </div>`,
  });
}

function parseBatchInputs(text) {
  const trimmed = String(text || '').trim();
  if (!trimmed) return [];
  if (trimmed.startsWith('[')) {
    try {
      const parsed = JSON.parse(trimmed);
      if (Array.isArray(parsed)) {
        return parsed.map((item) => String(item ?? '').trim()).filter(Boolean);
      }
    } catch {
      // 非法 JSON 时回退到按行解析
    }
  }
  return trimmed.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
}

function batchStatusLabel(status) {
  return status === 'success' ? '成功'
    : status === 'failed' ? '失败'
      : status === 'cancelled' ? '已取消'
        : status === 'running' ? '运行中' : '等待中';
}

function batchStatusKind(status) {
  return status === 'success' ? 'success'
    : status === 'failed' ? 'failed'
      : status === 'cancelled' ? 'cancelled'
        : status === 'running' ? 'running' : 'skipped';
}

function batchProgressHTML() {
  const items = batchState ? batchState.items : [];
  const result = batchState ? batchState.result : null;
  const doneCount = items.filter((item) => ['success', 'failed', 'cancelled'].includes(item.status)).length;
  const rows = items.map((item) => `
    <article class="batch-item" data-status="${esc(item.status)}">
      <div class="batch-item-head">
        <span class="batch-index">#${String(item.index).padStart(2, '0')}</span>
        <span class="run-status" data-status="${batchStatusKind(item.status)}">${esc(batchStatusLabel(item.status))}</span>
        ${item.latencyMs ? `<span class="batch-latency">${esc(item.latencyMs)} ms</span>` : ''}
        ${item.runId ? `<span class="batch-runid mono">${esc(item.runId)}</span>` : ''}
      </div>
      <div class="batch-block"><span class="field-label">输入 INPUT</span><div class="batch-text">${esc(item.input || '')}</div></div>
      ${item.output ? `<div class="batch-block"><span class="field-label">输出 OUTPUT</span><div class="batch-text">${esc(item.output)}</div></div>` : ''}
      ${item.error ? `<div class="batch-block"><span class="field-label">错误 ERROR</span><div class="batch-text batch-error-text">${esc(item.error)}</div></div>` : ''}
    </article>`).join('');
  const exportBar = result ? `
    <div class="batch-export-bar">
      <button type="button" class="btn btn-ghost btn-sm" data-action="copy-batch-md">复制 Markdown</button>
      <button type="button" class="btn btn-ghost btn-sm" data-action="export-batch-md">导出 Markdown</button>
      <button type="button" class="btn btn-ghost btn-sm" data-action="export-batch-json">导出 JSON</button>
    </div>` : '';
  return `
    <div class="batch-progress">
      <div class="batch-summary">
        <span class="section-label">BATCH · ${esc(result ? result.name || '' : '运行中')}</span>
        <span class="batch-summary-text">${result
          ? `共 ${esc(result.total)} 条 · 成功 ${esc(result.succeeded)} · 失败 ${esc(result.failed)} · 取消 ${esc(result.cancelled ?? 0)}`
          : `进度 ${doneCount} / ${items.length}`}</span>
      </div>
      ${exportBar}
      <div class="batch-list">${rows}</div>
    </div>`;
}

function refreshBatchProgress() {
  const progress = document.getElementById('batch-progress');
  if (!progress || !batchState) return;
  progress.innerHTML = batchProgressHTML();
}

function restoreBatchStartButton() {
  const btn = document.querySelector('[data-action="start-batch"]');
  if (btn) btn.disabled = false;
}

function handleBatchEvent(event) {
  if (!event || !batchState) return;
  if (event.type === 'item_start') {
    const item = batchState.items[event.index - 1];
    if (item) item.status = 'running';
    refreshBatchProgress();
  } else if (event.type === 'item_done') {
    const item = batchState.items[event.index - 1];
    if (item) {
      item.status = event.status || 'success';
      item.runId = event.runId || '';
      item.output = event.output || '';
      item.error = event.error || '';
      item.latencyMs = event.latencyMs || 0;
    }
    refreshBatchProgress();
  } else if (event.type === 'batch_done') {
    batchState.result = event;
    refreshBatchProgress();
    restoreBatchStartButton();
    setSync('ok');
    if (event.error) {
      toast(event.error, 'error');
    } else {
      toast(`批量运行完成：成功 ${event.succeeded || 0} / ${event.total || 0}，失败 ${event.failed || 0}`,
        event.failed ? 'error' : 'ok');
    }
    refreshRuns().then(() => render()).catch(() => {});
  } else if (event.type === 'error') {
    toast(event.error || '批量运行失败', 'error');
    restoreBatchStartButton();
  }
}

async function startBatchRun(inputs, name) {
  batchState = {
    result: null,
    items: inputs.map((text, index) => ({
      index: index + 1, input: text, status: 'pending',
      runId: '', output: '', error: '', latencyMs: 0,
    })),
  };
  refreshBatchProgress();
  setSync('syncing');
  let res;
  try {
    res = await fetch('/api/workflow/batch/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ inputs, name }),
    });
  } catch {
    setSync('error');
    toast('无法连接服务器，请确认服务已启动', 'error');
    restoreBatchStartButton();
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
    toast(message, 'error');
    restoreBatchStartButton();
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
      handleBatchEvent(event);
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
    toast(err.message || '批量运行中断', 'error');
    restoreBatchStartButton();
  }
}

function buildBatchReportMarkdown(batch) {
  const items = Array.isArray(batch && batch.items) ? batch.items : [];
  const cell = (value) => String(value ?? '').replace(/\|/g, '\\|').replace(/\r?\n/g, '<br>').slice(0, 200);
  const lines = [
    '# 批量运行报告',
    '',
    `- 批次：${batch.name || ''}`,
    `- 批次 ID：${batch.batchId || ''}`,
    `- 开始时间：${formatDateTime(batch.startedAt)}`,
    `- 结束时间：${formatDateTime(batch.endedAt)}`,
    `- 输入条数：${batch.total ?? items.length}`,
    `- 成功：${batch.succeeded ?? 0}，失败：${batch.failed ?? 0}，取消：${batch.cancelled ?? 0}`,
    '',
    '## 输入汇总',
    '',
    '| # | 状态 | 耗时(ms) | 输入 | 输出或错误 |',
    '|---|---|---|---|---|',
  ];
  items.forEach((item) => {
    lines.push(`| ${item.index} | ${batchStatusLabel(item.status)} | ${item.latencyMs || 0} | ${cell(item.input)} | ${cell(item.error || item.output)} |`);
  });
  lines.push('');
  items.forEach((item) => {
    lines.push(`## #${String(item.index).padStart(2, '0')} · ${batchStatusLabel(item.status)}`, '');
    lines.push('**输入**', '', safeCodeBlock(item.input || ''), '');
    if (item.status === 'success') {
      lines.push('**输出**', '', safeCodeBlock(item.output || ''), '');
    } else {
      lines.push('**错误**', '', safeCodeBlock(item.error || '未知错误'), '');
    }
    if (item.runId) lines.push(`- 运行 ID：${item.runId}`, '');
  });
  return lines.join('\n');
}

/* ---------- run diff ---------- */
function nodeStepMap(record) {
  const map = new Map();
  (Array.isArray(record && record.steps) ? record.steps : []).forEach((step) => {
    if (step && step.id) map.set(step.id, step);
  });
  return map;
}

function diffNodeOrder(a, b) {
  const ids = [];
  state.workflow.forEach((node) => {
    if (node && node.id && !ids.includes(node.id)) ids.push(node.id);
  });
  [a, b].forEach((record) => {
    (Array.isArray(record && record.steps) ? record.steps : []).forEach((step) => {
      if (step && step.id && !ids.includes(step.id)) ids.push(step.id);
    });
  });
  return ids;
}

function diffStepState(step) {
  if (!step) return 'missing';
  if (step.skipped) return 'skipped';
  return 'ok';
}

function diffStepLabel(step, stateName) {
  if (stateName === 'skipped') return '已跳过';
  if (stateName === 'missing') return '未执行';
  return '输出';
}

function diffStepOutput(step) {
  if (!step) return '（未执行）';
  if (step.skipped) return '（已跳过）';
  return step.outputPrompt || '';
}

function diffRunsHTML(a, b) {
  if (!a || !b) return '<div class="field-hint">请选择两条运行记录</div>';
  const mapA = nodeStepMap(a);
  const mapB = nodeStepMap(b);
  const ids = diffNodeOrder(a, b);
  const changedNodes = [];
  const cards = ids.map((id) => {
    const sa = mapA.get(id);
    const sb = mapB.get(id);
    const stateA = diffStepState(sa);
    const stateB = diffStepState(sb);
    const outA = diffStepOutput(sa);
    const outB = diffStepOutput(sb);
    const same = outA === outB && stateA === stateB;
    const latencyA = sa && !sa.skipped ? Number(sa.latencyMs || 0) : null;
    const latencyB = sb && !sb.skipped ? Number(sb.latencyMs || 0) : null;
    const delta = latencyA !== null && latencyB !== null ? latencyB - latencyA : null;
    if (!same) changedNodes.push(id);
    return `
      <article class="diff-node${same ? '' : ' is-changed'}">
        <div class="diff-node-head">
          <span class="conn-id">${esc(id)}</span>
          <span class="diff-badge">${same ? '未变化' : '有差异'}</span>
          <span class="diff-latency">${latencyA !== null ? `${latencyA} ms` : '—'} → ${latencyB !== null ? `${latencyB} ms` : '—'}${delta !== null ? `（${delta >= 0 ? '+' : ''}${delta} ms）` : ''}</span>
        </div>
        ${sa && sb && (sa.inputPrompt || '') !== (sb.inputPrompt || '') ? '<div class="diff-input-note">输入提示词不同</div>' : ''}
        <div class="diff-cols">
          <div class="diff-col">
            <span class="field-label">A · ${esc(diffStepLabel(sa, stateA))}</span>
            <pre class="run-msg-content">${esc(outA)}</pre>
          </div>
          <div class="diff-col">
            <span class="field-label">B · ${esc(diffStepLabel(sb, stateB))}</span>
            <pre class="run-msg-content">${esc(outB)}</pre>
          </div>
        </div>
      </article>`;
  }).join('');
  const sameFinal = (a.output || '') === (b.output || '');
  return `
    <div class="diff-summary">
      <div class="diff-summary-item"><span class="field-label">A · ${esc(a.runId || '')}</span><span>${esc(runStatusLabel(a.status))} · ${(runDurationMs(a) / 1000).toFixed(2)} s · ${esc(a.batchName || '单次运行')}</span></div>
      <div class="diff-summary-item"><span class="field-label">B · ${esc(b.runId || '')}</span><span>${esc(runStatusLabel(b.status))} · ${(runDurationMs(b) / 1000).toFixed(2)} s · ${esc(b.batchName || '单次运行')}</span></div>
      <div class="diff-summary-text">节点差异 ${changedNodes.length} / ${ids.length}${changedNodes.length ? `：${esc(changedNodes.join('、'))}` : '（完全一致）'} · 最终输出${sameFinal ? '一致' : '不同'}</div>
    </div>
    <div class="diff-final">
      <span class="field-label">最终输出对比 FINAL OUTPUT</span>
      <div class="diff-cols">
        <div class="diff-col"><span class="field-label">A</span><div class="run-text run-output">${esc(a.output || '')}</div></div>
        <div class="diff-col"><span class="field-label">B</span><div class="run-text run-output">${esc(b.output || '')}</div></div>
      </div>
    </div>
    <div class="diff-node-list">${cards || '<div class="field-hint">两条记录均无节点步骤</div>'}</div>`;
}

function buildDiffMarkdown(a, b) {
  if (!a || !b) return '# 运行对比\n\n（未选择运行记录）\n';
  const lines = [
    '# 运行对比报告', '',
    `- 基准运行 A：${a.runId || ''}（${runStatusLabel(a.status)}，${a.batchName || '单次运行'}）`,
    `- 对比运行 B：${b.runId || ''}（${runStatusLabel(b.status)}，${b.batchName || '单次运行'}）`,
    `- 输入 A：${(a.input || '').replace(/\r?\n/g, ' ')}`,
    `- 输入 B：${(b.input || '').replace(/\r?\n/g, ' ')}`,
    '', '## 最终输出', '',
    '### A', '', safeCodeBlock(a.output || ''), '',
    '### B', '', safeCodeBlock(b.output || ''), '',
    '## 节点输出对比', '',
  ];
  const mapA = nodeStepMap(a);
  const mapB = nodeStepMap(b);
  diffNodeOrder(a, b).forEach((id) => {
    const sa = mapA.get(id);
    const sb = mapB.get(id);
    const outA = diffStepOutput(sa);
    const outB = diffStepOutput(sb);
    lines.push(`### ${id} · ${outA === outB ? '未变化' : '有差异'}`, '');
    lines.push('**A**', '', safeCodeBlock(outA), '');
    lines.push('**B**', '', safeCodeBlock(outB), '');
  });
  return lines.join('\n');
}

function currentDiffPair() {
  const aId = document.getElementById('diff-run-a') ? document.getElementById('diff-run-a').value : '';
  const bId = document.getElementById('diff-run-b') ? document.getElementById('diff-run-b').value : '';
  const runs = Array.isArray(state.runs) ? state.runs : [];
  return {
    a: runs.find((item) => item.runId === aId),
    b: runs.find((item) => item.runId === bId),
  };
}

async function openDiffModal() {
  let data;
  try {
    data = await api('GET', '/api/log');
  } catch (err) {
    toast(err.message, 'error');
    return;
  }
  state.runs = data && Array.isArray(data.runs) ? data.runs : [];
  const runs = state.runs.slice().reverse();
  if (runs.length < 2) {
    showModal({
      kicker: 'RUN DIFF',
      title: '运行对比',
      wide: true,
      contentHTML: '<div class="field-hint">至少需要两条运行记录才能对比，请先运行工作流或执行批量运行。</div>',
      footerHTML: '<div class="modal-actions"><button type="button" class="btn btn-ghost" data-modal-close>关闭</button></div>',
    });
    return;
  }
  const optionHTML = (run) => `<option value="${esc(run.runId)}">${esc(run.runId)} · ${esc(runStatusLabel(run.status))}${run.batchName ? ` · ${esc(run.batchName)}` : ''}${run.input ? ` · ${esc(compactText(run.input, 20))}` : ''}</option>`;
  const defA = runs[0].runId;
  const defB = runs[1].runId;
  const selectRun = (id, selectedId) => runs.map((run) => {
    const text = `${run.runId} · ${runStatusLabel(run.status)}${run.batchName ? ` · ${run.batchName}` : ''}${run.input ? ` · ${compactText(run.input, 20)}` : ''}`;
    return `<option value="${esc(run.runId)}" ${run.runId === selectedId ? 'selected' : ''}>${esc(text)}</option>`;
  }).join('');
  showModal({
    kicker: 'RUN DIFF',
    title: '运行对比',
    wide: true,
    contentHTML: `
      <div class="form-stack">
        <div class="diff-select-row">
          <label class="field">
            <span class="field-label">基准运行 A</span>
            <select class="input" id="diff-run-a">${selectRun('a', defA)}</select>
          </label>
          <label class="field">
            <span class="field-label">对比运行 B</span>
            <select class="input" id="diff-run-b">${selectRun('b', defB)}</select>
          </label>
          <button type="button" class="btn btn-gold btn-sm" data-action="compute-diff">对比</button>
        </div>
        <div id="diff-result">${diffRunsHTML(runs[0], runs[1])}</div>
      </div>`,
    footerHTML: `
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" data-action="copy-diff-md">复制对比 Markdown</button>
        <button type="button" class="btn btn-ghost" data-action="export-diff-md">导出 Markdown</button>
        <button type="button" class="btn btn-ghost" data-modal-close>关闭</button>
      </div>`,
  });
}

/* ---------- templates / versions / import-export ---------- */
function renderTemplatesModal(data) {
  const templates = Array.isArray(data && data.templates) ? data.templates : [];
  const listHTML = templates.length ? templates.map((tpl) => `
    <article class="tpl-item">
      <div class="tpl-item-main">
        <div class="tpl-item-top">
          <span class="tpl-name">${esc(tpl.name || '')}</span>
          ${tpl.builtin ? '<span class="tpl-tag">内置</span>' : ''}
          <span class="tpl-meta">${esc(tpl.nodeCount || 0)} 个节点${tpl.createdAt ? ` · ${esc(formatDateTime(tpl.createdAt))}` : ''}</span>
        </div>
        <div class="tpl-desc">${esc(tpl.description || '（无说明）')}</div>
      </div>
      <div class="tpl-actions">
        <button type="button" class="btn btn-gold btn-sm" data-action="apply-template" data-id="${esc(tpl.id)}" data-name="${esc(tpl.name || '')}">套用</button>
        ${tpl.builtin ? '' : `<button type="button" class="icon-btn" data-action="delete-template" data-id="${esc(tpl.id)}">删除</button>`}
      </div>
    </article>`).join('') : '<div class="field-hint">暂无模板，可将当前工作流保存为模板。</div>';
  showModal({
    kicker: 'TEMPLATES',
    title: '工作流模板库',
    wide: true,
    contentHTML: `
      <div class="form-stack">
        <div class="tpl-save-row">
          <input class="input" id="tpl-name-input" maxlength="40" placeholder="模板名称，例如：双人评审流程">
          <input class="input" id="tpl-desc-input" maxlength="200" placeholder="模板说明（可选）">
          <button type="button" class="btn btn-ghost" data-action="save-template">保存当前工作流为模板</button>
        </div>
        <div class="tpl-list">${listHTML}</div>
      </div>`,
    footerHTML: `<div class="modal-actions"><button type="button" class="btn btn-ghost" data-modal-close>关闭</button></div>`,
  });
}

async function openTemplatesModal() {
  try {
    renderTemplatesModal(await api('GET', '/api/templates'));
  } catch (err) {
    toast(err.message, 'error');
  }
}

function renderVersionsModal(data) {
  const versions = Array.isArray(data && data.versions) ? data.versions : [];
  const listHTML = versions.length ? versions.map((ver) => `
    <article class="tpl-item">
      <div class="tpl-item-main">
        <div class="tpl-item-top">
          <span class="tpl-name">${esc(ver.name || '')}</span>
          ${ver.auto ? '<span class="tpl-tag tpl-tag-auto">自动</span>' : ''}
          <span class="tpl-meta">${esc(ver.nodeCount || 0)} 个节点 · ${esc(formatDateTime(ver.createdAt))}</span>
        </div>
      </div>
      <div class="tpl-actions">
        <button type="button" class="btn btn-gold btn-sm" data-action="rollback-version" data-id="${esc(ver.id)}"
                ${run.state === 'running' ? 'disabled' : ''}>回滚</button>
        <button type="button" class="icon-btn" data-action="delete-version" data-id="${esc(ver.id)}">删除</button>
      </div>
    </article>`).join('') : '<div class="field-hint">暂无版本快照，可点击上方按钮创建。</div>';
  showModal({
    kicker: 'VERSIONS',
    title: '版本快照',
    wide: true,
    contentHTML: `
      <div class="form-stack">
        <div class="tpl-save-row">
          <input class="input" id="version-name-input" maxlength="40" placeholder="快照名称（留空自动命名）">
          <button type="button" class="btn btn-ghost" data-action="create-version">创建当前工作流快照</button>
        </div>
        <div class="field-hint">最多保留最近 30 条快照；回滚前会自动保存当前工作流的「回滚前自动快照」。</div>
        <div class="tpl-list">${listHTML}</div>
      </div>`,
    footerHTML: `<div class="modal-actions"><button type="button" class="btn btn-ghost" data-modal-close>关闭</button></div>`,
  });
}

async function openVersionsModal() {
  try {
    renderVersionsModal(await api('GET', '/api/versions'));
  } catch (err) {
    toast(err.message, 'error');
  }
}

function bindJsonFileInput(root, inputSel, textareaSel) {
  const fileInput = root.querySelector(inputSel);
  const area = root.querySelector(textareaSel);
  if (!fileInput || !area) return;
  fileInput.addEventListener('change', () => {
    const file = fileInput.files && fileInput.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      area.value = String(reader.result || '');
      toast(`已读取文件：${file.name}`);
    };
    reader.onerror = () => toast('读取文件失败', 'error');
    reader.readAsText(file, 'utf-8');
  });
}

function openImportWorkflowModal() {
  const overlay = showModal({
    kicker: 'IMPORT WORKFLOW',
    title: '导入工作流 JSON',
    wide: true,
    contentHTML: `
      <div class="form-stack">
        <label class="field">
          <span class="field-label">选择 JSON 文件</span>
          <input class="input" type="file" id="import-workflow-file" accept=".json,application/json">
        </label>
        <label class="field">
          <span class="field-label">或粘贴 JSON 内容</span>
          <textarea class="input import-json-area" id="import-workflow-json" rows="12" placeholder='{"format":"workflow-agents.workflow","workflow":[ ... ]}'></textarea>
        </label>
        <div class="field-hint">支持导出文件、{"workflow":[...]}、{"nodes":[...]} 或节点数组；节点 ID 将重新编号，未引用的提示词会被忽略；导入前自动保存当前工作流快照。</div>
      </div>`,
    footerHTML: `
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" data-modal-close>取消</button>
        <button type="button" class="btn btn-gold" data-action="submit-import-workflow">导入流程</button>
      </div>`,
  });
  bindJsonFileInput(overlay, '#import-workflow-file', '#import-workflow-json');
}

function openImportNodeModal() {
  const overlay = showModal({
    kicker: 'IMPORT NODE',
    title: '导入节点 JSON',
    wide: true,
    contentHTML: `
      <div class="form-stack">
        <label class="field">
          <span class="field-label">选择 JSON 文件</span>
          <input class="input" type="file" id="import-node-file" accept=".json,application/json">
        </label>
        <label class="field">
          <span class="field-label">或粘贴 JSON 内容</span>
          <textarea class="input import-json-area" id="import-node-json" rows="12" placeholder='{"node":{"memberId":"成员角色","label":"节点标签","taskMaxTokens":10000,"loopCount":1}}'></textarea>
        </label>
        <div class="field-hint">仅导入节点配置（成员、任务提示词、预算、工具、重试、循环、标签），不复制上下游连接与分支规则；成员必须已存在，不存在的提示词会被忽略。</div>
      </div>`,
    footerHTML: `
      <div class="modal-actions">
        <button type="button" class="btn btn-ghost" data-modal-close>取消</button>
        <button type="button" class="btn btn-gold" data-action="submit-import-node">导入节点</button>
      </div>`,
  });
  bindJsonFileInput(overlay, '#import-node-file', '#import-node-json');
}

function parseJsonTextarea(selector, emptyMessage) {
  const area = document.querySelector(selector);
  const rawText = area ? area.value.trim() : '';
  if (!rawText) {
    toast(emptyMessage || '请输入 JSON 内容', 'error');
    return { ok: false };
  }
  try {
    return { ok: true, value: JSON.parse(rawText) };
  } catch {
    toast('JSON 解析失败，请检查内容格式', 'error');
    return { ok: false };
  }
}

function applyWorkflowReplacement(data, message) {
  applyState(data);
  resetRunState();
  selectedNodeId = null;
  nodePageId = null;
  closeModal();
  render();
  if (message) toast(message);
}

function runDetailBodyHTML(runRecord) {
  const rawEvents = Array.isArray(runRecord.events) ? runRecord.events : [];
  // 并行分支产生的事件按服务端 seq 排序，保证时间线稳定可读
  const events = rawEvents.slice().sort((a, b) => Number((a && a.seq) || 0) - Number((b && b.seq) || 0));
  const status = runRecord.status || 'running';
  const failed = status === 'failed' || status === 'cancelled';
  const timelineTotal = events.length;
  const timelineFiltered = filteredRunEvents(events);
  const timelineNodes = [];
  events.forEach((ev) => { if (ev && ev.nodeId && !timelineNodes.includes(ev.nodeId)) timelineNodes.push(ev.nodeId); });
  const sumLatencyMs = events.reduce((sum, ev) => sum + Number((ev && ev.latencyMs) || 0), 0);
  const snapshots = runRecord.nodeOutputs && typeof runRecord.nodeOutputs === 'object'
    ? runRecord.nodeOutputs : {};
  const snapshotIds = runNodeIdsInOrder(runRecord);
  const reusedIds = new Set(Array.isArray(runRecord.reusedNodeIds) ? runRecord.reusedNodeIds : []);
  const workflowById = new Map(state.workflow.map((n) => [n.id, n]));
  const snapshotHTML = snapshotIds.length ? `
        <div class="run-block">
          <span class="field-label">节点输出快照 NODE SNAPSHOTS · ${String(snapshotIds.length).padStart(2, '0')}</span>
          <div class="snapshot-list">${snapshotIds.map((nid) => {
            const node = workflowById.get(nid);
            const memberLabel = node ? `${node.id} · ${node.label || node.memberId}` : `${nid} · 已删除节点`;
            const output = String(snapshots[nid] ?? '');
            const canRerun = canRerunNode(runRecord, nid);
            const hint = !node
              ? '节点已从当前工作流删除，无法重跑'
              : (canRerun ? '使用该运行的上游输出快照单独重跑此节点' : '当前工作流缺少该节点的上游输出快照，无法重跑');
            return `
            <div class="snapshot-item">
              <div class="snapshot-head">
                <span class="snapshot-id">${esc(memberLabel)}</span>
                ${reusedIds.has(nid) ? '<span class="run-status" data-status="success">复用</span>' : ''}
                <button type="button" class="btn btn-ghost btn-sm snapshot-rerun" data-action="rerun-node"
                        data-run-id="${esc(runRecord.runId || '')}" data-id="${esc(nid)}"
                        ${canRerun ? '' : 'disabled'} title="${esc(hint)}">↻ 重跑此节点</button>
              </div>
              <div class="run-text run-output snapshot-output">${esc(output)}</div>
            </div>`;
          }).join('')}</div>
        </div>` : '';
  const skippedSteps = (Array.isArray(runRecord.steps) ? runRecord.steps : []).filter((s) => s && s.skipped);
  const skippedHTML = skippedSteps.length ? `
        <div class="run-block">
          <span class="field-label">已跳过节点 SKIPPED · ${String(skippedSteps.length).padStart(2, '0')}</span>
          <div class="snapshot-list">${skippedSteps.map((s) => `
            <div class="snapshot-item">
              <div class="snapshot-head">
                <span class="snapshot-id">${esc(s.id)} · ${esc(s.memberId || '')}</span>
                <span class="run-status" data-status="skipped">已跳过</span>
              </div>
              <div class="run-text run-muted">${esc(s.reason || '条件分支未命中')}</div>
            </div>`).join('')}</div>
        </div>` : '';
  const metaExtras = [];
  if (runRecord.kind === 'node-rerun') {
    metaExtras.push(`<div class="run-meta-item"><span class="field-label">记录类型 KIND</span><span class="run-meta-value">节点重跑 · ${esc(runRecord.rerunNodeId || '')}</span></div>`);
    if (runRecord.sourceRunId) {
      metaExtras.push(`<div class="run-meta-item"><span class="field-label">来源运行 SOURCE</span><span class="run-meta-value mono">${esc(runRecord.sourceRunId)}</span></div>`);
    }
  } else if (runRecord.resumedFrom) {
    metaExtras.push(`<div class="run-meta-item"><span class="field-label">续跑来源 RESUMED FROM</span><span class="run-meta-value mono">${esc(runRecord.resumedFrom)}</span></div>`);
  }
  return `
      <div class="form-stack">
        <div class="run-detail-meta">
          <div class="run-meta-item"><span class="field-label">RUN ID</span><span class="run-meta-value mono">${esc(runRecord.runId || '')}</span></div>
          <div class="run-meta-item"><span class="field-label">状态 STATUS</span><span><span class="run-status" data-status="${esc(status)}">${esc(runStatusLabel(status))}</span></span></div>
          <div class="run-meta-item"><span class="field-label">开始 STARTED</span><span class="run-meta-value">${esc(formatDateTime(runRecord.startedAt))}</span></div>
          <div class="run-meta-item"><span class="field-label">结束 ENDED</span><span class="run-meta-value">${esc(formatDateTime(runRecord.endedAt))}</span></div>
          <div class="run-meta-item"><span class="field-label">耗时 DURATION</span><span class="run-meta-value">${esc(status === 'running' ? '进行中' : `${(runDurationMs(runRecord) / 1000).toFixed(2)} s`)}</span></div>
          <div class="run-meta-item"><span class="field-label">调用数 EVENTS</span><span class="run-meta-value">${esc(events.length)}</span></div>
          <div class="run-meta-item"><span class="field-label">累计调用耗时 SUM</span><span class="run-meta-value">${esc((sumLatencyMs / 1000).toFixed(2))} s</span></div>
          ${metaExtras.join('')}
        </div>
        <div class="run-block">
          <span class="field-label">运行输入 INPUT</span>
          <div class="run-text">${esc(runRecord.input || '')}</div>
        </div>
        ${failed ? `
        <div class="run-block">
          <span class="field-label">${status === 'cancelled' ? '取消原因 CANCELLED' : '错误信息 ERROR'}</span>
          <div class="run-text run-error">${esc(runRecord.error || '运行失败')}</div>
        </div>` : `
        <div class="run-block">
          <span class="field-label">最终结果 OUTPUT</span>
          <div class="run-text run-output">${esc(runRecord.output || (status === 'running' ? '（运行中）' : '（无输出）'))}</div>
        </div>`}
        ${snapshotHTML}
        ${skippedHTML}
        <div class="run-block">
          <span class="field-label timeline-count">时间线 TIMELINE · ${String(timelineFiltered.length).padStart(2, '0')}/${String(timelineTotal).padStart(2, '0')}</span>
          <div class="timeline-toolbar">
            <select class="input timeline-filter" data-detail-filter="type">
              <option value="all" ${detailView.type === 'all' ? 'selected' : ''}>全部类型</option>
              <option value="model_call" ${detailView.type === 'model_call' ? 'selected' : ''}>MODEL</option>
              <option value="tool_call" ${detailView.type === 'tool_call' ? 'selected' : ''}>TOOL</option>
            </select>
            <select class="input timeline-filter" data-detail-filter="node">
              <option value="all" ${detailView.node === 'all' ? 'selected' : ''}>全部节点</option>
              ${timelineNodes.map((nid) => `<option value="${esc(nid)}" ${detailView.node === nid ? 'selected' : ''}>${esc(nid)}</option>`).join('')}
            </select>
            <input type="search" class="input timeline-search" data-detail-input="search"
                   placeholder="搜索节点/成员/模型/输入输出/错误…" value="${esc(detailView.search)}">
            <label class="timeline-check"><input type="checkbox" data-detail-toggle="errorsOnly" ${detailView.errorsOnly ? 'checked' : ''}><span>仅看错误</span></label>
            <label class="timeline-check"><input type="checkbox" data-detail-toggle="groupByNode" ${detailView.groupByNode ? 'checked' : ''}><span>按节点分组</span></label>
          </div>
          <div id="run-timeline-region">${timelineRegionHTML(runRecord, events)}</div>
        </div>
      </div>`;
}

function showRunDetail(runRecord) {
  resetDetailView();
  const resumable = runRecord.kind !== 'node-rerun'
    && ['failed', 'cancelled'].includes(runRecord.status || '')
    && Boolean(runRecord.runId);
  showModal({
    kicker: 'RUN DETAIL',
    title: '运行详情',
    wide: true,
    contentHTML: runDetailBodyHTML(runRecord),
    footerHTML: `
      <div class="modal-actions run-export-actions">
        ${resumable ? `<button type="button" class="btn btn-ghost" data-action="resume-run" data-run-id="${esc(runRecord.runId)}">↻ 继续运行</button>` : ''}
        <button type="button" class="btn btn-ghost" data-action="copy-run-md">复制 Markdown</button>
        <button type="button" class="btn btn-ghost" data-action="export-run-md">导出 Markdown</button>
        <button type="button" class="btn btn-ghost" data-action="export-run-json">导出 JSON</button>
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

function runningNodeIds() {
  return Object.keys(run.nodeStatus).filter((id) => run.nodeStatus[id] === 'running');
}

function doneNodeCount() {
  return Object.values(run.nodeStatus).filter((st) => st === 'done').length;
}

function runHUDHTML() {
  if (run.state === 'idle') return '';
  let status = '';
  let pct = 0;
  if (run.state === 'awaiting_input') {
    status = '待输入 · 等待用户输入';
  } else if (run.state === 'running') {
    const parts = runningNodeIds().map((id) => {
      const node = state.workflow.find((n) => n.id === id);
      const events = Array.isArray(run.toolEvents[id]) ? run.toolEvents[id] : [];
      const lastTool = events[events.length - 1];
      return `${id}${node ? ` ${node.memberId}` : ''}${lastTool ? ` · 工具 ${lastTool.name}` : ''}`;
    });
    status = parts.length ? `运行中 · ${parts.join(' ｜ ')}` : '运行中…';
    pct = run.total ? Math.round((doneNodeCount() / run.total) * 100) : 0;
  } else if (run.state === 'done') {
    status = '运行完毕';
    pct = 100;
  } else if (run.state === 'error' || run.state === 'cancelled') {
    status = run.state === 'cancelled' ? '已取消' : '运行失败';
    pct = run.total ? Math.round((doneNodeCount() / run.total) * 100) : 0;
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
    asLinks(node.from).forEach((ref) => {
      if (ref === USER_INPUT) addEdge(USER_INPUT, node.id);
      else if (nodeIds.has(ref)) addEdge(ref, node.id);
    });
    asLinks(node.to).forEach((ref) => {
      if (ref === SHOW_USER) addEdge(node.id, SHOW_USER);
      else if (nodeIds.has(ref)) addEdge(node.id, ref);
    });
  });
  return edges;
}

// 返回处于循环依赖中的节点 ID（无环时为空数组），用于保存前提示而非阻断保存
function workflowCycleNodeIds() {
  const ids = state.workflow.map((n) => n.id);
  const idSet = new Set(ids);
  const indegree = new Map(ids.map((id) => [id, 0]));
  const adjacency = new Map(ids.map((id) => [id, []]));
  workflowEdges().forEach((edge) => {
    if (!idSet.has(edge.from) || !idSet.has(edge.to)) return;
    adjacency.get(edge.from).push(edge.to);
    indegree.set(edge.to, indegree.get(edge.to) + 1);
  });
  const queue = ids.filter((id) => indegree.get(id) === 0);
  let visited = 0;
  while (queue.length) {
    const id = queue.shift();
    visited += 1;
    adjacency.get(id).forEach((nxt) => {
      const left = indegree.get(nxt) - 1;
      indegree.set(nxt, left);
      if (left === 0) queue.push(nxt);
    });
  }
  return visited === ids.length ? [] : ids.filter((id) => indegree.get(id) > 0);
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
  const cycleNodeIds = workflowCycleNodeIds();
  const hasCycle = cycleNodeIds.length > 0;
  const nodeList = state.workflow.length ? state.workflow.map((node) => {
    const fromLabels = asLinks(node.from).map(nodeRefLabel);
    const toLabels = asLinks(node.to).map(nodeRefLabel);
    const st = run.nodeStatus[node.id];
    const reusedHere = run.reused && run.reused.has(node.id);
    const statusText = st === 'running' ? '运行中'
      : st === 'done' ? (reusedHere && run.state === 'running' ? '复用' : '已完成')
        : st === 'error' ? '失败'
          : st === 'cancelled' ? '已取消'
            : st === 'skipped' ? '已跳过' : '';
    const statusKind = st === 'done' ? 'success'
      : st === 'error' ? 'failed'
        : st === 'cancelled' ? 'cancelled'
          : st === 'skipped' ? 'skipped' : 'running';
    const loopCount = Number.isInteger(node.loopCount) && node.loopCount > 1 ? node.loopCount : 0;
    const branchCount = Array.isArray(node.branchRules) ? node.branchRules.length : 0;
    return `
      <div class="conn-item node-item">
        <div class="node-item-main">
          <div class="node-item-top">
            <span class="conn-id">${esc(node.id)}</span>
            <span class="node-item-role">${esc(node.label || node.memberId)}</span>
            ${node.label ? `<span class="node-item-member">${esc(node.memberId)}</span>` : ''}
            ${statusText ? `<span class="run-status" data-status="${statusKind}" style="margin-left:auto">${statusText}</span>` : ''}
          </div>
          <div class="node-item-flow">${esc(fromLabels.length ? fromLabels.join('、') : '起点')} <span class="dash">→</span> ${esc(toLabels.length ? toLabels.join('、') : '终点')}${loopCount ? ` · 循环 ${loopCount} 次` : ''}${branchCount ? ` · 条件分支 ${branchCount} 条` : ''}</div>
        </div>
        <div class="node-item-actions">
          <button type="button" class="icon-btn" data-action="open-node-page" data-id="${esc(node.id)}">打开</button>
          <button type="button" class="icon-btn" data-action="copy-node" data-id="${esc(node.id)}" title="复制节点配置（不复制连接）">复制</button>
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
        ${hasCycle ? `<div class="graph-warning">⚠ 检测到循环依赖（${esc(cycleNodeIds.join('、'))}），请调整节点上下游连接后再运行。</div>` : ''}
        <div class="graph-wrap" data-run-state="${run.state}">
          ${state.workflow.length ? `
            <button type="button" class="btn btn-gold graph-run-btn" data-action="run-workflow"
                    ${run.state === 'running' || hasCycle ? 'disabled' : ''}>${run.state === 'running' ? '运行中…' : '▶ 运行工作流'}</button>
            ${run.state === 'running' ? '<button type="button" class="btn btn-ghost graph-cancel-btn" data-action="cancel-workflow">■ 取消运行</button>' : ''}
            ${(run.state === 'error' || run.state === 'cancelled') && run.runId ? `<button type="button" class="btn btn-ghost graph-resume-btn" data-action="resume-run" data-run-id="${esc(run.runId)}">↻ 继续运行</button>` : ''}
            ${runHUDHTML()}
            ${buildGraphSVG()}
          ` : '<div class="graph-empty-note">尚无节点 · 点击「新增节点」开始编排</div>'}
        </div>
        <div class="graph-legend">
          <span class="legend-item"><span class="legend-line"></span>消息流向</span>
          <span>多分支并行 · 单击高亮 · 双击进入节点页</span>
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
        <section class="panel side-card">
          <div class="side-head">
            <div class="section-label">TEMPLATES &amp; VERSIONS</div>
            <h2 class="side-title serif">模板与版本</h2>
          </div>
          <div class="wf-tools">
            <button type="button" class="btn btn-gold btn-sm" data-action="open-batch">批量运行</button>
            <button type="button" class="btn btn-ghost btn-sm" data-action="open-diff">运行对比</button>
            <button type="button" class="btn btn-ghost btn-sm" data-action="open-templates">模板库</button>
            <button type="button" class="btn btn-ghost btn-sm" data-action="open-versions">版本快照</button>
            <button type="button" class="btn btn-ghost btn-sm" data-action="export-workflow">导出流程</button>
            <button type="button" class="btn btn-ghost btn-sm" data-action="import-workflow">导入流程</button>
            <button type="button" class="btn btn-ghost btn-sm" data-action="import-node">导入节点</button>
          </div>
          <div class="field-hint">模板可保存/套用整套编排；套用、导入与回滚前会自动留存版本快照；导入节点只复制配置，不复制连接与分支规则。</div>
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

  const items = state.workflow.map((node) => ({ id: node.id, kind: 'node', label: node.label || node.memberId || '?' }));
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
  const runningIds = new Set(runningNodeIds());
  const edgeStateOf = (edge) => {
    if (run.state === 'done') return 'done';
    if (run.state === 'running') {
      if (runningIds.has(edge.to)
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
        <title>${esc(edge.from)} → ${esc(edge.to)}</title>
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
      } else if (st === 'cancelled') {
        nodeState = 'state-cancelled';
        bubble = bubbleSVG(radius, '已取消', 'cancelled');
      } else if (st === 'skipped') {
        nodeState = 'state-skipped';
        bubble = bubbleSVG(radius, '已跳过', 'skipped');
      } else if (st === 'done') {
        nodeState = 'state-done';
        const reused = run.reused && run.reused.has(it.id);
        if (run.state !== 'done') bubble = bubbleSVG(radius, reused ? '复用完成' : '已完成', 'done');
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
  const fromLinks = asLinks(node.from);
  const toLinks = asLinks(node.to);
  const incomingNodeIds = [];
  const outgoingNodeIds = [];
  state.workflow.forEach((other) => {
    if (other.id === node.id) return;
    if (fromLinks.includes(other.id) || asLinks(other.to).includes(node.id)) incomingNodeIds.push(other.id);
    if (toLinks.includes(other.id) || asLinks(other.from).includes(node.id)) outgoingNodeIds.push(other.id);
  });
  const inbound = [
    ...(fromLinks.includes(USER_INPUT) ? ['用户输入'] : []),
    ...incomingNodeIds,
  ];
  const outbound = [
    ...outgoingNodeIds,
    ...(toLinks.includes(SHOW_USER) ? ['展示给用户'] : []),
  ];
  const budget = Number.isInteger(node.taskMaxTokens) && node.taskMaxTokens > 0 ? node.taskMaxTokens : 10000;
  const toolRounds = Number.isInteger(node.toolMaxRounds) && node.toolMaxRounds > 0 ? node.toolMaxRounds : 8;
  const maxRetries = Number.isInteger(node.maxRetries) && node.maxRetries >= 0 ? node.maxRetries : 0;
  const loopCount = Number.isInteger(node.loopCount) && node.loopCount >= 1 ? node.loopCount : 1;
  const branchRules = Array.isArray(node.branchRules) ? node.branchRules : [];
  const ruleMap = new Map(branchRules.map((r) => [r && r.to, r]));
  const selectedTools = Array.isArray(node.toolNames) ? node.toolNames : [];
  const memberOptions = state.members.map((m) =>
    `<option value="${esc(m.role)}" ${m.role === node.memberId ? 'selected' : ''}>${esc(m.role)}</option>`
  ).join('');
  const otherNodes = state.workflow.filter((n) => n.id !== node.id);
  const fromChoices = [
    { value: USER_INPUT, label: '用户输入' },
    ...otherNodes.map((n) => ({ value: n.id, label: `${n.id} · ${n.memberId}` })),
  ];
  const toChoices = [
    ...otherNodes.map((n) => ({ value: n.id, label: `${n.id} · ${n.memberId}` })),
    { value: SHOW_USER, label: '展示给用户' },
  ];
  const branchRows = otherNodes.map((n) => {
    const rule = ruleMap.get(n.id);
    const enabled = Boolean(rule);
    const type = rule ? rule.type : 'keyword';
    const pattern = rule ? (rule.pattern || '') : '';
    return `
      <div class="branch-rule-row" data-target="${esc(n.id)}">
        <label class="branch-rule-enable">
          <input type="checkbox" name="branchEnabled" value="${esc(n.id)}" ${enabled ? 'checked' : ''}>
          <span>${esc(n.id)} · ${esc(n.label || n.memberId)}</span>
        </label>
        <select class="input branch-rule-type" name="branchType-${esc(n.id)}">
          <option value="keyword" ${type === 'keyword' ? 'selected' : ''}>关键词（| 分隔）</option>
          <option value="regex" ${type === 'regex' ? 'selected' : ''}>正则表达式</option>
          <option value="default" ${type === 'default' ? 'selected' : ''}>默认分支</option>
        </select>
        <input class="input branch-rule-pattern" name="branchPattern-${esc(n.id)}" value="${esc(pattern)}"
               maxlength="200" placeholder="匹配内容，如：通过|OK" ${type === 'default' ? 'disabled' : ''}>
      </div>`;
  }).join('');
  return `
    <div class="node-page">
      <section class="panel node-card">
        <div class="node-page-head">
          <div>
            <div class="section-label">NODE <span class="count">${esc(node.id)}</span></div>
            <h2 class="panel-title serif">${esc(node.label || node.memberId)}</h2>
            <div class="node-page-model">成员 ${esc(node.memberId)} · 模型 ${esc(member ? member.modelId : '成员已不存在')} · 预算 ${esc(budget)} tokens · 工具 ${selectedTools.length} 个 · 来源标注 ${node.labelSources ? '开' : '关'} · 重试 ${esc(maxRetries)} 次 · 循环 ${esc(loopCount)} 次 · 条件分支 ${branchRules.length} 条</div>
          </div>
          <button type="button" class="btn btn-ghost btn-sm" data-action="export-node" data-id="${esc(node.id)}">导出节点 JSON</button>
        </div>
        <form id="node-config-form" class="form-stack" data-id="${esc(node.id)}" autocomplete="off">
          <label class="field">
            <span class="field-label">节点标签 LABEL（可选）</span>
            <input class="input" name="label" maxlength="40" value="${esc(node.label || '')}" placeholder="留空则显示成员名，例如：资料检索 / 方案初审">
          </label>
          <div class="node-config-row">
            <label class="field">
              <span class="field-label">成员 MEMBER</span>
              <select class="input" name="memberId" required>${memberOptions}</select>
            </label>
            <div class="field">
              <span class="field-label">上游 FROM（可多选）</span>
              ${linkOptionsHTML('from', fromChoices, fromLinks)}
              <span class="field-hint">不选表示作为起点；可多选形成 fan-in 汇聚。</span>
            </div>
            <div class="field">
              <span class="field-label">下游 TO（可多选）</span>
              ${linkOptionsHTML('to', toChoices, toLinks)}
              <span class="field-hint">不选表示作为终点；可多选形成 fan-out 分支。</span>
            </div>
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
            <label class="field node-budget-field">
              <span class="field-label">失败重试次数 MAX RETRIES</span>
              <input class="input" name="maxRetries" type="number" min="0" max="5" step="1" required value="${esc(maxRetries)}">
            </label>
            <label class="field node-budget-field">
              <span class="field-label">循环次数 LOOP COUNT</span>
              <input class="input" name="loopCount" type="number" min="1" max="20" step="1" required value="${esc(loopCount)}">
            </label>
            <div class="node-config-actions">
              <button type="submit" class="btn btn-gold btn-sm">保存节点配置</button>
            </div>
          </div>
          <label class="node-flag-line" title="开启后，多上游 fan-in 时每段输入前会添加【来源：节点 · 成员】标题，便于模型区分">
            <input type="checkbox" name="labelSources" ${node.labelSources ? 'checked' : ''}>
            <span>上游输入标注来源（fan-in 时在每段输入前加【来源：节点】标题）</span>
          </label>
          <div class="node-tools-block">
            <span class="field-label">条件分支规则 BRANCH RULES</span>
            <div class="branch-rule-list">${branchRows || '<div class="field-hint">暂无其他节点可配置下游分支</div>'}</div>
            <span class="field-hint">仅对「下游 TO」中已勾选的节点生效；启用后按上方顺序求值，首个命中规则生效，未命中时走默认分支（未设默认则跳过全部下游）。未启用任何规则时按普通 fan-out 执行。</span>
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
  const fromChoices = [
    { value: USER_INPUT, label: '用户输入' },
    ...state.workflow.map((n) => ({ value: n.id, label: `${n.id} · ${n.memberId}` })),
  ];
  const toChoices = [
    ...state.workflow.map((n) => ({ value: n.id, label: `${n.id} · ${n.memberId}` })),
    { value: SHOW_USER, label: '展示给用户' },
  ];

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
        <label class="field">
          <span class="field-label">节点标签 LABEL（可选）</span>
          <input class="input" name="label" maxlength="40" placeholder="留空则显示成员名，例如：资料检索 / 方案初审">
        </label>
        <div class="conn-form-row">
          <div class="field">
            <span class="field-label">上游 FROM（可多选）</span>
            ${linkOptionsHTML('from', fromChoices, [])}
            <span class="field-hint">不选表示作为起点。</span>
          </div>
          <div class="conn-arrow">→</div>
          <div class="field">
            <span class="field-label">下游 TO（可多选）</span>
            ${linkOptionsHTML('to', toChoices, [])}
            <span class="field-hint">不选表示作为终点。</span>
          </div>
        </div>
        <label class="field">
          <span class="field-label">任务最大token预算 MAX TOKENS</span>
          <input class="input" name="taskMaxTokens" type="number" min="1" step="1" required value="10000">
        </label>
        <label class="field">
          <span class="field-label">工具最大轮数 TOOL ROUNDS</span>
          <input class="input" name="toolMaxRounds" type="number" min="1" step="1" required value="8">
        </label>
        <label class="field">
          <span class="field-label">失败重试次数 MAX RETRIES</span>
          <input class="input" name="maxRetries" type="number" min="0" max="5" step="1" required value="0">
        </label>
        <label class="field">
          <span class="field-label">循环次数 LOOP COUNT</span>
          <input class="input" name="loopCount" type="number" min="1" max="20" step="1" required value="1">
        </label>
        <div class="node-tools-block">
          <span class="field-label">工具 TOOLS</span>
          ${toolOptionsHTML([])}
        </div>
        <label class="node-flag-line" title="开启后，多上游 fan-in 时每段输入前会添加【来源：节点 · 成员】标题，便于模型区分">
          <input type="checkbox" name="labelSources">
          <span>上游输入标注来源（fan-in 时在每段输入前加【来源：节点】标题）</span>
        </label>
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
    const retriesRaw = form.elements.maxRetries.value.trim();
    const retries = Number(retriesRaw);
    if (!retriesRaw || !Number.isInteger(retries) || retries < 0 || retries > 5) {
      toast('失败重试次数必须是 0-5 的整数', 'error');
      return;
    }
    const loopRaw = form.elements.loopCount.value.trim();
    const loopCount = Number(loopRaw);
    if (!loopRaw || !Number.isInteger(loopCount) || loopCount < 1 || loopCount > 20) {
      toast('循环次数必须是 1-20 的整数', 'error');
      return;
    }
    const payload = {
      memberId: form.elements.memberId.value,
      from: checkedLinkValues(form, 'from'),
      to: checkedLinkValues(form, 'to'),
      taskMaxTokens: budget,
      toolMaxRounds: rounds,
      maxRetries: retries,
      loopCount,
      toolNames: Array.from(form.querySelectorAll('input[name="toolNames"]:checked')).map((el) => el.value),
      labelSources: Boolean(form.querySelector('input[name="labelSources"]')?.checked),
      label: form.elements.label.value,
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
    .filter((n) => n.id !== id && (asLinks(n.from).includes(id) || asLinks(n.to).includes(id)))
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
  run.nodeStatus = {};
  run.reused = new Set();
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
  const cycleIds = workflowCycleNodeIds();
  if (cycleIds.length) {
    toast(`工作流存在循环依赖（${cycleIds.join('、')}），请先调整连接`, 'error');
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

function startResumeFlow(runId) {
  clearErrorToasts();
  if (!runId) {
    toast('缺少来源运行 ID，无法继续运行', 'error');
    return;
  }
  if (run.state === 'running') {
    toast('当前有运行正在进行，请等待完成或先取消', 'error');
    return;
  }
  const cycleIds = workflowCycleNodeIds();
  if (cycleIds.length) {
    toast(`工作流存在循环依赖（${cycleIds.join('、')}），请先调整连接`, 'error');
    return;
  }
  closeModal();
  resetRunState();
  runWorkflowStream('', { resumeFrom: runId });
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
    case 'start': {
      run.runId = event.runId || null;
      run.order = Array.isArray(event.order) ? event.order : [];
      run.total = Number(event.total) || run.order.length || state.workflow.length;
      const reusedIds = Array.isArray(event.reused) ? event.reused : [];
      run.reused = new Set(reusedIds);
      reusedIds.forEach((nid) => { run.nodeStatus[nid] = 'done'; });
      run.live = {
        runId: run.runId,
        startedAt: event.startedAt || new Date().toISOString(),
        endedAt: null,
        status: 'running',
        kind: 'workflow',
        input: event.input || '',
        output: '',
        error: '',
        events: [],
        nodeOutputs: {},
        steps: [],
        reusedNodeIds: reusedIds,
        resumedFrom: event.resumedFrom || '',
      };
      scheduleRender();
      break;
    }
    case 'run_event': {
      const item = event.event;
      if (run.live && item && typeof item === 'object') {
        run.live.events.push(item);
        scheduleLiveUpdate();
      }
      break;
    }
    case 'node_start':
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
      run.doneCount = doneNodeCount();
      if (event.total) run.total = Number(event.total);
      if (run.live) {
        if (!run.live.nodeOutputs) run.live.nodeOutputs = {};
        run.live.nodeOutputs[event.id] = event.outputPrompt || '';
        if (!Array.isArray(run.live.steps)) run.live.steps = [];
        run.live.steps.push({
          id: event.id, memberId: event.memberId,
          outputPrompt: event.outputPrompt || '',
          latencyMs: Number(event.latencyMs || 0),
        });
      }
      scheduleRender();
      break;
    case 'node_error':
      run.nodeStatus[event.id] = 'error';
      scheduleRender();
      break;
    case 'node_cancelled':
      run.nodeStatus[event.id] = 'cancelled';
      scheduleRender();
      break;
    case 'node_skipped':
      run.nodeStatus[event.id] = 'skipped';
      scheduleRender();
      break;
    case 'error': {
      const cancelled = event.error === '运行已取消';
      if (run.live) {
        run.live.status = cancelled ? 'cancelled' : 'failed';
        run.live.error = event.error || '运行失败';
        run.live.endedAt = run.live.endedAt || new Date().toISOString();
      }
      run.state = cancelled ? 'cancelled' : 'error';
      scheduleRender();
      toast(event.error || '工作流运行失败', cancelled ? 'ok' : 'error');
      finishLiveRun();
      break;
    }
    case 'done':
      if (run.live) {
        run.live.status = 'success';
        run.live.output = event.output || '';
        run.live.endedAt = event.endedAt || new Date().toISOString();
      }
      run.state = 'done';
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

async function runWorkflowStream(input, extra = {}) {
  run.state = 'running';
  run.live = null;
  run.nodeStatus = {};
  run.reused = new Set();
  run.toolEvents = {};
  run.order = [];
  run.doneCount = 0;
  run.total = state.workflow.length;
  run.result = null;
  render();
  setSync('syncing');
  const payload = extra && extra.resumeFrom ? { resumeFrom: extra.resumeFrom } : { input };
  let res;
  try {
    res = await fetch('/api/workflow/run/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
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
    render();
    toast(err.message || '工作流运行中断', 'error');
  }
}

function showRunResult(result) {
  const steps = Array.isArray(result.steps) ? result.steps : [];
  const stepHTML = steps.length
    ? `<div class="run-list">${steps.map((step) => {
        const skipped = Boolean(step.skipped);
        const iterations = Array.isArray(step.iterations) ? step.iterations : [];
        return `
        <article class="run-item${skipped ? ' run-skipped' : ''}">
          <div class="run-head">
            <span class="run-index">${esc(step.id)} · ${esc(step.memberId || '')}</span>
            ${step.reused ? '<span class="run-status" data-status="success">复用</span>' : ''}
            ${Number(step.loopCount) > 1 ? `<span class="run-status">循环 ${esc(step.loopCount)} 次</span>` : ''}
            ${skipped ? '<span class="run-status" data-status="skipped">已跳过</span>' : ''}
            <span class="run-index">${skipped ? '' : `${Number(step.latencyMs || 0)} ms`}</span>
          </div>
          ${skipped ? `
          <div class="run-block">
            <span class="field-label">跳过原因 SKIPPED</span>
            <div class="run-text run-muted">${esc(step.reason || '条件分支未命中')}</div>
          </div>` : `
          <div class="run-block">
            <span class="field-label">输出提示词 OUTPUT</span>
            <div class="run-text run-output">${esc(step.outputPrompt || '')}</div>
          </div>
          ${iterations.length > 1 ? `
          <div class="run-block">
            <span class="field-label">迭代输出 ITERATIONS · ${String(iterations.length).padStart(2, '0')}</span>
            <div class="run-msg-list">${iterations.map((text, idx) => `
              <div class="run-msg"><span class="run-msg-role">ITER ${String(idx + 1).padStart(2, '0')}</span><pre class="run-msg-content">${esc(text)}</pre></div>`).join('')}</div>
          </div>` : ''}
          ${toolTraceHTML(step.toolCalls)}`}
        </article>`;
      }).join('')}</div>`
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

/* ---------- timeline filters ---------- */
document.addEventListener('input', (e) => {
  if (!e.target || !e.target.matches || !e.target.matches('[data-detail-input="search"]')) return;
  detailView.search = e.target.value;
  refreshRunTimeline();
});

document.addEventListener('change', (e) => {
  const filterEl = e.target.closest && e.target.closest('[data-detail-filter]');
  if (filterEl) {
    const key = filterEl.dataset.detailFilter;
    if (key === 'type' || key === 'node') detailView[key] = filterEl.value;
    refreshRunTimeline();
    return;
  }
  const toggleEl = e.target.closest && e.target.closest('[data-detail-toggle]');
  if (toggleEl) {
    const key = toggleEl.dataset.detailToggle;
    if (key === 'errorsOnly' || key === 'groupByNode') detailView[key] = toggleEl.checked;
    refreshRunTimeline();
  }
});

/* ---------- node page inline config ---------- */
document.addEventListener('change', (e) => {
  const select = e.target.closest && e.target.closest('select.branch-rule-type');
  if (!select) return;
  const row = select.closest('.branch-rule-row');
  const input = row && row.querySelector('input.branch-rule-pattern');
  if (!input) return;
  input.disabled = select.value === 'default';
  if (input.disabled) input.value = '';
});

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
  const retriesRaw = form.elements.maxRetries.value.trim();
  const retries = Number(retriesRaw);
  if (!retriesRaw || !Number.isInteger(retries) || retries < 0 || retries > 5) {
    toast('失败重试次数必须是 0-5 的整数', 'error');
    return;
  }
  const loopRaw = form.elements.loopCount.value.trim();
  const loopCount = Number(loopRaw);
  if (!loopRaw || !Number.isInteger(loopCount) || loopCount < 1 || loopCount > 20) {
    toast('循环次数必须是 1-20 的整数', 'error');
    return;
  }
  const id = form.dataset.id;
  const selectedTo = checkedLinkValues(form, 'to');
  const ruleRows = new Map(Array.from(form.querySelectorAll('.branch-rule-row')).map((row) => [row.dataset.target, row]));
  const branchRules = [];
  selectedTo.forEach((target) => {
    if (target === SHOW_USER || target === USER_INPUT) return;
    const row = ruleRows.get(target);
    if (!row || !row.querySelector('input[name="branchEnabled"]').checked) return;
    const type = row.querySelector('select.branch-rule-type').value;
    const pattern = row.querySelector('input.branch-rule-pattern').value.trim();
    branchRules.push({ to: target, type, pattern: type === 'default' ? '' : pattern });
  });
  const payload = {
    memberId: form.elements.memberId.value,
    from: checkedLinkValues(form, 'from'),
    to: selectedTo,
    taskMaxTokens: budget,
    toolMaxRounds: rounds,
    maxRetries: retries,
    loopCount,
    branchRules,
    toolNames: Array.from(form.querySelectorAll('input[name="toolNames"]:checked')).map((el) => el.value),
    labelSources: Boolean(form.querySelector('input[name="labelSources"]')?.checked),
    label: form.elements.label.value,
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
    case 'copy-node': {
      const sourceId = el.dataset.id;
      const before = new Set(state.workflow.map((n) => n.id));
      el.disabled = true;
      const ok = await mutate('POST', `/api/workflow/${encodeURIComponent(sourceId)}/copy`, undefined, '节点已复制（未复制连接）');
      if (ok) {
        const fresh = state.workflow.find((n) => !before.has(n.id));
        if (fresh) openNodePage(fresh.id);
      } else if (el.isConnected) {
        el.disabled = false;
      }
      break;
    }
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
    case 'resume-run':
      el.disabled = true;
      startResumeFlow(el.dataset.runId);
      break;
    case 'rerun-node': {
      const runId = el.dataset.runId;
      const nid = el.dataset.id;
      if (!runId || !nid) break;
      const originalHTML = el.innerHTML;
      el.disabled = true;
      el.textContent = '重跑中…';
      try {
        const data = await api('POST', `/api/workflow/${encodeURIComponent(nid)}/rerun`, { runId });
        await refreshRuns();
        render();
        toast(`节点 ${nid} 重跑成功`);
        if (data && data.runId) {
          const target = displayRuns().find((item) => item.runId === data.runId);
          if (target) showRunDetail(target);
          else await openRunDetail(data.runId);
        }
      } catch (err) {
        toast(err.message || '节点重跑失败', 'error');
        if (el.isConnected) {
          el.disabled = false;
          el.innerHTML = originalHTML;
        }
      }
      break;
    }
    case 'cancel-workflow': {
      if (run.state !== 'running' || !run.runId) break;
      el.disabled = true;
      try {
        await api('POST', '/api/workflow/cancel', { runId: run.runId });
        toast('已请求取消运行，当前模型调用返回后停止');
      } catch (err) {
        toast(err.message || '取消运行失败', 'error');
        if (el.isConnected) el.disabled = false;
      }
      break;
    }
    case 'open-run':
      await openRunDetail(el.dataset.runId);
      break;
    case 'copy-run-md': {
      const record = currentDetailRecord();
      if (!record) {
        toast('运行记录不存在或已刷新', 'error');
        break;
      }
      await copyText(buildRunReportMarkdown(record), '运行报告 Markdown 已复制');
      break;
    }
    case 'export-run-md': {
      const record = currentDetailRecord();
      if (!record) {
        toast('运行记录不存在或已刷新', 'error');
        break;
      }
      downloadTextFile(`${record.runId || 'run'}.md`, buildRunReportMarkdown(record), 'text/markdown;charset=utf-8');
      toast('Markdown 报告已下载');
      break;
    }
    case 'export-run-json': {
      const record = currentDetailRecord();
      if (!record) {
        toast('运行记录不存在或已刷新', 'error');
        break;
      }
      downloadTextFile(`${record.runId || 'run'}.json`, JSON.stringify(record, null, 2), 'application/json;charset=utf-8');
      toast('JSON 记录已下载');
      break;
    }
    case 'open-templates': {
      await openTemplatesModal();
      break;
    }
    case 'open-versions': {
      await openVersionsModal();
      break;
    }
    case 'export-workflow': {
      if (run.state === 'running') {
        toast('运行中无法导出工作流', 'error');
        break;
      }
      try {
        const data = await api('GET', '/api/workflow/export');
        if (!data || !data.nodeCount) {
          toast('工作流中尚无节点，无法导出', 'error');
          break;
        }
        downloadTextFile(`workflow-${data.nodeCount}nodes.json`, JSON.stringify(data, null, 2), 'application/json;charset=utf-8');
        toast('工作流 JSON 已导出');
      } catch (err) {
        toast(err.message, 'error');
      }
      break;
    }
    case 'import-workflow': {
      if (run.state === 'running') {
        toast('运行中无法导入工作流', 'error');
        break;
      }
      openImportWorkflowModal();
      break;
    }
    case 'import-node': {
      if (run.state === 'running') {
        toast('运行中无法导入节点', 'error');
        break;
      }
      openImportNodeModal();
      break;
    }
    case 'export-node': {
      const node = state.workflow.find((n) => n.id === el.dataset.id);
      if (!node) {
        toast('节点不存在，可能已被删除', 'error');
        break;
      }
      const payload = {
        format: 'workflow-agents.node',
        version: 1,
        exportedAt: new Date().toISOString(),
        node,
      };
      downloadTextFile(`workflow-${node.id}.json`, JSON.stringify(payload, null, 2), 'application/json;charset=utf-8');
      toast(`节点 ${node.id} 的 JSON 已导出`);
      break;
    }
    case 'save-template': {
      const nameInput = document.getElementById('tpl-name-input');
      const descInput = document.getElementById('tpl-desc-input');
      const name = nameInput ? nameInput.value.trim() : '';
      if (!name) {
        toast('请输入模板名称', 'error');
        break;
      }
      el.disabled = true;
      try {
        const data = await api('POST', '/api/templates', {
          name,
          description: descInput ? descInput.value.trim() : '',
        });
        toast(`模板「${name}」已保存`);
        renderTemplatesModal(data);
      } catch (err) {
        toast(err.message, 'error');
        if (el.isConnected) el.disabled = false;
      }
      break;
    }
    case 'apply-template': {
      if (run.state === 'running') {
        toast('运行中无法套用模板', 'error');
        break;
      }
      const tid = el.dataset.id;
      const tplName = el.dataset.name || tid;
      el.disabled = true;
      try {
        const data = await api('POST', `/api/templates/${encodeURIComponent(tid)}/apply`, {});
        applyWorkflowReplacement(data, `已套用模板「${tplName}」`);
      } catch (err) {
        toast(err.message, 'error');
        if (el.isConnected) el.disabled = false;
      }
      break;
    }
    case 'delete-template': {
      const tid = el.dataset.id;
      const ok = await confirmDialog({ title: '删除模板', message: '确认删除该自定义模板？', confirmText: '删除' });
      if (!ok) break;
      try {
        const data = await api('DELETE', `/api/templates/${encodeURIComponent(tid)}`);
        toast('模板已删除');
        renderTemplatesModal(data);
      } catch (err) {
        toast(err.message, 'error');
      }
      break;
    }
    case 'create-version': {
      const input = document.getElementById('version-name-input');
      const name = input ? input.value.trim() : '';
      el.disabled = true;
      try {
        const data = await api('POST', '/api/versions', { name });
        toast(name ? `快照「${name}」已创建` : '版本快照已创建');
        renderVersionsModal(data);
      } catch (err) {
        toast(err.message, 'error');
        if (el.isConnected) el.disabled = false;
      }
      break;
    }
    case 'rollback-version': {
      if (run.state === 'running') {
        toast('运行中无法回滚版本', 'error');
        break;
      }
      const vid = el.dataset.id;
      el.disabled = true;
      try {
        const data = await api('POST', `/api/versions/${encodeURIComponent(vid)}/rollback`, {});
        applyWorkflowReplacement(data, '已回滚到所选版本快照');
      } catch (err) {
        toast(err.message, 'error');
        if (el.isConnected) el.disabled = false;
      }
      break;
    }
    case 'delete-version': {
      const vid = el.dataset.id;
      const ok = await confirmDialog({ title: '删除快照', message: '确认删除该版本快照？', confirmText: '删除' });
      if (!ok) break;
      try {
        const data = await api('DELETE', `/api/versions/${encodeURIComponent(vid)}`);
        toast('版本快照已删除');
        renderVersionsModal(data);
      } catch (err) {
        toast(err.message, 'error');
      }
      break;
    }
    case 'submit-import-workflow': {
      if (run.state === 'running') {
        toast('运行中无法导入工作流', 'error');
        break;
      }
      const parsed = parseJsonTextarea('#import-workflow-json', '请粘贴 JSON 内容或选择文件');
      if (!parsed.ok) break;
      const value = parsed.value;
      let body;
      if (Array.isArray(value)) body = { workflow: value };
      else if (value && typeof value === 'object') body = value;
      else {
        toast('导入内容必须是 JSON 对象或节点数组', 'error');
        break;
      }
      el.disabled = true;
      const ok = await mutate('POST', '/api/workflow/import', body, '工作流已导入');
      if (!ok) {
        if (el.isConnected) el.disabled = false;
        break;
      }
      resetRunState();
      selectedNodeId = null;
      nodePageId = null;
      closeModal();
      render();
      break;
    }
    case 'submit-import-node': {
      if (run.state === 'running') {
        toast('运行中无法导入节点', 'error');
        break;
      }
      const parsed = parseJsonTextarea('#import-node-json', '请粘贴 JSON 内容或选择文件');
      if (!parsed.ok) break;
      const value = parsed.value;
      let nodeObj = null;
      if (value && typeof value === 'object' && !Array.isArray(value)) {
        nodeObj = value.node && typeof value.node === 'object' && !Array.isArray(value.node) ? value.node : value;
      }
      if (!nodeObj) {
        toast('导入内容必须包含节点对象（node）', 'error');
        break;
      }
      const beforeIds = new Set(state.workflow.map((n) => n.id));
      el.disabled = true;
      const ok = await mutate('POST', '/api/workflow/import-node', { node: nodeObj }, '节点已导入');
      if (!ok) {
        if (el.isConnected) el.disabled = false;
        break;
      }
      closeModal();
      const fresh = state.workflow.find((n) => !beforeIds.has(n.id));
      if (fresh) openNodePage(fresh.id);
      break;
    }
    case 'open-batch': {
      openBatchModal();
      break;
    }
    case 'start-batch': {
      if (run.state === 'running') {
        toast('当前有工作流正在运行，请等待完成', 'error');
        break;
      }
      const inputsArea = document.getElementById('batch-inputs');
      const nameInput = document.getElementById('batch-name');
      const inputs = parseBatchInputs(inputsArea ? inputsArea.value : '');
      if (!inputs.length) {
        toast('请至少输入一条输入', 'error');
        break;
      }
      if (inputs.length > 50) {
        toast('批量运行一次最多支持 50 条输入', 'error');
        break;
      }
      el.disabled = true;
      startBatchRun(inputs, nameInput ? nameInput.value.trim() : '');
      break;
    }
    case 'copy-batch-md': {
      const result = batchState && batchState.result;
      if (!result) {
        toast('尚无已完成的批量结果', 'error');
        break;
      }
      await copyText(buildBatchReportMarkdown(result), '批量报告 Markdown 已复制');
      break;
    }
    case 'export-batch-md': {
      const result = batchState && batchState.result;
      if (!result) {
        toast('尚无已完成的批量结果', 'error');
        break;
      }
      downloadTextFile(`${result.batchId || 'batch'}.md`, buildBatchReportMarkdown(result), 'text/markdown;charset=utf-8');
      toast('批量报告 Markdown 已下载');
      break;
    }
    case 'export-batch-json': {
      const result = batchState && batchState.result;
      if (!result) {
        toast('尚无已完成的批量结果', 'error');
        break;
      }
      downloadTextFile(`${result.batchId || 'batch'}.json`, JSON.stringify(result, null, 2), 'application/json;charset=utf-8');
      toast('批量结果 JSON 已下载');
      break;
    }
    case 'open-diff': {
      await openDiffModal();
      break;
    }
    case 'compute-diff': {
      const box = document.getElementById('diff-result');
      if (!box) break;
      const pair = currentDiffPair();
      box.innerHTML = diffRunsHTML(pair.a, pair.b);
      break;
    }
    case 'copy-diff-md': {
      const pair = currentDiffPair();
      if (!pair.a || !pair.b) {
        toast('请先选择两条运行记录', 'error');
        break;
      }
      await copyText(buildDiffMarkdown(pair.a, pair.b), '运行对比 Markdown 已复制');
      break;
    }
    case 'export-diff-md': {
      const pair = currentDiffPair();
      if (!pair.a || !pair.b) {
        toast('请先选择两条运行记录', 'error');
        break;
      }
      downloadTextFile(`diff-${pair.a.runId}-vs-${pair.b.runId}.md`, buildDiffMarkdown(pair.a, pair.b), 'text/markdown;charset=utf-8');
      toast('运行对比 Markdown 已下载');
      break;
    }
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
