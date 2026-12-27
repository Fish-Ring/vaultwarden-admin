import { $, $$, BASE, esc, fmtTime, state, t } from './console-core.js';
import { api, confirmModal, openModal, toast } from './console-ui.js';

/* =========================================================
 * 页面：备份中心
 * ========================================================= */
export function loadBackups() {
  if (state.adminRole !== 'primary') {
    return api('/backups/runs').then(function (r) {
      state.cache.backups = {
        destinations: [], plans: [], runs: (r && r.runs) || [], restores: [],
        encryption: { configured: false }, notify: {}
      };
    });
  }
  return Promise.all([
    api('/backups/destinations'),
    api('/backups/plans'),
    api('/backups/runs'),
    api('/backups/restores'),
    api('/backups/encryption'),
    api('/backups/notify')
  ]).then(function (res) {
    state.cache.backups = {
      destinations: (res[0] && res[0].destinations) || [],
      plans: (res[1] && res[1].plans) || [],
      runs: (res[2] && res[2].runs) || [],
      restores: (res[3] && res[3].restores) || [],
      encryption: res[4] || { configured: false },
      notify: (res[5] && res[5].config) || {}
    };
  });
}

export function reloadBackups() {
  return loadBackups().then(function () {
    if (state.page === 'backups') renderBackups();
  });
}

export function backupData() {
  return state.cache.backups || { destinations: [], plans: [], runs: [], restores: [], encryption: { configured: false } };
}

export function copyText(text, okKey) {
  function fallback() {
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
      toast(t(okKey || 'common.copied'), 'success');
    } catch (e) {
      toast(t('common.error'), 'error');
    }
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(function () {
      toast(t(okKey || 'common.copied'), 'success');
    }, fallback);
  } else {
    fallback();
  }
}

export function backupSize(n) {
  n = Number(n || 0);
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
  if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(2) + ' MB';
  return (n / 1024 / 1024 / 1024).toFixed(2) + ' GB';
}

export function backupFreqText(p) {
  if (p.frequency === 'interval') return t('backup.freq.everyHours', { n: p.interval_hours || 24 });
  if (p.frequency === 'weekly') return t('backup.freq.weekly') + ' ' + t('backup.weekday.' + (p.weekday || 0)) + ' ' + (p.time_of_day || '');
  return t('backup.freq.daily') + ' ' + (p.time_of_day || '');
}

export function backupRetentionText(p) {
  var a = p.retain_count > 0 ? t('backup.retain.keepCount', { n: p.retain_count }) : t('backup.retain.unlimited');
  var b = p.retain_days > 0 ? t('backup.retain.keepDays', { n: p.retain_days }) : '';
  return a + (b ? ' · ' + b : '');
}

export function backupDestName(id) {
  var map = {};
  (backupData().destinations || []).forEach(function (x) { map[String(x.id)] = x.name; });
  return map[String(id)] || ('#' + id);
}

export function backupDestSummary(d) {
  var c = d.config || {};
  if (d.type === 'local') return c.directory || '/backups';
  if (d.type === 'webdav') return (c.url || '') + (c.directory ? ' / ' + c.directory : '') + (c.username ? ' · ' + c.username : '');
  if (d.type === 's3') return (c.endpoint_url ? c.endpoint_url + ' · ' : '') + (c.bucket || '') + (c.prefix ? '/' + c.prefix : '');
  return '';
}

export function backupTypeLabel(type) {
  return t('backup.type.' + type);
}

export function backupKindLabel(kind) {
  return t('backup.kind.' + (kind === 'full' ? 'full' : 'db'));
}

export function restoreStatusTag(status) {
  var map = { success: 'tag-green', failed: 'tag-red', running: 'tag-blue', pending: 'tag-orange' };
  var labelKey = status === 'pending' ? 'backup.status.pending' : ('backup.status.' + status);
  return '<span class="tag ' + (map[status] || 'tag-default') + '">' + esc(t(labelKey)) + '</span>';
}

export function backupStatusTag(status, pruned) {
  if (pruned) return '<span class="tag tag-default">' + esc(t('backup.status.pruned')) + '</span>';
  var cls = status === 'success' ? 'tag-green' : (status === 'partial' ? 'tag-orange' : 'tag-red');
  return '<span class="tag ' + cls + '">' + esc(t('backup.status.' + status)) + '</span>';
}

export function bqSlice(tab, list) {
  var q = state.backupQuery[tab];
  var total = list.length;
  var size = q.pageSize === -1 ? Math.max(total, 1) : q.pageSize;
  var pages = Math.max(1, Math.ceil(total / size));
  if (q.page > pages) q.page = pages;
  if (q.page < 1) q.page = 1;
  var start = (q.page - 1) * size;
  var rows = q.pageSize === -1 ? list : list.slice(start, start + size);
  return { total: total, pages: pages, rows: rows, q: q };
}

export function bqPagerHtml(tab, total, q, pages) {
  var sizes = [10, 25, 50, 100, -1];
  var sizeOpts = sizes.map(function (s) {
    return '<option value="' + s + '"' + (q.pageSize === s ? ' selected' : '') + '>' + (s === -1 ? esc(t('common.allPages')) : s) + '</option>';
  }).join('');
  var right = '';
  if (q.pageSize !== -1 && pages > 1) {
    var nums = [];
    var from = Math.max(1, q.page - 2), to = Math.min(pages, q.page + 2);
    for (var i = from; i <= to; i++) nums.push(i);
    right =
      '<button type="button" class="page-btn" data-bq-page="' + tab + '" data-bq-num="' + (q.page - 1) + '"' + (q.page <= 1 ? ' disabled' : '') + '>' + esc(t('common.prev')) + '</button>' +
      (from > 1 ? '<button type="button" class="page-btn" data-bq-page="' + tab + '" data-bq-num="1">1</button>' + (from > 2 ? '<span class="muted">…</span>' : '') : '') +
      nums.map(function (n) {
        return '<button type="button" class="page-btn' + (n === q.page ? ' active' : '') + '" data-bq-page="' + tab + '" data-bq-num="' + n + '">' + n + '</button>';
      }).join('') +
      (to < pages ? (to < pages - 1 ? '<span class="muted">…</span>' : '') + '<button type="button" class="page-btn" data-bq-page="' + tab + '" data-bq-num="' + pages + '">' + pages + '</button>' : '') +
      '<button type="button" class="page-btn" data-bq-page="' + tab + '" data-bq-num="' + (q.page + 1) + '"' + (q.page >= pages ? ' disabled' : '') + '>' + esc(t('common.next')) + '</button>';
  }
  return '<div class="pagination">' +
    '<div class="pagination-left"><span>' + esc(t('common.total', { n: total })) + '</span><span>' + esc(t('common.perPage')) + '</span>' +
    '<select class="select input-sm" data-bq-size="' + tab + '">' + sizeOpts + '</select></div>' +
    '<div class="pagination-right">' + right + '</div>' +
  '</div>';
}

export function bindBqPager(root, tab, repaint) {
  $$('[data-bq-page="' + tab + '"]', root).forEach(function (b) {
    b.addEventListener('click', function () {
      var n = parseInt(b.getAttribute('data-bq-num'), 10);
      if (!isNaN(n) && n >= 1) {
        state.backupQuery[tab].page = n;
        repaint();
      }
    });
  });
  var sel = $('[data-bq-size="' + tab + '"]', root);
  if (sel) sel.addEventListener('change', function () {
    state.backupQuery[tab].pageSize = parseInt(sel.value, 10) || 50;
    state.backupQuery[tab].page = 1;
    repaint();
  });
}

export function checkInline(id, label, checked, disabled) {
  return '<label class="check-inline"><input type="checkbox" id="' + id + '"' + (checked ? ' checked' : '') + (disabled ? ' disabled' : '') + '><span>' + esc(label) + '</span></label>';
}

