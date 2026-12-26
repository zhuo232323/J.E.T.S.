'use strict';

/* ---------------------------------------------------------------- 基础 */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

/* 与后端 hud/core.py 的 MAX_SUBMIT_IDS 对齐：单选一次最多提交 200 个，
   超过的部分由后端按 MAX_TASK_IDS = 5 平均拆成多个任务。 */
const MAX_SUBMIT_IDS = 200;

const state = {
  status: null,
  lastSeq: 0,
  /* 界面文件更新了但窗口正被切到后台时，等它回到前台再重载（见 noteWebBuild）。 */
  webBuildPending: false,
  lastSearch: null,
  /* 搜索/榜单/本地检索/翻页的请求代次：慢的旧请求回来时不能再覆盖新结果。 */
  searchSeq: 0,
  detailId: null,
  detailData: null,
  library: [],
  libraryBase: '',
  libraryStats: null,
  libraryLoadSeq: 0,
  detailRel: null,
  detailRequestSeq: 0,
  /* 推荐页：结果、请求代次、是否展开「推荐依据」。 */
  recommend: null,
  recommendSeq: 0,
  recommendBusy: false,
  recProfileOpen: false,
  promptBusy: false,
  promptSeq: 0,
  libFilter: { q: '', tags: [], sort: 'time', order: 'desc', tagsOpen: false },
  tagBook: { catalog: [], categories: [], popular: [], extra: [], categoryOf: {} },
  tagNames: {},
  /* updateTask 回写下载输入框时记下自己写过的内容，避免抹掉用户正在输入的车号。 */
  taskIdsSynced: '',
  tagKeys: {},
  enrichProgress: null,
  autoEnriched: false,
  queue: [],
  libraryCover: (() => {
    try { return localStorage.getItem('jmhud.libraryCover') !== '0'; }
    catch (e) { return true; }
  })(),
  settingsGroup: (() => {
    try {
      const value = localStorage.getItem('jmhud.settingsGroup');
      return ['account', 'search', 'network', 'system'].includes(value) ? value : 'account';
    } catch (e) { return 'account'; }
  })(),
  selected: new Set(),
  adultConfirmed: false,
  libraryGateStarted: false,
  libraryGateLeft: 5,
  libraryGateTimer: null,
  picked: new Set(),
  task: null,
  video: null,
  videoJobs: [],
  /* 搜索范围：jm = JM 漫画，hanime = H 站公开影片页面（共用搜索框与搜索按钮）。 */
  searchScope: (() => {
    try { return localStorage.getItem('jmhud.searchScope') === 'hanime' ? 'hanime' : 'jm'; }
    catch (e) { return 'jm'; }
  })(),
  /* H 站搜索筛选条件（参考 Han1meViewer：排序 / 类型 / 时间 / 时长 / 宽泛匹配）。 */
  hanimeFilters: (() => {
    const empty = { sort: '', genre: '', date: '', duration: '', broad: false };
    try {
      const saved = JSON.parse(localStorage.getItem('jmhud.hanimeFilters') || '{}');
      if (saved && typeof saved === 'object') {
        ['sort', 'genre', 'date', 'duration'].forEach((key) => {
          if (typeof saved[key] === 'string') empty[key] = saved[key];
        });
        empty.broad = !!saved.broad;
      }
    } catch (e) { /* 忽略损坏的本地设置 */ }
    return empty;
  })(),
  /* 当前打开的视频播放（「重试」时复用 URL、标题与画质）。 */
  player: null,
  compact: false,
  reader: { rel: null, album: null, pages: [], mode: 'scroll' },
  lastTaskState: null,
  logFilter: 'info',
  /* 日志是否跟随到底部：用户往上翻后暂停，回到底部再恢复。 */
  logPinned: true,
  logScrollGuardUntil: 0,
  diagText: '',
  importItems: [],
  importScanning: false,
  /* 视频库视图（已下载/导入的 H 站视频，与搜索同款卡片）与导入视频的扫描/进度。 */
  videoLibrary: [],
  videoLibraryBase: '',
  videoLibraryMeta: null,
  videoLibraryOpen: false,
  videoLibraryLoadSeq: 0,
  videoImportItems: [],
  videoImportScanning: false,
  videoImportTask: null,
  videoImportMeta: null,
  vpn: null,
  vpnGroups: [],
  vpnNodeMode: '',
  vpnNodeSearch: '',
  vpnNodeSort: 'delay',
  vpnBestBusy: false,
  vpnBestNotice: { text: '', at: 0 },
  vpnDiagBusy: false,
  vpnDiagText: '',
  vpnBackups: [],
  vpnBackupMax: 0,
  vpnBackupsLoaded: false,
  vpnBackupsLoading: false,
  vpnBackupRetryAt: 0,
  vpnAutostartBusy: false,
  vpnWintunBusy: false,
  vpnPasteBusy: false,
  vpnAutoBusy: false,
  vpnRestoreBusy: false,
  vpnLogLoading: false,
  vpnDiagnoseRetryAt: 0,
  schedule: null,
  account: null,
  memory: null,
  cover: null,
  network: null,
  networkBusy: false,
  translate: null,
  translated: new Map(),
  translateBusy: false,
  coverObserver: null,
  /* 取不到封面的车号：记下时间，15 分钟内不再请求，免得 404 反复刷日志。 */
  coverFail: new Map(),
};

function esc(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function enc(value) {
  return encodeURIComponent(String(value == null ? '' : value));
}

async function api(path, body, method, timeoutMs) {
  const options = { method: method || (body === undefined ? 'GET' : 'POST'), headers: {} };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs || 180000);
  try {
    const response = await fetch(path, Object.assign(options, { signal: controller.signal }));
    let data;
    try {
      data = await response.json();
    } catch (e) {
      throw new Error('后端返回异常（HTTP ' + response.status + '）');
    }
    if (!response.ok || data.ok === false) {
      throw new Error(data.error || ('HTTP ' + response.status));
    }
    return data;
  } catch (e) {
    if (e.name === 'AbortError') throw new Error('请求超时（网络太慢，建议先挂代理）');
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

function toast(message, kind) {
  const box = document.createElement('div');
  box.className = 'toast ' + (kind || '');
  box.textContent = message;
  $('#toasts').appendChild(box);
  setTimeout(() => {
    box.style.opacity = '0';
    box.style.transition = 'opacity .25s';
    setTimeout(() => box.remove(), 260);
  }, 3600);
}

const LOG_RANK = { debug: 0, info: 1, warning: 2, error: 3 };
const LOG_BOTTOM_EPS = 8;
const LOG_SMOOTH_SETTLE_MS = 600;
let logFollowQueued = false;
let logSmoothTimer = 0;

function logsAtBottom(logs) {
  return logs.scrollHeight - logs.scrollTop - logs.clientHeight <= LOG_BOTTOM_EPS;
}

/* 同一轮事件里可能连续 push 很多行，用微任务合并成一次滚动，避免逐行抖动。 */
function queueLogFollow() {
  if (logFollowQueued) return;
  logFollowQueued = true;
  Promise.resolve().then(() => {
    logFollowQueued = false;
    const logs = $('#logs');
    if (!logs || !state.logPinned) return;
    scrollLogsToBottom(logs, true);
  });
}

function scrollLogsToBottom(logs, smooth) {
  if (!logs) return;
  const target = logs.scrollHeight;
  const distance = target - logs.scrollTop - logs.clientHeight;
  if (distance <= 0) {
    state.logPinned = true;
    return;
  }
  state.logPinned = true;
  if (!smooth || typeof logs.scrollTo !== 'function') {
    logs.scrollTop = target;
    return;
  }
  state.logScrollGuardUntil = Date.now() + LOG_SMOOTH_SETTLE_MS;
  try {
    logs.scrollTo({ top: target, behavior: 'smooth' });
  } catch (e) {
    logs.scrollTop = target;
  }
  if (logSmoothTimer) clearTimeout(logSmoothTimer);
  logSmoothTimer = setTimeout(() => {
    logSmoothTimer = 0;
    state.logScrollGuardUntil = 0;
    if (!state.logPinned) return;
    const box = $('#logs');
    if (box && !logsAtBottom(box)) box.scrollTop = box.scrollHeight;
  }, LOG_SMOOTH_SETTLE_MS);
}

function bindLogScroll() {
  const logs = $('#logs');
  if (!logs || !logs.addEventListener) return;
  logs.addEventListener('scroll', () => {
    if (Date.now() < state.logScrollGuardUntil) return;
    state.logPinned = logsAtBottom(logs);
  }, { passive: true });
  logs.addEventListener('wheel', (event) => {
    if (event && event.deltaY < 0) {
      state.logPinned = false;
      state.logScrollGuardUntil = 0;
    }
  }, { passive: true });
  logs.addEventListener('pointerdown', () => {
    state.logScrollGuardUntil = 0;
  }, { passive: true });
  logs.addEventListener('keydown', (event) => {
    if (event && ['ArrowUp', 'PageUp', 'Home'].includes(event.key)) {
      state.logPinned = false;
      state.logScrollGuardUntil = 0;
    }
  });
}

function appendLog(text, level, source, timeOverride) {
  const logs = $('#logs');
  const line = document.createElement('div');
  level = String(level || 'info').toLowerCase();
  if (!(level in LOG_RANK)) level = 'info';
  line.className = 'line ' + level;
  line.dataset.level = level;
  const time = timeOverride || new Date().toLocaleTimeString('zh-CN', { hour12: false });
  line.innerHTML = '<span class="time">' + esc(time) + '</span>';
  if (source) {
    const tag = document.createElement('span');
    tag.className = 'src';
    tag.textContent = '[' + source + ']';
    line.appendChild(tag);
  }
  line.appendChild(document.createTextNode(String(text)));
  line.hidden = LOG_RANK[level] < LOG_RANK[state.logFilter || 'info'];
  logs.appendChild(line);
  while (logs.children.length > 500) logs.removeChild(logs.firstChild);
  updateLogCount();
  if (state.logPinned) queueLogFollow();
}

function updateLogCount() {
  const badge = $('#logCount');
  if (!badge) return;
  badge.textContent = String($$('#logs .line').filter((line) => !line.hidden).length);
}

function applyLogFilter() {
  const threshold = LOG_RANK[state.logFilter || 'info'];
  $$('#logs .line').forEach((line) => {
    line.hidden = (LOG_RANK[line.dataset.level || 'info'] || 0) < threshold;
  });
  updateLogCount();
  if (state.logPinned) queueLogFollow();
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制到剪贴板', 'ok');
  } catch (e) {
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand('copy');
      toast('已复制到剪贴板', 'ok');
    } catch (err) {
      toast('复制失败：' + err.message, 'err');
    }
    area.remove();
  }
}

/* ---------------------------------------------------------------- Tab / 窗口 */

/* 2.0.4 起「定时」并入下载页、「VPN」并入代理页；2.8.0 起「视频」并入下载页，旧页签名仍然可用。 */
const TAB_ALIAS = { schedule: 'download', vpn: 'proxy', video: 'download' };

function switchTab(name) {
  const target = TAB_ALIAS[name] || name;
  $$('.tab').forEach((tab) => tab.classList.toggle('active', tab.dataset.tab === target));
  $$('.panel').forEach((panel) => panel.classList.toggle('active', panel.id === 'tab-' + target));
  if (target === 'library') { enterLibrary(); refreshRepairScan(); }
  if (target === 'recommend') loadRecommend(false);
  if (target === 'download') { refreshQueue(); loadSchedule(true); refreshVideoJobs(); }
  if (target === 'settings') switchSettingsGroup(state.settingsGroup);
  if (target === 'proxy') { refreshProxyStatus(); refreshVpn(true); }
  updateSearchFab();
}

/* 设置页按模块分组，避免所有面板同时铺开；每个模块只刷新自己的状态。 */
const SETTINGS_MODULES = {
  account: { hint: '登录、自动签到与账号状态' },
  search: { hint: '搜索翻译、封面预览与记忆缓存' },
  network: { hint: '线路测速、下载并发与导入上限' },
  system: { hint: '本地库显示、运行信息与日志诊断' },
};

function refreshSettingsModule(name) {
  if (name === 'account') { loadAccount(true); return; }
  if (name === 'search') { loadTranslate(true); loadCoverSettings(true); loadMemory(true); return; }
  if (name === 'network') { loadNetwork(true); return; }
  if (name === 'system') { loadSettings(); refreshStatus(); }
}

function switchSettingsGroup(name, options) {
  const group = SETTINGS_MODULES[name] ? name : 'account';
  state.settingsGroup = group;
  $$('#settingsNav .settings-nav-item').forEach((item) =>
    item.classList.toggle('active', item.dataset.settingsGroup === group));
  $$('#tab-settings .settings-group').forEach((item) =>
    item.classList.toggle('active', item.dataset.settingsGroup === group));
  const hint = $('#settingsNavHint');
  if (hint) hint.textContent = SETTINGS_MODULES[group].hint;
  try { localStorage.setItem('jmhud.settingsGroup', group); } catch (e) { /* ignore */ }
  if (!options || options.refresh !== false) refreshSettingsModule(group);
}

async function windowAction(action) {
  const map = { min: 'minimize', close: 'close', top: 'toggle_top', compact: 'set_compact' };
  const payload = { action: map[action] || action };
  if (action === 'compact') payload.value = !state.compact;
  try {
    const result = await api('/api/window', payload);
    if (action === 'compact' && result.ok) {
      state.compact = !!result.compact;
      $('#app').classList.toggle('compact', state.compact);
    }
    if (action === 'top' && result.ok) toast(result.on_top ? '已置顶' : '取消置顶');
  } catch (e) {
    if (action !== 'close') toast('窗口操作失败：' + e.message, 'err');
  }
}

/* ---------------------------------------------------------------- 状态 */

function renderStatus(status) {
  state.status = status;
  $('#brandVersion').textContent = 'v' + (status.version || '');
  noteWebBuild(status.web_build);
  const net = status.net_mode || {};
  const hasProxy = status.effective_proxies && Object.keys(status.effective_proxies).length;
  const kind = net.mode || (hasProxy ? 'proxy' : 'direct');
  const pill = $('#statusPill');
  pill.className = 'pill ' + (kind === 'direct' ? 'online' : 'proxy') + (net.warn ? ' warn' : '');
  pill.textContent = net.label || (kind === 'direct' ? '直连' : '代理');
  pill.title = net.detail || (kind === 'direct' ? '未使用代理' : JSON.stringify(status.effective_proxies || {}));
  renderNetMode(net.desired || '', netModeWarn(net));

  const about = [
    ['HUD 版本', status.version],
    ['jmcomic', status.jmcomic],
    ['源码', status.source],
    ['配置文件', status.option],
    ['下载目录', status.base_dir],
    ['客户端', status.impl],
    ['并发', (status.threads || []).join(' / ')],
    ['日志级别', status.log_level],
    ['本次日志', status.log_file],
  ];
  // 磁盘上的代码比正在运行的更新：说明更新过但还没重启 HUD，先提示出来，
  // 免得改了后端却以为没生效。
  if (status.version_disk && status.version_disk !== status.version) {
    about.splice(1, 0, ['磁盘版本', status.version_disk + '（重启 HUD 生效）']);
  }
  $('#aboutKv').innerHTML = about.map(([key, value]) =>
    '<div><span>' + esc(key) + '</span><b>' + esc(value) + '</b></div>').join('');

  if (status.task) updateTask(status.task);
}

async function refreshStatus() {
  try {
    const status = await api('/api/status');
    renderStatus(status);
  } catch (e) { /* 服务可能正在重启 */ }
}

/* 界面文件更新后自动重载：改过 hud\web 里的文件后，已经开着的窗口会一直跑着
   启动时加载的旧页面，看起来就像「功能没生效」。页面自己对比静态文件指纹，
   发现和服务端不一致就重载（窗口在后台时等它回到前台再说，避免打断操作）。 */
const WEB_BUILD_KEY = 'jmhud.webBuild';

function reloadUi(message) {
  if (message) toast(message, 'ok');
  setTimeout(() => { window.location.reload(); }, 300);
}

function noteWebBuild(build) {
  if (!build) return;
  let known = '';
  try { known = localStorage.getItem(WEB_BUILD_KEY) || ''; } catch (e) { known = ''; }
  if (!known) {
    // 第一次打开只记下来，别一进来就刷新。
    try { localStorage.setItem(WEB_BUILD_KEY, build); } catch (e) { /* 存不了就算了 */ }
    return;
  }
  if (known === build) return;
  try { localStorage.setItem(WEB_BUILD_KEY, build); } catch (e) { /* 同上 */ }
  if (document.visibilityState === 'hidden') {
    state.webBuildPending = true;
    return;
  }
  reloadUi('界面文件已更新，正在重新加载…');
}

document.addEventListener('visibilitychange', () => {
  if (!state.webBuildPending || document.visibilityState === 'hidden') return;
  state.webBuildPending = false;
  reloadUi('界面文件已更新，正在重新加载…');
});

/* ------------------------------------------------------ 内核库（jmcomic） */

const CORE_HINT_DEFAULT = '内置库是 HUD 的下载核心。更新会从 PyPI 拉最新发布版覆盖 src\\jmcomic，'
  + '覆盖前自动备份到 .hud\\backup\\，重启 HUD 后生效；下载队列没清空时不允许更新。';

function renderCore(core) {
  const info = core || {};
  state.core = info;
  const rows = [['内置版本', info.local || '?']];
  rows.push(['PyPI 最新', info.error ? '查询失败' : (info.latest || '未检查')]);
  if (info.checked_at) rows.push(['检查时间', info.checked_at + (info.cached ? '（缓存）' : '')]);
  $('#coreKv').innerHTML = rows.map(([key, value]) =>
    '<div><span>' + esc(key) + '</span><b>' + esc(value) + '</b></div>').join('');

  const apply = $('#btnCoreApply');
  const newer = !!info.newer && !!info.latest;
  apply.hidden = !newer;
  apply.disabled = false;
  apply.textContent = newer ? ('更新到 ' + info.latest) : '更新内核库';
  apply.dataset.version = newer ? info.latest : '';

  let hint = CORE_HINT_DEFAULT;
  if (info.error) {
    hint = '检查失败：' + info.error + '。网络不通时可以先打开 VPN 再点「检查更新」'
      + '（脚本会自动探测 127.0.0.1:7890 代理）。';
  } else if (newer) {
    hint = '发现新版本 ' + info.latest + '（当前 ' + info.local + '）。'
      + '更新前会自动备份；更新完需要重启 HUD 才会用上新版本。';
  } else if (info.latest) {
    hint = '已是最新：' + info.local + '。'
      + (info.proxy ? '（经代理 ' + info.proxy + ' 查询）' : '（直连查询）');
  }
  $('#coreHint').textContent = hint;
}

async function refreshCore(force) {
  const button = $('#btnCoreCheck');
  button.disabled = true;
  button.textContent = force ? '检查中…' : '检查更新';
  try {
    const result = force ? await api('/api/core/check', {}, 'POST', 120000) : await api('/api/core');
    renderCore(result.core);
  } catch (e) {
    toast('检查内核库失败：' + e.message, 'err');
  } finally {
    button.disabled = false;
    button.textContent = '检查更新';
  }
}

async function applyCoreUpdate() {
  const version = $('#btnCoreApply').dataset.version || '';
  if (!version) return;
  if (!window.confirm('把内置 jmcomic 更新到 ' + version + '？\n'
    + '会覆盖 src\\jmcomic（先自动备份），更新后需要重启 HUD 生效。')) return;
  const button = $('#btnCoreApply');
  button.disabled = true;
  $('#coreHint').textContent = '正在更新内核库…';
  try {
    await api('/api/core/update', { version });
  } catch (e) {
    button.disabled = false;
    toast('更新失败：' + e.message, 'err');
    $('#coreHint').textContent = '更新失败：' + e.message;
  }
}

/* ---------------------------------------------------------------- 搜索 */

function setSearchMeta(text) {
  $('#searchMeta').textContent = text;
}

/* 搜索页悬浮按钮：刷新当前结果 / 回到顶端。搜索页签本身就是滚动容器
   （.panel 绝对定位 + overflow-y），按钮放在 .main 里绝对定位，不随内容滚走。 */
function searchPanel() {
  return $('#tab-search');
}

function updateSearchFab() {
  const fab = $('#searchFab');
  const panel = searchPanel();
  if (!fab) return;
  fab.hidden = !(panel && panel.classList.contains('active') && !!state.lastSearch);
  const btnTop = $('#btnFabTop');
  if (btnTop) btnTop.hidden = !(panel && panel.scrollTop > 200);
}

function scrollSearchToTop() {
  const panel = searchPanel();
  if (!panel) return;
  const before = panel.scrollTop;
  if (typeof panel.scrollTo === 'function') panel.scrollTo({ top: 0, behavior: 'smooth' });
  else panel.scrollTop = 0;
  /* 精减动画/不支持平滑滚动的环境里 scrollTo 不会真的动，兜底直接归位。 */
  if (before > 0) {
    setTimeout(() => {
      if (panel.scrollTop >= before) panel.scrollTop = 0;
      updateSearchFab();
    }, 400);
  }
  updateSearchFab();
}

/* 刷新当前结果：在线搜索/榜单强制联网重取当前页，本地检索按当前关键词重跑。
   不重置滚动位置，方便下完一本后原地刷新「已入库」状态。 */
async function refreshSearchResults() {
  const search = state.lastSearch;
  if (!search) return;
  if (search.mode === 'local') { await doLocalSearch(); return; }
  if (search.mode === 'hanime') { await doHanimeSearch(true); return; }
  /* 刷新不换代次，但结果回来时要确认这一次搜索还「在场」。 */
  const seq = state.searchSeq;
  setSearchMeta(search.ranking ? '刷新榜单…' : '刷新当前页…');
  try {
    const result = search.ranking
      ? await api('/api/ranking', {
          time: search.ranking === 'latest' ? 'a' : search.ranking,
          order: search.ranking === 'latest' ? 'mr' : 'mv',
          page: search.page || 1,
        })
      : await api('/api/search', {
          query: search.query,
          type: search.type || $('#searchType').value,
          order: search.order || $('#order').value,
          page: search.page || 1,
          force: true,
        });
    if (seq !== state.searchSeq || state.lastSearch !== search) return;
    search.data = result.data;
    search.key = (result.data && result.data.memory_key) || search.key || '';
    renderOnline();
    toast('已刷新搜索结果');
  } catch (e) {
    if (seq !== state.searchSeq || state.lastSearch !== search) return;
    toast('刷新失败：' + e.message, 'err');
  }
}

async function doSearch(force = false) {
  const query = $('#q').value.trim();
  if (!query) {
    setSearchMeta('先输入关键词，或者点上面的榜单。');
    return;
  }
  /* 提交时就把维度/排序定下来：响应回来时下拉框可能已经被改过。 */
  const type = $('#searchType').value;
  const order = $('#order').value;
  const page = force && state.lastSearch && state.lastSearch.mode === 'online'
    ? state.lastSearch.page : 1;
  const seq = ++state.searchSeq;
  state.picked.clear();
  state.translated.clear();
  switchTab('search');
  const panel = searchPanel();
  if (panel) panel.scrollTop = 0;
  $$('#chips .chip').forEach((chip) => chip.classList.remove('active'));
  setSearchMeta(force ? '强制联网搜索中…' : '搜索中…');
  $('#searchResults').innerHTML = '';
  try {
    const result = await api('/api/search', {
      query,
      type,
      order,
      page,
      force: !!force,
    });
    if (seq !== state.searchSeq) return;
    state.lastSearch = {
      mode: 'online',
      query,
      page,
      type,
      order,
      key: (result.data && result.data.memory_key) || '',
      data: result.data,
    };
    renderOnline();
    if (force) toast('已强制联网刷新');
  } catch (e) {
    if (seq !== state.searchSeq) return;
    setSearchMeta('搜索失败：' + e.message);
    toast('搜索失败：' + e.message, 'err');
  }
}

async function doLocalSearch() {
  const query = $('#q').value.trim();
  const seq = ++state.searchSeq;
  state.picked.clear();
  switchTab('search');
  const panel = searchPanel();
  if (panel) panel.scrollTop = 0;
  setSearchMeta('检索本地…');
  $('#searchResults').innerHTML = '';
  try {
    const result = await api('/api/local', { query });
    if (seq !== state.searchSeq) return;
    state.lastSearch = { mode: 'local', query, data: result.data };
    renderLocal();
  } catch (e) {
    if (seq !== state.searchSeq) return;
    toast('本地检索失败：' + e.message, 'err');
  }
}

async function doRanking(kind) {
  const seq = ++state.searchSeq;
  switchTab('search');
  state.picked.clear();
  const panel = searchPanel();
  if (panel) panel.scrollTop = 0;
  state.translated.clear();
  $$('#chips .chip').forEach((chip) => chip.classList.remove('active'));
  const active = $$('#chips .chip').find((chip) => chip.dataset.rank === kind);
  if (active) active.classList.add('active');
  setSearchMeta('加载榜单…');
  $('#searchResults').innerHTML = '';
  const payload = kind === 'latest'
    ? { time: 'a', order: 'mr', page: 1 }
    : { time: kind, order: 'mv', page: 1 };
  try {
    const result = await api('/api/ranking', payload);
    if (seq !== state.searchSeq) return;
    state.lastSearch = { mode: 'online', query: '排行榜', page: 1, data: result.data, ranking: kind };
    renderOnline();
  } catch (e) {
    if (seq !== state.searchSeq) return;
    toast('榜单加载失败：' + e.message, 'err');
  }
}

/* ---------------------------------------------------------------- H 站搜索 */
/* 搜索页内置 hanime1.me 公开影片搜索：结果只来自公开页面，链接可复制，可加入
   视频下载队列或直接同源流媒体播放；不绕过登录、付费、DRM 或访问限制。 */

function applySearchScope() {
  const hanime = state.searchScope === 'hanime';
  ['#searchType', '#order', '#btnSearchForce', '#btnLocal', '#chips', '#tagChips'].forEach((sel) => {
    const el = $(sel);
    if (el) el.hidden = hanime;
  });
  const filters = $('#hanimeFilters');
  if (filters) filters.hidden = !hanime;
  if (hanime) syncHanimeFilterControls();
  $$('#searchScope .chip').forEach((chip) =>
    chip.classList.toggle('active', chip.dataset.scope === state.searchScope));
  const input = $('#q');
  if (input) {
    input.placeholder = hanime
      ? '搜索 H 站影片关键词…（Ctrl+K）'
      : '关键词 / 车号 / 作者 / TAG…（Ctrl+K）';
  }
}

/* H 站筛选条件：读 state、回写 localStorage、与控件同步。 */
function hanimeFilters() {
  const f = state.hanimeFilters || {};
  return {
    sort: f.sort || '', genre: f.genre || '', date: f.date || '',
    duration: f.duration || '', broad: !!f.broad,
  };
}

function saveHanimeFilters() {
  try { localStorage.setItem('jmhud.hanimeFilters', JSON.stringify(hanimeFilters())); }
  catch (e) { /* 存不了就算了 */ }
}

function syncHanimeFilterControls() {
  const f = hanimeFilters();
  [['#hSort', f.sort], ['#hGenre', f.genre], ['#hDate', f.date], ['#hDuration', f.duration]]
    .forEach(([sel, value]) => { const el = $(sel); if (el) el.value = value; });
  const broad = $('#hBroad');
  if (broad) broad.checked = f.broad;
}

function bindHanimeFilters() {
  const read = () => {
    const val = (sel) => { const el = $(sel); return el && el.value ? el.value : ''; };
    const broad = $('#hBroad');
    state.hanimeFilters = {
      sort: val('#hSort'), genre: val('#hGenre'), date: val('#hDate'),
      duration: val('#hDuration'), broad: !!(broad && broad.checked),
    };
    saveHanimeFilters();
  };
  ['#hSort', '#hGenre', '#hDate', '#hDuration', '#hBroad'].forEach((sel) => {
    const el = $(sel);
    if (!el) return;
    el.addEventListener('change', () => {
      read();
      if (state.searchScope === 'hanime') doHanimeSearch(false);
    });
  });
  const reset = $('#btnHFiltersReset');
  if (reset) reset.addEventListener('click', () => {
    state.hanimeFilters = { sort: '', genre: '', date: '', duration: '', broad: false };
    saveHanimeFilters();
    syncHanimeFilterControls();
    if (state.searchScope === 'hanime') doHanimeSearch(false);
  });
  syncHanimeFilterControls();
}

function setSearchScope(scope) {
  const next = scope === 'hanime' ? 'hanime' : 'jm';
  if (state.searchScope === next) { applySearchScope(); return; }
  state.searchScope = next;
  try { localStorage.setItem('jmhud.searchScope', next); } catch (e) { /* 存不了就算了 */ }
  applySearchScope();
  state.searchSeq += 1;
  state.lastSearch = null;
  state.picked.clear();
  state.translated.clear();
  const box = $('#searchResults');
  box.innerHTML = '';
  box.classList.remove('cards', 'video-list');
  $('#pager').innerHTML = '';
  $('#searchPickbar').hidden = true;
  setSearchMeta(next === 'hanime'
    ? '输入关键词搜索 H 站公开影片页面；结果里可以复制链接、播放或加入下载。'
    : '输入关键词开始，也可以点上面的榜单。');
  updateSearchFab();
}

/* 搜索按钮/回车按当前范围分派。 */
function runSearch(force) {
  return state.searchScope === 'hanime' ? doHanimeSearch(!!force) : doSearch(!!force);
}

/* H 站缩略图走后端代理：图床校验 Referer，直连容易 403；失败时由事件委托降级为占位。 */
function hanimeThumbUrl(url) {
  return url ? '/api/hanime/thumb?url=' + enc(url) : '';
}

function renderHanime() {
  const search = state.lastSearch;
  if (!search || search.mode !== 'hanime') return;
  const data = search.data || {};
  const items = data.results || [];
  const box = $('#searchResults');
  box.classList.remove('cards');
  box.classList.add('video-list');
  const page = search.page || 1;
  const maxPage = Number(data.max_page) || 0;
  setSearchMeta('H 站 · ' + (data.query ? '“' + data.query + '” · ' : '') +
    '第 ' + page + ' 页' + (maxPage ? ' / 共 ' + maxPage + ' 页' : '') + ' · ' + items.length + ' 条' +
    (data.has_more ? '（还有下一页）' : ''));
  $('#searchPickbar').hidden = true;
  if (!items.length) {
    box.innerHTML = '<div class="empty">没有找到 H 站影片，换个关键词或筛选条件试试。</div>';
    $('#pager').innerHTML = '';
    updateSearchFab();
    return;
  }
  box.innerHTML = items.map((item) => {
    const thumb = item.thumbnail
      ? '<img src="' + esc(hanimeThumbUrl(item.thumbnail)) + '" alt="" loading="lazy" decoding="async">'
      : '';
    const badges = (item.ai ? '<span class="vbadge ai">AI</span>' : '') +
      (item.duration ? '<span class="vbadge">' + esc(item.duration) + '</span>' : '');
    const metaBits = [];
    if (item.rating) metaBits.push('<span class="score">好评 ' + esc(item.rating) + '</span>');
    if (item.views) metaBits.push('<span>' + esc(item.views) + '</span>');
    if (item.upload_time) metaBits.push('<span>' + esc(item.upload_time) + '</span>');
    if (item.artist) metaBits.push('<span>作者 ' + esc(item.artist) + '</span>');
    return '<div class="result video-card" data-video-url="' + esc(item.url || '') +
      '" data-video-id="' + esc(item.id || '') + '" data-title="' + esc(item.title || '') + '">' +
      '<div class="vthumb' + (item.thumbnail ? '' : ' missing') + '">' + thumb + badges + '</div>' +
      '<div class="body"><div class="title">' + esc(item.title || ('视频 ' + item.id)) + '</div>' +
        (metaBits.length ? '<div class="vmeta">' + metaBits.join('') + '</div>' : '') +
        '<div class="sub"><span class="aid">hanime1 · ' + esc(item.id || '') + '</span>' +
        '<span class="vurl">' + esc(item.url || '') + '</span></div></div>' +
      '<div class="ops">' +
        '<button class="mini accent" data-vact="play" title="用同源短期令牌流媒体播放">播放</button>' +
        '<button class="mini" data-vact="download" title="解析后加入视频下载队列">下载</button>' +
        '<button class="mini" data-vact="copy" title="复制公开影片链接">复制链接</button>' +
      '</div></div>';
  }).join('');
  $('#pager').innerHTML = (page > 1 || data.has_more)
    ? '<button class="btn ghost" data-vpage="' + (page - 1) + '"' + (page <= 1 ? ' disabled' : '') + '>上一页</button>' +
      '<span class="meta" style="margin:0">第 ' + page + ' 页' + (maxPage ? ' / 共 ' + maxPage + ' 页' : '') + '</span>' +
      '<button class="btn ghost" data-vpage="' + (page + 1) + '"' + (!data.has_more ? ' disabled' : '') + '>下一页</button>'
    : '';
  updateSearchFab();
}

async function doHanimeSearch(force = false) {
  const query = $('#q').value.trim();
  if (!query) {
    setSearchMeta('先输入要搜索的 H 站关键词。');
    return;
  }
  const page = force && state.lastSearch && state.lastSearch.mode === 'hanime'
    ? (state.lastSearch.page || 1) : 1;
  const seq = ++state.searchSeq;
  switchTab('search');
  const panel = searchPanel();
  if (panel) panel.scrollTop = 0;
  setSearchMeta(force ? '刷新 H 站搜索结果…' : '搜索 H 站中…');
  const box = $('#searchResults');
  box.innerHTML = '';
  box.classList.remove('cards');
  box.classList.add('video-list');
  $('#pager').innerHTML = '';
  $('#searchPickbar').hidden = true;
  try {
    const filters = hanimeFilters();
    const result = await api('/api/hanime/search',
      Object.assign({ query, page, results: 20 }, filters), 'POST', 60000);
    if (seq !== state.searchSeq) return;
    state.lastSearch = { mode: 'hanime', query, page, data: result.data || {}, filters };
    renderHanime();
    if (force) toast('已刷新 H 站搜索结果');
  } catch (e) {
    if (seq !== state.searchSeq) return;
    setSearchMeta('H 站搜索失败：' + e.message);
    toast('H 站搜索失败：' + e.message, 'err');
  }
}

