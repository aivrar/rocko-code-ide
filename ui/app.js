/**
 * Rocko Code IDE — VS Code Dark+ Canvas Workbench Controller.
 * Strict CSP compliant: zero DOM HTML injection, zero dynamic code execution,
 * zero network calls outside rocko-app-bridge v1, preserves dirty buffers across co-drive sync.
 */

import { APP_ID, BridgeError, connect } from './bridge.js';
import {
  computeLineDiff,
  detectLanguage,
  indentUnitForLanguage,
  languageDisplayName,
  parseUnifiedDiff,
  renderHighlightedCode,
} from './highlighter.js';

const POLL_INTERVAL_MS = 4000;
const CURSOR_SYNC_DEBOUNCE_MS = 900;

const state = {
  connected: false,
  autoSync: true,
  activeView: 'explorer',
  activeDrawer: 'problems',
  sidebarOpen: true,
  drawerOpen: true,
  editorMode: 'code', // 'code' | 'unified' | 'split'
  diffSource: 'local', // 'local' | 'git' | 'agent'
  customDiff: null, // { title, relPath, diffText }

  workspaces: [],
  activeWorkspace: null,
  workspaceEpoch: 0,
  stashedDirtyTabs: new Map(), // workspacePath -> Map<relPath, TabModel>
  allowedRoots: [],
  recentFiles: [],

  treeEntries: [],
  expandedDirs: new Set(),
  showHidden: false,
  treeFilter: '',

  tabs: new Map(), // relPath -> TabModel
  tabOrder: [],
  activeTabPath: null,

  sessionRevision: 0,
  activity: [],
  recentDiffs: [],
  lastActivityKey: null,

  searchResults: [],
  searchRegex: false,
  searchCase: false,
  searchMeta: '',

  outlinePath: null,
  outlineSymbols: [],
  outlineParser: '',
  outlineWarning: '',
  outlineFilter: '',

  refactorRegex: false,
  refactorCase: true,
  refactorWord: false,
  refactorPreview: null,

  gitStatus: null,
  diagnostics: [],
  powerpack: null,

  quickOpenMatches: [],
  quickOpenIndex: 0,
  patchMode: 'target', // 'target' | 'lines'
  dialogResolve: null,
  cursorSyncTimer: null,
  pollTimer: null,
  syncInFlight: false,
  pendingForcedSync: false,
};

const dom = {};
let bridge = null;

function $(id) {
  return document.getElementById(id);
}

function setChildren(parent, nodes) {
  if (!parent) return;
  const list = Array.isArray(nodes) ? nodes.filter(Boolean) : [nodes].filter(Boolean);
  parent.replaceChildren(...list.filter(Boolean));
}

function createEl(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, val] of Object.entries(attrs)) {
    if (val === undefined || val === null || val === false) continue;
    if (key === 'className') {
      node.className = String(val);
    } else if (key === 'text') {
      node.textContent = String(val);
    } else if (key === 'title' || key === 'type' || key === 'role' || key === 'value' || key === 'placeholder') {
      node.setAttribute(key, String(val));
    } else if (key.startsWith('data-') || key.startsWith('aria-')) {
      node.setAttribute(key, String(val));
    } else if (key === 'onClick' && typeof val === 'function') {
      node.addEventListener('click', val);
    } else if (key === 'disabled') {
      node.disabled = Boolean(val);
    }
  }
  const childList = (Array.isArray(children) ? children : [children]).filter(Boolean);
  if (childList.length > 0) {
    node.replaceChildren(...childList.filter(Boolean));
  }
  return node;
}

function basename(path) {
  const clean = String(path || '').replace(/\\/g, '/').replace(/\/+$/, '');
  const idx = clean.lastIndexOf('/');
  return idx === -1 ? clean : clean.slice(idx + 1);
}

function normalizeRelPath(path) {
  return String(path || '').replace(/\\/g, '/').replace(/^\/+/, '').replace(/\/+$/, '');
}

function shortSha(sha) {
  if (typeof sha !== 'string' || !sha) return '';
  return sha.slice(0, 10);
}

function classifyActor(actor) {
  const label = String(actor || 'human').trim();
  const lower = label.toLowerCase();
  if (!label || lower === 'human' || lower === 'user' || lower === 'ui') {
    return { label: label || 'human', cls: 'actor-human' };
  }
  if (lower.includes('review')) {
    return { label, cls: 'actor-reviewer' };
  }
  if (lower.includes('orq') || lower.includes('orchestrator') || lower.includes('master') || lower.includes('rocko')) {
    return { label, cls: 'actor-orchestrator' };
  }
  if (lower.includes('system') || lower === 'co-drive') {
    return { label, cls: 'actor-system' };
  }
  return { label, cls: 'actor-worker' };
}

function formatTime(ts) {
  if (!ts) return '';
  const date = typeof ts === 'number'
    ? new Date(ts > 1e12 ? ts : ts * 1000)
    : new Date(ts);
  if (Number.isNaN(date.getTime())) return String(ts);
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function parseArgsString(raw) {
  const text = String(raw || '').trim();
  if (!text) return [];
  const args = [];
  let current = '';
  let quote = null;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quote) {
      if (ch === '\\' && i + 1 < text.length) {
        current += text[i + 1];
        i += 1;
      } else if (ch === quote) {
        quote = null;
      } else {
        current += ch;
      }
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (/\s/.test(ch)) {
      if (current.length > 0) {
        args.push(current);
        current = '';
      }
    } else {
      current += ch;
    }
  }
  if (current.length > 0) args.push(current);
  return args;
}

function showToast(message, tone = 'info', durationMs = 3400) {
  if (!dom.toastStack) return;
  const toast = createEl('div', {
    className: `toast toast-${tone}`,
    text: String(message || ''),
  });
  dom.toastStack.appendChild(toast);
  setTimeout(() => {
    toast.remove();
  }, durationMs);
}

function openDialog({ title, message, withInput = false, defaultValue = '', placeholder = '', confirmLabel = 'Confirm', danger = false }) {
  return new Promise((resolve) => {
    state.dialogResolve = resolve;
    dom.dialogTitle.textContent = title || 'Confirm';
    dom.dialogMessage.textContent = message || '';
    dom.btnDialogConfirm.textContent = confirmLabel;
    dom.btnDialogConfirm.className = danger ? 'btn btn-danger btn-sm' : 'btn btn-primary btn-sm';
    if (withInput) {
      dom.dialogInput.classList.remove('hidden');
      dom.dialogInput.value = defaultValue;
      dom.dialogInput.placeholder = placeholder;
    } else {
      dom.dialogInput.classList.add('hidden');
      dom.dialogInput.value = '';
    }
    dom.dialogOverlay.classList.remove('hidden');
    if (withInput) {
      dom.dialogInput.focus();
      dom.dialogInput.select();
    } else {
      dom.btnDialogConfirm.focus();
    }
  });
}

function closeDialog(result) {
  dom.dialogOverlay.classList.add('hidden');
  if (typeof state.dialogResolve === 'function') {
    const fn = state.dialogResolve;
    state.dialogResolve = null;
    fn(result);
  }
}

async function callTool(tool, toolArguments = {}, options = {}) {
  if (!bridge) {
    throw new BridgeError('Bridge not initialized.', 'bridge.not_ready');
  }
  const payload =
    toolArguments && typeof toolArguments === 'object'
      ? { actor: 'human', ...toolArguments }
      : { actor: 'human' };
  return bridge.invoke(tool, payload, options);
}

function activeWorkspacePath() {
  return state.activeWorkspace && typeof state.activeWorkspace.path === 'string'
    ? state.activeWorkspace.path
    : '';
}

function isCurrentWorkspace(workspacePath, workspaceEpoch) {
  return (
    state.workspaceEpoch === workspaceEpoch &&
    activeWorkspacePath() === workspacePath
  );
}

function activeTab() {
  if (!state.activeTabPath) return null;
  const tab = state.tabs.get(state.activeTabPath) || null;
  const wsPath = activeWorkspacePath();
  if (tab && tab.workspacePath && wsPath && tab.workspacePath !== wsPath) {
    return null;
  }
  return tab;
}

function hasAnyDirtyTab() {
  for (const tab of state.tabs.values()) {
    if (tab.dirty) return true;
  }
  return false;
}

function fileBadgeMeta(relPath) {
  const lang = detectLanguage(relPath);
  const map = {
    python: { text: 'PY', cls: 'tree-icon-py' },
    javascript: { text: 'JS', cls: 'tree-icon-js' },
    typescript: { text: 'TS', cls: 'tree-icon-ts' },
    json: { text: '{}', cls: 'tree-icon-json' },
    markdown: { text: 'MD', cls: 'tree-icon-md' },
    css: { text: '#', cls: 'tree-icon-css' },
    html: { text: '<>', cls: 'tree-icon-html' },
    rust: { text: 'RS', cls: 'tree-icon-css' },
    go: { text: 'GO', cls: 'tree-icon-py' },
    sql: { text: 'DB', cls: 'tree-icon-md' },
    yaml: { text: 'YM', cls: 'tree-icon-json' },
    bash: { text: '$', cls: 'tree-icon-py' },
  };
  return map[lang] || { text: '•', cls: 'tree-icon-file' };
}

/* ==================== Workbench Navigation & Layout ==================== */

function setActiveView(viewId) {
  if (viewId === 'runner') {
    setDrawerOpen(true);
    setActiveDrawer('runner');
    if (dom.runnerArgs) dom.runnerArgs.focus();
    return;
  }
  if (state.activeView === viewId && state.sidebarOpen) {
    setSidebarOpen(false);
    return;
  }
  state.activeView = viewId;
  setSidebarOpen(true);
  document.querySelectorAll('.activity-btn').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.view === viewId);
  });
  document.querySelectorAll('.sidebar-view').forEach((sec) => {
    sec.classList.toggle('active', sec.id === `view-${viewId}`);
  });
  if (viewId === 'search' && dom.searchQuery) {
    dom.searchQuery.focus();
    dom.searchQuery.select();
  } else if (viewId === 'outline' && state.connected && state.activeWorkspace) {
    refreshSymbolOutline();
  } else if (viewId === 'git' && state.connected && state.activeWorkspace) {
    refreshGitStatus();
  } else if (viewId === 'powerpack' && state.connected) {
    refreshPowerpackStatus();
  } else if (viewId === 'codrive' && state.connected) {
    syncSessionState({ force: true });
  }
}

function setSidebarOpen(open) {
  state.sidebarOpen = Boolean(open);
  dom.sidebar.classList.toggle('collapsed', !state.sidebarOpen);
  dom.btnToggleSidebar.classList.toggle('active', state.sidebarOpen);
}

function setDrawerOpen(open) {
  state.drawerOpen = Boolean(open);
  dom.bottomDrawer.classList.toggle('collapsed', !state.drawerOpen);
  dom.btnToggleDrawer.classList.toggle('active', state.drawerOpen);
}

function setActiveDrawer(drawerId) {
  state.activeDrawer = drawerId;
  document.querySelectorAll('.drawer-tab').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.drawer === drawerId);
  });
  document.querySelectorAll('.drawer-panel').forEach((panel) => {
    panel.classList.toggle('active', panel.id === `drawer-${drawerId}`);
  });
}

function setEditorMode(mode) {
  state.editorMode = mode;
  dom.btnModeCode.classList.toggle('active', mode === 'code');
  dom.btnModeUnified.classList.toggle('active', mode === 'unified');
  dom.btnModeSplit.classList.toggle('active', mode === 'split');
  renderEditorArea();
}

/* ==================== Workspace & File Tree ==================== */

function normalizeWorkspaceObj(ws) {
  if (!ws) return null;
  if (typeof ws === 'string') {
    return { workspace_id: null, path: ws, name: basename(ws) || ws };
  }
  const path = ws.path || ws.root_path || ws.root || '';
  return {
    workspace_id: ws.workspace_id || null,
    path,
    name: ws.name || basename(path) || path,
  };
}

function switchWorkspaceContext(nextWs, { discardCurrentDirty = false, notifyStash = false } = {}) {
  const prevWsPath = activeWorkspacePath();
  const nextWsPath = nextWs && typeof nextWs.path === 'string' ? nextWs.path : '';
  if (prevWsPath === nextWsPath) {
    if (nextWs) {
      state.activeWorkspace = nextWs;
    }
    return false;
  }

  if (state.cursorSyncTimer) {
    clearTimeout(state.cursorSyncTimer);
    state.cursorSyncTimer = null;
  }
  if (dom.patchOverlay && !dom.patchOverlay.classList.contains('hidden')) {
    dom.patchOverlay.classList.add('hidden');
  }
  if (dom.quickOpenOverlay && !dom.quickOpenOverlay.classList.contains('hidden')) {
    dom.quickOpenOverlay.classList.add('hidden');
  }
  if (typeof state.dialogResolve === 'function') {
    closeDialog(null);
  }

  state.workspaceEpoch += 1;

  if (prevWsPath) {
    if (discardCurrentDirty) {
      state.stashedDirtyTabs.delete(prevWsPath);
    } else {
      const dirtyMap = new Map();
      for (const [rel, tab] of state.tabs.entries()) {
        if (tab && tab.dirty && (!tab.workspacePath || tab.workspacePath === prevWsPath)) {
          tab.workspacePath = prevWsPath;
          dirtyMap.set(rel, tab);
        }
      }
      if (dirtyMap.size > 0) {
        state.stashedDirtyTabs.set(prevWsPath, dirtyMap);
        if (notifyStash) {
          showToast(
            `Workspace switched to ${nextWs?.name || nextWsPath || 'new root'}; preserved ${dirtyMap.size} unsaved buffer(s) for ${basename(prevWsPath) || prevWsPath}.`,
            'warn',
            5000
          );
        }
      } else {
        state.stashedDirtyTabs.delete(prevWsPath);
      }
    }
  }

  state.activeWorkspace = nextWs || null;
  if (nextWs && nextWsPath && !state.workspaces.some((w) => w.path === nextWsPath)) {
    state.workspaces = [nextWs, ...state.workspaces];
  }

  state.tabs = new Map();
  state.tabOrder = [];
  state.activeTabPath = null;
  state.customDiff = null;
  state.diffSource = 'local';
  state.editorMode = 'code';
  state.treeEntries = [];
  state.expandedDirs.clear();
  state.diagnostics = [];
  state.gitStatus = null;
  state.searchResults = [];
  state.searchMeta = '';
  state.outlinePath = null;
  state.outlineSymbols = [];
  state.outlineParser = '';
  state.outlineWarning = '';
  state.refactorPreview = null;
  dom.refactorSummary.textContent = 'Strictly read-only \u00b7 never writes disk';
  state.recentFiles = [];

  if (nextWsPath && state.stashedDirtyTabs.has(nextWsPath)) {
    const restored = state.stashedDirtyTabs.get(nextWsPath);
    state.stashedDirtyTabs.delete(nextWsPath);
    for (const [rel, tab] of restored.entries()) {
      tab.workspacePath = nextWsPath;
      state.tabs.set(rel, tab);
      ensureTabInOrder(rel);
    }
  }

  return true;
}