export function renderBackups() {
  var view = $('#view');
  if (state.adminRole !== 'primary') {
    state.backupQuery.tab = 'runs';
    view.innerHTML =
      '<div class="card">' +
        '<div class="card-head"><div class="card-title">' + esc(t('backup.tab.runs')) + '</div></div>' +
        '<div class="tab-body" id="backup-tab-body"></div>' +
      '</div>';
    paintBackupRuns($('#backup-tab-body'));
    return;
  }
  var d = backupData();
  var plans = d.plans || [];
  var dests = d.destinations || [];
  var runs = d.runs || [];
  var enc = d.encryption || { configured: false };
  var latest = runs.length ? runs[0] : null;
  var okCount = runs.filter(function (r) { return r.status === 'success'; }).length;
  var failCount = runs.filter(function (r) { return r.status === 'failed'; }).length;
  var enabledPlans = plans.filter(function (p) { return p.enabled; }).length;
  var enabledDests = dests.filter(function (x) { return x.enabled; }).length;
  var encOn = !!enc.configured;

  var statsHtml =
    '<div class="stats backup-stats">' +
      '<div class="stat"><div class="stat-label">' + esc(t('backup.stat.plans')) + '</div><div class="stat-value">' + plans.length + '</div><div class="stat-sub">' + esc(t('backup.stat.plansSub', { enabled: enabledPlans, total: plans.length })) + '</div></div>' +
      '<div class="stat"><div class="stat-label">' + esc(t('backup.stat.dests')) + '</div><div class="stat-value">' + dests.length + '</div><div class="stat-sub">' + esc(t('backup.stat.destsSub', { enabled: enabledDests, total: dests.length })) + '</div></div>' +
      '<div class="stat"><div class="stat-label">' + esc(t('backup.stat.last')) + '</div><div class="stat-value" style="font-size:20px">' + esc(latest ? fmtTime(latest.created_at) : t('backup.stat.never')) + '</div><div class="stat-sub">' + esc(t('backup.stat.lastSub', { ok: okCount, fail: failCount })) + '</div></div>' +
      '<div class="stat"><div class="stat-label">' + esc(t('backup.stat.enc')) + '</div><div class="stat-value" style="font-size:20px">' + esc(encOn ? t('backup.enc.configured') : t('backup.enc.notConfigured')) + '</div><div class="stat-sub">' + esc(encOn ? t('backup.stat.encOn') : t('backup.stat.encOff')) + '</div></div>' +
    '</div>';

  var encBtns = '';
  if (state.adminRole === 'primary') {
    encBtns =
      '<button type="button" class="btn btn-sm" id="btn-enc-set">' + esc(t('backup.enc.set')) + '</button>' +
      '<button type="button" class="btn btn-sm" id="btn-enc-generate">' + esc(t('backup.enc.generate')) + '</button>' +
      '<button type="button" class="btn btn-sm" id="btn-enc-reveal"' + (encOn ? '' : ' disabled') + '>' + esc(t('backup.enc.reveal')) + '</button>';
  }
  encBtns += '<button type="button" class="btn btn-sm" id="btn-notify-settings">' + esc(t('backup.notify.open')) + '</button>';
  var encHtml =
    '<div class="card" style="margin-top:12px"><div class="card-body backup-enc-row">' +
      '<div><div class="card-title">' + esc(t('backup.enc.title')) + '</div><div class="muted" style="font-size:12px;margin-top:4px">' + esc(t('backup.enc.hint')) + '</div></div>' +
      '<div class="card-extra">' +
        '<span class="tag ' + (encOn ? 'tag-green' : 'tag-default') + '">' + esc(encOn ? t('backup.enc.configured') : t('backup.enc.notConfigured')) + '</span>' +
        encBtns +
      '</div>' +
    '</div></div>';

  var alertHtml = '';
  if (latest && (latest.status === 'failed' || latest.status === 'partial')) {
    alertHtml = '<div class="backup-alert">' + esc(t(latest.status === 'failed' ? 'backup.alert.failed' : 'backup.alert.partial', { msg: latest.error || '—' })) + '</div>';
  }

  var tabs = [
    ['plans', 'backup.tab.plans'],
    ['destinations', 'backup.tab.destinations'],
    ['runs', 'backup.tab.runs'],
    ['restores', 'backup.tab.restores']
  ];
  var activeTab = state.backupQuery.tab;
  var tabsHtml = '<div class="tabs">' + tabs.map(function (x) {
    return '<button type="button" class="tab' + (activeTab === x[0] ? ' active' : '') + '" data-backup-tab="' + x[0] + '">' + esc(t(x[1])) + '</button>';
  }).join('') + '</div>';

  view.innerHTML =
    alertHtml + statsHtml + encHtml +
    '<div class="card" style="margin-top:12px">' + tabsHtml + '<div class="tab-body" id="backup-tab-body"></div></div>';

  $$('[data-backup-tab]', view).forEach(function (b) {
    b.addEventListener('click', function () {
      state.backupQuery.tab = b.getAttribute('data-backup-tab');
      renderBackups();
    });
  });
  var notifyBtn = $('#btn-notify-settings');
  if (notifyBtn) notifyBtn.addEventListener('click', openNotifyModal);
  var encSetBtn = $('#btn-enc-set');
  if (encSetBtn) encSetBtn.addEventListener('click', openEncSetModal);
  var encGenBtn = $('#btn-enc-generate');
  if (encGenBtn) encGenBtn.addEventListener('click', openEncGenerateModal);
  var encRevealBtn = $('#btn-enc-reveal');
  if (encRevealBtn) encRevealBtn.addEventListener('click', function () {
    api('/backups/encryption/reveal', { method: 'POST', body: {} }).then(function (r) {
      showBackupKeyModal(r.passphrase || '', t('backup.enc.revealTitle'));
    }).catch(function (e) { toast(e.message, 'error'); });
  });
  paintBackupTab();
}

export function paintBackupTab() {
  var body = $('#backup-tab-body');
  if (!body) return;
  var tab = state.backupQuery.tab;
  if (tab === 'destinations') paintBackupDestinations(body);
  else if (tab === 'runs') paintBackupRuns(body);
  else if (tab === 'restores') paintBackupRestores(body);
  else paintBackupPlans(body);
}

/* ---------- 计划列表 ---------- */
export function paintBackupPlans(body) {
  var d = backupData();
  var list = d.plans || [];
  var sl = bqSlice('plans', list);
  var html =
    '<div class="toolbar backup-toolbar">' +
      '<button type="button" class="btn btn-primary btn-sm" id="btn-backup-run-now">' + esc(t('backup.runNow')) + '</button>' +
      '<button type="button" class="btn btn-sm" id="btn-plan-new">' + esc(t('backup.newPlan')) + '</button>' +
      '<span class="muted" style="font-size:12px">' + esc(t('backup.plans.note')) + '</span>' +
    '</div>';
  if (!list.length) {
    html += '<div class="empty">' + esc(t('backup.plans.empty')) + '</div>';
  } else {
    html += '<div class="table-wrap"><table class="table" style="min-width:1040px"><thead><tr>' +
      '<th>' + esc(t('backup.col.name')) + '</th>' +
      '<th>' + esc(t('backup.col.kind')) + '</th>' +
      '<th>' + esc(t('backup.col.status')) + '</th>' +
      '<th>' + esc(t('backup.col.schedule')) + '</th>' +
      '<th>' + esc(t('backup.col.targets')) + '</th>' +
      '<th>' + esc(t('backup.col.encrypt')) + '</th>' +
      '<th>' + esc(t('backup.col.retention')) + '</th>' +
      '<th>' + esc(t('backup.col.lastRun')) + '</th>' +
      '<th>' + esc(t('backup.col.nextRun')) + '</th>' +
      '<th>' + esc(t('backup.col.actions')) + '</th>' +
      '</tr></thead><tbody>' +
      sl.rows.map(function (p) {
        var targetTags = (p.targets || []).map(function (id) {
          return '<span class="tag tag-default">' + esc(backupDestName(id)) + '</span>';
        }).join(' ');
        return '<tr>' +
          '<td><div class="cell-main">' + esc(p.name) + '</div><div class="cell-sub">#' + p.id + '</div></td>' +
          '<td><span class="tag ' + (p.backup_type === 'full' ? 'tag-blue' : 'tag-default') + '">' + esc(backupKindLabel(p.backup_type)) + '</span></td>' +
          '<td><span class="tag ' + (p.enabled ? 'tag-green' : 'tag-default') + '">' + esc(p.enabled ? t('backup.plan.enabled') : t('backup.plan.disabled')) + '</span></td>' +
          '<td class="nowrap">' + esc(backupFreqText(p)) + '</td>' +
          '<td><div class="tags">' + (targetTags || '—') + '</div></td>' +
          '<td><span class="tag ' + (p.encrypt ? 'tag-blue' : 'tag-default') + '">' + esc(p.encrypt ? t('backup.encrypted') : t('backup.plain')) + '</span></td>' +
          '<td>' + esc(backupRetentionText(p)) + '</td>' +
          '<td class="nowrap">' + esc(p.last_run_at ? fmtTime(p.last_run_at) : t('backup.never')) + '</td>' +
          '<td class="nowrap">' + esc(p.enabled && p.next_run_at ? fmtTime(p.next_run_at) : '—') + '</td>' +
          '<td><div class="cell-actions">' +
            '<button type="button" class="btn-text" data-plan-act="run" data-id="' + p.id + '">' + esc(t('backup.run')) + '</button>' +
            '<button type="button" class="btn-text" data-plan-act="edit" data-id="' + p.id + '">' + esc(t('backup.edit')) + '</button>' +
            '<button type="button" class="btn-text danger" data-plan-act="del" data-id="' + p.id + '">' + esc(t('backup.delete')) + '</button>' +
          '</div></td>' +
        '</tr>';
      }).join('') +
      '</tbody></table></div>';
  }
  html += bqPagerHtml('plans', sl.total, sl.q, sl.pages);
  body.innerHTML = html;
  bindBqPager(body, 'plans', function () { paintBackupPlans(body); });
  var runNowBtn = $('#btn-backup-run-now', body);
  if (runNowBtn) runNowBtn.addEventListener('click', openRunNowModal);
  var newBtn = $('#btn-plan-new', body);
  if (newBtn) newBtn.addEventListener('click', function () { openPlanModal(null); });
  $$('[data-plan-act]', body).forEach(function (b) {
    b.addEventListener('click', function () {
      var id = parseInt(b.getAttribute('data-id'), 10);
      var act = b.getAttribute('data-plan-act');
      var plan = (backupData().plans || []).filter(function (x) { return x.id === id; })[0];
      if (!plan) return;
      if (act === 'edit') { openPlanModal(plan); return; }
      if (act === 'run') {
        confirmModal(t('backup.planRunTitle'), t('backup.planRunMsg', { name: plan.name }), function () {
          return api('/backups/run', { method: 'POST', body: { plan_id: plan.id } }).then(function (r) {
            var st = r.run && r.run.status;
            toast(st === 'partial' ? t('backup.runModal.partial') : t('backup.runModal.done'), st === 'partial' ? 'warning' : 'success');
            return reloadBackups();
          });
        }, { danger: false, okText: t('backup.planRunOk') });
        return;
      }
      if (act === 'del') {
        confirmModal(t('backup.planDeleteTitle'), t('backup.planDeleteMsg', { name: plan.name }), function () {
          return api('/backups/plans/' + plan.id, { method: 'DELETE' }).then(function () {
            toast(t('backup.planDeleted'), 'success');
            return reloadBackups();
          });
        }, { okText: t('backup.delete') });
      }
    });
  });
}