async function gotoHanimePage(page) {
  const search = state.lastSearch;
  if (!search || search.mode !== 'hanime' || page < 1) return;
  const seq = state.searchSeq;
  setSearchMeta('翻页中…');
  try {
    const filters = search.filters || hanimeFilters();
    const result = await api('/api/hanime/search',
      Object.assign({ query: search.query, page, results: 20 }, filters), 'POST', 60000);
    if (seq !== state.searchSeq || state.lastSearch !== search) return;
    search.page = page;
    search.data = result.data || {};
    renderHanime();
    const panel = searchPanel();
    if (panel) panel.scrollTop = 0;
  } catch (e) {
    if (seq !== state.searchSeq || state.lastSearch !== search) return;
    toast('翻页失败：' + e.message, 'err');
  }
}

/* 结果里的「播放」：先解析（缓存 10 分钟），再换取同源短期播放令牌。
   后端只回传 /api/video/stream?token=...，不把媒体 CDN 地址暴露给页面。 */
async function playHanime(url, title, preferredSourceId) {
  if (!url) return;
  try {
    const inspected = await api('/api/video/inspect', { url });
    const video = inspected.video || {};
    const sources = video.sources || [];
    if (!sources.length) { toast('这个视频没有可直接播放的公开视频源', 'err'); return; }
    const chosen = sources.find((s) => s.id === preferredSourceId) || sources[0];
    state.player = { url: video.url || url, title: title || video.title || '视频',
      sources, sourceId: chosen.id };
    const meta = await api('/api/video/play?url=' + enc(state.player.url) +
      '&source_id=' + enc(chosen.id));
    openPlayer(meta.stream_url, state.player.title, meta);
  } catch (e) {
    toast('无法播放：' + e.message, 'err');
  }
}

/* 结果里的「下载」：解析后取第一个可用画质加入视频下载队列。 */
async function queueHanimeDownload(url, title, button) {
  if (!url) return;
  if (button) { button.disabled = true; button.textContent = '加入中…'; }
  try {
    const inspected = await api('/api/video/inspect', { url });
    const video = inspected.video || {};
    const sources = video.sources || [];
    if (!sources.length) throw new Error('没有可用画质');
    const data = await api('/api/video/download', {
      url: video.url || url, source_id: sources[0].id,
    });
    if (data.job) renderVideoJobs([data.job, ...state.videoJobs.filter((j) => j.id !== data.job.id)]);
    toast('视频已加入下载队列', 'ok');
  } catch (e) {
    toast('加入下载失败：' + e.message, 'err');
  } finally {
    if (button) { button.disabled = false; button.textContent = '下载'; }
  }
}

async function gotoPage(page) {
  const search = state.lastSearch;
  if (!search || search.mode !== 'online' || page < 1) return;
  const pages = search.data.page_count || 1;
  if (page > pages) return;
  setSearchMeta('翻页中…');
  /* 翻页属于当前这一次搜索，不换代次；但结果要按「发起时的搜索」校验。 */
  const seq = state.searchSeq;
  try {
    const result = search.ranking
      ? await api('/api/ranking', {
          time: search.ranking === 'latest' ? 'a' : search.ranking,
          order: search.ranking === 'latest' ? 'mr' : 'mv',
          page,
        })
      : await api('/api/search', {
          query: search.query,
          type: search.type || $('#searchType').value,
          order: search.order || $('#order').value,
          page,
        });
    if (seq !== state.searchSeq || state.lastSearch !== search) return;
    search.page = page;
    search.data = result.data;
    search.key = (result.data && result.data.memory_key) || search.key || '';
    renderOnline();
    const panel = searchPanel();
    if (panel) panel.scrollTop = 0;
  } catch (e) {
    if (seq !== state.searchSeq || state.lastSearch !== search) return;
    toast('翻页失败：' + e.message, 'err');
  }
}

function renderOnline() {
  const search = state.lastSearch;
  if (!search) return;
  const data = search.data;
  const typeLabel = { site: '站内', work: '作品', author: '作者', tag: '标签', actor: '角色' }[data.type] || '站内';
  const cacheText = data.stale
    ? '　· 显示缓存，正在后台校验…'
    : (data.memory_hit ? '　· 来自记忆缓存' : '');
  setSearchMeta((search.ranking ? '排行榜 · ' + data.title + ' · ' : typeLabel + ' · ') +
    '共 ' + data.total + ' 条 / ' + data.page_count + ' 页' + cacheText);

  const items = data.items || [];
  const coverEnabled = !!(state.cover && state.cover.enabled);
  /* 有封面时用和本地库一样的卡片网格：172px 起、3:4 封面，图片尺寸与库一致；
     封面关闭时保持原来的紧凑行，信息密度更高。 */
  $('#searchResults').classList.remove('video-list');
  $('#searchResults').classList.toggle('cards', coverEnabled);
  if (!items.length) {
    $('#searchPickbar').hidden = true;
    $('#searchResults').innerHTML = '<div class="empty">没有结果，换个关键词或翻页试试。</div>';
    $('#pager').innerHTML = '';
    observeCovers();
    updateSearchFab();
    return;
  }
  $('#searchPickbar').hidden = false;
  $('#searchResults').innerHTML = items.map((item) => {
    const sub = [];
    if (item.author) sub.push('作者：' + item.author);
    if (item.category) sub.push(item.category);
    if (item.tags && item.tags.length) sub.push(item.tags.slice(0, 4).join(' / '));
    const picked = state.picked.has(String(item.id));
    const inLib = !!item.in_library;
    const pick = '<label class="pick" title="选中后可批量下载"><input type="checkbox" data-pick="' +
      esc(item.id) + '"' + (picked ? ' checked' : '') + '></label>';
    const inlibBadge = inLib
      ? '<span class="badge inlib" title="本地库已有' + (item.library_rel ? '：' + esc(item.library_rel) : '') + '">已入库</span>'
      : '';
    const ops = '<button class="mini" data-act="detail">详情</button>' +
      '<button class="mini accent" data-act="download"' +
        (inLib ? ' title="本地库已有这本，重新下载会补齐缺页并覆盖同名文件"' : '') + '>' +
        (inLib ? '重新下载' : '下载') + '</button>';
    if (coverEnabled) {
      const badges = [];
      if (item.author) badges.push('<span class="badge dim">' + esc(item.author) + '</span>');
      if (item.category) badges.push('<span class="badge dim">' + esc(item.category) + '</span>');
      (item.tags || []).slice(0, 3).forEach((name) =>
        badges.push('<span class="badge tag">' + esc(name) + '</span>'));
      const cover = coverFailedRecently(item.id)
        ? '<div class="cover missing"></div>'
        : '<div class="cover"><img data-src="/api/cover?id=' + enc(item.id) + '&w=360" alt="" loading="lazy" decoding="async"></div>';
      return '<div class="result card' + (inLib ? ' inlib' : '') + '" data-id="' + esc(item.id) + '">' +
        pick + cover +
        '<div class="body"><div class="title">' + esc(item.title) + '</div>' +
        '<div class="sub"><span class="aid">JM' + esc(item.id) + '</span>' + inlibBadge + '</div>' +
        (badges.length ? '<div class="badges">' + badges.join('') + '</div>' : '') + '</div>' +
        '<div class="hover">' + ops + '</div></div>';
    }
    return '<div class="result' + (inLib ? ' inlib' : '') + '" data-id="' + esc(item.id) + '">' +
      pick +
      '<div class="idx">' + item.index + '</div>' +
      '<div class="body">' +
        '<div class="title">' + esc(item.title) + '</div>' +
        '<div class="sub"><span class="aid">JM' + esc(item.id) + '</span>' + inlibBadge +
          esc((sub.length ? '　' : '') + sub.join('　')) + '</div>' +
      '</div>' +
      '<div class="ops">' + ops + '</div></div>';
  }).join('');
  updateSearchPicked();
  observeCovers();
  translateResults();

  const page = search.page;
  const pages = data.page_count || 1;
  $('#pager').innerHTML = pages > 1
    ? '<button class="btn ghost" data-page="' + (page - 1) + '"' + (page <= 1 ? ' disabled' : '') + '>上一页</button>' +
      '<span class="meta" style="margin:0">' + page + ' / ' + pages + '</span>' +
      '<button class="btn ghost" data-page="' + (page + 1) + '"' + (page >= pages ? ' disabled' : '') + '>下一页</button>'
    : '';
  updateSearchFab();
}

/* 搜索结果卡片的「已入库」状态就地更新：只改这一张卡片，不整页重绘，
   免得下载完成/库变化时把滚动位置和已经加载的封面都重置掉。 */
function updateResultCard(card, inLib, rel) {
  card.classList.toggle('inlib', !!inLib);
  const sub = card.querySelector('.sub');
  if (sub) {
    let badge = sub.querySelector('.badge.inlib');
    if (inLib && !badge) {
      badge = document.createElement('span');
      badge.className = 'badge inlib';
      badge.textContent = '已入库';
      const anchor = sub.children && sub.children.length > 1 ? sub.children[1] : null;
      sub.insertBefore(badge, anchor);
    } else if (!inLib && badge && badge.parentNode) {
      badge.parentNode.removeChild(badge);
      badge = null;
    }
    if (badge) badge.title = '本地库已有' + (rel ? '：' + rel : '');
  }
  const btn = card.querySelector('[data-act="download"]');
  if (btn) {
    btn.textContent = inLib ? '重新下载' : '下载';
    if (inLib) btn.title = '本地库已有这本，重新下载会补齐缺页并覆盖同名文件';
    else btn.removeAttribute('title');
  }
}

/* 后端推来最新本地库车号集合后，就地刷新当前搜索结果的「已入库」标记。
   下载/导入/改名/删除完成后后端都会推一次，这里不用重新联网搜索。 */
function applyLibraryIds(ids) {
  const search = state.lastSearch;
  if (!search || search.mode !== 'online' || !search.data || !search.data.items) return false;
  const known = new Set((ids || []).map(String));
  let changed = false;
  search.data.items.forEach((item) => {
    const hit = known.has(String(item.id));
    if (!!item.in_library === hit) return;
    item.in_library = hit;
    if (!hit) item.library_rel = '';
    changed = true;
  });
  if (!changed) return false;
  const byId = new Map(search.data.items.map((item) => [String(item.id), item]));
  $$('#searchResults .result').forEach((card) => {
    const item = byId.get(String(card.dataset.id));
    if (item) updateResultCard(card, !!item.in_library, item.library_rel || '');
  });
  const detail = state.detailData;
  if (detail && String(detail.id) === String(state.detailId)) {
    const hit = known.has(String(detail.id));
    if (!!detail.in_library !== hit) {
      detail.in_library = hit;
      if (!hit) detail.library_rel = '';
      renderAlbumDetail(detail);
    }
  }
  return true;
}

function loadCover(img) {
  const src = img.dataset.src;
  if (!src) return;
  img.removeAttribute('data-src');
  img.src = src;
}

/* 封面取不到的车号 15 分钟内不再请求：搜索页频繁重绘时，缺封面的本子
   每次都发 /api/cover 只会换来一串 404。 */
const COVER_FAIL_TTL = 15 * 60 * 1000;

function coverFailedRecently(id) {
  const key = String(id);
  const at = state.coverFail.get(key);
  if (!at) return false;
  if (Date.now() - at > COVER_FAIL_TTL) {
    state.coverFail.delete(key);
    return false;
  }
  return true;
}

function markCoverFailed(id) {
  if (id) state.coverFail.set(String(id), Date.now());
}

function observeCovers(scope = '#searchResults') {
  if (state.coverObserver) {
    state.coverObserver.disconnect();
    state.coverObserver = null;
  }
  const images = $$(scope + ' .cover img[data-src]');
  if (!images.length) return;
  if (!('IntersectionObserver' in window)) {
    images.forEach(loadCover);
    return;
  }
  const observer = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (!entry.isIntersecting) return;
      observer.unobserve(entry.target);
      loadCover(entry.target);
    });
  }, { rootMargin: '320px 0px' });
  state.coverObserver = observer;
  images.forEach((img) => observer.observe(img));
}

function renderLocal() {
  const data = state.lastSearch.data;
  $('#searchResults').classList.remove('cards', 'video-list');
  $('#searchPickbar').hidden = true;
  setSearchMeta('本地 · ' + data.base_dir + ' · 匹配 ' + data.count + ' 个目录');
  if (!data.items.length) {
    $('#searchResults').innerHTML = '<div class="empty">没有匹配的本地目录。</div>';
    $('#pager').innerHTML = '';
    observeCovers();
    updateSearchFab();
    return;
  }
  $('#searchResults').innerHTML = data.items.map((item, index) => {
    const badges = [];
    if (item.id) badges.push('<span class="badge id">JM' + esc(item.id) + '</span>');
    if (item.pub_date) badges.push('<span class="badge dim">' + esc(item.pub_date) + '</span>');
    (item.tags || []).slice(0, 5).forEach((name) =>
      badges.push('<span class="badge tag">' + esc(name) + '</span>'));
    return '<div class="result" data-rel="' + esc(item.rel) + '">' +
      '<div class="idx">' + (index + 1) + '</div>' +
      '<div class="body">' +
        '<div class="title">' + esc(item.title || item.rel) + '</div>' +
        '<div class="sub">' + esc(item.rel) + ' · ' + item.image_count + ' 张 / ' + esc(item.size_human) + '</div>' +
        (badges.length ? '<div class="badges">' + badges.join('') + '</div>' : '') +
      '</div>' +
      '<div class="ops">' +
        '<button class="mini" data-act="open">打开</button>' +
        '<button class="mini accent" data-act="read">阅读</button>' +
      '</div></div>';
  }).join('');
  observeCovers();
  $('#pager').innerHTML = '';
  updateSearchFab();
}

function updateSearchPicked() {
  const count = state.picked.size;
  const over = count > MAX_SUBMIT_IDS;
  $('#searchPicked').textContent = '已选 ' + count +
    (over ? '（一次最多 ' + MAX_SUBMIT_IDS + ' 本）' : ' 本');
  $('#btnDownloadPicked').disabled = count === 0 || over;
  $('#btnSearchClear').disabled = count === 0;
  const search = state.lastSearch;
  const items = (search && search.mode === 'online' && search.data && search.data.items) || [];
  const ids = items.map((item) => String(item.id));
  const all = ids.length > 0 && ids.every((id) => state.picked.has(id));
  const some = ids.some((id) => state.picked.has(id));
  const box = $('#searchSelectAll');
  box.checked = all;
  box.indeterminate = !all && some;
}

function clearPicked() {
  state.picked.clear();
  $$('#searchResults input[data-pick]').forEach((input) => { input.checked = false; });
  updateSearchPicked();
}

function toggleSelectAll() {
  const search = state.lastSearch;
  const items = (search && search.mode === 'online' && search.data && search.data.items) || [];
  const checked = $('#searchSelectAll').checked;
  items.forEach((item) => {
    const id = String(item.id);
    if (checked) state.picked.add(id);
    else state.picked.delete(id);
  });
  $$('#searchResults input[data-pick]').forEach((input) => { input.checked = checked; });
  updateSearchPicked();
}

async function downloadPicked() {
  const ids = Array.from(state.picked);
  if (!ids.length) return;
  if (ids.length > MAX_SUBMIT_IDS) {
    toast('一次最多提交 ' + MAX_SUBMIT_IDS + ' 本，请分批或交给定时任务', 'err');
    return;
  }
  $('#downloadIds').value = ids.join(' ');
  clearPicked();
  await startDownload();
}

/* ---------------------------------------------------------------- 详情 */
function openModal(html) {
  $('#modalContent').innerHTML = html;
  $('#modal').classList.remove('hidden');
}

function closeModal() {
  $('#modal').classList.add('hidden');
  $('#modalContent').innerHTML = '';
  state.detailId = null;
  state.detailData = null;
  state.detailRel = null;
  state.detailRequestSeq += 1;
  state.promptSeq += 1;
  state.promptBusy = false;
  // 关掉弹窗后旧评论请求的结果不能再写进下一次打开的弹窗。
  commentState.seq += 1;
  commentState.albumId = '';
  commentState.replyTo = '';
  commentState.replyWho = '';
}

/* ---------------------------------------------------------------- 大图预览 */
/* 搜索结果/库详情的封面尺寸都太小，点开后在弹层里放大看。
   orig 是原尺寸封面地址：先显示小图（立刻有内容），再静默换成原图。 */
function openLightbox(src, title, orig) {
  const box = $('#lightbox');
  const body = $('#lightboxBody');
  if (!box || !body) return;
  $('#lightboxTitle').textContent = title || '';
  body.innerHTML = '';
  const img = document.createElement('img');
  img.alt = title || '封面';
  img.src = src || '';
  img.dataset.small = src || '';
  img.dataset.orig = orig || '';
  img.addEventListener('error', () => {
    if (img.dataset.small && img.src !== img.dataset.small) img.src = img.dataset.small;
  });
  body.appendChild(img);
  box.classList.remove('hidden');
  $('#btnLightboxOrig').hidden = !orig;
  if (orig) {
    const big = new Image();
    big.onload = () => {
      if (body.firstChild === img) {
        img.src = orig;
        $('#btnLightboxOrig').hidden = true;
      }
    };
    big.onerror = () => {};
    big.src = orig;
  }
}

function closeLightbox() {
  const box = $('#lightbox');
  if (!box) return;
  box.classList.add('hidden');
  const body = $('#lightboxBody');
  if (body) body.innerHTML = '';
}

/* ---------------------------------------------------------------- 视频播放 */
/* 只播放后端签发的同源短期令牌流（/api/video/stream?token=...），不直接加载外部
   媒体地址；令牌过期或源失效时点「重试」会重新解析并换取新令牌。 */
function renderPlayerQuality(sources, activeId) {
  const bar = $('#playerQuality');
  if (!bar) return;
  const list = Array.isArray(sources) ? sources : [];
  bar.hidden = list.length < 2;
  bar.innerHTML = list.map((s) => '<button class="btn ghost' + (s.id === activeId ? ' active' : '') +
    '" type="button" data-psource="' + esc(s.id) + '">' + esc(s.label || s.id) + '</button>').join('');
  if (bar.querySelectorAll) {
    bar.querySelectorAll('[data-psource]').forEach((btn) => {
      btn.addEventListener('click', () => switchPlayerQuality(btn.dataset.psource));
    });
  }
}

function openPlayer(streamUrl, title, meta) {
  const box = $('#player');
  const video = $('#videoPlayer');
  if (!box || !video || !streamUrl) return;
  const info = meta || {};
  const current = state.player || {};
  const sources = Array.isArray(current.sources) ? current.sources : [];
  const activeId = current.sourceId || info.source_id || '';
  const sourceLabel = (info.kind || current.kind) === 'local' ? '本地视频' : '公开视频源';
  $('#playerTitle').textContent = title || '视频播放';
  $('#playerMeta').textContent = sourceLabel + (info.label ? ' · ' + info.label : '') +
    (info.expires_in ? ' · 播放令牌 ' + info.expires_in + ' 秒内有效，过期请点「重试」' : '');
  renderPlayerQuality(sources, activeId);
  video.src = streamUrl;
  box.classList.remove('hidden');
  const attempt = video.play();
  if (attempt && attempt.catch) attempt.catch(() => { /* 用户需先点播放或自动播放被拦截 */ });
}

/* 在播放弹层里切换画质：重新换取同源令牌，尽量保留播放进度。 */
async function switchPlayerQuality(sourceId) {
  const current = state.player;
  if (!current || !current.url || !sourceId || current.sourceId === sourceId) return;
  const video = $('#videoPlayer');
  const box = $('#player');
  if (!video || !box || box.classList.contains('hidden')) return;
  const resumeAt = Number(video.currentTime) || 0;
  const wasPaused = !!video.paused;
  try {
    const meta = await api('/api/video/play?url=' + enc(current.url) +
      '&source_id=' + enc(sourceId));
    current.sourceId = sourceId;
    renderPlayerQuality(current.sources || [], sourceId);
    const label = meta.label || ((current.sources || []).find((s) => s.id === sourceId) || {}).label || '';
    $('#playerMeta').textContent = '公开视频源' + (label ? ' · ' + label : '') +
      (meta.expires_in ? ' · 播放令牌 ' + meta.expires_in + ' 秒内有效，过期请点「重试」' : '');
    const restore = () => {
      if (resumeAt > 0) { try { video.currentTime = resumeAt; } catch (e) { /* ignore */ } }
      if (!wasPaused) { const attempt = video.play(); if (attempt && attempt.catch) attempt.catch(() => {}); }
    };
    if (video.addEventListener) video.addEventListener('loadedmetadata', restore, { once: true });
    video.src = meta.stream_url;
    const attempt = video.play();
    if (attempt && attempt.catch) attempt.catch(() => {});
  } catch (e) {
    toast('切换画质失败：' + e.message, 'err');
  }
}

function closePlayer() {
  const box = $('#player');
  const video = $('#videoPlayer');
  if (!box || !video) return;
  try { video.pause(); } catch (e) { /* ignore */ }
  video.removeAttribute('src');
  try { video.load(); } catch (e) { /* ignore */ }
  box.classList.add('hidden');
}

/* 重新解析并播放当前弹层里的视频（令牌过期/源失效后的「重试」）。 */
async function retryPlayer() {
  const current = state.player;
  if (!current) { closePlayer(); return; }
  if (current.kind === 'local') {
    if (!current.streamUrl) { closePlayer(); return; }
    openPlayer(current.streamUrl, current.title || '本地视频', { kind: 'local', label: '本地视频' });
    return;
  }
  if (!current.url) { closePlayer(); return; }
  $('#playerMeta').textContent = '正在重新解析视频源…';
  await playHanime(current.url, current.title || '', current.sourceId);
}

/* ---------------------------------------------------------------- 评论 */
const commentState = { albumId: '', page: 1, pages: 1, total: 0, seq: 0, replyTo: '', replyWho: '' };

function commentsHtml(albumId) {
  return (
    '<div class="comments" data-album="' + esc(albumId) + '">' +
      '<div class="comments-head"><b>评论</b><span class="meta" id="commentsMeta">加载中…</span></div>' +
      '<div class="comments-list" id="commentsList"></div>' +
      '<div class="comment-replybar" id="commentReplyBox" hidden>' +
        '<span id="commentReplyTo"></span>' +
        '<button class="mini" type="button" id="btnCancelReply">取消回复</button>' +
      '</div>' +
      '<textarea class="modal-textarea" id="commentInput" rows="2" maxlength="500" ' +
        'placeholder="说点什么…（登录后才能发表）"></textarea>' +
      '<div class="row-actions" style="margin-top:8px">' +
        '<button class="btn primary" type="button" id="btnPostComment">发表评论</button>' +
        '<button class="btn ghost" type="button" id="btnCommentsMore" hidden>加载更多</button>' +
      '</div>' +
    '</div>'
  );
}

function commentItemHtml(item, depth) {
  const indent = Math.min(depth || 0, 3) * 18;
  const likes = (item.likes != null) ? '　👍 ' + item.likes : '';
  const replies = (item.replies || []).map((reply) => commentItemHtml(reply, (depth || 0) + 1)).join('');
  return (
    '<div class="comment" data-cid="' + esc(item.id) + '"' + (indent ? ' style="margin-left:' + indent + 'px"' : '') + '>' +
      '<div class="comment-top">' +
        '<span class="comment-who">' + esc(item.nickname || '匿名') + '</span>' +
        '<span class="comment-meta">' + esc(item.at || '') + (item.spoiler ? '　剧透' : '') + esc(likes) + '</span>' +
        '<button class="mini comment-reply" type="button" data-act="reply" data-cid="' + esc(item.id) + '" ' +
          'data-who="' + esc(item.nickname || '') + '">回复</button>' +
      '</div>' +
      '<div class="comment-text">' + esc(item.content || '') + '</div>' +
      replies +
    '</div>'
  );
}

async function loadComments(albumId, page = 1, append = false) {
  const id = String(albumId || '');
  if (!id) return;
  commentState.albumId = id;
  const seq = ++commentState.seq;
  const list = $('#commentsList');
  const meta = $('#commentsMeta');
  if (!append && list) list.innerHTML = '<div class="empty">加载评论…</div>';
  try {
    const result = await api('/api/comments?id=' + enc(id) + '&page=' + page);
    if (seq !== commentState.seq) return;
    const data = (result && (result.data || result)) || {};
    commentState.page = data.page || page;
    commentState.pages = data.pages || 1;
    commentState.total = data.total || 0;
    const items = data.items || [];
    if (list) {
      const html = items.map((item) => commentItemHtml(item, 0)).join('');
      if (append) list.insertAdjacentHTML('beforeend', html);
      else list.innerHTML = html || '<div class="empty">还没有评论</div>';
    }
    if (meta) meta.textContent = commentState.total ? '共 ' + commentState.total + ' 条' : '暂无';
    const more = $('#btnCommentsMore');
    if (more) more.hidden = !(commentState.pages > commentState.page);
  } catch (e) {
    if (seq !== commentState.seq) return;
    if (list && !append) list.innerHTML = '<div class="empty">评论加载失败：' + esc(e.message) + '</div>';
    if (meta) meta.textContent = '';
  }
}

function setCommentReply(cid, who) {
  commentState.replyTo = cid || '';
  commentState.replyWho = who || '';
  const box = $('#commentReplyBox');
  const label = $('#commentReplyTo');
  if (label) label.textContent = cid ? '回复 ' + (who || cid) : '';
  if (box) box.hidden = !cid;
  if (cid) {
    const input = $('#commentInput');
    if (input) input.focus();
  }
}

async function postComment() {
  const albumId = commentState.albumId;
  const input = $('#commentInput');
  if (!albumId || !input) return;
  const content = input.value.trim();
  if (!content) {
    toast('先写点内容再发表');
    input.focus();
    return;
  }
  const button = $('#btnPostComment');
  if (button) button.disabled = true;
  try {
    await api('/api/comments', { id: albumId, content, reply_to: commentState.replyTo || null });
    input.value = '';
    setCommentReply('', '');
    toast('评论已发表');
    await loadComments(albumId, 1, false);
  } catch (e) {
    toast('发表失败：' + e.message, 'err');
  } finally {
    if (button) button.disabled = false;
  }
}

function albumModalHtml(album) {
  const tags = (album.tags || []).map((tag) => '<i>' + esc(tag) + '</i>').join('');
  const works = (album.works || []).map((name) =>
    '<button class="linklike" type="button" data-search-work="' + esc(name) + '">' + esc(name) + '</button>').join('、');
  const actors = (album.actors || []).map((name) =>
    '<button class="linklike" type="button" data-search-actor="' + esc(name) + '">' + esc(name) + '</button>').join('、');
  const cacheHint = album.stale
    ? '<div class="meta">显示缓存，正在后台校验…</div>'
    : (album.memory_hit ? '<div class="meta">来自记忆缓存</div>' : '');
  return (
    '<h2>' + esc(album.title) + '</h2>' +
    '<div class="modal-sub">JM' + esc(album.id) + '　' + esc(album.author || '') + '</div>' +
    '<div class="modal-cover"><img class="modal-cover-img" src="/api/cover?id=' + enc(album.id) +
      '&w=360" alt="封面" loading="lazy"' +
      ' data-cover-id="' + esc(album.id) + '" data-cover-title="' + esc(album.title || '') + '"' +
      ' onerror="this.closest(\'.modal-cover\').hidden = true">' +
      '<span class="modal-cover-tip">点封面看大图</span></div>' +
    cacheHint +
    '<div class="tags">' + tags + '</div>' +
    '<div class="detail-row"><span>页数</span><b>' + album.pages + '</b></div>' +
    '<div class="detail-row"><span>章节</span><b>' + album.episodes + '</b></div>' +
    '<div class="detail-row"><span>发布</span><b>' + esc(album.pub_date) + '</b></div>' +
    '<div class="detail-row"><span>观看</span><b>' + esc(album.views) + '　喜欢 ' + esc(album.likes) + '</b></div>' +
    (works ? '<div class="detail-row"><span>作品</span><b>' + works + '</b></div>' : '') +
    (actors ? '<div class="detail-row"><span>角色</span><b>' + actors + '</b></div>' : '') +
    '<div class="modal-actions">' +
      '<button class="btn ghost" onclick="refreshAlbumDetail(\'' + esc(album.id) + '\')">刷新详情</button>' +
      '<button class="btn ghost" onclick="closeModal()">关闭</button>' +
      '<button class="btn primary" onclick="downloadAlbum(\'' + esc(album.id) + '\')"' +
        (album.in_library ? ' title="本地库已有这本，重新下载会补齐缺页并覆盖同名文件"' : '') + '>' +
        (album.in_library ? '重新下载' : '下载') + '</button>' +
    '</div>' +
    commentsHtml(album.id)
  );
}

function renderAlbumDetail(album) {
  state.detailId = String(album.id || '');
  state.detailData = album;
  openModal(albumModalHtml(album));
  loadComments(album.id);
}

async function showAlbumDetail(albumId, force = false) {
  openModal('<div class="empty">' + (force ? '强制联网刷新…' : '加载详情…') + '</div>');
  try {
    const result = await api('/api/album', { id: albumId, force: !!force });
    renderAlbumDetail(result.data);
  } catch (e) {
    state.detailId = String(albumId || '');
    openModal('<div class="empty">加载失败：' + esc(e.message) + '</div>');
  }
}

function refreshAlbumDetail(albumId) {
  showAlbumDetail(albumId, true);
}

/* ---------------------------------------------------------------- 库详情 */
/* 库里每本的详情：作者与 TAG 都能点，点了直接跳到搜索页按对应维度搜。
   本地记忆里没作者/TAG 的老本子，打开时按车号联网补全一次。 */
/* 视频详情：作者与 TAG 点一下切到「H 站视频」范围，按关键词搜同类或同作者作品。 */
function videoDetailHtml(item) {
  const tags = (item.tags || []).map((tag) =>
    '<button class="tag-chip" type="button" data-hsearch-tag="' + esc(tag) + '">' + esc(tag) + '</button>').join('');
  const author = item.author
    ? '<button class="linklike" type="button" data-hsearch-author="' + esc(item.author) + '">' + esc(item.author) + '</button>'
    : '<span class="dim">未记录</span>';
  const rows = [
    ['文件', esc(item.filename || item.rel)],
    ['车号', item.video_id ? 'H1-' + esc(item.video_id) : '—'],
    ['大小', esc(item.size_human || '—')],
    ['时长', esc(item.duration || '—')],
    ['播放', esc(item.views || '—')],
    ['日期', esc(item.pub_date || item.added || '—')],
  ].map((row) => '<div class="detail-row"><span>' + row[0] + '</span><b>' + row[1] + '</b></div>').join('');
  const thumb = item.thumbnail
    ? '<div class="video-detail-thumb"><img loading="lazy" src="' + esc(hanimeThumbUrl(item.thumbnail)) + '" alt=""></div>'
    : '';
  const actions = [
    item.url ? '<button class="btn ghost" type="button" data-video-play="' + esc(item.rel) + '">播放</button>' : '',
    '<button class="btn ghost" type="button" data-lib-open="' + esc(item.rel) + '">打开文件</button>',
    '<button class="btn ghost" type="button" data-video-enrich="' + esc(item.rel) + '">联网补全</button>',
    '<button class="btn ghost" type="button" data-lib-close="1">关闭</button>',
  ].join('');
  return (
    '<h2>' + esc(item.title || item.rel) + '</h2>' +
    thumb +
    '<div class="modal-sub">作者　' + author + '</div>' +
    rows +
    '<div class="tags">' + (tags || '<span class="dim">还没有 TAG，可以点下面的「联网补全」抓一次</span>') + '</div>' +
    '<div class="meta" id="libDetailNote">点作者或 TAG 可以切到 H 站搜索同类或同作者作品。</div>' +
    '<div class="modal-actions">' + actions + '</div>'
  );
}

function libraryDetailHtml(item) {
  if (item.kind === 'video') return videoDetailHtml(item);
  const tags = (item.tags || []).map((tag) =>
    '<button class="tag-chip" type="button" data-search-tag="' + esc(tag) + '">' + esc(tag) + '</button>').join('');
  const author = item.author
    ? '<button class="linklike" type="button" data-search-author="' + esc(item.author) + '">' + esc(item.author) + '</button>'
    : '<span class="dim">未记录</span>';
  const rows = [
    ['目录', esc(item.rel)],
    ['车号', item.id ? 'JM' + esc(item.id) : '—'],
    ['张数', esc(item.count) + ' 张' + (item.missing ? '（比官网少 ' + esc(item.missing) + ' 页）' : '')],
    ['大小', esc(item.size_human || '—')],
    ['日期', esc(item.pub_date || '—')],
  ].map((row) => '<div class="detail-row"><span>' + row[0] + '</span><b>' + row[1] + '</b></div>').join('');
  return (
    '<h2>' + esc(item.title || item.rel) + '</h2>' +
    '<div class="modal-sub">作者　' + author + '</div>' +
    rows +
    '<div class="tags">' + (tags || '<span class="dim">还没有 TAG，可以点下面的「联网补全」抓一次</span>') + '</div>' +
    '<div class="meta" id="libDetailNote">点作者或 TAG 可以直接搜同类作品。</div>' +
    '<div class="modal-actions">' +
      '<button class="btn ghost" type="button" data-lib-read="' + esc(item.rel) + '">阅读</button>' +
      '<button class="btn ghost" type="button" data-lib-open="' + esc(item.rel) + '">打开目录</button>' +
      (item.id ? '<button class="btn ghost" type="button" data-lib-enrich="' + esc(item.id) + '">联网补全</button>' : '') +
      '<button class="btn ghost" type="button" data-lib-close="1">关闭</button>' +
    '</div>' +
    (item.id ? commentsHtml(item.id) : '')
  );
}

function libraryItemOf(rel) {
  return (state.library || []).find((item) => item.rel === rel) ||
    (state.videoLibrary || []).find((item) => item.rel === rel) || null;
}

function showLibraryDetail(rel) {
  const item = libraryItemOf(rel);
  if (!item) return;
  state.detailRel = item.rel;
  const requestSeq = ++state.detailRequestSeq;
  openModal(libraryDetailHtml(item));
  if (item.kind === 'video') {
    if (item.url && (!item.author || !(item.tags || []).length || !item.thumbnail)) {
      enrichVideoDetail(item, requestSeq);
    }
    return;
  }
  if (item.id) loadComments(item.id);
  if (item.id && (!item.author || !(item.tags || []).length)) enrichLibraryDetail(item, requestSeq);
}

