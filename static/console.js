import { $, BASE, debounce, errorHtml, esc, fmtTime, loadingHtml, router, state, t } from './console-core.js';
import { api, renderShell, toast, updateMenuActive } from './console-ui.js';
import { loadDiagnostics, loadOrgs, loadOverview, loadSettings, loadUsers, renderDiagnostics, renderOrgs, renderOverview, renderSettings, renderUsers } from './console-pages.js';
import { loadBackups, renderBackups } from './console-backups.js';

/* ---------- 审计日志页面 ---------- */
export function loadAudit() {
  var q = state.auditQuery;
  var limit = q.pageSize === -1 ? 1000 : q.pageSize;
  var offset = q.pageSize === -1 ? 0 : (q.page - 1) * q.pageSize;
  return api('/audit?q=' + encodeURIComponent(q.q || '') + '&limit=' + limit + '&offset=' + offset).then(function (r) {
    state.cache.audit = { rows: r.rows || [], total: r.total || 0 };
  });
}

export function renderAudit() {
  var view = $('#view');
  var data = state.cache.audit || { rows: [], total: 0 };
  var q = state.auditQuery;
  var total = data.total || 0;
  var rows = data.rows || [];
  var allMode = q.pageSize === -1;
  var pages = allMode ? 1 : Math.max(1, Math.ceil(total / q.pageSize));
  if (!allMode && q.page > pages) q.page = pages;
  var body = rows.length ? '<div class="table-wrap"><table class="table" style="min-width:960px"><thead><tr>' +
    '<th>' + esc(t('audit.col.time')) + '</th><th>' + esc(t('audit.col.actor')) + '</th><th>' + esc(t('audit.col.action')) + '</th>' +
    '<th>' + esc(t('audit.col.target')) + '</th><th>' + esc(t('audit.col.detail')) + '</th><th>' + esc(t('audit.col.ip')) + '</th>' +
    '</tr></thead><tbody>' + rows.map(function (r) {
      return '<tr>' +
        '<td class="nowrap">' + esc(fmtTime(r.time || r.ts)) + '</td>' +
        '<td>' + esc(r.actor || '—') + '</td>' +
        '<td><span class="tag tag-blue">' + esc(r.action || '') + '</span></td>' +
        '<td>' + esc(r.target || '—') + '</td>' +
        '<td>' + esc(r.detail || '—') + '</td>' +
        '<td class="nowrap">' + esc(r.ip || '—') + '</td>' +
      '</tr>';
    }).join('') + '</tbody></table></div>' : '<div class="empty">' + esc(t('audit.empty')) + '</div>';
  var sizes = [50, 100, 200, -1];
  var sizeOpts = sizes.map(function (s) {
    return '<option value="' + s + '"' + (q.pageSize === s ? ' selected' : '') + '>' + (s === -1 ? esc(t('common.allPages')) : s) + '</option>';
  }).join('');
  var pager = '<div class="pagination"><div class="pagination-left"><span>' + esc(t('common.total', { n: total })) + '</span><span>' + esc(t('common.perPage')) + '</span>' +
    '<select class="select input-sm" id="audit-page-size">' + sizeOpts + '</select></div><div class="pagination-right">' +
    (!allMode && pages > 1 ? '<button type="button" class="page-btn" id="audit-prev"' + (q.page <= 1 ? ' disabled' : '') + '>' + esc(t('common.prev')) + '</button>' +
      '<span class="muted">' + q.page + ' / ' + pages + '</span>' +
      '<button type="button" class="page-btn" id="audit-next"' + (q.page >= pages ? ' disabled' : '') + '>' + esc(t('common.next')) + '</button>' : '') +
    '</div></div>';
  view.innerHTML =
    '<div class="card">' +
      '<div class="card-head"><div class="toolbar" style="margin:0">' +
        '<input class="input" id="audit-search" style="width:320px;max-width:100%" placeholder="' + esc(t('audit.searchPlaceholder')) + '" value="' + esc(q.q || '') + '">' +
        '<button type="button" class="btn" id="audit-refresh">' + esc(t('common.refresh')) + '</button>' +
      '</div></div>' +
      '<div class="tab-body" id="audit-body">' + body + pager + '</div>' +
    '</div>';
  var search = $('#audit-search');
  var doSearch = debounce(function () {
    state.auditQuery.q = search.value.trim();
    state.auditQuery.page = 1;
    loadAudit().then(function () { if (state.page === 'audit') renderAudit(); }).catch(function (e) { toast(e.message, 'error'); });
  }, 300);
  if (search) search.addEventListener('input', doSearch);
  var refresh = $('#audit-refresh');
  if (refresh) refresh.addEventListener('click', function () { loadAudit().then(renderAudit).catch(function (e) { toast(e.message, 'error'); }); });
  var sizeSel = $('#audit-page-size');
  if (sizeSel) sizeSel.addEventListener('change', function () {
    state.auditQuery.pageSize = parseInt(sizeSel.value, 10) || 50;
    state.auditQuery.page = 1;
    loadAudit().then(renderAudit).catch(function (e) { toast(e.message, 'error'); });
  });
  var prev = $('#audit-prev');
  if (prev) prev.addEventListener('click', function () {
    if (state.auditQuery.page > 1) { state.auditQuery.page--; loadAudit().then(renderAudit); }
  });
  var next = $('#audit-next');
  if (next) next.addEventListener('click', function () {
    if (state.auditQuery.page < pages) { state.auditQuery.page++; loadAudit().then(renderAudit); }
  });
}

