/* GhubFreeBox · 控制台 */
const BASE = location.pathname.replace(/\/index\.html$/, '').replace(/\/+$/, '');
const API = p => BASE + '/api' + p;
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const S = {
  state: null,
  view: 'updates',
  projectFilter: 'all',
  sortDir: 'desc',         // 排序方向：desc=降序（默认如发布时间 newest first），asc=升序
  multiMode: false,
  sel: new Set(),          // 多选模式已选的项目 id（只含长期订阅）
  viewIds: [],             // 当前筛选+搜索结果里的可选（非一次性）项目 id，供全选/反选用
  projectSort: 'latest',
  projectSearch: '',
  logFilter: 'all',
  timer: null,
  authShown: false,
  projSig: '',
  logSig: '',
  fileTree: null,
  fileOpen: {},
  fileInit: false,
  fileSearch: '',
  fileSearchClosed: {},   // 搜索时被手动收起的目录（true = 收起）
  ovUpSig: '',            // 概览「最近更新」签名，没变就不重画 100 行
  ovLogSig: '',           // 概览日志预览签名
  fileSort: (localStorage.getItem('guf_fsort') || 'name'),
  fileSortDir: (localStorage.getItem('guf_fsortdir') || 'asc'),
};

/* ---------------- 基础 ---------------- */
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function token() {
  const t = localStorage.getItem('guf_token') || '';
  if (!t) return '';
  const exp = Number(localStorage.getItem('guf_token_exp') || 0);
  if (exp && Date.now() > exp) {   // 登录有效期已过：清掉，视为未登录，下次轮询就会弹令牌框
    localStorage.removeItem('guf_token');
    localStorage.removeItem('guf_token_exp');
    return '';
  }
  return t;
}

/* 令牌验证通过后写入本机会话：按设置的登录有效期记一个过期时间戳（0 = 记住这台浏览器） */
function saveLocalSession(tok, hours) {
  localStorage.setItem('guf_token', tok);
  const h = Number(hours) || 0;
  if (h > 0) localStorage.setItem('guf_token_exp', String(Date.now() + h * 3600 * 1000));
  else localStorage.removeItem('guf_token_exp');
}

async function api(path, opts = {}) {
  const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
  const t = token();
  if (t) headers['X-Auth-Token'] = t;
  const res = await fetch(API(path), Object.assign({}, opts, { headers }));
  if (res.status === 401) { showAuth(); throw new Error('需要访问令牌'); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}

function size(n) {
  n = Number(n) || 0;
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n.toFixed(0) : n.toFixed(n >= 100 ? 0 : 1)) + ' ' + u[i];
}
// 概览「已下载」卡专用：短单位（M / G / T），不足 1 GB 用 M，都保留一位小数
function sizeOne(n) {
  n = Number(n) || 0;
  const gb = n / 1073741824;
  if (gb >= 1024) return (gb / 1024).toFixed(1) + ' T';
  return gb >= 1 ? gb.toFixed(1) + ' G' : (n / 1048576).toFixed(1) + ' M';
}
function fmtTime(ts, withSec = false) {
  if (!ts) return '—';
  const d = new Date(ts * 1000), now = new Date();
  const hm = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0') +
    (withSec ? ':' + String(d.getSeconds()).padStart(2, '0') : '');
  if (d.toDateString() === now.toDateString()) return '今天 ' + hm;
  return (d.getMonth() + 1) + '/' + d.getDate() + ' ' + hm;
}
/* 26-12-01 这种两位年份的短日期 */
function ymd(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return p(String(d.getFullYear()).slice(-2)) + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}
/* 完整日期：26/01/01日13:00（固定格式，永远带年份与日字） */
/* 完整日期时间：26/12/03 07:36（两位年，永远带年份，不显示「今天」） */
function fmtFull(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return p(String(d.getFullYear()).slice(-2)) + '/' + p(d.getMonth() + 1) + '/' + p(d.getDate()) +
    ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}