/* ---------- 存储目标列表 ---------- */
export function paintBackupDestinations(body) {
  var d = backupData();
  var list = d.destinations || [];
  var sl = bqSlice('destinations', list);
  var html =
    '<div class="toolbar backup-toolbar">' +
      '<button type="button" class="btn btn-primary btn-sm" id="btn-dest-new">' + esc(t('backup.newDest')) + '</button>' +
      '<span class="muted" style="font-size:12px">' + esc(t('backup.dests.note') || '') + '</span>' +
    '</div>';
  if (!list.length) {
    html += '<div class="empty">' + esc(t('backup.dests.empty')) + '</div>';
  } else {
    html += '<div class="table-wrap"><table class="table" style="min-width:820px"><thead><tr>' +
      '<th>' + esc(t('backup.col.name')) + '</th>' +
      '<th>' + esc(t('backup.col.type')) + '</th>' +
      '<th>' + esc(t('backup.col.config')) + '</th>' +
      '<th>' + esc(t('backup.col.status')) + '</th>' +
      '<th>' + esc(t('backup.col.updated')) + '</th>' +
      '<th>' + esc(t('backup.col.actions')) + '</th>' +
      '</tr></thead><tbody>' +
      sl.rows.map(function (x) {
        return '<tr>' +
          '<td><div class="cell-main">' + esc(x.name) + '</div><div class="cell-sub">#' + x.id + '</div></td>' +
          '<td><span class="tag tag-blue">' + esc(backupTypeLabel(x.type)) + '</span></td>' +
          '<td><div class="mono cell-sub" style="color:var(--text-2)">' + esc(backupDestSummary(x)) + '</div></td>' +
          '<td><span class="tag ' + (x.enabled ? 'tag-green' : 'tag-default') + '">' + esc(x.enabled ? t('backup.plan.enabled') : t('backup.plan.disabled')) + '</span></td>' +
          '<td class="nowrap">' + esc(fmtTime(x.updated_at)) + '</td>' +
          '<td><div class="cell-actions">' +
            '<button type="button" class="btn-text" data-dest-act="test" data-id="' + x.id + '">' + esc(t('backup.test')) + '</button>' +
            '<button type="button" class="btn-text" data-dest-act="edit" data-id="' + x.id + '">' + esc(t('backup.edit')) + '</button>' +
            '<button type="button" class="btn-text danger" data-dest-act="del" data-id="' + x.id + '">' + esc(t('backup.delete')) + '</button>' +
          '</div></td>' +
        '</tr>';
      }).join('') +
      '</tbody></table></div>';
  }
  html += bqPagerHtml('destinations', sl.total, sl.q, sl.pages);
  body.innerHTML = html;
  bindBqPager(body, 'destinations', function () { paintBackupDestinations(body); });
  var newBtn = $('#btn-dest-new', body);
  if (newBtn) newBtn.addEventListener('click', function () { openDestModal(null); });
  $$('[data-dest-act]', body).forEach(function (b) {
    b.addEventListener('click', function () {
      var id = parseInt(b.getAttribute('data-id'), 10);
      var act = b.getAttribute('data-dest-act');
      var dest = (backupData().destinations || []).filter(function (x) { return x.id === id; })[0];
      if (!dest) return;
      if (act === 'edit') { openDestModal(dest); return; }
      if (act === 'test') {
        var old = b.textContent;
        b.disabled = true;
        b.textContent = t('backup.destModal.testing');
        api('/backups/destinations/test', { method: 'POST', body: { id: dest.id, type: dest.type, config: dest.config || {} } })
          .then(function (r) { toast(r.message || t('backup.destModal.test'), 'success'); })
          .catch(function (e) { toast(e.message || t('common.error'), 'error'); })
          .then(function () { b.disabled = false; b.textContent = old; });
        return;
      }
      if (act === 'del') {
        confirmModal(t('backup.destDeleteTitle'), t('backup.destDeleteMsg', { name: dest.name }), function () {
          return api('/backups/destinations/' + dest.id, { method: 'DELETE' }).then(function () {
            toast(t('backup.destDeleted'), 'success');
            return reloadBackups();
          });
        }, { okText: t('backup.delete') });
      }
    });
  });
}

/* ---------- 备份历史 ---------- */
export function paintBackupRuns(body) {
  var d = backupData();
  var isPrimary = state.adminRole === 'primary';
  var list = d.runs || [];
  var sl = bqSlice('runs', list);
  var html =
    '<div class="toolbar backup-toolbar">' +
      '<button type="button" class="btn btn-sm" id="btn-runs-refresh">' + esc(t('backup.refresh')) + '</button>' +
      '<span class="muted" style="font-size:12px">' + esc(t(isPrimary ? 'backup.runs.note' : 'backup.runs.readonlyNote')) + '</span>' +
    '</div>';
  if (!list.length) {
    html += '<div class="empty">' + esc(t('backup.runs.empty')) + '</div>';
  } else {
    html += '<div class="table-wrap"><table class="table" style="min-width:' + (isPrimary ? 1080 : 860) + 'px"><thead><tr>' +
      '<th>' + esc(t('backup.col.time')) + '</th>' +
      '<th>' + esc(t('backup.col.source')) + '</th>' +
      '<th>' + esc(t('backup.col.file')) + '</th>' +
      '<th>' + esc(t('backup.col.encrypt')) + '</th>' +
      '<th>' + esc(t('backup.col.status')) + '</th>' +
      '<th>' + esc(t(isPrimary ? 'backup.col.result' : 'backup.col.resultReadonly')) + '</th>' +
      (isPrimary ? '<th>' + esc(t('backup.col.actions')) + '</th>' : '') +
      '</tr></thead><tbody>' +
      sl.rows.map(function (r) {
        var dests = r.destinations || [];
        var hasOk = dests.some(function (x) { return x.status === 'success'; });
        var source = r.trigger === 'schedule' ? t('backup.trigger.schedule') : t('backup.trigger.manual');
        if (r.plan_id) source = (r.plan_name || t('backup.trigger.planFallback', { id: r.plan_id })) + ' · ' + source;
        var destHtml = '<span class="muted">—</span>';
        if (isPrimary) {
          if (dests.length) {
            destHtml = dests.map(function (x) {
              var cls = x.status === 'success' ? 'tag-green' : (x.status === 'pruned' ? 'tag-default' : 'tag-red');
              var lbl = x.status === 'success' ? '✓' : (x.status === 'pruned' ? t('backup.status.pruned') : '✗');
              return '<span class="tag ' + cls + '" title="' + esc(x.error || x.remote_path || '') + '">' + esc(x.name) + ' ' + lbl + '</span>';
            }).join(' ');
          }
        } else {
          var total = r.dest_total || 0;
          var ok = r.dest_ok || 0;
          var failed = r.dest_failed || 0;
          if (total > 0) {
            destHtml = '<span class="tag ' + (failed > 0 ? 'tag-orange' : 'tag-green') + '">' + esc(t('backup.destSummary', { ok: ok, total: total })) + '</span>';
          } else if (r.pruned) {
            destHtml = '<span class="tag tag-default">' + esc(t('backup.status.pruned')) + '</span>';
          }
        }
        var canRestore = hasOk && !r.pruned;
        var meta = r.meta || {};
        var metaBits = [];
        if (r.backup_type === 'full') {
          if (meta.attachments_files != null) metaBits.push(t('backup.meta.attachments', { n: meta.attachments_files }));
          if (meta.sends_files != null) metaBits.push(t('backup.meta.sends', { n: meta.sends_files }));
        }
        return '<tr>' +
          '<td class="nowrap">' + esc(fmtTime(r.created_at)) + '</td>' +
          '<td>' + esc(source) + '</td>' +
          '<td>' + (r.file_name ? '<div class="mono cell-main" style="font-weight:400">' + esc(r.file_name) + '</div>' : '—') +
            '<div class="cell-sub"><span class="tag ' + (r.backup_type === 'full' ? 'tag-blue' : 'tag-default') + '">' + esc(backupKindLabel(r.backup_type)) + '</span>' +
            (r.size_bytes ? ' · ' + esc(backupSize(r.size_bytes)) : '') + (metaBits.length ? ' · ' + esc(metaBits.join(' · ')) : '') + '</div></td>' +
          '<td><span class="tag ' + (r.encrypted ? 'tag-blue' : 'tag-default') + '">' + esc(r.encrypted ? t('backup.encrypted') : t('backup.plain')) + '</span></td>' +
          '<td>' + backupStatusTag(r.status, r.pruned) + (isPrimary && r.error ? '<div class="cell-sub" style="color:var(--danger);max-width:240px">' + esc(r.error) + '</div>' : '') + '</td>' +
          '<td><div class="tags">' + destHtml + '</div></td>' +
          (isPrimary ? '<td><div class="cell-actions">' +
            (hasOk && !r.pruned ? '<button type="button" class="btn-text" data-run-act="download" data-id="' + r.id + '">' + esc(t('backup.download')) + '</button>' : '') +
            (canRestore ? '<button type="button" class="btn-text" data-run-act="restore" data-id="' + r.id + '">' + esc(t('backup.restore')) + '</button>' : '') +
            '<button type="button" class="btn-text danger" data-run-act="del" data-id="' + r.id + '">' + esc(t('backup.delete')) + '</button>' +
          '</div></td>' : '') +
        '</tr>';
      }).join('') +
      '</tbody></table></div>';
  }
  html += bqPagerHtml('runs', sl.total, sl.q, sl.pages);
  body.innerHTML = html;
  bindBqPager(body, 'runs', function () { paintBackupRuns(body); });
  var refBtn = $('#btn-runs-refresh', body);
  if (refBtn) refBtn.addEventListener('click', function () { reloadBackups(); });
  if (!isPrimary) return;
  $$('[data-run-act]', body).forEach(function (b) {
    b.addEventListener('click', function () {
      var id = parseInt(b.getAttribute('data-id'), 10);
      var act = b.getAttribute('data-run-act');
      var run = (backupData().runs || []).filter(function (x) { return x.id === id; })[0];
      if (!run) return;
      if (act === 'download') {
        window.location.href = BASE + '/api/backups/runs/' + run.id + '/download';
        return;
      }
      if (act === 'restore') { openRestoreModal(run); return; }
      if (act === 'del') {
        confirmModal(t('backup.runDeleteTitle'), t('backup.runDeleteMsg'), function () {
          return api('/backups/runs/' + run.id + '/delete', { method: 'POST', body: {} }).then(function () {
            toast(t('backup.runDeleted'), 'success');
            return reloadBackups();
          });
        }, { okText: t('backup.delete') });
      }
    });
  });
}