async function refreshWorkspaces() {
  const epochBefore = state.workspaceEpoch;
  try {
    const res = await callTool('workspace_list', {});
    if (state.workspaceEpoch !== epochBefore) return;
    const list = Array.isArray(res.workspaces) ? res.workspaces.map(normalizeWorkspaceObj).filter((w) => w && w.path) : [];
    const nextWs = normalizeWorkspaceObj(res.active_workspace) || list.find((w) => w.active) || null;
    state.workspaces = list;
    state.allowedRoots = Array.isArray(res.allowed_roots) ? res.allowed_roots : [];
    const switched = switchWorkspaceContext(nextWs, { notifyStash: Boolean(state.activeWorkspace) });
    state.recentFiles = Array.isArray(res.recent_files)
      ? res.recent_files.map((item) => (typeof item === 'string' ? item : item?.rel_path || item?.path)).filter(Boolean)
      : [];
    renderWorkspaceControls();
    renderWelcomeRecent();
    renderStatusBar();
    if (switched) {
      renderAll();
    }
  } catch (err) {
    showToast(`Workspace list failed: ${err.message}`, 'error');
  }
}

async function openWorkspacePath(path, name = '') {
  const cleanPath = String(path || '').trim();
  if (!cleanPath) return;
  const startEpoch = state.workspaceEpoch;
  if (hasAnyDirtyTab()) {
    const ok = await openDialog({
      title: 'Unsaved Changes',
      message: 'You have unsaved edits in open tabs. Switch workspaces and discard unsaved buffers?',
      confirmLabel: 'Switch Workspace',
      danger: true,
    });
    if (!ok || state.workspaceEpoch !== startEpoch) {
      renderWorkspaceControls();
      return;
    }
  }
  try {
    const payload = name && name.trim() ? { path: cleanPath, name: name.trim() } : { path: cleanPath };
    const res = await callTool('workspace_open', payload);
    const nextWs = normalizeWorkspaceObj(res?.workspace) || {
      workspace_id: null,
      path: cleanPath,
      name: (name && name.trim()) || basename(cleanPath) || cleanPath,
    };
    switchWorkspaceContext(nextWs, { discardCurrentDirty: true });
    dom.workspaceOpenForm.classList.add('hidden');
    showToast(`Opened workspace ${nextWs.name}`, 'ok');
    await refreshWorkspaces();
    await Promise.allSettled([
      refreshTree(),
      syncSessionState({ force: true }),
      refreshGitStatus(),
    ]);
    renderAll();
  } catch (err) {
    renderWorkspaceControls();
    showToast(`Open workspace failed: ${err.message}`, 'error');
  }
}

function flattenEntries(entries, out = []) {
  if (!Array.isArray(entries)) return out;
  for (const item of entries) {
    if (!item || typeof item !== 'object') continue;
    const rel = normalizeRelPath(item.rel_path || item.path || item.name || '');
    if (!rel) continue;
    const kindRaw = String(item.type || item.kind || '').toLowerCase();
    const isDir = Boolean(item.is_dir || kindRaw === 'dir' || kindRaw === 'directory' || kindRaw === 'folder');
    out.push({
      rel_path: rel,
      name: item.name || basename(rel),
      is_dir: isDir,
      size_bytes: typeof item.size_bytes === 'number' ? item.size_bytes : null,
    });
    if (Array.isArray(item.children) && item.children.length > 0) {
      flattenEntries(item.children, out);
    }
  }
  return out;
}

function buildTreeStructure(flatList) {
  const root = { name: '', rel_path: '', is_dir: true, children: new Map() };
  for (const entry of flatList) {
    const parts = entry.rel_path.split('/').filter(Boolean);
    let cursor = root;
    let prefix = '';
    for (let i = 0; i < parts.length; i += 1) {
      const part = parts[i];
      prefix = prefix ? `${prefix}/${part}` : part;
      const isLast = i === parts.length - 1;
      const isDir = isLast ? entry.is_dir : true;
      if (!cursor.children.has(part)) {
        cursor.children.set(part, {
          name: part,
          rel_path: prefix,
          is_dir: isDir,
          size_bytes: isLast ? entry.size_bytes : null,
          children: new Map(),
        });
      } else if (isLast && entry.is_dir) {
        cursor.children.get(part).is_dir = true;
      }
      cursor = cursor.children.get(part);
    }
  }
  return root;
}

async function refreshTree(subPath = '') {
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) {
    state.treeEntries = [];
    renderFileTree();
    return;
  }
  const cleanSub = typeof subPath === 'string' ? normalizeRelPath(subPath) : '';
  try {
    const res = await callTool('tree_list', {
      rel_path: cleanSub,
      depth: cleanSub ? 3 : 4,
      limit: 600,
      include_hidden: state.showHidden,
    });
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    if (res.workspace_path && res.workspace_path !== targetWsPath) return;
    const list = flattenEntries(res.entries || []);
    const dedup = new Map();
    if (cleanSub) {
      for (const existing of state.treeEntries) {
        dedup.set(existing.rel_path, existing);
      }
    }
    for (const item of list) {
      dedup.set(item.rel_path, item);
    }
    state.treeEntries = Array.from(dedup.values());
    renderFileTree();
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    showToast(`Tree listing failed: ${err.message}`, 'error');
  }
}

async function handleCreateEntry(kind) {
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) {
    showToast('Open a workspace first.', 'warn');
    return;
  }
  const label = kind === 'create_dir' ? 'New Folder' : 'New File';
  const rel = await openDialog({
    title: label,
    message: `Enter relative path inside ${state.activeWorkspace.name}:`,
    withInput: true,
    placeholder: kind === 'create_dir' ? 'src/utils' : 'src/example.py',
    confirmLabel: 'Create',
  });
  if (!rel || !rel.trim() || !isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
  const cleanRel = normalizeRelPath(rel.trim());
  try {
    await callTool('file_manage', { action: kind, rel_path: cleanRel });
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    showToast(`Created ${cleanRel}`, 'ok');
    await refreshTree();
    if (kind === 'create_file' && isCurrentWorkspace(targetWsPath, targetWsEpoch)) {
      await openFile(cleanRel, {
        forceReload: true,
        workspacePath: targetWsPath,
        workspaceEpoch: targetWsEpoch,
      });
    }
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    showToast(`${label} failed: ${err.message}`, 'error');
  }
}

async function handleRenameEntry(relPath) {
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) return;
  const newPath = await openDialog({
    title: 'Rename',
    message: `Rename "${relPath}" to:`,
    withInput: true,
    defaultValue: relPath,
    confirmLabel: 'Rename',
  });
  if (!newPath || !newPath.trim() || !isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
  const cleanNew = normalizeRelPath(newPath.trim());
  if (cleanNew === relPath) return;
  try {
    await callTool('file_manage', {
      action: 'rename',
      rel_path: relPath,
      new_path: cleanNew,
      actor: 'human',
    });
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    const prefix = `${relPath}/`;
    const remapPath = (p) => {
      if (p === relPath) return cleanNew;
      if (p.startsWith(prefix)) return `${cleanNew}/${p.slice(prefix.length)}`;
      return p;
    };
    const affected = Array.from(state.tabs.keys()).filter(
      (k) => k === relPath || k.startsWith(prefix)
    );
    const remappedEntries = affected.map((oldKey) => {
      const tab = state.tabs.get(oldKey);
      const nextKey = remapPath(oldKey);
      state.tabs.delete(oldKey);
      tab.relPath = nextKey;
      tab.name = basename(nextKey);
      tab.language = detectLanguage(nextKey);
      return [nextKey, tab];
    });
    for (const [nextKey, tab] of remappedEntries) {
      state.tabs.set(nextKey, tab);
    }
    const seenOrder = new Set();
    state.tabOrder = state.tabOrder
      .map((p) => remapPath(p))
      .filter((p) => {
        if (seenOrder.has(p)) return false;
        seenOrder.add(p);
        return state.tabs.has(p);
      });
    if (state.activeTabPath) {
      state.activeTabPath = remapPath(state.activeTabPath);
    }
    showToast(`Renamed to ${cleanNew}`, 'ok');
    await refreshTree();
    renderTabs();
    renderEditorArea();
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    showToast(`Rename failed: ${err.message}`, 'error');
  }
}

async function handleDeleteEntry(relPath) {
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) return;
  const ok = await openDialog({
    title: 'Delete',
    message: `Permanently delete "${relPath}" from the workspace?`,
    confirmLabel: 'Delete',
    danger: true,
  });
  if (!ok || !isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
  try {
    await callTool('file_manage', { action: 'delete', rel_path: relPath, actor: 'human' });
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    const prefix = `${relPath}/`;
    const toRemove = Array.from(state.tabs.keys()).filter(
      (k) => k === relPath || k.startsWith(prefix)
    );
    for (const key of toRemove) {
      removeTabLocally(key);
    }
    showToast(`Deleted ${relPath}`, 'ok');
    await refreshTree();
    renderTabs();
    renderEditorArea();
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    showToast(`Delete failed: ${err.message}`, 'error');
  }
}

/* ==================== Tabs, Editor Buffers & Dirty Preservation ==================== */

function createTabModel(relPath, overrides = {}) {
  const clean = normalizeRelPath(relPath);
  const content = overrides.content ?? '';
  const savedContent = overrides.savedContent ?? content;
  return {
    relPath: clean,
    workspacePath: overrides.workspacePath ?? activeWorkspacePath(),
    name: basename(clean) || clean,
    language: detectLanguage(clean, overrides.language || ''),
    savedContent,
    content,
    contentSha256: overrides.contentSha256 || null,
    remoteSha256: null,
    dirty: content !== savedContent,
    conflict: null,
    cursor: overrides.cursor || { line: 1, col: 1 },
    scrollTop: 0,
    scrollLeft: 0,
    truncated: Boolean(overrides.truncated),
    sizeBytes: overrides.sizeBytes ?? null,
    lineCount: overrides.lineCount ?? content.split('\n').length,
    lastActor: overrides.lastActor || null,
    loaded: Boolean(overrides.loaded),
    editVersion: 0,
  };
}

function ensureTabInOrder(relPath) {
  if (!state.tabOrder.includes(relPath)) {
    state.tabOrder.push(relPath);
  }
}

function removeTabLocally(relPath) {
  state.tabs.delete(relPath);
  state.tabOrder = state.tabOrder.filter((p) => p !== relPath);
  if (state.activeTabPath === relPath) {
    state.activeTabPath = state.tabOrder.length > 0 ? state.tabOrder[state.tabOrder.length - 1] : null;
  }
}

async function openFile(relPath, options = {}) {
  const clean = normalizeRelPath(relPath);
  if (!clean) return;
  const targetWsPath = options.workspacePath ?? activeWorkspacePath();
  const targetWsEpoch = options.workspaceEpoch ?? state.workspaceEpoch;
  if (!targetWsPath || !isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;

  const existing = state.tabs.get(clean);
  const existingMatchesWs = Boolean(
    existing && (!existing.workspacePath || existing.workspacePath === targetWsPath)
  );
  const isBackground = Boolean(options.background);
  const isReloadIfClean = Boolean(options.reloadIfClean);

  if (isReloadIfClean && (!existingMatchesWs || !existing || existing.dirty)) {
    return;
  }

  // Preserve dirty local buffers unless the caller explicitly forces a disk reload.
  if (existingMatchesWs && existing && existing.loaded && !options.forceReload && !isReloadIfClean) {
    state.activeTabPath = clean;
    if (options.mode) state.editorMode = options.mode;
    else if (state.editorMode !== 'code' && !options.keepMode) state.editorMode = 'code';
    renderTabs();
    renderEditorArea();
    renderFileTree();
    if (typeof options.line === 'number') {
      jumpToLine(options.line, options.col || 1);
    }
    if (!options.skipSessionNotify) {
      notifySessionAction(
        { action: 'focus_tab', rel_path: clean },
        true,
        { workspacePath: targetWsPath, workspaceEpoch: targetWsEpoch }
      );
    }
    return;
  }

  const baselineContent = existingMatchesWs && existing ? existing.content : null;
  const baselineSha = existingMatchesWs && existing ? existing.contentSha256 : null;

  try {
    const res = await callTool('file_read', { rel_path: clean });
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) {
      return;
    }

    const text = typeof res.content === 'string' ? res.content : '';
    const sha = typeof res.content_sha256 === 'string' && res.content_sha256.trim()
      ? res.content_sha256.trim()
      : null;
    const lang = detectLanguage(clean, res.language || '');

    const currentTab = state.tabs.get(clean);
    const currentMatchesWs = Boolean(
      currentTab && (!currentTab.workspacePath || currentTab.workspacePath === targetWsPath)
    );

    if (isBackground || isReloadIfClean) {
      // Tab may have been closed while background file_read was in flight.
      if (!currentMatchesWs || !currentTab) {
        return;
      }
      // Recheck live buffer state before applying a background reload so newly typed edits are never clobbered.
      const modifiedDuringRead =
        currentTab.dirty ||
        (baselineContent !== null && currentTab.content !== baselineContent);
      if (modifiedDuringRead) {
        if (sha && currentTab.contentSha256 && sha !== currentTab.contentSha256) {
          currentTab.remoteSha256 = sha;
          currentTab.conflict = {
            currentSha256: sha,
            message: 'File changed on disk while you had unsaved edits. Local buffer preserved.',
            diffPreview: findLatestDiffForFile(clean, sha),
          };
        }
        renderTabs();
        renderEditorArea();
        renderStatusBar();
        return;
      }
      if (baselineSha !== null && currentTab.contentSha256 !== baselineSha) {
        return;
      }

      currentTab.workspacePath = targetWsPath;
      currentTab.content = text;
      currentTab.savedContent = text;
      currentTab.contentSha256 = sha;
      currentTab.remoteSha256 = null;
      currentTab.dirty = false;
      currentTab.conflict = null;
      currentTab.language = lang;
      currentTab.truncated = Boolean(res.truncated);
      currentTab.sizeBytes = typeof res.size_bytes === 'number' ? res.size_bytes : null;
      currentTab.lineCount = typeof res.line_count === 'number' ? res.line_count : text.split('\n').length;
      currentTab.loaded = true;

      renderTabs();
      renderEditorArea();
      renderFileTree();
      renderStatusBar();
      return;
    }

    if (currentMatchesWs && currentTab && currentTab.dirty && !options.forceReload) {
      // Never silently clobber a dirty buffer.
      currentTab.remoteSha256 = sha;
      if (sha && currentTab.contentSha256 && sha !== currentTab.contentSha256) {
        currentTab.conflict = {
          currentSha256: sha,
          message: 'File changed on disk while you had unsaved edits. Local buffer preserved.',
          diffPreview: findLatestDiffForFile(clean, sha),
        };
      }
      state.activeTabPath = clean;
    } else {
      const prevCursor = currentMatchesWs && currentTab ? currentTab.cursor : { line: 1, col: 1 };
      const prevScrollTop = currentMatchesWs && currentTab ? currentTab.scrollTop : 0;
      const prevScrollLeft = currentMatchesWs && currentTab ? currentTab.scrollLeft : 0;
      const tab = createTabModel(clean, {
        workspacePath: targetWsPath,
        content: text,
        savedContent: text,
        contentSha256: sha,
        language: lang,
        truncated: Boolean(res.truncated),
        sizeBytes: typeof res.size_bytes === 'number' ? res.size_bytes : null,
        lineCount: typeof res.line_count === 'number' ? res.line_count : text.split('\n').length,
        cursor: prevCursor,
        lastActor: currentMatchesWs && currentTab ? currentTab.lastActor : null,
        loaded: true,
      });
      tab.scrollTop = prevScrollTop;
      tab.scrollLeft = prevScrollLeft;
      state.tabs.set(clean, tab);
      ensureTabInOrder(clean);
      state.activeTabPath = clean;
    }

    if (options.mode) state.editorMode = options.mode;
    else if (!options.keepMode) state.editorMode = 'code';
    state.diffSource = 'local';
    state.customDiff = null;

    renderTabs();
    renderEditorArea();
    renderFileTree();
    renderStatusBar();

    if (typeof options.line === 'number') {
      jumpToLine(options.line, options.col || 1);
    }
    if (!options.skipSessionNotify) {
      notifySessionAction(
        { action: 'focus_tab', rel_path: clean },
        true,
        { workspacePath: targetWsPath, workspaceEpoch: targetWsEpoch }
      );
    }
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    showToast(`Could not read ${clean}: ${err.message}`, 'error');
  }
}