async function enrichLibraryDetail(item, requestSeq) {
  const note = $('#libDetailNote');
  if (note) note.textContent = '正在联网补全作者与 TAG…';
  try {
    const result = await api('/api/album', { id: item.id });
    const album = result.data || {};
    const tags = (album.tags && album.tags.length) ? album.tags : (item.tags || []);
    const expect = Number(album.pages || item.expect || 0);
    const count = Number(item.count || 0);
    const merged = Object.assign({}, item, {
      title: album.title || item.title,
      album_title: album.title || item.album_title,
      author: album.author || item.author,
      tags,
      tag_keys: tags.map((name) => state.tagKeys[name] || name),
      expect,
      missing: expect ? Math.max(0, expect - count) : 0,
      pub_date: album.pub_date || item.pub_date,
    });
    if ($('#modal').classList.contains('hidden') || state.detailRel !== item.rel ||
        state.detailRequestSeq !== requestSeq) return;
    const index = state.library.findIndex((entry) => entry.rel === item.rel);
    if (index >= 0) state.library[index] = merged;
    openModal(libraryDetailHtml(merged));
    if (merged.id) loadComments(merged.id);
    renderLibrary(state.libraryBase);
  } catch (e) {
    if (state.detailRel === item.rel && state.detailRequestSeq === requestSeq && note) {
      note.textContent = '联网补全失败：' + e.message + '（开 VPN 或稍后再试）';
    }
  }
}

/* 视频详情缺作者/TAG/封面时按影片链接联网补全一次；解析结果也会回填到本地索引。 */
async function enrichVideoDetail(item, requestSeq) {
  const note = $('#libDetailNote');
  if (note) note.textContent = '正在联网补全作者、TAG 与封面…';
  try {
    const result = await api('/api/video/inspect', { url: item.url });
    const video = result.video || {};
    const tags = (video.tags && video.tags.length) ? video.tags : (item.tags || []);
    const merged = Object.assign({}, item, {
      title: video.title || item.title,
      artist: video.artist || item.author,
      author: video.artist || item.author,
      tags,
      tag_keys: tags.map((name) => state.tagKeys[name] || name),
      thumbnail: video.thumbnail || item.thumbnail,
      duration: video.duration || item.duration,
      views: video.views || item.views,
      pub_date: video.upload_date || item.pub_date,
    });
    if ($('#modal').classList.contains('hidden') || state.detailRel !== item.rel ||
        state.detailRequestSeq !== requestSeq) return;
    const index = state.library.findIndex((entry) => entry.rel === item.rel);
    if (index >= 0) state.library[index] = merged;
    const vindex = (state.videoLibrary || []).findIndex((entry) => entry.rel === item.rel);
    if (vindex >= 0) state.videoLibrary[vindex] = merged;
    openModal(videoDetailHtml(merged));
    renderLibrary(state.libraryBase);
    renderVideoLibrary();
    loadLibrary();
  } catch (e) {
    if (state.detailRel === item.rel && state.detailRequestSeq === requestSeq && note) {
      note.textContent = '联网补全失败：' + e.message + '（开 VPN 或稍后再试）';
    }
  }
}

/* 从详情跳到搜索：TAG/作者/作品/角色 → 对应搜索维度。 */
function jumpSearch(type, value) {
  const query = String(value || '').trim();
  if (!query) return;
  closeModal();
  const typeSel = $('#searchType');
  if (typeSel) typeSel.value = type;
  $('#q').value = query;
  syncTagDatalist();
  switchTab('search');
  doSearch();
}

/* 视频详情的作者/TAG → 切到 H 站范围按关键词搜同类或同作者作品。 */
function jumpHanimeSearch(value) {
  const query = String(value || '').trim();
  if (!query) return;
  closeModal();
  if (state.searchScope !== 'hanime') setSearchScope('hanime');
  const input = $('#q');
  if (input) input.value = query;
  switchTab('search');
  doHanimeSearch();
}

/* 从本地库/视频库播放视频：直接播 videos/ 下的本地文件（支持 Range 拖动），不依赖网络。 */
function playLibraryVideo(item) {
  if (!item || !item.rel) { toast('这个视频缺少本地文件，无法播放', 'err'); return; }
  closeModal();
  const streamUrl = '/api/video/local?rel=' + enc(item.rel);
  state.player = {
    kind: 'local',
    url: '',
    title: item.title || item.filename || '本地视频',
    sources: [],
    sourceId: '',
    streamUrl,
  };
  openPlayer(streamUrl, state.player.title, { kind: 'local', label: '本地视频', mime: item.mime || '' });
}

/* ---------------------------------------------------------------- 视频库 */
/* 视频库视图：与 H 站搜索同一套卡片（.result.video-card）；数据来自 videos/ 目录 +
   .hud/video_index.json，下载的和导入的本地视频都在这里展示。 */
function setVideoLibraryVisible(show) {
  const main = $('#libraryMain');
  const view = $('#videoLibraryView');
  state.videoLibraryOpen = !!show;
  if (main) main.hidden = !!show;
  if (view) view.hidden = !show;
}

function enterVideoLibrary() {
  if (!state.adultConfirmed) { enterLibrary(); return; }
  showLibraryContent();
  setVideoLibraryVisible(true);
  loadVideoLibrary();
}

function leaveVideoLibrary() {
  setVideoLibraryVisible(false);
  if (state.library.length) renderLibrary(state.libraryBase);
}

async function loadVideoLibrary() {
  const seq = ++state.videoLibraryLoadSeq;
  const box = $('#videoLibraryList');
  if (box && !(state.videoLibrary || []).length) {
    box.innerHTML = '<div class="empty">读取视频库中…</div>';
  }
  try {
    const result = await api('/api/video/library');
    if (seq !== state.videoLibraryLoadSeq) return;
    state.videoLibrary = result.items || [];
    state.videoLibraryBase = result.base_dir || 'videos';
    state.videoLibraryMeta = {
      total: Number(result.total || 0),
      missing: Number(result.meta_missing || 0),
    };
    renderVideoLibrary();
  } catch (e) {
    if (seq !== state.videoLibraryLoadSeq) return;
    if (box) box.innerHTML = '<div class="empty">读取视频库失败：' + esc(e.message) + '</div>';
  }
}

function videoLibraryCardHtml(item) {
  const id = item.video_id || item.id || '';
  const title = item.title || item.filename || ('视频 ' + (id || ''));
  const thumb = item.thumbnail
    ? '<img src="' + esc(hanimeThumbUrl(item.thumbnail)) + '" alt="" loading="lazy" decoding="async">'
    : '';
  const badges = item.duration ? '<span class="vbadge">' + esc(item.duration) + '</span>' : '';
  const metaBits = [];
  if (item.author) metaBits.push('<span>作者 ' + esc(item.author) + '</span>');
  if (item.views) metaBits.push('<span>' + esc(item.views) + '</span>');
  if (item.pub_date) metaBits.push('<span>' + esc(item.pub_date) + '</span>');
  if (item.size_human) metaBits.push('<span>' + esc(item.size_human) + '</span>');
  if (item.memory === false) metaBits.push('<span style="color:#e0a45e">缺元数据</span>');
  return '<div class="result video-card" data-lib-rel="' + esc(item.rel || '') +
    '" data-video-url="' + esc(item.url || '') + '" data-video-id="' + esc(id) +
    '" data-title="' + esc(title) + '">' +
    '<div class="vthumb' + (item.thumbnail ? '' : ' missing') + '">' + thumb + badges + '</div>' +
    '<div class="body"><div class="title">' + esc(title) + '</div>' +
      (metaBits.length ? '<div class="vmeta">' + metaBits.join('') + '</div>' : '') +
      '<div class="sub"><span class="aid">hanime1 · ' + esc(id || '未匹配') + '</span>' +
      '<span class="vurl">' + esc(item.filename || '') + '</span></div></div>' +
    '<div class="ops">' +
      '<button class="mini accent" data-vlib="play" title="播放本地视频">播放</button>' +
      '<button class="mini" data-vlib="detail" title="查看详情、TAG 与作者">详情</button>' +
      '<button class="mini" data-vlib="copy" title="复制 H 站链接">复制链接</button>' +
    '</div></div>';
}

function renderVideoLibrary() {
  const box = $('#videoLibraryList');
  if (!box) return;
  const items = state.videoLibrary || [];
  const stats = state.videoLibraryMeta || {};
  const missing = Number(stats.missing != null ? stats.missing
    : items.filter((item) => item.memory === false).length);
  const meta = $('#videoLibraryMeta');
  if (meta) meta.textContent = items.length
    ? (items.length + ' 个视频' + (missing ? ' · ' + missing + ' 个缺元数据' : ''))
    : '还没有视频';
  const hint = $('#videoLibraryHint');
  if (hint) hint.textContent = !items.length
    ? '下载 H 站视频，或点右上角「导入视频…」把本地视频加进来。'
    : (missing
      ? '有 ' + missing + ' 个视频还没有作者/TAG/封面：点「详情」再点「联网补全」即可写入元数据。'
      : '与 H 站搜索结果同一套卡片：播放走本地文件；详情里可点作者/TAG 搜同类。');
  box.innerHTML = items.length ? items.map(videoLibraryCardHtml).join('') : '';
}

function onVideoLibraryAction(action, row) {
  const rel = row ? (row.dataset.libRel || '') : '';
  const item = rel ? libraryItemOf(rel) : null;
  if (action === 'play' && item) { playLibraryVideo(item); return; }
  if (action === 'detail' && rel) { showLibraryDetail(rel); return; }
  if (action === 'copy') copyText(item ? item.url : (row ? row.dataset.videoUrl : ''));
}

/* 导入视频：本地视频（H 站或别处）复制进 videos/；能识别编号的按编号直接搜 H 站，
   识别不出的按文件名清理出的标题与时长特征搜索匹配，匹配到就改成 H1-<编号>-<标题>.<后缀>
   并写入作者/TAG/封面；匹配不到的保留原文件名导入。 */
function openVideoImportModal() {
  openModal(
    '<h2>导入视频</h2>' +
    '<div class="modal-sub">选本地视频文件或文件夹：文件名能识别出编号（如 H1-409635-…、watch?v=…、[409635] 或开头数字）时直接按编号搜索 H 站；否则按文件名清理出的标题与时长特征搜索匹配。匹配到的会改名为 H1-&lt;编号&gt;-&lt;标题&gt; 并写入作者/TAG/封面，匹配不到的保留原文件名导入。文件会复制进 videos/，不会删除原文件。</div>' +
    '<textarea id="videoImportPaths" class="modal-textarea" placeholder="每行一个视频文件或文件夹路径，也可以点“选择文件…”/“选择文件夹…”"></textarea>' +
    '<label class="checkline" style="margin-top:10px"><input id="videoImportSkipExisting" type="checkbox" checked> 跳过已经入库的视频（按文件名、路径与识别出的编号判断）</label>' +
    '<div class="row-actions" style="margin-top:10px">' +
      '<button class="btn ghost" id="btnVideoImportPickFiles">选择文件…</button>' +
      '<button class="btn ghost" id="btnVideoImportPickFolder">选择文件夹…</button>' +
      '<button class="btn ghost" id="btnVideoImportScan">分析匹配</button>' +
      '<span class="meta" id="videoImportMeta" style="margin:0"></span>' +
    '</div>' +
    '<div id="videoImportPreview"></div>' +
    '<div class="progress hidden" id="videoImportProgress" style="margin-top:8px"><div class="bar" id="videoImportBar"></div></div>' +
    '<div class="meta" id="videoImportProgressMeta"></div>' +
    '<div class="modal-actions">' +
      '<button class="btn ghost" id="videoImportCancel">关闭</button>' +
      '<button class="btn primary" id="videoImportRun" disabled>开始导入</button>' +
    '</div>'
  );
  state.videoImportItems = [];
  state.videoImportTask = null;
  state.videoImportMeta = null;
  $('#videoImportCancel').addEventListener('click', closeModal);
  $('#btnVideoImportPickFiles').addEventListener('click', () => pickVideoImport('files'));
  $('#btnVideoImportPickFolder').addEventListener('click', () => pickVideoImport('folder'));
  $('#btnVideoImportScan').addEventListener('click', scanVideoImports);
  $('#videoImportRun').addEventListener('click', runVideoImport);
  const paths = $('#videoImportPaths');
  if (paths) paths.addEventListener('input', () => {
    if (state.videoImportItems.length) {
      state.videoImportItems = [];
      const preview = $('#videoImportPreview');
      if (preview) preview.innerHTML = '';
      const run = $('#videoImportRun');
      if (run) run.disabled = true;
      const meta = $('#videoImportMeta');
      if (meta) meta.textContent = '';
    }
  });
  if (paths && paths.focus) paths.focus();
}

async function pickVideoImport(mode) {
  try {
    const endpoint = mode === 'folder' ? '/api/video/import/pick-folder' : '/api/video/import/pick';
    const result = await api(endpoint, {});
    const picked = mode === 'folder' ? (result.path ? [result.path] : []) : (result.paths || []);
    if (!picked.length) return;
    const box = $('#videoImportPaths');
    const existing = box.value ? box.value.replace(/\s+$/, '') + '\n' : '';
    box.value = existing + picked.join('\n');
    await scanVideoImports();
  } catch (e) {
    toast('选择视频失败：' + e.message, 'err');
  }
}

function videoImportPaths() {
  return ($('#videoImportPaths') ? $('#videoImportPaths').value : '')
    .split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
}

function videoImportNoteText(item) {
  if (item.state === 'existing') return '已在视频库：' + (item.existing_target || item.filename || '');
  if (item.state === 'matched') {
    const how = (item.match && item.match.how === 'feature-search') ? '标题特征匹配' : '编号匹配';
    const score = (item.match && item.match.score != null && item.match.how === 'feature-search')
      ? ' · 相似度 ' + Math.round(Number(item.match.score) * 100) + '%' : '';
    const extra = item.note ? ' · ' + item.note : '';
    return how + score + extra;
  }
  return item.note || '未匹配：按原文件名导入';
}

function renderVideoImportPreview(data) {
  const items = (data && data.items) || [];
  state.videoImportItems = items;
  state.videoImportMeta = data || null;
  const preview = $('#videoImportPreview');
  const meta = $('#videoImportMeta');
  const run = $('#videoImportRun');
  if (meta) {
    meta.textContent = items.length
      ? ('共 ' + items.length + ' 个 · 匹配 ' + Number(data.matched || 0) +
         ' · 未匹配 ' + Number(data.unmatched || 0) + ' · 已在库 ' + Number(data.existing || 0))
      : '没有找到视频文件（支持 mp4 / m4v / webm / mov / mkv / avi / flv / wmv / ts）';
  }
  if (!preview) return;
  if (!items.length) {
    preview.innerHTML = '';
    if (run) run.disabled = true;
    return;
  }
  preview.innerHTML = '<div class="vim-list">' + items.map((item, index) => {
    const match = item.match || {};
    const stateName = item.state || 'unmatched';
    const id = match.id || item.id || '';
    const title = match.title || item.title_hint || item.filename || '';
    const badge = stateName === 'existing'
      ? '<span class="vim-badge existing">已在视频库</span>'
      : (stateName === 'matched'
        ? '<span class="vim-badge matched">' + (match.how === 'feature-search' ? '标题匹配' : '编号匹配') + '</span>'
        : '<span class="vim-badge unmatched">未匹配</span>');
    const bits = [];
    if (match.artist) bits.push('作者 ' + esc(match.artist));
    if (match.duration) bits.push('时长 ' + esc(match.duration));
    else if (item.duration_text) bits.push('本地 ' + esc(item.duration_text));
    if (item.size_human) bits.push(esc(item.size_human));
    const noteText = videoImportNoteText(item);
    const candidates = (item.candidates || []).slice(0, 3).map((c) =>
      esc(c.title || c.id || '') + '（' + Math.round((Number(c.score) || 0) * 100) + '%）').join('；');
    const target = stateName !== 'existing'
      ? '<div class="vim-target">' + (id ? 'H1-' + esc(id) + '-' : '') + esc(title) + '</div>'
      : '';
    return '<div class="vim-row' + (stateName === 'existing' ? ' existing' : '') + '">' +
      '<input type="checkbox" class="vim-check" data-vimport-index="' + index + '"' +
      (stateName === 'existing' ? ' disabled' : ' checked') + '>' +
      '<div class="vim-main">' +
        '<div class="vim-head"><span class="vim-name">' + esc(item.filename || '') + '</span>' + badge + '</div>' +
        (bits.length ? '<div class="vim-meta">' + bits.join(' · ') + '</div>' : '') +
        (id ? '<div class="vim-id">H 站编号 ' + esc(id) + '</div>' : '') +
        target +
        '<div class="vim-note">' + esc(noteText) + '</div>' +
        (candidates ? '<div class="vim-cand">候选：' + candidates + '</div>' : '') +
      '</div></div>';
  }).join('') + '</div>';
  if (run) run.disabled = !items.some((item) => item.state !== 'existing');
}

async function scanVideoImports() {
  if (state.videoImportScanning) { toast('分析正在进行，请等待当前分析完成', 'err'); return; }
  const paths = videoImportPaths();
  if (!paths.length) { toast('请先选择或填写视频文件/文件夹路径', 'err'); return; }
  state.videoImportScanning = true;
  state.videoImportItems = [];
  const scanBtn = $('#btnVideoImportScan');
  const meta = $('#videoImportMeta');
  const preview = $('#videoImportPreview');
  const run = $('#videoImportRun');
  if (scanBtn) scanBtn.disabled = true;
  if (run) run.disabled = true;
  if (preview) preview.innerHTML = '';
  if (meta) meta.textContent = '分析匹配中…（能识别编号就直接搜编号，否则按视频标题特征搜 H 站，可能要一会儿）';
  try {
    const result = await api('/api/video/import/scan', { paths }, undefined, 1800000);
    if (!$('#videoImportPaths')) return;
    renderVideoImportPreview(result);
  } catch (e) {
    if ($('#videoImportMeta')) $('#videoImportMeta').textContent = '分析失败：' + e.message;
    if (!state.videoImportItems.length && meta) meta.textContent = '分析失败：' + e.message;
    toast('分析视频失败：' + e.message, 'err');
  } finally {
    state.videoImportScanning = false;
    if (scanBtn) scanBtn.disabled = false;
  }
}

async function runVideoImport() {
  const checks = $$('#videoImportPreview [data-vimport-index]:checked');
  const items = checks.map((box) => {
    const item = state.videoImportItems[Number(box.dataset.vimportIndex)];
    return item ? Object.assign({}, item, { path: item.path, match: item.match || null }) : null;
  }).filter(Boolean);
  if (!items.length) {
    toast('请先勾选要导入的视频（没有可导入项时先点“分析匹配”）', 'err');
    return;
  }
  const run = $('#videoImportRun');
  if (run) run.disabled = true;
  const wrap = $('#videoImportProgress');
  if (wrap) wrap.classList.remove('hidden');
  try {
    const result = await api('/api/video/import/run', {
      items,
      skip_existing: $('#videoImportSkipExisting') ? $('#videoImportSkipExisting').checked : true,
    });
    state.videoImportTask = result.task || null;
    if (state.videoImportTask) updateVideoImportProgress(state.videoImportTask);
  } catch (e) {
    toast('开始导入失败：' + e.message, 'err');
    if (run) run.disabled = false;
  }
}

function updateVideoImportProgress(task) {
  if (!task) return;
  state.videoImportTask = task;
  const wrap = $('#videoImportProgress');
  const bar = $('#videoImportBar');
  const meta = $('#videoImportProgressMeta');
  const run = $('#videoImportRun');
  if (!wrap || !bar || !meta) return;
  const total = Number(task.total || 0);
  const done = Number(task.done || 0);
  wrap.classList.remove('hidden');
  if (task.state === 'running') {
    const percent = total > 0 ? Math.round((done / total) * 100) : 6;
    bar.style.width = Math.max(2, Math.min(100, percent)) + '%';
    meta.textContent = '导入中 ' + done + ' / ' + total + (task.current ? ' · ' + task.current : '');
    if (run) run.disabled = true;
    return;
  }
  bar.style.width = '100%';
  const labels = { success: '导入完成', partial: '部分完成', failed: '导入失败' };
  meta.textContent = (labels[task.state] || task.state || '已结束') +
    '：导入 ' + Number(task.imported_count || 0) + ' 个，跳过 ' + Number(task.skipped_count || 0) + ' 个' +
    ((task.errors || []).length ? '，失败 ' + task.errors.length + ' 个' : '') +
    (task.elapsed ? ' · 用时 ' + task.elapsed + ' 秒' : '');
  if (run) run.disabled = true;
}

function renderVideoImportResult(task) {
  const preview = $('#videoImportPreview');
  if (!preview || !task) return;
  const imported = task.imported || [];
  const skipped = task.skipped || [];
  const errors = task.errors || [];
  if (!imported.length && !skipped.length && !errors.length) return;
  let html = '<div class="vim-list">';
  imported.forEach((row) => {
    html += '<div class="vim-row"><div class="vim-main"><div class="vim-head"><span class="vim-name">' +
      esc(row.target || row.filename || '') + '</span><span class="vim-badge matched">已导入</span></div>' +
      '<div class="vim-meta">来源 ' + esc(row.filename || '') +
      (row.id ? ' · 编号 ' + esc(row.id) : '') + '</div></div></div>';
  });
  skipped.forEach((row) => {
    html += '<div class="vim-row existing"><div class="vim-main"><div class="vim-head"><span class="vim-name">' +
      esc(row.filename || '') + '</span><span class="vim-badge existing">已跳过</span></div>' +
      '<div class="vim-meta">' + esc(row.reason || '') + (row.target ? ' · ' + esc(row.target) : '') +
      '</div></div></div>';
  });
  errors.forEach((text) => {
    html += '<div class="vim-row"><div class="vim-main"><div class="vim-meta" style="color:#ff9a9a">' +
      esc(text) + '</div></div></div>';
  });
  html += '</div>';
  preview.innerHTML = html;
}

/* ---------------------------------------------------------------- 下载 */

async function downloadAlbum(albumId) {
  closeModal();
  const input = $('#downloadIds');
  const ids = String(albumId || '').trim();
  if (!ids) return;
  input.value = ids;
  await startDownload();
}

async function startDownload() {
  const ids = $('#downloadIds').value.trim();
  if (!ids) {
    toast('请输入车号', 'err');
    return;
  }
  try {
    const result = await api('/api/download', { ids });
    $('#downloadIds').value = '';
    state.taskIdsSynced = '';
    if (result.queue) updateQueue(result.queue);
    const count = result.count || 1;
    let message;
    if (count > 1) {
      message = '已平均拆成 ' + count + ' 个任务（每个最多 5 个）';
    } else {
      message = result.position > 1 ? '已加入队列（第 ' + result.position + ' 位）' : '已开始下载';
    }
    // 不自动跳到下载页：留在当前页（搜索结果/库详情）继续点，进度到「下载」页看。
    const activeTab = document.querySelector('.tab.active');
    const onDownloadTab = !!(activeTab && activeTab.dataset.tab === 'download');
    toast(onDownloadTab ? message : message + '；进度见「下载」页', 'ok');
  } catch (e) {
    toast('加入队列失败：' + e.message, 'err');
  }
}

async function cancelDownload() {
  try {
    const result = await api('/api/cancel', {});
    if (result.task) updateTask(result.task);
    if (result.queue) updateQueue(result.queue);
    toast('已请求取消');
  } catch (e) {
    toast('取消失败：' + e.message, 'err');
  }
}

async function cancelQueued(id) {
  try {
    const result = await api('/api/download/cancel', { id });
    if (result.queue) updateQueue(result.queue);
    toast('已移出队列');
  } catch (e) {
    toast('取消失败：' + e.message, 'err');
  }
}

async function clearQueue() {
  try {
    const result = await api('/api/download/clear', {});
    updateQueue(result.queue);
    toast(result.removed ? '已清空 ' + result.removed + ' 个排队任务' : '队列本来就是空的');
  } catch (e) {
    toast('清空失败：' + e.message, 'err');
  }
}

async function refreshQueue() {
  try {
    const result = await api('/api/download/queue');
    updateQueue(result);
    if (result.running) updateTask(result.running);
  } catch (e) { /* 队列接口不可用时静默 */ }
}

/* ---------------------------------------------------------------- 一键修复 */

function repairScanText(scan) {
  if (!scan) return '按车号并查详情，把页数不够的本子排进修复队列';  if (scan.error) return '比对失败：' + scan.error;
  if (scan.running) {
    const parts = [];
    if (scan.phase === 'collect') {
      parts.push('正在读取本地库…');
    } else {
      parts.push('正在比对 ' + (scan.done || 0) + ' / ' + (scan.total || 0) + ' 本');
    }
    const needs = (scan.needs || []).length;
    if (needs) parts.push('已发现 ' + needs + ' 本缺页');
    if (scan.cancelled) parts.push('正在停止…');
    return parts.join(' · ');
  }
  if (!scan.total && !(scan.needs || []).length) {
    return '按车号并查详情，把页数不够的本子排进修复队列';
  }
  const bits = ['比对完成：' + (scan.total || 0) + ' 本，缺页 ' + (scan.needs || []).length + ' 本'];
  if (scan.failed) bits.push(scan.failed + ' 本上次下载失败，已优先补');
  if (scan.queued) bits.push('已排 ' + scan.queued + ' 个修复任务');
  return bits.join(' · ');
}

function renderRepairScan(scan) {
  const meta = $('#repairScanMeta');
  const button = $('#btnRepairScan');
  const stop = $('#btnRepairScanStop');
  if (!meta) return;
  const previous = state.repairScan;
  state.repairScan = scan || null;
  meta.textContent = repairScanText(scan);
  const running = !!(scan && scan.running);
  if (button) {
    button.disabled = running;
    button.textContent = running ? '比对中…' : '一键修复缺页';
  }
  if (stop) stop.hidden = !running;
  if (previous && previous.running && scan && !scan.running) {
    const needs = (scan.needs || []).length;
    if (scan.error) {
      toast('比对失败：' + scan.error, 'err');
    } else if (needs) {
      toast('比对完成：' + needs + ' 本缺页' +
        (scan.failed ? '（' + scan.failed + ' 本上次下载失败，已优先）' : '') +
        (scan.queued ? '，已排 ' + scan.queued + ' 个修复任务' : ''), 'ok');
      refreshQueue();
    } else {
      toast('比对完成：没有缺页的本子', 'ok');
    }
  }
}

function renderFailureHint(count) {
  const node = $('#repairFailureHint');
  state.downloadFailureCount = Math.max(0, Number(count) || 0);
  if (!node) return;
  node.hidden = !state.downloadFailureCount;
  node.textContent = state.downloadFailureCount
    ? '上次下载失败 ' + state.downloadFailureCount + ' 本，修复缺页时优先补'
    : '';
}

async function refreshDownloadFailures() {
  try {
    const result = await api('/api/download/failures');
    renderFailureHint(result.count || 0);
  } catch (e) { /* 老版本后端没有这个接口，静默 */ }
}

async function refreshRepairScan() {
  refreshDownloadFailures();
  try {
    const result = await api('/api/repair/scan');
    if (result.scan) renderRepairScan(result.scan);
  } catch (e) { /* 老版本后端没有这个接口，静默 */ }
}