/* ---------- 恢复与导入 ---------- */
export function paintBackupRestores(body) {
  var d = backupData();
  var list = d.restores || [];
  var sl = bqSlice('restores', list);
  var html =
    '<div class="toolbar backup-toolbar">' +
      '<button type="button" class="btn btn-primary btn-sm" id="btn-restore-upload">' + esc(t('backup.restoreModal.upload')) + '</button>' +
      '<span class="muted" style="font-size:12px">' + esc(t('backup.restores.note')) + '</span>' +
    '</div>' +
    (list.length ? '' : '<div class="empty">' + esc(t('backup.restores.empty')) + '</div>');
  if (list.length) {
    html += '<div class="table-wrap"><table class="table" style="min-width:1180px"><thead><tr>' +
      '<th>' + esc(t('backup.col.time')) + '</th>' +
      '<th>' + esc(t('backup.col.file')) + '</th>' +
      '<th>' + esc(t('backup.col.kind')) + '</th>' +
      '<th>' + esc(t('backup.col.status')) + '</th>' +
      '<th>' + esc(t('backup.restoreModal.preSnapshot')) + '</th>' +
      '<th>' + esc(t('backup.col.actions')) + '</th>' +
      '</tr></thead><tbody>' +
      sl.rows.map(function (x) {
        var status = x.status || 'pending';
        var source = x.source === 'upload' ? t('backup.source.upload') : t('backup.source.run');
        var sub = x.run_id ? '#' + x.run_id + ' · ' + source : source;
        var preLabel = x.kind === 'full' ? t('backup.restoreModal.preSnapshotFull') : t('backup.restoreModal.preSnapshot');
        var canRun = status === 'pending' || status === 'failed';
        var canDelete = status !== 'running';
        return '<tr>' +
          '<td class="nowrap">' + esc(fmtTime(x.created_at)) + '</td>' +
          '<td><div class="mono cell-main" style="font-weight:400">' + esc(x.file_name) + '</div><div class="cell-sub">' + esc(sub) + '</div></td>' +
          '<td><span class="tag ' + (x.kind === 'full' ? 'tag-blue' : 'tag-default') + '">' + esc(backupKindLabel(x.kind)) + '</span></td>' +
          '<td>' + restoreStatusTag(status) +
            (x.finished_at ? '<div class="cell-sub">' + esc(fmtTime(x.finished_at)) + '</div>' : '') +
            (x.output ? '<details class="restore-more"><summary>' + esc(t('backup.restoreModal.output')) + '</summary><pre class="restore-output">' + esc(x.output) + '</pre></details>' : '') +
          '</td>' +
          '<td><div class="cell-sub">' + esc(preLabel) + '</div>' +
            (x.pre_restore_host ? '<div class="mono cell-sub" style="color:var(--text-2);word-break:break-all">' + esc(x.pre_restore_host) + '</div>' : '<div class="muted cell-sub">—</div>') +
            (x.command ? '<details class="restore-more"><summary>' + esc(t('backup.restoreModal.commandMore')) + '</summary><div class="mono backup-cmd">' + esc(x.command) + '</div></details>' : '') +
          '</td>' +
          '<td><div class="cell-actions">' +
            (canRun ? '<button type="button" class="btn-text" data-restore-act="execute" data-id="' + x.id + '">' + esc(t('backup.restoreModal.execute')) + '</button>' : '') +
            (status === 'running' ? '<span class="muted" style="font-size:12px">' + esc(t('backup.restoreModal.execStarted')) + '</span>' : '') +
            (x.command ? '<button type="button" class="btn-text" data-restore-act="copy" data-id="' + x.id + '">' + esc(t('backup.restoreModal.copyCommand')) + '</button>' : '') +
            (canDelete ? '<button type="button" class="btn-text danger" data-restore-act="cancel" data-id="' + x.id + '">' + esc(t('backup.restoreModal.deleteStage')) + '</button>' : '') +
          '</div></td>' +
        '</tr>';
      }).join('') +
      '</tbody></table></div>';
  }
  html += bqPagerHtml('restores', sl.total, sl.q, sl.pages);
  body.innerHTML = html;
  bindBqPager(body, 'restores', function () { paintBackupRestores(body); });
  var uploadBtn = $('#btn-restore-upload', body);
  if (uploadBtn) uploadBtn.addEventListener('click', openUploadRestoreModal);
  $$('[data-restore-act]', body).forEach(function (b) {
    b.addEventListener('click', function () {
      var id = parseInt(b.getAttribute('data-id'), 10);
      var act = b.getAttribute('data-restore-act');
      var item = (backupData().restores || []).filter(function (x) { return x.id === id; })[0];
      if (!item) return;
      if (act === 'copy') { copyText(item.command, 'backup.restore.copyCmdDone'); return; }
      if (act === 'execute') {
        var what = item.kind === 'full' ? t('backup.restoreModal.execWhatFull') : t('backup.restoreModal.execWhatDb');
        confirmModal(t('backup.restoreModal.executeTitle'), t('backup.restoreModal.execMsg', { what: what }), function () {
          return api('/backups/restores/' + item.id + '/run', { method: 'POST', body: {} }).then(function () {
            toast(t('backup.restoreModal.execStarted'), 'success');
            setTimeout(function () { pollRestore(item.id, 0); }, 500);
            return reloadBackups();
          });
        }, { danger: true, okText: t('backup.restoreModal.execute') });
        return;
      }
      if (act === 'cancel') {
        confirmModal(t('backup.restore.cancelTitle'), t('backup.restore.cancelMsg'), function () {
          return api('/backups/restores/' + item.id + '/cancel', { method: 'POST', body: {} }).then(function () {
            toast(t('backup.restore.canceled'), 'success');
            return reloadBackups();
          });
        }, { okText: t('backup.restoreModal.deleteStage') });
      }
    });
  });
}

export function pollRestore(id, tries) {
  tries = tries || 0;
  api('/backups/restores/' + id).then(function (r) {
    var st = r.restore;
    var list = backupData().restores || [];
    var idx = -1;
    for (var i = 0; i < list.length; i++) {
      if (String(list[i].id) === String(id)) { idx = i; break; }
    }
    if (idx >= 0) list[idx] = st;
    if (st.status === 'running') {
      if (state.page === 'backups' && state.backupQuery.tab === 'restores') {
        var body = $('#backup-tab-body');
        if (body) paintBackupRestores(body);
      }
      if (tries < 450) setTimeout(function () { pollRestore(id, tries + 1); }, 2000);
      return;
    }
    var ok = st.status === 'success';
    toast(ok ? t('backup.restoreModal.execDone') : t('backup.restoreModal.execFailed'), ok ? 'success' : 'error', 8000);
    if (state.page === 'backups') reloadBackups();
  }).catch(function () {
    if (tries < 450) setTimeout(function () { pollRestore(id, tries + 1); }, 3000);
  });
}