/* =========================================================
 * 路由与页面加载
 * ========================================================= */
export var PAGE_LOAD = {
  overview: loadOverview,
  users: loadUsers,
  orgs: loadOrgs,
  backups: loadBackups,
  audit: loadAudit,
  settings: loadSettings,
  diagnostics: loadDiagnostics
};

export var PAGE_RENDER = {
  overview: renderOverview,
  users: renderUsers,
  orgs: renderOrgs,
  backups: renderBackups,
  audit: renderAudit,
  settings: renderSettings,
  diagnostics: renderDiagnostics
};

export function openPage(page) {
  if (!PAGE_LOAD[page]) page = 'overview';
  state.page = page;
  updateMenuActive();
  if (window.location.hash !== '#/' + page) {
    try { history.replaceState(null, '', '#/' + page); } catch (e) { window.location.hash = '#/' + page; }
  }
  var view = $('#view');
  view.innerHTML = loadingHtml();
  PAGE_LOAD[page]().then(function () {
    if (state.page !== page) return;
    PAGE_RENDER[page]();
  }).catch(function (e) {
    if (state.page !== page) return;
    view.innerHTML = errorHtml(e.message || t('common.error'));
    var btn = $('#btn-retry');
    if (btn) btn.addEventListener('click', function () { openPage(page); });
  });
}

export function parseHash() {
  var h = (window.location.hash || '').replace(/^#\/?/, '').split('?')[0].trim();
  if (PAGE_LOAD[h]) return h;
  return 'overview';
}

router.openPage = openPage;
router.pageRender = PAGE_RENDER;

window.addEventListener('hashchange', function () {
  var p = parseHash();
  if (p !== state.page) openPage(p);
});

/* =========================================================
 * 启动
 * ========================================================= */
export function boot() {
  document.documentElement.lang = state.locale === 'zh-CN' ? 'zh-CN' : 'en';
  var hashPage = parseHash();
  state.page = hashPage;
  renderShell();
  $('#view').innerHTML = loadingHtml();
  api('/me').then(function (r) {
    state.email = r.email || '';
    state.adminRole = r.role || '';
    renderShell();
    openPage(hashPage);
  }).catch(function () {
    window.location.href = BASE + '/';
  });
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
else boot();