async function closeTab(relPath) {
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  const tab = state.tabs.get(relPath);
  if (!tab) return;
  if (tab.dirty) {
    const ok = await openDialog({
      title: 'Unsaved Changes',
      message: `"${tab.name}" has unsaved edits. Close and discard your changes?`,
      confirmLabel: 'Discard & Close',
      danger: true,
    });
    if (!ok || !isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
  }
  removeTabLocally(relPath);
  renderTabs();
  renderEditorArea();
  renderFileTree();
  renderStatusBar();
  notifySessionAction(
    { action: 'close_tab', rel_path: relPath },
    true,
    { workspacePath: targetWsPath, workspaceEpoch: targetWsEpoch }
  );
}

async function saveActiveTab({ force = false } = {}) {
  const tab = activeTab();
  if (!tab) return;
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath || (tab.workspacePath && tab.workspacePath !== targetWsPath)) {
    showToast('Cannot save buffer from an inactive workspace.', 'warn');
    return;
  }
  if (!tab.loaded) {
    showToast(`Cannot save ${tab.relPath} until the full file is loaded.`, 'warn');
    return;
  }
  if (tab.truncated) {
    showToast(
      `Cannot save ${tab.relPath}: only a truncated preview is loaded. Use Patch (file_patch) for safe edits.`,
      'warn',
      5000
    );
    return;
  }

  const submittedContent = tab.content;
  const payload = {
    rel_path: tab.relPath,
    content: submittedContent,
    create_parents: false,
    actor: 'human',
  };
  if (!force) {
    if (tab.contentSha256) {
      payload.expected_sha256 = tab.contentSha256;
    }
  } else if (tab.conflict && tab.conflict.currentSha256) {
    payload.expected_sha256 = tab.conflict.currentSha256;
  }

  try {
    const res = await callTool('file_write', payload);
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) {
      return;
    }
    const nextSha = typeof res.content_sha256 === 'string' && res.content_sha256.trim()
      ? res.content_sha256.trim()
      : tab.contentSha256;
    if (state.tabs.get(tab.relPath) === tab) {
      tab.savedContent = submittedContent;
      tab.contentSha256 = nextSha;
      tab.remoteSha256 = null;
      tab.dirty = tab.content !== tab.savedContent;
      tab.conflict = null;
      tab.lastActor = 'human';
      tab.lineCount = tab.content.split('\n').length;
    }
    showToast(
      tab.dirty
        ? `Saved ${tab.relPath} (newer unsaved edits remain)`
        : `Saved ${tab.relPath}`,
      'ok'
    );
    renderTabs();
    renderEditorArea();
    renderFileTree();
    renderStatusBar();
    refreshGitStatus();
    syncSessionState({ force: true });
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) {
      return;
    }
    if (err instanceof BridgeError && err.isFileConflict) {
      if (state.tabs.get(tab.relPath) === tab) {
        tab.conflict = {
          currentSha256: err.currentSha256 || null,
          message: err.message || 'File was modified on disk since you loaded it.',
          diffPreview: err.diffPreview || null,
        };
        tab.remoteSha256 = err.currentSha256 || null;
      }
      showToast(`Save conflict on ${tab.name} (409). Your edits are preserved.`, 'warn', 5000);
      renderTabs();
      renderEditorArea();
      renderStatusBar();
      return;
    }
    showToast(`Save failed: ${err.message}`, 'error');
  }
}

/* ==================== Surgical Patch Modal (file_patch) ==================== */

function openPatchModal() {
  const tab = activeTab();
  if (!tab) {
    showToast('Open a file before applying a surgical patch.', 'warn');
    return;
  }
  if (tab.dirty) {
    showToast('Save or reload your dirty buffer before applying a disk patch.', 'warn');
    return;
  }
  dom.patchFileLabel.textContent = tab.relPath;
  dom.patchShaLabel.textContent = tab.contentSha256 ? `sha256:${shortSha(tab.contentSha256)}` : 'no sha';

  const ta = dom.editorTextarea;
  const selected = ta && ta.selectionEnd > ta.selectionStart
    ? ta.value.slice(ta.selectionStart, ta.selectionEnd)
    : '';
  dom.patchTargetText.value = selected;
  dom.patchReplacementText.value = selected;
  dom.patchStartLine.value = String(tab.cursor.line || 1);
  dom.patchEndLine.value = String(tab.cursor.line || 1);
  dom.patchReplaceAll.checked = false;
  setPatchMode('target');
  dom.patchOverlay.classList.remove('hidden');
  dom.patchTargetText.focus();
}

function setPatchMode(mode) {
  state.patchMode = mode;
  dom.btnPatchModeTarget.classList.toggle('active', mode === 'target');
  dom.btnPatchModeLines.classList.toggle('active', mode === 'lines');
  dom.patchTargetGroup.classList.toggle('hidden', mode !== 'target');
  dom.patchLinesGroup.classList.toggle('hidden', mode !== 'lines');
}

async function submitPatchForm(event) {
  event.preventDefault();
  const tab = activeTab();
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!tab || !tab.contentSha256) {
    showToast('Active file SHA-256 is required for file_patch.', 'warn');
    return;
  }
  if (!targetWsPath || (tab.workspacePath && tab.workspacePath !== targetWsPath)) {
    showToast('Cannot patch buffer from an inactive workspace.', 'warn');
    return;
  }
  const payload = {
    rel_path: tab.relPath,
    expected_sha256: tab.contentSha256,
    replacement: dom.patchReplacementText.value,
    actor: 'human',
  };
  if (state.patchMode === 'target') {
    const target = dom.patchTargetText.value;
    if (!target) {
      showToast('Enter exact target text to replace.', 'warn');
      return;
    }
    payload.target = target;
    payload.replace_all = Boolean(dom.patchReplaceAll.checked);
  } else {
    payload.start_line = Number.parseInt(dom.patchStartLine.value, 10) || 1;
    payload.end_line = Number.parseInt(dom.patchEndLine.value, 10) || payload.start_line;
  }
  try {
    await callTool('file_patch', payload);
    dom.patchOverlay.classList.add('hidden');
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    showToast(`Patched ${tab.relPath}`, 'ok');
    await openFile(tab.relPath, {
      forceReload: true,
      skipSessionNotify: true,
      workspacePath: targetWsPath,
      workspaceEpoch: targetWsEpoch,
    });
    await Promise.allSettled([refreshGitStatus(), syncSessionState({ force: true })]);
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) {
      dom.patchOverlay.classList.add('hidden');
      return;
    }
    if (err instanceof BridgeError && err.isFileConflict) {
      if (state.tabs.get(tab.relPath) === tab) {
        tab.conflict = {
          currentSha256: err.currentSha256 || null,
          message: err.message,
          diffPreview: err.diffPreview || null,
        };
      }
      dom.patchOverlay.classList.add('hidden');
      renderEditorArea();
    }
    showToast(`Patch failed: ${err.message}`, 'error');
  }
}

/* ==================== Live Co-Drive Session Sync ==================== */

async function notifySessionAction(payload, retry = true, context = {}) {
  if (!state.connected) return false;
  const targetWsPath = context.workspacePath ?? activeWorkspacePath();
  const targetWsEpoch = context.workspaceEpoch ?? state.workspaceEpoch;
  if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return false;
  try {
    const body = { ...payload };
    if (typeof state.sessionRevision === 'number') {
      body.expected_revision = state.sessionRevision;
    }
    const res = await callTool('ide_session_state', body);
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return false;
    if (typeof res.revision === 'number') {
      state.sessionRevision = res.revision;
      renderStatusBar();
      renderCoDriveSidebar();
    }
    return true;
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return false;
    if (retry && err instanceof BridgeError && err.isRevisionConflict) {
      if (typeof err.currentRevision === 'number') {
        state.sessionRevision = err.currentRevision;
      } else {
        await syncSessionState({ force: true });
      }
      if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return false;
      return notifySessionAction(payload, false, {
        workspacePath: targetWsPath,
        workspaceEpoch: targetWsEpoch,
      });
    }
    return false;
  }
}

function getLatestDiffsByPath(diffs) {
  const latest = new Map();
  if (!Array.isArray(diffs)) return latest;
  for (const item of diffs) {
    const rel = normalizeRelPath(item?.rel_path || item?.file || '');
    if (!rel) continue;
    const prev = latest.get(rel);
    if (!prev) {
      latest.set(rel, item);
      continue;
    }
    const itemId = typeof item?.id === 'number' ? item.id : null;
    const prevId = typeof prev?.id === 'number' ? prev.id : null;
    if (itemId !== null && prevId !== null) {
      if (itemId > prevId) latest.set(rel, item);
      continue;
    }
    const itemTs = typeof item?.ts === 'number' ? item.ts : null;
    const prevTs = typeof prev?.ts === 'number' ? prev.ts : null;
    if (itemTs !== null && prevTs !== null && itemTs > prevTs) {
      latest.set(rel, item);
    }
  }
  return latest;
}

async function syncSessionState({ force = false } = {}) {
  if (!state.connected) return;
  if (state.syncInFlight) {
    if (force) state.pendingForcedSync = true;
    return;
  }
  state.syncInFlight = true;
  const epochBeforeGet = state.workspaceEpoch;
  try {
    const res = await callTool('ide_session_state', { action: 'get' });
    if (state.workspaceEpoch !== epochBeforeGet) {
      return;
    }

    const prevRev = state.sessionRevision;
    const nextRev = typeof res.revision === 'number' ? res.revision : prevRev;
    let workspaceSwitched = false;

    if (res.active_workspace) {
      const nextWs = normalizeWorkspaceObj(res.active_workspace);
      if (nextWs && nextWs.path && nextWs.path !== activeWorkspacePath()) {
        workspaceSwitched = switchWorkspaceContext(nextWs, {
          notifyStash: Boolean(state.activeWorkspace),
        });
      }
    } else if (state.activeWorkspace) {
      workspaceSwitched = switchWorkspaceContext(null, { notifyStash: true });
    }

    const syncEpoch = state.workspaceEpoch;
    const syncWsPath = activeWorkspacePath();
    const revChanged = force || workspaceSwitched || nextRev !== prevRev;
    state.sessionRevision = nextRev;

    if (workspaceSwitched) {
      renderWorkspaceControls();
      renderFileTree();
      renderSearchResults();
      renderGitPanel();
      renderProblems();
    }

    state.activity = Array.isArray(res.activity) ? res.activity : [];
    state.recentDiffs = Array.isArray(res.recent_diffs) ? res.recent_diffs : [];

    // Merge remote open_tabs while strictly preserving dirty local buffers!
    const remoteTabs = Array.isArray(res.open_tabs) ? res.open_tabs : [];
    const reloadQueue = [];
    const liveTabHashes = new Map();
    const remoteTabSet = new Set();

    for (const entry of remoteTabs) {
      const rel = normalizeRelPath(typeof entry === 'string' ? entry : entry?.rel_path || entry?.path || '');
      if (!rel) continue;
      remoteTabSet.add(rel);
      const rawSha = typeof entry === 'object' && typeof entry.content_sha256 === 'string'
        ? entry.content_sha256.trim()
        : '';
      const remoteSha = rawSha || null;
      if (remoteSha) {
        liveTabHashes.set(rel, remoteSha);
      }
      const actor = typeof entry === 'object' ? (entry.last_actor || entry.actor || null) : null;
      const existing = state.tabs.get(rel);

      if (!existing) {
        const tab = createTabModel(rel, {
          workspacePath: syncWsPath,
          contentSha256: remoteSha,
          lastActor: actor,
          loaded: false,
        });
        state.tabs.set(rel, tab);
        ensureTabInOrder(rel);
      } else {
        if (actor) existing.lastActor = actor;
        if (!existing.loaded && remoteSha && !existing.contentSha256) {
          existing.contentSha256 = remoteSha;
        }
        if (remoteSha && existing.contentSha256) {
          if (remoteSha !== existing.contentSha256) {
            if (existing.dirty) {
              // Preserve dirty local edits and surface conflict notice.
              existing.remoteSha256 = remoteSha;
              existing.conflict = {
                currentSha256: remoteSha,
                message: `Updated on disk by ${actor || 'agent'} while you have unsaved edits. Buffer preserved.`,
                diffPreview: findLatestDiffForFile(rel, remoteSha),
              };
            } else if (!reloadQueue.includes(rel)) {
              reloadQueue.push(rel);
            }
          } else if (existing.conflict) {
            // Live tab hash matches the editor baseline; clear any stale conflict.
            existing.remoteSha256 = null;
            existing.conflict = null;
          }
        }
      }
    }

    // Prune clean tabs that were closed, renamed, or deleted remotely on revision change.
    if (revChanged && !workspaceSwitched) {
      for (const [rel, tab] of Array.from(state.tabs.entries())) {
        if (!remoteTabSet.has(rel) && tab && !tab.dirty) {
          removeTabLocally(rel);
        }
      }
    }

    // Fallback: detect agent edits using only the latest diff per path when open_tabs lacks a live hash.
    if (revChanged && state.recentDiffs.length > 0) {
      const latestDiffs = getLatestDiffsByPath(state.recentDiffs);
      for (const [rel, diffItem] of latestDiffs.entries()) {
        if (liveTabHashes.has(rel)) continue;
        const rawSha = typeof diffItem?.content_sha256 === 'string'
          ? diffItem.content_sha256.trim()
          : (typeof diffItem?.new_sha256 === 'string' ? diffItem.new_sha256.trim() : '');
        const newSha = rawSha || null;
        const tab = state.tabs.get(rel);
        if (tab && newSha && tab.contentSha256 && newSha !== tab.contentSha256) {
          if (tab.dirty) {
            tab.remoteSha256 = newSha;
            tab.conflict = {
              currentSha256: newSha,
              message: `Updated by ${diffItem.actor || 'agent'} while you have unsaved edits. Buffer preserved.`,
              diffPreview: diffItem.diff || diffItem.unified_diff || null,
            };
          } else if (!reloadQueue.includes(rel)) {
            reloadQueue.push(rel);
          }
        }
      }
    }

    // Focus remote active tab if none is open yet, or background-reload the active tab only if still clean.
    const remoteActive = normalizeRelPath(
      typeof res.active_tab === 'string' ? res.active_tab : res.active_tab?.rel_path || ''
    );
    if (!state.activeTabPath && remoteActive && state.tabs.has(remoteActive)) {
      await openFile(remoteActive, {
        skipSessionNotify: true,
        workspacePath: syncWsPath,
        workspaceEpoch: syncEpoch,
      });
    } else if (state.activeTabPath && reloadQueue.includes(state.activeTabPath)) {
      const curTab = state.tabs.get(state.activeTabPath);
      if (curTab && !curTab.dirty) {
        await openFile(state.activeTabPath, {
          reloadIfClean: true,
          background: true,
          skipSessionNotify: true,
          keepMode: true,
          workspacePath: syncWsPath,
          workspaceEpoch: syncEpoch,
        });
      }
    }

    if (!isCurrentWorkspace(syncWsPath, syncEpoch)) {
      return;
    }

    // Quietly mark non-active clean tabs that changed on disk as unloaded so they refresh on click.
    for (const rel of reloadQueue) {
      if (rel !== state.activeTabPath) {
        const tab = state.tabs.get(rel);
        if (tab && !tab.dirty) {
          tab.loaded = false;
        }
      }
    }

    renderCoDriveBanner();
    renderCoDriveSidebar();
    renderDrawerTimeline();
    renderTabs();
    renderEditorArea();
    renderStatusBar();

    if (workspaceSwitched && isCurrentWorkspace(syncWsPath, syncEpoch)) {
      refreshTree();
      refreshGitStatus();
      refreshWorkspaces();
    }
  } catch (_err) {
    // Non-fatal during background poll.
  } finally {
    state.syncInFlight = false;
    if (state.pendingForcedSync) {
      state.pendingForcedSync = false;
      syncSessionState({ force: true });
    }
  }
}