/* ---------- 加密密钥弹窗 ---------- */
export function openEncSetModal() {
  openModal({
    title: t('backup.enc.setTitle'),
    bodyHtml:
      '<div class="field"><label class="field-label">' + esc(t('backup.enc.passLabel')) + '</label>' +
      '<input class="input" id="enc-set-pass" type="password" style="width:100%" autocomplete="new-password" placeholder="' + esc(t('backup.enc.passPlaceholder')) + '"></div>' +
      '<div class="field-hint">' + esc(t('backup.enc.passHint')) + '</div>',
    okText: t('common.save'),
    onOk: function (ctx) {
      var inp = ctx.modal.querySelector('#enc-set-pass');
      var v = inp ? inp.value.trim() : '';
      if (v.length < 8) { toast(t('backup.enc.passPlaceholder'), 'error'); return false; }
      return api('/backups/encryption', { method: 'POST', body: { passphrase: v } }).then(function () {
        toast(t('backup.enc.saved'), 'success');
        return reloadBackups();
      });
    }
  });
}

export function showBackupKeyModal(key, title) {
  openModal({
    title: title,
    bodyHtml:
      '<div class="field"><label class="field-label">' + esc(t('backup.enc.keyLabel')) + '</label>' +
      '<div class="field-row"><input class="input mono" id="enc-key-input" readonly value="' + esc(key) + '">' +
      '<button type="button" class="btn btn-sm" id="btn-enc-key-copy">' + esc(t('common.copy')) + '</button>' +
      (state.adminRole === 'primary' ? '<a class="btn btn-sm" id="btn-enc-key-download" href="' + BASE + '/api/backups/encryption/export">' + esc(t('backup.enc.download')) + '</a>' : '') + '</div>' +
      '<div class="field-hint">' + esc(t('backup.enc.keyHint')) + '</div></div>',
    okText: t('common.done'),
    wide: true,
    onMount: function (ctx) {
      var cp = ctx.modal.querySelector('#btn-enc-key-copy');
      if (cp) cp.addEventListener('click', function () { copyText(key, 'common.copied'); });
    }
  });
}

export function openEncGenerateModal() {
  var configured = !!(backupData().encryption && backupData().encryption.configured);
  confirmModal(t('backup.enc.generate'), configured ? t('backup.enc.genWarn') : t('backup.enc.genConfirm'), function () {
    return api('/backups/encryption/generate', { method: 'POST', body: {} }).then(function (r) {
      toast(t('backup.enc.generated'), 'success');
      reloadBackups();
      showBackupKeyModal(r.passphrase || '', t('backup.enc.genTitle'));
      return false;
    });
  }, { danger: configured, okText: t('backup.enc.generate') });
}

/* ---------- 手动备份弹窗 ---------- */
export function openRunNowModal() {
  var d = backupData();
  var dests = (d.destinations || []).filter(function (x) { return x.enabled; });
  if (!dests.length) {
    toast(t('backup.needDestFirst'), 'warning');
    state.backupQuery.tab = 'destinations';
    renderBackups();
    return;
  }
  var encConfigured = !!(d.encryption && d.encryption.configured);
  var targetsHtml = dests.map(function (x) {
    return '<div class="check-item">' + checkInline('run-target-' + x.id, x.name + '（' + backupTypeLabel(x.type) + '）', true) + '</div>';
  }).join('');
  openModal({
    title: t('backup.runModal.title'),
    wide: true,
    okText: t('backup.runNow'),
    okBusyText: t('common.processing'),
    bodyHtml:
      '<div class="tab-note">' + esc(t('backup.runModal.desc')) + '</div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.kind.label')) + '</label>' +
      '<select class="select" id="run-kind" style="width:100%">' +
        '<option value="full">' + esc(t('backup.kind.full')) + '</option>' +
        '<option value="db">' + esc(t('backup.kind.db')) + '</option>' +
      '</select><div class="field-hint">' + esc(t('backup.kind.hint')) + '</div></div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.runModal.targets')) + '</label>' + targetsHtml + '</div>' +
      '<div class="field">' + checkInline('run-encrypt', t('backup.runModal.encrypt'), false) + '</div>' +
      (encConfigured ? '' : '<div class="modal-warn" style="margin-bottom:0">' + esc(t('backup.noKeyHint')) + '</div>'),
    onOk: function (ctx) {
      var targets = [];
      $$('input[id^="run-target-"]', ctx.modal).forEach(function (c) {
        if (c.checked) targets.push(parseInt(c.id.replace('run-target-', ''), 10));
      });
      if (!targets.length) { toast(t('backup.runModal.needTarget'), 'error'); return false; }
      var enc = ctx.modal.querySelector('#run-encrypt');
      var kindSel = ctx.modal.querySelector('#run-kind');
      var body = { encrypt: !!(enc && enc.checked), targets: targets, backup_type: kindSel ? kindSel.value : 'full' };
      return api('/backups/run', { method: 'POST', body: body }).then(function (r) {
        var st = r.run && r.run.status;
        toast(st === 'partial' ? t('backup.runModal.partial') : t('backup.runModal.done'), st === 'partial' ? 'warning' : 'success');
        return reloadBackups();
      });
    }
  });
}

/* ---------- 计划编辑弹窗 ---------- */
export function openPlanModal(plan) {
  var d = backupData();
  var dests = d.destinations || [];
  if (!dests.length) {
    toast(t('backup.needDestFirst'), 'warning');
    state.backupQuery.tab = 'destinations';
    renderBackups();
    return;
  }
  var isEdit = !!plan;
  var p = plan || {
    name: '', enabled: true, backup_type: 'full', frequency: 'daily', time_of_day: '03:30', weekday: 0,
    interval_hours: 24, encrypt: false,
    targets: dests.filter(function (x) { return x.enabled; }).map(function (x) { return x.id; }),
    retain_count: 14, retain_days: 0
  };
  var selected = (p.targets || []).map(String);
  var encConfigured = !!(d.encryption && d.encryption.configured);
  var targetChecks = dests.map(function (x) {
    return '<div class="check-item">' + checkInline('pf-target-' + x.id, x.name + '（' + backupTypeLabel(x.type) + '）', selected.indexOf(String(x.id)) >= 0) + '</div>';
  }).join('');
  var weekOpts = [0, 1, 2, 3, 4, 5, 6].map(function (w) {
    return '<option value="' + w + '"' + ((p.weekday || 0) === w ? ' selected' : '') + '>' + esc(t('backup.weekday.' + w)) + '</option>';
  }).join('');
  var freqOpts = ['daily', 'weekly', 'interval'].map(function (f) {
    return '<option value="' + f + '"' + (p.frequency === f ? ' selected' : '') + '>' + esc(t('backup.freq.' + f)) + '</option>';
  }).join('');

  openModal({
    title: isEdit ? t('backup.planModal.titleEdit') : t('backup.planModal.titleNew'),
    wide: true,
    okText: t('common.save'),
    bodyHtml:
      '<div class="field"><label class="field-label">' + esc(t('backup.planModal.name')) + '</label>' +
      '<input class="input" id="pf-name" style="width:100%" value="' + esc(p.name || '') + '" placeholder="' + esc(t('backup.planModal.namePlaceholder')) + '"></div>' +
      '<div class="field">' + checkInline('pf-enabled', t('backup.planModal.enabled'), p.enabled !== false) + '</div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.kind.label')) + '</label>' +
        '<select class="select" id="pf-kind" style="width:100%">' +
          '<option value="full"' + (p.backup_type === 'full' ? ' selected' : '') + '>' + esc(t('backup.kind.full')) + '</option>' +
          '<option value="db"' + (p.backup_type === 'db' ? ' selected' : '') + '>' + esc(t('backup.kind.db')) + '</option>' +
        '</select><div class="field-hint">' + esc(t('backup.kind.hint')) + '</div></div>' +
      '<div class="form-grid-2">' +
        '<div class="field"><label class="field-label">' + esc(t('backup.planModal.frequency')) + '</label><select class="select" id="pf-frequency" style="width:100%">' + freqOpts + '</select></div>' +
        '<div class="field" id="pf-time-field"><label class="field-label">' + esc(t('backup.planModal.time')) + '</label><input class="input" id="pf-time" type="time" style="width:100%" value="' + esc(p.time_of_day || '03:30') + '"></div>' +
        '<div class="field" id="pf-weekday-field"><label class="field-label">' + esc(t('backup.planModal.weekday')) + '</label><select class="select" id="pf-weekday" style="width:100%">' + weekOpts + '</select></div>' +
        '<div class="field" id="pf-interval-field"><label class="field-label">' + esc(t('backup.planModal.interval')) + '</label><input class="input" id="pf-interval" type="number" min="1" max="720" style="width:100%" value="' + (p.interval_hours || 24) + '"><div class="field-hint">' + esc(t('backup.planModal.intervalHint')) + '</div></div>' +
      '</div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.planModal.targets')) + '</label>' + targetChecks + '</div>' +
      '<div class="field">' + checkInline('pf-encrypt', t('backup.planModal.encrypt'), !!p.encrypt) +
        '<div class="field-hint">' + esc(t('backup.planModal.encryptHint')) + '</div>' +
        (encConfigured ? '' : '<div class="modal-warn" style="margin:8px 0 0">' + esc(t('backup.noKeyHint')) + '</div>') + '</div>' +
      '<div class="form-grid-2">' +
        '<div class="field"><label class="field-label">' + esc(t('backup.planModal.retainCount')) + '</label><input class="input" id="pf-retain-count" type="number" min="0" style="width:100%" value="' + (p.retain_count == null ? 14 : p.retain_count) + '"><div class="field-hint">' + esc(t('backup.planModal.retainCountHint')) + '</div></div>' +
        '<div class="field"><label class="field-label">' + esc(t('backup.planModal.retainDays')) + '</label><input class="input" id="pf-retain-days" type="number" min="0" style="width:100%" value="' + (p.retain_days || 0) + '"><div class="field-hint">' + esc(t('backup.planModal.retainDaysHint')) + '</div></div>' +
      '</div>',
    onMount: function (ctx) {
      var freq = ctx.modal.querySelector('#pf-frequency');
      function updateFreq() {
        var f = freq.value;
        ctx.modal.querySelector('#pf-time-field').style.display = (f === 'daily' || f === 'weekly') ? '' : 'none';
        ctx.modal.querySelector('#pf-weekday-field').style.display = f === 'weekly' ? '' : 'none';
        ctx.modal.querySelector('#pf-interval-field').style.display = f === 'interval' ? '' : 'none';
      }
      freq.addEventListener('change', updateFreq);
      updateFreq();
    },
    onOk: function (ctx) {
      var m = ctx.modal;
      var name = m.querySelector('#pf-name').value.trim();
      if (!name) { toast(t('backup.planModal.needName'), 'error'); return false; }
      var targets = [];
      $$('input[id^="pf-target-"]', m).forEach(function (c) {
        if (c.checked) targets.push(parseInt(c.id.replace('pf-target-', ''), 10));
      });
      if (!targets.length) { toast(t('backup.planModal.needTargets'), 'error'); return false; }
      var freq = m.querySelector('#pf-frequency').value;
      var time = m.querySelector('#pf-time').value || '03:30';
      if ((freq === 'daily' || freq === 'weekly') && !/^([01]?\d|2[0-3]):[0-5]\d$/.test(time)) {
        toast(t('backup.planModal.badTime'), 'error');
        return false;
      }
      var body = {
        name: name,
        enabled: m.querySelector('#pf-enabled').checked,
        backup_type: m.querySelector('#pf-kind').value || 'full',
        frequency: freq,
        time_of_day: time,
        weekday: parseInt(m.querySelector('#pf-weekday').value, 10) || 0,
        interval_hours: parseInt(m.querySelector('#pf-interval').value, 10) || 24,
        encrypt: m.querySelector('#pf-encrypt').checked,
        targets: targets,
        retain_count: parseInt(m.querySelector('#pf-retain-count').value, 10) || 0,
        retain_days: parseInt(m.querySelector('#pf-retain-days').value, 10) || 0
      };
      if (isEdit) body.id = p.id;
      return api('/backups/plans', { method: 'POST', body: body }).then(function () {
        toast(t('backup.planModal.saved'), 'success');
        return reloadBackups();
      });
    }
  });
}