async function startRepairScan() {
  try {
    const result = await api('/api/repair/scan', { auto_queue: true });
    renderRepairScan(result.scan);
    toast('开始比对本地库页数，找到缺页会自动排队修复');
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function stopRepairScan() {
  try {
    const result = await api('/api/repair/scan/cancel', {});
    renderRepairScan(result.scan);
    toast('已请求停止比对');
  } catch (e) {
    toast(e.message, 'err');
  }
}

function queueStateText(state) {
  return {
    queued: '排队中', running: '下载中…', success: '已完成', partial: '部分失败',
    failed: '失败', cancelled: '已取消',
  }[state] || state;
}

function updateQueue(payload) {
  const list = $('#queueList');
  const meta = $('#queueMeta');
  if (!list || !meta) return;
  const items = (payload && payload.items) || [];
  state.queue = items;
  const active = payload && payload.running;
  const parts = [];
  if (active) {
    parts.push(active.kind === 'repair'
      ? '正在修复 ' + (active.ids || []).length + ' 本'
      : '正在下载 ' + (active.ids || []).join(' '));
  }
  if (items.length) parts.push(items.length + ' 个排队任务');
  meta.textContent = parts.length
    ? parts.join(' · ') + '（按顺序执行，每批最多 5 个）'
    : '暂无排队任务。一次只跑一个任务，按加入顺序执行。';
  if (!items.length) {
    list.innerHTML = '<div class="queue-empty">队列是空的，可以在上面输入车号加入。</div>';
    return;
  }
  list.innerHTML = items.map((task) => {
    const ids = task.kind === 'repair'
      ? '修复 ' + (task.ids || []).length + ' 本'
      : (task.ids || []).join(' ');
    return '<div class="queue-item" data-qid="' + enc(task.id) + '">' +
      '<span class="queue-pos">' + (task.position || '') + '</span>' +
      '<span class="queue-ids">' + esc(ids) + '</span>' +
      '<span class="queue-state ' + esc(task.state) + '">' + esc(queueStateText(task.state)) + '</span>' +
      '<span class="queue-wait">等待 ' + esc(String(task.elapsed || 0)) + 's</span>' +
      '<button class="btn ghost mini" data-cancel-qid="' + enc(task.id) + '">移除</button>' +
      '</div>';
  }).join('');
}

function taskElapsedText(seconds) {
  const value = Number(seconds) || 0;
  if (value < 60) return value.toFixed(1).replace(/\.0$/, '') + 's';
  const mins = Math.floor(value / 60);
  const rest = Math.round(value % 60);
  return mins + 'm' + String(rest).padStart(2, '0') + 's';
}

function taskProgressText(task) {
  const failed = task.failed ? '（失败 ' + task.failed + ' 张）' : '';
  if ((task.chapters_total || 0) > 1) {
    return '第 ' + Math.min(task.chapters_done, task.chapters_total) + ' / ' + task.chapters_total +
      ' 章 · 图片 ' + task.done + ' / ' + (task.total || 0) + failed;
  }
  return task.done + ' / ' + task.total + failed;
}

function updateTask(task) {
  const card = $('#taskCard');
  const bar = $('#taskBar');
  if (!task) {
    $('#taskIds').textContent = '暂无任务';
    $('#taskMeta').textContent = '下载任务会在这里显示进度。';
    $('#taskCount').textContent = '0 / 0';
    $('#taskElapsed').textContent = '';
    bar.style.width = '0%';
    bar.classList.remove('indeterminate');
    card.className = 'card task-card';
    $('#btnCancel').disabled = true;
    return;
  }
  state.task = task;
  if (task.kind !== 'repair') {
    /* 只把「正在下载的车号」回写到输入框，但不能盖掉用户正在输入的内容：
       进度事件是按页推送的，任务跑起来后每个事件都回写会把新输入逐个字符抹掉。
       规则：输入框为空、或内容还是我们上次同步进去的，才回写。 */
    const input = $('#downloadIds');
    const idsText = (task.ids || []).join(' ');
    if (input && (!input.value.trim() || input.value === state.taskIdsSynced)) {
      input.value = idsText;
    }
    state.taskIdsSynced = idsText;
  }
  const label = task.kind === 'repair'
    ? '修复 ' + (task.ids || []).length + ' 本'
    : (task.ids || []).join(' ');
  $('#taskIds').textContent = label;
  const stateText = {
    running: task.kind === 'repair' ? '修复中…' : '下载中…',
    success: task.kind === 'repair' ? '修复完成' : '下载完成',
    partial: '部分失败',
    failed: task.kind === 'repair' ? '修复失败' : '下载失败',
    cancelled: '已取消',
  }[task.state] || task.state;
  let meta = stateText;
  if (task.state === 'queued') meta = '排队中…';
  if (task.error) meta += '　' + task.error;
  $('#taskMeta').textContent = meta;
  $('#taskCount').textContent = taskProgressText(task);
  $('#taskElapsed').textContent = task.state === 'queued'
    ? '等待 ' + taskElapsedText(task.elapsed)
    : taskElapsedText(task.elapsed);
  const percent = Math.max(0, Math.min(100, Number(task.percent) || 0));
  const known = (task.chapters_total || 0) > 0 || (task.total || 0) > 0;
  bar.classList.remove('indeterminate');
  bar.style.width = percent + '%';
  if (task.state === 'running' && !known) {
    bar.classList.add('indeterminate');
    bar.style.width = '35%';
  }
  card.className = 'card task-card state-' + task.state;
  $('#btnCancel').disabled = task.state !== 'running';
  if (state.lastTaskState === 'running' && task.state !== 'running') {
    const tips = {
      success: ['任务' + stateText, 'ok'],
      partial: ['任务部分失败' + (task.failed ? '：' + task.failed + ' 张图片失败' : ''), 'err'],
      failed: ['任务' + stateText, 'err'],
      cancelled: ['任务' + stateText, 'ok'],
    };
    const tip = tips[task.state] || ['任务' + stateText, 'err'];
    toast(tip[0], tip[1]);
    loadLibrary();
  }
  state.lastTaskState = task.state;
}

/* ---------------------------------------------------------------- 本地库 */

const LIBRARY_GATE_SECONDS = 5;

function updateLibraryGate() {
  const agree = $('#libraryAdultAgree');
  const button = $('#btnLibraryEnter');
  if (!agree || !button) return;
  const left = state.libraryGateLeft;
  button.disabled = !agree.checked || left > 0;
  button.textContent = left > 0 ? '请等待 ' + left + ' 秒…' : '确认并进入';
  const meta = $('#libraryGateMeta');
  if (meta) {
    meta.textContent = left > 0
      ? '倒计时结束后才能确认'
      : (agree.checked ? '确认后显示库内容' : '请先勾选年龄确认');
  }
}

function startLibraryGateCountdown() {
  if (state.libraryGateTimer) return;
  state.libraryGateLeft = LIBRARY_GATE_SECONDS;
  updateLibraryGate();
  state.libraryGateTimer = setInterval(() => {
    state.libraryGateLeft -= 1;
    if (state.libraryGateLeft <= 0) {
      state.libraryGateLeft = 0;
      clearInterval(state.libraryGateTimer);
      state.libraryGateTimer = null;
    }
    updateLibraryGate();
  }, 1000);
}

function showLibraryContent() {
  const gate = $('#libraryGate');
  const content = $('#libraryContent');
  if (gate) gate.hidden = true;
  if (content) content.hidden = false;
}

function enterLibrary() {
  if (state.adultConfirmed) {
    showLibraryContent();
    if (state.videoLibraryOpen) loadVideoLibrary();
    loadLibrary();
    return;
  }
  const gate = $('#libraryGate');
  const content = $('#libraryContent');
  if (gate) gate.hidden = false;
  if (content) content.hidden = true;
  if (!state.libraryGateStarted) {
    state.libraryGateStarted = true;
    startLibraryGateCountdown();
  }
  updateLibraryGate();
}

function confirmLibraryEntry() {
  if (state.libraryGateLeft > 0) return;
  const agree = $('#libraryAdultAgree');
  if (!agree || !agree.checked) {
    toast('请先勾选年龄确认', 'err');
    updateLibraryGate();
    return;
  }
  state.adultConfirmed = true;
  if (state.libraryGateTimer) {
    clearInterval(state.libraryGateTimer);
    state.libraryGateTimer = null;
  }
  showLibraryContent();
  loadLibrary();
}

async function loadLibrary() {
  if (!state.adultConfirmed) {
    const content = $('#libraryContent');
    if (content) content.hidden = true;
    return;
  }
  showLibraryContent();
  const requestSeq = ++state.libraryLoadSeq;
  try {
    const result = await api('/api/library');
    if (requestSeq !== state.libraryLoadSeq) return false;
    state.library = result.items || [];
    state.libraryBase = result.base_dir || '';
    state.libraryStats = result.stats || null;
    const available = new Set(state.library.map((item) => item.rel));
    state.selected.forEach((rel) => {
      if (!available.has(rel)) state.selected.delete(rel);
    });
    syncLibSortUI();
    renderLibrary(state.libraryBase);
    maybeAutoEnrich();
    return true;
  } catch (e) {
    if (requestSeq !== state.libraryLoadSeq) return false;
    state.library = [];
    state.libraryStats = null;
    state.selected.clear();
    $('#libraryGrid').innerHTML = '<div class="empty">读取失败：' + esc(e.message) + '</div>';
    updateLibrarySelection();
    return false;
  }
}

/* 词表里的 TAG 名 -> 分类，前端即时算 facets、给 chips 用，不用每次问后端。 */
function installTagBook(data) {
  const catalog = (data && data.catalog) || [];
  const categoryOf = {};
  catalog.forEach((group) => {
    (group.tags || []).forEach((name) => { categoryOf[name] = group.name; });
  });
  state.tagBook = {
    catalog,
    categories: (data && data.categories) || catalog.map((group) => group.name),
    popular: (data && data.popular) || [],
    extra: (data && data.extra) || [],
    categoryOf,
  };
  renderTagChips();
  renderTagOptions();
}

async function loadLibraryTags() {
  try {
    installTagBook(await api('/api/tags'));
  } catch (e) { /* 词表拉不到不影响本地库与搜索 */ }
}

function renderTagChips() {
  const box = $('#tagChips');
  if (!box) return;
  const popular = state.tagBook.popular.slice(0, 12);
  box.innerHTML = popular.map((name) =>
    '<button class="chip ghost" data-tag="' + esc(name) + '">' + esc(name) + '</button>').join('');
}

function renderTagOptions() {
  const list = $('#tagOptions');
  if (!list) return;
  const names = [];
  state.tagBook.catalog.forEach((group) => {
    (group.tags || []).forEach((name) => names.push(name));
  });
  state.tagBook.extra.slice(0, 120).forEach((name) => {
    if (!names.includes(name)) names.push(name);
  });
  list.innerHTML = names.slice(0, 500).map((name) =>
    '<option value="' + esc(name) + '"></option>').join('');
}

function syncTagDatalist() {
  const input = $('#q');
  const type = $('#searchType');
  if (!input || !type) return;
  if (type.value === 'tag') input.setAttribute('list', 'tagOptions');
  else input.removeAttribute('list');
}

function libKeywordOk(item, words) {
  if (!words.length) return true;
  const hay = [item.rel, item.title, item.album_title, item.author, item.id,
    (item.tags || []).join(' ')].filter(Boolean).join(' ').toLowerCase();
  return words.every((word) => hay.includes(word));
}

/* 关键词过滤后的集合：TAG 计数面板按它统计，避免筛完 TAG 后选项自己消失。 */
function libScoped() {
  const raw = String(state.libFilter.q || '').trim().toLowerCase();
  const words = raw ? raw.split(/\s+/).filter(Boolean) : [];
  if (!words.length) return state.library.slice();
  return state.library.filter((item) => libKeywordOk(item, words));
}

function libVisible() {
  const filter = state.libFilter;
  const wanted = filter.tags || [];
  let items = libScoped();
  if (wanted.length) {
    items = items.filter((item) => {
      const keys = item.tag_keys || [];
      return wanted.every((key) => keys.includes(key));
    });
  }
  const dir = filter.order === 'asc' ? 1 : -1;
  const primary = (item) => {
    if (filter.sort === 'id') return parseInt(item.id, 10) || 0;
    if (filter.sort === 'size') return Number(item.size) || 0;
    if (filter.sort === 'count') return Number(item.count) || 0;
    return Number(item.ts) || 0;
  };
  if (filter.sort === 'title') {
    items.sort((a, b) => String(a.title || '').localeCompare(String(b.title || ''), 'zh-Hans-CN') * dir);
    return items;
  }
  // 主键相同时按标题兜底，保证翻页/重排后顺序稳定
  items.sort((a, b) => String(a.title || '').localeCompare(String(b.title || ''), 'zh-Hans-CN'));
  items.sort((a, b) => (primary(a) - primary(b)) * dir);
  return items;
}

function libFacets(items) {
  const counts = new Map();
  items.forEach((item) => {
    (item.tags || []).forEach((name, index) => {
      const key = (item.tag_keys || [])[index] || name;
      const row = counts.get(key) || { key, name, count: 0 };
      row.count += 1;
      counts.set(key, row);
      state.tagNames[key] = row.name;
      state.tagKeys[row.name] = key;
    });
  });
  const byCategory = new Map();
  counts.forEach((row) => {
    const category = state.tagBook.categoryOf[row.name] || '其它';
    if (!byCategory.has(category)) byCategory.set(category, []);
    byCategory.get(category).push(row);
  });
  const order = state.tagBook.categories.concat(['其它']);
  const groups = [];
  order.forEach((category) => {
    const rows = byCategory.get(category);
    if (!rows || !rows.length) return;
    rows.sort((a, b) => (b.count - a.count) || a.name.localeCompare(b.name, 'zh-Hans-CN'));
    groups.push({ name: category, tags: rows });
  });
  return groups;
}

function libTagName(key) {
  return state.tagNames[key] || key;
}

function toggleLibTag(key) {
  if (!key) return;
  const tags = state.libFilter.tags.slice();
  const index = tags.indexOf(key);
  if (index >= 0) tags.splice(index, 1);
  else tags.push(key);
  state.libFilter.tags = tags;
  renderLibrary(state.libraryBase);
}

function renderTagPanel(groups) {
  const box = $('#libTagGroups');
  if (!box) return;
  const active = new Set(state.libFilter.tags);
  if (!groups.length) {
    box.innerHTML = '<div class="empty">还没有 TAG：点右侧「补 TAG」联网补全一次即可。</div>';
    return;
  }
  box.innerHTML = groups.map((group) =>
    '<div class="tag-group"><div class="tag-group-name">' + esc(group.name) + '</div>' +
      '<div class="tag-list">' +
        group.tags.map((row) =>
          '<button class="tag-chip' + (active.has(row.key) ? ' active' : '') +
            '" data-tag-key="' + esc(row.key) + '" data-tag-name="' + esc(row.name) + '">' +
            esc(row.name) + '<span class="tag-count">' + row.count + '</span></button>').join('') +
      '</div></div>').join('');
}

function defaultLibOrder(sort) {
  return sort === 'title' ? 'asc' : 'desc';
}

function setLibSort(sort) {
  state.libFilter.sort = ['time', 'id', 'title', 'size', 'count'].includes(sort) ? sort : 'time';
  state.libFilter.order = defaultLibOrder(state.libFilter.sort);
  syncLibSortUI();
  renderLibrary(state.libraryBase);
}

function toggleLibOrder() {
  state.libFilter.order = state.libFilter.order === 'asc' ? 'desc' : 'asc';
  syncLibSortUI();
  renderLibrary(state.libraryBase);
}

function syncLibSortUI() {
  const sort = $('#libSort');
  if (sort) sort.value = state.libFilter.sort;
  const order = $('#libOrder');
  if (order) order.textContent = state.libFilter.order === 'asc' ? '升序' : '降序';
  const tagsBtn = $('#btnLibTags');
  if (tagsBtn) tagsBtn.classList.toggle('active', state.libFilter.tagsOpen);
  const panel = $('#libTagPanel');
  if (panel) panel.hidden = !state.libFilter.tagsOpen;
}

function renderLibrary(baseDir) {
  const items = libVisible();
  const scoped = libScoped();
  const showCover = state.libraryCover !== false;
  const grid = $('#libraryGrid');
  if (!grid) return;
  grid.classList.toggle('rows', !showCover);
  const total = state.library.length;
  const videoTotal = state.library.filter((item) => item.kind === 'video').length;
  const albumTotal = total - videoTotal;
  const meta = $('#libraryMeta');
  if (meta) {
    const shownVideos = items.filter((item) => item.kind === 'video').length;
    const albumPart = items.length === total
      ? albumTotal + ' 个目录'
      : (items.length - shownVideos) + ' / ' + albumTotal + ' 个目录';
    const videoPart = videoTotal
      ? ' + ' + (items.length === total ? videoTotal : shownVideos + ' / ' + videoTotal) + ' 个视频'
      : '';
    meta.textContent = albumPart + videoPart + ' · ' + (baseDir || '');
  }
  renderTagPanel(libFacets(scoped));
  const activeNames = state.libFilter.tags.map(libTagName);
  const tagActive = $('#libTagActive');
  if (tagActive) {
    tagActive.textContent = activeNames.length ? '筛选中：' + activeNames.join(' + ') : '全部 TAG';
  }
  const clear = $('#libTagClear');
  if (clear) clear.hidden = !activeNames.length;
  const filterMeta = $('#libFilterMeta');
  if (filterMeta) {
    const stats = state.libraryStats || {};
    let text = activeNames.length ? 'TAG：' + activeNames.join(' + ') : '';
    if (state.enrichProgress) {
      text = '补 TAG ' + state.enrichProgress.done + ' / ' + state.enrichProgress.total +
        (state.enrichProgress.failed ? '（失败 ' + state.enrichProgress.failed + '）' : '');
    } else if (stats.untagged) {
      text = (text ? text + ' · ' : '') + '待补 TAG ' + stats.untagged + ' 个';
    } else if (stats.total) {
      text = (text ? text + ' · ' : '') + 'TAG 已齐全';
    }
    filterMeta.textContent = text;
  }
  if (!total) {
    grid.innerHTML = '<div class="empty">还没有下载内容，先去搜索或下载吧。</div>';
    updateLibrarySelection();
    return;
  }
  if (!items.length) {
    grid.innerHTML = '<div class="empty">没有匹配的条目：换个关键词，或点 TAG 面板右上角清除筛选。</div>';
    updateLibrarySelection();
    return;
  }
  grid.innerHTML = items.map((item, index) => {
    const isVideo = item.kind === 'video';
    const picked = !isVideo && state.selected.has(item.rel);
    const pick = isVideo ? '' : '<label class="pick" title="选择"><input type="checkbox" data-pick="' +
      esc(item.rel) + '"' + (picked ? ' checked' : '') + '></label>';
    const actions = isVideo
      ? '<button class="mini accent" data-act="play">播放</button>' +
        '<button class="mini" data-act="detail">详情</button>' +
        '<button class="mini" data-act="open">打开</button>'
      : '<button class="mini accent" data-act="read">阅读</button>' +
        '<button class="mini" data-act="detail">详情</button>' +
        '<button class="mini" data-act="open">打开</button>' +
        '<button class="mini" data-act="export">导出</button>';
    const sub = isVideo ? '视频 · ' + esc(item.size_human) : item.count + ' 张 · ' + esc(item.size_human);
    const badges = [];
    if (isVideo) badges.push('<span class="badge id">H1-' + esc(item.video_id || '视频') + '</span>');
    else if (item.id) badges.push('<span class="badge id">JM' + esc(item.id) + '</span>');
    if (item.missing) {
      badges.push('<span class="badge warn" title="按官网页数比对，本地少 ' + item.missing + ' 页">缺 ' +
        esc(item.missing) + ' 页</span>');
    }
    if (item.pub_date) badges.push('<span class="badge dim">' + esc(item.pub_date) + '</span>');
    (item.tags || []).slice(0, showCover ? 3 : 6).forEach((name) => {
      badges.push('<span class="badge tag" data-tag-name="' + esc(name) + '">' + esc(name) + '</span>');
    });
    const badgeHtml = badges.length ? '<div class="badges">' + badges.join('') + '</div>' : '';
    const title = item.title || item.rel;
    const kindAttr = isVideo ? ' data-kind="video"' : '';
    if (!showCover) {
      const subLine = (!isVideo && item.rel && item.rel !== title ? esc(item.rel) + ' · ' : '') + sub;
      return '<div class="album row' + (picked ? ' selected' : '') + '" data-rel="' + esc(item.rel) + '"' + kindAttr + '>' +
        pick +
        '<div class="idx">' + (index + 1) + '</div>' +
        '<div class="body"><div class="name">' + esc(title) + '</div>' +
        '<div class="sub">' + subLine + '</div>' +
        badgeHtml + '</div>' +
        '<div class="row-actions">' + actions + '</div></div>';
    }
    const cover = isVideo
      ? (item.thumbnail ? '<img loading="lazy" src="' + esc(hanimeThumbUrl(item.thumbnail)) + '" alt="">' : '')
      : (item.cover ? '<img loading="lazy" src="/api/thumb?path=' + enc(item.cover) + '&w=360" alt="">' : '');
    return '<div class="album' + (picked ? ' selected' : '') + '" data-rel="' + esc(item.rel) + '"' + kindAttr + '>' +
      pick +
      '<div class="cover">' + cover + '</div>' +
      '<div class="info"><div class="name">' + esc(title) + '</div>' +
      '<div class="sub">' + sub + '</div>' + badgeHtml + '</div>' +
      '<div class="hover">' + actions + '</div></div>';
  }).join('');
  updateLibrarySelection();
}

/* ---------------------------------------------------------------- 推荐 */

/* 推荐卡片沿用库卡片的 .album 结构，封面走 /api/cover 而不是本地缩略图。 */
function recommendCardHtml(item) {
  const id = String(item.id || '');
  const title = item.title || ('JM' + id);
  const badges = ['<span class="badge id">JM' + esc(id) + '</span>'];
  if (item.category) badges.push('<span class="badge dim">' + esc(item.category) + '</span>');
  (item.tags || []).slice(0, 3).forEach((tag) => {
    badges.push('<span class="badge tag">' + esc(tag) + '</span>');
  });
  const cover = coverFailedRecently(id)
    ? '<div class="cover"></div>'
    : '<div class="cover"><img loading="lazy" data-src="/api/cover?id=' +
      enc(id) + '&w=360" alt=""></div>';
  return '<div class="album rec" data-aid="' + esc(id) + '">' + cover +
    '<div class="info"><div class="name">' + esc(title) + '</div>' +
    '<div class="sub">' + esc(item.author || '未知作者') + '</div>' +
    '<div class="badges">' + badges.join('') + '</div>' +
    (item.reason ? '<div class="reason" title="推荐理由">' + esc(item.reason) + '</div>' : '') +
    '</div>' +
    '<div class="hover"><button class="mini" data-act="detail">详情</button>' +
    '<button class="mini accent" data-act="download">下载</button></div></div>';
}

function renderRecommendProfile(profile, data) {
  const box = $('#recProfile');
  if (!box) return;
  box.hidden = !state.recProfileOpen;
  if (box.hidden) return;
  const chips = [];
  (profile.tags || []).forEach((row) => chips.push(
    '<span class="rec-chip tag" title="本地库 ' + esc(row.count || 0) + ' 本">' +
    esc(row.name) + '</span>'));
  (profile.authors || []).forEach((row) => chips.push(
    '<span class="rec-chip author" title="本地库 ' + esc(row.count || 0) + ' 本">作者：' +
    esc(row.name) + '</span>'));
  (profile.works || []).forEach((row) => chips.push(
    '<span class="rec-chip work">系列：' + esc(row.name) + '</span>'));
  (profile.categories || []).forEach((row) => chips.push(
    '<span class="rec-chip cat">' + esc(row.name) + '</span>'));
  const head = '画像来自本地库 ' + (profile.tagged || 0) + ' 个有 TAG 的本子（已入库 ' +
    (profile.library_total || 0) + ' 个）';
  box.innerHTML = '<div class="rec-profile-head">' + esc(head) + '</div>' +
    (chips.length ? '<div class="rec-chips">' + chips.join('') + '</div>' : '') +
    (data && data.errors && data.errors.length
      ? '<div class="meta">部分来源失败：' + esc(data.errors.join('；')) + '</div>' : '');
}

function renderRecommend() {
  const data = state.recommend;
  const grid = $('#recGrid');
  const empty = $('#recEmpty');
  const meta = $('#recMeta');
  if (!data) {
    grid.innerHTML = '';
    empty.hidden = true;
    return;
  }
  const profile = data.profile || {};
  renderRecommendProfile(profile, data);
  if (data.need_tags) {
    grid.innerHTML = '';
    empty.hidden = false;
    empty.textContent = '本地库里还没有可用的 TAG/作者信息。先到「库」页点「补 TAG」，' +
      '或打开几个本子的详情，再来推荐。';
    meta.textContent = '已入库 ' + (profile.library_total || 0) + ' 个，可用画像 0 个';
    return;
  }
  const items = data.items || [];
  empty.hidden = items.length > 0;
  if (!items.length) {
    grid.innerHTML = '';
    empty.textContent = '这次没找到合适的新本子。过会儿点「换一批」，或先给库里补一些 TAG。';
    meta.textContent = '没有推荐结果';
    return;
  }
  const parts = ['已为你挑出 ' + items.length + ' 本'];
  if (profile.tags && profile.tags.length) parts.push('依据 ' + profile.tags.length + ' 个 TAG');
  if (profile.authors && profile.authors.length) parts.push(profile.authors.length + ' 位作者');
  if (data.cached) parts.push('缓存结果');
  if (data.offline) parts.push('离线兜底');
  meta.textContent = parts.join(' · ');
  grid.innerHTML = items.map(recommendCardHtml).join('');
  observeCovers('#recGrid');
}

async function loadRecommend(force) {
  // 首次加载可能等十几秒；这期间点「换一批」也要立刻换新请求，不能静默吞掉。
  if (state.recommendBusy && !force) return;
  state.recommendBusy = true;
  const refreshBtn = $('#btnRecRefresh');
  if (refreshBtn) refreshBtn.disabled = true;
  if (!state.recommend) $('#recMeta').textContent = '正在按本地库画像搜索…';
  else if (force) $('#recMeta').textContent = '正在换一批…';
  const seq = ++state.recommendSeq;
  try {
    const result = await api('/api/recommend' + (force ? '?refresh=1' : ''));
    if (seq !== state.recommendSeq) return;
    if (result && result.ok === false) throw new Error(result.error || '推荐失败');
    state.recommend = result;
    renderRecommend();
  } catch (e) {
    if (seq !== state.recommendSeq) return;
    if (!state.recommend) {
      $('#recGrid').innerHTML = '';
      const empty = $('#recEmpty');
      empty.hidden = false;
      empty.textContent = '推荐加载失败：' + e.message;
      $('#recMeta').textContent = '加载失败';
    } else {
      toast('推荐刷新失败：' + e.message, 'err');
    }
  } finally {
    if (seq === state.recommendSeq) {
      state.recommendBusy = false;
      if (refreshBtn) refreshBtn.disabled = false;
    }
  }
}

/* 第一次进库时如果一条 TAG 都没有，自动在后台补一次，省得用户面对空面板。 */
function maybeAutoEnrich() {
  if (state.autoEnriched) return;
  const stats = state.libraryStats;
  if (!stats || !stats.total || stats.tagged > 0) return;
  state.autoEnriched = true;
  enrichLibrary(0, true);
}

async function enrichLibrary(limit = 0, silent = false) {
  try {
    const result = await api('/api/library/enrich', { limit: limit || 0 });
    if (result.running) {
      state.enrichProgress = { done: 0, total: result.queued === 'all' ? 0 : result.queued, failed: 0 };
      renderLibrary(state.libraryBase);
    }
    if (!silent) toast(result.running ? '已开始后台补全 TAG' : '补全任务已在运行', 'ok');
  } catch (e) {
    toast('补全失败：' + e.message, 'err');
  }
}

function updateLibrarySelection() {
  const count = state.selected.size;
  $('#libSelected').textContent = '已选 ' + count;
  $('#btnLibRename').disabled = count !== 1;
  $('#btnLibDelete').disabled = count === 0;
  const menuDelete = $('#libMenuDeleteSelected');
  if (menuDelete) {
    menuDelete.textContent = count ? '删除选中（' + count + ' 个）' : '删除选中（未选中）';
    menuDelete.disabled = count === 0;
  }
  const repair = repairTargets();
  const repairBtn = $('#btnLibRepair');
  if (repairBtn) {
    repairBtn.disabled = repair.length === 0;
    repairBtn.textContent = repair.length ? '修复缺失页（' + repair.length + '）' : '修复缺失页';
  }
  $$('#libraryGrid .album').forEach((card) => {
    const picked = state.selected.has(card.dataset.rel);
    card.classList.toggle('selected', picked);
    const input = card.querySelector('[data-pick]');
    if (input) input.checked = picked;
  });
  const all = $('#libSelectAll');
  if (all) {
    const visible = libVisible().filter((item) => item.kind !== 'video');
    all.checked = visible.length > 0 && visible.every((item) => state.selected.has(item.rel));
  }
}

function selectedLibraryItems() {
  return state.library.filter((item) => state.selected.has(item.rel));
}

/* 只修「有车号、且按页数比对确实缺页」的目录；页数未知的也允许试一次。 */
function repairTargets() {
  return selectedLibraryItems().filter((item) =>
    item.id && !(item.expect && item.count >= item.expect));
}

async function repairSelected() {
  const targets = repairTargets();
  if (!targets.length) {
    toast('选中的目录没有车号，或页面都已齐全', 'err');
    return;
  }
  const rels = targets.map((item) => item.rel);
  try {
    const result = await api('/api/library/repair', { rels: rels });
    const count = result.count || 1;
    toast(count > 1
      ? '已加入修复队列：' + rels.length + ' 本平均拆成 ' + count + ' 个任务'
      : '已加入修复队列（第 ' + result.position + ' 位，' + rels.length + ' 本）', 'ok');
    updateQueue(result.queue);
    refreshQueue();
    switchTab('download');
  } catch (e) {
    toast(e.message, 'err');
  }
}

function promptModal(title, label, value, onSubmit) {
  state.promptBusy = false;
  const promptSeq = ++state.promptSeq;
  openModal('<h2>' + esc(title) + '</h2><div class="modal-sub">' + esc(label) + '</div>' +
    '<input class="modal-input" id="promptInput" value="' + esc(value) + '">' +
    '<div class="modal-actions"><button class="btn ghost" id="promptCancel">取消</button>' +
    '<button class="btn primary" id="promptOk">确定</button></div>');
  const input = $('#promptInput');
  input.focus();
  input.select();
  const submit = async () => {
    if (state.promptBusy) return;
    const name = input.value.trim();
    if (!name) { toast('名称不能为空', 'err'); return; }
    state.promptBusy = true;
    $('#promptOk').disabled = true;
    try {
      await onSubmit(name);
      if (state.promptSeq === promptSeq) closeModal();
    } catch (e) {
      if (state.promptSeq !== promptSeq) return;
      toast(e.message, 'err');
      state.promptBusy = false;
      $('#promptOk').disabled = false;
    }
  };
  $('#promptOk').addEventListener('click', submit);
  $('#promptCancel').addEventListener('click', closeModal);
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') submit();
  });
}

function confirmDelete(rels, onConfirm) {
  openModal('<h2>移入回收站</h2>' +
    '<div class="modal-sub">确定把以下 ' + rels.length + ' 个目录移入回收站？可从回收站恢复。</div>' +
    '<div class="pick-list">' + rels.map((rel) => esc(rel)).join('<br>') + '</div>' +
    '<div class="modal-actions"><button class="btn ghost" id="confirmCancel">取消</button>' +
    '<button class="btn danger" id="confirmOk">移入回收站</button></div>');
  $('#confirmCancel').addEventListener('click', closeModal);
  $('#confirmOk').addEventListener('click', async () => {
    $('#confirmOk').disabled = true;
    try {
      await onConfirm();
      closeModal();
    } catch (e) {
      toast(e.message, 'err');
      $('#confirmOk').disabled = false;
    }
  });
}

function renameSelected() {
  const rel = Array.from(state.selected)[0];
  if (!rel) return;
  const current = rel.split('\\').pop();
  promptModal('重命名', '新名称（仅改当前目录）', current, async (name) => {
    const result = await api('/api/library/rename', { rel, name });
    toast('已重命名：' + result.name, 'ok');
    state.selected.clear();
    await loadLibrary();
  });
}

function deleteSelected() {
  const rels = Array.from(state.selected);
  if (!rels.length) return;
  confirmDelete(rels, async () => {
    const result = await api('/api/library/delete', { rels });
    toast('已移入回收站：' + result.deleted.length + ' 个', 'ok');
    state.selected.clear();
    await loadLibrary();
  });
}

function closeLibDeleteMenu() {
  const menu = $('#libDeleteMenu');
  if (menu) menu.hidden = true;
  const more = $('#btnLibDeleteMore');
  if (more) more.setAttribute('aria-expanded', 'false');
}

function toggleLibDeleteMenu() {
  const menu = $('#libDeleteMenu');
  if (!menu) return;
  if (!menu.hidden) {
    closeLibDeleteMenu();
    return;
  }
  updateLibrarySelection();
  menu.hidden = false;
  const more = $('#btnLibDeleteMore');
  if (more) more.setAttribute('aria-expanded', 'true');
}

/* ---------------------------------------------------------------- 文件树修复并整理（离线） */
/* 合并原「修复文件树」「整理文件树」「删除重复车牌号本子」：先出计划，用户确认后才动文件。 */

function treeFixPlanText(stats) {
  stats = stats || {};
  const bits = [];
  if (stats.dup_groups) bits.push('重复车号 ' + stats.dup_groups + ' 组');
  if (stats.drop_files) bits.push('同本重复文件 ' + stats.drop_files + ' 个');
  if (stats.empty_dirs) bits.push('空目录 ' + stats.empty_dirs + ' 个');
  if (stats.rename) bits.push('目录改名 ' + stats.rename + ' 个');
  if (stats.renumber) bits.push('页号规范 ' + stats.renumber + ' 个目录 / ' + (stats.renumber_images || 0) + ' 张');
  return bits.length ? bits.join('、') : '没有需要整理的内容';
}

function treeFixList(rows, render) {
  const shown = rows.slice(0, 200).map(render).join('');
  if (rows.length > 200) return shown + '<div class="meta">…另有 ' + (rows.length - 200) + ' 条未显示</div>';
  return shown;
}

function treeMaintainPlanHtml(plan) {
  const stats = plan.stats || {};
  const groups = plan.duplicate_ids || [];
  const dupes = plan.content_dupes || [];
  const empties = plan.empty_dirs || [];
  const emptyCount = plan.empty_count || empties.length;
  const renames = plan.renames || [];
  const renumbers = plan.renumbers || [];
  const sections = [];

  if (groups.length) {
    sections.push('<div class="treefix-sec"><div class="treefix-sec-head">重复车号（保留一份，独有文件并过去，其余进隔离区）</div>' +
      treeFixList(groups, (group) => '<div class="dup-group"><div class="dup-head">' + esc(group.id) + '</div>' +
        '<div class="dup-keep">保留：' + esc(group.keep) + '（' + Number(group.keep_images || 0) + ' 张）</div>' +
        '<div class="dup-drop">合并：' + group.others.map((item) =>
          esc(item.rel) + '（' + Number(item.images || 0) + ' 张）').join('<br>') + '</div></div>') +
      '</div>');
  }
  if (dupes.length) {
    sections.push('<div class="treefix-sec"><div class="treefix-sec-head">同一本子里的重复文件（只留一份）</div>' +
      treeFixList(dupes, (item) => '<div class="dup-group"><div class="dup-head">' + esc(item.album) + '</div>' +
        '<div class="dup-keep">重复 ' + Number(item.drop_count || 0) + ' 个，共 ' + esc(item.size_human || '') + '</div>' +
        '<div class="dup-drop">' + (item.drops || []).slice(0, 6).map((drop) => esc(drop.rel)).join('<br>') +
        ((item.drops || []).length > 6 ? '<br>…' : '') + '</div></div>') +
      '</div>');
  }
  if (empties.length) {
    sections.push('<div class="treefix-sec"><div class="treefix-sec-head">空目录（共 ' + emptyCount + ' 个）</div>' +
      '<div class="treefix-empty">' + esc(empties.join('、')) +
      (emptyCount > empties.length ? '…' : '') + '</div></div>');
  }
  if (renames.length) {
    sections.push('<div class="treefix-sec"><div class="treefix-sec-head">目录改名（统一成「标题 [JM车号]」）</div>' +
      treeFixList(renames, (row) => '<div class="dup-group"><div class="dup-head">' + esc(row.rel) + '</div>' +
        '<div class="dup-keep">→ ' + esc(row.target) + '</div></div>') + '</div>');
  }
  if (renumbers.length) {
    sections.push('<div class="treefix-sec"><div class="treefix-sec-head">页号规范（保留章节与页码，只补零成 00001.ext）</div>' +
      treeFixList(renumbers, (row) => '<div class="dup-group"><div class="dup-head">' + esc(row.rel) +
        '（' + Number(row.count || 0) + ' 张）</div>' +
        '<div class="dup-keep">' + (row.renames || []).slice(0, 6).map((pair) =>
          esc(pair.from) + ' → ' + esc(pair.to)).join('<br>') +
        ((row.renames || []).length > 6 ? '<br>…' : '') + '</div></div>') + '</div>');
  }

  const hasWork = (stats.actions || 0) > 0;
  openModal('<h2>修复并整理文件树</h2>' +
    '<div class="modal-sub">离线修复并整理下载目录：合并重复车号（保留最完整的一份，独有图片并入、其余进隔离区）、' +
    '去掉同一本子里内容重复的文件、清掉空目录；目录名统一成「标题 [JM车号]」，页号规范成 00001.ext' +
    '（保留章节/分卷层级，缺页保留空洞不重排）。所有动作先记进 .hud-treefix 备份，附 restore.py 可还原；下载进行中不允许执行。</div>' +
    '<div class="treefix-stats"><span>重复车号 <b>' + (stats.dup_groups || 0) + '</b></span>' +
    '<span>重复文件 <b>' + (stats.drop_files || 0) + '</b> 个（' + esc(stats.drop_size_human || '0 B') + '）</span>' +
    '<span>空目录 <b>' + emptyCount + '</b></span>' +
    '<span>目录改名 <b>' + (stats.rename || 0) + '</b></span>' +
    '<span>页号规范 <b>' + (stats.renumber || 0) + '</b> 个目录 / ' + (stats.renumber_images || 0) + ' 张</span></div>' +
    '<div class="pick-list">' + (hasWork ? sections.join('') : '<div class="empty">文件树已经很规整，不需要整理</div>') + '</div>' +
    '<div class="modal-actions"><button class="btn ghost" id="treefixCancel">' + (hasWork ? '取消' : '关闭') + '</button>' +
    (hasWork ? '<button class="btn primary" id="treefixOk">执行修复并整理</button>' : '') + '</div>');

  $('#treefixCancel').addEventListener('click', closeModal);
  const ok = $('#treefixOk');
  if (ok) ok.addEventListener('click', runTreeMaintain);
}

async function openTreeMaintainModal() {
  const button = $('#btnTreeFix');
  if (button) { button.disabled = true; button.textContent = '扫描中…'; }
  try {
    const result = await api('/api/library/tree-maintain-scan');
    treeMaintainPlanHtml(result.plan || {});
  } catch (e) {
    toast('扫描文件树失败：' + e.message, 'err');
  } finally {
    if (button) { button.disabled = false; button.textContent = '修复并整理文件树…'; }
  }
}

async function runTreeMaintain() {
  const ok = $('#treefixOk');
  if (ok) { ok.disabled = true; ok.textContent = '整理中…'; }
  try {
    const result = await api('/api/library/tree-maintain', {});
    const stats = (result && result.stats) || {};
    const extra = result && result.backup
      ? '；备份在 ' + result.backup + '（restore.py 可还原）' : '';
    toast('文件树已修复并整理：' + treeFixPlanText(stats) + extra, 'ok');
    closeModal();
    state.selected.clear();
    await loadLibrary();
    if ($('#libraryMeta') && state.library.length) refreshRepairScan();
  } catch (e) {
    toast(e.message, 'err');
    if (ok) { ok.disabled = false; ok.textContent = '执行修复并整理'; }
  }
}

async function appendLibraryIds() {
  if (!window.confirm('扫描库中缺少车号的一级目录，并按本地导入记录/旧日志补上 [JM车号] 后缀？\n无法识别的目录不会改。')) return;
  const btn = $('#btnLibAppendIds');
  if (btn) btn.disabled = true;
  try {
    const response = await api('/api/library/append-ids', {});
    const result = (response && response.result) || response || {};
    const counts = result.counts || {};
    const renamed = counts.renamed || 0;
    const skipped = counts.skipped || 0;
    const unresolved = counts.unresolved || 0;
    toast('补车号完成：改名 ' + renamed + ' 个，跳过 ' + skipped +
      ' 个，未识别 ' + unresolved + ' 个', renamed ? 'ok' : 'info');
    if (unresolved) {
      const names = (result.unresolved || []).slice(0, 20);
      appendLog('未识别车号的目录（可手动重命名）：' + names.join('、') +
        (unresolved > names.length ? ' 等' : ''), 'warn');
    }
    if (renamed) await loadLibrary();
  } catch (e) {
    toast('补车号失败：' + e.message, 'err');
  } finally {
    if (btn) btn.disabled = false;
  }
}

function formatBytes(value) {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let size = Number(value || 0);
  let index = 0;
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024;
    index += 1;
  }
  return (index === 0 ? Math.round(size) : size.toFixed(1)) + ' ' + units[index];
}