function ago(ts) {
  if (!ts) return '从未';
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return s + ' 秒前';
  if (s < 3600) return Math.floor(s / 60) + ' 分钟前';
  if (s < 86400) return Math.floor(s / 3600) + ' 小时前';
  return Math.floor(s / 86400) + ' 天前';
}
function until(ts) {
  if (!ts) return '—';
  const s = Math.floor(ts - Date.now() / 1000);
  if (s <= 0) return '即将执行';
  const m = Math.max(1, Math.round(s / 60));
  if (m < 60) return m + ' 分钟后';
  const h = Math.floor(m / 60), hm = m % 60;
  if (h < 24) return hm ? `${h}小时${hm}分钟后` : `${h}小时后`;
  const d = Math.floor(h / 24), hh = h % 24;
  return hh ? `${d}天${hh}小时后` : `${d}天后`;
}
// 统计卡片用：只显示下一次执行的具体时刻，如「23:23」（不再带倒计时）
function untilAt(ts) {
  if (!ts) return '未排程';
  const d = new Date(ts * 1000), p = n => String(n).padStart(2, '0');
  return p(d.getHours()) + ':' + p(d.getMinutes());
}
function toast(msg, type = '') {
  const el = document.createElement('div');
  el.className = 'toast ' + type;
  el.textContent = msg;
  $('#toasts').appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = '.3s'; setTimeout(() => el.remove(), 320); }, 3600);
}
/* ---------------- 视图切换 ---------------- */
const TITLES = {
  updates: ['最近更新', '最新版本动态与实时日志'],
  overview: ['概览视图', '开源项目 Release 自动追踪 · 多版本留存'],
  projects: ['项目库', '每个仓库一条规则：关键字筛选 + 保留版本数'],
  files: ['文件库', '下载目录的真实结构与文件浏览'],
  logs: ['运行日志', '轮询、下载、清理的完整记录，最新的在最上面'],
  settings: ['设置', '下载通道、轮询频率、清理策略与备份'],
  about: ['关于', '产品与版本 · 在线检查更新'],
};
/* 窄屏时导航收进左侧抽屉；桌面端这套逻辑不生效 */
function closeDrawer() {
  const sb = $('.sidebar'), mk = $('#drawerMask');
  if (sb) sb.classList.remove('open');
  if (mk) mk.classList.add('hidden');
}
function toggleDrawer() {
  const sb = $('.sidebar'), mk = $('#drawerMask');
  if (!sb || !mk) return;
  const open = !sb.classList.contains('open');
  sb.classList.toggle('open', open);
  mk.classList.toggle('hidden', !open);
}
function switchView(v) {
  S.view = v;
  $$('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.view === v));
  $$('.view').forEach(s => s.classList.toggle('hidden', s.id !== 'view-' + v));
  $('#pageTitle').textContent = TITLES[v][0];
  $('#pageDesc').textContent = TITLES[v][1];
  // 顶栏不再放全局按钮：「全部检查」已移入概览「跟踪项目」卡片右侧的方块
  const mt = $('#mtopTitle');
  if (mt) mt.textContent = TITLES[v][0];
  closeDrawer();
  window.scrollTo({ top: 0 });
  // 先用缓存的状态画一遍，不等下一次轮询（否则切过去要空白几秒）
  if (S.state) {
    if (v === 'overview' || v === 'updates') renderOverview();
    if (v === 'projects') renderProjects();
    if (v === 'files') renderFiles();
    if (v === 'logs') renderLogs();
  }
  if (v === 'files') loadFileTree();
  if (v === 'settings') renderSettings();
  if (v === 'about') renderAbout();
}
$('#nav').addEventListener('click', e => {
  const b = e.target.closest('.nav-item');
  if (b) switchView(b.dataset.view);
});
$('#btnDrawer').addEventListener('click', toggleDrawer);
$('#drawerMask').addEventListener('click', closeDrawer);
// 概览统计块：项目库 / 文件库跳转；下次检查 / 下次清理跳设置并高亮对应字段
function focusSetting(id) {
  switchView('settings');
  setTimeout(() => {
    const el = document.getElementById(id);
    if (!el) return;
    const field = el.closest('.field') || el;
    field.scrollIntoView({ behavior: 'smooth', block: 'center' });
    field.classList.add('field-flash');
    setTimeout(() => field.classList.remove('field-flash'), 1800);
    try { el.focus({ preventScroll: true }); } catch (_) {}
  }, 60);
}
function askCheckAll() {
  const n = S.state ? S.state.stats.enabled : 0;
  if (!n) { toast('没有启用中的项目可检查', 'err'); return; }
  openModal('全部检查', `<div class="desc" style="line-height:1.8">立即检查全部 <b>${n}</b> 个启用中的项目？<br>各项目按自己的运行方式处理：订阅的发现新版本会推送并下载，静默的只下载，仅推送的只推通知。正在下载的任务不受影响。</div>`,
    '<button class="btn ghost" data-x-cancel>取消</button><button class="btn primary" data-x-ok>开始检查</button>');
  $('#modalFoot').querySelector('[data-x-cancel]').onclick = closeModal;
  $('#modalFoot').querySelector('[data-x-ok]').onclick = async () => {
    try { await api('/check_all', { method: 'POST' }); closeModal(); toast('已触发全部项目检查', 'ok'); setTimeout(refresh, 800); }
    catch (e) { toast(e.message, 'err'); }
  };
}
$('#statGrid').addEventListener('click', e => {
  // 「全部检查」卡：立即全部检查（点它不触发卡片自身的跳转）
  if (e.target.closest('#btnCheckAllCard')) {
    e.stopPropagation();
    askCheckAll();
    return;
  }
  const el = e.target.closest('[data-go]');
  if (!el) return;
  const go = el.dataset.go;
  if (go === 'setPoll') focusSetting('setPoll');
  else if (go === 'setClean') focusSetting('setClean');
  else switchView(go);
});
// 概览「最近更新」：版本号点击看更新日志，箭头点击下载到本地
$('#updateList').addEventListener('click', e => {
  const logEl = e.target.closest('[data-log-rel]');
  if (logEl) {
    e.preventDefault();
    const u = (S.state.updates || []).find(x => x.release_id === +logEl.dataset.logRel);
    if (u) openReleaseLog(u);
    return;
  }
  const el = e.target.closest('[data-dl-rel]');
  if (!el) return;
  e.preventDefault();
  downloadRelease(+el.dataset.dlRel, +el.dataset.dlPid);
});
window.addEventListener('resize', () => {
  if (window.innerWidth > 860) closeDrawer();
});

/* ---------------- 状态刷新 ---------------- */
function projSig(d) {
  return JSON.stringify(d.projects) + '|' + S.projectFilter + '|' + S.projectSort + '|' + S.projectSearch;
}
async function refresh() {
  try {
    const d = await api('/state');
    const prev = S.state;
    S.state = d;
    renderChrome();
    if (S.view === 'overview' || S.view === 'updates') renderOverview();
    // 数据没变就不重画，避免每 4 秒重建一遍 DOM（手机上会看到闪烁/停顿）
    if (S.view === 'projects' && projSig(d) !== S.projSig) renderProjects();
    if (S.view === 'logs') renderLogs();
  } catch (e) {
    $('#schedDot').classList.add('off');
    $('#schedText').textContent = '连接中断';
  }
}

function renderChrome() {
  const d = S.state;
  if (!d) return;
  $('#navProjectCount').textContent = d.stats.projects;
  // 文件库计数跟着 /state 走，不能只写在 renderFiles() 里：
  // 刷新页面默认停在「概览」，renderFiles 不执行，数字会停在 HTML 初始值 0
  const navFile = $('#navFileCount');
  if (navFile) navFile.textContent = d.stats.assets || 0;
  $('#verText').textContent = 'v' + d.app.version;
  $('#schedDot').classList.toggle('off', false);
  const active = d.scheduler.active.length;
  $('#schedText').textContent = active ? '正在检查 ' + active + ' 个项目' : '调度器运行中';
  const projs = d.projects.filter(p => p.enabled);
  const nextPoll = projs.length ? Math.min.apply(null, projs.map(p => p.next_check_at || 0)) : 0;
  $('#nextPollText').textContent = '下次轮询 ' + (nextPoll ? untilAt(nextPoll) : '—');
  $('#nextCleanText').textContent = '下次清理 ' + (d.scheduler.next_cleanup ? untilAt(d.scheduler.next_cleanup) : '—');
  // 非局域网访问警示条：开了 lan_guard 且来源不是内网/VPN 才弹。
  // HTTPS+已设令牌视为加密且鉴权齐全，不弹；其余 remote 场景都提醒。
  // 「关闭」= 本会话不再弹；「永不提示」经二次确认后写 localStorage，只对这台浏览器生效
  const lw = $('#lanWarn');
  if (lw) {
    const env = d.access_env || {};
    const tokSet = d.settings.access_token_set;
    const forever = localStorage.getItem('guf_lanwarn_forever') === '1';
    const sessionOff = sessionStorage.getItem('guf_lanwarn_off') === d.app.version;
    const show = env.remote && env.lan_guard && !forever && !sessionOff && !(env.https && tokSet);
    lw.classList.toggle('hidden', !show);
    if (show) {
      const msg = env.https
        ? '当前通过<b>非局域网</b>访问。连接已加密（HTTPS），但<b>尚未设置访问令牌</b>——任何知道地址的人都能查看与操作面板。建议到 设置 → 访问安全 设置令牌。'
        : tokSet
          ? '当前通过<b>非局域网</b>访问。令牌已启用；请确认反代已启用 HTTPS，并妥善保管令牌。'
          : '当前通过<b>非局域网</b>访问，且<b>尚未设置访问令牌</b>——面板与直链对公网完全敞开。建议到 设置 → 访问安全 设置令牌。';
      lw.innerHTML = `<span class="lw-text">${msg}</span><span class="lw-btns"><button class="lw-btn" data-lw-once>关闭一次</button><button class="lw-btn lw-btn-strong" data-lw-forever>永久关闭</button></span>`;
      lw.querySelector('[data-lw-once]').onclick = () => {
        lw.classList.add('hidden');
        sessionStorage.setItem('guf_lanwarn_off', d.app.version);
      };
      lw.querySelector('[data-lw-forever]').onclick = () => {
        lw.classList.add('hidden');
        openLanWarnForeverModal(tokSet);
      };
    }
  }
}

function openLanWarnForeverModal(tokSet) {
  const risk = tokSet
    ? '关闭后，这台浏览器将不再显示「非局域网访问」警示条，公网访问时应用不会再给出任何提醒。是否需要保留提示，请结合你的使用场景自行判断。'
    : '<b style="color:var(--red)">当前未设置访问令牌</b>——非局域网的任何人都能查看、下载、删除你的文件与项目设置。关闭提示后，这种情况将不再有任何提醒。<br><br>更稳妥的做法是到 <b>设置 → 访问安全</b> 设置访问令牌，并在反代上启用 HTTPS——保护到位后，这条提示本来就不会再出现。';
  openModal('永久关闭非局域网警示？', `
    <div class="desc" style="line-height:1.8">「永不提示」<b>只对这台浏览器生效</b>，换设备或清除浏览器数据后会重新出现。<br><br>${risk}</div>`,
    '<button class="btn" data-lw-keep>先不关</button><button class="btn danger" data-lw-forever-ok>我已了解风险，永不提示</button>');
  $('#modalFoot').querySelector('[data-lw-keep]').onclick = closeModal;
  $('#modalFoot').querySelector('[data-lw-forever-ok]').onclick = () => {
    localStorage.setItem('guf_lanwarn_forever', '1');
    closeModal();
    toast('已永久关闭非局域网警示（仅此浏览器）', 'ok');
  };
}

/* ---------------- 概览 ---------------- */
/* 统一下载入口：先用登录凭据换一张 60 秒一次性票，再带票下载。
   页面里不会出现任何带令牌的链接，凭 /api/files/<id> 的规律拼地址也下不了。
   返回 true 表示已触发下载，调用方再提示成功。 */
async function dlByTicket(target, name) {
  try {
    const r = await api('/dl_ticket', { method: 'POST', body: JSON.stringify({ target }) });
    // target 自带 /api 前缀（服务端 _DL_TARGET_RE 按含前缀的完整路径校验），
    // 不能再走 API()（那是给不带前缀的 api() fetch 封装用的，会拼出 /api/api/...），
    // 直接 BASE + target。旧代码这里双拼前缀导致下载一直 404 Not Found。
    const url = BASE + target + '?ticket=' + encodeURIComponent(r.ticket);
    // 手机浏览器（夸克/UC 等）会拦截 await 之后的程序化 a.click()：不是真实手势触发的
    // 合成点击被静默丢弃，toast 弹了但下载没动静。改为页面级跳转——服务端
    // Content-Disposition: attachment 会让浏览器把请求交给下载管理器，当前页不离开，
    // 桌面端行为一致。
    window.location.href = url;
    return true;
  } catch (e) { toast(e.message, 'err'); return false; }
}

function renderOverview() {
  const d = S.state;
  if (!d) return;
  // 轮询会重画这两个滚动容器，先记住位置，画完再还原，免得滚动条被打回顶部
  const updEl = $('#updateList'), logEl = $('#logPreview');
  const updTop = updEl ? updEl.scrollTop : 0;
  const logTop = logEl ? logEl.scrollTop : 0;
  const disk = d.stats.disk || {};
  $('#statGrid').innerHTML = `
    <div class="stat stat-link" data-go="projects" title="进入项目库"><div class="k">跟踪项目</div><div class="v">${d.stats.projects}<small>/ ${d.stats.enabled} 启用</small></div>
      <div class="s">定时轮询 · 关键字过滤${d.stats.monitor ? ' · ' + d.stats.monitor + ' 个仅推送' : ''}${d.stats.once ? ' · 另有 ' + d.stats.once + ' 个一次性' : ''}</div></div>
    <div class="stat check-stat" id="btnCheckAllCard" title="立即检查全部项目"><div class="k">全部检查</div>
      <div class="c"><svg viewBox="0 0 24 24"><path d="M13 2 3 14h7l-1 8 10-12h-7l1-8z"/></svg></div>
      <div class="s">立即检查全部项目</div></div>
    <div class="stat stat-link" data-go="files" title="进入文件库">
      <div class="k">已下载</div>
      <div class="v has-split">
        <span>项目<b>${d.stats.projects_with_assets || 0}</b></span>
        <span>版本<b>${d.stats.releases_with_assets || 0}</b></span>
        <span>文件<b>${d.stats.assets}</b></span>
      </div>
      <div class="s">占 ${sizeOne(d.stats.bytes)} · 剩 ${disk.total ? sizeOne(disk.free) : '—'}</div></div>
    <div class="stat stat-link" data-go="setPoll" title="设置检查间隔"><div class="k">下次检查</div><div class="v">${untilAt(d.scheduler.next_check)}</div>
      <div class="s">自动轮询已启用项目</div></div>
    <div class="stat stat-link" data-go="setClean" title="设置清理间隔"><div class="k">下次清理</div><div class="v">${untilAt(d.scheduler.next_cleanup)}</div>
      <div class="s">保留最近 ${esc(d.settings.keep_versions)} 个版本</div></div>`;

  // 最近更新：直接按 GitHub Release 的发布时间倒序，最新版本排最上面
  const ups = d.updates || [];
  $('#updateHint').textContent = '最近 100 条';
  // 4 秒一轮轮询，数据没变就别重画这 100 行（iPhone / 低端机上很吃 CPU）
  const upSig = ups.map(u => u.release_id + ':' + (u.tag || '') + ':' + (u.assets || []).map(a => a.id).join('.')).join('|');
  if (upSig !== S.ovUpSig) {
    S.ovUpSig = upSig;
    $('#updateList').innerHTML = ups.length ? ups.map(u => {
      const mon = u.mode === 'monitor';
      const as = u.assets || [];
      // 箭头下载到本地；版本号点击查看该版本更新日志
      const dl = as.length ? `data-dl-rel="${u.release_id}" data-dl-pid="${u.project_id}"` : '';
      const ic = mon
        ? `<div class="run-ic run" title="仅推通知（文件不落盘）">!</div>`
        : (as.length
          ? `<button class="run-ic ok run-dl" ${dl} title="下载到本地">↓</button>`
          : `<div class="run-ic none" title="尚未下载产物">↓</div>`);
      return `<div class="run">
        ${ic}
        <div class="run-main">
          <div class="run-top"><span class="run-name">${esc(u.project_name || '未知项目')}</span>
            <span class="ver-tag ver-tag-link" data-log-rel="${u.release_id}" title="查看该版本更新日志">${esc(u.tag || '—')}</span>
            <span class="run-time">${fmtFull(u.published_at)}</span></div>
          <div class="run-msg">${esc(u.name || u.repo || '')}${mon ? ' · 仅推通知（文件不落盘）' : ''}</div>
        </div></div>`;
    }).join('') : '<div class="empty">还没有版本记录，添加项目后会自动登记</div>';
  }

  const logs = (d.logs || []).slice(0, 100);
  const lgSig = logs.length ? logs[0].id + ':' + logs.length : '0';
  if (lgSig !== S.ovLogSig) {
    S.ovLogSig = lgSig;
    $('#logPreview').innerHTML = logHtml(logs, true);
  }
  if (updEl) updEl.scrollTop = updTop;
  if (logEl) logEl.scrollTop = logTop;
}

function logHtml(logs, compact) {
  if (!logs.length) return '<div class="hint" style="padding:10px">暂无日志</div>';
  // 服务端已按 id 倒序返回，最新的在最上面，这里不用再反转
  return logs.map(l => `
    <div class="log-line"><span class="log-t">${fmtTime(l.ts, true).replace('今天 ', '')}</span>
      <span class="log-lv ${esc(l.level)}">${esc(l.level)}</span>
      <span class="log-msg">${esc(l.message)}</span></div>`).join('');
}

/* ---------------- 项目 ---------------- */
function onceMeta(p) {
  try {
    const v = JSON.parse(p.once_files || 'null');
    if (v && Array.isArray(v.files)) return { tag: v.tag || '', files: v.files };
    if (Array.isArray(v)) return { tag: '', files: v };
  } catch (e) { /* 老格式忽略 */ }
  return { tag: '', files: [] };
}

function projCard(p) {
  const isOnce = p.mode === 'once';
  const isMonitor = p.mode === 'monitor';
  const isSilent = p.mode === 'silent';
  const meta = isOnce ? onceMeta(p) : { tag: '', files: [] };
  const st = p.running ? 'run' : p.last_status === 'error' ? 'err'
    : isOnce ? 'ok' : !p.enabled ? 'off' : p.last_status ? 'ok' : '';
  const stateText = p.running ? (isOnce ? '下载中' : '检查中')
    : p.last_status === 'error' ? '检查失败'
    : isOnce ? '已完成'
    : !p.enabled ? '已暂停'
    : isMonitor ? '仅推送' : '已启用';
  const inc = (p.include_kw || '').split(/[,，;；\n]+/).filter(Boolean);
  const exc = (p.exclude_kw || '').split(/[,，;；\n]+/).filter(Boolean);
  const modeChip = isMonitor ? '<span class="chip include">仅推通知</span><span class="chip">文件不落盘</span>'
    : isSilent ? '<span class="chip include">静默下载不通知</span>' : '';
  const chips = isOnce
    ? `<span class="chip include">${esc(meta.tag || '最新版')}</span>` +
      meta.files.slice(0, 2).map(n => `<span class="chip">${esc(n)}</span>`).join('') +
      (meta.files.length > 2 ? `<span class="chip">+${meta.files.length - 2}</span>` : '')
    : modeChip + (inc.length ? inc.map(k => `<span class="chip include">${esc(k)}</span>`).join('')
      + exc.slice(0, 3).map(k => `<span class="chip exclude">排除 ${esc(k)}</span>`).join('')
      : '<span class="chip">全部产物</span>');
  const metaRow = isOnce
    ? `<div class="proj-meta">
        <span>文件 <b>${p.asset_count}</b></span>
        <span>占用 <b>${size(p.bytes)}</b></span>
        <span>${p.running ? '下载中…' : p.last_check_at ? '完成于 ' + ago(p.last_check_at) : '等待执行'}</span>
      </div>`
    : `<div class="proj-meta">
        ${isMonitor ? `<span>已记录 <b>${p.release_count}</b> 个版本</span>`
                    : `<span>保留 <b>${p.keep_versions_effective}</b> 个版本</span>`}
        <span>每 <b>${p.interval_effective}</b> 小时</span>
        <span>文件 <b>${p.asset_count}</b></span>
        ${isMonitor ? '' : `<span>占用 <b>${size(p.bytes)}</b></span>`}
      </div>
      <div class="proj-meta"><span>上次检查 ${ago(p.last_check_at)}</span>
        ${p.proxy_effective ? `<span>代理 ${esc(p.proxy_effective.replace(/\/\/[^@]*@/, '//***@'))}</span>` : '<span>直连</span>'}</div>`;
  const latestRow = p.latest_tag
    ? `<div class="proj-meta meta-version"><span class="meta-latest">最新版本 <b>${esc(p.latest_tag)}</b> · 发布于 ${fmtTime(p.latest_at, true)}</span></div>`
    : '';
  const actions = isOnce
    ? `<button class="btn small" data-act="check" ${p.running ? 'disabled' : ''}>${p.running ? '下载中…' : '重新下载'}</button>
       <button class="btn small ghost" data-act="plogs">版本日志</button>
       <button class="btn small ghost" data-act="releases">归档版本</button>
       <button class="btn small ghost" data-act="plink" title="项目链接">链接</button>
       <button class="btn small danger" data-act="del">删除</button>`
    : `<button class="btn small ${p.enabled ? 'ghost' : 'primary'}" data-act="toggle">${p.enabled ? '暂停' : '启用'}</button>
       <button class="btn small" data-act="check">立即检查</button>
       <button class="btn small ghost" data-act="plogs">版本日志</button>
       <button class="btn small ghost" data-act="releases">归档版本</button>
       ${isMonitor ? '' : '<button class="btn small ghost" data-act="cleanup">清理</button>'}
       <button class="btn small ghost" data-act="edit">编辑</button>
       <button class="btn small ghost" data-act="plink" title="项目链接">链接</button>
       <button class="btn small danger" data-act="del">删除</button>`;
  return `<div class="proj ${isOnce ? 'once' : ''} ${p.last_status === 'error' ? 'err' : ''} ${p.enabled || isOnce ? '' : 'paused'} ${S.multiMode && S.sel.has(p.id) ? 'sel' : ''}" data-id="${p.id}">
      ${S.multiMode && !isOnce ? `<button class="proj-sel ${S.sel.has(p.id) ? 'on' : ''}" data-sel="1" title="选中"></button>` : ''}
      <div class="proj-top">
        <div style="min-width:0">
          <div class="proj-name">${esc(p.name)}</div>
          <div class="proj-repo">${esc(p.repo)}</div>
        </div>
        <div class="proj-state" title="${esc(stateText)}"><span class="led ${st}"></span></div>
      </div>
      <div class="chips">${chips}</div>
      ${metaRow}
      ${latestRow}
      ${p.last_error ? `<div class="proj-err">${esc(p.last_error)}</div>` : ''}
      <div class="proj-actions">${actions}</div>
    </div>`;
}

const PROJ_SORTS = {
  latest: (a, b) => (b.latest_at || 0) - (a.latest_at || 0) || (b.last_check_at || 0) - (a.last_check_at || 0) || a.id - b.id,
  name: (a, b) => a.name.localeCompare(b.name, 'zh-Hans-CN', { numeric: true }) || a.id - b.id,
  size: (a, b) => (b.bytes || 0) - (a.bytes || 0) || a.id - b.id,
  checked: (a, b) => (b.last_check_at || 0) - (a.last_check_at || 0) || a.id - b.id,
  added: (a, b) => b.id - a.id,
};

function projMatch(p) {
  const kw = S.projectSearch.toLowerCase();
  if (kw && !(p.name + ' ' + p.repo).toLowerCase().includes(kw)) return false;
  return matchFilter(p, S.projectFilter);
}

function matchFilter(p, f) {
  if (f === 'sub') return p.mode !== 'once' && !!p.enabled && p.mode !== 'monitor';
  if (f === 'monitor') return p.mode === 'monitor';
  if (f === 'paused') return p.mode !== 'once' && !p.enabled;
  if (f === 'error') return p.last_status === 'error';
  return true;
}

function filterItems() {
  const ps = S.state ? S.state.projects : [];
  const cnt = f => ps.filter(p => matchFilter(p, f)).length;
  return [
    { value: 'all', text: '全部', count: cnt('all') },
    { value: 'sub', text: '已订阅', count: cnt('sub') },
    { value: 'monitor', text: '仅推送', count: cnt('monitor') },
    { value: 'paused', text: '已暂停', count: cnt('paused') },
    { value: 'error', text: '异常', count: cnt('error') },
  ];
}
const SORT_ITEMS = [
  { value: 'latest', text: '发布时间' },
  { value: 'name', text: '项目名称' },
  { value: 'size', text: '占用空间' },
  { value: 'checked', text: '检查时间' },
  { value: 'added', text: '添加顺序' },
];
// 每种排序的自然默认方向（切换排序时重置回默认；箭头按钮可翻转）
const SORT_DEFAULT_DIR = { latest: 'desc', name: 'asc', size: 'desc', checked: 'desc', added: 'desc' };
const DIR_ICON = {
  asc: '<svg viewBox="0 0 24 24"><path d="M4 12l1.41 1.41L11 7.83V20h2V7.83l5.58 5.59L20 12l-8-8-8 8z"/></svg>',
  desc: '<svg viewBox="0 0 24 24"><path d="M20 12l-1.41-1.41L13 16.17V4h-2v12.17l-5.58-5.59L4 12l8 8 8-8z"/></svg>',
};
function refreshSortDir() {
  const el = $('#btnSortDir');
  if (el) el.innerHTML = DIR_ICON[S.sortDir === 'asc' ? 'asc' : 'desc'];
}

function renderProjects() {
  const d = S.state;
  if (!d) return;
  let list = d.projects.filter(projMatch);
  // 排序：一次性任务单独一栏，用不着一块排；订阅项目按选择的规则 + 方向排
  const mult = S.sortDir === (SORT_DEFAULT_DIR[S.projectSort] || 'desc') ? 1 : -1;
  list.sort((a, b) => mult * ((PROJ_SORTS[S.projectSort] || PROJ_SORTS.latest)(a, b)));
  const track = list.filter(p => p.mode !== 'once');
  const once = list.filter(p => p.mode === 'once');
  const trackAll = d.projects.filter(p => p.mode !== 'once');
  S.viewIds = track.map(p => p.id);
  $('#projectGrid').classList.toggle('selecting', S.multiMode);
  $('#onceGrid').classList.toggle('selecting', S.multiMode);

  $('#projectGrid').innerHTML = track.length ? track.map(projCard).join('')
    : `<div class="empty">${trackAll.length ? '没有匹配的项目'
      : '<b>还没有跟踪任何项目</b><br>把 GitHub 仓库地址粘到首页输入栏，点「加入订阅」即可开始'}</div>`;

  const box = $('#onceBox');
  box.classList.toggle('hidden', !once.length);
  $('#onceCount').textContent = once.length;
  $('#onceGrid').innerHTML = once.map(projCard).join('');
  if (once.some(p => p.running)) box.open = true;
  refreshDDLabels();
  S.projSig = projSig(d);
}

$('#projectSearch').addEventListener('input', e => { S.projectSearch = e.target.value; renderProjects(); });

/* ============ 自定义下拉框（就地展开，不弹系统弹窗） ============ */
function closeAllDD() {
  $$('.dd-menu').forEach(m => m.classList.add('hidden'));
  $$('.dd.open').forEach(d => d.classList.remove('open'));
}
function buildDD(el, itemsFn, getVal, onPick) {
  const menu = el.querySelector('.dd-menu');
  el.querySelector('.dd-btn').addEventListener('click', e => {
    e.stopPropagation();
    const wasOpen = !menu.classList.contains('hidden');
    closeAllDD();
    if (wasOpen) return;
    menu.innerHTML = itemsFn().map(it =>
      `<button type="button" class="${it.value === getVal() ? 'on' : ''}" data-v="${it.value}">${esc(it.text)}${it.count !== undefined ? `<em>${it.count}</em>` : ''}</button>`).join('');
    menu.classList.remove('hidden');
    el.classList.add('open');
  });
  menu.addEventListener('click', e => {
    const b = e.target.closest('button[data-v]');
    if (!b) return;
    e.stopPropagation();
    onPick(b.dataset.v);
    closeAllDD();
  });
}
buildDD($('#ddFilter'), filterItems, () => S.projectFilter, v => {
  S.projectFilter = v;
  renderProjects();
});
buildDD($('#ddSort'), () => SORT_ITEMS, () => S.projectSort, v => {
  S.projectSort = v;
  S.sortDir = SORT_DEFAULT_DIR[v] || 'desc';   // 换排序方式时重置回自然方向
  try { localStorage.setItem('guf_sort', S.projectSort); localStorage.setItem('guf_sortdir', S.sortDir); } catch (_) {}
  renderProjects();
});
$('#btnSortDir').addEventListener('click', e => {
  e.stopPropagation();
  S.sortDir = S.sortDir === 'desc' ? 'asc' : 'desc';
  try { localStorage.setItem('guf_sortdir', S.sortDir); } catch (_) {}
  toast(S.sortDir === 'desc' ? '已切换为倒序' : '已切换为升序', 'ok');
  renderProjects();
});
function refreshDDLabels() {
  const fi = filterItems().find(x => x.value === S.projectFilter);
  const si = SORT_ITEMS.find(x => x.value === S.projectSort);
  if (fi) $('#ddFilter .dd-label').textContent = fi.text;
  if (si) $('#ddSort .dd-label').textContent = si.text;
  refreshSortDir();
}
document.addEventListener('click', closeAllDD);

/* ============ 多选批量操作 ============ */
function updateMultiUI() {
  $('#multiCount').textContent = `已选 ${S.sel.size} / ${S.viewIds.length}`;
  $('#multiBar').classList.toggle('hidden', !S.multiMode);
  $('#bulkBar').classList.toggle('hidden', !S.multiMode || !S.sel.size);
  $('#btnMulti').classList.toggle('active', S.multiMode);
  $$('#projectGrid .proj').forEach(c => {
    const id = Number(c.dataset.id);
    c.classList.toggle('sel', S.sel.has(id));
    const b = c.querySelector('.proj-sel');
    if (b) b.classList.toggle('on', S.sel.has(id));
  });
}
function enterMulti() {
  if (S.multiMode) return;
  S.multiMode = true; S.sel.clear();
  renderProjects(); updateMultiUI();
}
function exitMulti() {
  if (!S.multiMode) return;
  S.multiMode = false; S.sel.clear();
  renderProjects(); updateMultiUI();
}
$('#btnMulti').addEventListener('click', () => {
  S.multiMode ? exitMulti() : enterMulti();
});
$('#btnSelAll').addEventListener('click', () => {
  S.viewIds.forEach(id => S.sel.add(id)); updateMultiUI();
});
$('#btnSelInv').addEventListener('click', () => {
  S.viewIds.forEach(id => S.sel.has(id) ? S.sel.delete(id) : S.sel.add(id)); updateMultiUI();
});
$('#btnSelDone').addEventListener('click', exitMulti);

const BULK_ACTIONS = {
  subscribe: { title: '批量加订阅',
    desc: n => `<div class="desc" style="line-height:1.8">对选中的 <b>${n}</b> 个项目开启<b>自动下载订阅（含推送通知）</b>。<br>已暂停的会同时恢复；改运行方式后会清掉旧标记，10 秒内先各检查一次。</div>`,
    ok: '确认订阅' },
  silent: { title: '批量静默下载',
    desc: n => `<div class="desc" style="line-height:1.8">对选中的 <b>${n}</b> 个项目开启<b>静默下载（只下载，不推送通知）</b>。<br>已暂停的会同时恢复；改运行方式后 10 秒内先各检查一次。</div>`,
    ok: '确认静默下载' },
  monitor: { title: '批量改为仅推送',
    desc: n => `<div class="desc" style="line-height:1.8">把选中的 <b>${n}</b> 个项目改为<b>仅推通知</b>：只登记版本并推送，<b>文件不落盘</b>；已下载的文件全部保留。</div>`,
    ok: '确认仅推送' },
  resume: { title: '批量恢复',
    desc: n => `<div class="desc" style="line-height:1.8">恢复选中的 <b>${n}</b> 个项目：回到<b>各自原来的运行方式</b>与定时节奏（不改变模式），10 秒内先各检查一次；已在启用中的不受影响。</div>`,
    ok: '确认恢复' },
  pause: { title: '批量暂停订阅',
    desc: n => `<div class="desc" style="line-height:1.8">暂停选中的 <b>${n}</b> 个项目：<b>不下载也不推送</b>，不再定时检查；已下载的文件全部保留，随时可重新订阅。</div>`,
    ok: '确认暂停' },
};
$$('#bulkBar [data-bulk]').forEach(btn => btn.addEventListener('click', () => {
  const ids = [...S.sel];
  const act = btn.dataset.bulk;
  const meta = BULK_ACTIONS[act];
  if (!ids.length || !meta) return;
  confirmFileAction(meta.title, meta.desc(ids.length), meta.ok, async () => {
    const r = await api('/bulk', { method: 'POST', body: JSON.stringify({ ids, action: act }) });
    toast(`已更新 ${r.affected || 0} 个项目`, 'ok');
    exitMulti();
    setTimeout(refresh, 600);
  });
}));

// 手机长按卡片（带转圈进度反馈）进入多选并选中该卡片；多选模式下再长按转满一圈退出多选。
// 按住 0.5s 才出环，出环后再转 0.5s（累计 1s）触发；中途松手/滑动取消，防误触。
const LP_HOLD_MS = 500;   // 按住多久才出现转圈
const LP_FILL_MS = 500;   // 圈转满所需时间（出圈后再 0.5s 触发）
let lpRAF = 0, lpTimer = 0, lpCard = null, lpPending = null, lpJustDone = false;

function lpRingRemove() {
  if (lpTimer) { clearTimeout(lpTimer); lpTimer = 0; }
  lpPending = null;
  if (lpRAF) { cancelAnimationFrame(lpRAF); lpRAF = 0; }
  if (lpCard) {
    lpCard.classList.remove('lp-pressing');
    const r = lpCard.querySelector('.lp-ring');
    if (r) r.remove();
    lpCard = null;
  }
}

function lpRingStart(card) {
  lpRingRemove();
  lpCard = card;
  card.classList.add('lp-pressing');
  const el = document.createElement('div');
  el.className = 'lp-ring';
  el.innerHTML = '<svg viewBox="0 0 48 48"><circle class="lp-bg" cx="24" cy="24" r="20"/><circle class="lp-fg" cx="24" cy="24" r="20"/></svg>';
  card.appendChild(el);
  const fg = el.querySelector('.lp-fg');
  const C = 2 * Math.PI * 20;
  fg.style.strokeDasharray = C;
  fg.style.strokeDashoffset = C;
  const t0 = performance.now();
  const step = t => {
    const k = Math.min(1, (t - t0) / LP_FILL_MS);
    fg.style.strokeDashoffset = C * (1 - k);
    if (k >= 1) {
      lpRingRemove();
      lpJustDone = true;
      if (S.multiMode) {
        exitMulti();
      } else {
        enterMulti();
        S.sel.add(Number(card.dataset.id));
        updateMultiUI();
      }
      if (navigator.vibrate) navigator.vibrate(30);
      setTimeout(() => { lpJustDone = false; }, 400);
      return;
    }
    lpRAF = requestAnimationFrame(step);
  };
  lpRAF = requestAnimationFrame(step);
}

const viewProj = $('#view-projects');
let lpStartX = 0, lpStartY = 0;
viewProj.addEventListener('touchstart', e => {
  const card = e.target.closest('.proj');
  if (!card || card.classList.contains('once')) return;
  if (e.target.closest('button, a, input, label, select')) return;  // 按在按钮上不算长按
  if (card.querySelector('.lp-ring') || lpTimer || lpPending) return;
  const t = e.touches && e.touches[0];
  if (t) { lpStartX = t.clientX; lpStartY = t.clientY; }
  // 先按住 0.5s 才出圈；提前松手或滑动都不出圈
  lpPending = card;
  lpTimer = setTimeout(() => {
    lpTimer = 0;
    if (!lpPending) return;
    const c = lpPending;
    lpPending = null;
    lpRingStart(c);
  }, LP_HOLD_MS);
}, { passive: true });
viewProj.addEventListener('touchend', lpRingRemove, { passive: true });
viewProj.addEventListener('touchcancel', lpRingRemove, { passive: true });
viewProj.addEventListener('touchmove', e => {
  const t = e.touches && e.touches[0];
  if (!t) return lpRingRemove();
  // 移动超过 10px 视为滑动，取消长按（手指轻微抖动不算）
  if (Math.abs(t.clientX - lpStartX) > 10 || Math.abs(t.clientY - lpStartY) > 10) lpRingRemove();
}, { passive: true });
// 长按是为了进多选，别让浏览器弹「选择 / 复制」菜单抢走手势
viewProj.addEventListener('contextmenu', e => {
  const card = e.target.closest('.proj');
  if (!card || card.classList.contains('once')) return;
  if (e.target.closest('input, textarea, a')) return;
  e.preventDefault();
});
// 兜底一：拦截选中行为的起点（CSS 在部分 Android WebView 里压不住子元素）
viewProj.addEventListener('selectstart', e => {
  if (e.target.closest('input, textarea, a')) return;
  e.preventDefault();
});
// 兜底二：万一已被浏览器抢先选中，立刻清空，避免文字一直高亮
document.addEventListener('selectionchange', () => {
  if (viewProj.classList.contains('hidden')) return;
  const ae = document.activeElement;
  if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA')) return;
  const sel = window.getSelection && window.getSelection();
  if (sel && !sel.isCollapsed) sel.removeAllRanges();
});
window.addEventListener('blur', lpRingRemove);

/* ---------------- 项目链接弹出菜单：锚定「链接」按钮正上方 ---------------- */
function closePlinkMenus() {
  document.querySelectorAll('.plink-menu').forEach(m => m.remove());
}
function copyToClipboard(text) {
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).catch(() => legacyCopy(text));
    return;
  }
  legacyCopy(text);  // 应用跑在 http://内网IP 上，非安全上下文，剪贴板 API 不可用，走降级
}
function legacyCopy(text) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.cssText = 'position:fixed;left:-9999px;top:0';
  document.body.appendChild(ta);
  ta.focus(); ta.select();
  try { document.execCommand('copy'); } catch (e) {}
  ta.remove();
}
function repoUrl(repo) {
  return /^https?:\/\//i.test(repo) ? repo : 'https://github.com/' + String(repo).replace(/^\/+/, '');
}
function togglePlinkMenu(btn, p) {
  const existed = document.querySelector('.plink-menu');
  closePlinkMenus();
  if (existed && existed.dataset.bid === btn.dataset.bid) return;  // 再点同一个按钮 = 收起
  const url = repoUrl(p.repo);
  const m = document.createElement('div');
  m.className = 'plink-menu';
  btn.dataset.bid = btn.dataset.bid || ('b' + Date.now() + Math.random().toString(36).slice(2, 6));
  m.dataset.bid = btn.dataset.bid;
  m.innerHTML = `
    <button class="plink-item" data-plink="copy">
      <span class="plink-ic"><svg width="15" height="15" viewBox="0 0 24 24"><rect x="8" y="8" width="12" height="12" rx="2" fill="none" stroke="#378ADD" stroke-width="1.8"/><path d="M16 8V6a2 2 0 00-2-2H6a2 2 0 00-2 2v8a2 2 0 002 2h2" fill="none" stroke="#378ADD" stroke-width="1.8"/></svg></span>
      复制链接
    </button>
    <button class="plink-item" data-plink="jump">
      <span class="plink-ic"><svg width="15" height="15" viewBox="0 0 24 24"><path d="M15 3h6v6" fill="none" stroke="#1D9E75" stroke-width="1.8"/><path d="M10 14L21 3" fill="none" stroke="#1D9E75" stroke-width="1.8"/><path d="M18 13v6a2 2 0 01-2 2H5a2 2 0 01-2-2V8a2 2 0 012-2h6" fill="none" stroke="#1D9E75" stroke-width="1.8"/></svg></span>
      跳转链接
    </button>`;
  document.body.appendChild(m);
  const r = btn.getBoundingClientRect();
  const mw = m.offsetWidth, mh = m.offsetHeight;
  let left = r.left + r.width / 2 - mw / 2;
  left = Math.max(8, Math.min(left, window.innerWidth - mw - 8));
  m.style.left = left + 'px';
  m.style.top = Math.max(8, r.top - mh - 9) + 'px';
  m.addEventListener('click', e => {
    const it = e.target.closest('[data-plink]');
    if (!it) return;
    closePlinkMenus();
    if (it.dataset.plink === 'copy') {
      copyToClipboard(url);
      toast('已复制项目链接', 'ok');
    } else {
      window.open(url, '_blank', 'noopener');
    }
  });
}
document.addEventListener('click', e => {
  if (e.target.closest('.plink-menu')) return;
  if (e.target.closest('button[data-act="plink"]')) return;  // 由 toggle 逻辑处理
  closePlinkMenus();
});
window.addEventListener('scroll', closePlinkMenus, { passive: true });