/* ---------- 存储目标编辑弹窗 ---------- */
export function openDestModal(dest) {
  var isEdit = !!dest;
  var d = dest || { name: '', type: 'local', enabled: true, config: { directory: '/backups' } };
  var cfg = d.config || {};
  var typeOpts = ['local', 'webdav', 's3'].map(function (tp) {
    return '<option value="' + tp + '"' + (d.type === tp ? ' selected' : '') + '>' + esc(backupTypeLabel(tp)) + '</option>';
  }).join('');
  var passPh = (isEdit && cfg.has_password) ? t('backup.destModal.passwordPlaceholder') : '';
  var secretPh = (isEdit && cfg.has_secret_key) ? t('backup.destModal.secretPlaceholder') : '';
  var bodyHtml =
    '<div class="form-grid-2">' +
      '<div class="field"><label class="field-label">' + esc(t('backup.col.name')) + '</label>' +
      '<input class="input" id="df-name" style="width:100%" value="' + esc(d.name || '') + '"></div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.destModal.type')) + '</label>' +
      '<select class="select" id="df-type" style="width:100%">' + typeOpts + '</select></div>' +
    '</div>' +
    '<div class="field">' + checkInline('df-enabled', t('backup.destModal.enabled'), d.enabled !== false) + '</div>' +
    '<div id="df-local">' +
      '<div class="field"><label class="field-label">' + esc(t('backup.destModal.localDir')) + '</label>' +
      '<input class="input" id="df-local-dir" style="width:100%" value="' + esc(cfg.directory || '/backups') + '" placeholder="/backups">' +
      '<div class="field-hint">' + esc(t('backup.destModal.localDirHint')) + '</div></div>' +
    '</div>' +
    '<div id="df-webdav">' +
      '<div class="field"><label class="field-label">' + esc(t('backup.destModal.url')) + '</label>' +
      '<input class="input" id="df-wd-url" style="width:100%" value="' + esc(cfg.url || '') + '" placeholder="' + esc(t('backup.destModal.urlPlaceholder')) + '"></div>' +
      '<div class="form-grid-2">' +
        '<div class="field"><label class="field-label">' + esc(t('backup.destModal.directory')) + '</label>' +
        '<input class="input" id="df-wd-dir" style="width:100%" value="' + esc(cfg.directory || 'vaultwarden') + '">' +
        '<div class="field-hint">' + esc(t('backup.destModal.directoryHint')) + '</div></div>' +
        '<div class="field"><label class="field-label">' + esc(t('backup.destModal.username')) + '</label>' +
        '<input class="input" id="df-wd-user" style="width:100%" autocomplete="off" value="' + esc(cfg.username || '') + '"></div>' +
      '</div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.destModal.password')) + '</label>' +
      '<input class="input" id="df-wd-pass" type="password" style="width:100%" autocomplete="new-password" value="" placeholder="' + esc(passPh) + '"></div>' +
      '<div class="field">' + checkInline('df-wd-tls', t('backup.destModal.verifyTls'), cfg.verify_tls !== false) + '</div>' +
    '</div>' +
    '<div id="df-s3">' +
      '<div class="form-grid-2">' +
        '<div class="field"><label class="field-label">' + esc(t('backup.destModal.endpoint')) + '</label>' +
        '<input class="input" id="df-s3-endpoint" style="width:100%" value="' + esc(cfg.endpoint_url || '') + '" placeholder="https://s3.example.com">' +
        '<div class="field-hint">' + esc(t('backup.destModal.endpointHint')) + '</div></div>' +
        '<div class="field"><label class="field-label">' + esc(t('backup.destModal.region')) + '</label>' +
        '<input class="input" id="df-s3-region" style="width:100%" value="' + esc(cfg.region || 'us-east-1') + '"></div>' +
      '</div>' +
      '<div class="form-grid-2">' +
        '<div class="field"><label class="field-label">' + esc(t('backup.destModal.bucket')) + '</label>' +
        '<input class="input" id="df-s3-bucket" style="width:100%" value="' + esc(cfg.bucket || '') + '"></div>' +
        '<div class="field"><label class="field-label">' + esc(t('backup.destModal.prefix')) + '</label>' +
        '<input class="input" id="df-s3-prefix" style="width:100%" value="' + esc(cfg.prefix || 'vaultwarden') + '"></div>' +
      '</div>' +
      '<div class="form-grid-2">' +
        '<div class="field"><label class="field-label">' + esc(t('backup.destModal.accessKey')) + '</label>' +
        '<input class="input" id="df-s3-ak" style="width:100%" autocomplete="off" value="' + esc(cfg.access_key || '') + '"></div>' +
        '<div class="field"><label class="field-label">' + esc(t('backup.destModal.secretKey')) + '</label>' +
        '<input class="input" id="df-s3-sk" type="password" style="width:100%" autocomplete="new-password" value="" placeholder="' + esc(secretPh) + '"></div>' +
      '</div>' +
      '<div class="field">' + checkInline('df-s3-path', t('backup.destModal.pathStyle'), !!cfg.path_style) +
        '<div class="field-hint">' + esc(t('backup.destModal.pathStyleHint')) + '</div></div>' +
    '</div>' +
    '<div class="backup-test-row"><button type="button" class="btn btn-sm" id="btn-df-test">' + esc(t('backup.destModal.test')) + '</button>' +
    '<span class="muted" id="df-test-msg" style="font-size:12px"></span></div>';

  function collect(mod) {
    var tp = mod.querySelector('#df-type').value;
    var out = {
      id: isEdit ? d.id : null,
      name: mod.querySelector('#df-name').value.trim(),
      type: tp,
      enabled: mod.querySelector('#df-enabled').checked,
      config: {}
    };
    if (tp === 'local') {
      out.config = { directory: mod.querySelector('#df-local-dir').value.trim() || '/backups' };
    } else if (tp === 'webdav') {
      out.config = {
        url: mod.querySelector('#df-wd-url').value.trim(),
        directory: mod.querySelector('#df-wd-dir').value.trim(),
        username: mod.querySelector('#df-wd-user').value.trim(),
        password: mod.querySelector('#df-wd-pass').value,
        verify_tls: mod.querySelector('#df-wd-tls').checked
      };
    } else {
      out.config = {
        endpoint_url: mod.querySelector('#df-s3-endpoint').value.trim(),
        region: mod.querySelector('#df-s3-region').value.trim() || 'us-east-1',
        bucket: mod.querySelector('#df-s3-bucket').value.trim(),
        prefix: mod.querySelector('#df-s3-prefix').value.trim(),
        access_key: mod.querySelector('#df-s3-ak').value.trim(),
        secret_key: mod.querySelector('#df-s3-sk').value,
        path_style: mod.querySelector('#df-s3-path').checked
      };
    }
    return out;
  }

  openModal({
    title: isEdit ? t('backup.destModal.titleEdit') : t('backup.destModal.titleNew'),
    wide: true,
    okText: t('common.save'),
    bodyHtml: bodyHtml,
    onMount: function (ctx) {
      var m = ctx.modal;
      var typeSel = m.querySelector('#df-type');
      function updateType() {
        var tp = typeSel.value;
        m.querySelector('#df-local').style.display = tp === 'local' ? '' : 'none';
        m.querySelector('#df-webdav').style.display = tp === 'webdav' ? '' : 'none';
        m.querySelector('#df-s3').style.display = tp === 's3' ? '' : 'none';
      }
      typeSel.addEventListener('change', updateType);
      updateType();
      var testBtn = m.querySelector('#btn-df-test');
      var msgEl = m.querySelector('#df-test-msg');
      testBtn.addEventListener('click', function () {
        var payload = collect(m);
        payload.id = isEdit && payload.type === d.type ? d.id : null;
        testBtn.disabled = true;
        var old = testBtn.textContent;
        testBtn.textContent = t('backup.destModal.testing');
        if (msgEl) msgEl.textContent = '';
        api('/backups/destinations/test', { method: 'POST', body: payload }).then(function (r) {
          if (msgEl) msgEl.textContent = r.message || '';
          toast(r.message || t('backup.destModal.test'), 'success');
        }).catch(function (e) {
          if (msgEl) msgEl.textContent = e.message || t('common.error');
          toast(e.message || t('common.error'), 'error');
        }).then(function () {
          testBtn.disabled = false;
          testBtn.textContent = old;
        });
      });
    },
    onOk: function (ctx) {
      var payload = collect(ctx.modal);
      if (!payload.name) { toast(t('backup.destModal.needName'), 'error'); return false; }
      if (payload.type === 'webdav' && !payload.config.url) { toast(t('backup.destModal.needUrl'), 'error'); return false; }
      if (payload.type === 's3' && (!payload.config.bucket || !payload.config.access_key)) {
        toast(t('backup.destModal.needBucket'), 'error');
        return false;
      }
      return api('/backups/destinations', { method: 'POST', body: payload }).then(function () {
        toast(t('backup.destModal.saved'), 'success');
        return reloadBackups();
      });
    }
  });
}