function videoActive(job) { return job && ['queued', 'downloading', 'cancelling'].includes(job.status); }
function videoStatusText(status) {
  return ({ queued: '排队中…', downloading: '下载中…', cancelling: '正在取消…', completed: '下载完成', failed: '下载失败', cancelled: '已取消' })[status] || status || '状态未知';
}
function currentVideoJob() {
  return state.videoJobs.find((job) => ['downloading', 'cancelling'].includes(job.status))
    || state.videoJobs.find(videoActive) || state.videoJobs[0];
}
function renderVideoJobs(jobs) {
  state.videoJobs = Array.isArray(jobs) ? jobs : [];
  const job = currentVideoJob();
  const card = $('#videoTaskCard');
  const bar = $('#videoProgressBar');
  $('#btnVideoCancel').disabled = !job || !['queued', 'downloading'].includes(job.status);
  $('#videoTaskTitle').textContent = job ? (job.title || job.label || '视频任务') : '视频任务';
  $('#videoTaskStatus').textContent = job ? videoStatusText(job.status) : '暂无下载任务。';
  $('#videoTaskError').hidden = !job || !job.error;
  $('#videoTaskError').textContent = job && job.error ? job.error : '';
  $('#videoTaskOutput').hidden = !job || job.status !== 'completed';
  $('#videoTaskOutput').textContent = job && job.status === 'completed' ? '已保存：' + (job.filename || '视频文件') : '';
  const total = job && Number(job.total_bytes);
  const known = Number.isFinite(total) && total > 0;
  const pct = known ? Math.max(0, Math.min(100, Number(job.bytes_downloaded || 0) / total * 100)) : 0;
  $('#videoProgress').hidden = !job || !videoActive(job);
  bar.style.width = pct + '%';
  bar.classList.toggle('indeterminate', !!job && videoActive(job) && !known);
  $('#videoProgress').setAttribute('aria-valuenow', String(Math.round(pct)));
  $('#videoTaskBytes').textContent = job ? formatBytes(job.bytes_downloaded || 0) + (known ? ' / ' + formatBytes(total) : '') : '';
  $('#videoTaskPercent').textContent = known ? Math.round(pct) + '%' : (job && videoActive(job) ? '大小未知' : '');
  card.className = 'card task-card' + (job && ['completed','failed','cancelled'].includes(job.status) ? ' state-' + (job.status === 'completed' ? 'success' : job.status) : '');
}
async function refreshVideoJobs() {
  try { const data = await api('/api/video/jobs'); renderVideoJobs(data.jobs || []); }
  catch (e) { $('#videoTaskStatus').textContent = '读取任务失败：' + e.message; }
}
async function inspectVideo() {
  const url = $('#videoUrl').value.trim();
  if (!url) { $('#videoMessage').hidden = false; $('#videoMessage').textContent = '请先粘贴 hanime1.me 影片链接。'; return; }
  const button = $('#btnVideoResolve'); button.disabled = true;
  $('#videoMessage').hidden = false; $('#videoMessage').textContent = '正在解析链接…';
  $('#videoResult').hidden = true; state.video = null;
  const tagsBox = $('#videoTags');
  if (tagsBox) { tagsBox.hidden = true; tagsBox.innerHTML = ''; }
  const playButton = $('#btnVideoPlay');
  if (playButton) playButton.disabled = true;
  try {
    const data = await api('/api/video/inspect', { url });
    state.video = data.video;
    $('#videoTitle').textContent = state.video.title || '影片';
    const metaEl = $('#videoMeta');
    if (metaEl) {
      const v = state.video || {};
      const bits = [];
      if (v.duration) bits.push('时长 ' + v.duration);
      if (v.artist) bits.push('作者 ' + v.artist);
      if (v.views) bits.push('播放 ' + v.views);
      if (v.upload_date) bits.push('发布 ' + v.upload_date);
      if (Array.isArray(v.tags) && v.tags.length) bits.push('标签 ' + v.tags.slice(0, 8).join(' / '));
      metaEl.hidden = !bits.length;
      metaEl.textContent = bits.join(' · ');
    }
    const videoTags = $('#videoTags');
    if (videoTags) {
      const v = state.video || {};
      const chips = [];
      if (v.artist) {
        chips.push('<button class="tag-chip" type="button" data-hsearch-author="' + esc(v.artist) +
          '">作者：' + esc(v.artist) + '</button>');
      }
      (Array.isArray(v.tags) ? v.tags : []).forEach((tag) => {
        chips.push('<button class="tag-chip" type="button" data-hsearch-tag="' + esc(tag) + '">' +
          esc(tag) + '</button>');
      });
      videoTags.hidden = !chips.length;
      videoTags.innerHTML = chips.join('');
    }
    $('#videoQuality').innerHTML = (state.video.sources || []).map((s) => '<option value="' + esc(s.id) + '">' + esc(s.label || s.id) + '</option>').join('');
    $('#videoResult').hidden = !(state.video.sources || []).length;
    $('#btnVideoStart').disabled = !(state.video.sources || []).length;
    if (playButton) playButton.disabled = !(state.video.sources || []).length;
    $('#videoMessage').textContent = (state.video.sources || []).length ? '解析完成，请选择可用画质。格式与内容以来源实际提供为准。' : '没有可用画质。';
  } catch (e) { $('#videoMessage').textContent = '解析失败：' + e.message; $('#videoMessage').classList.add('warn'); }
  finally { button.disabled = false; }
}

/* 播放下载页里已解析出的视频（与搜索结果里的「播放」共用同一套短期令牌流）。 */
async function playCurrentVideo() {
  const video = state.video;
  if (!video) return;
  const sourceId = $('#videoQuality').value;
  if (!sourceId) { toast('没有可播放的画质', 'err'); return; }
  state.player = { url: video.url || $('#videoUrl').value.trim(), title: video.title || '视频',
    sources: video.sources || [], sourceId };
  try {
    const meta = await api('/api/video/play?url=' + enc(state.player.url) +
      '&source_id=' + enc(sourceId));
    openPlayer(meta.stream_url, state.player.title, meta);
  } catch (e) {
    toast('无法播放：' + e.message, 'err');
  }
}
async function startVideoDownload() {
  if (!state.video) return;
  const button = $('#btnVideoStart'); button.disabled = true;
  try {
    const data = await api('/api/video/download', { url: state.video.url || $('#videoUrl').value.trim(), source_id: $('#videoQuality').value });
    if (data.job) renderVideoJobs([data.job, ...state.videoJobs.filter((j) => j.id !== data.job.id)]);
    toast('视频已加入下载队列', 'ok');
  } catch (e) { $('#videoTaskError').hidden = false; $('#videoTaskError').textContent = '提交失败：' + e.message; }
  finally { button.disabled = false; }
}
async function cancelVideoDownload() {
  const job = currentVideoJob();
  if (!job || !['queued', 'downloading'].includes(job.status)) return;
  $('#btnVideoCancel').disabled = true;
  try { const data = await api('/api/video/cancel', { id: job.id }); if (data.job) renderVideoJobs([data.job, ...state.videoJobs.filter((j) => j.id !== data.job.id)]); }
  catch (e) { $('#videoTaskError').hidden = false; $('#videoTaskError').textContent = '取消失败：' + e.message; $('#btnVideoCancel').disabled = false; }
}

function openImportModal() {
  openModal(
    '<h2>导入文件夹</h2>' +
    '<div class="modal-sub">选单个车号文件夹（如 350234），也可以选任意上层目录；会递归扫描整棵目录树，把所有车号子文件夹识别为多个本子，联网取标题后复制到库并改名。</div>' +
    '<textarea id="importPaths" class="modal-textarea" placeholder="每行一个文件夹路径，也可以点“浏览…”"></textarea>' +
    '<label class="checkline" style="margin-top:10px"><input id="importSmart" type="checkbox" checked> 智能识别子目录（递归扫描整棵目录树，识别所有车号子文件夹）</label>' +
    '<div class="row-actions" style="margin-top:10px">' +
      '<button class="btn ghost" id="btnImportPick">浏览…</button>' +
      '<button class="btn ghost" id="btnImportScan">分析</button>' +
      '<span class="meta" id="importMeta" style="margin:0"></span>' +
    '</div>' +
    '<div class="progress hidden" id="importScanProgress" style="margin-top:8px"><div class="bar" id="importScanBar"></div></div>' +
    '<div class="meta" id="importScanMeta"></div>' +
    '<div id="importPreview"></div>' +
    '<div id="importExisting"></div>' +
    '<div class="progress hidden" id="importProgress"><div class="bar" id="importBar"></div></div>' +
    '<div class="modal-actions">' +
      '<button class="btn ghost" id="importCancel">取消</button>' +
      '<button class="btn primary" id="importRun" disabled>开始导入</button>' +
    '</div>'
  );
  $('#importCancel').addEventListener('click', closeModal);
  $('#btnImportPick').addEventListener('click', pickImportFolder);
  $('#btnImportScan').addEventListener('click', scanImports);
  $('#importRun').addEventListener('click', runImport);
  $('#importSmart').addEventListener('change', () => {
    state.importItems = [];
    $('#importPreview').innerHTML = '';
    $('#importExisting').innerHTML = '';
    $('#importExisting').classList.add('hidden');
    $('#importRun').disabled = true;
    if (importPaths().length) scanImports();
  });
  state.importItems = [];
}

async function pickImportFolder() {
  try {
    const result = await api('/api/library/import/pick', {});
    if (!result.path) return;
    const box = $('#importPaths');
    box.value = (box.value ? box.value.replace(/\s+$/, '') + '\n' : '') + result.path;
    await scanImports();
  } catch (e) {
    toast('选择文件夹失败：' + e.message, 'err');
  }
}

function importPaths() {
  return ($('#importPaths') ? $('#importPaths').value : '')
    .split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
}

function updateImportScanProgress(task) {
  const wrap = $('#importScanProgress');
  const bar = $('#importScanBar');
  const meta = $('#importScanMeta');
  if (!wrap || !bar || !meta) return;
  if (!task) {
    wrap.classList.add('hidden');
    meta.textContent = '';
    return;
  }
  const total = Number(task.total || 0);
  const done = Number(task.done || 0);
  let percent = total > 0 ? Math.round((done / total) * 100) : 8;
  if (task.state === 'done') percent = 100;
  percent = Math.max(0, Math.min(100, percent));
  wrap.classList.remove('hidden');
  bar.style.width = percent + '%';
  const truncate = task.truncated
    ? ' · 已忽略 ' + task.truncated + ' 个（超过上限）' : '';
  const aborted = task.aborted
    ? ' · ' + (task.abort_reason || '网络连续失败，已停止剩余查询') : '';
  if (task.state === 'error') {
    meta.textContent = '分析失败：' + (task.error || '未知错误');
    wrap.classList.add('hidden');
    return;
  }
  if (task.state === 'done') {
    meta.textContent = '分析完成：' + total + ' 个' + truncate + aborted;
    return;
  }
  if (task.phase === 'walk' || total <= 0) {
    meta.textContent = '正在扫描目录树…';
    return;
  }
  meta.textContent = '联网查询 ' + done + '/' + total +
    (task.current ? ' · ' + task.current : '') + truncate + aborted;
}

function renderImportExisting(items) {
  const box = $('#importExisting');
  if (!box) return 0;
  const existing = (items || []).filter((item) => item.ok && item.existing);
  if (!existing.length) {
    box.innerHTML = '';
    box.classList.add('hidden');
    return 0;
  }
  const rows = existing.slice(0, 8).map((item) =>
    '<div class="import-existing-row">' +
      '<span class="path">' + esc(item.source) + '</span>' +
      '<span class="warn-text">已入库：' + esc(item.existing_target || item.target || '') +
        (item.existing_reason ? '（' + esc(item.existing_reason) + '）' : '') + '</span>' +
    '</div>').join('');
  const more = existing.length > 8
    ? '<div class="meta">还有 ' + (existing.length - 8) + ' 个已入库本子未展开</div>' : '';
  box.innerHTML =
    '<div class="import-existing">' +
      '<div class="import-existing-title">发现 ' + existing.length + ' 个本子已经在本地库里</div>' +
      '<div class="meta">这些本子不会自动覆盖。请选择处理方式后再开始导入：</div>' +
      rows + more +
      '<label class="checkline"><input type="radio" name="importExistingChoice" value="skip" checked> 跳过已入库的本子（推荐）</label>' +
      '<label class="checkline"><input type="radio" name="importExistingChoice" value="copy"> 仍然导入（会复制一份，目标目录自动加序号）</label>' +
    '</div>';
  box.classList.remove('hidden');
  return existing.length;
}

async function scanImports() {
  if (state.importScanning) {
    toast('分析正在进行，请等待当前分析完成', 'err');
    return;
  }
  const paths = importPaths();
  if (!paths.length) { toast('请先选择或填写文件夹路径', 'err'); return; }
  state.importScanning = true;
  state.importItems = [];
  const scanBtn = $('#btnImportScan');
  const metaEl = $('#importMeta');
  const previewEl = $('#importPreview');
  const existingEl = $('#importExisting');
  const runBtn = $('#importRun');
  if (scanBtn) scanBtn.disabled = true;
  if (metaEl) metaEl.textContent = '联网查询中…';
  if (previewEl) previewEl.innerHTML = '';
  if (existingEl) {
    existingEl.innerHTML = '';
    existingEl.classList.add('hidden');
  }
  if (runBtn) runBtn.disabled = true;
  updateImportScanProgress({ state: 'running', phase: 'walk', done: 0, total: 0, current: '' });
  try {
    const result = await api('/api/library/import/scan', {
      paths,
      smart: $('#importSmart') ? $('#importSmart').checked : true,
    }, undefined, 1800000);
    const items = result.items || [];
    state.importItems = items;
    const okCount = items.filter((item) => item.ok).length;
    const existingCount = renderImportExisting(items);
    const truncated = Number(result.truncated || 0);
    const aborted = !!result.aborted;
    const abortText = aborted
      ? ' · ' + (result.abort_reason || '网络连续失败，已停止剩余查询') : '';
    if (metaEl) {
      metaEl.textContent = okCount + ' 个可导入 / ' + items.length + ' 个' +
        (existingCount ? ' · ' + existingCount + ' 个已入库' : '') +
        (truncated ? '（已达上限，忽略 ' + truncated + ' 个）' : '') + abortText;
    }
    if (previewEl) {
      previewEl.innerHTML = items.map((item) => {
        if (!item.ok) {
          return '<div class="import-row bad"><span class="path">' + esc(item.source) + '</span>' +
            '<span class="err">' + esc(item.error) + '</span></div>';
        }
        const warn = item.existing
          ? '<span class="warn-text">已入库：' + esc(item.existing_reason || '') + '</span>' : '';
        return '<div class="import-row' + (item.existing ? ' warn' : '') + '">' +
          '<span class="path">' + esc(item.source) + '</span>' +
          '<span class="target">→ ' + esc(item.target) + '</span>' +
          '<span class="path">' + esc(item.title) + ' · ' + esc(item.author || '') + ' · ' + item.pages + ' 页</span>' +
          warn + '</div>';
      }).join('');
    }
    updateImportScanProgress({ state: 'done', total: items.length, done: items.length,
      truncated: truncated, aborted: aborted, abort_reason: result.abort_reason || '' });
    if (aborted) {
      toast('网络连续失败，已停止剩余查询；已查询到的结果仍可导入', 'err');
    }
  } catch (e) {
    if (metaEl) metaEl.textContent = '分析失败';
    updateImportScanProgress({ state: 'error', error: e.message });
    toast('分析失败：' + e.message, 'err');
  } finally {
    state.importScanning = false;
    if (scanBtn) scanBtn.disabled = false;
    if (runBtn) runBtn.disabled = !state.importItems.some((item) => item.ok);
  }
}

async function runImport() {
  const paths = importPaths();
  if (!paths.length) return;
  const selected = document.querySelector('input[name="importExistingChoice"]:checked');
  const skipExisting = !selected || selected.value === 'skip';
  const candidates = (state.importItems || []).filter(
    (item) => item.ok && !(skipExisting && item.existing));
  if (!candidates.length) {
    toast(skipExisting ? '已入库的本子已全部跳过，没有可导入项' : '没有可导入项', 'err');
    return;
  }
  $('#importRun').disabled = true;
  $('#importMeta').textContent = '开始复制…';
  $('#importProgress').classList.remove('hidden');
  try {
    const result = await api('/api/library/import/run', {
      paths,
      items: state.importItems,
      smart: $('#importSmart') ? $('#importSmart').checked : true,
      skip_existing: skipExisting,
    });
    updateImportProgress(result.task);
  } catch (e) {
    toast('导入失败：' + e.message, 'err');
    $('#importRun').disabled = false;
    $('#importProgress').classList.add('hidden');
  }
}

function updateImportProgress(task) {
  if (!task || !$('#importBar')) return;
  $('#importProgress').classList.remove('hidden');
  const percent = task.total_files > 0
    ? Math.min(100, (task.done_files / task.total_files) * 100) : 0;
  $('#importBar').style.width = percent + '%';
  $('#importMeta').textContent = task.state === 'running'
    ? '复制中 ' + task.done_files + '/' + task.total_files + ' · ' +
      formatBytes(task.done_bytes) + ' / ' + formatBytes(task.total_bytes)
    : '导入' + ({ success: '完成', partial: '部分完成', failed: '失败' }[task.state] || task.state) +
      (task.skipped_existing ? ' · 已跳过 ' + task.skipped_existing + ' 个已入库本子' : '');
}

async function openReader(rel) {
  try {
    const result = await api('/api/chapters?rel=' + enc(rel));
    const chapters = result.chapters || [];
    if (!chapters.length) {
      toast('这个目录里没有图片', 'err');
      return;
    }
    if (chapters.length === 1) {
      await openChapter(chapters[0].rel, rel);
      return;
    }
    const rows = chapters.map((chapter) =>
      '<div class="chapter-item" data-chapter="' + esc(chapter.rel) + '">' +
        '<span>' + esc(chapter.title) + '</span><small>' + chapter.count + ' 张</small></div>').join('');
    openModal('<h2>' + esc(result.title) + '</h2><div class="modal-sub">共 ' + chapters.length + ' 章</div>' + rows);
    $('#modalContent').querySelectorAll('.chapter-item').forEach((row) => {
      row.addEventListener('click', () => {
        closeModal();
        openChapter(row.dataset.chapter, rel);
      });
    });
  } catch (e) {
    toast('打开失败：' + e.message, 'err');
  }
}

async function openChapter(rel, albumRel) {
  try {
    const result = await api('/api/pages?rel=' + enc(rel));
    state.reader = {
      rel,
      album: albumRel || rel,
      pages: result.pages || [],
      mode: state.reader.mode || 'scroll',
    };
    $('#readerTitle').textContent = result.title + ' · ' + state.reader.pages.length + ' 页';
    $('#reader').classList.remove('hidden');
    renderReader();
    $('#btnReaderMode').textContent = state.reader.mode === 'scroll' ? '双页' : '滚动';
  } catch (e) {
    toast('读取章节失败：' + e.message, 'err');
  }
}

function renderReader() {
  const body = $('#readerBody');
  const reader = $('#reader');
  const pages = state.reader.pages;
  reader.classList.toggle('scroll', state.reader.mode === 'scroll');
  reader.classList.toggle('double', state.reader.mode === 'double');
  if (state.reader.mode === 'scroll') {
    body.innerHTML = pages.map((page) =>
      '<img loading="lazy" src="' + esc(page.url) + '" data-name="' + esc(page.name) + '">').join('');
  } else {
    const rows = [];
    let index = 0;
    while (index < pages.length) {
      const page = pages[index];
      const next = pages[index + 1];
      if (isWidePage(page)) {
        rows.push('<div class="page-row wide">' + pageImg(page) + '</div>');
        index += 1;
      } else if (next && !isWidePage(next)) {
        rows.push('<div class="page-row">' + pageImg(page) + pageImg(next) + '</div>');
        index += 2;
      } else {
        rows.push('<div class="page-row">' + pageImg(page) + '</div>');
        index += 1;
      }
    }
    body.innerHTML = rows.join('');
  }
  const key = 'jmhud:scroll:' + state.reader.rel;
  const saved = parseFloat(localStorage.getItem(key) || '0');
  requestAnimationFrame(() => {
    body.scrollTop = saved * Math.max(0, body.scrollHeight - body.clientHeight);
  });
  body.onscroll = () => {
    const max = Math.max(1, body.scrollHeight - body.clientHeight);
    localStorage.setItem(key, String(body.scrollTop / max));
  };
}

function pageImg(page) {
  return '<img loading="lazy" src="' + esc(page.url) + '" data-name="' + esc(page.name) + '">';
}

function isWidePage(page) {
  return page.w && page.h && page.w / page.h > 1.05;
}

function closeReader() {
  $('#reader').classList.add('hidden');
  $('#readerBody').innerHTML = '';
}

function toggleReaderMode() {
  state.reader.mode = state.reader.mode === 'scroll' ? 'double' : 'scroll';
  $('#btnReaderMode').textContent = state.reader.mode === 'scroll' ? '双页' : '滚动';
  renderReader();
}

/* ---------------------------------------------------------------- 导出 */

function showExport(rel) {
  openModal(
    '<h2>导出</h2><div class="modal-sub">' + esc(rel) + '</div>' +
    '<div class="modal-actions" style="justify-content:flex-start;flex-wrap:wrap">' +
      '<button class="btn primary" data-export="pdf">PDF</button>' +
      '<button class="btn ghost" data-export="zip">ZIP</button>' +
      '<button class="btn ghost" data-export="long">长图</button>' +
    '</div>'
  );
  $('#modalContent').querySelectorAll('[data-export]').forEach((button) => {
    button.addEventListener('click', () => runExport(rel, button.dataset.export));
  });
}

async function runExport(rel, kind) {
  closeModal();
  toast('正在导出 ' + kind.toUpperCase() + '…');
  try {
    const result = await api('/api/postprocess', { rel, kind });
    toast('已导出：' + result.path, 'ok');
    appendLog('导出完成：' + result.path, 'info');
  } catch (e) {
    toast('导出失败：' + e.message, 'err');
  }
}

/* ---------------------------------------------------------------- 代理 */

function fmtProxyValue(value, empty) {
  if (!value) return empty;
  if (typeof value === 'string') return value || empty;
  if (typeof value === 'object') {
    const values = [...new Set(Object.values(value).filter(Boolean).map(String))];
    return values.length ? values.join(' / ') : empty;
  }
  return String(value);
}

function fmtConfiguredProxy(value) {
  const text = typeof value === 'string' ? value.trim() : '';
  if (text.toLowerCase() === 'system') return '跟随系统（system）';
  if (text.toLowerCase() === 'auto') return '自动（auto，等同跟随系统）';
  return fmtProxyValue(value, '未设置（直连）');
}

async function refreshProxyStatus() {
  try {
    const result = await api('/api/proxy/status');
    state.proxy = result;
    $('#proxyConfigured').textContent = fmtConfiguredProxy(result.configured);
    $('#proxySystem').textContent = Object.keys(result.system || {}).length
      ? fmtProxyValue(result.system, '未开启') : '未开启';
  } catch (e) { /* ignore */ }
}

function renderProxyResults(items, error) {
  const box = $('#proxyResults');
  if (error) {
    box.innerHTML = '<div class="empty">扫描失败：' + esc(error) + '</div>';
    return;
  }
  if (!items || !items.length) {
    box.innerHTML = '<div class="empty">没有发现代理。先启动 Clash / v2rayN，或手动填地址。</div>';
    return;
  }
  box.innerHTML = items.map((item) =>
    '<div class="proxy-row ' + (item.ok ? 'ok' : 'bad') + '">' +
      '<div class="addr">' + esc(item.addr) + '</div>' +
      '<div class="src">' + esc(item.source) + '</div>' +
      '<div class="state">' + esc(item.message) + '</div>' +
      (item.ok ? '<button class="mini accent" data-proxy="' + esc(item.use) + '">使用</button>' : '') +
    '</div>').join('');
}

async function proxyScan() {
  $('#proxyResults').innerHTML = '<div class="empty">扫描并实测中…（未启动代理时没有结果）</div>';
  try {
    await api('/api/proxy/scan', {});
  } catch (e) {
    toast('扫描失败：' + e.message, 'err');
  }
}

async function proxyApply(value) {
  const target = String(value || $('#proxyInput').value || '').trim();
  if (!target) {
    toast('请输入代理地址', 'err');
    return;
  }
  toast('正在实测 ' + target + '…');
  try {
    await api('/api/proxy/apply', { value: target });
  } catch (e) {
    toast('应用失败：' + e.message, 'err');
  }
}

async function proxyTest() {
  toast('正在实测网络…');
  try {
    await api('/api/proxy/test', {});
  } catch (e) {
    toast('实测失败：' + e.message, 'err');
  }
}

/* ---------------------------------------------------------------- VPN */

function fmtUptime(seconds) {
  const value = Math.max(0, Number(seconds) || 0);
  if (value < 60) return value + ' 秒';
  if (value < 3600) return Math.floor(value / 60) + ' 分钟';
  return Math.floor(value / 3600) + ' 小时 ' + Math.floor((value % 3600) / 60) + ' 分';
}

function vpnSetBusy(busy) {
  ['btnVpnInstall', 'btnVpnStart', 'btnVpnStop'].forEach((id) => {
    const button = $('#' + id);
    if (!button) return;
    button.disabled = !!busy;
  });
}

function renderVpn(v) {
  state.vpn = v;
  const sub = v.subscription || {};
  const sys = v.system_proxy || {};
  const support = v.tun_support || {};
  $('#vpnState').textContent = v.running
    ? '运行中 · ' + fmtUptime(v.uptime)
    : (v.busy ? '处理中：' + v.busy : '已停止');
  $('#vpnVersion').textContent = v.installed ? (v.version || '已安装') : '未安装';
  $('#vpnPort').textContent = v.running ? '127.0.0.1:' + v.port : '127.0.0.1:' + v.port + '（未监听）';
  $('#vpnSysProxy').textContent = sys.ours
    ? '已指向 VPN：' + (sys.server || '')
    : (sys.enabled ? '其他代理：' + (sys.server || '已启用') : '未开启');
  $('#vpnTun').textContent = v.tun
    ? '已启用'
    : ('关闭' + (support.ready ? '' : '（缺 wintun / 管理员）'));

  if (!$('#vpnSubUrl').matches(':focus') && sub.url) $('#vpnSubUrl').value = sub.url;
  $('#vpnTunToggle').checked = !!v.tun;
  $('#vpnSysToggle').checked = v.running ? !!sys.ours : !!v.system_proxy_setting;
  $('#vpnTunToggle').disabled = !!v.busy || !!v.running;
  $('#vpnSysToggle').disabled = !!v.busy;
  $('#vpnMode').value = v.mode || 'rule';

  const wintunRow = $('#vpnWintunRow');
  const needWintun = !!(support.can_install && !support.dll);
  if (wintunRow) wintunRow.hidden = !needWintun;
  const wintunButton = $('#btnVpnWintun');
  if (wintunButton && !state.vpnWintunBusy) {
    wintunButton.disabled = false;
    wintunButton.textContent = '下载 wintun.dll';
  }

  renderVpnSubscriptionExtra(sub);

  const autoHours = Number(sub.auto_update_hours);
  $('#vpnSubAuto').value = String([0, 12, 24, 72].includes(autoHours) ? autoHours : 0);
  $('#vpnSubAuto').disabled = !!v.busy || state.vpnAutoBusy;
  $('#btnVpnAutoSave').disabled = !!v.busy || state.vpnAutoBusy;
  $('#btnVpnPaste').disabled = !!v.busy || state.vpnPasteBusy;
  $('#btnVpnPasteSave').disabled = !!v.busy || state.vpnPasteBusy;
  if (!state.vpnAutostartBusy) $('#vpnAutostart').checked = !!v.autostart;

  const pct = v.progress ? Number(v.progress.percent) || 0 : 0;
  $('#vpnBar').style.width = Math.max(0, Math.min(100, pct)) + '%';
  let hint = '';
  if (!v.installed) hint = '尚未安装 mihomo 内核。点“安装 / 更新内核”会从 gh-proxy 等镜像下载。';
  else if (v.running) hint = '内核运行在 127.0.0.1:' + v.port + '，控制台 127.0.0.1:' + v.controller_port + '。';
  else if (sub.set) {
    hint = '订阅已就绪：' + (sub.name || 'subscription') + '（' + (sub.proxies || 0) + ' 个节点';
    if (sub.providers) hint += ' / ' + sub.providers + ' 个 provider';
    hint += '）。';
  }
  else hint = '先安装内核，再填写订阅地址；默认开启系统代理，TUN 需要管理员和 wintun.dll。';
  if (v.busy && v.progress && v.progress.message) hint = v.progress.message;
  else if (v.last_error) hint += ' 最近错误：' + v.last_error;
  if (state.vpnDiagBusy) hint = '正在诊断…';
  $('#vpnHint').textContent = hint;

  vpnSetBusy(!!v.busy);
  $('#btnVpnMode').disabled = !v.running || !!v.busy;
  $('#vpnMode').disabled = !v.running || !!v.busy;
  $('#btnVpnRefreshNodes').disabled = !v.running || !!v.busy;
  $('#btnVpnDelays').disabled = !v.running || !!v.busy;
  $('#btnVpnDiagnose').disabled = !!v.busy || state.vpnDiagBusy;
  $('#btnVpnUseJm').disabled = !v.running || !!v.busy;
  $('#btnVpnResetJm').disabled = !v.running || !!v.busy;
  if (!v.installed || v.running) {
    $('#btnVpnStart').disabled = true;
  }
  if (!v.running) {
    $('#vpnNodesMeta').textContent = '启动后显示策略组和节点';
  } else if (!state.vpnGroups.length) {
    $('#vpnNodesMeta').textContent = '正在读取策略组…';
  }
}

function vpnDelayOf(group, node) {
  const value = group.delays ? Number(group.delays[node]) : NaN;
  return Number.isFinite(value) && value > 0 ? value : Infinity;
}

function vpnSortNodes(group, sort) {
  const nodes = (group.all || []).slice();
  if (sort === 'none') return nodes;
  if (sort === 'name') {
    return nodes.sort((a, b) => String(a).localeCompare(String(b), 'zh-CN'));
  }
  return nodes.sort((a, b) => {
    const delayA = vpnDelayOf(group, a);
    const delayB = vpnDelayOf(group, b);
    if (delayA === delayB) return String(a).localeCompare(String(b), 'zh-CN');
    return delayA - delayB;
  });
}

function renderVpnGroups(result) {
  if (result) {
    state.vpnGroups = result.groups || [];
    if (result.mode) state.vpnNodeMode = result.mode;
  }
  const box = $('#vpnGroups');
  const meta = $('#vpnNodesMeta');
  const groups = state.vpnGroups || [];
  const searchInput = $('#vpnNodeSearch');
  const sortInput = $('#vpnNodeSort');
  const query = String((searchInput ? searchInput.value : state.vpnNodeSearch) || '').trim().toLowerCase();
  const sort = String((sortInput && sortInput.value) || state.vpnNodeSort || 'delay');
  state.vpnNodeSearch = query;
  state.vpnNodeSort = sort;
  if (!groups.length) {
    box.innerHTML = '<div class="empty">没有策略组。检查订阅是否包含 proxy-groups。</div>';
    meta.textContent = state.vpnNodeMode
      ? '0 个策略组 · 模式 ' + state.vpnNodeMode
      : '启动后显示策略组和节点';
    return;
  }
  let matched = 0;
  const html = groups.map((group) => {
    const nodes = vpnSortNodes(group, sort).filter((node) => !query || String(node).toLowerCase().includes(query));
    if (!nodes.length) return '';
    matched += nodes.length;
    const items = nodes.map((node) => {
      const delay = group.delays && group.delays[node];
      const selected = group.now === node;
      return '<button class="vpn-node' + (selected ? ' sel' : '') + '"' +
        ' data-vpn-group="' + esc(group.name) + '" data-vpn-node="' + esc(node) + '">' +
        '<span class="vpn-node-name">' + esc(node) + '</span>' +
        (selected ? '<span class="badge">当前</span>' : '') +
        '<span class="vpn-node-delay">' + (delay ? delay + ' ms' : '—') + '</span>' +
      '</button>';
    }).join('');
    return '<div class="vpn-group">' +
      '<div class="vpn-group-head"><b>' + esc(group.name) + '</b>' +
        '<span>' + esc(group.type) + ' · 当前 ' + esc(group.now || '—') + '</span></div>' +
      '<div class="vpn-nodes">' + items + '</div>' +
    '</div>';
  }).join('');
  box.innerHTML = html || '<div class="empty">没有匹配的节点。</div>';
  meta.textContent = groups.length + ' 个策略组 · 模式 ' + (state.vpnNodeMode || 'rule') +
    (query ? ' · 匹配 ' + matched + ' 个节点' : '');
}

async function refreshVpn(loadNodes) {
  try {
    const vpn = await api('/api/vpn/status');
    renderVpn(vpn);
    if (loadNodes && vpn.running) await loadVpnNodes();
  } catch (e) {
    $('#vpnState').textContent = '无法读取状态';
    $('#vpnHint').textContent = e.message;
  }
}

async function loadVpnNodes() {
  try {
    const result = await api('/api/vpn/nodes');
    renderVpnGroups(result);
  } catch (e) {
    $('#vpnGroups').innerHTML = '<div class="empty">读取节点失败：' + esc(e.message) + '</div>';
    $('#vpnNodesMeta').textContent = '读取失败';
  }
}

async function vpnInstall() {
  vpnSetBusy(true);
  $('#vpnBar').style.width = '2%';
  try {
    await api('/api/vpn/install', {});
    toast('开始安装 mihomo 内核…');
  } catch (e) {
    vpnSetBusy(false);
    toast('安装失败：' + e.message, 'err');
  }
}

async function vpnStart() {
  vpnSetBusy(true);
  try {
    const result = await api('/api/vpn/start', {
      tun: $('#vpnTunToggle').checked,
      system_proxy: $('#vpnSysToggle').checked,
    });
    if (result.status) renderVpn(result.status);
    toast('mihomo 已启动', 'ok');
    loadVpnNodes();
    refreshStatus();
  } catch (e) {
    vpnSetBusy(false);
    toast('启动失败：' + e.message, 'err');
    refreshVpn(false);
  }
}