function findLatestDiffForFile(relPath, expectedSha = null) {
  const clean = normalizeRelPath(relPath);
  const latestByPath = getLatestDiffsByPath(state.recentDiffs);
  const latest = latestByPath.get(clean);
  if (latest) {
    const latestSha = typeof latest?.content_sha256 === 'string'
      ? latest.content_sha256.trim()
      : (typeof latest?.new_sha256 === 'string' ? latest.new_sha256.trim() : '');
    if (!expectedSha || !latestSha || latestSha === expectedSha) {
      return latest.diff || latest.unified_diff || null;
    }
  }
  if (expectedSha) {
    for (const item of state.recentDiffs) {
      const p = normalizeRelPath(item?.rel_path || item?.file || '');
      if (p !== clean) continue;
      const itemSha = typeof item?.content_sha256 === 'string'
        ? item.content_sha256.trim()
        : (typeof item?.new_sha256 === 'string' ? item.new_sha256.trim() : '');
      if (itemSha === expectedSha) {
        return item.diff || item.unified_diff || null;
      }
    }
  }
  return null;
}

/* ==================== Search, Git, Diagnostics, Runner, Power Pack ==================== */

async function runCodeSearch(event) {
  if (event) event.preventDefault();
  const query = dom.searchQuery.value.trim();
  if (!query) return;
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) {
    showToast('Open a workspace before searching.', 'warn');
    return;
  }
  const payload = {
    query,
    regex: state.searchRegex,
    case_sensitive: state.searchCase,
    max_results: 200,
  };
  const glob = dom.searchGlob.value.trim();
  const relPath = normalizeRelPath(dom.searchPath.value.trim());
  if (glob) payload.glob = glob;
  if (relPath) payload.rel_path = relPath;

  dom.searchMeta.textContent = 'Searching...';
  try {
    const res = await callTool('code_search', payload);
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    state.searchResults = Array.isArray(res.results) ? res.results : [];
    const engine = res.engine ? ` via ${res.engine}` : '';
    state.searchMeta = `${state.searchResults.length} hits${res.truncated ? '+' : ''}${engine}`;
    renderSearchResults();
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    state.searchMeta = 'Error';
    renderSearchResults();
    showToast(`Search failed: ${err.message}`, 'error');
  }
}

async function refreshGitStatus() {
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) {
    state.gitStatus = null;
    renderGitPanel();
    renderStatusBar();
    return;
  }
  try {
    const res = await callTool('git_status', { log_limit: 15 });
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    state.gitStatus = res;
    renderGitPanel();
    renderStatusBar();
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    state.gitStatus = { is_git_repo: false, error_message: err.message };
    renderGitPanel();
    renderStatusBar();
  }
}

async function runGitAction(action, relPath, options = {}) {
  const clean = normalizeRelPath(relPath);
  if (!clean) return;
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) return;
  const staged = Boolean(options && options.staged);

  if (action === 'discard_file') {
    const ok = await openDialog({
      title: 'Discard Git Changes',
      message: `Discard unstaged working-tree changes in "${clean}"? This cannot be undone.`,
      confirmLabel: 'Discard Changes',
      danger: true,
    });
    if (!ok || !isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
  }
  const payload = { action, paths: [clean] };
  if (action === 'diff_file' && staged) {
    payload.staged = true;
  }
  try {
    const res = await callTool('git_action', payload);
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    if (action === 'diff_file') {
      const diffText = typeof res.diff === 'string' ? res.diff : '';
      openCustomDiff(`Git Diff (${staged ? 'staged' : 'working'}): ${clean}`, clean, diffText);
      return;
    }
    showToast(`Git ${action}: ${clean}`, 'ok');
    await refreshGitStatus();
    if (action === 'discard_file' && isCurrentWorkspace(targetWsPath, targetWsEpoch) && state.tabs.has(clean)) {
      const tab = state.tabs.get(clean);
      if (tab && !tab.dirty) {
        await openFile(clean, {
          reloadIfClean: true,
          background: true,
          skipSessionNotify: true,
          workspacePath: targetWsPath,
          workspaceEpoch: targetWsEpoch,
        });
      }
    }
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    showToast(`Git ${action} failed: ${err.message}`, 'error');
  }
}

async function loadGitDiffForActive(staged = false) {
  const tab = activeTab();
  if (!tab) return;
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) return;
  try {
    const res = await callTool('git_status', { rel_path: tab.relPath, staged, log_limit: 5 });
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    const diffText = typeof res.diff === 'string' ? res.diff : '';
    openCustomDiff(`Git Diff (${staged ? 'staged' : 'working'}): ${tab.relPath}`, tab.relPath, diffText);
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    showToast(`Git diff failed: ${err.message}`, 'error');
  }
}

async function runDiagnostics(relPath = '') {
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) {
    showToast('Open a workspace to run diagnostics.', 'warn');
    return;
  }
  const clean = normalizeRelPath(relPath);
  try {
    const payload = clean ? { rel_path: clean } : {};
    const res = await callTool('diagnostics_check', payload);
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    state.diagnostics = Array.isArray(res.diagnostics) ? res.diagnostics : [];
    const errors = state.diagnostics.filter((d) => String(d.severity || '').toLowerCase() === 'error').length;
    const warnings = state.diagnostics.length - errors;
    dom.drawerProblemsSummary.textContent =
      state.diagnostics.length === 0
        ? `Clean (${clean || 'workspace'})`
        : `${errors} errors, ${warnings} warnings (${clean || 'workspace'})`;
    renderProblems();
    renderGutter();
    renderStatusBar();
    showToast(
      state.diagnostics.length === 0 ? 'Diagnostics: 0 problems found' : `Diagnostics: ${state.diagnostics.length} item(s)`,
      errors > 0 ? 'warn' : 'ok'
    );
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    showToast(`Diagnostics failed: ${err.message}`, 'error');
  }
}

async function runCommand(event) {
  if (event) event.preventDefault();
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) {
    showToast('Open a workspace before running commands.', 'warn');
    return;
  }
  const preset = dom.runnerPreset.value || 'unittest';
  const args = parseArgsString(dom.runnerArgs.value);
  const timeoutRaw = Number.parseInt(dom.runnerTimeout.value, 10);
  const timeoutSeconds = Number.isFinite(timeoutRaw) ? Math.min(120, Math.max(5, timeoutRaw)) : 60;

  const payload = { preset, timeout_seconds: timeoutSeconds };
  if (args.length > 0) payload.args = args;

  dom.btnRunnerExec.disabled = true;
  dom.runnerStatusPill.classList.remove('hidden', 'meta-pill-ok', 'meta-pill-err');
  dom.runnerStatusPill.textContent = 'Running...';
  dom.runnerCmdPreview.textContent = `Running preset "${preset}"${args.length ? ` ${args.join(' ')}` : ''}...`;
  setChildren(dom.runnerOutput, [document.createTextNode('Executing bounded command...\n')]);

  try {
    const res = await callTool('command_run', payload, { timeoutMs: (timeoutSeconds + 15) * 1000 });
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    const exitCode = res.exit_code ?? res.returncode ?? 0;
    const duration = res.duration_ms ?? res.elapsed_ms ?? null;
    const cmdText = Array.isArray(res.command) ? res.command.join(' ') : String(res.command || preset);
    dom.runnerCmdPreview.textContent = `$ ${cmdText}`;
    dom.runnerStatusPill.textContent = `exit ${exitCode}${duration !== null ? ` • ${duration}ms` : ''}${res.timed_out ? ' • TIMEOUT' : ''}`;
    dom.runnerStatusPill.classList.add(exitCode === 0 ? 'meta-pill-ok' : 'meta-pill-err');

    const chunks = [];
    if (res.stdout) chunks.push(document.createTextNode(String(res.stdout)));
    if (res.stderr) {
      if (res.stdout && !String(res.stdout).endsWith('\n')) {
        chunks.push(document.createTextNode('\n'));
      }
      chunks.push(createEl('span', { className: 'runner-stderr', text: String(res.stderr) }));
    }
    if (chunks.length === 0) {
      chunks.push(document.createTextNode('(no output)'));
    }
    setChildren(dom.runnerOutput, chunks);
    syncSessionState({ force: true });
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    dom.runnerStatusPill.textContent = 'Failed';
    dom.runnerStatusPill.classList.add('meta-pill-err');
    setChildren(dom.runnerOutput, [createEl('span', { className: 'runner-stderr', text: err.message })]);
    showToast(`Command failed: ${err.message}`, 'error');
  } finally {
    dom.btnRunnerExec.disabled = false;
  }
}

async function refreshPowerpackStatus() {
  try {
    const res = await callTool('vscode_server_status', {});
    state.powerpack = res;
    renderPowerpack();
  } catch (err) {
    state.powerpack = { error: err.message };
    renderPowerpack();
  }
}

let outlineRequest = 0;