/* ---------- 恢复弹窗 ---------- */
export function openRestoreModal(run) {
  var okDests = (run.destinations || []).filter(function (x) { return x.status === 'success'; });
  var isFull = run.backup_type === 'full';
  var destSel = '<select class="select" id="rf-dest" style="width:100%">' + okDests.map(function (x) {
    return '<option value="' + x.destination_id + '">' + esc(x.name + '（' + backupTypeLabel(x.type) + '）') + '</option>';
  }).join('') + '</select>';
  openModal({
    title: t('backup.restoreModal.title'),
    wide: true,
    okText: t('backup.restoreModal.stage'),
    okBusyText: t('common.processing'),
    bodyHtml:
      '<div class="tab-note">' + esc(t(isFull ? 'backup.restoreModal.descFull' : 'backup.restoreModal.desc')) + '</div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.restoreModal.file')) + '</label>' +
      '<div class="mono">' + esc(run.file_name) + '</div>' +
      '<div class="cell-sub"><span class="tag ' + (isFull ? 'tag-blue' : 'tag-default') + '">' + esc(backupKindLabel(run.backup_type)) + '</span> ' +
      esc(fmtTime(run.created_at)) + ' · ' + esc(backupSize(run.size_bytes)) + ' · ' + esc(run.encrypted ? t('backup.encrypted') : t('backup.plain')) + '</div></div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.restoreModal.dest')) + '</label>' + destSel + '</div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.restoreModal.pass')) + '</label>' +
      '<input class="input" id="rf-pass" style="width:100%" autocomplete="off" value="" placeholder="' + esc(t('backup.restoreModal.passPlaceholder')) + '">' +
      '<div class="field-hint">' + esc(t('backup.restoreModal.passHint')) + '</div></div>',
    onOk: function (ctx) {
      var destId = parseInt(ctx.modal.querySelector('#rf-dest').value, 10);
      var pass = ctx.modal.querySelector('#rf-pass').value.trim();
      var payload = { destination_id: destId };
      if (pass) payload.passphrase = pass;
      return api('/backups/runs/' + run.id + '/restore', { method: 'POST', body: payload }).then(function (r) {
        toast(t('backup.restoreModal.staged'), 'success');
        reloadBackups();
        showRestoreResultModal(r.restore);
        return false;
      });
    }
  });
}

export function showRestoreResultModal(restore) {
  var what = restore.kind === 'full' ? t('backup.restoreModal.execWhatFull') : t('backup.restoreModal.execWhatDb');
  openModal({
    title: t('backup.restoreModal.staged'),
    wide: true,
    cancelText: t('backup.restoreModal.later'),
    okText: t('backup.restoreModal.execute'),
    okBusyText: t('common.processing'),
    bodyHtml:
      '<div class="tab-note">' + esc(t('backup.restoreModal.execMsg', { what: what })) + '</div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.restoreModal.commandTitle')) + '</label>' +
      '<div class="field-row"><input class="input mono" id="rf-cmd-input" readonly value="' + esc(restore.command) + '">' +
      '<button type="button" class="btn btn-sm" id="btn-rf-copy">' + esc(t('backup.restoreModal.copyCommand')) + '</button></div>' +
      '<div class="field-hint">' + esc(t('backup.restoreModal.refreshHint')) + '</div></div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.restoreModal.preSnapshot')) + '</label>' +
      '<div class="mono cell-sub">' + esc(restore.pre_restore_host || '—') + '</div></div>',
    onMount: function (ctx) {
      var cp = ctx.modal.querySelector('#btn-rf-copy');
      if (cp) cp.addEventListener('click', function () { copyText(restore.command, 'backup.restore.copyCmdDone'); });
    },
    onOk: function () {
      return api('/backups/restores/' + restore.id + '/run', { method: 'POST', body: {} }).then(function () {
        toast(t('backup.restoreModal.execStarted'), 'success');
        setTimeout(function () { pollRestore(restore.id, 0); }, 500);
        return reloadBackups();
      });
    }
  });
}

export function uploadBackupFileChunked(file, passphrase, onProgress) {
  var sid = null;
  return api('/backups/import/chunk/init', {
    method: 'POST',
    body: { file_name: file.name, total_size: file.size }
  }).then(function (init) {
    sid = init.id;
    var chunkSize = init.chunk_size;
    var totalChunks = init.total_chunks;
    function abort() {
      if (!sid) return;
      fetch(BASE + '/api/backups/import/chunk/' + encodeURIComponent(sid), {
        method: 'DELETE',
        headers: { 'X-VW-Admin': '1' },
        credentials: 'same-origin'
      }).catch(function () {});
    }
    function putChunk(idx, attempt) {
      var start = idx * chunkSize;
      var end = Math.min(file.size, start + chunkSize);
      return fetch(BASE + '/api/backups/import/chunk/' + encodeURIComponent(sid) + '/' + idx, {
        method: 'POST',
        headers: { 'X-VW-Admin': '1', 'Content-Type': 'application/octet-stream' },
        body: file.slice(start, end),
        credentials: 'same-origin',
        cache: 'no-store'
      }).then(function (res) {
        if (res.status === 401) {
          window.location.href = BASE + '/';
          return Promise.reject(new Error('unauthorized'));
        }
        return res.text().then(function (txt) {
          var data = null;
          try { data = txt ? JSON.parse(txt) : {}; } catch (e) { data = { ok: res.ok, message: txt }; }
          if (!res.ok || (data && data.ok === false)) {
            throw new Error((data && (data.error || data.message)) || ('HTTP ' + res.status));
          }
          return data;
        });
      }).catch(function (e) {
        if (attempt < 2 && e.message !== 'unauthorized') {
          return new Promise(function (resolve) { setTimeout(resolve, 800 * (attempt + 1)); })
            .then(function () { return putChunk(idx, attempt + 1); });
        }
        throw e;
      });
    }
    var chain = Promise.resolve();
    for (var i = 0; i < totalChunks; i++) {
      (function (idx) {
        chain = chain.then(function () {
          if (onProgress) onProgress(idx + 1, totalChunks, file.size);
          return putChunk(idx, 0);
        });
      })(i);
    }
    return chain.then(function () {
      if (onProgress) onProgress(totalChunks, totalChunks, file.size);
      return api('/backups/import/chunk/' + encodeURIComponent(sid) + '/complete', {
        method: 'POST', body: { passphrase: passphrase || '' }
      });
    }).catch(function (e) {
      abort();
      throw e;
    });
  });
}