async function vpnStop() {
  vpnSetBusy(true);
  try {
    const result = await api('/api/vpn/stop', {});
    if (result.status) renderVpn(result.status);
    toast('mihomo 已停止', 'ok');
    $('#vpnGroups').innerHTML = '';
    refreshStatus();
  } catch (e) {
    vpnSetBusy(false);
    toast('停止失败：' + e.message, 'err');
  }
}

async function vpnSaveSubscription() {
  const source = $('#vpnSubUrl').value.trim();
  if (!source) {
    toast('请输入订阅地址', 'err');
    return;
  }
  try {
    await api('/api/vpn/sub', { source });
    toast('正在拉取订阅…');
  } catch (e) {
    toast('订阅失败：' + e.message, 'err');
  }
}

async function vpnSetMode() {
  try {
    await api('/api/vpn/mode', { mode: $('#vpnMode').value });
    toast('模式已切换', 'ok');
    loadVpnNodes();
  } catch (e) {
    toast('切换模式失败：' + e.message, 'err');
  }
}

async function vpnDelays() {
  toast('正在测速…');
  try {
    await api('/api/vpn/delays', {});
  } catch (e) {
    toast('测速失败：' + e.message, 'err');
  }
}

async function vpnSelectNode(group, node) {
  try {
    await api('/api/vpn/select', { group, node });
    toast('已切换：' + node, 'ok');
    loadVpnNodes();
  } catch (e) {
    toast('切换失败：' + e.message, 'err');
  }
}

async function vpnApplyJmcomic(action) {
  try {
    const result = await api('/api/vpn/jmcomic', { action });
    toast(action === 'off' ? 'JMComic 已恢复跟随系统' : 'JMComic 已指向 VPN 端口 ' + result.value, 'ok');
    refreshStatus();
    refreshProxyStatus();
  } catch (e) {
    toast('设置失败：' + e.message, 'err');
  }
}

/* 网络模式三档开关：直连 / 系统代理 / VPN 接管 */
let netModeBusy = false;

function netModeWarn(net) {
  const desired = net.desired || '';
  if (desired === 'direct' && net.vpn_tun) {
    return '已选「直连」：JMComic 自身请求不经过任何代理，但 VPN 的 TUN 模式开着，系统层流量仍会被内核接管。';
  }
  if (desired && net.mode && desired !== net.mode) {
    if (desired === 'vpn' && !net.vpn_running) {
      return '已选「VPN 接管」，但内核没有在运行，点一下该档重试。';
    }
    return '开关档位与 option.yml 实际配置不一致（可能被手动修改过）。';
  }
  return '';
}

function renderNetMode(desired, warnReason) {
  const buttons = document.querySelectorAll('#netModeSwitch .net-mode-btn');
  buttons.forEach((btn) => {
    const active = btn.dataset.mode === desired;
    btn.classList.toggle('active', active);
    btn.classList.toggle('warn', active && !!warnReason);
  });
  const hint = $('#netModeHint');
  if (hint) hint.textContent = warnReason || '切换后立即写入 option.yml 并重建连接，不需要重启 HUD。';
}

async function setNetworkMode(mode) {
  if (netModeBusy) return;
  netModeBusy = true;
  const buttons = document.querySelectorAll('#netModeSwitch .net-mode-btn');
  buttons.forEach((btn) => { btn.disabled = true; });
  const names = { direct: '直连', system: '系统代理', vpn: 'VPN 接管' };
  try {
    const result = await api('/api/network/mode', { mode });
    renderNetMode(result.mode || mode, '');
    toast('网络模式已切换：' + (names[result.mode] || result.mode), 'ok');
  } catch (e) {
    toast('切换失败：' + e.message, 'err');
  } finally {
    netModeBusy = false;
    buttons.forEach((btn) => { btn.disabled = false; });
    refreshStatus();
    refreshProxyStatus();
    refreshVpn(true);
  }
}

function vpnFmtBytes(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value < 0) return '—';
  if (value < 1024) return value + ' B';
  if (value < 1024 * 1024) return (value / 1024).toFixed(1) + ' KB';
  return (value / (1024 * 1024)).toFixed(1) + ' MB';
}

function vpnFmtTime(value) {
  if (value == null || value === '') return '—';
  let date;
  if (typeof value === 'number') date = new Date(value < 1e12 ? value * 1000 : value);
  else date = new Date(String(value).replace(' ', 'T'));
  if (Number.isNaN(date.getTime())) return String(value);
  const pad = (n) => String(n).padStart(2, '0');
  return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate()) +
    ' ' + pad(date.getHours()) + ':' + pad(date.getMinutes());
}

function vpnFmtAge(hours) {
  const value = Math.max(0, Number(hours) || 0);
  if (value < 48) return Math.round(value) + ' 小时';
  return Math.round(value / 24) + ' 天';
}

function renderVpnSubscriptionExtra(sub) {
  const badges = $('#vpnSubBadges');
  if (badges) {
    if (sub.stale) {
      const age = Number(sub.age_hours);
      badges.innerHTML = '<span class="badge warn">' +
        (Number.isFinite(age) && age >= 0 ? '订阅已 ' + vpnFmtAge(age) + ' 未更新' : '订阅长时间未更新') +
      '</span>';
    } else {
      badges.innerHTML = '';
    }
  }
  if (Array.isArray(sub.backups)) renderVpnBackups(sub.backups);
  else renderVpnBackups(null);
}

function renderVpnBackups(list) {
  if (Array.isArray(list)) state.vpnBackups = list;
  const items = state.vpnBackups || [];
  const meta = $('#vpnBackupMeta');
  if (meta) {
    if (state.vpnBackupMax) meta.textContent = '保留最近 ' + state.vpnBackupMax + ' 份';
    else if (items.length) meta.textContent = '共 ' + items.length + ' 份';
    else meta.textContent = '';
  }
  const box = $('#vpnBackupList');
  if (!box) return;
  if (!items.length) {
    box.innerHTML = '<div class="empty vpn-backup-empty">暂无备份，更新订阅时会自动保留上一份。</div>';
    return;
  }
  box.innerHTML = items.map((item, index) => {
    const name = String(item.name || '');
    const label = '备份 ' + (index + 1) + ' · ' + vpnFmtTime(item.updated_at) + ' · ' + vpnFmtBytes(item.bytes);
    return '<div class="vpn-backup-row">' +
      '<span class="vpn-backup-name" title="' + esc(name) + '">' + esc(label) + '</span>' +
      '<button class="btn ghost mini" data-vpn-restore="' + esc(name) + '"' +
        (state.vpnRestoreBusy ? ' disabled' : '') + '>回滚</button>' +
    '</div>';
  }).join('');
}

async function loadVpnBackups(force) {
  if (state.vpnBackupsLoading) return;
  if (!force && state.vpnBackupsLoaded) return;
  state.vpnBackupsLoading = true;
  try {
    const result = await api('/api/vpn/backup');
    state.vpnBackupsLoaded = true;
    state.vpnBackupRetryAt = 0;
    if (Array.isArray(result.backups)) state.vpnBackups = result.backups;
    if (result.max != null) state.vpnBackupMax = Number(result.max) || 0;
    renderVpnBackups(null);
  } catch (e) {
    state.vpnBackupsLoaded = false;
    state.vpnBackupRetryAt = Date.now() + 60000;
  } finally {
    state.vpnBackupsLoading = false;
  }
}

async function vpnRestore(name) {
  if (!name || state.vpnRestoreBusy) return;
  const label = String(name).replace(/^.*\.bak\.(\d+)$/, '备份 $1');
  if (!window.confirm('确定回滚到「' + label + '」吗？当前订阅会被替换。')) return;
  state.vpnRestoreBusy = true;
  renderVpnBackups(null);
  try {
    const result = await api('/api/vpn/restore', { name });
    if (result.status) renderVpn(result.status);
    let shown = label;
    if (typeof result.summary === 'string' && result.summary) shown = result.summary;
    else if (result.summary && typeof result.summary === 'object' && result.summary.name) {
      shown = String(result.summary.name);
    }
    toast('已回滚订阅：' + shown, 'ok');
    state.vpnBackupsLoaded = false;
    await loadVpnBackups(true);
    refreshVpn(true);
    loadVpnNodes();
  } catch (e) {
    toast('回滚失败：' + e.message, 'err');
  } finally {
    state.vpnRestoreBusy = false;
    renderVpnBackups(null);
  }
}

function vpnBestNames(value) {
  if (!value) return '';
  if (typeof value === 'string') return value;
  if (Array.isArray(value)) return value.filter(Boolean).join('、');
  if (typeof value === 'object') return Object.keys(value).map((key) => value[key]).filter(Boolean).join('、');
  return String(value);
}

function vpnBestNotice(selected) {
  const names = vpnBestNames(selected);
  const text = '已切到最快节点：' + (names || '（无变化）');
  const now = Date.now();
  if (state.vpnBestNotice.text === text && now - state.vpnBestNotice.at < 5000) return;
  state.vpnBestNotice = { text, at: now };
  toast(text, 'ok');
}

function vpnNoticeOnce(key, text, kind) {
  const now = Date.now();
  const last = state[key];
  const sameText = !!last && last.text === text;
  const sameError = !!last && kind === 'err' && last.kind === 'err';
  if ((sameText || sameError) && now - last.at < 5000) return;
  state[key] = { text, at: now, kind: kind || 'ok' };
  toast(text, kind || 'ok');
}

async function vpnBest() {
  if (state.vpnBestBusy) return;
  const button = $('#btnVpnBest');
  const label = button.textContent;
  state.vpnBestBusy = true;
  button.disabled = true;
  button.textContent = '测速中…';
  try {
    const result = await api('/api/vpn/best', {});
    if (result.selected) vpnBestNotice(result.selected);
    await loadVpnNodes();
  } catch (e) {
    toast('测速选节点失败：' + e.message, 'err');
  } finally {
    state.vpnBestBusy = false;
    button.disabled = false;
    button.textContent = label;
    refreshVpn(false);
  }
}

function vpnRenderDiagnose(result) {
  const box = $('#vpnDiag');
  if (!box) return;
  box.hidden = false;
  const checks = Array.isArray(result.checks) ? result.checks : [];
  const checkBox = $('#vpnDiagChecks');
  if (checkBox) {
    checkBox.innerHTML = checks.length ? checks.map((check) => '<div class="diag-row ' + (check.ok ? 'ok' : 'bad') + '">' +
      '<span class="diag-mark">' + (check.ok ? '✅' : '❌') + '</span>' +
      '<span class="diag-name">' + esc(check.name || '') + '</span>' +
      '<span class="diag-detail">' + esc(check.detail || '') + '</span>' +
    '</div>').join('') : '<div class="empty">没有检查项。</div>';
  }
  const exit = result.exit || {};
  const same = exit.same === true ? '相同' : (exit.same === false ? '不同' : '未知');
  const exitBox = $('#vpnDiagExit');
  if (exitBox) {
    exitBox.textContent = '出口 IP · 直连：' + (exit.direct || '—') +
      ' · 代理：' + (exit.proxy || '—') + ' · 是否相同：' + same +
      (exit.error ? ' · 错误：' + exit.error : '');
  }
  state.vpnDiagText = String(result.report || '');
  const report = $('#vpnDiagReport');
  if (report) report.textContent = state.vpnDiagText || '（没有报告内容）';
  const meta = $('#vpnDiagMeta');
  if (meta) meta.textContent = result.generated_at ? '生成时间：' + vpnFmtTime(result.generated_at) : '诊断完成';
}

async function vpnDiagnose() {
  if (state.vpnDiagBusy) return;
  const button = $('#btnVpnDiagnose');
  state.vpnDiagBusy = true;
  button.disabled = true;
  $('#vpnDiag').hidden = false;
  $('#vpnDiagMeta').textContent = '正在诊断…';
  $('#vpnDiagChecks').innerHTML = '<div class="empty">正在检查内核、配置与出口 IP…</div>';
  $('#vpnDiagExit').textContent = '';
  $('#vpnDiagReport').textContent = '';
  $('#vpnHint').textContent = '正在诊断…';
  try {
    const result = await api('/api/vpn/diagnose');
    vpnRenderDiagnose(result);
    toast(result.ok ? '诊断完成：全部通过' : '诊断完成：发现问题，请查看报告', result.ok ? 'ok' : 'err');
  } catch (e) {
    toast('诊断失败：' + e.message, 'err');
    $('#vpnDiag').hidden = true;
  } finally {
    state.vpnDiagBusy = false;
    button.disabled = false;
    refreshVpn(false);
  }
}

async function vpnDiagCopy() {
  const text = state.vpnDiagText || ($('#vpnDiagReport') ? $('#vpnDiagReport').textContent : '');
  if (!String(text || '').trim()) {
    toast('还没有诊断报告可复制', 'err');
    return;
  }
  await copyText(String(text));
}

async function loadVpnLog() {
  if (state.vpnLogLoading) return;
  const box = $('#vpnLogBox');
  if (!box) return;
  const button = $('#btnVpnLogRefresh');
  state.vpnLogLoading = true;
  if (button) button.disabled = true;
  box.textContent = '正在读取…';
  try {
    const result = await api('/api/vpn/log?lines=200');
    const lines = Array.isArray(result.lines) ? result.lines : [];
    box.textContent = lines.length ? lines.join('\n') : '（日志为空）';
    box.scrollTop = box.scrollHeight;
    const meta = $('#vpnLogMeta');
    if (meta) meta.textContent = result.path ? '路径：' + result.path : 'mihomo 内核日志';
  } catch (e) {
    box.textContent = '读取失败：' + e.message;
  } finally {
    state.vpnLogLoading = false;
    if (button) button.disabled = false;
  }
}

function openVpnLog() {
  openModal('<h2>mihomo 内核日志</h2>' +
    '<div class="meta vpn-log-meta" id="vpnLogMeta">正在读取…</div>' +
    '<div class="row-actions vpn-log-actions">' +
      '<button class="btn ghost mini" id="btnVpnLogRefresh">刷新</button>' +
      '<div class="spacer"></div>' +
      '<button class="btn ghost" onclick="closeModal()">关闭</button>' +
    '</div>' +
    '<pre class="logbox" id="vpnLogBox">正在读取…</pre>');
  $('#btnVpnLogRefresh').addEventListener('click', loadVpnLog);
  loadVpnLog();
}

async function vpnWintun() {
  if (state.vpnWintunBusy) return;
  const button = $('#btnVpnWintun');
  state.vpnWintunBusy = true;
  button.disabled = true;
  button.textContent = '正在下载…';
  try {
    await api('/api/vpn/wintun', {});
    toast('开始下载 wintun.dll…');
    setTimeout(() => {
      if (!state.vpnWintunBusy) return;
      state.vpnWintunBusy = false;
      if (button.isConnected) {
        button.disabled = false;
        button.textContent = '下载 wintun.dll';
      }
      refreshVpn(false);
    }, 120000);
  } catch (e) {
    state.vpnWintunBusy = false;
    button.disabled = false;
    button.textContent = '下载 wintun.dll';
    toast('下载 wintun.dll 失败：' + e.message, 'err');
  }
}

function vpnPasteOpen() {
  const box = $('#vpnPasteBox');
  if (!box) return;
  box.hidden = false;
  const area = $('#vpnPaste');
  if (area) setTimeout(() => area.focus(), 0);
}

function vpnPasteClose() {
  const box = $('#vpnPasteBox');
  if (box) box.hidden = true;
}

async function vpnPasteImport() {
  if (state.vpnPasteBusy) return;
  const area = $('#vpnPaste');
  const source = area ? area.value.trim() : '';
  if (!source) {
    toast('请先粘贴订阅内容', 'err');
    return;
  }
  state.vpnPasteBusy = true;
  $('#btnVpnPasteSave').disabled = true;
  try {
    await api('/api/vpn/sub', { source });
    toast('正在导入订阅…');
    if (area) area.value = '';
    vpnPasteClose();
    state.vpnBackupsLoaded = false;
    refreshVpn(false);
  } catch (e) {
    toast('导入订阅失败：' + e.message, 'err');
  } finally {
    state.vpnPasteBusy = false;
    $('#btnVpnPasteSave').disabled = false;
  }
}

async function vpnSaveAutoUpdate() {
  if (state.vpnAutoBusy) return;
  const hours = Number($('#vpnSubAuto').value) || 0;
  state.vpnAutoBusy = true;
  $('#btnVpnAutoSave').disabled = true;
  $('#vpnSubAuto').disabled = true;
  try {
    const result = await api('/api/vpn/settings', { sub_auto_update_hours: hours });
    if (result.status) renderVpn(result.status);
    toast(hours ? '订阅自动更新：每 ' + hours + ' 小时' : '已关闭订阅自动更新', 'ok');
  } catch (e) {
    toast('保存自动更新设置失败：' + e.message, 'err');
    if (state.vpn) renderVpn(state.vpn);
  } finally {
    state.vpnAutoBusy = false;
    $('#btnVpnAutoSave').disabled = !!(state.vpn && state.vpn.busy);
    $('#vpnSubAuto').disabled = !!(state.vpn && state.vpn.busy);
  }
}

async function vpnSetAutostart(enabled) {
  if (state.vpnAutostartBusy) return;
  const checkbox = $('#vpnAutostart');
  state.vpnAutostartBusy = true;
  checkbox.disabled = true;
  try {
    const result = await api('/api/vpn/autostart', { enabled: !!enabled });
    const on = result.autostart != null ? !!result.autostart : !!enabled;
    checkbox.checked = on;
    vpnNoticeOnce('vpnAutostartNotice', on ? '已加入开机自启' : '已取消开机自启', 'ok');
  } catch (e) {
    checkbox.checked = !enabled;
    toast('设置开机自启失败：' + e.message, 'err');
  } finally {
    state.vpnAutostartBusy = false;
    checkbox.disabled = false;
  }
}

/* ---------------------------------------------------------------- 设置 */

function applyLibraryCover(enabled) {
  state.libraryCover = !!enabled;
  const checkbox = $('#setLibraryCover');
  if (checkbox) checkbox.checked = state.libraryCover;
  try { localStorage.setItem('jmhud.libraryCover', state.libraryCover ? '1' : '0'); } catch (e) { /* ignore */ }
  const grid = $('#libraryGrid');
  if (grid) grid.classList.toggle('rows', !state.libraryCover);
  if (state.library.length || state.libraryBase) renderLibrary(state.libraryBase);
}

function setLibraryCover(enabled) {
  applyLibraryCover(enabled);
  api('/api/prefs', { library_cover: !!enabled }).catch(() => {});
  toast(state.libraryCover ? '图库将展示封面图' : '图库已切换为列表排列', 'ok');
}

async function loadSettings() {
  try {
    const settings = await api('/api/settings');
    $('#setImpl').value = settings.impl;
    $('#setImage').value = settings.image;
    $('#setPhoto').value = settings.photo;
    $('#setImportMax').value = settings.import_max == null ? 0 : settings.import_max;
    const appendId = $('#setAppendId');
    if (appendId) appendId.checked = settings.append_id !== false;
    const libCover = $('#setLibraryCover');
    if (libCover) libCover.checked = settings.library_cover !== false;
    const bossKey = $('#setBossKey');
    if (bossKey) bossKey.value = settings.boss_key || '';
    if (state.status && state.status.log_level) {
      $('#logLevel').value = String(state.status.log_level).toUpperCase();
    }
  } catch (e) { /* ignore */ }
}

/* 老板键录入：点一下输入框，直接按组合键，转成后端认的 "ctrl+shift+b" 形式。 */
const BOSS_KEY_ALIAS = { control: 'ctrl', option: 'alt', cmd: 'win', meta: 'win', super: 'win', ' ': 'space', spacebar: 'space' };
const BOSS_KEY_IGNORED = ['capslock', 'numlock', 'scrolllock', 'contextmenu', 'altgraph', 'escape', 'tab'];

function bossKeySpec(event) {
  const parts = [];
  if (event.ctrlKey) parts.push('ctrl');
  if (event.altKey) parts.push('alt');
  if (event.shiftKey) parts.push('shift');
  if (event.metaKey) parts.push('win');
  const raw = String(event.key || '').toLowerCase();
  if (BOSS_KEY_IGNORED.includes(raw) || ['control', 'alt', 'shift', 'meta'].includes(raw)) return '';
  if (!parts.length) return '';
  const key = BOSS_KEY_ALIAS[raw] || raw;
  return key ? parts.concat(key).join('+') : '';
}

function bindBossKeyInput() {
  const input = $('#setBossKey');
  if (!input) return;
  input.addEventListener('keydown', (event) => {
    event.preventDefault();
    const spec = bossKeySpec(event);
    if (spec) input.value = spec;
  });
  const defaultButton = $('#btnBossKeyDefault');
  if (defaultButton) {
    defaultButton.addEventListener('click', async () => {
      try {
        const settings = await api('/api/settings');
        input.value = (settings && settings.boss_key_default) || 'ctrl+shift+b';
        toast('已填入默认键位，点「保存配置」生效', 'ok');
      } catch (e) {
        toast(e.message, 'err');
      }
    });
  }
}

async function saveSettings() {
  try {
    const result = await api('/api/settings', {
      impl: $('#setImpl').value,
      image: Number($('#setImage').value),
      photo: Number($('#setPhoto').value),
      import_max: Number($('#setImportMax').value || 0),
      append_id: $('#setAppendId').checked,
      library_cover: $('#setLibraryCover').checked,
      boss_key: ($('#setBossKey') || { value: '' }).value.trim(),
    });
    applyLibraryCover(result.settings.library_cover !== false);
    if ($('#setBossKey')) $('#setBossKey').value = result.settings.boss_key || '';
    toast('配置已保存', 'ok');
    appendLog('已保存设置：impl=' + result.settings.impl +
      ' image=' + result.settings.image + ' photo=' + result.settings.photo +
      ' 导入上限=' + (result.settings.import_max || '不限制') +
      ' 补车号=' + (result.settings.append_id ? '开启' : '关闭') +
      ' 老板键=' + (result.settings.boss_key || '不启用'), 'info');
    await refreshStatus();
  } catch (e) {
    toast('保存失败：' + e.message, 'err');
  }
}

/* ---------------------------------------------------------------- 账号 */

function accountBusy(busy) {
  ['#btnAccountSave', '#btnAccountLogin', '#btnAccountCheckin',
    '#btnAccountLogout', '#btnAccountClear']
    .forEach((sel) => { $(sel).disabled = busy; });
}

function renderAccount(account) {
  state.account = account;
  const el = $('#accountState');
  const logged = !!account.logged_in;
  const running = account.login_state === 'running';
  const failed = account.login_state === 'error';
  let label = '未配置';
  let cls = '';
  if (running) { label = '登录中…'; cls = 'wait'; }
  else if (logged) { label = '已登录'; cls = 'ok'; }
  else if (failed) { label = '登录失败'; cls = 'err'; }
  else if (account.has_password) { label = '未登录'; cls = ''; }
  el.textContent = label;
  el.className = 'account-state ' + cls;
  const bits = [];
  if (account.username) bits.push(account.username);
  if (logged && account.user_id) bits.push('UID ' + account.user_id);
  if (account.last_login) bits.push('上次登录 ' + fmtTs(account.last_login));
  if (account.login_error) bits.push(account.login_error);
  $('#accountMeta').textContent = bits.join(' · ');
  if (document.activeElement !== $('#accountUser')) {
    $('#accountUser').value = account.username || '';
  }
  $('#accountAuto').checked = !!account.auto_login;

  $('#accountAutoCheckin').checked = !!account.auto_checkin;
  const ck = account.checkin || {};
  const ckEl = $('#checkinState');
  const ckCls = { running: 'wait', ok: 'ok', already: 'ok', error: 'err' }[ck.state] || '';
  let ckLabel = '未签到';
  if (ck.state === 'running') ckLabel = '签到中…';
  else if (ck.state === 'ok' || ck.state === 'already') {
    ckLabel = ck.date === ck.today ? '今日已签到' : '上次签到';
  } else if (ck.state === 'error') ckLabel = '签到失败';
  else if (!logged) ckLabel = '登录后自动签到';
  ckEl.textContent = ckLabel;
  ckEl.className = 'account-state ' + ckCls;
  const ckBits = [];
  if (ck.message) ckBits.push(ck.message);
  if (ck.verified === true) ckBits.push('已核对');
  if (ck.verified === false && ck.state === 'ok') ckBits.push('未核对');
  if (ck.at) ckBits.push(fmtTs(ck.at));
  if (ck.state === 'error' && ck.date) ckBits.push(ck.date);
  $('#checkinMeta').textContent = ckBits.join(' · ');
}

async function loadAccount(silent) {
  try {
    renderAccount(await api('/api/account'));
  } catch (e) {
    if (!silent) toast('读取账号状态失败：' + e.message, 'err');
  }
}

async function saveAccount() {
  const username = $('#accountUser').value.trim();
  if (!username) { toast('请填写用户名', 'err'); return; }
  const body = { username, auto_login: $('#accountAuto').checked };
  const password = $('#accountPass').value;
  if (password) body.password = password;
  accountBusy(true);
  try {
    const result = await api('/api/account/save', body);
    $('#accountPass').value = '';
    renderAccount(result.account);
    if (result.login_error) toast(result.login_error, 'err');
    else toast('账号已保存并登录', 'ok');
  } catch (e) {
    toast('保存账号失败：' + e.message, 'err');
  } finally {
    accountBusy(false);
  }
}

async function loginAccount() {
  accountBusy(true);
  try {
    const result = await api('/api/account/login', { force: true });
    renderAccount(result.account);
    toast('登录成功', 'ok');
  } catch (e) {
    toast('登录失败：' + e.message, 'err');
    await loadAccount(true);
  } finally {
    accountBusy(false);
  }
}

async function logoutAccount() {
  accountBusy(true);
  try {
    renderAccount((await api('/api/account/logout', {})).account);
    toast('已退出登录', 'ok');
  } catch (e) {
    toast('退出失败：' + e.message, 'err');
  } finally {
    accountBusy(false);
  }
}

async function clearAccount() {
  if (!window.confirm('确定清除 option.yml 中的用户名、密码和登录态？')) return;
  accountBusy(true);
  try {
    renderAccount((await api('/api/account/clear', {})).account);
    $('#accountPass').value = '';
    toast('账号已清除', 'ok');
  } catch (e) {
    toast('清除失败：' + e.message, 'err');
  } finally {
    accountBusy(false);
  }
}

async function setAutoLogin(enabled) {
  try {
    renderAccount((await api('/api/account/auto-login', { enabled })).account);
    toast(enabled ? '已开启启动时自动登录' : '已关闭启动时自动登录', 'ok');
  } catch (e) {
    toast('设置失败：' + e.message, 'err');
    loadAccount(true);
  }
}

async function setAutoCheckin(enabled) {
  try {
    renderAccount((await api('/api/account/auto-checkin', { enabled })).account);
    toast(enabled ? '已开启登录后自动签到' : '已关闭登录后自动签到', 'ok');
  } catch (e) {
    toast('设置失败：' + e.message, 'err');
    loadAccount(true);
  }
}

async function checkinAccount() {
  accountBusy(true);
  try {
    const result = await api('/api/account/checkin', {});
    if (result.account) renderAccount(result.account);
    const ck = result.checkin || {};
    if (ck.performed) {
      toast(ck.state === 'already' ? '今天已经签到过了' : '签到成功', 'ok');
    } else {
      toast(ck.skipped || '今天已签到', 'ok');
    }
  } catch (e) {
    toast('签到失败：' + e.message, 'err');
    await loadAccount(true);
  } finally {
    accountBusy(false);
  }
}

function renderCover(data) {
  data = data || {};
  state.cover = data;
  const enabled = !!data.enabled;
  $('#coverEnabled').checked = enabled;
  const stateEl = $('#coverState');
  stateEl.className = 'account-state ' + (enabled ? 'ok' : '');
  stateEl.textContent = enabled ? '已开启' : '未开启';
  $('#coverMeta').textContent = enabled
    ? '按需抓取 · 缓存 .hud\\covers'
    : '默认关闭，开启后才会请求封面';
}

async function loadCoverSettings(silent) {
  try {
    const was = !!(state.cover && state.cover.enabled);
    renderCover(await api('/api/cover/settings'));
    if (state.cover.enabled && !was && state.lastSearch && state.lastSearch.mode === 'online') {
      renderOnline();
    }
  } catch (e) {
    if (!silent) toast('封面状态读取失败：' + e.message, 'err');
  }
}

async function setCoverEnabled(enabled) {
  try {
    const result = await api('/api/cover/settings', { enabled });
    renderCover(result.cover);
    if (state.lastSearch && state.lastSearch.mode === 'online') renderOnline();
    if (enabled) {
      toast('搜索封面已开启；图床慢时请耐心等待或关闭', 'ok');
    } else {
      toast('搜索封面已关闭，不再请求封面', 'ok');
    }
  } catch (e) {
    toast('封面设置失败：' + e.message, 'err');
    loadCoverSettings(true);
  }
}

function renderMemory(data) {
  data = data || {};
  state.memory = data;
  const enabled = !!data.enabled;
  $('#memoryEnabled').checked = enabled;
  const stateEl = $('#memoryState');
  stateEl.className = 'account-state ' + (enabled ? 'ok' : '');
  stateEl.textContent = enabled ? '已开启' : '已关闭';
  const bits = [data.albums || 0, ' 本车号 · ',
    data.imported || 0, ' 个已导入 · ',
    data.failures || 0, ' 条导入失败 · ',
    data.searches || 0, ' 个搜索页 · ',
    data.covers || 0, ' 张封面 · ',
    data.size_human || '0 B'].join('');
  let meta = bits + (data.path ? ' · ' + data.path : '') +
    (data.album_fresh_ttl_hours ? ' · 详情 ' + data.album_fresh_ttl_hours + ' 小时内直接使用' : '');
  const prune = data.auto_prune;
  if (prune && prune.at) {
    const mins = Math.max(0, Math.round(Date.now() / 1000 - prune.at) / 60);
    const removed = prune.removed || {};
    const total = Object.keys(removed)
      .reduce((sum, key) => sum + (Number(removed[key]) || 0), 0);
    meta += ' · 上次清理 ' + (mins < 1 ? '刚刚' : Math.round(mins) + ' 分钟前') +
      (total ? '，清除 ' + total + ' 条' : '');
  }
  $('#memoryMeta').textContent = meta;
  const failEl = $('#memoryFailures');
  if (failEl) {
    const recent = data.recent_failures || [];
    failEl.textContent = recent.length
      ? '最近查不到：' + recent.slice(0, 3).map((r) =>
          (r.id || '?') + ' ' + (r.reason || '未知原因')).join('；')
      : '';
  }
  const limits = data.limit_ranges || {};
  const fields = {
    memoryMaxAlbums: ['max_albums', 0],
    memoryMaxSearches: ['max_searches', 0],
    memoryMaxCovers: ['max_covers', 0],
    memoryMaxFailures: ['max_failures', 0],
  };
  Object.keys(fields).forEach((id) => {
    const [key, fallback] = fields[id];
    const input = $('#' + id);
    if (!input) return;
    const value = data[key] != null ? Number(data[key]) : fallback;
    input.value = Number.isFinite(value) ? value : fallback;
    input.title = input.value > 0 ? '' : '0 = 无上限';
    const range = limits[key];
    if (Array.isArray(range) && range.length === 2) {
      input.min = range[0];
      input.max = range[1];
    }
  });
}

async function saveMemoryLimits() {
  const value = (selector) => {
    const raw = String($(selector).value || '').trim();
    return raw === '' ? 0 : Number(raw);
  };
  const payload = {
    max_albums: value('#memoryMaxAlbums'),
    max_searches: value('#memoryMaxSearches'),
    max_covers: value('#memoryMaxCovers'),
    max_failures: value('#memoryMaxFailures'),
  };
  try {
    renderMemory((await api('/api/memory/limits', payload)).memory);
    toast('记忆上限已保存（0 表示无上限）', 'ok');
  } catch (e) {
    toast('保存记忆上限失败：' + e.message, 'err');
    loadMemory(true);
  }
}

async function pruneMemory() {
  try {
    const result = await api('/api/memory/prune', {});
    renderMemory(result.memory);
    const removed = (result.prune && result.prune.removed) || {};
    const total = Object.keys(removed)
      .reduce((sum, key) => sum + (Number(removed[key]) || 0), 0);
    toast(total ? '已清理 ' + total + ' 条失效记录' : '没有需要清理的失效记录', 'ok');
  } catch (e) {
    toast('清理失效记录失败：' + e.message, 'err');
    loadMemory(true);
  }
}

async function loadMemory(silent) {
  try {
    renderMemory(await api('/api/memory'));
  } catch (e) {
    if (!silent) toast('记忆状态读取失败：' + e.message, 'err');
  }
}

async function setMemoryEnabled(enabled) {
  try {
    const result = await api('/api/memory/settings', { enabled });
    renderMemory(result.memory);
    toast(enabled ? '记忆文件夹已开启' : '记忆文件夹已关闭（已有记录保留）', 'ok');
  } catch (e) {
    toast('记忆设置失败：' + e.message, 'err');
    loadMemory(true);
  }
}

async function clearMemory() {
  if (!window.confirm('确定清空记忆文件夹？只会删除 memory\\ 下的缓存，不影响下载文件。')) return;
  try {
    renderMemory((await api('/api/memory/clear', {})).memory);
    toast('记忆文件夹已清空', 'ok');
  } catch (e) {
    toast('清空失败：' + e.message, 'err');
  }
}

function netRows(rows, kind) {
  return (rows || []).slice(0, 5).map((row) => {
    const ok = !!row.ok;
    const label = kind === 'image' ? '图床' : 'API';
    const detail = ok ? (row.ms || 0) + ' ms' : (row.error || ('HTTP ' + (row.status || 0)));
    return '<div class="net-line">'
      + '<span class="tag ' + (kind === 'image' ? 'img' : '') + '">' + label + '</span>'
      + '<span class="tag ' + (ok ? 'ok' : 'bad') + '">' + (ok ? '可用' : '失败') + '</span>'
      + '<span class="name" title="' + esc(row.domain) + '">' + esc(row.domain) + '</span>'
      + '<span class="ms">' + esc(detail) + '</span>'
      + '</div>';
  }).join('');
}

function fillNetworkSelect(select, values, selected) {
  if (!select) return;
  const list = [];
  (values || []).forEach((value) => {
    value = String(value || '').trim();
    if (value && !list.includes(value)) list.push(value);
  });
  if (!list.length) {
    select.innerHTML = '<option value="">无可用线路</option>';
    return;
  }
  select.innerHTML = list.map((value) =>
    '<option value="' + esc(value) + '">' + esc(value) + '</option>').join('');
  const current = selected || select.value;
  select.value = list.includes(current) ? current : list[0];
}