$('#view-projects').addEventListener('click', async e => {
  if (lpJustDone) return;  // 长按刚完成，吞掉随后这次 click，防止刚选中的卡片被反选
  const card = e.target.closest('.proj');
  if (!card) return;
  const id = Number(card.dataset.id);
  const plinkBtn0 = e.target.closest('button[data-act="plink"]');
  if (plinkBtn0) {
    const pp = S.state.projects.find(x => x.id === id);
    if (pp) togglePlinkMenu(plinkBtn0, pp);
    return;
  }
  if (S.multiMode) {
    // 多选模式：点卡片 = 切换选中；一次性任务不参与
    if (!card.classList.contains('once')) {
      if (S.sel.has(id)) S.sel.delete(id); else S.sel.add(id);
      updateMultiUI();
    }
    return;
  }
  const btn = e.target.closest('button[data-act]');
  const p = S.state.projects.find(x => x.id === id);
  if (!btn) return;
  const act = btn.dataset.act;
  // 启用/暂停的提示语按运行方式动态生成：只切开关，不改运行方式
  const modeDesc = m => m === 'silent' ? '发现新版本自动下载，不推送'
    : m === 'monitor' ? '发现新版本只推送通知，不下载'
    : '发现新版本自动推送并下载';
  try {
    if (act === 'toggle') {
      const enabling = !p.enabled;
      confirmFileAction(
        enabling ? '启用项目' : '暂停项目',
        `<div class="desc" style="line-height:1.8">${enabling
          ? `恢复定时检查，${modeDesc(p.mode)}。`
          : '暂停后不再定时检查、推送和下载，文件保留，可随时启用。'}</div>`,
        enabling ? '确认启用' : '确认暂停', async () => {
          btn.disabled = true;
          await api('/projects/' + id, { method: 'PUT', body: JSON.stringify({ enabled: enabling ? 1 : 0 }) });
          toast(enabling ? '已启用，恢复定时检查' : '已暂停，不再定时检查（已有文件保留）', 'ok');
          refresh();
        }, 'primary');
    } else if (act === 'check') {
      confirmFileAction('立即检查',
        '<div class="desc" style="line-height:1.8">立即联网检查新版本，发现后按当前方式推送或下载。</div>',
        '开始检查', async () => {
          await api('/projects/' + id + '/check', { method: 'POST' });
          toast('已加入检查队列', 'ok');
          setTimeout(refresh, 600);
        }, 'primary');
    } else if (act === 'releases') {
      // 只读展示类按钮不弹确认，直接打开
      await openProjectFiles(id);
    } else if (act === 'plogs') {
      openProjectChangelog(p);
    } else if (act === 'cleanup') {
      const d = await api('/projects/' + id + '/cleanup?dry_run=1', { method: 'POST' });
      if (d.skipped) { toast('仅推送模式没有文件可清理', 'ok'); return; }
      confirmFileAction('清理旧版本',
        `<div class="desc" style="line-height:1.8">删除旧版本文件，只留最新 ${d.keep} 个版本${d.removed ? `，释放 ${size(d.bytes)}` : '，当前没有超出保留数量的文件'}。</div>`,
        '确认清理', async () => {
          const r = await api('/projects/' + id + '/cleanup', { method: 'POST' });
          toast(r.removed ? '已清理 ' + r.removed + ' 个旧文件' : '无需清理，已在保留数量内', 'ok');
          refresh();
        });
    } else if (act === 'edit') {
      openProjectModal(p);
    } else if (act === 'del') {
      openDeleteModal(p);
    }
  } catch (err) { toast(err.message, 'err'); }
});

/* ---------------- 版本 / 文件弹窗（原「版本库」页面已并入项目卡片） ---------------- */
/* 概览「最近更新」点击下载：单个文件直接下；多个文件时提示去版本库里选 */
async function downloadRelease(rid, pid) {
  const d = S.state || {};
  const u = (d.updates || []).find(x => x.release_id === rid);
  const as = (u && u.assets) || [];
  if (!as.length) { toast('这个版本还没有下载到本地的文件', 'err'); return; }
  if (as.length > 1) {
    toast('该版本有 ' + as.length + ' 个文件，请到版本库中选择下载', 'warn');
    // 直接带上项目 id 打开版本弹窗，省得用户自己找
    setTimeout(() => openProjectFiles(pid), 700);
    return;
  }
  const a = as[0];
  if (await dlByTicket('/api/files/' + a.id, a.name || '')) toast('开始下载 ' + (a.name || ''), 'ok');
}