export function openNotifyModal() {
  var cfg = (backupData().notify) || {};
  var sys = cfg.system_smtp || {};
  var source = cfg.smtp_source === 'custom' ? 'custom' : 'system';
  function val(k) { return cfg[k] == null ? '' : String(cfg[k]); }
  function secOpts(sel) {
    return ['starttls', 'ssl', 'none'].map(function (s) {
      return '<option value="' + s + '"' + (sel === s ? ' selected' : '') + '>' + esc(t('backup.notify.sec.' + s)) + '</option>';
    }).join('');
  }
  function systemHtml() {
    var missing = !sys.error || sys.error === '系统 SMTP 未配置';
    if (sys.available) {
      var secLabel = t('backup.notify.sec.' + (sys.security || 'starttls'));
      return '<div class="field-hint">' + esc(t('backup.notify.systemSummary', {
        host: sys.host || '',
        port: sys.port == null ? '' : sys.port,
        security: secLabel,
        from: sys.from || t('backup.notify.systemNoFrom')
      })) + '</div>';
    }
    var msg = missing ? t('backup.notify.systemMissing') : t('backup.notify.systemError', { msg: sys.error });
    return '<div class="field-hint" style="color:#cf1322">' + esc(msg) + '</div>';
  }
  openModal({
    title: t('backup.notify.title'),
    wide: true,
    okText: t('backup.notify.save'),
    okBusyText: t('common.saving'),
    bodyHtml:
      '<div class="tab-note">' + esc(t('backup.notify.hint')) + '</div>' +
      '<div class="field-row" style="flex-wrap:wrap;gap:12px;margin-bottom:10px">' +
        checkInline('nt-enabled', t('backup.notify.enabled'), cfg.enabled !== false) +
        checkInline('nt-success', t('backup.notify.success'), !!cfg.notify_success) +
      '</div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.notify.webhook')) + '</label>' +
      '<input class="input" id="nt-webhook" style="width:100%" value="' + esc(val('webhook_url')) + '" placeholder="https://example.com/hook"></div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.notify.source')) + '</label>' +
        '<div class="segmented" id="nt-smtp-source">' +
          '<button type="button" data-source="system" class="' + (source === 'system' ? 'active' : '') + '">' + esc(t('backup.notify.sourceSystem')) + '</button>' +
          '<button type="button" data-source="custom" class="' + (source === 'custom' ? 'active' : '') + '">' + esc(t('backup.notify.sourceCustom')) + '</button>' +
        '</div>' +
      '</div>' +
      '<div id="nt-system-smtp" style="margin-bottom:10px' + (source === 'system' ? '' : ';display:none') + '">' + systemHtml() + '</div>' +
      '<div id="nt-custom-smtp" style="' + (source === 'custom' ? '' : 'display:none') + '">' +
        '<div class="field-row" style="max-width:520px"><div class="field" style="flex:2"><label class="field-label">' + esc(t('backup.notify.smtpHost')) + '</label>' +
        '<input class="input" id="nt-smtp-host" value="' + esc(val('smtp_host')) + '" placeholder="smtp.example.com"></div>' +
        '<div class="field" style="flex:1"><label class="field-label">' + esc(t('backup.notify.smtpPort')) + '</label>' +
        '<input class="input" id="nt-smtp-port" type="number" value="' + esc(val('smtp_port') || '587') + '"></div>' +
        '<div class="field" style="flex:1"><label class="field-label">' + esc(t('backup.notify.smtpSecurity')) + '</label>' +
        '<select class="select" id="nt-smtp-sec" style="width:100%">' + secOpts(val('smtp_security') || 'starttls') + '</select></div></div>' +
        '<div class="field-row" style="max-width:520px"><div class="field" style="flex:1"><label class="field-label">' + esc(t('backup.notify.smtpUser')) + '</label>' +
        '<input class="input" id="nt-smtp-user" value="' + esc(val('smtp_username')) + '" autocomplete="off"></div>' +
        '<div class="field" style="flex:1"><label class="field-label">' + esc(t('backup.notify.smtpPass')) + '</label>' +
        '<input class="input" id="nt-smtp-pass" type="password" value="" autocomplete="new-password" placeholder="' + esc(cfg.has_smtp_password ? t('backup.notify.smtpPassKeep') : '') + '"></div></div>' +
        '<div class="field" style="max-width:520px"><label class="field-label">' + esc(t('backup.notify.smtpFrom')) + '</label>' +
        '<input class="input" id="nt-smtp-from" value="' + esc(val('smtp_from')) + '" placeholder="Vaultwarden <vw@example.com>"></div>' +
      '</div>' +
      '<div class="field" style="max-width:520px"><label class="field-label">' + esc(t('backup.notify.smtpTo')) + '</label>' +
      '<input class="input" id="nt-smtp-to" value="' + esc(val('smtp_to')) + '" placeholder="you@example.com, ops@example.com"></div>' +
      '<div class="card-extra" style="justify-content:flex-start">' +
        '<button type="button" class="btn btn-sm" id="nt-test">' + esc(t('backup.notify.test')) + '</button>' +
      '</div>',
    onMount: function (ctx) {
      var srcWrap = ctx.modal.querySelector('#nt-smtp-source');
      function applySource(v) {
        source = v;
        Array.prototype.forEach.call(srcWrap.querySelectorAll('button'), function (btn) {
          btn.classList.toggle('active', btn.getAttribute('data-source') === v);
        });
        ctx.modal.querySelector('#nt-system-smtp').style.display = v === 'system' ? '' : 'none';
        ctx.modal.querySelector('#nt-custom-smtp').style.display = v === 'custom' ? '' : 'none';
      }
      Array.prototype.forEach.call(srcWrap.querySelectorAll('button'), function (btn) {
        btn.addEventListener('click', function () { applySource(btn.getAttribute('data-source')); });
      });
      var testBtn = ctx.modal.querySelector('#nt-test');
      testBtn.addEventListener('click', function () {
        var old = testBtn.textContent;
        testBtn.disabled = true;
        testBtn.textContent = t('common.processing');
        api('/backups/notify/test', { method: 'POST', body: {} }).then(function () {
          toast(t('backup.notify.testSent'), 'success');
        }).catch(function (e) {
          toast(e.message || t('backup.notify.testFail'), 'error');
        }).then(function () {
          testBtn.disabled = false;
          testBtn.textContent = old;
        });
      });
    },
    onOk: function (ctx) {
      var m = ctx.modal;
      var payload = {
        enabled: m.querySelector('#nt-enabled').checked,
        notify_success: m.querySelector('#nt-success').checked,
        webhook_url: m.querySelector('#nt-webhook').value.trim(),
        smtp_source: source,
        smtp_to: m.querySelector('#nt-smtp-to').value.trim()
      };
      if (source === 'custom') {
        payload.smtp_host = m.querySelector('#nt-smtp-host').value.trim();
        payload.smtp_port = parseInt(m.querySelector('#nt-smtp-port').value, 10) || 587;
        payload.smtp_security = m.querySelector('#nt-smtp-sec').value;
        payload.smtp_username = m.querySelector('#nt-smtp-user').value.trim();
        payload.smtp_from = m.querySelector('#nt-smtp-from').value.trim();
        var pw = m.querySelector('#nt-smtp-pass').value;
        if (pw) payload.smtp_password = pw;
      }
      return api('/backups/notify', { method: 'POST', body: payload }).then(function (r) {
        if (!state.cache.backups) state.cache.backups = {};
        state.cache.backups.notify = r.config || {};
        toast(t('backup.notify.saved'), 'success');
        return reloadBackups();
      });
    }
  });
}

export function openUploadRestoreModal() {
  openModal({
    title: t('backup.restoreModal.uploadTitle'),
    wide: true,
    okText: t('backup.restoreModal.upload'),
    okBusyText: t('common.processing'),
    bodyHtml:
      '<div class="tab-note">' + esc(t('backup.restoreModal.uploadDesc')) + '</div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.restoreModal.uploadFile')) + '</label>' +
      '<input class="input" type="file" id="up-file" style="width:100%" accept=".sqlite3,.sqlite3.enc,.tar.gz,.tar.gz.enc,.enc,.gz"></div>' +
      '<div class="field"><label class="field-label">' + esc(t('backup.restoreModal.pass')) + '</label>' +
      '<input class="input" id="up-pass" type="password" style="width:100%" autocomplete="off" value="" placeholder="' + esc(t('backup.restoreModal.passPlaceholder')) + '">' +
      '<div class="field-hint">' + esc(t('backup.restoreModal.passHint')) + '</div></div>' +
      '<div class="field-hint">' + esc(t('backup.restoreModal.uploadLimitHint')) + '</div>' +
      '<div class="field-hint" id="up-progress"></div>',
    onOk: function (ctx) {
      var inp = ctx.modal.querySelector('#up-file');
      var f = inp && inp.files && inp.files[0];
      if (!f) { toast(t('backup.restoreModal.uploadNeedFile'), 'error'); return false; }
      var pass = (ctx.modal.querySelector('#up-pass').value || '').trim();
      var progress = ctx.modal.querySelector('#up-progress');
      return uploadBackupFileChunked(f, pass, function (cur, total) {
        if (progress) progress.textContent = t('backup.upload.progress', { cur: cur, total: total }) + ' (' + backupSize(Math.min(f.size, cur * (f.size / Math.max(total, 1)))) + ' / ' + backupSize(f.size) + ')';
      }).then(function (r) {
        toast(t('backup.restoreModal.uploadDone'), 'success');
        reloadBackups();
        showRestoreResultModal(r.restore);
        return false;
      });
    }
  });
}