function renderNetwork(data) {
  data = data || {};
  state.network = data;
  state.networkBusy = !!data.busy;
  const manual = data.manual || {};
  const manualApi = manual.api || '';
  const manualImage = manual.image || '';
  const hasManual = !!(manualApi || manualImage);
  const currentApi = data.current_api || data.api_order || [];
  const currentImage = data.current_image || data.image_order || [];
  const availableApi = (data.available_api && data.available_api.length)
    ? data.available_api : currentApi;
  const availableImage = (data.available_image && data.available_image.length)
    ? data.available_image : currentImage;
  fillNetworkSelect($('#networkApiSelect'), availableApi, manualApi || currentApi[0] || '');
  fillNetworkSelect($('#networkImageSelect'), availableImage, manualImage || currentImage[0] || '');
  const stateEl = $('#networkState');
  const available = !!data.available;
  if (data.busy) {
    stateEl.className = 'account-state wait';
    stateEl.textContent = '测速中';
  } else if (hasManual) {
    stateEl.className = 'account-state ok';
    stateEl.textContent = '手动线路';
  } else if (data.last_error) {
    stateEl.className = 'account-state err';
    stateEl.textContent = '最近失败';
  } else if (available) {
    stateEl.className = 'account-state ok';
    stateEl.textContent = '已应用';
  } else {
    stateEl.className = 'account-state';
    stateEl.textContent = '未测速';
  }
  if (data.busy) {
    $('#networkMeta').textContent = '正在测 API 线路与图床，最多约 30 秒';
  } else if (hasManual) {
    $('#networkMeta').textContent = '手动选择：API ' + (manualApi || '保持原顺序')
      + ' · 图床 ' + (manualImage || '保持原顺序')
      + (manual.updated_at ? ' · ' + fmtTs(manual.updated_at) : '');
  } else if (available) {
    $('#networkMeta').textContent = '上次测速 ' + fmtTs(data.updated_at)
      + ' · 缓存 ' + Math.round((data.cache_ttl || 86400) / 3600) + ' 小时';
  } else if (data.last_error) {
    $('#networkMeta').textContent = '上次失败：' + data.last_error;
  } else {
    $('#networkMeta').textContent = '当前使用 jmcomic 默认线路顺序';
  }
  const body = netRows(data.api, 'api') + netRows(data.image, 'image');
  $('#networkDetail').innerHTML = body
    || (hasManual
      ? '<div class="hint">当前使用手动选择的线路；点“测速并选线”可重新自动选择。</div>'
      : '<div class="hint">点“测速并选线”后，会把最快的 API 线路和图床排到最前。</div>');
  $('#btnNetworkOptimize').disabled = !!data.busy;
  $('#btnNetworkOptimize').textContent = data.busy ? '测速中…' : '测速并选线';
  $('#btnNetworkApplyManual').disabled = !!data.busy;
  $('#btnNetworkResetManual').disabled = !!data.busy || !hasManual;
  $('#networkApiSelect').disabled = !!data.busy;
  $('#networkImageSelect').disabled = !!data.busy;
}

async function loadNetwork(silent) {
  try {
    renderNetwork(await api('/api/network'));
  } catch (e) {
    if (!silent) toast('网络状态读取失败：' + e.message, 'err');
  }
}

async function optimizeNetwork() {
  if (state.networkBusy) return;
  try {
    const result = await api('/api/network/optimize', {});
    if (result.network) renderNetwork(result.network);
    toast('已开始测速；完成后会自动应用最快线路', 'ok');
  } catch (e) {
    toast('测速失败：' + e.message, 'err');
    loadNetwork(true);
  }
}

async function applyNetworkManual() {
  if (state.networkBusy) return;
  const apiDomain = $('#networkApiSelect').value;
  const imageDomain = $('#networkImageSelect').value;
  if (!apiDomain || !imageDomain) {
    toast('没有可用的线路选项，请先测速一次', 'err');
    return;
  }
  try {
    const result = await api('/api/network/manual', {
      api: apiDomain, image: imageDomain,
    });
    if (result.network) renderNetwork(result.network);
    toast('已应用手动线路', 'ok');
  } catch (e) {
    toast('应用手动线路失败：' + e.message, 'err');
    loadNetwork(true);
  }
}

async function resetNetworkManual() {
  if (state.networkBusy) return;
  try {
    const result = await api('/api/network/manual', { reset: true });
    if (result.network) renderNetwork(result.network);
    toast('已恢复自动线路', 'ok');
  } catch (e) {
    toast('恢复自动线路失败：' + e.message, 'err');
    loadNetwork(true);
  }
}

function renderTranslate(data) {
  data = data || {};
  state.translate = data;
  const enabled = !!data.enabled;
  const available = !!data.available;
  $('#translateEnabled').checked = enabled;
  const stateEl = $('#translateState');
  const metaEl = $('#translateMeta');
  stateEl.className = 'account-state ' + (enabled ? (available ? 'ok' : 'err') : '');
  stateEl.textContent = enabled ? (available ? (data.loaded ? '已开启' : '已开启 · 待加载') : '模型不可用') : '未开启';
  if (available) {
    metaEl.textContent = (data.cache || 0) + ' 条缓存' + (data.loaded ? ' · 已加载' : '');
  } else {
    metaEl.textContent = '缺少 models\\ 模型或运行库';
  }
  if (data.error) metaEl.textContent = data.error;
}

async function loadTranslate(silent) {
  try {
    const data = await api('/api/translate');
    renderTranslate(data);
    if (data && data.enabled) translateResults();
  } catch (e) {
    if (!silent) toast('翻译状态读取失败：' + e.message, 'err');
  }
}

async function setTranslateEnabled(enabled) {
  try {
    const result = await api('/api/translate/settings', { enabled });
    renderTranslate(result.translate);
    if (enabled) {
      toast('搜索翻译已开启；首次使用会加载本地模型', 'ok');
      translateResults();
    } else {
      $$('#searchResults .trans').forEach((el) => el.remove());
      toast('搜索翻译已关闭', 'ok');
    }
  } catch (e) {
    toast('翻译设置失败：' + e.message, 'err');
    loadTranslate(true);
  }
}

async function translateResults() {
  if (!state.translate || !state.translate.enabled || state.translateBusy) return;
  const search = state.lastSearch;
  if (!search || search.mode !== 'online' || !search.data) return;
  const items = (search.data.items || []).filter((item) => item.id && item.title);
  const pending = items.filter((item) => !state.translated.has(String(item.id)));
  if (!pending.length) {
    applyTranslated();
    return;
  }
  state.translateBusy = true;
  try {
    const batch = pending.slice(0, 60);
    const result = await api('/api/translate', { texts: batch.map((item) => item.title) });
    const values = result.translations || [];
    batch.forEach((item, index) => {
      if (values[index]) state.translated.set(String(item.id), values[index]);
    });
    applyTranslated();
  } catch (e) {
    if (!state.translateErrorAt || Date.now() - state.translateErrorAt > 30000) {
      state.translateErrorAt = Date.now();
      toast('本地翻译失败：' + e.message, 'err');
    }
    loadTranslate(true);
  } finally {
    state.translateBusy = false;
  }
}

function applyTranslated() {
  $$('#searchResults .result').forEach((row) => {
    const value = state.translated.get(String(row.dataset.id));
    if (!value) return;
    const body = row.querySelector('.body');
    const title = body && body.querySelector('.title');
    if (!title) return;
    let line = body.querySelector('.trans');
    if (!line) {
      line = document.createElement('div');
      line.className = 'trans';
      title.insertAdjacentElement('afterend', line);
    }
    line.textContent = '译：' + value;
  });
}

async function applyLogLevel() {
  try {
    const result = await api('/api/logs/level', { level: $('#logLevel').value });
    if (state.status) state.status.log_level = result.level;
    toast('日志级别：' + result.level, 'ok');
    appendLog('日志级别切换为 ' + result.level, 'info', 'hud');
  } catch (e) {
    toast('设置失败：' + e.message, 'err');
  }
}

async function showDiagnostics() {
  openModal('<div class="empty">正在生成诊断报告…</div>');
  try {
    const result = await api('/api/diagnostics', {});
    state.diagText = result.text;
    openModal(
      '<h2>诊断报告</h2>' +
      '<div class="modal-sub">' + esc(result.path) + '</div>' +
      '<pre class="diag">' + esc(result.text) + '</pre>' +
      '<div class="modal-actions">' +
        '<button class="btn ghost" id="btnCopyDiag">复制</button>' +
        '<button class="btn ghost" id="btnOpenDiagDir">打开日志目录</button>' +
        '<button class="btn primary" id="btnCloseDiag">关闭</button>' +
      '</div>'
    );
    $('#btnCopyDiag').addEventListener('click', () => copyText(state.diagText));
    $('#btnOpenDiagDir').addEventListener('click', () =>
      api('/api/logs/open', {}).catch((e) => toast(e.message, 'err')));
    $('#btnCloseDiag').addEventListener('click', closeModal);
  } catch (e) {
    openModal('<div class="empty">诊断失败：' + esc(e.message) + '</div>');
  }
}

/* ---------------------------------------------------------------- 定时任务 */

function fmtTs(ts) {
  if (!ts) return '—';
  const date = new Date(Number(ts) * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  return (date.getMonth() + 1) + '-' + pad(date.getDate()) + ' ' +
    pad(date.getHours()) + ':' + pad(date.getMinutes());
}

async function loadSchedule(silent) {
  try {
    const data = await api('/api/schedule');
    state.schedule = data;
    renderSchedule(data);
  } catch (e) {
    if (!silent) {
      $('#scheduleMeta').textContent = '定时模块不可用：' + e.message;
      toast('定时模块不可用：' + e.message, 'err');
    }
  }
}

function renderSchedule(data) {
  const policy = data.policy || {};
  const stats = data.stats || {};
  const guard = data.guard || {};
  const profile = data.profile || {};
  const flow = data.flow || {};
  const quota = data.quota || {};
  const budgetGb = Number(flow.budget_gb) || 0;
  $('#schedulePolicy').textContent =
    '硬性准则：单批 ≤' + profile.albums_per_batch + ' 本 / ≤' +
    policy.max_pages_per_batch + ' 页；并发 ' + profile.image_threads + '/' +
    profile.photo_threads + '；两批至少间隔 ' + policy.min_gap_minutes +
    ' 分钟；只在 ' + policy.active_start + '–' + policy.active_end +
    ' 运行；每天 ≤' + profile.batches_per_day + ' 批，本数软额度 ' +
    profile.albums_per_day + ' 本（超过后自动放缓、每批 1 本）；只接受明确车号或 ≤20 个的小号段，拒绝大范围扫库。';
  $('#scheduleStats').textContent =
    '今日 ' + (stats.batches || 0) + '/' + (profile.batches_per_day || policy.max_batches_per_day) + ' 批 · ' +
    (stats.albums || 0) + '/' + (profile.albums_per_day || policy.max_albums_per_day) + ' 本' +
    (quota.over ? '（已超软额度，自动放缓）' : '') + ' · ' +
    (stats.pages || 0) + ' 页' +
    (data.cooldown_until ? ' · 全局冷却至 ' + data.cooldown_text : '') +
    ' · ' + schedFmtBytes(flow.bytes || 0) + '/' +
    (budgetGb > 0 ? budgetGb + ' GB' : '不限');
  renderSchedTier(data);
  renderSchedFlow(data);
  const meta = [];
  if (data.running) meta.push('正在运行：' + (data.running.name || ''));
  else if (data.paused) meta.push('调度已暂停');
  else if (guard.ok) meta.push('调度正常');
  else meta.push(guard.reason || '等待中');
  $('#scheduleMeta').textContent = meta.join(' · ');
  $('#btnSchedulePause').textContent = data.paused ? '恢复调度' : '暂停调度';
  $('#btnScheduleCooldown').hidden = !data.cooldown_until;

  const list = $('#scheduleList');
  const tasks = data.tasks || [];
  if (!tasks.length) {
    list.innerHTML = '<div class="empty">还没有定时任务。点右上角“新建任务”，按明确车号、收藏夹或订阅追更。</div>';
    return;
  }
  list.innerHTML = tasks.map((task) => {
    let label = '待运行';
    let kind = 'idle';
    if (task.running) { label = '运行中'; kind = 'run'; }
    else if (task.completed) { label = '已完成'; kind = 'done'; }
    else if (!task.enabled) { label = '已停用'; kind = 'off'; }
    else if (task.last_state === 'failed') { label = '上次失败'; kind = 'err'; }
    else if (task.last_state === 'cancelled') { label = '上次取消'; kind = 'off'; }
    const last = '上次 ' + (task.last_run_text || '—') + ' · ' + (task.last_state || '未运行') +
      (task.last_error ? ' · ' + task.last_error : '') +
      (task.last_note ? ' · ' + task.last_note : '');
    return '<div class="sched-row" data-sched-id="' + esc(task.id) + '">' +
      '<div class="sched-main">' +
        '<div class="sched-title"><b>' + esc(task.name) + '</b>' +
          '<span class="sched-tag ' + kind + '">' + label + '</span>' +
          (task.running ? '<span class="sched-tag run">' + task.done + '/' + task.total + ' 页</span>' : '') +
        '</div>' +
        '<div class="meta">' + esc(task.source_text) + ' · ' + esc(task.schedule_text) +
          ' · 单批最多 ' + task.max_albums + ' 本' +
          (task.enabled ? ' · 下次 ' + (task.next_run_text || '待排期') : '') + '</div>' +
        '<div class="meta">' + esc(last) + '</div>' +
      '</div>' +
      '<div class="row-actions">' +
        '<button class="btn ghost" data-sched-act="run"' + (task.running ? ' disabled' : '') + '>立即跑</button>' +
        '<button class="btn ghost" data-sched-act="toggle">' + (task.enabled ? '停用' : '启用') + '</button>' +
        '<button class="btn ghost" data-sched-act="edit">编辑</button>' +
        '<button class="btn danger ghost" data-sched-act="delete">删除</button>' +
      '</div>' +
    '</div>';
  }).join('');
}

/* 下载节奏 / 每日流量预算 */

function schedFmtBytes(n) {
  const value = Number(n) || 0;
  if (value < 1024) return value + ' B';
  const units = ['KB', 'MB', 'GB'];
  let size = value / 1024;
  let index = 0;
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024;
    index += 1;
  }
  return (size >= 100 ? size.toFixed(0) : size.toFixed(1)) + ' ' + units[index];
}

function schedTierOf(data, key) {
  const tiers = data.tiers || [];
  for (let i = 0; i < tiers.length; i += 1) {
    if (tiers[i].key === key) return tiers[i];
  }
  return null;
}

function schedVpnText(route) {
  if (!route) return '';
  const rule = route.rule || '规则';
  switch (route.via) {
    case 'proxy': return 'VPN：命中 ' + rule + ' → 走代理';
    case 'direct': return 'VPN：直连';
    case 'off': return 'VPN：未运行';
    case 'reject': return 'VPN：被拒绝';
    default: return 'VPN：路由未知';
  }
}

function renderSchedTier(data) {
  const profile = data.profile || {};
  const tiers = data.tiers || [];
  const picker = $('#schedTierPicker');
  if (picker) {
    picker.innerHTML = tiers.map((tier) =>
      '<button class="tier-chip' + (tier.key === data.tier ? ' active' : '') + '" data-tier="' + esc(tier.key) + '">' +
        '<b>' + esc(tier.icon) + ' ' + esc(tier.name) + '</b>' +
        '<span>' + esc(tier.label) + '</span>' +
      '</button>'
    ).join('');
  }

  const def = schedTierOf(data, profile.base_key || data.tier) || {};
  const icon = profile.icon || def.icon || '';
  const name = profile.name || profile.base_name || def.name || '';
  const gap = Array.isArray(profile.gap) ? profile.gap : [0, 0];
  const active = $('#schedTierActive');
  if (active) {
    let text = '实际生效：' + icon + ' ' + name + '（' +
      profile.image_threads + '/' + profile.photo_threads + ' 并发，章节间隔 ' +
      gap[0] + '–' + gap[1] + 's，每批 ≤' + profile.albums_per_batch + ' 本）';
    if (Number(profile.downgrade) > 0) text += '，已自动降 ' + profile.downgrade + ' 档';
    const vpn = schedVpnText(data.route);
    if (vpn) text += '；' + vpn;
    active.textContent = text;
  }

  const penalty = Number(data.penalty) || 0;
  const note = $('#schedTierNote');
  if (note) {
    note.textContent = penalty > 0
      ? '近期命中风控，已额外降 ' + penalty + ' 档'
      : '越快越容易被机场风控，建议先从轿车/大运开始';
  }

  const warn = $('#schedTierWarn');
  if (warn) {
    const rejected = !!(data.route && data.route.via === 'reject');
    warn.hidden = !rejected;
    if (rejected) {
      warn.textContent = 'VPN 规则把禁漫域名判定为 REJECT（' +
        (data.route.rule || '规则') + '）：定时任务会被拦下不下载';
    }
  }
}

function renderSchedFlow(data) {
  const flow = data.flow || {};
  const bytes = Number(flow.bytes) || 0;
  const budgetBytes = Number(flow.budget_bytes) || 0;
  const budgetGb = Number(flow.budget_gb) || 0;
  const input = $('#schedFlowBudget');
  if (input) input.value = budgetGb;
  const meta = $('#schedFlowMeta');
  if (meta) {
    meta.textContent = '今日已用 ' + schedFmtBytes(bytes) + ' / ' +
      (budgetGb > 0 ? budgetGb + ' GB' : '不限');
  }
  const bar = $('#schedFlowBar');
  if (bar) {
    const percent = budgetBytes > 0 ? Math.min(100, (bytes / budgetBytes) * 100) : 0;
    bar.style.width = percent + '%';
    bar.classList.toggle('warn', percent >= 90);
  }
}

async function schedPickTier(key) {
  if (!key) return;
  if (key === 'fels') {
    openSchedFelsModal();
    return;
  }
  try {
    await api('/api/schedule/tier', { tier: key, accept_risk: false });
    toast('下载节奏已切换', 'ok');
    await loadSchedule(true);
  } catch (e) {
    toast('切换失败：' + e.message, 'err');
  }
}

function openSchedFelsModal() {
  openModal(
    '<h2>启用闪电档？</h2>' +
    '<div class="modal-sub">并发更高、间隔更短，被机场判定为爬虫/异常流量的概率明显增加，可能导致限速或封号。这只作提醒，不构成任何担保。</div>' +
    '<label class="checkline"><input type="checkbox" id="schedFelsRisk"> 我了解风险，仍要启用闪电档</label>' +
    '<div class="modal-actions">' +
      '<button class="btn ghost" id="btnSchedFelsCancel">取消</button>' +
      '<button class="btn primary" id="btnSchedFelsOk">启用</button>' +
    '</div>'
  );
  $('#btnSchedFelsCancel').addEventListener('click', closeModal);
  $('#btnSchedFelsOk').addEventListener('click', applySchedFels);
}

async function applySchedFels() {
  const risk = $('#schedFelsRisk');
  if (!risk || !risk.checked) {
    toast('请先勾选风险确认', 'err');
    return;
  }
  try {
    await api('/api/schedule/tier', { tier: 'fels', accept_risk: true });
    closeModal();
    toast('已启用闪电档', 'ok');
    await loadSchedule(true);
  } catch (e) {
    toast('切换失败：' + e.message, 'err');
  }
}

async function saveSchedFlowBudget() {
  const raw = $('#schedFlowBudget').value;
  const gb = Number(raw);
  if (String(raw).trim() === '' || !Number.isFinite(gb) || gb < 0 || gb > 2048 || Math.floor(gb) !== gb) {
    toast('流量预算需为 0–2048 的整数 GB', 'err');
    return;
  }
  try {
    await api('/api/schedule/flow-budget', { gb });
    toast('流量预算已保存', 'ok');
    await loadSchedule(true);
  } catch (e) {
    toast('保存失败：' + e.message, 'err');
  }
}

function syncScheduleForm(type) {
  $$('#modalContent [data-src]').forEach((box) => {
    box.hidden = box.dataset.src !== type;
  });
  const mode = $('#schedMode').value;
  $('#schedTimeWrap').hidden = mode === 'interval';
  $('#schedDaysWrap').hidden = mode !== 'weekly';
  $('#schedHoursWrap').hidden = mode !== 'interval';
}

function openScheduleForm(task) {
  const source = (task && task.source) || { type: 'ids', ids: [] };
  const schedule = (task && task.schedule) || { mode: 'daily', time: '09:00', days: [] };
  const type = source.type || 'ids';
  const isEdit = !!(task && task.id);
  const idsText = type === 'ids' ? (source.ids || []).join('\n') : '';
  const albumsText = type === 'watch' ? (source.albums || []).join('\n') : '';
  openModal(
    '<h2>' + (isEdit ? '编辑定时任务' : '新建定时任务') + '</h2>' +
    '<div class="modal-sub">所有定时任务共用硬性安全准则，不能放宽；任务串行执行，命中封禁特征会全局冷却。</div>' +
    '<div class="form">' +
      '<label>任务名称<input id="schedName" maxlength="40" value="' + esc((task && task.name) || '') + '" placeholder="例如：追更收藏夹"></label>' +
      '<label>来源<select id="schedType">' +
        '<option value="ids"' + (type === 'ids' ? ' selected' : '') + '>明确车号清单</option>' +
        '<option value="favorites"' + (type === 'favorites' ? ' selected' : '') + '>收藏夹追更</option>' +
        '<option value="watch"' + (type === 'watch' ? ' selected' : '') + '>订阅本子新章节</option>' +
      '</select></label>' +
      '<label>单批最多<input id="schedMax" type="number" min="1" max="5" value="' + esc((task && task.max_albums) || 3) + '"></label>' +
      '<label>状态<select id="schedEnabled">' +
        '<option value="1"' + (!task || task.enabled ? ' selected' : '') + '>启用</option>' +
        '<option value="0"' + (task && !task.enabled ? ' selected' : '') + '>停用</option>' +
      '</select></label>' +
      '<label>频率<select id="schedMode">' +
        '<option value="daily"' + (schedule.mode === 'daily' ? ' selected' : '') + '>每天</option>' +
        '<option value="weekly"' + (schedule.mode === 'weekly' ? ' selected' : '') + '>每周</option>' +
        '<option value="interval"' + (schedule.mode === 'interval' ? ' selected' : '') + '>固定间隔</option>' +
      '</select></label>' +
      '<label id="schedTimeWrap">执行时间<input id="schedTime" type="time" min="08:00" max="21:50" value="' + esc(schedule.time || '09:00') + '"></label>' +
      '<label id="schedDaysWrap">星期（1=周一 … 7=周日）<input id="schedDays" value="' + esc((schedule.days || []).map((d) => Number(d) + 1).join(',')) + '" placeholder="1,3,5"></label>' +
      '<label id="schedHoursWrap">间隔小时<input id="schedHours" type="number" min="6" max="24" value="' + esc(schedule.hours || 12) + '"></label>' +
      '<div data-src="ids" style="grid-column:1/-1">' +
        '<label>车号清单（空格或换行；支持小号段 350234-350238，最多 100 项）<textarea class="modal-textarea" id="schedIds" placeholder="123 456 p789&#10;350234-350238">' + esc(idsText) + '</textarea></label>' +
        '<label>清单跑完后<select id="schedRepeat">' +
          '<option value="0"' + (!source.repeat ? ' selected' : '') + '>自动停用</option>' +
          '<option value="1"' + (source.repeat ? ' selected' : '') + '>循环回开头</option>' +
        '</select></label>' +
      '</div>' +
      '<div data-src="favorites" style="grid-column:1/-1">' +
        '<label>收藏夹文件夹 ID<input id="schedFolder" value="' + esc(source.folder_id || '0') + '"></label>' +
        '<label>第一次运行<select id="schedFirstRun">' +
          '<option value="download"' + (source.first_run !== 'baseline' ? ' selected' : '') + '>下载当前收藏</option>' +
          '<option value="baseline"' + (source.first_run === 'baseline' ? ' selected' : '') + '>只建基线，不下载</option>' +
        '</select></label>' +
      '</div>' +
      '<div data-src="watch" style="grid-column:1/-1">' +
        '<label>本子车号（最多 20 个，也支持小号段 350234-350238）<textarea class="modal-textarea" id="schedAlbums" placeholder="123 456">' + esc(albumsText) + '</textarea></label>' +
      '</div>' +
    '</div>' +
    '<div class="hint">时间必须在 08:00–21:50；单批页数超过 500 的会自动跳过或留到下一批。</div>' +
    '<div class="modal-actions"><button class="btn ghost" id="schedCancel">取消</button>' +
    '<button class="btn primary" id="schedSave">保存</button></div>');
  $('#schedType').addEventListener('change', (event) => syncScheduleForm(event.target.value));
  $('#schedMode').addEventListener('change', () => syncScheduleForm($('#schedType').value));
  $('#schedCancel').addEventListener('click', closeModal);
  $('#schedSave').addEventListener('click', () => saveScheduleForm(task));
  syncScheduleForm(type);
}

async function saveScheduleForm(task) {
  const type = $('#schedType').value;
  const source = { type };
  if (type === 'ids') {
    source.ids = $('#schedIds').value;
    source.repeat = $('#schedRepeat').value === '1';
  } else if (type === 'favorites') {
    source.folder_id = $('#schedFolder').value.trim() || '0';
    source.first_run = $('#schedFirstRun').value;
  } else {
    source.albums = $('#schedAlbums').value;
  }
  const mode = $('#schedMode').value;
  const schedule = { mode, time: $('#schedTime').value || '09:00', days: [], hours: 12 };
  if (mode === 'weekly') {
    schedule.days = $('#schedDays').value.split(/[,，\s]+/).filter(Boolean)
      .map(Number).map((n) => n - 1);
  }
  if (mode === 'interval') schedule.hours = Number($('#schedHours').value) || 12;
  const payload = {
    id: (task && task.id) || '',
    name: $('#schedName').value.trim(),
    enabled: $('#schedEnabled').value === '1',
    max_albums: Number($('#schedMax').value) || 3,
    source,
    schedule,
  };
  const button = $('#schedSave');
  button.disabled = true;
  try {
    await api('/api/schedule/save', payload);
    closeModal();
    toast('定时任务已保存', 'ok');
    await loadSchedule(true);
  } catch (e) {
    toast('保存失败：' + e.message, 'err');
  } finally {
    button.disabled = false;
  }
}

async function scheduleAction(taskId, action) {
  try {
    if (action === 'edit') {
      const data = state.schedule || await api('/api/schedule');
      const task = (data.tasks || []).find((item) => item.id === taskId);
      if (task) openScheduleForm(task);
      return;
    }
    if (action === 'delete') {
      if (!window.confirm('删除这个定时任务？已下载内容不会删除。')) return;
      await api('/api/schedule/delete', { id: taskId });
      toast('定时任务已删除', 'ok');
    } else if (action === 'run') {
      await api('/api/schedule/run', { id: taskId });
      toast('已开始定时批次', 'ok');
    } else if (action === 'toggle') {
      const data = state.schedule || await api('/api/schedule');
      const task = (data.tasks || []).find((item) => item.id === taskId);
      await api('/api/schedule/toggle', { id: taskId, enabled: task ? !task.enabled : true });
    }
    await loadSchedule(true);
  } catch (e) {
    toast('操作失败：' + e.message, 'err');
  }
}

/* ---------------------------------------------------------------- 事件 */

function handleEvent(event) {
  switch (event.kind) {
    case 'log':
      appendLog(event.text, event.level, event.source);
      break;
    case 'task':
      updateTask(event.task);
      break;
    case 'queue':
      if (event.queue) updateQueue(event.queue);
      break;
    case 'repair_scan':
      if (event.scan) renderRepairScan(event.scan);
      break;
    case 'download_failure':
      renderFailureHint(event.count || 0);
      break;
    case 'core':
      if (event.action === 'progress') {
        const hint = $('#coreHint');
        if (hint) hint.textContent = event.message || '正在更新内核库…';
        const apply = $('#btnCoreApply');
        if (apply) apply.disabled = true;
        break;
      }
      if (event.action === 'update') {
        const apply = $('#btnCoreApply');
        if (event.ok) {
          toast(event.changed ? '内核库已更新，重启 HUD 生效' : '内核库已是最新', 'ok');
          if (event.info) renderCore(event.info);
          $('#coreHint').textContent = event.changed
            ? '已更新到 ' + ((event.info || {}).local || '') + '，重启 HUD 后生效。'
            : '已是最新版本。';
        } else {
          toast('更新内核库失败：' + (event.error || ''), 'err');
          $('#coreHint').textContent = '更新失败：' + (event.error || '未知错误');
          if (apply) apply.disabled = false;
        }
      }
      break;
    case 'account':
      renderAccount(event.account);
      break;
    case 'library_changed':
      applyLibraryIds(event.ids);
      if (state.adultConfirmed && $('#tab-library').classList.contains('active')) {
        loadLibrary();
        if (state.videoLibraryOpen) loadVideoLibrary();
      }
      break;
    case 'memory_refresh': {
      if (event.type === 'album' && state.detailId === String(event.id)) {
        if (event.deleted) {
          $('#modalContent').innerHTML = '<div class="empty">本子可能已下架，已清理旧记忆。</div>';
          toast('本子可能已下架', 'err');
        } else if (event.ok && event.data) {
          renderAlbumDetail(event.data);
          toast('详情已更新');
        }
      } else if (event.type === 'search' && state.lastSearch &&
                 state.lastSearch.key === event.key && event.ok && event.data) {
        state.lastSearch.data = event.data;
        if ($('#tab-search').classList.contains('active')) {
          renderOnline();
          toast('搜索结果已更新');
        }
      }
      break;
    }
    case 'proxy_scan':
      renderProxyResults(event.items, event.error);
      toast(event.items && event.items.length ? '扫描完成' : '没有发现可用代理');
      break;
    case 'proxy_apply':
      if (event.ok) {
        toast('代理已设置：' + event.value, 'ok');
        refreshProxyStatus();
        refreshStatus();
      } else {
        toast('代理设置失败：' + event.error, 'err');
      }
      break;
    case 'proxy_test':
      if (event.ok) toast(event.message, 'ok');
      else toast('实测失败：' + event.error, 'err');
      break;
    case 'vpn_progress': {
      const pct = Math.max(0, Math.min(100, Number(event.percent) || 0));
      $('#vpnBar').style.width = pct + '%';
      if (event.message) $('#vpnHint').textContent = event.message;
      if (event.stage === 'done') setTimeout(() => refreshVpn(true), 400);
      break;
    }
    case 'vpn':
      if (event.action === 'install') {
        vpnSetBusy(false);
        if (event.ok) {
          toast('mihomo 内核已安装：' + ((event.status || {}).version || ''), 'ok');
          renderVpn(event.status || state.vpn || {});
          refreshVpn(true);
        } else {
          toast('安装失败：' + event.error, 'err');
          refreshVpn(false);
        }
      } else if (event.action === 'sub') {
        if (event.ok) {
          toast('订阅已更新：' + ((event.subscription || {}).name || ''), 'ok');
          if (event.status) renderVpn(event.status);
          refreshVpn(true);
        } else {
          toast('订阅失败：' + event.error, 'err');
        }
      } else if (event.action === 'start' || event.action === 'stop' || event.action === 'settings') {
        vpnSetBusy(false);
        if (event.status) renderVpn(event.status);
        refreshVpn(true);
        refreshStatus();
      } else if (event.action === 'resumed') {
        toast('VPN 已自动恢复', 'ok');
        if (event.status) renderVpn(event.status);
        else refreshVpn(false);
        refreshStatus();
        loadVpnNodes();
      } else if (event.action === 'delays') {
        if (event.ok) {
          toast('测速完成');
          loadVpnNodes();
        } else {
          toast('测速失败：' + event.error, 'err');
        }
      } else if (event.action === 'select' || event.action === 'mode') {
        loadVpnNodes();
      } else if (event.action === 'restarted') {
        toast('mihomo 已自动重启', 'ok');
        if (event.status) renderVpn(event.status);
        else refreshVpn(false);
        loadVpnNodes();
      } else if (event.action === 'crashed') {
        toast('mihomo 意外退出：' + (event.error || ''), 'err');
        refreshVpn(false);
      } else if (event.action === 'wintun') {
        state.vpnWintunBusy = false;
        const wintunButton = $('#btnVpnWintun');
        if (wintunButton) {
          wintunButton.disabled = false;
          wintunButton.textContent = '下载 wintun.dll';
        }
        if (event.ok) {
          vpnNoticeOnce('vpnWintunNotice', 'wintun.dll 已就绪', 'ok');
          refreshVpn(false);
        } else {
          vpnNoticeOnce('vpnWintunNotice',
            'wintun.dll 下载失败：' + (event.error || ''), 'err');
        }
      } else if (event.action === 'autostart') {
        if (typeof event.autostart === 'boolean') {
          const checkbox = $('#vpnAutostart');
          if (checkbox) checkbox.checked = event.autostart;
        }
        if (event.ok === false) {
          toast('设置开机自启失败：' + (event.error || ''), 'err');
        } else {
          vpnNoticeOnce('vpnAutostartNotice',
            event.autostart ? '已加入开机自启' : '已取消开机自启', 'ok');
        }
      } else if (event.action === 'best') {
        vpnBestNotice(event.selected || event.node || event.name || '');
        loadVpnNodes();
      }
      break;
    case 'import':
      updateImportProgress(event.task);
      break;
    case 'import_scan':
      updateImportScanProgress(event.task);
      break;
    case 'import_done':
      updateImportProgress(event.task);
      if (event.task && event.task.state === 'success') toast('导入完成', 'ok');
      else toast('导入结束：' + (event.task ? event.task.state : '未知'), 'err');
      closeModal();
      loadLibrary();
      break;
    case 'video_import':
      updateVideoImportProgress(event.task);
      break;
    case 'video_import_done': {
      updateVideoImportProgress(event.task);
      renderVideoImportResult(event.task);
      const imported = Number((event.task && event.task.imported_count) || 0);
      if (event.task && (event.task.state === 'success' || event.task.state === 'partial')) {
        toast(imported ? ('视频导入完成：' + imported + ' 个') : '视频导入结束：没有导入新视频',
          imported ? 'ok' : 'err');
      } else {
        const reason = (event.task && event.task.errors && event.task.errors[0]) || '未知错误';
        toast('视频导入失败：' + reason, 'err');
      }
      loadLibrary();
      if (state.videoLibraryOpen) loadVideoLibrary();
      break;
    }
    case 'translate':
      loadTranslate(true);
      break;
    case 'cover':
      loadCoverSettings(true);
      if (state.lastSearch && state.lastSearch.mode === 'online') renderOnline();
      break;
    case 'memory':
      loadMemory(true);
      break;
    case 'library_enrich':
      state.enrichProgress = { done: event.done || 0, total: event.total || 0, failed: event.failed || 0 };
      if (event.finished) {
        state.enrichProgress = null;
        if (event.ok === false) {
          toast('TAG 补全失败：' + (event.error || '未知错误'), 'err');
        } else {
          toast(event.failed
            ? 'TAG 补全结束：成功 ' + (event.done || 0) + ' 个，失败 ' + (event.failed || 0) + ' 个'
            : 'TAG 补全完成：' + (event.done || 0) + ' 个', event.failed ? 'err' : 'ok');
          loadLibrary();
        }
      } else {
        renderLibrary(state.libraryBase);
      }
      break;
    case 'network':
      if (event.network) renderNetwork(event.network);
      if (event.ok) toast('网络测速完成，已应用最快线路', 'ok');
      else if (event.error) toast('网络测速失败：' + event.error, 'err');
      loadNetwork(true);
      break;
    case 'network_mode':
      refreshStatus();
      refreshProxyStatus();
      refreshVpn(true);
      break;
    case 'schedule':
      loadSchedule(true);
      break;
    default:
      break;
  }
}