async function refreshSymbolOutline(relPath = '') {
  const request = ++outlineRequest;
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  const clean = normalizeRelPath(relPath || activeTab()?.relPath || '');
  state.outlinePath = clean || null;
  state.outlineSymbols = [];
  state.outlineParser = '';
  state.outlineWarning = '';
  renderOutlinePanel();
  if (!targetWsPath || !clean) return;
  try {
    const res = await callTool('symbol_outline', { rel_path: clean, max_symbols: 250 });
    if (request !== outlineRequest || !isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    state.outlinePath = res.rel_path || clean;
    state.outlineSymbols = Array.isArray(res.symbols) ? res.symbols : [];
    state.outlineParser = String(res.parser || '');
    state.outlineWarning = String(res.parse_warning || '');
    renderOutlinePanel();
  } catch (err) {
    if (request !== outlineRequest || !isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    state.outlinePath = clean;
    state.outlineSymbols = [];
    state.outlineWarning = err.message;
    renderOutlinePanel();
  }
}

async function runRefactorPreview(event) {
  if (event) event.preventDefault();
  const targetWsPath = activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  if (!targetWsPath) {
    showToast('Open a workspace before previewing refactors.', 'warn');
    return;
  }
  const query = dom.refactorQuery.value;
  if (!query) {
    showToast('Enter a search pattern to preview.', 'warn');
    dom.refactorQuery.focus();
    return;
  }
  const payload = {
    query,
    replacement: dom.refactorReplacement.value,
    regex: state.refactorRegex,
    case_sensitive: state.refactorCase,
    whole_word: state.refactorWord,
    max_files: 30,
  };
  const glob = dom.refactorGlob.value.trim();
  const subPath = dom.refactorPath.value.trim();
  if (glob) payload.glob = glob;
  if (subPath) payload.rel_path = subPath;

  dom.btnRefactorPreview.disabled = true;
  dom.refactorSummary.textContent = 'Scanning workspace (read-only)...';
  try {
    const res = await callTool('refactor_preview', payload);
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    state.refactorPreview = res;
    renderRefactorPreview();
    showToast(
      `Refactor preview: ${res.total_replacements || 0} change(s) across ${res.matched_files || 0} file(s) (read-only)`,
      'ok'
    );
  } catch (err) {
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    state.refactorPreview = null;
    dom.refactorSummary.textContent = `Preview failed: ${err.message}`;
    renderRefactorPreview();
    showToast(`Refactor preview failed: ${err.message}`, 'error');
  } finally {
    dom.btnRefactorPreview.disabled = false;
  }
}

const OUTLINE_KIND_TAG = {
  class: 'CLS',
  function: 'FN',
  async_function: 'AFN',
  method: 'MTH',
  interface: 'INT',
  export: 'EXP',
  css_rule: 'CSS',
  json_key: 'KEY',
};

function renderOutlinePanel() {
  if (!dom.outlineList) return;
  const tab = activeTab();
  const targetPath = state.outlinePath || tab?.relPath || '';
  if (!targetPath) {
    dom.outlineCount.textContent = '0';
    dom.outlineFileLabel.textContent = 'Open a file to inspect symbols';
    setChildren(dom.outlineList, [
      createEl('div', { className: 'empty-hint', text: 'No active file selected.' }),
    ]);
    return;
  }
  dom.outlineFileLabel.textContent = state.outlineParser
    ? `${targetPath} · ${state.outlineParser}`
    : targetPath;

  const filter = state.outlineFilter.trim().toLowerCase();
  const filtered = state.outlineSymbols.filter((sym) => {
    if (!filter) return true;
    const hay = `${sym.name} ${sym.kind} ${sym.parent || ''}`.toLowerCase();
    return hay.includes(filter);
  });
  dom.outlineCount.textContent = String(filtered.length);

  if (filtered.length === 0) {
    const msg = state.outlineWarning
      ? state.outlineWarning
      : state.outlineSymbols.length === 0
        ? 'No symbols extracted for this file.'
        : 'No symbols match filter.';
    setChildren(dom.outlineList, [createEl('div', { className: 'empty-hint', text: msg })]);
    return;
  }

  const rows = filtered.map((sym) => {
    const lineRange = sym.end_line && sym.end_line > sym.line
      ? `L${sym.line}-${sym.end_line}`
      : `L${sym.line}`;
    const mainNodes = [
      createEl('span', {
        className: `outline-kind outline-kind-${sym.kind}`,
        text: OUTLINE_KIND_TAG[sym.kind] || sym.kind.slice(0, 3).toUpperCase(),
      }),
      createEl('span', { className: 'outline-name', text: sym.name }),
    ];
    if (sym.parent) {
      mainNodes.push(createEl('span', { className: 'outline-parent', text: `@${sym.parent}` }));
    }
    return createEl(
      'div',
      {
        className: 'outline-row',
        title: sym.detail || `${sym.kind} ${sym.name} (${lineRange})`,
        onClick: () => {
          if (activeTab()?.relPath === targetPath) {
            jumpToLine(sym.line, 1);
          } else {
            openFile(targetPath, { line: sym.line, col: 1 });
          }
        },
      },
      [
        createEl('div', { className: 'outline-row-main' }, mainNodes),
        createEl('span', { className: 'outline-lines', text: lineRange }),
      ]
    );
  });
  setChildren(dom.outlineList, rows);
}

function renderRefactorPreview() {
  if (!dom.refactorResults) return;
  const preview = state.refactorPreview;
  if (!preview) {
    setChildren(dom.refactorResults, [
      createEl('div', {
        className: 'empty-hint',
        text: 'Enter Find & Replace to preview diffs safely before patching.',
      }),
    ]);
    return;
  }
  const files = Array.isArray(preview.files) ? preview.files : [];
  dom.refactorSummary.textContent =
    `${preview.matched_files || 0} file(s) · ${preview.total_replacements || 0} replacement(s) · scanned ${preview.files_scanned || 0}${preview.truncated ? ' (truncated)' : ''}`;

  if (files.length === 0) {
    setChildren(dom.refactorResults, [
      createEl('div', { className: 'empty-hint', text: 'Zero matches found in scope.' }),
    ]);
    return;
  }

  const rows = files.map((item) =>
    createEl('div', { className: 'refactor-hit' }, [
      createEl('div', { className: 'refactor-hit-head' }, [
        createEl('span', {
          className: 'refactor-hit-path',
          text: item.rel_path,
          title: item.rel_path,
          onClick: () => openFile(item.rel_path),
        }),
        createEl('span', { className: 'refactor-count', text: `${item.replacements}x` }),
      ]),
      createEl('div', { className: 'refactor-hit-actions' }, [
        createEl('span', {
          className: 'meta-pill',
          text: item.content_sha256 ? `sha:${shortSha(item.content_sha256)}` : '',
        }),
        createEl('button', {
          className: 'mini-action-btn',
          type: 'button',
          text: 'Preview Diff',
          onClick: () =>
            openCustomDiff(
              `Refactor Preview (read-only): ${item.rel_path}`,
              item.rel_path,
              item.diff || ''
            ),
        }),
      ]),
    ])
  );
  setChildren(dom.refactorResults, rows);
}

/* ==================== Rendering ==================== */

function renderWorkspaceControls() {
  const options = [];
  if (state.workspaces.length === 0) {
    options.push(createEl('option', { value: '', text: 'No saved workspaces' }));
  } else {
    for (const ws of state.workspaces) {
      const opt = createEl('option', { value: ws.path, text: ws.name });
      if (state.activeWorkspace && state.activeWorkspace.path === ws.path) {
        opt.selected = true;
      }
      options.push(opt);
    }
  }
  setChildren(dom.workspaceSelect, options);

  dom.headerWorkspaceLabel.textContent = state.activeWorkspace
    ? state.activeWorkspace.name
    : 'No workspace open';

  const rootChips = state.allowedRoots.map((root) =>
    createEl('button', {
      className: 'root-chip',
      type: 'button',
      text: root,
      title: `Use root prefix ${root}`,
      onClick: () => {
        dom.workspacePathInput.value = root;
        dom.workspacePathInput.focus();
      },
    })
  );
  setChildren(dom.allowedRootsList, rootChips);
}

function renderWelcomeRecent() {
  if (state.recentFiles.length === 0) {
    setChildren(dom.welcomeRecentFiles, [
      createEl('div', { className: 'empty-hint', text: 'No recent files yet. Open a workspace or press Ctrl+P.' }),
    ]);
    return;
  }
  const items = state.recentFiles.slice(0, 8).map((rel) =>
    createEl('button', {
      className: 'welcome-recent-btn',
      type: 'button',
      text: rel,
      onClick: () => openFile(rel),
    })
  );
  setChildren(dom.welcomeRecentFiles, items);
}

function renderFileTree() {
  if (!state.activeWorkspace) {
    setChildren(dom.fileTree, [
      createEl('div', { className: 'empty-hint', text: 'Click "Open" above to select a workspace under /mnt/e or /var/lib/agent-rocko.' }),
    ]);
    return;
  }
  if (state.treeEntries.length === 0) {
    setChildren(dom.fileTree, [
      createEl('div', { className: 'empty-hint', text: 'Workspace directory is empty.' }),
    ]);
    return;
  }

  const filter = state.treeFilter.trim().toLowerCase();
  const rows = [];

  if (filter) {
    const matches = state.treeEntries
      .filter((e) => !e.is_dir && e.rel_path.toLowerCase().includes(filter))
      .slice(0, 200);
    for (const entry of matches) {
      rows.push(buildTreeRow(entry, 0, true));
    }
  } else {
    const root = buildTreeStructure(state.treeEntries);
    function walk(node, depth) {
      const children = Array.from(node.children.values()).sort((a, b) => {
        if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1;
        return a.name.localeCompare(b.name);
      });
      for (const child of children) {
        rows.push(buildTreeRow(child, depth, false));
        if (child.is_dir && state.expandedDirs.has(child.rel_path)) {
          walk(child, depth + 1);
        }
      }
    }
    walk(root, 0);
  }

  if (rows.length === 0) {
    rows.push(createEl('div', { className: 'empty-hint', text: 'No matching files.' }));
  }
  setChildren(dom.fileTree, rows);
}

function buildTreeRow(node, depth, showFullPath) {
  const isActive = !node.is_dir && state.activeTabPath === node.rel_path;
  const tab = state.tabs.get(node.rel_path);
  const isExpanded = node.is_dir && state.expandedDirs.has(node.rel_path);
  const badge = node.is_dir
    ? { text: isExpanded ? '▾' : '▸', cls: 'tree-icon-dir' }
    : fileBadgeMeta(node.rel_path);

  const row = createEl('div', {
    className: `tree-row${isActive ? ' active' : ''}`,
    role: 'treeitem',
    title: node.rel_path,
    onClick: () => {
      if (node.is_dir) {
        if (state.expandedDirs.has(node.rel_path)) {
          state.expandedDirs.delete(node.rel_path);
          renderFileTree();
        } else {
          state.expandedDirs.add(node.rel_path);
          renderFileTree();
          if (!node.children || node.children.size === 0) {
            refreshTree(node.rel_path);
          }
        }
      } else {
        openFile(node.rel_path);
      }
    },
  });
  row.style.paddingLeft = `${8 + depth * 14}px`;

  const chevron = createEl('span', {
    className: 'tree-chevron',
    text: node.is_dir ? (isExpanded ? '▾' : '▸') : '',
  });
  const icon = createEl('span', {
    className: `tree-icon ${badge.cls}`,
    text: node.is_dir ? (isExpanded ? '[/]' : '[]') : badge.text,
  });
  const nameEl = createEl('span', {
    className: 'tree-name',
    text: showFullPath ? node.rel_path : node.name,
  });
  const dirtyDot = tab && tab.dirty
    ? createEl('span', { className: 'tree-dirty-dot', text: '●', title: 'Unsaved changes' })
    : null;

  const actions = createEl('div', { className: 'tree-row-actions' }, [
    createEl('button', {
      className: 'mini-action-btn',
      type: 'button',
      text: 'Ren',
      title: `Rename ${node.rel_path}`,
      onClick: (e) => {
        e.stopPropagation();
        handleRenameEntry(node.rel_path);
      },
    }),
    createEl('button', {
      className: 'mini-action-btn',
      type: 'button',
      text: 'Del',
      title: `Delete ${node.rel_path}`,
      onClick: (e) => {
        e.stopPropagation();
        handleDeleteEntry(node.rel_path);
      },
    }),
  ]);

  setChildren(row, [chevron, icon, nameEl, dirtyDot, actions]);
  return row;
}

function renderTabs() {
  if (state.activeView === 'outline' && state.connected && state.outlinePath !== (activeTab()?.relPath || null)) {
    refreshSymbolOutline();
  }
  const nodes = state.tabOrder
    .map((relPath) => state.tabs.get(relPath))
    .filter(Boolean)
    .map((tab) => {
      const isActive = tab.relPath === state.activeTabPath;
      const badge = fileBadgeMeta(tab.relPath);
      const tabEl = createEl('div', {
        className: `editor-tab${isActive ? ' active' : ''}${tab.conflict ? ' conflict' : ''}`,
        role: 'tab',
        'aria-selected': isActive ? 'true' : 'false',
        title: `${tab.relPath}${tab.dirty ? ' (unsaved)' : ''}`,
        onClick: () => openFile(tab.relPath),
      });

      const icon = createEl('span', { className: `tree-icon ${badge.cls}`, text: badge.text });
      const label = createEl('span', { className: 'tab-label', text: tab.name });
      const conflictMark = tab.conflict
        ? createEl('span', { className: 'tab-conflict-mark', text: '!', title: 'Disk conflict' })
        : null;
      const dirtyMark = tab.dirty
        ? createEl('span', { className: 'tab-dirty', text: '●', title: 'Unsaved changes' })
        : null;
      const closeBtn = createEl('button', {
        className: 'tab-close',
        type: 'button',
        text: '×',
        'aria-label': `Close ${tab.name}`,
        onClick: (e) => {
          e.stopPropagation();
          closeTab(tab.relPath);
        },
      });
      setChildren(tabEl, [icon, label, conflictMark, dirtyMark, closeBtn]);
      return tabEl;
    });

  setChildren(dom.tabsStrip, nodes);
}

function renderEditorArea() {
  const tab = activeTab();
  const showCustomDiff = state.editorMode !== 'code' && state.diffSource !== 'local' && state.customDiff;

  if (!tab && !showCustomDiff) {
    dom.editorBreadcrumb.classList.add('hidden');
    dom.conflictBanner.classList.add('hidden');
    dom.codeEditorSurface.classList.add('hidden');
    dom.diffSurface.classList.add('hidden');
    dom.editorWelcome.classList.remove('hidden');
    dom.btnSaveFile.disabled = true;
    dom.btnOpenPatch.disabled = true;
    dom.btnCheckFile.disabled = true;
    return;
  }

  dom.editorWelcome.classList.add('hidden');
  const canFullSave = Boolean(tab && tab.loaded && !tab.truncated);
  dom.btnSaveFile.disabled = !canFullSave;
  dom.btnSaveFile.title = tab && tab.truncated
    ? 'Full-file save disabled for truncated preview; use Patch (file_patch) for safe edits'
    : 'Save File (Ctrl+S)';
  if (dom.btnConflictOverwrite) {
    dom.btnConflictOverwrite.disabled = !canFullSave;
  }
  dom.btnOpenPatch.disabled = !tab || !tab.loaded;
  dom.btnCheckFile.disabled = !tab;

  if (tab) {
    dom.editorBreadcrumb.classList.remove('hidden');
    dom.breadcrumbPath.textContent = tab.relPath;
    dom.breadcrumbSha.textContent = tab.contentSha256 ? `sha256:${shortSha(tab.contentSha256)}` : 'unsaved';
    dom.breadcrumbStats.textContent = `${tab.lineCount} lines${tab.dirty ? ' • Modified' : ''}${tab.truncated ? ' • Truncated' : ''}`;
    if (tab.lastActor) {
      const info = classifyActor(tab.lastActor);
      dom.breadcrumbActor.className = `actor-badge ${info.cls}`;
      dom.breadcrumbActor.textContent = `last: ${info.label}`;
      dom.breadcrumbActor.classList.remove('hidden');
    } else {
      dom.breadcrumbActor.classList.add('hidden');
    }

    if (tab.conflict) {
      dom.conflictBanner.classList.remove('hidden');
      dom.conflictTitle.textContent = `Conflict on ${tab.name}`;
      dom.conflictDetail.textContent = tab.conflict.message || 'File changed on disk. Unsaved buffer preserved.';
    } else {
      dom.conflictBanner.classList.add('hidden');
    }
  } else {
    dom.editorBreadcrumb.classList.add('hidden');
    dom.conflictBanner.classList.add('hidden');
  }

  if (state.editorMode === 'code' && tab) {
    dom.diffSurface.classList.add('hidden');
    dom.codeEditorSurface.classList.remove('hidden');
    if (dom.editorTextarea.value !== tab.content) {
      dom.editorTextarea.value = tab.content;
    }
    dom.editorTextarea.scrollTop = tab.scrollTop || 0;
    dom.editorTextarea.scrollLeft = tab.scrollLeft || 0;
    renderCodeHighlight(tab);
    renderGutter();
    syncEditorScroll();
  } else {
    dom.codeEditorSurface.classList.add('hidden');
    dom.diffSurface.classList.remove('hidden');
    renderDiffView();
  }
}

function renderCodeHighlight(tab) {
  if (!tab) return;
  renderHighlightedCode(dom.editorHighlightCode, tab.content, tab.language);
}

function renderGutter() {
  const tab = activeTab();
  if (!tab) return;
  const lineCount = Math.max(1, tab.content.split('\n').length);
  const diagByLine = new Map();
  for (const d of state.diagnostics) {
    const file = normalizeRelPath(d.file || d.rel_path || '');
    if (file === tab.relPath && typeof d.line === 'number') {
      const sev = String(d.severity || 'warning').toLowerCase();
      if (!diagByLine.has(d.line) || sev === 'error') {
        diagByLine.set(d.line, sev);
      }
    }
  }

  const fragment = document.createDocumentFragment();
  for (let i = 1; i <= lineCount; i += 1) {
    const lineEl = document.createElement('div');
    lineEl.className = `gutter-line${tab.cursor.line === i ? ' active' : ''}`;
    const sev = diagByLine.get(i);
    if (sev) {
      const dot = document.createElement('span');
      dot.className = `gutter-diag-dot gutter-diag-${sev === 'error' ? 'error' : 'warning'}`;
      lineEl.appendChild(dot);
    }
    lineEl.appendChild(document.createTextNode(String(i)));
    fragment.appendChild(lineEl);
  }
  dom.editorGutter.replaceChildren(...[fragment].filter(Boolean));
}

function syncEditorScroll() {
  const ta = dom.editorTextarea;
  dom.editorHighlight.scrollTop = ta.scrollTop;
  dom.editorHighlight.scrollLeft = ta.scrollLeft;
  dom.editorGutter.scrollTop = ta.scrollTop;
  const tab = activeTab();
  if (tab) {
    tab.scrollTop = ta.scrollTop;
    tab.scrollLeft = ta.scrollLeft;
  }
}

function openCustomDiff(title, relPath, diffText) {
  state.diffSource = 'agent';
  state.customDiff = { title, relPath, diffText };
  if (state.editorMode === 'code') {
    setEditorMode('split');
  } else {
    renderEditorArea();
  }
}

function renderDiffView() {
  const tab = activeTab();
  let parsed = null;
  let sourceLabel = 'Local changes vs Disk';

  if (state.diffSource !== 'local' && state.customDiff) {
    sourceLabel = state.customDiff.title || 'Diff';
    parsed = parseUnifiedDiff(state.customDiff.diffText || '');
  } else if (tab) {
    sourceLabel = `Local Buffer vs Disk: ${tab.relPath}`;
    parsed = computeLineDiff(tab.savedContent, tab.content);
  } else {
    parsed = { unified: [], sideBySide: [], additions: 0, deletions: 0 };
  }

  dom.diffSourceLabel.textContent = sourceLabel;
  dom.diffStatsBadge.textContent = `+${parsed.additions} / -${parsed.deletions}`;

  if (parsed.unified.length === 0 && parsed.sideBySide.length === 0) {
    setChildren(dom.diffViewport, [
      createEl('div', { className: 'empty-hint', text: 'No differences to display.' }),
    ]);
    return;
  }

  const table = createEl('table', { className: 'diff-table' });
  const tbody = createEl('tbody');

  if (state.editorMode === 'unified') {
    const rows = parsed.unified.map((row) => {
      const tr = createEl('tr', { className: `diff-row-${row.kind}` });
      const sign = row.kind === 'add' ? '+' : row.kind === 'del' ? '-' : '';
      setChildren(tr, [
        createEl('td', { className: 'diff-ln', text: row.oldNo }),
        createEl('td', { className: 'diff-ln', text: row.newNo }),
        createEl('td', { className: 'diff-sign', text: sign }),
        createEl('td', { className: 'diff-code', text: row.text }),
      ]);
      return tr;
    });
    setChildren(tbody, rows);
  } else {
    const rows = parsed.sideBySide.map((pair) => {
      if (pair.hunk) {
        const tr = createEl('tr', { className: 'diff-row-hunk' });
        const td = createEl('td', { className: 'diff-code', text: pair.hunk });
        td.colSpan = 4;
        setChildren(tr, [td]);
        return tr;
      }
      const tr = createEl('tr');
      const left = pair.left;
      const right = pair.right;
      const leftCls = left ? (left.kind === 'del' ? 'diff-cell-del' : '') : 'diff-cell-empty';
      const rightCls = right ? (right.kind === 'add' ? 'diff-cell-add' : '') : 'diff-cell-empty';
      setChildren(tr, [
        createEl('td', { className: `diff-ln ${leftCls}`, text: left ? left.lineNo : '' }),
        createEl('td', { className: `diff-code diff-split-left ${leftCls}`, text: left ? left.text : '' }),
        createEl('td', { className: `diff-ln ${rightCls}`, text: right ? right.lineNo : '' }),
        createEl('td', { className: `diff-code ${rightCls}`, text: right ? right.text : '' }),
      ]);
      return tr;
    });
    setChildren(tbody, rows);
  }

  setChildren(table, [tbody]);
  setChildren(dom.diffViewport, [table]);
}

function renderSearchResults() {
  dom.searchMeta.textContent = state.searchMeta;
  if (state.searchResults.length === 0) {
    setChildren(dom.searchResults, [
      createEl('div', { className: 'empty-hint', text: 'No search matches yet.' }),
    ]);
    return;
  }
  const nodes = state.searchResults.map((hit) => {
    const file = normalizeRelPath(hit.file || hit.rel_path || '');
    const line = Number(hit.line) || 1;
    const col = Number(hit.col) || 1;
    const preview = String(hit.preview ?? hit.text ?? hit.line_text ?? '').trim();
    return createEl(
      'div',
      {
        className: 'search-hit',
        onClick: () => openFile(file, { line, col }),
      },
      [
        createEl('div', { className: 'search-hit-file', text: `${file}:${line}` }),
        createEl('div', { className: 'search-hit-preview', text: preview }),
      ]
    );
  });
  setChildren(dom.searchResults, nodes);
}

function normalizeGitItems(items, fallbackStatus) {
  if (!Array.isArray(items)) return [];
  return items
    .map((entry) => {
      if (typeof entry === 'string') {
        return { path: normalizeRelPath(entry), status: fallbackStatus };
      }
      if (entry && typeof entry === 'object') {
        return {
          path: normalizeRelPath(entry.rel_path || entry.path || entry.file || ''),
          status: String(entry.status || fallbackStatus).slice(0, 2),
        };
      }
      return null;
    })
    .filter((x) => x && x.path);
}

function renderGitPanel() {
  const gs = state.gitStatus;
  if (!gs || gs.is_git_repo === false) {
    dom.gitBranchName.textContent = gs?.error_message || 'No git repository';
    dom.gitSyncCounts.textContent = '';
    dom.badgeGit.classList.add('hidden');
    setChildren(dom.gitContent, [
      createEl('div', { className: 'empty-hint', text: 'Active workspace is not a Git repository or status has not been loaded.' }),
    ]);
    return;
  }

  dom.gitBranchName.textContent = gs.branch || 'HEAD';
  const ahead = Number(gs.ahead || 0);
  const behind = Number(gs.behind || 0);
  dom.gitSyncCounts.textContent = ahead || behind ? `↑${ahead} ↓${behind}` : 'in sync';

  const staged = normalizeGitItems(gs.staged, 'A');
  const unstaged = normalizeGitItems(gs.unstaged, 'M');
  const untracked = normalizeGitItems(gs.untracked, 'U');
  const totalChanges = staged.length + unstaged.length + untracked.length;

  dom.badgeGit.textContent = String(totalChanges);
  dom.badgeGit.classList.toggle('hidden', totalChanges === 0);

  const nodes = [];

  function appendGroup(title, list, mode) {
    nodes.push(
      createEl('div', { className: 'git-section-title' }, [
        createEl('span', { text: title }),
        createEl('span', { text: String(list.length) }),
      ])
    );
    if (list.length === 0) {
      nodes.push(createEl('div', { className: 'empty-hint', text: 'None' }));
      return;
    }
    for (const item of list) {
      const tagChar = item.status.charAt(0).toUpperCase();
      const buttons = [];
      if (mode === 'staged') {
        buttons.push(
          createEl('button', {
            className: 'mini-action-btn',
            type: 'button',
            text: 'Diff',
            onClick: () => runGitAction('diff_file', item.path, { staged: true }),
          }),
          createEl('button', {
            className: 'mini-action-btn',
            type: 'button',
            text: 'Unstage',
            onClick: () => runGitAction('unstage', item.path),
          })
        );
      } else if (mode === 'unstaged') {
        buttons.push(
          createEl('button', {
            className: 'mini-action-btn',
            type: 'button',
            text: 'Diff',
            onClick: () => runGitAction('diff_file', item.path, { staged: false }),
          }),
          createEl('button', {
            className: 'mini-action-btn',
            type: 'button',
            text: 'Stage',
            onClick: () => runGitAction('stage', item.path),
          }),
          createEl('button', {
            className: 'mini-action-btn',
            type: 'button',
            text: 'Undo',
            onClick: () => runGitAction('discard_file', item.path),
          })
        );
      } else {
        buttons.push(
          createEl('button', {
            className: 'mini-action-btn',
            type: 'button',
            text: 'Stage',
            onClick: () => runGitAction('stage', item.path),
          })
        );
      }

      nodes.push(
        createEl('div', { className: 'git-file-row' }, [
          createEl('span', { className: `git-status-tag git-tag-${tagChar}`, text: tagChar }),
          createEl('span', {
            className: 'git-file-path',
            text: item.path,
            title: item.path,
            onClick: () => openFile(item.path),
          }),
          ...buttons,
        ])
      );
    }
  }

  appendGroup('STAGED CHANGES', staged, 'staged');
  appendGroup('CHANGES', unstaged, 'unstaged');
  appendGroup('UNTRACKED', untracked, 'untracked');

  const commits = Array.isArray(gs.commits || gs.recent_commits || gs.log)
    ? (gs.commits || gs.recent_commits || gs.log)
    : [];
  if (commits.length > 0) {
    nodes.push(createEl('div', { className: 'git-section-title' }, [createEl('span', { text: 'RECENT COMMITS' })]));
    for (const c of commits.slice(0, 12)) {
      const hash = typeof c === 'string' ? c.slice(0, 7) : String(c.hash || c.sha || c.short_hash || '').slice(0, 7);
      const msg = typeof c === 'string' ? c.slice(8) : String(c.subject || c.message || '');
      nodes.push(
        createEl('div', { className: 'git-commit-row' }, [
          createEl('span', { className: 'git-commit-hash', text: hash }),
          createEl('span', { text: msg }),
        ])
      );
    }
  }

  setChildren(dom.gitContent, nodes);
}

function renderProblems() {
  const count = state.diagnostics.length;
  dom.badgeProblems.textContent = String(count);
  dom.badgeProblems.classList.toggle('hidden', count === 0);
  dom.drawerBadgeProblems.textContent = String(count);

  const buildRows = () => {
    if (count === 0) {
      return [createEl('div', { className: 'empty-hint', text: 'No problems detected.' })];
    }
    return state.diagnostics.map((d) => {
      const sev = String(d.severity || 'warning').toLowerCase();
      const file = normalizeRelPath(d.file || d.rel_path || '');
      const line = Number(d.line) || 1;
      const col = Number(d.col) || 1;
      const code = d.code ? `[${d.code}] ` : '';
      return createEl(
        'div',
        {
          className: 'diag-row',
          onClick: () => {
            if (file) openFile(file, { line, col });
          },
        },
        [
          createEl('span', { className: `diag-sev diag-sev-${sev === 'error' ? 'error' : sev === 'info' ? 'info' : 'warning'}`, text: sev }),
          createEl('span', { className: 'diag-msg', text: `${code}${d.message || ''}` }),
          createEl('span', { className: 'diag-loc', text: `${file}:${line}:${col}` }),
        ]
      );
    });
  };

  setChildren(dom.problemsSidebarList, buildRows());
  setChildren(dom.drawerProblemsList, buildRows());
}

function renderCoDriveBanner() {
  const latest = state.activity.length > 0 ? state.activity[0] : null;
  if (!state.connected) {
    dom.codriveBanner.classList.remove('codrive-live');
    dom.codrivePulse.className = 'pulse-dot pulse-idle';
    dom.codriveActorBadge.className = 'actor-badge actor-system';
    dom.codriveActorBadge.textContent = 'standalone';
    dom.codriveBannerText.textContent = 'Waiting for Agent Rocko Canvas bridge (host.init)...';
    dom.btnCodriveInspect.classList.add('hidden');
    return;
  }
  dom.codriveBanner.classList.add('codrive-live');
  dom.codrivePulse.className = 'pulse-dot pulse-active';

  if (!latest) {
    dom.codriveActorBadge.className = 'actor-badge actor-system';
    dom.codriveActorBadge.textContent = 'co-drive';
    dom.codriveBannerText.textContent = state.activeWorkspace
      ? `Live co-drive active on ${state.activeWorkspace.name} (rev ${state.sessionRevision})`
      : 'Connected — open a workspace to start co-driving.';
    dom.btnCodriveInspect.classList.add('hidden');
    return;
  }

  const actorInfo = classifyActor(latest.actor);
  const rel = normalizeRelPath(latest.rel_path || latest.file || '');
  const action = latest.action || latest.tool || 'event';
  const summary = latest.summary || (rel ? `${action} ${rel}` : action);

  dom.codriveActorBadge.className = `actor-badge ${actorInfo.cls}`;
  dom.codriveActorBadge.textContent = actorInfo.label;
  dom.codriveBannerText.textContent = summary;

  if (rel || latest.diff) {
    dom.btnCodriveInspect.classList.remove('hidden');
    dom.btnCodriveInspect.onclick = () => {
      if (latest.diff) {
        openCustomDiff(`Co-Drive Diff (${actorInfo.label}): ${rel || action}`, rel, latest.diff);
      } else if (rel) {
        openFile(rel);
      }
    };
  } else {
    dom.btnCodriveInspect.classList.add('hidden');
  }
}

function buildActivityNode(entry) {
  const actorInfo = classifyActor(entry.actor);
  const action = entry.action || entry.tool || 'activity';
  const rel = normalizeRelPath(entry.rel_path || entry.file || '');
  const diffText = entry.diff || entry.unified_diff || null;
  const summary = entry.summary || (rel ? `${action} on ${rel}` : action);
  const ts = formatTime(entry.ts || entry.created_at || entry.timestamp);

  const links = [];
  if (rel) {
    links.push(
      createEl('button', {
        className: 'banner-link',
        type: 'button',
        text: 'Open File',
        onClick: () => openFile(rel),
      })
    );
  }
  if (diffText) {
    links.push(
      createEl('button', {
        className: 'banner-link',
        type: 'button',
        text: 'View Diff',
        onClick: () => openCustomDiff(`Diff (${actorInfo.label}): ${rel || action}`, rel, diffText),
      })
    );
  }

  return createEl('div', { className: 'activity-item' }, [
    createEl('div', { className: 'activity-item-head' }, [
      createEl('span', { className: `actor-badge ${actorInfo.cls}`, text: actorInfo.label }),
      createEl('span', { className: 'activity-action-name', text: action }),
      createEl('span', { className: 'activity-time', text: ts }),
    ]),
    createEl('div', { className: 'activity-summary', text: summary }),
    links.length > 0 ? createEl('div', { className: 'activity-links' }, links) : null,
  ]);
}

function renderCoDriveSidebar() {
  dom.codriveRevLabel.textContent = `rev ${state.sessionRevision}`;
  dom.btnToggleAutosync.textContent = state.autoSync ? 'ON' : 'OFF';
  dom.badgeCodrive.textContent = String(state.activity.length);
  dom.badgeCodrive.classList.toggle('hidden', state.activity.length === 0);

  if (state.recentDiffs.length === 0) {
    setChildren(dom.codriveDiffsList, [
      createEl('div', { className: 'empty-hint', text: 'No recorded diffs yet.' }),
    ]);
  } else {
    const diffNodes = state.recentDiffs.slice(0, 12).map((d) => {
      const rel = normalizeRelPath(d.rel_path || d.file || 'diff');
      const actorInfo = classifyActor(d.actor);
      return createEl(
        'div',
        {
          className: 'search-hit',
          onClick: () => openCustomDiff(`Recorded Diff (${actorInfo.label}): ${rel}`, rel, d.diff || d.unified_diff || ''),
        },
        [
          createEl('div', { className: 'activity-item-head' }, [
            createEl('span', { className: 'search-hit-file', text: rel }),
            createEl('span', { className: `actor-badge ${actorInfo.cls}`, text: actorInfo.label }),
          ]),
          createEl('div', { className: 'activity-time', text: formatTime(d.ts || d.created_at) }),
        ]
      );
    });
    setChildren(dom.codriveDiffsList, diffNodes);
  }

  if (state.activity.length === 0) {
    setChildren(dom.codriveActivityList, [
      createEl('div', { className: 'empty-hint', text: 'No co-drive activity yet.' }),
    ]);
  } else {
    setChildren(dom.codriveActivityList, state.activity.slice(0, 40).map(buildActivityNode));
  }
}

function renderDrawerTimeline() {
  dom.drawerBadgeTimeline.textContent = String(state.activity.length);
  if (state.activity.length === 0) {
    setChildren(dom.drawerTimelineList, [
      createEl('div', { className: 'empty-hint', text: 'Edits, patches, searches, and checks by humans and agents appear here in real time.' }),
    ]);
    return;
  }
  setChildren(dom.drawerTimelineList, state.activity.slice(0, 60).map(buildActivityNode));
}

function renderPowerpack() {
  const pp = state.powerpack;
  if (!pp) {
    setChildren(dom.powerpackCard, [
      createEl('div', { className: 'empty-hint', text: 'Loading OpenVSCode Power Pack status...' }),
    ]);
    return;
  }
  if (pp.error) {
    setChildren(dom.powerpackCard, [
      createEl('div', { className: 'empty-hint', text: `Status unavailable: ${pp.error}` }),
    ]);
    return;
  }

  const installed = Boolean(pp.installed);
  const running = Boolean(pp.running);
  const statusText = running
    ? 'Installed & Running'
    : installed
      ? 'Installed (Ready)'
      : 'Optional Stage 2 — Not Installed';

  const statusBox = createEl('div', { className: 'pp-status-box' }, [
    createEl('div', {
      className: `pp-badge ${installed ? 'pp-badge-ok' : 'pp-badge-opt'}`,
      text: statusText,
    }),
    pp.message ? createEl('div', { text: pp.message }) : null,
    createEl('div', { className: 'pp-kv' }, [
      createEl('span', { className: 'pp-kv-label', text: 'Install Directory (Portable Storage)' }),
      createEl('span', { className: 'pp-kv-val', text: pp.install_dir || 'data/openvscode/' }),
    ]),
    createEl('div', { className: 'pp-kv' }, [
      createEl('span', { className: 'pp-kv-label', text: 'Node.js Runtime' }),
      createEl('span', {
        className: 'pp-kv-val',
        text: pp.node_available ? `Detected (${pp.node_version || 'available'})` : 'Not detected on PATH',
      }),
    ]),
    pp.binary_path
      ? createEl('div', { className: 'pp-kv' }, [
        createEl('span', { className: 'pp-kv-label', text: 'Binary' }),
        createEl('span', { className: 'pp-kv-val', text: pp.binary_path }),
      ])
      : null,
  ]);

  const steps = Array.isArray(pp.setup_steps || pp.steps || pp.instructions)
    ? (pp.setup_steps || pp.steps || pp.instructions)
    : [];
  const stepsEl = steps.length > 0
    ? createEl('div', { className: 'pp-status-box' }, [
      createEl('div', { className: 'pp-kv-label', text: 'Opt-In Setup (Zero Auto-Download)' }),
      createEl(
        'ol',
        { className: 'pp-steps' },
        steps.map((step) => createEl('li', { text: String(step) }))
      ),
    ])
    : null;

  const noteText =
    pp.sandbox_note ||
    pp.notes ||
    'Stage 1 Canvas UI stays 100% sandboxed and offline inside Agent Rocko. Stage 2 OpenVSCode Power Pack (MIT + Open VSX) runs opt-in from portable storage without bloating C:.';
  const noteEl = createEl('div', { className: 'pp-note', text: String(noteText) });

  setChildren(dom.powerpackCard, [statusBox, stepsEl, noteEl]);
}

function renderStatusBar() {
  const tab = activeTab();
  dom.statusConnection.textContent = state.connected ? 'Co-Drive Ready' : 'Standalone';
  dom.statusBar.classList.toggle('status-idle', !state.activeWorkspace);
  dom.statusBar.classList.toggle('status-warn', Boolean(tab && tab.conflict));

  const gs = state.gitStatus;
  if (gs && gs.is_git_repo !== false && gs.branch) {
    dom.statusGitText.textContent = `git: ${gs.branch}`;
  } else {
    dom.statusGitText.textContent = 'git: —';
  }

  const errors = state.diagnostics.filter((d) => String(d.severity || '').toLowerCase() === 'error').length;
  const warnings = state.diagnostics.length - errors;
  dom.statusProblemsText.textContent = `${errors} errors, ${warnings} warnings`;

  if (tab) {
    dom.statusCursor.textContent = `Ln ${tab.cursor.line}, Col ${tab.cursor.col}${tab.dirty ? ' • Unsaved' : ''}`;
    dom.statusLanguage.textContent = languageDisplayName(tab.language);
  } else {
    dom.statusCursor.textContent = 'Ln 1, Col 1';
    dom.statusLanguage.textContent = 'Plain Text';
  }
  dom.statusRevision.textContent = `rev ${state.sessionRevision}`;
  dom.statusSyncBtn.textContent = `Sync: ${state.autoSync ? 'ON' : 'OFF'}`;
}

function renderAll() {
  renderWorkspaceControls();
  renderWelcomeRecent();
  renderFileTree();
  renderTabs();
  renderEditorArea();
  renderSearchResults();
  renderOutlinePanel();
  renderRefactorPreview();
  renderGitPanel();
  renderProblems();
  renderCoDriveBanner();
  renderCoDriveSidebar();
  renderDrawerTimeline();
  renderPowerpack();
  renderStatusBar();
}

/* ==================== Editor Input, Cursor, Indent & Shortcuts ==================== */

function updateCursorFromTextarea() {
  const tab = activeTab();
  if (!tab) return;
  const pos = dom.editorTextarea.selectionStart || 0;
  const before = dom.editorTextarea.value.slice(0, pos);
  const lines = before.split('\n');
  const line = lines.length;
  const col = lines[lines.length - 1].length + 1;
  const lineChanged = tab.cursor.line !== line;
  tab.cursor = { line, col };
  renderStatusBar();
  if (lineChanged) {
    renderGutter();
  }

  const targetWsPath = tab.workspacePath || activeWorkspacePath();
  const targetWsEpoch = state.workspaceEpoch;
  const targetRelPath = tab.relPath;
  clearTimeout(state.cursorSyncTimer);
  state.cursorSyncTimer = setTimeout(() => {
    state.cursorSyncTimer = null;
    if (!isCurrentWorkspace(targetWsPath, targetWsEpoch)) return;
    const cur = activeTab();
    if (cur && cur.relPath === targetRelPath && (!cur.workspacePath || cur.workspacePath === targetWsPath)) {
      notifySessionAction(
        {
          action: 'set_cursor',
          rel_path: cur.relPath,
          line: cur.cursor.line,
          col: cur.cursor.col,
        },
        true,
        { workspacePath: targetWsPath, workspaceEpoch: targetWsEpoch }
      );
    }
  }, CURSOR_SYNC_DEBOUNCE_MS);
}

function jumpToLine(line, col = 1) {
  const tab = activeTab();
  if (!tab) return;
  const lines = tab.content.split('\n');
  const targetLine = Math.max(1, Math.min(lines.length, Number(line) || 1));
  let offset = 0;
  for (let i = 0; i < targetLine - 1; i += 1) {
    offset += lines[i].length + 1;
  }
  const targetCol = Math.max(1, Math.min(lines[targetLine - 1].length + 1, Number(col) || 1));
  offset += targetCol - 1;

  if (state.editorMode !== 'code') {
    setEditorMode('code');
  }
  dom.editorTextarea.focus();
  dom.editorTextarea.setSelectionRange(offset, offset);
  const scrollTarget = Math.max(0, (targetLine - 6) * 20);
  dom.editorTextarea.scrollTop = scrollTarget;
  tab.cursor = { line: targetLine, col: targetCol };
  syncEditorScroll();
  renderGutter();
  renderStatusBar();
}

function handleEditorInput() {
  const tab = activeTab();
  if (!tab) return;
  tab.content = dom.editorTextarea.value;
  tab.dirty = tab.content !== tab.savedContent;
  tab.editVersion = (tab.editVersion || 0) + 1;
  tab.lineCount = tab.content.split('\n').length;
  renderCodeHighlight(tab);
  renderGutter();
  renderTabs();
  renderFileTree();
  dom.breadcrumbStats.textContent = `${tab.lineCount} lines${tab.dirty ? ' • Modified' : ''}${tab.truncated ? ' • Truncated' : ''}`;
  updateCursorFromTextarea();
}

function handleEditorKeydown(event) {
  const tab = activeTab();
  if (!tab) return;
  const ta = dom.editorTextarea;
  const unit = indentUnitForLanguage(tab.language);

  if (event.key === 'Tab') {
    event.preventDefault();
    const start = ta.selectionStart;
    const end = ta.selectionEnd;
    const val = ta.value;

    if (start === end && !event.shiftKey) {
      ta.value = `${val.slice(0, start)}${unit}${val.slice(end)}`;
      ta.setSelectionRange(start + unit.length, start + unit.length);
      handleEditorInput();
      return;
    }

    const lineStart = val.lastIndexOf('\n', start - 1) + 1;
    const blockEndIdx = val.indexOf('\n', end);
    const lineEnd = blockEndIdx === -1 ? val.length : blockEndIdx;
    const block = val.slice(lineStart, lineEnd);
    const lines = block.split('\n');
    let deltaStart = 0;
    let deltaTotal = 0;

    const updated = lines.map((ln, idx) => {
      if (!event.shiftKey) {
        if (idx === 0) deltaStart = unit.length;
        deltaTotal += unit.length;
        return `${unit}${ln}`;
      }
      if (ln.startsWith(unit)) {
        if (idx === 0) deltaStart = -unit.length;
        deltaTotal -= unit.length;
        return ln.slice(unit.length);
      }
      if (ln.startsWith('\t')) {
        if (idx === 0) deltaStart = -1;
        deltaTotal -= 1;
        return ln.slice(1);
      }
      const leadingSpaces = ln.match(/^ +/);
      if (leadingSpaces) {
        const remove = Math.min(unit.length, leadingSpaces[0].length);
        if (idx === 0) deltaStart = -remove;
        deltaTotal -= remove;
        return ln.slice(remove);
      }
      return ln;
    });

    ta.value = `${val.slice(0, lineStart)}${updated.join('\n')}${val.slice(lineEnd)}`;
    ta.setSelectionRange(
      Math.max(lineStart, start + deltaStart),
      Math.max(lineStart, end + deltaTotal)
    );
    handleEditorInput();
    return;
  }

  if (event.key === 'Enter' && !event.ctrlKey && !event.metaKey) {
    const start = ta.selectionStart;
    const end = ta.selectionEnd;
    const val = ta.value;
    const lineStart = val.lastIndexOf('\n', start - 1) + 1;
    const currentLine = val.slice(lineStart, start);
    const indentMatch = currentLine.match(/^[\t ]*/);
    let indent = indentMatch ? indentMatch[0] : '';
    const trimmed = currentLine.trimEnd();
    if (trimmed.endsWith(':') || trimmed.endsWith('{') || trimmed.endsWith('[')) {
      indent += unit;
    }
    if (indent.length > 0) {
      event.preventDefault();
      const insert = `\n${indent}`;
      ta.value = `${val.slice(0, start)}${insert}${val.slice(end)}`;
      ta.setSelectionRange(start + insert.length, start + insert.length);
      handleEditorInput();
    }
  }
}

/* ==================== Quick Open Palette (Ctrl+P) ==================== */

function fuzzyScore(text, query) {
  if (!query) return 1;
  const hay = text.toLowerCase();
  const needle = query.toLowerCase();
  const idx = hay.indexOf(needle);
  if (idx !== -1) return 1000 - idx;
  let qi = 0;
  let score = 0;
  for (let i = 0; i < hay.length && qi < needle.length; i += 1) {
    if (hay[i] === needle[qi]) {
      qi += 1;
      score += 10;
    }
  }
  return qi === needle.length ? score : -1;
}

function openQuickOpen() {
  dom.quickOpenOverlay.classList.remove('hidden');
  dom.quickOpenInput.value = '';
  state.quickOpenIndex = 0;
  renderQuickOpenList();
  dom.quickOpenInput.focus();
}

function closeQuickOpen() {
  dom.quickOpenOverlay.classList.add('hidden');
}

function renderQuickOpenList() {
  const query = dom.quickOpenInput.value.trim();
  const candidates = new Set();
  for (const p of state.tabOrder) candidates.add(p);
  for (const entry of state.treeEntries) {
    if (!entry.is_dir) candidates.add(entry.rel_path);
  }
  for (const r of state.recentFiles) candidates.add(normalizeRelPath(r));

  const ranked = Array.from(candidates)
    .filter(Boolean)
    .map((rel) => ({ rel, score: fuzzyScore(rel, query) }))
    .filter((item) => item.score >= 0)
    .sort((a, b) => b.score - a.score || a.rel.localeCompare(b.rel))
    .slice(0, 40);

  state.quickOpenMatches = ranked.map((x) => x.rel);
  if (state.quickOpenIndex >= state.quickOpenMatches.length) {
    state.quickOpenIndex = 0;
  }

  if (state.quickOpenMatches.length === 0) {
    setChildren(dom.quickOpenList, [
      createEl('div', { className: 'empty-hint', text: 'No matching files in active workspace.' }),
    ]);
    return;
  }

  const rows = state.quickOpenMatches.map((rel, idx) =>
    createEl(
      'div',
      {
        className: `palette-item${idx === state.quickOpenIndex ? ' selected' : ''}`,
        onClick: () => {
          closeQuickOpen();
          openFile(rel);
        },
      },
      [
        createEl('span', { text: basename(rel) }),
        createEl('span', { className: 'palette-path', text: rel }),
      ]
    )
  );
  setChildren(dom.quickOpenList, rows);
}

/* ==================== Global Keyboard Shortcuts ==================== */

function handleGlobalKeydown(event) {
  const mod = event.ctrlKey || event.metaKey;

  if (event.key === 'Escape') {
    if (!dom.quickOpenOverlay.classList.contains('hidden')) {
      closeQuickOpen();
      return;
    }
    if (!dom.patchOverlay.classList.contains('hidden')) {
      dom.patchOverlay.classList.add('hidden');
      return;
    }
    if (!dom.dialogOverlay.classList.contains('hidden')) {
      closeDialog(null);
      return;
    }
  }

  if (mod && !event.shiftKey && event.key.toLowerCase() === 's') {
    event.preventDefault();
    saveActiveTab();
    return;
  }

  if (mod && !event.shiftKey && event.key.toLowerCase() === 'p') {
    event.preventDefault();
    openQuickOpen();
    return;
  }

  if (mod && event.shiftKey && event.key.toLowerCase() === 'f') {
    event.preventDefault();
    setActiveView('search');
    return;
  }

  if (mod && !event.shiftKey && event.key.toLowerCase() === 'b') {
    event.preventDefault();
    setSidebarOpen(!state.sidebarOpen);
    return;
  }

  if (event.ctrlKey && event.key === '`') {
    event.preventDefault();
    setDrawerOpen(!state.drawerOpen);
  }
}

/* ==================== Polling & Bootstrap ==================== */

function startPolling() {
  stopPolling();
  state.pollTimer = setInterval(() => {
    if (!state.connected || !state.autoSync) return;
    if (typeof document !== 'undefined' && document.hidden) return;
    syncSessionState({ force: false });
  }, POLL_INTERVAL_MS);
}

function stopPolling() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

function toggleAutoSync() {
  state.autoSync = !state.autoSync;
  renderCoDriveSidebar();
  renderStatusBar();
}

function bindDom() {
  const ids = [
    'btn-quick-open', 'header-workspace-label', 'codrive-banner', 'codrive-pulse',
    'codrive-actor-badge', 'codrive-banner-text', 'btn-codrive-inspect',
    'btn-toggle-sidebar', 'btn-toggle-drawer', 'btn-refresh-all',
    'badge-git', 'badge-problems', 'badge-codrive', 'sidebar',
    'btn-new-file', 'btn-new-dir', 'btn-toggle-hidden', 'btn-refresh-tree',
    'workspace-select', 'btn-open-ws-toggle', 'workspace-open-form',
    'workspace-path-input', 'workspace-name-input', 'allowed-roots-list',
    'btn-open-ws-cancel', 'tree-filter-input', 'file-tree',
    'search-meta', 'search-form', 'search-query', 'btn-search-regex',
    'btn-search-case', 'search-glob', 'search-path', 'search-results',
    'outline-count', 'btn-refresh-outline', 'outline-file-label', 'outline-filter',
    'outline-list', 'refactor-form', 'refactor-query', 'btn-refactor-regex',
    'btn-refactor-case', 'btn-refactor-word', 'refactor-replacement',
    'refactor-glob', 'refactor-path', 'btn-refactor-preview',
    'refactor-summary', 'refactor-results',
    'btn-refresh-git', 'git-branch-name', 'git-sync-counts', 'git-content',
    'btn-diag-active', 'btn-diag-workspace', 'problems-sidebar-list',
    'btn-clear-activity', 'codrive-rev-label', 'btn-toggle-autosync',
    'codrive-diffs-list', 'codrive-activity-list', 'btn-refresh-powerpack',
    'powerpack-card', 'tabs-strip', 'btn-mode-code', 'btn-mode-unified',
    'btn-mode-split', 'btn-open-patch', 'btn-check-file', 'btn-save-file',
    'editor-breadcrumb', 'breadcrumb-path', 'breadcrumb-sha', 'breadcrumb-actor',
    'breadcrumb-stats', 'conflict-banner', 'conflict-title', 'conflict-detail',
    'btn-conflict-diff', 'btn-conflict-reload', 'btn-conflict-overwrite',
    'editor-welcome', 'btn-welcome-open-ws', 'btn-welcome-quick-open',
    'btn-welcome-powerpack', 'welcome-recent-files', 'code-editor-surface',
    'editor-gutter', 'editor-highlight', 'editor-highlight-code', 'editor-textarea',
    'diff-surface', 'diff-source-label', 'diff-stats-badge', 'btn-diff-local',
    'btn-diff-git', 'btn-diff-back', 'diff-viewport', 'bottom-drawer',
    'drawer-badge-problems', 'drawer-badge-timeline', 'btn-drawer-collapse',
    'btn-drawer-check-file', 'btn-drawer-check-all', 'drawer-problems-summary',
    'drawer-problems-list', 'runner-form', 'runner-preset', 'runner-args',
    'runner-timeout', 'btn-runner-exec', 'runner-cmd-preview', 'runner-status-pill',
    'runner-output', 'btn-timeline-refresh', 'drawer-timeline-list',
    'status-bar', 'status-connection', 'status-git-btn', 'status-git-text',
    'status-problems-btn', 'status-problems-text', 'status-cursor',
    'status-language', 'status-revision', 'status-sync-btn',
    'quick-open-overlay', 'quick-open-input', 'quick-open-list',
    'patch-overlay', 'btn-patch-close', 'patch-form', 'patch-file-label',
    'patch-sha-label', 'btn-patch-mode-target', 'btn-patch-mode-lines',
    'patch-target-group', 'patch-lines-group', 'patch-target-text',
    'patch-replace-all', 'patch-start-line', 'patch-end-line',
    'patch-replacement-text', 'btn-patch-cancel',
    'dialog-overlay', 'dialog-title', 'btn-dialog-close', 'dialog-form',
    'dialog-message', 'dialog-input', 'btn-dialog-cancel', 'btn-dialog-confirm',
    'toast-stack',
  ];
  for (const id of ids) {
    const camel = id.replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
    dom[camel] = $(id);
  }
}

function attachEvents() {
  document.querySelectorAll('.activity-btn').forEach((btn) => {
    btn.addEventListener('click', () => setActiveView(btn.dataset.view));
  });

  document.querySelectorAll('.drawer-tab').forEach((btn) => {
    btn.addEventListener('click', () => setActiveDrawer(btn.dataset.drawer));
  });

  dom.btnToggleSidebar.addEventListener('click', () => setSidebarOpen(!state.sidebarOpen));
  dom.btnToggleDrawer.addEventListener('click', () => setDrawerOpen(!state.drawerOpen));
  dom.btnDrawerCollapse.addEventListener('click', () => setDrawerOpen(false));
  dom.btnQuickOpen.addEventListener('click', openQuickOpen);
  dom.btnWelcomeQuickOpen.addEventListener('click', openQuickOpen);

  dom.btnWelcomeOpenWs.addEventListener('click', () => {
    setActiveView('explorer');
    dom.workspaceOpenForm.classList.remove('hidden');
    dom.workspacePathInput.focus();
  });

  dom.btnWelcomePowerpack.addEventListener('click', () => {
    setActiveView('powerpack');
  });

  dom.btnRefreshAll.addEventListener('click', async () => {
    await refreshWorkspaces();
    await Promise.allSettled([refreshTree(), refreshGitStatus(), syncSessionState({ force: true })]);
    showToast('Workspace synchronized', 'ok');
  });

  dom.btnNewFile.addEventListener('click', () => handleCreateEntry('create_file'));
  dom.btnNewDir.addEventListener('click', () => handleCreateEntry('create_dir'));
  dom.btnToggleHidden.addEventListener('click', () => {
    state.showHidden = !state.showHidden;
    dom.btnToggleHidden.classList.toggle('active', state.showHidden);
    refreshTree();
  });
  dom.btnRefreshTree.addEventListener('click', () => refreshTree());

  dom.btnOpenWsToggle.addEventListener('click', () => {
    dom.workspaceOpenForm.classList.toggle('hidden');
    if (!dom.workspaceOpenForm.classList.contains('hidden')) {
      dom.workspacePathInput.focus();
    }
  });
  dom.btnOpenWsCancel.addEventListener('click', () => {
    dom.workspaceOpenForm.classList.add('hidden');
  });
  dom.workspaceOpenForm.addEventListener('submit', (e) => {
    e.preventDefault();
    openWorkspacePath(dom.workspacePathInput.value, dom.workspaceNameInput.value);
  });
  dom.workspaceSelect.addEventListener('change', () => {
    const val = dom.workspaceSelect.value;
    if (val && (!state.activeWorkspace || state.activeWorkspace.path !== val)) {
      openWorkspacePath(val);
    }
  });

  dom.treeFilterInput.addEventListener('input', () => {
    state.treeFilter = dom.treeFilterInput.value;
    renderFileTree();
  });

  dom.searchForm.addEventListener('submit', runCodeSearch);
  dom.btnSearchRegex.addEventListener('click', () => {
    state.searchRegex = !state.searchRegex;
    dom.btnSearchRegex.classList.toggle('active', state.searchRegex);
  });
  dom.btnSearchCase.addEventListener('click', () => {
    state.searchCase = !state.searchCase;
    dom.btnSearchCase.classList.toggle('active', state.searchCase);
  });

  dom.btnRefreshOutline.addEventListener('click', () => refreshSymbolOutline());
  dom.outlineFilter.addEventListener('input', () => {
    state.outlineFilter = dom.outlineFilter.value;
    renderOutlinePanel();
  });
  dom.refactorForm.addEventListener('submit', runRefactorPreview);
  dom.btnRefactorRegex.addEventListener('click', () => {
    state.refactorRegex = !state.refactorRegex;
    dom.btnRefactorRegex.classList.toggle('active', state.refactorRegex);
  });
  dom.btnRefactorCase.addEventListener('click', () => {
    state.refactorCase = !state.refactorCase;
    dom.btnRefactorCase.classList.toggle('active', state.refactorCase);
  });
  dom.btnRefactorWord.addEventListener('click', () => {
    state.refactorWord = !state.refactorWord;
    dom.btnRefactorWord.classList.toggle('active', state.refactorWord);
  });

  dom.btnRefreshGit.addEventListener('click', refreshGitStatus);
  dom.statusGitBtn.addEventListener('click', () => setActiveView('git'));
  dom.statusProblemsBtn.addEventListener('click', () => {
    setDrawerOpen(true);
    setActiveDrawer('problems');
  });
  dom.statusSyncBtn.addEventListener('click', toggleAutoSync);
  dom.btnToggleAutosync.addEventListener('click', toggleAutoSync);

  dom.btnDiagActive.addEventListener('click', () => {
    const tab = activeTab();
    runDiagnostics(tab ? tab.relPath : '');
  });
  dom.btnDiagWorkspace.addEventListener('click', () => runDiagnostics(''));
  dom.btnDrawerCheckFile.addEventListener('click', () => {
    const tab = activeTab();
    runDiagnostics(tab ? tab.relPath : '');
  });
  dom.btnDrawerCheckAll.addEventListener('click', () => runDiagnostics(''));
  dom.btnCheckFile.addEventListener('click', () => {
    const tab = activeTab();
    if (tab) {
      setDrawerOpen(true);
      setActiveDrawer('problems');
      runDiagnostics(tab.relPath);
    }
  });

  dom.btnClearActivity.addEventListener('click', async () => {
    const cleared = await notifySessionAction({ action: 'clear_activity' });
    await syncSessionState({ force: true });
    if (cleared) {
      showToast('Co-drive activity cleared', 'ok');
    } else {
      showToast('Failed to clear co-drive activity', 'error');
    }
  });
  dom.btnTimelineRefresh.addEventListener('click', () => syncSessionState({ force: true }));
  dom.btnRefreshPowerpack.addEventListener('click', refreshPowerpackStatus);

  dom.btnModeCode.addEventListener('click', () => setEditorMode('code'));
  dom.btnModeUnified.addEventListener('click', () => {
    if (!state.diffSource) state.diffSource = 'local';
    setEditorMode('unified');
  });
  dom.btnModeSplit.addEventListener('click', () => {
    if (!state.diffSource) state.diffSource = 'local';
    setEditorMode('split');
  });
  dom.btnDiffLocal.addEventListener('click', () => {
    state.diffSource = 'local';
    renderDiffView();
  });
  dom.btnDiffGit.addEventListener('click', () => loadGitDiffForActive(false));
  dom.btnDiffBack.addEventListener('click', () => setEditorMode('code'));

  dom.btnSaveFile.addEventListener('click', () => saveActiveTab({ force: false }));
  dom.btnOpenPatch.addEventListener('click', openPatchModal);
  dom.btnPatchClose.addEventListener('click', () => dom.patchOverlay.classList.add('hidden'));
  dom.btnPatchCancel.addEventListener('click', () => dom.patchOverlay.classList.add('hidden'));
  dom.btnPatchModeTarget.addEventListener('click', () => setPatchMode('target'));
  dom.btnPatchModeLines.addEventListener('click', () => setPatchMode('lines'));
  dom.patchForm.addEventListener('submit', submitPatchForm);

  dom.btnConflictDiff.addEventListener('click', () => {
    const tab = activeTab();
    if (!tab) return;
    if (tab.conflict && tab.conflict.diffPreview) {
      openCustomDiff(`Conflict Diff: ${tab.relPath}`, tab.relPath, tab.conflict.diffPreview);
    } else {
      state.diffSource = 'local';
      setEditorMode('split');
    }
  });
  dom.btnConflictReload.addEventListener('click', () => {
    const tab = activeTab();
    if (tab) openFile(tab.relPath, { forceReload: true, skipSessionNotify: true });
  });
  dom.btnConflictOverwrite.addEventListener('click', () => saveActiveTab({ force: true }));

  dom.editorTextarea.addEventListener('input', handleEditorInput);
  dom.editorTextarea.addEventListener('scroll', syncEditorScroll);
  dom.editorTextarea.addEventListener('keydown', handleEditorKeydown);
  dom.editorTextarea.addEventListener('keyup', updateCursorFromTextarea);
  dom.editorTextarea.addEventListener('click', updateCursorFromTextarea);

  dom.runnerForm.addEventListener('submit', runCommand);

  dom.quickOpenOverlay.addEventListener('click', (e) => {
    if (e.target === dom.quickOpenOverlay) closeQuickOpen();
  });
  dom.quickOpenInput.addEventListener('input', () => {
    state.quickOpenIndex = 0;
    renderQuickOpenList();
  });
  dom.quickOpenInput.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (state.quickOpenMatches.length > 0) {
        state.quickOpenIndex = (state.quickOpenIndex + 1) % state.quickOpenMatches.length;
        renderQuickOpenList();
      }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (state.quickOpenMatches.length > 0) {
        state.quickOpenIndex =
          (state.quickOpenIndex - 1 + state.quickOpenMatches.length) % state.quickOpenMatches.length;
        renderQuickOpenList();
      }
    } else if (e.key === 'Enter') {
      e.preventDefault();
      const target = state.quickOpenMatches[state.quickOpenIndex];
      if (target) {
        closeQuickOpen();
        openFile(target);
      }
    }
  });

  dom.btnDialogClose.addEventListener('click', () => closeDialog(null));
  dom.btnDialogCancel.addEventListener('click', () => closeDialog(null));
  dom.dialogOverlay.addEventListener('click', (e) => {
    if (e.target === dom.dialogOverlay) closeDialog(null);
  });
  dom.dialogForm.addEventListener('submit', (e) => {
    e.preventDefault();
    const withInput = !dom.dialogInput.classList.contains('hidden');
    closeDialog(withInput ? dom.dialogInput.value : true);
  });

  window.addEventListener('keydown', handleGlobalKeydown);
  window.addEventListener('beforeunload', () => {
    stopPolling();
    if (bridge) bridge.disconnect();
  });
}

async function onBridgeInit() {
  state.connected = true;
  renderCoDriveBanner();
  renderStatusBar();
  await refreshWorkspaces();
  await Promise.allSettled([
    refreshTree(),
    syncSessionState({ force: true }),
    refreshGitStatus(),
    refreshPowerpackStatus(),
  ]);
  startPolling();
}

function bootstrap() {
  bindDom();
  attachEvents();
  renderAll();

  bridge = connect(APP_ID, {
    onInit: () => {
      onBridgeInit();
    },
    onState: () => {
      syncSessionState({ force: true });
    },
  });
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootstrap);
  } else {
    bootstrap();
  }
}