/* ---------------- 版本日志弹窗（GitHub Release 更新说明） ---------------- */
const normTag = t => (t || '').replace(/^v/i, '').toLowerCase();
// 轻量 Markdown 渲染：esc 之后把 ## 标题、*/- 列表、**粗体** 转成简单 HTML；
// 图片剥掉、链接只留文字（不在弹窗里跳外链），其余按普通段落
function mdLite(src) {
  const lines = esc(src || '').split(/\r?\n/);
  const out = [];
  let inList = false;
  const closeList = () => { if (inList) { out.push('</ul>'); inList = false; } };
  for (let raw of lines) {
    let l = raw.trim();
    if (!l) { closeList(); continue; }
    l = l.replace(/!\[[^\]]*\]\([^)]*\)/g, '');                       // 图片剥掉
    l = l.replace(/\[([^\]]+)\]\(([^)]+)\)/g, '$1');                  // 链接只留文字
    l = l.replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');                   // 粗体
    l = l.replace(/`([^`]+)`/g, '<code>$1</code>');                   // 行内代码
    if (!l) { closeList(); continue; }                                // 剥完图片后可能变空行
    const h = l.match(/^#{1,5}\s+(.*)$/);
    if (h) { closeList(); out.push('<div class="plg-h">' + h[1] + '</div>'); continue; }
    const li = l.match(/^[-*+]\s+(.*)$/);
    if (li) { if (!inList) { out.push('<ul>'); inList = true; } out.push('<li>' + li[1] + '</li>'); continue; }
    closeList();
    out.push('<p>' + l + '</p>');
  }
  closeList();
  return out.join('');
}

async function openProjectChangelog(p) {
  openModal('版本日志 · ' + p.name, '<div class="desc">加载中…</div>',
    '<button class="btn ghost" data-x-cancel>关闭</button>');
  $('#modalFoot').querySelector('[data-x-cancel]').onclick = closeModal;
  let rows;
  try { rows = (await api('/projects/' + p.id + '/releases?with_body=1&limit=20')).releases || []; }
  catch (e) { $('#modalBody').innerHTML = '<div class="plg-empty">加载失败：' + esc(e.message) + '</div>'; return; }
  if (!rows.length) {
    $('#modalBody').innerHTML = '<div class="plg-empty">这个项目还没有同步到任何版本记录</div>';
    return;
  }
  const latestKey = p.latest_tag ? normTag(p.latest_tag) : null;
  $('#modalBody').innerHTML = rows.map(r => {
    const isLatest = latestKey ? normTag(r.tag) === latestKey : false;
    // 正文首行若只是版本号（允许 ## 标题写法，与 tag 相同），跳过不重复显示
    let body = (r.body || '').trim();
    const lines = body.split('\n');
    const first = lines[0].trim().replace(/^#+\s*/, '');
    if (lines.length > 1 && /^v?\d+(\.\d+)*$/i.test(first) && normTag(first) === normTag(r.tag)) {
      body = lines.slice(1).join('\n').trim();
    }
    return `<div class="plg-group ${isLatest ? 'latest' : ''}">
      <div class="plg-head"><span class="plg-tag">${isLatest ? '<span class="plg-cur">●</span> ' : ''}${esc(r.tag)}</span>
        <span class="plg-time">${fmtTime(r.published_at)}</span></div>
      <div class="plg-body">${body ? mdLite(body) : '<p class="plg-none">（此版本没有更新说明）</p>'}</div>
      <button class="plg-toggle hidden">展开 ▾</button>
    </div>`;
  }).join('');
  // 溢出检测：只有超过 2 行的才显示「展开」按钮
  $$('#modalBody .plg-group').forEach(grp => {
    const body = grp.querySelector('.plg-body');
    if (body.scrollHeight > body.clientHeight + 2) {
      grp.classList.add('can-open');
      const btn = grp.querySelector('.plg-toggle');
      btn.classList.remove('hidden');
      btn.addEventListener('click', () => {
        const open = grp.classList.toggle('open');
        btn.textContent = open ? '收起 ▴' : '展开 ▾';
      });
    }
  });
}

// 概览版本标签：只展示当前这条 Release 的更新说明
function openReleaseLog(u) {
  if (!u) return;
  let body = (u.body || '').trim();
  const lines = body.split('\n');
  const first = (lines[0] || '').trim().replace(/^#+\s*/, '');
  if (lines.length > 1 && /^v?\d+(\.\d+)*$/i.test(first) && normTag(first) === normTag(u.tag)) {
    body = lines.slice(1).join('\n').trim();
  }
  openModal('版本日志 · ' + (u.project_name || '项目') + ' ' + (u.tag || ''),
    `<div class="plg-group latest plg-single">
      <div class="plg-head"><span class="plg-tag">${esc(u.tag || '—')}</span>
        <span class="plg-time">${fmtTime(u.published_at)}</span></div>
      <div class="plg-body">${body ? mdLite(body) : '<p class="plg-none">（此版本没有更新说明）</p>'}</div>
    </div>`,
    '<button class="btn ghost" data-x-cancel>关闭</button>', true);
  $('#modalFoot').querySelector('[data-x-cancel]').onclick = closeModal;
}

async function openProjectFiles(pid) {
  const p = ((S.state && S.state.projects) || []).find(x => x.id === pid);
  openModal('归档版本 · ' + (p ? p.name : ''), '<div class="desc">加载中…</div>', '', true);
  $('#modalTitle').dataset.pid = String(pid || '');
  try {
    const d = await api('/projects/' + pid + '/releases');
    const rows = d.releases || [];
    if ($('#modalMask').classList.contains('hidden')) return;  // 用户已关闭
    const monNote = p && p.mode === 'monitor'
      ? '<div class="desc" style="margin-bottom:10px">仅推送模式只通知不下载，不会有归档文件。</div>' : '';
    if (!rows.length) {
      $('#modalBody').innerHTML = monNote + '<div class="empty">还没有版本记录<br>点项目卡片的「立即检查」后，版本会出现在这里</div>';
      return;
    }
    // 归档语义：只显示有已下载文件的版本
    const arch = rows.map(r => ({ ...r, assets: (r.assets || []).filter(a => a.status === 'done') }))
                     .filter(r => r.assets.length);
    if (!arch.length) {
      $('#modalBody').innerHTML = monNote + '<div class="empty">还没有归档文件<br>检查到新版本并下载成功后，会出现在这里</div>';
      return;
    }
    const nFiles = arch.reduce((s, r) => s + r.assets.length, 0);
    const nBytes = arch.reduce((s, r) => s + r.assets.reduce((x, a) => x + (Number(a.size) || 0), 0), 0);
    const statLine = `<div class="desc" style="margin-bottom:10px">${arch.length} 个版本 · ${nFiles} 个文件 · 占用 ${size(nBytes)}</div>`;
    $('#modalBody').innerHTML = monNote + statLine + arch.map(r => {
      const vBytes = r.assets.reduce((x, a) => x + (Number(a.size) || 0), 0);
      return `<div class="rel open">
      <div class="rel-head">
        <span class="rel-tag">${esc(r.tag)}</span>
        ${r.is_prerelease ? '<span class="tag">预发布</span>' : ''}
        <span class="rel-date">${fmtTime(r.published_at)}</span>
        <button class="icon-btn danger" data-del-ver="${r.assets.map(a => a.id).join(',')}"
                data-del-tag="${esc(r.tag)}" data-del-n="${r.assets.length}" data-del-bytes="${vBytes}"
                title="删除该版本全部产物">
          <svg viewBox="0 0 24 24"><path d="M9 3h6l1 2h4v2H4V5h4l1-2zm-3 6h12l-1 11a2 2 0 01-2 2H7a2 2 0 01-2-2L4 9zm4 3v7h2v-7h-2zm4 0v7h2v-7h-2z"/></svg>
        </button>
      </div>
      <div class="rel-body">
        ${r.assets.map(a => `<div class="asset">
          <span class="asset-name">${esc(a.name)}</span>
          <span class="asset-size">${size(a.size)}</span>
          <span class="asset-ok">已下载</span>
          <button class="icon-btn" data-dl-asset="${a.id}" data-dl-name="${esc(a.name)}" title="下载">
            <svg viewBox="0 0 24 24"><path d="M11 3h2v11l4-4 1.4 1.4L12 18 5.6 11.4 7 10l4 4V3zM5 20h14v2H5z"/></svg>
          </button>
          <button class="icon-btn danger" data-del-file="${a.id}" data-del-name="${esc(a.name)}" title="删除文件">
            <svg viewBox="0 0 24 24"><path d="M9 3h6l1 2h4v2H4V5h4l1-2zm-3 6h12l-1 11a2 2 0 01-2 2H7a2 2 0 01-2-2L4 9zm4 3v7h2v-7h-2zm4 0v7h2v-7h-2z"/></svg>
          </button>
        </div>`).join('')}
      </div>
    </div>`;
    }).join('');
  } catch (e) { toast(e.message, 'err'); }
}

/* ---------------- 日志 ---------------- */
/* ---------------- 文件库：真实目录树（只读浏览 + 三个点菜单） ---------------- */
function fileNodeCount(nodes) {
  let c = 0;
  (nodes || []).forEach(n => { c += 1; if (n.dir) c += fileNodeCount(n.children); });
  return c;
}
/* 目录累计字节：接口一般已带，没带就自己递归算 */
function fileDirBytes(n) {
  if (typeof n.size === 'number' && n.size > 0) return n.size;
  let b = Number(n.size) || 0;
  (n.children || []).forEach(x => { b += x.dir ? fileDirBytes(x) : (Number(x.size) || 0); });
  return b;
}
/* 目录行右侧的摘要：N 项 · 12.3 MB */
function fileDirMeta(n) {
  const c = fileNodeCount(n.children);
  if (!c) return '<span class="fs-empty">空</span>';
  return `<span class="fs-count">${c} 项</span><i class="fs-dot">·</i>${size(fileDirBytes(n))}`;
}
/* 收集所有目录路径，「全部展开/收起」用 */
function fileDirPaths(nodes, out) {
  out = out || [];
  (nodes || []).forEach(n => { if (n.dir) { out.push(n.path); fileDirPaths(n.children, out); } });
  return out;
}
function fileAllOpen() {
  const dirs = fileDirPaths(S.fileTree ? S.fileTree.children : []);
  const searching = !!fileSearchKW();
  return dirs.length > 0 && dirs.every(p => (searching ? S.fileSearchClosed[p] !== true : S.fileOpen[p] !== false));
}
/* 按钮文案跟着树的状态走：全都开着就是「全部收起」，否则「全部展开」 */
function syncFileExpandBtn() {
  const b = $('#btnFilesExpand');
  if (!b) return;
  const dirs = fileDirPaths(S.fileTree ? S.fileTree.children : []);
  const searching = !!fileSearchKW();
  b.disabled = dirs.length === 0;
  b.title = searching ? '对搜索命中的层级执行展开 / 收起' : '一键展开或收起所有目录层级';
  const all = fileAllOpen();
  b.classList.toggle('is-open', all);
  const txt = $('#filesExpandText');
  if (txt) txt.textContent = all ? '全部收起' : '全部展开';
}
/* ---- 搜索 / 排序 ---- */
const FILE_SORTS = {
  name: (a, b) => a.name.localeCompare(b.name, 'zh-Hans-CN', { numeric: true }),
  time: (a, b) => (a.mtime || 0) - (b.mtime || 0),
  size: (a, b) => (a.size || 0) - (b.size || 0),
};
const FILE_SORT_ITEMS = [
  { value: 'name', text: '文件名称' },
  { value: 'time', text: '修改时间' },
  { value: 'size', text: '文件大小' },
];
function fileCompare(a, b) {
  // 目录永远排在同级的文件前面，再各自按所选规则排
  if (!!a.dir !== !!b.dir) return a.dir ? -1 : 1;
  const f = FILE_SORTS[S.fileSort] || FILE_SORTS.name;
  const dir = S.fileSortDir === 'desc' ? -1 : 1;
  return (f(a, b) * dir) || a.name.localeCompare(b.name, 'zh-Hans-CN', { numeric: true });
}
/* 递归排序；顺手浅拷贝，别把原始树改乱 */
function sortFileNodes(nodes) {
  return (nodes || [])
    .map(n => (n.dir ? Object.assign({}, n, { children: sortFileNodes(n.children) }) : n))
    .sort(fileCompare);
}
/* 关键字过滤：目录名自身命中就整棵保留，否则只留含命中子孙的目录 */
function filterFileNodes(nodes, kw) {
  const out = [];
  (nodes || []).forEach(n => {
    if (!n.dir) { if (n.name.toLowerCase().includes(kw)) out.push(n); return; }
    const selfHit = n.name.toLowerCase().includes(kw);
    const kids = selfHit ? (n.children || []) : filterFileNodes(n.children, kw);
    if (selfHit || kids.length) out.push(Object.assign({}, n, { children: kids }));
  });
  return out;
}
function fileLeafCount(nodes) {
  let c = 0;
  (nodes || []).forEach(n => { c += n.dir ? fileLeafCount(n.children) : 1; });
  return c;
}
/* 搜索时强制展开，否则命中的文件藏在收起的目录里看不见 */
function fileSearchKW() { return (S.fileSearch || '').trim().toLowerCase(); }
/* 名字里命中的关键字标黄；不搜索时原样转义输出 */
function fileHL(name, kw) {
  if (!kw) return esc(name);
  const low = name.toLowerCase();
  if (low.length !== name.length) return esc(name);  // 极少数大小写转换会变长度，直接不标
  let i = 0, from = 0, out = '';
  while ((i = low.indexOf(kw, i)) !== -1) {
    out += esc(name.slice(from, i)) + '<mark class="hl">' + esc(name.slice(i, i + kw.length)) + '</mark>';
    i += kw.length;
    from = i;
  }
  return out + esc(name.slice(from));
}
function fileHidden(n) {
  const forceOpen = !!fileSearchKW();
  // 搜索时默认全部展开（否则命中的文件藏在收起的目录里），但用户手动点收起的层级要尊重
  const h = x => (forceOpen ? S.fileSearchClosed[x.path] === true : S.fileOpen[x.path] === false);
  return `<div class="file-node ${n.dir ? 'is-dir' : ''}">
      <div class="file-row">
        <button class="file-caret ${n.dir ? (h(n) ? 'collapsed' : 'open') : 'leaf'}" data-file-toggle="${esc(n.path)}" ${n.dir ? '' : 'disabled'}>${n.dir
          ? '<svg class="caret-ic" viewBox="0 0 24 24"><path d="M9.5 5.5l6.5 6.5-6.5 6.5"/></svg>' : ''}</button>
        <span class="file-ic">${n.dir
          ? '<svg class="line-ic" viewBox="0 0 24 24"><path d="M3.5 7.5a2 2 0 012-2h4l2 2.5h7a2 2 0 012 2v8a2 2 0 01-2 2h-13a2 2 0 01-2-2v-10.5z"/></svg>'
          : '<svg class="line-ic" viewBox="0 0 24 24"><path d="M6 3h8l4 4v14H6V3zm8 0v4h4"/></svg>'}</span>
        <span class="file-name" title="${esc(n.path)}">${fileHL(n.name, fileSearchKW())}</span>
        <span class="file-size">${n.dir ? fileDirMeta(n) : size(n.size)}</span>
        <span class="file-date">${fmtTime(n.mtime, true)}</span>
        <button class="icon-btn file-more" data-file-more="${esc(n.path)}" data-file-name="${esc(n.name)}" data-file-dir="${n.dir ? 1 : 0}" data-file-pid="${n.pid || 0}" title="操作">
          <svg viewBox="0 0 24 24"><circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/></svg>
        </button>
      </div>
      ${n.dir && !h(n) && (n.children || []).length ? `<div class="file-children">${n.children.map(fileHidden).join('')}</div>` : ''}
    </div>`;
}
function syncFileSortUI() {
  const lb = $('#ddFileSort .dd-label');
  const it = FILE_SORT_ITEMS.find(x => x.value === S.fileSort);
  if (lb && it) lb.textContent = it.text;
  const b = $('#btnFileSortDir');
  if (b) {
    const asc = S.fileSortDir !== 'desc';
    b.innerHTML = DIR_ICON[asc ? 'asc' : 'desc'];
    b.title = asc ? '当前升序，点击改为降序' : '当前降序，点击改为升序';
  }
}
function renderFiles() {
  const box = $('#fileTree');
  if (!box) return;
  const t = S.fileTree;
  if (!t) { box.innerHTML = '<div class="desc">加载中…</div>'; return; }
  $('#filesRoot').textContent = '下载目录：' + (t.root || '');
  const kw = fileSearchKW();
  let kids = t.children || [];
  if (kw) kids = filterFileNodes(kids, kw);
  kids = sortFileNodes(kids);
  const matched = $('#filesMatched');
  if (matched) {
    matched.classList.toggle('hidden', !kw);
    if (kw) matched.textContent = '匹配 ' + fileLeafCount(kids) + ' 个文件';
  }
  box.innerHTML = kids.length ? kids.map(fileHidden).join('')
    : (kw ? `<div class="empty">没有匹配「${esc(S.fileSearch.trim())}」的文件或目录</div>`
          : '<div class="empty">下载目录里还没有文件<br>订阅命中版本后会自动下载到这里</div>');
  syncFileExpandBtn();
  syncFileSortUI();
  closeFileMenu();
}
async function loadFileTree() {
  try {
    const d = await api('/files/tree');
    S.fileTree = d;
    // 第一次进文件库：默认全部收起，只露出顶层项目，避免一进来铺满整屏
    if (!S.fileInit) {
      S.fileInit = true;
      S.fileOpen = {};
      fileDirPaths(d.children || []).forEach(p => { S.fileOpen[p] = false; });
    }
    renderFiles();
  } catch (e) { toast(e.message, 'err'); }
}
function closeFileMenu() {
  const m = $('#fileMenu');
  if (m) m.classList.add('hidden');
  hideFileTip();
}
/* 三点菜单的悬浮说明：贴着菜单弹出，鼠标移开即消失 */
function fileTipEl() {
  let t = document.getElementById('fileTip');
  if (!t) {
    t = document.createElement('div');
    t.id = 'fileTip';
    t.className = 'file-tip';
    document.body.appendChild(t);
  }
  return t;
}
function showFileTip(btn, text) {
  if (!text) return;
  const t = fileTipEl();
  t.textContent = text;
  t.classList.add('show');
  const r = btn.getBoundingClientRect();
  const w = t.offsetWidth, h = t.offsetHeight;
  let left = r.left - w - 10;                                     // 优先弹在菜单左侧
  if (left < 8) left = Math.min(r.right + 10, window.innerWidth - w - 8);
  const top = Math.max(8, Math.min(r.top + (r.height - h) / 2, window.innerHeight - h - 8));
  t.style.left = left + 'px';
  t.style.top = top + 'px';
}
function hideFileTip() {
  const t = document.getElementById('fileTip');
  if (t) t.classList.remove('show');
}
function openFileMenu(btn) {
  const path = btn.dataset.fileMore;
  const name = btn.dataset.fileName;
  const isDir = btn.dataset.fileDir === '1';
  const pid = Number(btn.dataset.filePid || 0);
  let m = $('#fileMenu');
  if (!m) {
    m = document.createElement('div');
    m.id = 'fileMenu';
    m.className = 'file-menu hidden';
    document.body.appendChild(m);
    document.addEventListener('click', e => {
      if (!e.target.closest('#fileMenu') && !e.target.closest('.file-more')) closeFileMenu();
    });
    // 滚动/缩放时气泡会飘，直接收掉
    window.addEventListener('scroll', hideFileTip, true);
    window.addEventListener('resize', hideFileTip);
  }
  m.innerHTML = `
    <button data-fa="del-file" data-path="${esc(path)}" data-name="${esc(name)}" data-dir="${isDir ? 1 : 0}"
      data-tip="只移除磁盘上的文件，已跟踪的项目不变；命中订阅规则的之后还会再次下载。">仅删除</button>
    ${pid ? `<button data-fa="pause" data-pid="${pid}"
      data-tip="暂停后不再自动检查这个项目的更新，已下载的文件保留。">暂停订阅</button>
    <button data-fa="manage" data-pid="${pid}"
      data-tip="改订阅规则（改完才不会重复下载），也可以在这里清理旧版本。">订阅管理</button>
    <button data-fa="del-proj" data-pid="${pid}" data-name="${esc(name)}" class="danger"
      data-tip="删除整个订阅，连同已下载的文件一起移除。">删除订阅</button>` : ''}`;
  m.classList.remove('hidden');
  // 先量出实际尺寸，再摆位置：靠右、靠底时自动往里收/往上翻
  const r = btn.getBoundingClientRect();
  const w = m.offsetWidth || 160, h = m.offsetHeight || 140;
  let left = Math.min(r.right - w, window.innerWidth - w - 8);
  let top = r.bottom + 4;
  if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 4);
  m.style.left = Math.max(8, left) + 'px';
  m.style.top = top + 'px';
  // 悬停按钮显示提示，移开就收起
  m.querySelectorAll('button[data-tip]').forEach(b => {
    b.addEventListener('mouseenter', () => showFileTip(b, b.dataset.tip));
    b.addEventListener('mouseleave', hideFileTip);
    b.addEventListener('mousedown', hideFileTip);
  });
}
async function confirmFileAction(title, body, okText, onOk, okClass = 'danger') {
  const foot = `<button class="btn ghost" data-confirm-cancel>取消</button><button class="btn ${okClass}" data-confirm-ok>${okText}</button>`;
  openModal(title, body, foot);
  $('#modalFoot').querySelector('[data-confirm-cancel]').onclick = closeModal;
  $('#modalFoot').querySelector('[data-confirm-ok]').onclick = async () => {
    try { await onOk(); closeModal(); } catch (e) { toast(e.message, 'err'); }
  };
}
$('#btnFilesExpand').addEventListener('click', () => {
  const dirs = fileDirPaths(S.fileTree ? S.fileTree.children : []);
  if (!dirs.length) return;
  const allOpen = fileAllOpen();
  if (fileSearchKW()) {
    S.fileSearchClosed = {};
    if (allOpen) dirs.forEach(p => { S.fileSearchClosed[p] = true; });
  } else {
    S.fileOpen = {};
    if (allOpen) dirs.forEach(p => { S.fileOpen[p] = false; });
  }
  renderFiles();
});
$('#btnFilesRefresh').addEventListener('click', loadFileTree);

/* ---- 文件库搜索 / 排序 ---- */
let fileSearchTimer = null;
function applyFileSearch(v) {
  const next = (v || '').trim().toLowerCase();
  if (next !== fileSearchKW()) S.fileSearchClosed = {};   // 换了关键字就重置「收起」记录
  S.fileSearch = v;
  const clr = $('#fileSearchClear');
  if (clr) clr.classList.toggle('hidden', !v);
  renderFiles();
}
(() => {
  const input = $('#fileSearch');
  if (input) {
    input.addEventListener('input', () => {
      const clr = $('#fileSearchClear');
      if (clr) clr.classList.toggle('hidden', !input.value);
      clearTimeout(fileSearchTimer);
      fileSearchTimer = setTimeout(() => applyFileSearch(input.value), 150);
    });
    input.addEventListener('keydown', e => {
      if (e.key === 'Escape') { input.value = ''; clearTimeout(fileSearchTimer); applyFileSearch(''); }
    });
  }
  const clr = $('#fileSearchClear');
  if (clr) clr.addEventListener('click', () => {
    const input = $('#fileSearch');
    if (input) { input.value = ''; input.focus(); }
    clearTimeout(fileSearchTimer);
    applyFileSearch('');
  });
  buildDD($('#ddFileSort'), () => FILE_SORT_ITEMS, () => S.fileSort, v => {
    S.fileSort = v;
    try { localStorage.setItem('guf_fsort', S.fileSort); } catch (_) {}
    renderFiles();
  });
  $('#btnFileSortDir').addEventListener('click', e => {
    e.stopPropagation();
    S.fileSortDir = S.fileSortDir === 'desc' ? 'asc' : 'desc';
    try { localStorage.setItem('guf_fsortdir', S.fileSortDir); } catch (_) {}
    syncFileSortUI();
    renderFiles();
  });
})();
$('#fileTree').addEventListener('click', async e => {
  const tog = e.target.closest('[data-file-toggle]');
  if (tog && !tog.disabled) {
    const p = tog.dataset.fileToggle;
    if (fileSearchKW()) S.fileSearchClosed[p] = S.fileSearchClosed[p] !== true;
    else S.fileOpen[p] = S.fileOpen[p] === false;
    renderFiles();
    return;
  }
  const more = e.target.closest('[data-file-more]');
  if (more) { openFileMenu(more); return; }
});
document.addEventListener('click', async e => {
  const b = e.target.closest('#fileMenu [data-fa]');
  if (!b) return;
  e.preventDefault();
  closeFileMenu();
  const act = b.dataset.fa;
  if (act === 'del-file') {
    const path = b.dataset.path, name = b.dataset.name, isDir = b.dataset.dir === '1';
    await confirmFileAction('确认删除',
      `<div class="desc">将删除 ${isDir ? '目录' : '文件'}：<b>${esc(name)}</b><br>若触发订阅规则，还会再次下载；不想再下载请到「项目库」修改订阅。</div>`,
      '确认删除', async () => {
        await api('/files/path?path=' + encodeURIComponent(path), { method: 'DELETE' });
        toast('已删除：' + name, 'ok');
        await loadFileTree();
        refresh();
      });
  } else if (act === 'pause') {
    const pid = Number(b.dataset.pid);
    const p = (S.state.projects || []).find(x => x.id === pid);
    if (!p) return;
    await api('/projects/' + pid, { method: 'PUT', body: JSON.stringify({ enabled: 0 }) });
    toast('已暂停订阅：' + p.name, 'ok');
    refresh();
  } else if (act === 'manage') {
    const pid = Number(b.dataset.pid);
    const p = (S.state.projects || []).find(x => x.id === pid);
    if (p) openProjectModal(p);
  } else if (act === 'del-proj') {
    const pid = Number(b.dataset.pid);
    await confirmFileAction('确认删除订阅',
      '<div class="desc">将完全删除该项目及其所有文件和记录，项目库中不再显示。<b>此操作不可恢复。</b></div>',
      '确认删除', async () => {
        await api('/projects/' + pid, { method: 'DELETE' });
        toast('已删除订阅', 'ok');
        await loadFileTree();
        refresh();
      });
  }
});

function syncLogJump() {
  const el = $('#logFull');
  const top = el.scrollTop;
  const max = el.scrollHeight - el.clientHeight;
  $('#btnLogTop').disabled = top <= 2;
  $('#btnLogEnd').disabled = max <= 2 || top >= max - 2;
}
function renderLogs() {
  const d = S.state; if (!d) return;
  let logs = d.logs || [];
  if (S.logFilter !== 'all') logs = logs.filter(l => l.level === S.logFilter);
  const el = $('#logFull');
  // 没有新日志就不重画，免得正在翻日志时被拉回顶部
  const sig = S.logFilter + '|' + logs.length + '|' + (logs[0] ? logs[0].id : 0);
  if (sig === S.logSig) { syncLogJump(); return; }
  const first = !S.logSig;
  const prevTop = el.scrollTop;
  const prevH = el.scrollHeight;
  S.logSig = sig;
  el.innerHTML = logHtml(logs, false);
  // 新日志插在最上面：把滚动位置补上新增高度，正在看的那几行不会被顶走
  el.scrollTop = first ? 0 : prevTop + (el.scrollHeight - prevH);
  syncLogJump();
}
$('#logFilter').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  $$('#logFilter button').forEach(x => x.classList.toggle('active', x === b));
  S.logFilter = b.dataset.l;
  $('#logFull').scrollTop = 0;
  S.logSig = '';
  renderLogs();
});
/* 导出完整日志：服务端输出全部记录、按时间正序，浏览器存到自己的下载目录 */
async function exportLogs() {
  if (await dlByTicket('/api/logs/export')) toast('正在导出完整日志 TXT…', 'ok');
}
$('#btnLogExport').addEventListener('click', exportLogs);
$('#btnLogTop').addEventListener('click', () => {
  $('#logFull').scrollTop = 0;          // 最新在最上面
  syncLogJump();
});
$('#btnLogEnd').addEventListener('click', () => {
  const el = $('#logFull');
  el.scrollTop = el.scrollHeight;       // 最早在最下面
  syncLogJump();
});
$('#logFull').addEventListener('scroll', syncLogJump, { passive: true });
window.addEventListener('resize', syncLogJump);

/* ---------------- 设置 ---------------- */
let settingsDirty = false;
// 通知渠道统一卡：所有通知方式进一个下拉框，勾选框控制当前渠道开关
const CH_LIST = ['feishu', 'wecom', 'dingtalk', 'ntfy', 'gotify', 'bark'];
const CH_NAME = { feishu: '飞书机器人', wecom: '企业微信机器人', dingtalk: '钉钉机器人', ntfy: 'ntfy', gotify: 'Gotify', bark: 'Bark（iPhone 推送）' };
let CH_ON = null;           // 各渠道启用状态快照（下拉菜单勾选实时更新，保存时全部写回）
let CH_CFG = null;          // 各渠道是否已配置了 Webhook（清除按钮显隐用）
let CH_CUR = 'feishu';      // 当前下拉选中的渠道（决定下方显示哪家的配置）
// 通知预览的假数据：可编辑预览框里显示这些示例值，保存时 unfillTpl 换回 {占位符}。
// count 的示例值太短（'1'），回填会误伤正文里的数字，所以不参与回退（标签插入的是占位符本身）。
const TPL_SAMPLE = { project: 'v2rayNG', repo: '2dust/v2rayNG', tag: '2.3.15',
  size: '24.7 MB', date: '2026-11-28 20:34', count: '1',
  files: 'v2rayNG_2.3.15-fdroid_arm64-v8a.apk' };
const FAKE_NOTES = '- 修复下载失败\n- 新增版本记录';
const TPL_UNFILL_KEYS = Object.keys(TPL_SAMPLE).filter(k => k !== 'count')
  .sort((a, b) => TPL_SAMPLE[b].length - TPL_SAMPLE[a].length);   // 长的先换，避免文件名里的版本号被拆换
function unfillTpl(txt) {
  let out = String(txt || '');
  out = out.split(FAKE_NOTES).join('{changelog}');
  TPL_UNFILL_KEYS.forEach(k => { out = out.split(TPL_SAMPLE[k]).join('{' + k + '}'); });
  return out;
}
function renderSettings() {
  const d = S.state; if (!d) return;
  const s = d.settings;
  const authHours = Number(s.auth_session_hours || 0);
  CH_ON = {
    feishu: s.ch_feishu_enabled !== '0',
    wecom: s.ch_wecom_enabled === '1',
    dingtalk: s.ch_dingtalk_enabled === '1',
    ntfy: s.ch_ntfy_enabled === '1',
    gotify: s.ch_gotify_enabled === '1',
    bark: s.ch_bark_enabled === '1',
  };
  CH_CFG = { feishu: s.feishu_webhook_set, wecom: s.wecom_webhook_set,
    dingtalk: s.dingtalk_webhook_set, ntfy: s.ntfy_url_set, gotify: s.gotify_url_set,
    bark: s.bark_key_set };
  // 初始选中「已启用且已配置」的渠道，否则退到已配置的，再否则飞书
  const chInit = CH_LIST.find(t => CH_ON[t] && CH_CFG[t]) || CH_LIST.find(t => CH_CFG[t]) || 'feishu';
  CH_CUR = chInit;
  $('#settingsGrid').innerHTML = `
    <div class="panel span-full"><div class="panel-head"><h2>偏好设置</h2><span class="hint">改动后在底部统一保存</span></div>
      <div class="panel-body form">
        <div class="sub-head">下载通道 <span class="hint">三选一</span></div>
        <div class="field">
          <div class="seg ch-seg" id="setChannel">
            <button data-ch="direct">直连</button>
            <button data-ch="proxy">代理</button>
            <button data-ch="mirror">国内加速</button>
          </div>
          <div class="desc" id="channelDesc"></div>
        </div>
        <div class="field ch-pane" data-pane="proxy">
          <label>代理地址</label>
          <div class="inline">
            <input class="input" id="setProxy" value="${esc(s.global_proxy)}" placeholder="http://127.0.0.1:7890">
            <button class="btn ghost" id="btnTestProxy">测试</button>
          </div>
          <div class="desc">填 HTTP 混合端口即可（Clash 默认 7890）；不支持 socks5，请用代理软件给的 HTTP 端口。项目里单独填的代理始终优先于这里。</div>
        </div>
        <div class="field ch-pane" data-pane="mirror">
          <label>加速前缀</label>
          <textarea class="input" id="setMirrorPrefixes" rows="3" spellcheck="false" placeholder="https://gh-proxy.com/" style="margin-top:2px;height:70px;resize:vertical">${esc(s.mirror_prefixes || '')}</textarea>
          <div class="chips" style="margin-top:8px">
            <span class="chip act" data-mirror="https://gh-proxy.com/">+ gh-proxy.com</span>
            <span class="chip act" data-mirror="https://ghfast.top/">+ ghfast.top</span>
            <span class="chip act" data-mirror="https://ghproxy.net/">+ ghproxy.net</span>
            <span class="chip act" id="btnTestMirror">测试</span>
          </div>
          <div class="desc">一行一个，「前缀 + 原始 URL」拼接。下载前自动测速择优，失败自动换下一个；前缀全都不行或速度太慢（30 秒平均低于 64KB/s）自动切换代理；已下载的部分会断点续传。</div>
        </div>
        <div class="field">
          <label>GitHub Token</label>
          <div class="inline">
            <input class="input" id="setGHToken" type="password" placeholder="${s.github_token_set ? '已设置，留空则不修改' : '可选，提升 API 限额到 5000 次/小时'}">
          </div>
          <div class="desc">未登录时 GitHub API 每小时仅 60 次；项目多或间隔短时建议填写。</div>
        </div>
        <div class="sub-head">调度与留存</div>
        <div class="grid2">
          <div class="field"><label>轮询间隔（小时）</label>
            <input class="input" id="setPoll" type="number" min="0.1" step="0.5" value="${esc(s.poll_interval_hours)}">
            <div class="desc">统一拉取更新的周期</div></div>
          <div class="field"><label>清理间隔（小时）</label>
            <input class="input" id="setClean" type="number" min="0.1" step="1" value="${esc(s.cleanup_interval_hours)}">
            <div class="desc">定期删除超出保留数的旧版本</div></div>
          <div class="field"><label>默认保留版本数</label>
            <input class="input" id="setKeep" type="number" min="1" max="50" step="1" value="${esc(s.keep_versions)}">
            <div class="desc">项目未单独设置时生效</div></div>
          <div class="field"><label>并发下载数</label>
            <input class="input" id="setConc" type="number" min="1" max="8" step="1" value="${esc(s.max_concurrent)}">
            <div class="desc">同时检查/下载的项目数量</div></div>
          <div class="field span2"><label>下载目录</label>
            <div class="inline">
              <input class="input" id="setDownloadRoot" value="" spellcheck="false" placeholder="当前保存在：${esc(s.download_root)}">
              <button class="btn ghost" id="btnResetDlRoot" type="button" ${s.download_root_manual === '1' ? '' : 'hidden'}>恢复默认</button>
            </div>
            <div class="desc">灰字就是现在实际保存的位置，<b>留空＝不修改</b>，直接保存即可。要换到别的盘或共享文件夹，填新的绝对路径再保存，已下载文件会整体搬过去（需先在「应用设置→ 访问权限」给应用读写权限，Docker 版填容器内路径）。想回到默认目录点「恢复默认」。</div></div>
        </div>
        <div class="grid2">
          <div class="field"><label>文件存放方式</label>
            <select class="select" id="setLayout" style="width:100%">
              <option value="by_project" ${(s.storage_layout || 'by_project') === 'by_project' ? 'selected' : ''}>按项目 / 版本分目录</option>
              <option value="flat" ${s.storage_layout === 'flat' ? 'selected' : ''}>全部平铺到根目录</option>
            </select>
            <div class="desc">切换后保存，会立刻把已下载文件搬到新位置；目录名只取仓库名，不带作者前缀</div></div>
          <div class="field"><label>目录结构预览</label>
            <div class="path-preview" id="layoutPreview"></div>
            <div class="desc">重启/清理都不会改动这个结构</div></div>
        </div>
        <div class="sub-head">日志留存 <span class="hint" id="logUsage"></span></div>
        <div class="grid2">
          <div class="field"><label>日志体积上限（MB）</label>
            <input class="input" id="setLogMb" type="number" min="0" step="1" value="${esc(s.log_max_mb)}">
            <div class="desc">超过上限就从最老的开始删，填 0 表示不限</div></div>
          <div class="field"><label>日志保留天数</label>
            <input class="input" id="setLogDays" type="number" min="0" step="1" value="${esc(s.log_max_days)}">
            <div class="desc">按时间裁剪，填 0 表示不限；两项谁先到按谁裁</div></div>
        </div>
        <div class="sub-head">通知 · 推送渠道 <span class="hint">多开多推，互不影响</span></div>
        <div class="nt-grid">
        <div class="nt-block">
          <div class="nt-head">
            <span style="display:flex;gap:8px;align-items:center">
              <label class="switch" style="margin:0"><input type="checkbox" id="chSelOn" ${CH_ON[chInit] ? 'checked' : ''}></label>
              <div class="chsel" id="chsel">
                <button type="button" class="input chsel-btn" id="chselBtn"><span id="chselCur">${CH_NAME[chInit]}</span><span class="chsel-caret">▾</span></button>
                <div class="chsel-menu hidden" id="chselMenu">
                  ${CH_LIST.map(t => `
                  <div class="chsel-item${chInit === t ? ' active' : ''}" data-sel="${t}">
                    <input type="checkbox" data-en="${t}" ${CH_ON[t] ? 'checked' : ''}>
                    <span>${CH_NAME[t]}</span>
                    <span class="chsel-on${CH_ON[t] ? '' : ' hidden'}">已启用</span>
                  </div>`).join('')}
                </div>
              </div>
            </span>
            <button class="btn small" data-ntest="${chInit}">测试</button>
          </div>
          <div class="chc-pane${chInit === 'feishu' ? '' : ' hidden'}" data-cc="feishu">
            <div class="grid2">
              <div class="field"><label>机器人 Webhook</label>
                <input class="input" id="setFeishu" placeholder="${s.feishu_webhook_set ? '已配置（' + esc(s.feishu_webhook_hint) + '），留空不修改' : 'https://open.feishu.cn/open-apis/bot/v2/hook/xxxxxxxx'}"></div>
              <div class="field"><label>加签密钥（可选）</label>
                <input class="input" id="setFeishuSecret" type="password" placeholder="${s.feishu_secret_set ? '已设置，留空不修改' : '机器人开启「签名校验」时填这里'}"></div>
            </div>
            <div class="desc">飞书群 → 群机器人，复制 Webhook 地址。</div>
          </div>
          <div class="chc-pane${chInit === 'wecom' ? '' : ' hidden'}" data-cc="wecom">
            <div class="field"><label>机器人 Webhook</label>
              <input class="input" id="setWecomWebhook" placeholder="${s.wecom_webhook_set ? '已配置（' + esc(s.wecom_webhook_hint) + '），留空不修改' : 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxxxxx'}"></div>
            <div class="desc">企业微信群 → 添加群机器人，复制 Webhook 地址。</div>
          </div>
          <div class="chc-pane${chInit === 'dingtalk' ? '' : ' hidden'}" data-cc="dingtalk">
            <div class="grid2">
              <div class="field"><label>机器人 Webhook</label>
                <input class="input" id="setDingWebhook" placeholder="${s.dingtalk_webhook_set ? '已配置（' + esc(s.dingtalk_webhook_hint) + '），留空不修改' : 'https://oapi.dingtalk.com/robot/send?access_token=xxxxxx'}"></div>
              <div class="field"><label>加签密钥（可选）</label>
                <input class="input" id="setDingSecret" type="password" placeholder="${s.dingtalk_secret_set ? '已设置，留空不修改' : 'SEC 开头；安全设置选「加签」时填'}"></div>
            </div>
            <div class="desc">钉钉群 → 自定义机器人，复制 Webhook 地址。</div>
          </div>
          <div class="chc-pane${chInit === 'ntfy' ? '' : ' hidden'}" data-cc="ntfy">
            <div class="field"><label>主题地址</label>
              <input class="input" id="setNtfyUrl" placeholder="${s.ntfy_url_set ? '已配置（' + esc(s.ntfy_url_hint) + '），留空不修改' : 'https://ntfy.sh/你的topic'}"></div>
            <div class="desc">手机 App 订阅同一 topic，填完整主题地址。</div>
          </div>
          <div class="chc-pane${chInit === 'gotify' ? '' : ' hidden'}" data-cc="gotify">
            <div class="field"><label>推送地址（含 token）</label>
              <input class="input" id="setGotifyUrl" placeholder="${s.gotify_url_set ? '已配置（' + esc(s.gotify_url_hint) + '），留空不修改' : 'https://gotify.example.com/message?token=xxxxxx'}"></div>
            <div class="desc">Gotify → Apps，复制带 token 的推送地址。</div>
          </div>
          <div class="chc-pane${chInit === 'bark' ? '' : ' hidden'}" data-cc="bark">
            <div class="grid2">
              <div class="field"><label>服务器</label>
                <input class="input" id="setBarkServer" value="${esc(s.bark_server || 'https://api.day.app')}" placeholder="https://api.day.app"></div>
              <div class="field"><label>Device Key</label>
                <input class="input" id="setBarkKey" type="password" placeholder="${s.bark_key_set ? '已配置（' + esc(s.bark_key_hint) + '），留空不修改' : '打开 Bark App，复制推送 URL 末段那串'}"></div>
            </div>
            <div class="desc">Bark App 复制推送 URL 里的 key；正文自动降级纯文本。</div>
          </div>
          <div class="desc">勾选 = 启用该渠道，可多选同推；点选项文字切换配置。<button class="btn tiny danger" id="btnChClear" data-nclear="${chInit}" ${CH_CFG[chInit] ? '' : 'hidden'}>清除当前渠道配置</button></div>
        </div>
        <div class="nt-block nt-common">
          <div class="nt-head"><span class="nt-title">通知内容（所有渠道共用）</span></div>
          <div class="grid2">
          <div class="field"><label>控制台地址</label>
            <input class="input" id="setBaseUrl" value="${esc(s.public_base_url || '')}" placeholder="http://192.168.1.10:39988">
            <div class="desc">消息里按钮与跳转链接指向它；留空则只发文字</div></div>
          </div>
          <div class="field" style="margin-top:14px"><label>标题</label>
            <input class="input" id="setNotifyTpl" value="${esc(s.notify_title_template || '')}" placeholder="{project} 版本{tag} 已发布">
            <div class="chips" style="margin-top:8px" data-for="setNotifyTpl">
              <span class="chip act" data-tpl="{project}">项目名</span>
              <span class="chip act" data-tpl="{tag}">版本号</span>
              <span class="chip act" data-tpl="{size}">大小</span>
              <span class="chip act" data-tpl="{date}">发布时间</span>
              <span class="chip act" data-tpl="{files}">文件名</span>
              <span class="chip act" data-tpl="{count}">文件数</span>
              <span class="chip act" data-tpl="{repo}">仓库</span>
            </div>
            <div class="desc">卡片最上面那行，纯文本、不吃 Markdown，太长了会被截断，所以只放短信息。留空则用「项目名 有新包」。钉钉关键词校验时把关键词对准这里。</div>
          </div>
          <div class="field" style="margin-top:14px"><label>内容与效果</label>
            <div class="tpl-preview" style="padding:10px 12px"><div id="tplTitleLine" style="font-weight:600;color:var(--text)"></div><div style="opacity:.3;margin:4px 0 8px">──────</div><textarea class="input tpl-area tpl-edit" id="setNotifyBody" rows="4" placeholder="直接在这里输入通知正文，支持 Markdown；留空则这条通知只有标题"></textarea></div>
            <div class="chips" style="margin-top:8px" data-for="setNotifyBody">
              <span class="chip act" data-tpl="{project}">项目名</span>
              <span class="chip act" data-tpl="{tag}">版本号</span>
              <span class="chip act" data-tpl="{size}">大小</span>
              <span class="chip act" data-tpl="{date}">发布时间</span>
              <span class="chip act" data-tpl="{files}">文件名</span>
              <span class="chip act" data-tpl="{count}">文件数</span>
              <span class="chip act" data-tpl="{repo}">仓库</span>
              <span class="chip act" data-tpl="{changelog}">更新日志</span>
            </div>
            <div class="desc">框里是假数据效果，直接编辑，保存时自动换回 {占位符}；点标签插入占位符。</div>
          </div>
          <div class="desc">新版本下载完成后自动推送；多渠道会各推一份。</div>
        </div>
        </div>
        <div class="sub-head">访问安全</div>
        <div class="grid2">
        <div class="field"><label>访问令牌</label>
          <input class="input" id="setAccess" type="password" placeholder="${s.access_token_set ? '已设置，留空则不修改' : '留空表示不鉴权'}">
          <div class="desc">设置后打开面板需输入令牌，直链下载同样受保护。局域网自用可留空。</div></div>
        <div class="field"><label>登录有效期</label>
          <select class="input" id="setAuthHours">
            <option value="0"${authHours === 0 ? ' selected' : ''}>记住这台浏览器（不重复询问）</option>
            <option value="1"${authHours === 1 ? ' selected' : ''}>1 小时</option>
            <option value="2"${authHours === 2 ? ' selected' : ''}>2 小时</option>
            <option value="12"${authHours === 12 ? ' selected' : ''}>12 小时</option>
            <option value="24"${authHours === 24 ? ' selected' : ''}>1 天</option>
            <option value="168"${authHours === 168 ? ' selected' : ''}>7 天</option>
          </select>
          <div class="desc">在面板输入过令牌后，该浏览器在此期间访问和下载都不再询问；到期后打开面板会重新弹出令牌输入框。注意：带令牌参数的直链不受有效期限制。</div></div>
        </div>
        <label class="switch"><input type="checkbox" id="setLanGuard" ${s.lan_guard === '0' ? '' : 'checked'}>非局域网访问时弹警示条（提醒确认令牌与 HTTPS，局域网访问不受打扰）</label>
        ${s.access_token_set ? '<button class="btn small danger" id="btnClearAccess" style="align-self:flex-start">清除访问令牌</button>' : ''}
      </div></div>`;
  settingsDirty = false;
  const dirEl = $('#dataDirPath'), hintEl = $('#dataDirHint');
  if (dirEl) {
    // 后端能给出真实数据目录就直接用它（fpk/Docker 都由部署注入，换盘装也对）；
    // 只有读不到时才回落到占位表述，并提示按实际安装盘替换。
    const dd = String(s.data_dir || '').trim();
    dirEl.textContent = dd || '/fpk安装所在盘符/@appdata/ghubfreebox';
    if (hintEl) hintEl.classList.toggle('hidden', !!dd);
  }
  const ls = d.log_stats || { rows: 0, bytes: 0 };
  $('#logUsage').textContent = `当前 ${(ls.rows || 0).toLocaleString()} 条 · 约 ${size(ls.bytes || 0)}`;
  const layoutSel = $('#setLayout');
  const syncLayoutPreview = () => {
    const flat = layoutSel.value === 'flat';
    $('#layoutPreview').innerHTML = flat
      ? 'downloads/<br>&nbsp;&nbsp;v2rayNG_2.3.15-fdroid_arm64-v8a.apk<br>&nbsp;&nbsp;Shizuku_v13.6.0-release.apk'
      : 'downloads/<br>&nbsp;&nbsp;v2rayNG/<br>&nbsp;&nbsp;&nbsp;&nbsp;2.3.15/<br>&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;v2rayNG_2.3.15-fdroid_arm64-v8a.apk';
  };
  layoutSel.addEventListener('change', () => { settingsDirty = true; syncLayoutPreview(); });
  syncLayoutPreview();
  // 恢复默认下载目录：显式参数让后端回落到应用数据目录的 downloads，文件自动搬回
  const rr = $('#btnResetDlRoot');
  if (rr) rr.addEventListener('click', async () => {
    try {
      const r = await api('/settings', { method: 'POST', body: JSON.stringify({ download_root_reset: true }) });
      toast(r && r.moved ? `已恢复默认目录，搬移 ${r.moved} 个文件` : '已恢复默认目录', 'ok');
      settingsDirty = false;
      await refresh(); renderSettings();
    } catch (e) { toast(e.message, 'err'); }
  });
  $('#settingsGrid').addEventListener('input', () => { settingsDirty = true; });

  // 下载加速：点预设往 textarea 里追加一行
  const mp = $('#setMirrorPrefixes');
  $$('#settingsGrid .chip[data-mirror]').forEach(ch => ch.addEventListener('click', () => {
    const v = ch.dataset.mirror;
    const lines = mp.value.split('\n').map(x => x.trim()).filter(Boolean);
    if (!lines.includes(v)) { lines.push(v); mp.value = lines.join('\n'); }
    settingsDirty = true;
  }));
  $('#btnTestMirror').addEventListener('click', testMirror);

  // 下载通道：直连 / 代理 / 国内加速 三选一，只显示对应的一组设置
  const CH_DESC = {
    direct: '不经过代理也不经过镜像，直接连 github.com。网络本身通畅时最省事。',
    proxy: '优先走下面的代理，速度实在不行（30 秒平均低于 64KB/s）自动切换国内加速前缀；两条路都不行本轮暂停，绝不直连。',
    mirror: '优先走国内镜像前缀（自动测速择优、失败在前缀间轮换），速度实在不行自动切换代理；两条路都不行本轮暂停，绝不直连。',
  };
  let CH = (S.state.settings.fetch_channel || 'mirror');
  const syncChannel = () => {
    $$('#setChannel button').forEach(b => b.classList.toggle('active', b.dataset.ch === CH));
    $$('#settingsGrid .ch-pane').forEach(p => p.classList.toggle('hidden', p.dataset.pane !== CH));
    $('#channelDesc').textContent = CH_DESC[CH] || '';
  };
  $('#setChannel').addEventListener('click', e => {
    const b = e.target.closest('button[data-ch]');
    if (!b) return;
    CH = b.dataset.ch;
    settingsDirty = true;
    syncChannel();
  });
  syncChannel();

  // 通知模板：标题一个框，正文直接在「内容与效果」预览框里编辑（假数据展示，保存时换回占位符）
  const tplInput = $('#setNotifyTpl');
  const bodyInput = $('#setNotifyBody');
  // 把占位符换成假数据；正文额外把字面 \n 当换行，和后端 render_body 保持一致
  const fillTpl = (raw, multiline) => {
    let out = String(raw || '');
    Object.keys(TPL_SAMPLE).forEach(k => { out = out.split('{' + k + '}').join(TPL_SAMPLE[k]); });
    out = out.split('{changelog}').join(FAKE_NOTES);
    if (multiline) out = out.split('\\n').join('\n');
    return out;
  };
  // 正文框里放的是假数据效果，编辑后保存时由 unfillTpl 换回模板
  bodyInput.value = fillTpl(s.notify_body_template || '', true).replace(/^\n+|\n+$/g, '');
  const syncTplPreview = () => {
    // 标题：后端只取第一条非空行，且不认 Markdown
    const rawTitle = (tplInput.value || '{project} {tag} 已发布').replace(/\{changelog\}/g, ' ');
    const title = fillTpl(rawTitle, false).split('\n')
      .map(ln => ln.replace(/\s+/g, ' ').trim()).find(Boolean) || '（项目名）有新包';
    $('#tplTitleLine').textContent = title;
  };
  tplInput.addEventListener('input', () => { syncTplPreview(); settingsDirty = true; });
  bodyInput.addEventListener('input', () => { settingsDirty = true; });   // 正文框本身就是编辑区，无需重渲染
  // 两个框各有自己的占位符标签，插到对应的光标位置
  $$('#settingsGrid .chip[data-tpl]').forEach(ch => ch.addEventListener('click', () => {
    const target = $('#' + ch.parentElement.dataset.for);
    if (!target) return;
    const token = ch.dataset.tpl;
    const start = target.selectionStart ?? target.value.length;
    const end = target.selectionEnd ?? target.value.length;
    target.value = target.value.slice(0, start) + token + target.value.slice(end);
    target.focus();
    target.selectionStart = target.selectionEnd = start + token.length;
    settingsDirty = true;
    syncTplPreview();
  }));
  syncTplPreview();

  const btn = document.createElement('div');
  btn.className = 'settings-foot';
  btn.innerHTML = '<button class="btn primary" id="btnSaveSettings">保存设置</button><span class="hint">保存后立即生效</span>';
  $('#settingsGrid .panel-body').appendChild(btn);
  $('#btnSaveSettings').addEventListener('click', saveSettings);
  $('#btnTestProxy').addEventListener('click', testProxy);
  $$('#settingsGrid [data-ntest]').forEach(b => b.addEventListener('click', () => testChannel(b.dataset.ntest)));
  // 渠道统一下拉：菜单里每个选项 = 勾选框（启用该渠道）+ 名称（点它切换到该渠道的配置）
  const chMenu = $('#chselMenu');
  const syncChPane = () => {
    $$('#settingsGrid .chc-pane').forEach(p => p.classList.toggle('hidden', p.dataset.cc !== CH_CUR));
    $('#chselCur').textContent = CH_NAME[CH_CUR] || CH_CUR;
    $('#chSelOn').checked = !!(CH_ON && CH_ON[CH_CUR]);
    const tb = $('#settingsGrid [data-ntest]');
    if (tb) tb.dataset.ntest = CH_CUR;
    const cb = $('#btnChClear');
    if (cb) { cb.dataset.nclear = CH_CUR; cb.hidden = !(CH_CFG && CH_CFG[CH_CUR]); }
    $$('#chselMenu .chsel-item').forEach(it => {
      it.classList.toggle('active', it.dataset.sel === CH_CUR);
      const c = it.querySelector('input[data-en]');
      if (c) c.checked = !!(CH_ON && CH_ON[c.dataset.en]);
      const tag = it.querySelector('.chsel-on');
      if (tag) tag.classList.toggle('hidden', !(CH_ON && CH_ON[it.dataset.sel]));
    });
  };
  $('#chselBtn').addEventListener('click', (e) => { e.stopPropagation(); chMenu.classList.toggle('hidden'); });
  if (window._chselDocHandler) document.removeEventListener('click', window._chselDocHandler);
  window._chselDocHandler = (e) => {
    const m = $('#chselMenu');
    if (m && !m.classList.contains('hidden') && !m.contains(e.target) && !$('#chselBtn').contains(e.target)) m.classList.add('hidden');
  };
  document.addEventListener('click', window._chselDocHandler);
  $$('#chselMenu .chsel-item').forEach(it => {
    it.addEventListener('click', (e) => {
      if (e.target.tagName === 'INPUT') return;   // 勾选框走自己的 change，不当作选中
      CH_CUR = it.dataset.sel;
      syncChPane();
      chMenu.classList.add('hidden');
    });
  });
  $$('#chselMenu input[data-en]').forEach(c => {
    c.addEventListener('change', () => {
      CH_ON[c.dataset.en] = c.checked;
      if (c.dataset.en === CH_CUR) $('#chSelOn').checked = c.checked;
      const tag = c.closest('.chsel-item').querySelector('.chsel-on');
      if (tag) tag.classList.toggle('hidden', !c.checked);
      settingsDirty = true;
    });
  });
  // 头部开关 = 启用当前选中的渠道，与菜单勾选框双向同步
  $('#chSelOn').addEventListener('change', () => {
    CH_ON[CH_CUR] = $('#chSelOn').checked;
    const mc = chMenu.querySelector('input[data-en="' + CH_CUR + '"]');
    if (mc) mc.checked = $('#chSelOn').checked;
    const tag = mc && mc.closest('.chsel-item').querySelector('.chsel-on');
    if (tag) tag.classList.toggle('hidden', !$('#chSelOn').checked);
    settingsDirty = true;
  });
  syncChPane();
  $$('#settingsGrid [data-nclear]').forEach(b => b.addEventListener('click', async () => {
    const ch = b.dataset.nclear;
    if (!confirm('确定清除「' + (NTEST_LABEL[ch] || ch) + '」渠道的配置？清除后将不再推送。')) return;
    const clears = { feishu: { clear_feishu_webhook: true, clear_feishu_secret: true },
      dingtalk: { clear_dingtalk_webhook: true, clear_dingtalk_secret: true },
      wecom: { clear_wecom_webhook: true },
      ntfy: { clear_ntfy_url: true },
      gotify: { clear_gotify_url: true },
      bark: { clear_bark_key: true } };
    try {
      await api('/settings', { method: 'POST', body: JSON.stringify(clears[ch] || {}) });
      toast('已清除「' + (NTEST_LABEL[ch] || ch) + '」渠道配置', 'ok'); refresh(); renderSettings();
    } catch (e) { toast(e.message, 'err'); }
  }));
  if ($('#btnClearAccess')) $('#btnClearAccess').addEventListener('click', async () => {
    try { await api('/settings', { method: 'POST', body: JSON.stringify({ clear_access_token: true }) }); toast('访问令牌已清除', 'ok'); refresh(); renderSettings(); }
    catch (e) { toast(e.message, 'err'); }
  });
}

async function testProxy() {
  const b = $('#btnTestProxy');
  b.disabled = true; b.textContent = '测试中…';
  try {
    const r = await api('/proxy/test', { method: 'POST', body: JSON.stringify({ proxy: $('#setProxy').value }) });
    const isProxy = $('#setChannel') && $('#setChannel').querySelector('button.active[data-ch="proxy"]');
    const off = isProxy ? '' : '（当前通道不是「代理」，这里只测连通性）';
    toast(r.ok ? `代理可用 · ${r.ms}ms · 剩余额度 ${r.remaining}/${r.limit}${off}` : '代理不可用：' + r.error, r.ok ? 'ok' : 'err');
  } catch (e) { toast(e.message, 'err'); }
  b.disabled = false; b.textContent = '测试';
}

async function testMirror() {
  const b = $('#btnTestMirror');
  const prefix = ($('#setMirrorPrefixes').value.split('\n').map(x => x.trim()).filter(Boolean)[0]) || '';
  b.textContent = '测试中…';
  try {
    const r = await api('/mirror/test', { method: 'POST', body: JSON.stringify({ prefix }) });
    toast(r.ok ? `${prefix || '直连'} 可用 · ${r.ms}ms` : `不可用：${r.error}`, r.ok ? 'ok' : 'err');
  } catch (e) { toast(e.message, 'err'); }
  b.textContent = '测试';
}

const NTEST_LABEL = { feishu: '飞书', wecom: '企业微信', dingtalk: '钉钉', ntfy: 'ntfy', gotify: 'Gotify', bark: 'Bark' };

async function testChannel(ch) {
  const b = document.querySelector(`[data-ntest="${ch}"]`);
  b.disabled = true; b.textContent = '发送中…';
  const payload = { channel: ch, public_base_url: $('#setBaseUrl').value };
  if (ch === 'feishu') {
    payload.feishu_webhook = $('#setFeishu').value;
    payload.feishu_secret = $('#setFeishuSecret').value;
  } else if (ch === 'dingtalk') {
    payload.dingtalk_webhook = $('#setDingWebhook').value;
    payload.dingtalk_secret = $('#setDingSecret').value;
  } else if (ch === 'wecom') {
    payload.wecom_webhook = $('#setWecomWebhook').value;
  } else if (ch === 'ntfy') {
    payload.ntfy_url = $('#setNtfyUrl').value;
  } else if (ch === 'gotify') {
    payload.gotify_url = $('#setGotifyUrl').value;
  } else if (ch === 'bark') {
    payload.bark_server = $('#setBarkServer').value;
    payload.bark_key = $('#setBarkKey').value;
  }
  try {
    const r = await api('/notify/test', { method: 'POST', body: JSON.stringify(payload) });
    toast(r.ok ? `${NTEST_LABEL[ch] || ch} 测试消息已发送 · ${r.ms}ms` : `${NTEST_LABEL[ch] || ch} 发送失败：` + (r.error || '未知错误'), r.ok ? 'ok' : 'err');
  } catch (e) { toast(e.message, 'err'); }
  b.disabled = false; b.textContent = '测试';
}

async function saveSettings() {
  const chBtn = $('#setChannel') ? $('#setChannel').querySelector('button.active') : null;
  const body = {
    fetch_channel: chBtn ? chBtn.dataset.ch : (S.state.settings.fetch_channel || 'mirror'),
    global_proxy: $('#setProxy').value,
    poll_interval_hours: $('#setPoll').value,
    cleanup_interval_hours: $('#setClean').value,
    keep_versions: $('#setKeep').value,
    max_concurrent: $('#setConc').value,
    storage_layout: $('#setLayout').value,
    download_root: $('#setDownloadRoot').value.trim(),
    public_base_url: $('#setBaseUrl').value,
    notify_body_template: unfillTpl(($('#setNotifyBody') || {}).value || '').replace(/^\n+|\n+$/g, ''),
    lan_guard: $('#setLanGuard') && $('#setLanGuard').checked ? '1' : '0',
    mirror_prefixes: $('#setMirrorPrefixes').value,
    notify_title_template: $('#setNotifyTpl').value,
    log_max_mb: $('#setLogMb').value,
    log_max_days: $('#setLogDays').value,
  };
  // ---- 通知渠道：统一下拉卡，启用状态全部来自 CH_ON 快照（菜单勾选实时更新） ----
  CH_LIST.forEach(t => {
    body['ch_' + t + '_enabled'] = (CH_ON && CH_ON[t]) ? '1' : '0';
  });
  if ($('#setFeishu').value) body.feishu_webhook = $('#setFeishu').value;
  if ($('#setFeishuSecret').value) body.feishu_secret = $('#setFeishuSecret').value;
  if ($('#setWecomWebhook').value) body.wecom_webhook = $('#setWecomWebhook').value;
  if ($('#setDingWebhook').value) body.dingtalk_webhook = $('#setDingWebhook').value;
  if ($('#setDingSecret').value) body.dingtalk_secret = $('#setDingSecret').value;
  if ($('#setNtfyUrl').value) body.ntfy_url = $('#setNtfyUrl').value;
  if ($('#setGotifyUrl').value) body.gotify_url = $('#setGotifyUrl').value;
  if ($('#setBarkServer')) body.bark_server = $('#setBarkServer').value.trim();
  if ($('#setBarkKey').value) body.bark_key = $('#setBarkKey').value;
  if ($('#setAuthHours')) body.auth_session_hours = $('#setAuthHours').value;
  if ($('#setGHToken').value) body.github_token = $('#setGHToken').value;
  if ($('#setAccess').value) body.access_token = $('#setAccess').value;
  try {
    const r = await api('/settings', { method: 'POST', body: JSON.stringify(body) });
    toast(r && r.moved ? `设置已保存，已整理 ${r.moved} 个文件` : '设置已保存', 'ok');
    if ($('#setAccess').value) saveLocalSession($('#setAccess').value, $('#setAuthHours') ? $('#setAuthHours').value : 0);
    settingsDirty = false;
    await refresh(); renderSettings();
  } catch (e) { toast(e.message, 'err'); }
}

/* ---------------- 项目弹窗 ---------------- */
function openModal(title, bodyHtml, footHtml, wide) {
  $('#modalTitle').textContent = title;
  $('#modalBody').innerHTML = bodyHtml;
  $('#modalFoot').innerHTML = footHtml || '<button class="btn ghost" onclick="closeModal()">关闭</button>';
  $('#modal').classList.toggle('wide', !!wide);
  $('#modalMask').classList.remove('hidden');
}
function closeModal() { $('#modalMask').classList.add('hidden'); }
/* 叠加式确认小窗：Promise<boolean>，可叠在任意弹窗之上（z-index 高于 modal-mask、低于 toast）
   text 为纯文本（内部 esc），\n 换行；点遮罩 / 取消 / Esc 均视为取消 */
function confirmDlg(title, text, okText, okClass) {
  return new Promise(resolve => {
    const mask = document.createElement('div');
    mask.className = 'cfdlg-mask';
    mask.innerHTML = `<div class="cfdlg">
      <h4>${esc(title)}</h4>
      <div class="cfdlg-body">${esc(text)}</div>
      <div class="cfdlg-foot">
        <button class="btn ghost" data-cf-no>取消</button>
        <button class="btn ${okClass || 'danger'}" data-cf-yes>${esc(okText || '确定')}</button>
      </div>
    </div>`;
    const done = v => { resolve(v); mask.remove(); document.removeEventListener('keydown', onKey); };
    const onKey = e => { if (e.key === 'Escape') done(false); };
    mask.addEventListener('click', e => {
      if (e.target === mask) return done(false);
      if (e.target.closest('[data-cf-yes]')) done(true);
      else if (e.target.closest('[data-cf-no]')) done(false);
    });
    document.addEventListener('keydown', onKey);
    document.body.appendChild(mask);
    mask.querySelector('[data-cf-yes]').focus();
  });
}
$('#modalClose').addEventListener('click', closeModal);
$('#modalMask').addEventListener('click', e => { if (e.target === $('#modalMask')) closeModal(); });
// 弹窗里的「下载/删除文件」按钮（归档版本弹窗）：下载走一次性票，不暴露链接
$('#modalBody').addEventListener('click', async e => {
  const dl = e.target.closest('[data-dl-asset]');
  if (dl) {
    dl.disabled = true;
    try {
      if (await dlByTicket('/api/files/' + dl.dataset.dlAsset, dl.dataset.dlName || '')) {
        toast('开始下载 ' + (dl.dataset.dlName || ''), 'ok');
      }
    } finally { dl.disabled = false; }
    return;
  }
  const delVer = e.target.closest('[data-del-ver]');
  if (delVer) {
    const ids = delVer.dataset.delVer.split(',').filter(Boolean);
    const tag = delVer.dataset.delTag || '该版本';
    const n = Number(delVer.dataset.delN) || ids.length;
    const bytes = Number(delVer.dataset.delBytes) || 0;
    if (!ids.length) return;
    if (!await confirmDlg('删除整个版本',
      '确定删除 ' + tag + ' 的全部下载产物？\n\n共 ' + n + ' 个文件（' + size(bytes) + '），本地文件会被删除，下载记录一并清除；若下次检查仍匹配订阅条件，会自动重新下载。',
      '确定删除')) return;
    delVer.disabled = true;
    let ok = 0, fail = 0;
    try {
      for (const id of ids) {
        try { await api('/files/' + id, { method: 'DELETE' }); ok++; }
        catch (e2) { fail++; }
      }
      toast(fail ? '已删除 ' + ok + ' 个文件，' + fail + ' 个失败' : tag + ' 的 ' + ok + ' 个文件已删除', fail ? 'err' : 'ok');
      await refresh();
      const pid = Number($('#modalTitle').dataset.pid || 0);
      if (pid) openProjectFiles(pid);   // 该版本删空后整组自动消失
    } catch (err) {
      toast(err.message, 'err');
      delVer.disabled = false;
    }
    return;
  }
  const del = e.target.closest('[data-del-file]');
  if (!del) return;
  const name = del.dataset.delName || '这个文件';
  if (!await confirmDlg('删除文件',
    '彻底删除「' + name + '」？\n\n本地文件会被删除，下载记录一并清除；若下次检查仍匹配订阅条件，会自动重新下载。',
    '确定删除')) return;
  const btn = del;
  btn.disabled = true;
  try {
    await api('/files/' + del.dataset.delFile, { method: 'DELETE' });
    toast('文件已删除', 'ok');
    await refresh();
    // 当前弹窗还开着，重新拉一次版本列表
    const pid = Number($('#modalTitle').dataset.pid || 0);
    if (pid) openProjectFiles(pid);
  } catch (err) {
    toast(err.message, 'err');
    btn.disabled = false;
  }
});

function openProjectModal(p, presetRepo, presetMode) {
  const isEdit = !!p;
  const d = p || { name: '', repo: presetRepo || '', include_kw: '', exclude_kw: '.sig,.asc,.sha256,.md5', keep_versions: '', interval_hours: '', proxy: '', allow_prerelease: 0, enabled: 1, mode: presetMode || 'track' };
  const curMode = ['track', 'silent', 'monitor'].includes(d.mode) ? d.mode : 'track';
  openModal(isEdit ? '编辑项目' : '添加项目', `
    <div class="form">
      <div class="field"><label>仓库地址 *</label>
        <input class="input" id="fRepo" value="${esc(d.repo)}" placeholder="https://github.com/2dust/v2rayNG 或 2dust/v2rayNG" ${isEdit ? '' : 'autofocus'}>
        <div class="desc">粘贴 GitHub 项目主页链接即可，也支持 owner/repo 简写</div></div>
      <div class="field"><label>显示名称</label>
        <input class="input" id="fName" value="${esc(d.name)}" placeholder="留空则用仓库名"></div>
      <div class="field"><label>运行方式</label>
        <select class="input" id="fMode">
          <option value="track" ${curMode === 'track' ? 'selected' : ''}>订阅并下载（自动下载产物）</option>
          <option value="silent" ${curMode === 'silent' ? 'selected' : ''}>静默下载不通知（只下载、不发通知）</option>
          <option value="monitor" ${curMode === 'monitor' ? 'selected' : ''}>仅推通知（不下载、只通知）</option>
        </select>
        <div class="desc">仅推通知：只登记版本并推送一次通知，文件不落盘。静默下载不通知：照常下载文件，只是不发新版本通知，检查失败时仍按设置告警。切换后已有文件保留。</div></div>
      <div class="grid2">
        <div class="field"><label>保留版本数</label>
          <input class="input" id="fKeep" type="number" min="1" max="50" value="${d.keep_versions || ''}" placeholder="默认 ${esc(S.state.settings.keep_versions)}">
          <div class="desc">只保留最近 N 个命中版本</div></div>
        <div class="field"><label>轮询间隔（小时）</label>
          <input class="input" id="fInterval" type="number" min="0.1" step="0.5" value="${d.interval_hours || ''}" placeholder="默认 ${esc(S.state.settings.poll_interval_hours)}">
          <div class="desc">留空跟随全局</div></div>
      </div>
      <div class="field"><label>产物关键字（包含任一）</label>
        <input class="input" id="fInclude" value="${esc(d.include_kw)}" placeholder=".apk&arm64, v8a.apk">
        <div class="desc">留空表示下载全部产物。逗号分隔 = 任一命中；同一项内用 &amp; 连接 = 同时满足，如 <b>arm64&amp;.apk</b> 只挑 64 位包。空格算文件名的一部分、不做分隔。支持 * 通配与 re:正则</div></div>
      <div class="field"><label>排除关键字</label>
        <input class="input" id="fExclude" value="${esc(d.exclude_kw)}" placeholder=".sig, .asc, x86">
        <div class="desc">命中即跳过，优先级高于包含规则；同样支持 &amp; 组合</div></div>
      <div class="field"><label>项目专用代理</label>
        <input class="input" id="fProxy" value="${esc(d.proxy || '')}" placeholder="留空使用全局代理">
        <div class="desc">适合只有个别仓库需要走代理的情况</div></div>
      <div class="row-wrap" style="gap:18px">
        <label class="switch"><input type="checkbox" id="fPre" ${d.allow_prerelease ? 'checked' : ''}>包含预发布版本</label>
        <label class="switch"><input type="checkbox" id="fEnabled" ${d.enabled ? 'checked' : ''}>启用定时检查</label>
      </div>
    </div>`,
    `<button class="btn ghost" onclick="closeModal()">取消</button>
     <button class="btn primary" id="fSubmit">${isEdit ? '保存' : '添加并检查'}</button>`);

  $('#fSubmit').addEventListener('click', async () => {
    const body = {
      repo: $('#fRepo').value.trim(),
      name: $('#fName').value.trim(),
      mode: $('#fMode').value,
      include_kw: $('#fInclude').value,
      exclude_kw: $('#fExclude').value,
      keep_versions: $('#fKeep').value,
      interval_hours: $('#fInterval').value,
      proxy: $('#fProxy').value,
      allow_prerelease: $('#fPre').checked,
      enabled: $('#fEnabled').checked,
    };
    if (!body.repo) return toast('请填写仓库地址', 'err');
    try {
      if (isEdit) await api('/projects/' + p.id, { method: 'PUT', body: JSON.stringify(body) });
      else await api('/projects', { method: 'POST', body: JSON.stringify(body) });
      closeModal();
      const mon = body.mode === 'monitor';
      if (!isEdit && mon && !(S.state && S.state.settings && S.state.settings.feishu_webhook_set)) {
        toast('已添加；还没配置通知渠道，新版本只会记录在面板里', 'ok');
      } else {
        toast(isEdit ? '已保存'
          : mon ? '已添加，正在检查版本；发现新版本会推送一次通知'
                : '项目已添加，正在拉取 Release', 'ok');
      }
      setTimeout(refresh, 700);
    } catch (e) { toast(e.message, 'err'); }
  });
  const repoInput = $('#fRepo');
  repoInput.addEventListener('keydown', e => { if (e.key === 'Enter') $('#fSubmit').click(); });
}

function openDeleteModal(p) {
  openModal('删除项目', `
    <div class="form">
      <p style="font-size:13px;line-height:1.7;color:var(--muted)">
        即将删除 <b style="color:var(--text)">${esc(p.name)}</b>
        <span style="display:block;font-size:11.5px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;margin-top:2px;word-break:break-all">${esc(p.repo)}</span>
        数据库中的版本记录会一并移除，订阅与推送同时停止。
      </p>
      <label class="switch"><input type="checkbox" id="fPurge" checked>同时删除已下载的 ${p.asset_count} 个文件（${size(p.bytes)}）</label>
    </div>`,
    `<button class="btn ghost" onclick="closeModal()">取消</button>
     <button class="btn danger" id="fDel">确认删除</button>`);
  $('#fDel').addEventListener('click', async () => {
    try {
      await api('/projects/' + p.id + '?purge=' + ($('#fPurge').checked ? '1' : '0'), { method: 'DELETE' });
      closeModal(); toast('项目已删除', 'ok'); refresh();
    } catch (e) { toast(e.message, 'err'); }
  });
}

/* ---------------- 全局按钮：分离式「添加」 ---------------- */
/* 左半「加入订阅」为默认动作，右半小三角展开菜单选立即拉取 / 加入订阅 / 仅推通知 */
function addWithMode(mode) {
  const repo = grabRepo();
  if (!repo) { toast('先把 GitHub 仓库地址粘进来', 'err'); $('#grabRepo').focus(); return; }
  if (mode === 'once') { grabNow(); return; }
  openProjectModal(null, repo, mode === 'monitor' ? 'monitor' : 'track');
}
// 默认：加入订阅
$('#btnGrabSub').addEventListener('click', () => addWithMode('sub'));
// 小三角：展开 / 收起下拉
$('#btnAddMenu').addEventListener('click', e => {
  e.stopPropagation();
  $('#addMenu').classList.toggle('hidden');
  $('#btnAddMenu').classList.toggle('open');
});
// 下拉三个选项
$('#addMenu').addEventListener('click', e => {
  const opt = e.target.closest('[data-add]');
  if (!opt) return;
  e.stopPropagation();
  $('#addMenu').classList.add('hidden');
  $('#btnAddMenu').classList.remove('open');
  addWithMode(opt.dataset.add);
});
// 点菜单外收起
document.addEventListener('click', e => {
  if ($('#addMenu') && !e.target.closest('#splitAdd')) {
    $('#addMenu').classList.add('hidden');
    $('#btnAddMenu').classList.remove('open');
  }
});
$('#grabRepo').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); addWithMode('sub'); }
});
/* ---------------- 备份与恢复 ---------------- */
async function downloadBackup() {
  // 直接用 <a download> 触发，避免 fetch 把整个 zip 读进内存；票据只换一次，地址即刻作废
  if (await dlByTicket('/api/backup/export')) toast('正在生成备份…', 'ok');
}

async function waitHealthy(timeoutMs = 40000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    await new Promise(r => setTimeout(r, 700));
    try {
      const res = await fetch(API('/health'), { cache: 'no-store' });
      if (res.ok) return true;
    } catch (e) { /* 服务正在重启 */ }
  }
  return false;
}

$('#btnBackup').addEventListener('click', downloadBackup);
$('#btnRestore').addEventListener('click', () => $('#restoreFile').click());
$('#restoreFile').addEventListener('change', async e => {
  const file = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!file) return;
  const ok = confirm('恢复会用备份覆盖当前所有项目与设置，然后自动重启服务。\n当前数据库会另存一份 app.db.before-restore.*。\n\n继续？');
  if (!ok) return;
  const btn = $('#btnRestore');
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = '恢复中…';
  try {
    const headers = { 'Content-Type': 'application/zip' };
    const t = token();
    if (t) headers['X-Auth-Token'] = t;
    const res = await fetch(API('/backup/restore'), { method: 'POST', headers, body: file });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) throw new Error(data.error || ('HTTP ' + res.status));
    toast('已恢复，服务正在重启…', 'ok');
    const alive = await waitHealthy();
    if (alive) location.reload();
    else toast('服务没有按时恢复，请手动检查容器/应用状态', 'err');
  } catch (err) {
    toast(err.message, 'err');
    btn.disabled = false;
    btn.textContent = label;
  }
});

$('#btnCleanupAll').addEventListener('click', async () => {
  try {
    const r = await api('/cleanup_all', { method: 'POST' });
    toast(r.removed ? '已清理 ' + r.removed + ' 个旧文件' : '没有需要清理的文件', 'ok');
    refresh();
  } catch (e) { toast(e.message, 'err'); }
});

/* ---------------- 鉴权 ---------------- */
function showAuth() {
  if (S.authShown) return;
  S.authShown = true;
  $('#schedDot').classList.add('off');
  $('#schedText').textContent = '需要访问令牌';
  openModal('访问受限', `
    <div class="form">
      <div class="field"><label>访问令牌</label>
        <input class="input" id="authToken" type="password" placeholder="输入设置中配置的令牌" autofocus></div>
    </div>`,
    `<button class="btn primary" id="authGo">进入</button>`);
  const go = async () => {
    const val = ($('#authToken').value || '').trim();
    try {
      const res = await fetch(API('/auth'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: val }) });
      const data = await res.json().catch(() => ({}));
      // 令牌不对时弹窗不关，也不把错令牌写进本机（否则会一直 401 反复弹窗）
      if (!res.ok || data.ok === false) { toast(data.error || '令牌不正确', 'err'); return; }
      saveLocalSession(val, data.session_hours);
      S.authShown = false; closeModal(); toast('已验证', 'ok'); refresh();
    } catch (e) { toast('验证失败', 'err'); }
  };
  $('#authGo').addEventListener('click', go);
  $('#authToken').addEventListener('keydown', e => { if (e.key === 'Enter') go(); });
}

/* ---------------- 一次性拉取（首页输入栏） ---------------- */
function grabRepo() { return $('#grabRepo').value.trim(); }

async function startOnce(pv, tag, files) {
  await api('/once', { method: 'POST', body: JSON.stringify({ repo: pv.repo, name: pv.name, tag, files }) });
  closeModal();
  $('#grabRepo').value = '';
  toast(`已开始下载 ${files.length} 个文件，进度在项目页看`, 'ok');
  switchView('projects');
  refresh();
}

async function grabNow() {
  const repo = grabRepo();
  if (!repo) { toast('先把 GitHub 仓库地址粘进来', 'err'); $('#grabRepo').focus(); return; }
  const btn = $('#btnGrabSub');
  const keep = btn.innerHTML;
  btn.disabled = true; btn.textContent = '拉取中…';
  try {
    const pv = await api('/once/preview', { method: 'POST', body: JSON.stringify({ repo }) });
    const rels = pv.releases.filter(r => (r.assets || []).length);
    if (!rels.length) throw new Error('这个仓库没有可下载的产物');
    const first = rels[0];
    // 只有一个文件且本地还没有，就直接开下，不多弹一层
    if (rels.length === 1 && first.assets.length === 1 && !first.assets[0].exists) {
      await startOnce(pv, first.tag, [first.assets[0].name]);
    } else {
      openGrabModal(pv, rels);
    }
  } catch (e) {
    toast(e.message, 'err');
  } finally {
    btn.disabled = false; btn.innerHTML = keep;
  }
}

function openGrabModal(pv, rels) {
  openModal('选择要下载的文件', `
    <div class="form">
      <div class="field"><label>仓库</label><div class="pick-name" style="padding:4px 0">${esc(pv.repo)}</div></div>
      <div class="field"><label>版本</label>
        <select class="input" id="grabTag">
          ${rels.map(r => `<option value="${esc(r.tag)}">${esc(r.tag)}${r.published_at ? ' · ' + fmtTime(r.published_at) : ''}</option>`).join('')}
        </select>
        <div class="desc">默认最新版，想补旧版在这里换</div></div>
      <div class="field"><label>文件</label>
        <div id="grabList"></div>
        <div class="pick-total"><span id="grabSum">—</span><span class="hint">已在本地的不重复下载</span></div>
      </div>
    </div>`,
    `<button class="btn ghost" onclick="closeModal()">取消</button>
     <button class="btn primary" id="grabGo">开始下载</button>`, true);

  const curRel = () => rels.find(r => r.tag === $('#grabTag').value) || rels[0];
  const syncSum = () => {
    const rel = curRel();
    let n = 0, b = 0;
    $$('#grabList input:checked').forEach(i => {
      const a = rel.assets.find(x => x.name === i.value);
      n++; b += (a && a.size) || 0;
    });
    $('#grabSum').textContent = n ? `已选 ${n} 个 · ${size(b)}` : '还没选文件';
    $('#grabGo').disabled = !n;
  };
  const draw = () => {
    $('#grabList').innerHTML = curRel().assets.map(a => `
      <label class="pick ${a.exists ? 'dim' : ''}">
        <input type="checkbox" value="${esc(a.name)}" ${a.exists ? 'disabled' : 'checked'}>
        <span class="pick-name">${esc(a.name)}</span>
        <span class="pick-size">${a.exists ? '已在本地' : size(a.size)}</span>
      </label>`).join('');
    syncSum();
  };
  $('#grabTag').addEventListener('change', draw);
  $('#grabList').addEventListener('change', syncSum);
  draw();
  $('#grabGo').addEventListener('click', async () => {
    const files = $$('#grabList input:checked').map(i => i.value);
    if (!files.length) return toast('先勾一个文件', 'err');
    const btn = $('#grabGo');
    btn.disabled = true; btn.textContent = '提交中…';
    try {
      await startOnce(pv, curRel().tag, files);
    } catch (e) {
      toast(e.message, 'err');
      btn.disabled = false; btn.textContent = '开始下载';
    }
  });
}

/* ---------------- 主题 ---------------- */
const ACCENTS = ['indigo', 'teal', 'amber', 'rose'];
function applyTheme(t, a) {
  const root = document.documentElement;
  root.dataset.theme = t === 'light' ? 'light' : 'dark';
  root.dataset.accent = ACCENTS.includes(a) ? a : 'indigo';
  $('#themeText').textContent = root.dataset.theme === 'light' ? '浅色' : '深色';
  $$('#accentDots button').forEach(b => b.classList.toggle('on', b.dataset.accent === root.dataset.accent));
}
(function initTheme() {
  let t = '', a = '';
  try {
    t = localStorage.getItem('guf_theme') || '';
    a = localStorage.getItem('guf_accent') || '';
  } catch (_) {}
  if (!t) t = window.matchMedia && matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  applyTheme(t, a);
  $('#btnTheme').addEventListener('click', () => {
    const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    try { localStorage.setItem('guf_theme', next); } catch (_) {}
    applyTheme(next, document.documentElement.dataset.accent);
  });
  $$('#accentDots button').forEach(b => b.addEventListener('click', () => {
    try { localStorage.setItem('guf_accent', b.dataset.accent); } catch (_) {}
    applyTheme(document.documentElement.dataset.theme, b.dataset.accent);
  }));
})();

/* ---------------- 关于 / 在线更新 ---------------- */
let aboutUpdate = null;
let aboutBusy = false;

function aboutSetStatus(text, kind) {
  const el = $('#aboutStatus');
  if (!el) return;
  el.textContent = text;
  el.className = 'about-status' + (kind ? ' ' + kind : '');
}

function renderAbout() {
  const ver = S.state && S.state.app ? S.state.app.version : '';
  if (ver) $('#aboutCurrent').textContent = 'v' + ver;
  if (!aboutUpdate) aboutSetStatus('点击「检查更新」查看是否有新版本。');
}

async function doCheckUpdate(silent) {
  if (aboutBusy) return;
  aboutBusy = true;
  const btn = $('#btnCheckUpdate');
  if (btn) btn.disabled = true;
  if (!silent) aboutSetStatus('正在检查…');
  try {
    // 手动点「检查更新」必须强制查 GitHub；自动静默检查才用 5 分钟缓存
    const d = await api('/update/check' + (silent ? '' : '?force=1'));
    aboutUpdate = d;
    $('#btnApplyUpdate').classList.toggle('hidden', !d.available);
    const notes = $('#aboutNotes');
    if (d.notes) {
      notes.textContent = d.notes;
      notes.classList.remove('hidden');
    } else {
      notes.classList.add('hidden');
    }
    if (d.error) {
      aboutSetStatus(d.error, 'warn');
    } else if (d.available) {
      aboutSetStatus('发现新版本 v' + d.latest + '（当前 v' + d.current + '），点击「立即更新」安装。', 'ok');
    } else {
      aboutSetStatus('当前已是最新版本（v' + (d.latest || d.current) + '）。', 'muted');
    }
  } catch (e) {
    aboutSetStatus('检查失败：' + e.message, 'warn');
  } finally {
    aboutBusy = false;
    if (btn) btn.disabled = false;
  }
}

function waitRestart() {
  aboutSetStatus('更新已安装，面板正在重启…请稍候。');
  let tries = 0;
  const timer = setInterval(async () => {
    tries++;
    try {
      const r = await fetch(API('/health'), { cache: 'no-store' });
      if (r.ok) {
        const d = await r.json().catch(() => ({}));
        clearInterval(timer);
        aboutSetStatus('已更新到 v' + (d.version || '?') + '，面板已恢复。', 'ok');
        aboutUpdate = null;
        $('#btnApplyUpdate').classList.add('hidden');
        await refresh();
        renderAbout();
      }
    } catch (_) {}
    if (tries > 60) {
      clearInterval(timer);
      aboutSetStatus('重启超时，请手动刷新页面；若长时间无响应请查看运行日志。', 'warn');
    }
  }, 1000);
}

$('#btnCheckUpdate').addEventListener('click', () => doCheckUpdate(false));
$('#btnApplyUpdate').addEventListener('click', async () => {
  if (aboutBusy || !aboutUpdate || !aboutUpdate.available) return;
  if (!await confirmDlg('安装更新',
    '将下载并安装 v' + aboutUpdate.latest + '，完成后面板自动重启（PID 不变、数据保留）。确定继续？',
    '确定安装', 'primary')) return;
  aboutBusy = true;
  const btn = $('#btnApplyUpdate');
  btn.disabled = true;
  aboutSetStatus('正在下载代码包并校验…');
  // 下载期间轮询后端进度，实时显示百分比，避免看着像卡死
  const poll = setInterval(async () => {
    try {
      const r = await fetch(API('/update/status'), { cache: 'no-store' });
      const s = await r.json().catch(() => ({}));
      const p = s && s.progress;
      if (!p || p.phase === 'idle' || p.phase === 'done') return;
      if (p.phase === 'downloading') {
        const pct = p.total ? Math.min(100, Math.round((p.done * 100) / p.total)) : 0;
        aboutSetStatus('正在下载代码包 ' + pct + '%（' + size(p.done) +
          (p.total ? ' / ' + size(p.total) : '') + '）' + (p.source ? ' · ' + p.source : ''));
      } else if (p.message) {
        aboutSetStatus(p.message);
      }
    } catch (_) {}
  }, 700);
  try {
    const d = await api('/update/apply', { method: 'POST', body: '{}' });
    clearInterval(poll);
    if (!d.ok) throw new Error(d.error || '安装失败');
    waitRestart();
  } catch (e) {
    clearInterval(poll);
    aboutSetStatus('更新失败：' + e.message, 'warn');
  } finally {
    aboutBusy = false;
    btn.disabled = false;
  }
});
$('#btnRestartPanel').addEventListener('click', async () => {
  if (aboutBusy) return;
  if (!await confirmDlg('重启面板', '重启面板？PID 不变，数据不会丢失。', '确定重启', 'primary')) return;
  aboutBusy = true;
  aboutSetStatus('正在重启…');
  try {
    await api('/update/restart', { method: 'POST', body: '{}' });
    waitRestart();
  } catch (e) {
    aboutSetStatus('重启失败：' + e.message, 'warn');
    aboutBusy = false;
  }
});

/* ---------------- 启动 ---------------- */
(async function boot() {
  try {
    const s = localStorage.getItem('guf_sort');
    if (s && PROJ_SORTS[s]) { S.projectSort = s; }
    const sd = localStorage.getItem('guf_sortdir');
    if (sd === 'asc' || sd === 'desc') { S.sortDir = sd; }
  } catch (_) {}
  await refresh();
  if (!S.state) return;
  if (!S.state.projects.length) switchView('projects');
  const startPoll = () => {
    if (S.timer) return;
    S.timer = setInterval(() => {
      if (document.hidden) return;     // 后台标签页不轮询，省电也省内存
      if (S.view === 'settings' && settingsDirty) { renderChrome(); return; }
      refresh();
    }, 4000);
  };
  startPoll();
  // 切到后台就停掉定时器，切回来先补一次数据再恢复
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      clearInterval(S.timer); S.timer = null;
    } else {
      refresh();
      startPoll();
    }
  });
})();