async function poll() {
  try {
    const result = await fetch('/api/events?since=' + state.lastSeq).then((r) => r.json());
    state.lastSeq = result.seq;
    (result.events || []).forEach(handleEvent);
  } catch (e) { /* 服务未就绪 */ }
}

/* ---------------------------------------------------------------- 绑定 */

function bindUI() {
  $$('.tab').forEach((tab) => tab.addEventListener('click', () => switchTab(tab.dataset.tab)));
  $$('.winbtn').forEach((button) => button.addEventListener('click', () => windowAction(button.dataset.win)));
  $('#statusPill').addEventListener('click', () => {
    const status = state.status;
    if (!status) return;
    const net = status.net_mode || {};
    const rows = [
      ['结论', net.label || '—'],
      ['说明', net.detail || '—'],
      ['JMComic', net.proxy || '未设置（直连）'],
      ['系统代理', net.system || '未开启'],
      ['VPN 内核', net.vpn_running ? '运行中' : '未运行'],
    ];
    openModal('<h2>网络状态</h2>' + rows.map(([key, value]) =>
      '<div class="detail-row"><span>' + esc(key) + '</span><b>' + esc(value) + '</b></div>').join(''));
  });

  $('#btnSearch').addEventListener('click', () => runSearch(false));
  const scopeBox = $('#searchScope');
  if (scopeBox) {
    scopeBox.addEventListener('click', (event) => {
      const chip = event.target.closest('[data-scope]');
      if (chip) setSearchScope(chip.dataset.scope);
    });
  }
  bindHanimeFilters();
  $('#videoForm').addEventListener('submit', (event) => { event.preventDefault(); inspectVideo(); });
  $('#btnVideoStart').addEventListener('click', startVideoDownload);
  $('#btnVideoPlay').addEventListener('click', playCurrentVideo);
  $('#btnVideoCancel').addEventListener('click', cancelVideoDownload);
  const videoResult = $('#videoResult');
  if (videoResult) {
    videoResult.addEventListener('click', (event) => {
      const tag = event.target.closest('[data-hsearch-tag]');
      if (tag) { jumpHanimeSearch(tag.dataset.hsearchTag); return; }
      const author = event.target.closest('[data-hsearch-author]');
      if (author) jumpHanimeSearch(author.dataset.hsearchAuthor);
    });
  }
  $('#btnSearchForce').addEventListener('click', () => doSearch(true));
  $('#q').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') runSearch(false);
  });
  $('#btnLocal').addEventListener('click', doLocalSearch);
  const btnFabRefresh = $('#btnFabRefresh');
  if (btnFabRefresh) {
    btnFabRefresh.addEventListener('click', async () => {
      if (btnFabRefresh.disabled) return;
      btnFabRefresh.disabled = true;
      btnFabRefresh.classList.add('busy');
      try {
        await refreshSearchResults();
      } finally {
        btnFabRefresh.disabled = false;
        btnFabRefresh.classList.remove('busy');
      }
    });
  }
  const btnFabTop = $('#btnFabTop');
  if (btnFabTop) btnFabTop.addEventListener('click', scrollSearchToTop);
  const searchScroll = searchPanel();
  if (searchScroll && searchScroll.addEventListener) {
    searchScroll.addEventListener('scroll', updateSearchFab, { passive: true });
  }
  $$('#chips .chip[data-rank]').forEach((chip) =>
    chip.addEventListener('click', () => doRanking(chip.dataset.rank)));
  $('#chipLibrary').addEventListener('click', () => switchTab('library'));

  $('#searchResults').addEventListener('click', (event) => {
    const videoButton = event.target.closest('[data-vact]');
    if (videoButton) {
      const videoRow = videoButton.closest('.result.video-card');
      if (videoRow) {
        const action = videoButton.dataset.vact;
        if (action === 'play') playHanime(videoRow.dataset.videoUrl, videoRow.dataset.title || '');
        if (action === 'download') queueHanimeDownload(videoRow.dataset.videoUrl, videoRow.dataset.title || '', videoButton);
        if (action === 'copy') copyText(videoRow.dataset.videoUrl || '');
      }
      return;
    }
    const cover = event.target.closest('.result .cover');
    const coverRow = cover ? cover.closest('.result') : null;
    if (coverRow && coverRow.dataset.id) {
      const id = coverRow.dataset.id;
      const title = (coverRow.querySelector('.title') || {}).textContent || '';
      openLightbox('/api/cover?id=' + enc(id) + '&w=240', (title || ('JM' + id)).trim().slice(0, 80),
        '/api/cover?id=' + enc(id) + '&orig=1');
      return;
    }
    const button = event.target.closest('[data-act]');
    const row = event.target.closest('.result');
    if (!row) return;
    if (!button) return;
    const action = button.dataset.act;
    if (action === 'detail') showAlbumDetail(row.dataset.id);
    if (action === 'download') downloadAlbum(row.dataset.id);
    if (action === 'open') api('/api/open', { rel: row.dataset.rel }).catch((e) => toast(e.message, 'err'));
    if (action === 'read') openReader(row.dataset.rel);
  });

  $('#searchResults').addEventListener('change', (event) => {
    const input = event.target.closest('input[data-pick]');
    if (!input) return;
    if (input.checked) state.picked.add(String(input.dataset.pick));
    else state.picked.delete(String(input.dataset.pick));
    updateSearchPicked();
  });
  $('#searchResults').addEventListener('load', (event) => {
    const img = event.target;
    if (img.matches && img.matches('.vthumb img')) {
      const vbox = img.closest('.vthumb');
      if (vbox) vbox.classList.remove('missing');
      return;
    }
    if (!img.matches || !img.matches('.cover img')) return;
    img.classList.add('loaded');
    const box = img.closest('.cover');
    if (box) box.classList.remove('missing');
  }, true);
  $('#searchResults').addEventListener('error', (event) => {
    const img = event.target;
    if (img.matches && img.matches('.vthumb img')) {
      const vbox = img.closest('.vthumb');
      if (vbox) vbox.classList.add('missing');
      img.style.display = 'none';
      return;
    }
    if (!img.matches || !img.matches('.cover img')) return;
    const box = img.closest('.cover');
    if (box) box.classList.add('missing');
    const row = img.closest('.result');
    if (row) markCoverFailed(row.dataset.id);
  }, true);
  $('#searchSelectAll').addEventListener('change', toggleSelectAll);
  $('#btnSearchClear').addEventListener('click', clearPicked);
  $('#btnDownloadPicked').addEventListener('click', downloadPicked);

  $('#pager').addEventListener('click', (event) => {
    const vbutton = event.target.closest('[data-vpage]');
    if (vbutton && !vbutton.disabled) { gotoHanimePage(Number(vbutton.dataset.vpage)); return; }
    const button = event.target.closest('[data-page]');
    if (button && !button.disabled) gotoPage(Number(button.dataset.page));
  });

  $('#libraryAdultAgree').addEventListener('change', updateLibraryGate);
  $('#btnLibraryEnter').addEventListener('click', confirmLibraryEntry);

  $('#libraryGrid').addEventListener('change', (event) => {
    const input = event.target.closest('[data-pick]');
    if (!input) return;
    if (input.checked) state.selected.add(input.dataset.pick);
    else state.selected.delete(input.dataset.pick);
    updateLibrarySelection();
  });

  $('#libraryGrid').addEventListener('load', (event) => {
    const img = event.target;
    if (!img.matches || !img.matches('.cover img')) return;
    const box = img.closest('.cover');
    if (box) box.classList.remove('missing');
  }, true);
  $('#libraryGrid').addEventListener('error', (event) => {
    const img = event.target;
    if (!img.matches || !img.matches('.cover img')) return;
    const box = img.closest('.cover');
    if (box) box.classList.add('missing');
  }, true);

  $('#libraryGrid').addEventListener('click', (event) => {
    const badge = event.target.closest('[data-tag-name]');
    if (badge) {
      toggleLibTag(state.tagKeys[badge.dataset.tagName] || '');
      return;
    }
    const button = event.target.closest('[data-act]');
    const card = event.target.closest('.album');
    if (!card) return;
    const rel = card.dataset.rel;
    const item = libraryItemOf(rel);
    const isVideo = !!(item && item.kind === 'video');
    if (event.target.closest('.pick')) return;
    if (!button) {
      if (isVideo) showLibraryDetail(rel);
      else openReader(rel);
      return;
    }
    if (button.dataset.act === 'read') {
      if (isVideo) playLibraryVideo(item);
      else openReader(rel);
    }
    if (button.dataset.act === 'play') playLibraryVideo(item);
    if (button.dataset.act === 'detail') showLibraryDetail(rel);
    if (button.dataset.act === 'open') api('/api/open', { rel }).catch((e) => toast(e.message, 'err'));
    if (button.dataset.act === 'export') showExport(rel);
  });

  /* 推荐页：卡片沿用 .album 结构，点卡片看详情，封面/下载按钮各自行动。 */
  $('#recGrid').addEventListener('load', (event) => {
    const img = event.target;
    if (!img.matches || !img.matches('.cover img')) return;
    img.classList.add('loaded');
    const box = img.closest('.cover');
    if (box) box.classList.remove('missing');
  }, true);
  $('#recGrid').addEventListener('error', (event) => {
    const img = event.target;
    if (!img.matches || !img.matches('.cover img')) return;
    const box = img.closest('.cover');
    if (box) box.classList.add('missing');
    const card = img.closest('.album');
    if (card) markCoverFailed(card.dataset.aid);
  }, true);
  $('#recGrid').addEventListener('click', (event) => {
    const button = event.target.closest('[data-act]');
    const card = event.target.closest('.album');
    if (!card) return;
    if (!button) { showAlbumDetail(card.dataset.aid); return; }
    if (button.dataset.act === 'detail') showAlbumDetail(card.dataset.aid);
    if (button.dataset.act === 'download') downloadAlbum(card.dataset.aid);
  });
  $('#btnRecRefresh').addEventListener('click', () => loadRecommend(true));
  $('#btnRecProfile').addEventListener('click', () => {
    state.recProfileOpen = !state.recProfileOpen;
    if (state.recommend) renderRecommend();
  });

  /* 详情弹窗：作者 / TAG / 作品 / 角色 / 阅读 / 打开目录 / 联网补全，全部事件委托。 */
  $('#modalContent').addEventListener('click', (event) => {
    const cover = event.target.closest('.modal-cover-img');
    if (cover && cover.dataset.coverId) {
      const cid = cover.dataset.coverId;
      openLightbox('/api/cover?id=' + enc(cid) + '&w=240',
        (cover.dataset.coverTitle || '').trim().slice(0, 80),
        '/api/cover?id=' + enc(cid) + '&orig=1');
      return;
    }
    const reply = event.target.closest('[data-act="reply"]');
    if (reply) { setCommentReply(reply.dataset.cid, reply.dataset.who); return; }
    if (event.target.closest('#btnCancelReply')) { setCommentReply('', ''); return; }
    if (event.target.closest('#btnPostComment')) { postComment(); return; }
    if (event.target.closest('#btnCommentsMore')) {
      loadComments(commentState.albumId, commentState.page + 1, true);
      return;
    }
    const tag = event.target.closest('[data-search-tag]');
    if (tag) { jumpSearch('tag', tag.dataset.searchTag); return; }
    const author = event.target.closest('[data-search-author]');
    if (author) { jumpSearch('author', author.dataset.searchAuthor); return; }
    const work = event.target.closest('[data-search-work]');
    if (work) { jumpSearch('work', work.dataset.searchWork); return; }
    const actor = event.target.closest('[data-search-actor]');
    if (actor) { jumpSearch('actor', actor.dataset.searchActor); return; }
    const read = event.target.closest('[data-lib-read]');
    if (read) { closeModal(); openReader(read.dataset.libRead); return; }
    const open = event.target.closest('[data-lib-open]');
    if (open) {
      closeModal();
      api('/api/open', { rel: open.dataset.libOpen }).catch((e) => toast(e.message, 'err'));
      return;
    }
    const enrich = event.target.closest('[data-lib-enrich]');
    if (enrich) {
      const item = (state.library || []).find((entry) => String(entry.id) === enrich.dataset.libEnrich);
      if (item) enrichLibraryDetail(item);
      return;
    }
    const htag = event.target.closest('[data-hsearch-tag]');
    if (htag) { jumpHanimeSearch(htag.dataset.hsearchTag); return; }
    const hauthor = event.target.closest('[data-hsearch-author]');
    if (hauthor) { jumpHanimeSearch(hauthor.dataset.hsearchAuthor); return; }
    const vplay = event.target.closest('[data-video-play]');
    if (vplay) { playLibraryVideo(libraryItemOf(vplay.dataset.videoPlay)); return; }
    const venrich = event.target.closest('[data-video-enrich]');
    if (venrich) {
      const item = libraryItemOf(venrich.dataset.videoEnrich);
      if (item) enrichVideoDetail(item, state.detailRequestSeq);
      return;
    }
    if (event.target.closest('[data-lib-close]')) closeModal();
  });

  $('#libSelectAll').addEventListener('change', (event) => {
    state.selected.clear();
    if (event.target.checked) {
      libVisible().forEach((item) => { if (item.kind !== 'video') state.selected.add(item.rel); });
    }
    updateLibrarySelection();
  });
  $('#btnLibImport').addEventListener('click', openImportModal);
  $('#btnLibAppendIds').addEventListener('click', appendLibraryIds);
  $('#btnLibRename').addEventListener('click', renameSelected);
  $('#btnLibRepair').addEventListener('click', repairSelected);
  $('#btnLibDelete').addEventListener('click', deleteSelected);
  const libDeleteMore = $('#btnLibDeleteMore');
  if (libDeleteMore) {
    libDeleteMore.addEventListener('click', (event) => {
      if (event && event.stopPropagation) event.stopPropagation();
      toggleLibDeleteMenu();
    });
  }
  const libMenuDeleteSelected = $('#libMenuDeleteSelected');
  if (libMenuDeleteSelected) {
    libMenuDeleteSelected.addEventListener('click', () => {
      closeLibDeleteMenu();
      deleteSelected();
    });
  }
  document.addEventListener('click', (event) => {
    const menu = $('#libDeleteMenu');
    if (!menu || menu.hidden) return;
    const target = event && event.target;
    if (target && target.closest && target.closest('#libDeleteSplit')) return;
    closeLibDeleteMenu();
  });
  $('#btnLibMkdir').addEventListener('click', () => promptModal(
    '新建文件夹', '在下载根目录创建', '',
    async (name) => {
      await api('/api/library/mkdir', { parent: '', name });
      toast('已创建：' + name, 'ok');
      await loadLibrary();
    }));
  $('#btnLibRefresh').addEventListener('click', loadLibrary);
  $('#btnOpenDownloads').addEventListener('click', () =>
    api('/api/open', {}).catch((e) => toast(e.message, 'err')));
  $('#btnOpenDownloads2').addEventListener('click', () =>
    api('/api/open', {}).catch((e) => toast(e.message, 'err')));
  const btnOpenVideos = $('#btnOpenVideos');
  if (btnOpenVideos) btnOpenVideos.addEventListener('click', enterVideoLibrary);
  const btnVideoLibBack = $('#btnVideoLibBack');
  if (btnVideoLibBack) btnVideoLibBack.addEventListener('click', leaveVideoLibrary);
  const btnVideoLibRefresh = $('#btnVideoLibRefresh');
  if (btnVideoLibRefresh) btnVideoLibRefresh.addEventListener('click', loadVideoLibrary);
  const btnVideoLibImport = $('#btnVideoLibImport');
  if (btnVideoLibImport) btnVideoLibImport.addEventListener('click', openVideoImportModal);
  const videoLibraryList = $('#videoLibraryList');
  if (videoLibraryList) {
    videoLibraryList.addEventListener('click', (event) => {
      const row = event.target.closest('.result.video-card');
      if (!row) return;
      const button = event.target.closest('[data-vlib]');
      if (button) { onVideoLibraryAction(button.dataset.vlib, row); return; }
      onVideoLibraryAction('detail', row);
    });
    videoLibraryList.addEventListener('load', (event) => {
      const img = event.target;
      if (img && img.matches && img.matches('.vthumb img')) {
        const box = img.closest('.vthumb');
        if (box) box.classList.remove('missing');
      }
    }, true);
    videoLibraryList.addEventListener('error', (event) => {
      const img = event.target;
      if (img && img.matches && img.matches('.vthumb img')) {
        const box = img.closest('.vthumb');
        if (box) box.classList.add('missing');
        img.style.display = 'none';
      }
    }, true);
  }

  /* 本地库：关键词筛选、排序、TAG 面板 */
  const libQuery = $('#libQuery');
  if (libQuery) {
    libQuery.addEventListener('input', () => {
      state.libFilter.q = libQuery.value;
      renderLibrary(state.libraryBase);
    });
  }
  const libSort = $('#libSort');
  if (libSort) libSort.addEventListener('change', () => setLibSort(libSort.value));
  const libOrder = $('#libOrder');
  if (libOrder) libOrder.addEventListener('click', toggleLibOrder);
  const btnLibTags = $('#btnLibTags');
  if (btnLibTags) {
    btnLibTags.addEventListener('click', () => {
      state.libFilter.tagsOpen = !state.libFilter.tagsOpen;
      syncLibSortUI();
    });
  }
  const libTagGroups = $('#libTagGroups');
  if (libTagGroups) {
    libTagGroups.addEventListener('click', (event) => {
      const chip = event.target.closest('[data-tag-key]');
      if (chip) toggleLibTag(chip.dataset.tagKey);
    });
  }
  const libTagClear = $('#libTagClear');
  if (libTagClear) {
    libTagClear.addEventListener('click', () => {
      state.libFilter.tags = [];
      renderLibrary(state.libraryBase);
    });
  }
  const btnLibEnrich = $('#btnLibEnrich');
  if (btnLibEnrich) btnLibEnrich.addEventListener('click', () => enrichLibrary(0));

  /* 搜索页：热门 TAG 快捷 chips + 输入联想 */
  const tagChips = $('#tagChips');
  if (tagChips) {
    tagChips.addEventListener('click', (event) => {
      const chip = event.target.closest('[data-tag]');
      if (!chip) return;
      $('#searchType').value = 'tag';
      $('#q').value = chip.dataset.tag;
      syncTagDatalist();
      switchTab('search');
      doSearch();
    });
  }
  const searchType = $('#searchType');
  if (searchType) searchType.addEventListener('change', syncTagDatalist);

  $('#btnDownload').addEventListener('click', startDownload);
  $('#downloadIds').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') startDownload();
  });
  $('#btnCancel').addEventListener('click', cancelDownload);
  $('#btnClearQueue').addEventListener('click', clearQueue);
  if ($('#btnRepairScan')) $('#btnRepairScan').addEventListener('click', startRepairScan);
  if ($('#btnRepairScanStop')) $('#btnRepairScanStop').addEventListener('click', stopRepairScan);
  if ($('#btnTreeFix')) $('#btnTreeFix').addEventListener('click', openTreeMaintainModal);
  $('#queueList').addEventListener('click', (event) => {
    const button = event.target.closest('[data-cancel-qid]');
    if (button) cancelQueued(button.dataset.cancelQid);
  });

  $('#btnScheduleNew').addEventListener('click', () => openScheduleForm(null));
  $('#btnScheduleRefresh').addEventListener('click', () => loadSchedule(false));
  $('#btnSchedulePause').addEventListener('click', async () => {
    const paused = !!(state.schedule && state.schedule.paused);
    try {
      await api('/api/schedule/pause', { value: !paused });
      toast(!paused ? '调度已暂停' : '调度已恢复', 'ok');
      await loadSchedule(true);
    } catch (e) {
      toast('操作失败：' + e.message, 'err');
    }
  });
  $('#btnScheduleCooldown').addEventListener('click', async () => {
    try {
      await api('/api/schedule/clear-cooldown', {});
      toast('已清除全局冷却，请确认网络/代理已恢复', 'ok');
      await loadSchedule(true);
    } catch (e) {
      toast('操作失败：' + e.message, 'err');
    }
  });
  $('#scheduleList').addEventListener('click', (event) => {
    const button = event.target.closest('[data-sched-act]');
    const row = event.target.closest('[data-sched-id]');
    if (button && row) scheduleAction(row.dataset.schedId, button.dataset.schedAct);
  });
  $('#schedTierPicker').addEventListener('click', (event) => {
    const chip = event.target.closest('[data-tier]');
    if (chip) schedPickTier(chip.dataset.tier);
  });
  $('#btnSchedFlowSave').addEventListener('click', saveSchedFlowBudget);
  $('#schedFlowBudget').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') saveSchedFlowBudget();
  });

  $('#btnVpnInstall').addEventListener('click', vpnInstall);
  $('#btnVpnStart').addEventListener('click', vpnStart);
  $('#btnVpnStop').addEventListener('click', vpnStop);
  $('#btnVpnOpen').addEventListener('click', () =>
    api('/api/vpn/open', {}).catch((e) => toast(e.message, 'err')));
  $('#btnVpnSub').addEventListener('click', vpnSaveSubscription);
  $('#vpnSubUrl').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') vpnSaveSubscription();
  });
  $('#btnVpnMode').addEventListener('click', vpnSetMode);
  $('#btnVpnRefreshNodes').addEventListener('click', loadVpnNodes);
  $('#btnVpnDelays').addEventListener('click', vpnDelays);
  $('#vpnGroups').addEventListener('click', (event) => {
    const button = event.target.closest('[data-vpn-node]');
    if (button) vpnSelectNode(button.dataset.vpnGroup, button.dataset.vpnNode);
  });
  $('#btnVpnUseJm').addEventListener('click', () => vpnApplyJmcomic('on'));
  $('#btnVpnResetJm').addEventListener('click', () => vpnApplyJmcomic('off'));
  $('#btnVpnDiagnose').addEventListener('click', vpnDiagnose);
  $('#btnVpnDiagCopy').addEventListener('click', vpnDiagCopy);
  $('#btnVpnLog').addEventListener('click', openVpnLog);
  $('#btnVpnWintun').addEventListener('click', vpnWintun);
  $('#btnVpnPaste').addEventListener('click', vpnPasteOpen);
  $('#btnVpnPasteSave').addEventListener('click', vpnPasteImport);
  $('#btnVpnPasteCancel').addEventListener('click', vpnPasteClose);
  $('#btnVpnAutoSave').addEventListener('click', vpnSaveAutoUpdate);
  $('#btnVpnBest').addEventListener('click', vpnBest);
  $('#vpnNodeSearch').addEventListener('input', () => renderVpnGroups());
  $('#vpnNodeSort').addEventListener('change', () => renderVpnGroups());
  $('#vpnBackupList').addEventListener('click', (event) => {
    const button = event.target.closest('[data-vpn-restore]');
    if (button) vpnRestore(button.dataset.vpnRestore);
  });
  $('#vpnAutostart').addEventListener('change', (event) => vpnSetAutostart(event.target.checked));
  $('#vpnTunToggle').addEventListener('change', async (event) => {
    if (state.vpn && state.vpn.running) {
      event.target.checked = !!state.vpn.tun;
      return;
    }
    try {
      const result = await api('/api/vpn/settings', { tun: event.target.checked });
      if (result.status) renderVpn(result.status);
    } catch (e) {
      toast('保存 TUN 设置失败：' + e.message, 'err');
      refreshVpn(false);
    }
  });
  $('#vpnSysToggle').addEventListener('change', async (event) => {
    if (!state.vpn || !state.vpn.running) {
      try {
        const result = await api('/api/vpn/settings', { system_proxy: event.target.checked });
        if (result.status) renderVpn(result.status);
      } catch (e) {
        toast('保存系统代理设置失败：' + e.message, 'err');
        refreshVpn(false);
      }
      return;
    }
    try {
      const result = await api('/api/vpn/system-proxy', { enabled: event.target.checked });
      if (result.status) renderVpn(result.status);
      toast(event.target.checked ? '系统代理已开启' : '系统代理已关闭', 'ok');
    } catch (e) {
      toast('设置系统代理失败：' + e.message, 'err');
      refreshVpn(false);
    }
  });

  $('#btnProxyScan').addEventListener('click', proxyScan);
  $('#btnProxyTest').addEventListener('click', proxyTest);
  $('#btnProxySystem').addEventListener('click', () => proxyApply('system'));
  $('#btnProxyOff').addEventListener('click', () => proxyApply('off'));
  $('#netModeDirect').addEventListener('click', () => setNetworkMode('direct'));
  $('#netModeSystem').addEventListener('click', () => setNetworkMode('system'));
  $('#netModeVpn').addEventListener('click', () => setNetworkMode('vpn'));
  $('#btnProxyApply').addEventListener('click', () => proxyApply($('#proxyInput').value));
  $('#proxyInput').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') proxyApply($('#proxyInput').value);
  });
  $('#proxyResults').addEventListener('click', (event) => {
    const button = event.target.closest('[data-proxy]');
    if (button) proxyApply(button.dataset.proxy);
  });

  const settingsNav = $('#settingsNav');
  if (settingsNav) {
    settingsNav.addEventListener('click', (event) => {
      const button = event.target.closest('[data-settings-group]');
      if (button) switchSettingsGroup(button.dataset.settingsGroup);
    });
  }
  switchSettingsGroup(state.settingsGroup, { refresh: false });

  $('#btnAccountSave').addEventListener('click', saveAccount);
  $('#btnAccountLogin').addEventListener('click', loginAccount);
  $('#btnAccountCheckin').addEventListener('click', checkinAccount);
  $('#btnAccountLogout').addEventListener('click', logoutAccount);
  $('#btnAccountClear').addEventListener('click', clearAccount);
  $('#accountAuto').addEventListener('change', (event) => setAutoLogin(event.target.checked));
  $('#accountAutoCheckin').addEventListener('change', (event) => setAutoCheckin(event.target.checked));
  $('#accountPass').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') saveAccount();
  });

  $('#translateEnabled').addEventListener('change', (event) => setTranslateEnabled(event.target.checked));
  $('#btnTranslateRefresh').addEventListener('click', () => loadTranslate(false));
  $('#coverEnabled').addEventListener('change', (event) => setCoverEnabled(event.target.checked));
  $('#btnCoverRefresh').addEventListener('click', () => loadCoverSettings(false));
  $('#memoryEnabled').addEventListener('change', (event) => setMemoryEnabled(event.target.checked));
  $('#btnMemoryLimits').addEventListener('click', saveMemoryLimits);
  $('#btnMemoryPrune').addEventListener('click', pruneMemory);
  $('#btnMemoryRefresh').addEventListener('click', () => loadMemory(false));
  $('#btnMemoryClear').addEventListener('click', clearMemory);
  $('#btnNetworkOptimize').addEventListener('click', optimizeNetwork);
  $('#btnNetworkRefresh').addEventListener('click', () => loadNetwork(false));
  $('#btnNetworkApplyManual').addEventListener('click', applyNetworkManual);
  $('#btnNetworkResetManual').addEventListener('click', resetNetworkManual);

  const libraryCoverToggle = $('#setLibraryCover');
  if (libraryCoverToggle) libraryCoverToggle.checked = state.libraryCover !== false;
  $('#setLibraryCover').addEventListener('change', (event) => setLibraryCover(event.target.checked));
  bindBossKeyInput();
  $('#btnSaveSettings').addEventListener('click', saveSettings);
  $('#btnOpenOption').addEventListener('click', () =>
    api('/api/open', { kind: 'option' }).catch((e) => toast(e.message, 'err')));
  $('#btnOpenExport').addEventListener('click', () =>
    api('/api/open', { kind: 'export' }).catch((e) => toast(e.message, 'err')));

  bindLogScroll();
  $('#btnToggleConsole').addEventListener('click', () => {
    const consoleBox = $('#console');
    consoleBox.classList.toggle('collapsed');
    const collapsed = consoleBox.classList.contains('collapsed');
    $('#btnToggleConsole').textContent = collapsed ? '展开' : '收起';
    if (!collapsed && state.logPinned) scrollLogsToBottom($('#logs'), false);
  });
  $('#logFilter').addEventListener('change', (event) => {
    state.logFilter = event.target.value;
    applyLogFilter();
  });
  $('#btnOpenLog').addEventListener('click', () =>
    api('/api/logs/open', {}).catch((e) => toast(e.message, 'err')));
  $('#btnLoadHistory').addEventListener('click', async () => {
    try {
      const result = await api('/api/logs/tail?lines=120');
      if (!result.lines.length) { toast('日志文件为空', 'err'); return; }
      appendLog('---- 载入历史日志（' + result.lines.length + ' 行）----', 'info', 'file');
      result.lines.forEach((line) => {
        const match = line.match(/^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \[(DEBUG|INFO|WARNING|ERROR)\] \[([^\]]+)\] \[([^\]]+)\] ([^:]+): (.*)$/);
        if (match) {
          appendLog(match[6], match[2].toLowerCase(), match[5], match[1].slice(11));
        } else {
          appendLog(line.trim(), 'info', 'file');
        }
      });
      toast('已载入 ' + result.lines.length + ' 行历史', 'ok');
    } catch (e) {
      toast('载入失败：' + e.message, 'err');
    }
  });
  $('#btnCopyLog').addEventListener('click', () => {
    const text = $$('#logs .line').filter((line) => !line.hidden)
      .map((line) => line.innerText).join('\n');
    if (!text) toast('没有可复制的日志', 'err');
    else copyText(text);
  });
  $('#btnClearLog').addEventListener('click', () => {
    $('#logs').innerHTML = '';
    state.logPinned = true;
    state.logScrollGuardUntil = 0;
    if (logSmoothTimer) {
      clearTimeout(logSmoothTimer);
      logSmoothTimer = 0;
    }
    updateLogCount();
  });
  $('#btnApplyLogLevel').addEventListener('click', applyLogLevel);
  $('#btnOpenLogDir').addEventListener('click', () =>
    api('/api/logs/open', {}).catch((e) => toast(e.message, 'err')));
  $('#btnDiagnostics').addEventListener('click', showDiagnostics);
  const btnReloadUi = $('#btnReloadUi');
  if (btnReloadUi) btnReloadUi.addEventListener('click', () => reloadUi('正在重新加载界面…'));
  $('#btnCoreCheck').addEventListener('click', () => refreshCore(true));
  $('#btnCoreApply').addEventListener('click', applyCoreUpdate);

  $('#btnReaderClose').addEventListener('click', closeReader);
  $('#btnReaderMode').addEventListener('click', toggleReaderMode);
  $('#btnReaderFolder').addEventListener('click', () =>
    api('/api/open', { rel: state.reader.album }).catch((e) => toast(e.message, 'err')));

  $('#modalClose').addEventListener('click', closeModal);
  $('#modal').addEventListener('click', (event) => {
    if (event.target === $('#modal')) closeModal();
  });

  $('#btnLightboxClose').addEventListener('click', closeLightbox);
  $('#lightbox').addEventListener('click', (event) => {
    if (event.target === $('#lightbox')) closeLightbox();
  });
  $('#btnLightboxOrig').addEventListener('click', () => {
    const img = $('#lightboxBody img');
    if (img && img.dataset.orig) img.src = img.dataset.orig;
  });

  $('#btnPlayerClose').addEventListener('click', closePlayer);
  $('#btnPlayerRetry').addEventListener('click', retryPlayer);
  $('#player').addEventListener('click', (event) => {
    if (event.target === $('#player') || event.target.classList.contains('player-body')) closePlayer();
  });
  $('#videoPlayer').addEventListener('error', () => {
    $('#playerMeta').textContent = '播放失败：视频源可能已过期或不可用，点「重试」重新解析，或关闭后重新播放。';
  });

  document.addEventListener('keydown', (event) => {
    if (event.ctrlKey && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      $('#q').focus();
    }
    if (event.key === 'Escape') {
      closePlayer();
      closeLightbox();
      closeModal();
      closeReader();
    }
  });
}

async function init() {
  bindUI();
  applySearchScope();
  try {
    const status = await api('/api/status');
    renderStatus(status);
    state.lastSeq = status.seq || 0;
    updateTask(status.task);
    await Promise.all([loadLibrary(), loadLibraryTags(), loadSettings(), loadAccount(true), loadTranslate(true),
      loadCoverSettings(true), loadNetwork(true), loadMemory(true), refreshProxyStatus(),
      refreshVpn(false), loadSchedule(true), refreshRepairScan(), refreshCore(false)]);
    appendLog('HUD 已就绪：jmcomic ' + status.jmcomic + ' · ' + status.base_dir, 'info');
  } catch (e) {
    appendLog('连接后端失败：' + e.message, 'error');
    toast('连接后端失败：' + e.message, 'err');
  }
  setInterval(poll, 700);
  setInterval(refreshStatus, 12000);
  setInterval(() => {
    if ($('#tab-download').classList.contains('active')) loadSchedule(true);
  }, 4000);
  setInterval(() => {
    if ($('#tab-proxy').classList.contains('active')) refreshVpn(false);
  }, 5000);
  setInterval(() => { if ($('#tab-download').classList.contains('active')) refreshVideoJobs(); }, 1500);
}

init();
