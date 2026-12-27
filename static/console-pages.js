import { $, $$, BASE, FIELD_HINTS_ZH, FIELD_ZH, ROLE_META, debounce, errorHtml, esc, fmtTime, fmtValue, loadingHtml, router, state, t } from './console-core.js';
import { api, confirmModal, openModal, renderShell, toast, typedConfirmModal, updateHeaderTitle } from './console-ui.js';

/* =========================================================
 * 页面：概览
 * ========================================================= */
export function loadOverview() {
  var errors = [];
  return Promise.all([
    api('/users').then(function (r) { state.cache.overviewUsers = r.users || []; }).catch(function (e) { errors.push(e.message); state.cache.overviewUsers = null; }),
    api('/orgs').then(function (r) { state.cache.overviewOrgs = r.data || { rows: [] }; }).catch(function (e) { errors.push(e.message); state.cache.overviewOrgs = null; }),
    api('/diagnostics').then(function (r) { state.cache.overviewDiag = r.data || {}; }).catch(function (e) { errors.push(e.message); state.cache.overviewDiag = null; })
  ]).then(function () {
    state.cache.overview = { errors: errors, loaded: true };
  });
}

export function renderOverview() {
  var view = $('#view');
  var d = state.cache.overview || { errors: [] };
  var users = state.cache.overviewUsers || [];
  var orgs = state.cache.overviewOrgs || { rows: [] };
  var diag = state.cache.overviewDiag || {};
  var enabled = users.filter(function (u) { return u.enabled; }).length;
  var disabled = users.filter(function (u) { return !u.enabled; }).length;
  var twofa = users.filter(function (u) { return u.two_factor_enabled; }).length;
  var orgCount = (orgs.rows || []).length;
  var curVer = diag.current_release || t('overview.unknown');
  var latestVer = diag.latest_release || '-';
  var upToDate = !!(diag.current_release && diag.latest_release && diag.current_release === diag.latest_release);
  var versionTag = diag.current_release && diag.latest_release
    ? (upToDate ? '<span class="tag tag-green">' + esc(t('overview.upToDate')) + '</span>' : '<span class="tag tag-orange">' + esc(t('overview.updateAvailable')) + '</span>')
    : '';

  var html = '';
  if (d.errors && d.errors.length) {
    html += '<div class="card"><div class="card-body"><div class="modal-warn" style="margin-bottom:0">' + esc(t('overview.partialError', { msg: d.errors.join('; ') })) + '</div></div></div>';
  }
  html +=
    '<div class="stats">' +
      '<div class="stat"><div class="stat-label">' + esc(t('overview.users')) + '</div><div class="stat-value">' + users.length + '</div><div class="stat-sub">' + esc(t('overview.usersSub', { enabled: enabled, disabled: disabled })) + '</div></div>' +
      '<div class="stat"><div class="stat-label">' + esc(t('overview.twofa')) + '</div><div class="stat-value">' + twofa + '</div><div class="stat-sub">' + esc(t('overview.twofaSub', { n: twofa })) + '</div></div>' +
      '<div class="stat"><div class="stat-label">' + esc(t('overview.orgs')) + '</div><div class="stat-value">' + orgCount + '</div><div class="stat-sub">' + esc(t('overview.orgsSub')) + '</div></div>' +
      '<div class="stat"><div class="stat-label">' + esc(t('overview.version')) + '</div><div class="stat-value" style="font-size:20px">' + esc(curVer) + '</div><div class="stat-sub">' + esc(t('overview.versionSub', { latest: latestVer })) + ' ' + versionTag + '</div></div>' +
    '</div>' +
    '<div class="card">' +
      '<div class="card-head"><div class="card-title">' + esc(t('overview.systemInfo')) + '</div>' +
        '<div class="card-extra"><span class="muted text-small">' + esc(t('overview.lastRefresh')) + '</span><button type="button" class="btn btn-sm" id="btn-overview-refresh">' + esc(t('common.refresh')) + '</button></div>' +
      '</div>' +
      '<div class="card-body">' +
        '<div class="kv">' +
          kvItem(t('overview.version'), curVer + (latestVer && latestVer !== '-' ? ' / ' + latestVer : '')) +
          kvItem(t('overview.webVault'), fmtValue(diag.active_web_release) + (diag.latest_web_release ? ' / ' + diag.latest_web_release : '')) +
          kvItem(t('overview.db'), fmtValue(diag.db_type) + (diag.db_version ? ' ' + diag.db_version : '')) +
          kvItem(t('overview.container'), (diag.running_within_container ? (diag.container_base_image || 'Docker') : 'Host') ) +
          kvItem(t('overview.os'), fmtValue(diag.host_os) + ' / ' + fmtValue(diag.host_arch)) +
          kvItem(t('overview.websocket'), diag.enable_websocket ? 'true' : 'false') +
          kvItem(t('overview.timezone'), fmtValue(diag.tz_env)) +
          kvItem(t('overview.serverTime'), fmtValue(diag.server_time_local || diag.server_time)) +
          kvItem(t('overview.internet'), diag.has_http_access ? 'true' : 'false') +
          kvItem('Domain', fmtValue(diag.admin_url)) +
        '</div>' +
        '<div class="actions-row" style="margin-top:14px">' +
          '<button type="button" class="btn btn-primary" data-go="users">' + esc(t('overview.goUsers')) + '</button>' +
          '<button type="button" class="btn" data-go="settings">' + esc(t('overview.goSettings')) + '</button>' +
          '<button type="button" class="btn" data-go="diagnostics">' + esc(t('overview.goDiagnostics')) + '</button>' +
        '</div>' +
      '</div>' +
    '</div>';
  view.innerHTML = html;

  $$('#view [data-go]').forEach(function (b) {
    b.addEventListener('click', function () { window.location.hash = '#/' + b.getAttribute('data-go'); });
  });
  var btn = $('#btn-overview-refresh');
  if (btn) btn.addEventListener('click', function () {
    btn.disabled = true;
    loadOverview().then(renderOverview).catch(function (e) { toast(e.message, 'error'); btn.disabled = false; });
  });
}

export function kvItem(k, v) {
  return '<div class="kv-item"><div class="kv-k">' + esc(k) + '</div><div class="kv-v">' + esc(v == null || v === '' ? '—' : v) + '</div></div>';
}

/* =========================================================
 * 页面：用户管理
 * ========================================================= */
export function loadUsers() {
  return api('/users').then(function (r) {
    state.cache.users = r.users || [];
  });
}

export function usersFiltered() {
  var q = state.usersQuery;
  var kw = q.search.trim().toLowerCase();
  return (state.cache.users || []).filter(function (u) {
    if (kw) {
      var hay = (u.email + ' ' + u.name + ' ' + u.id).toLowerCase();
      if (hay.indexOf(kw) < 0) return false;
    }
    if (q.status === 'enabled' && !u.enabled) return false;
    if (q.status === 'disabled' && u.enabled) return false;
    if (q.status === '2fa' && !u.two_factor_enabled) return false;
    if (q.type === 'platform' && u.admin_role) return false;
    if (q.type === 'admin' && !u.admin_role) return false;
    return true;
  });
}

export function renderUsers() {
  var view = $('#view');
  var total = (state.cache.users || []).length;
  view.innerHTML =
    '<div class="card">' +
      '<div class="card-head">' +
        '<div><div class="card-title">' + esc(t('users.title')) + '</div><div class="muted text-small">' + esc(t('common.total', { n: total })) + '</div></div>' +
        '<div class="card-extra">' +
          '<button type="button" class="btn" id="btn-users-refresh">' + esc(t('common.refresh')) + '</button>' +
          '<button type="button" class="btn" id="btn-users-sync">' + esc(t('users.syncRevision')) + '</button>' +
          '<button type="button" class="btn btn-primary" id="btn-users-invite">' + esc(t('users.invite')) + '</button>' +
        '</div>' +
      '</div>' +
      '<div class="card-body" style="padding-bottom:4px">' +
        '<div class="toolbar">' +
          '<input class="input search-input" id="users-search" placeholder="' + esc(t('users.searchPlaceholder')) + '" value="' + esc(state.usersQuery.search) + '">' +
          '<select class="select" id="users-status">' +
            ['all', 'enabled', 'disabled', '2fa'].map(function (s) {
              return '<option value="' + s + '"' + (state.usersQuery.status === s ? ' selected' : '') + '>' + esc(t('users.filter.' + s)) + '</option>';
            }).join('') +
          '</select>' +
          '<select class="select" id="users-type">' +
            ['all', 'platform', 'admin'].map(function (s) {
              return '<option value="' + s + '"' + (state.usersQuery.type === s ? ' selected' : '') + '>' + esc(t('users.type.' + s)) + '</option>';
            }).join('') +
          '</select>' +
          '<button type="button" class="btn btn-sm" id="btn-users-clear">' + esc(t('common.cancel')) + '</button>' +
        '</div>' +
      '</div>' +
      '<div id="users-area"></div>' +
    '</div>';

  function paintArea() {
    var area = $('#users-area');
    if (!area) return;
    var list = usersFiltered();
    var q = state.usersQuery;
    var totalCount = list.length;
    var size = q.pageSize === -1 ? Math.max(totalCount, 1) : q.pageSize;
    var pages = Math.max(1, Math.ceil(totalCount / size));
    if (q.page > pages) q.page = pages;
    if (q.page < 1) q.page = 1;
    var start = (q.page - 1) * size;
    var rows = q.pageSize === -1 ? list : list.slice(start, start + size);

    if (!rows.length) {
      area.innerHTML = '<div class="empty">' + esc(totalCount === 0 && !(state.cache.users || []).length ? t('common.empty') : t('common.empty')) + '</div>' + paginationHtml(totalCount, q, pages);
      bindArea();
      return;
    }

    var table =
      '<div class="table-wrap"><table class="table" style="min-width:980px"><thead><tr>' +
        '<th>' + esc(t('users.col.user')) + '</th>' +
        '<th>' + esc(t('users.col.created')) + '</th>' +
        '<th>' + esc(t('users.col.lastActive')) + '</th>' +
        '<th>' + esc(t('users.col.entries')) + '</th>' +
        '<th>' + esc(t('users.col.attachments')) + '</th>' +
        '<th>' + esc(t('users.col.orgs')) + '</th>' +
        '<th>' + esc(t('users.col.actions')) + '</th>' +
      '</tr></thead><tbody>' +
        rows.map(function (u) {
          var initial = (u.name || u.email || '?').slice(0, 1).toUpperCase();
          var tags = [];
          if (u.admin_role === 'primary') tags.push('<span class="tag tag-blue">' + esc(t('users.tag.primaryAdmin')) + '</span>');
          else if (u.admin_role === 'admin') tags.push('<span class="tag tag-cyan">' + esc(t('users.tag.admin')) + '</span>');
          if (u.two_factor_enabled) tags.push('<span class="tag tag-blue">' + esc(t('users.tag.2fa')) + '</span>');
          if (u.email_verified) tags.push('<span class="tag tag-green">' + esc(t('users.tag.verified')) + '</span>');
          else tags.push('<span class="tag tag-orange">' + esc(t('users.tag.unverified')) + '</span>');
          if (!u.enabled) tags.push('<span class="tag tag-red">' + esc(t('users.tag.disabled')) + '</span>');
          if (u.premium) tags.push('<span class="tag tag-gold">' + esc(t('users.tag.premium')) + '</span>');
          var orgHtml = '';
          if (u.orgs && u.orgs.length) {
            orgHtml = u.orgs.map(function (o) {
              var meta = ROLE_META[String(o.type)] || { key: '', cls: 'tag-default' };
              var roleLabel = meta.key ? t(meta.key) : (o.type || '?');
              var orgName = o.name || t('users.unknownOrg');
              if (u.protected) {
                return '<span class="tag ' + meta.cls + '" title="' + esc(orgName) + '">' + esc(orgName) + ' · ' + esc(roleLabel) + '</span>';
              }
              return '<button type="button" class="org-btn ' + meta.cls + '" data-org-role="' + esc(u.id) + '" data-org-uuid="' + esc(o.uuid) + '" data-org-name="' + esc(orgName) + '" data-org-type="' + esc(o.type) + '" title="' + esc(orgName) + '">' +
                esc(orgName) + ' · ' + esc(roleLabel) + '</button>';
            }).join(' ');
          } else {
            orgHtml = '<span class="muted">' + esc(t('users.noOrgs')) + '</span>';
          }
          var act = '';
          var actions = u.actions || [];
          if (u.protected) actions = [];
          if (actions.indexOf('enable') >= 0) act += '<button type="button" class="btn-text" data-user-act="enable" data-uid="' + esc(u.id) + '">' + esc(t('users.act.enable')) + '</button>';
          if (actions.indexOf('disable') >= 0) act += '<button type="button" class="btn-text" data-user-act="disable" data-uid="' + esc(u.id) + '">' + esc(t('users.act.disable')) + '</button>';
          if (actions.indexOf('remove2fa') >= 0) act += '<button type="button" class="btn-text" data-user-act="remove2fa" data-uid="' + esc(u.id) + '">' + esc(t('users.act.remove2fa')) + '</button>';
          if (actions.indexOf('deauth') >= 0) act += '<button type="button" class="btn-text" data-user-act="deauth" data-uid="' + esc(u.id) + '">' + esc(t('users.act.deauth')) + '</button>';
          if (actions.indexOf('resend_invite') >= 0) act += '<button type="button" class="btn-text" data-user-act="resend_invite" data-uid="' + esc(u.id) + '">' + esc(t('users.act.resend')) + '</button>';
          if (actions.indexOf('delete_sso') >= 0) act += '<button type="button" class="btn-text danger" data-user-act="delete_sso" data-uid="' + esc(u.id) + '">' + esc(t('users.act.deleteSso')) + '</button>';
          if (actions.indexOf('delete') >= 0) act += '<button type="button" class="btn-text danger" data-user-act="delete" data-uid="' + esc(u.id) + '">' + esc(t('users.act.delete')) + '</button>';

          return '<tr>' +
            '<td><div style="display:flex;gap:8px;align-items:flex-start"><span class="avatar" style="margin-top:1px">' + esc(initial) + '</span><div style="min-width:0"><div class="cell-main">' + esc(u.name || u.email) + '</div><div class="cell-sub">' + esc(u.email) + '</div><div class="tags" style="margin-top:4px">' + tags.join('') + '</div><div class="cell-sub mono" style="margin-top:3px" title="' + esc(u.id) + '">' + esc(u.id) + '</div></div></div></td>' +
            '<td class="nowrap">' + esc(fmtTime(u.created_at)) + '</td>' +
            '<td class="nowrap">' + esc(fmtTime(u.last_active)) + '</td>' +
            '<td>' + esc(u.entries || '—') + '</td>' +
            '<td>' + esc(u.attachments || '—') + '</td>' +
            '<td>' + orgHtml + '</td>' +
            '<td><div class="cell-actions">' + (act || '<span class="muted">—</span>') + '</div></td>' +
          '</tr>';
        }).join('') +
      '</tbody></table></div>' + paginationHtml(totalCount, q, pages);
    area.innerHTML = table;
    bindArea();
  }

  function bindArea() {
    var area = $('#users-area');
    if (!area) return;
    var pageSizeSel = $('#users-page-size', area);
    if (pageSizeSel) {
      pageSizeSel.addEventListener('change', function () {
        state.usersQuery.pageSize = parseInt(pageSizeSel.value, 10);
        state.usersQuery.page = 1;
        paintArea();
      });
    }
    $$('[data-page-nav]', area).forEach(function (b) {
      b.addEventListener('click', function () {
        var p = parseInt(b.getAttribute('data-page-nav'), 10);
        if (!isNaN(p)) { state.usersQuery.page = p; paintArea(); }
      });
    });
    $$('[data-user-act]', area).forEach(function (b) {
      b.addEventListener('click', function () {
        var uid = b.getAttribute('data-uid');
        var act = b.getAttribute('data-user-act');
        var u = (state.cache.users || []).filter(function (x) { return x.id === uid; })[0];
        if (u) handleUserAction(u, act);
      });
    });
    $$('[data-org-role]', area).forEach(function (b) {
      b.addEventListener('click', function () {
        var uid = b.getAttribute('data-org-role');
        var u = (state.cache.users || []).filter(function (x) { return x.id === uid; })[0];
        if (u) openOrgRoleModal(u, {
          uuid: b.getAttribute('data-org-uuid'),
          name: b.getAttribute('data-org-name'),
          type: b.getAttribute('data-org-type')
        });
      });
    });
  }

  var searchInput = $('#users-search');
  var debounced = debounce(function () {
    state.usersQuery.search = searchInput.value;
    state.usersQuery.page = 1;
    paintArea();
  }, 200);
  searchInput.addEventListener('input', debounced);
  $('#users-status').addEventListener('change', function (e) {
    state.usersQuery.status = e.target.value;
    state.usersQuery.page = 1;
    paintArea();
  });
  $('#users-type').addEventListener('change', function (e) {
    state.usersQuery.type = e.target.value;
    state.usersQuery.page = 1;
    paintArea();
  });
  $('#btn-users-clear').addEventListener('click', function () {
    state.usersQuery.search = '';
    state.usersQuery.status = 'all';
    state.usersQuery.type = 'all';
    state.usersQuery.page = 1;
    searchInput.value = '';
    $('#users-status').value = 'all';
    $('#users-type').value = 'all';
    paintArea();
  });
  $('#btn-users-refresh').addEventListener('click', function () {
    loadUsers().then(function () { paintArea(); }).catch(function (e) { toast(e.message, 'error'); });
  });
  $('#btn-users-invite').addEventListener('click', openInviteModal);
  $('#btn-users-sync').addEventListener('click', openSyncModal);

  paintArea();
}

export function reloadUsersArea() {
  return loadUsers().then(function () {
    if (state.page === 'users') renderUsers();
  });
}

export function handleUserAction(u, act) {
  if (!u || u.protected) return;
  if (act === 'delete') {
    typedConfirmModal({
      title: t('users.deleteTitle'),
      msg: t('users.deleteMsg', { email: u.email }),
      label: t('users.deleteConfirmLabel', { email: u.email }),
      expected: u.email,
      okText: t('common.delete'),
      onOk: function () {
        return api('/users/' + encodeURIComponent(u.id) + '/delete', { method: 'POST', body: {} }).then(function () {
          toast(t('users.deleteDone'), 'success');
          return reloadUsersArea().then(function () { return true; });
        });
      }
    });
    return;
  }
  if (act === 'delete_sso') {
    typedConfirmModal({
      title: t('users.deleteSsoTitle'),
      msg: t('users.deleteSsoMsg', { email: u.email }),
      label: t('users.deleteSsoConfirmLabel', { email: u.email }),
      expected: u.email,
      okText: t('common.delete'),
      onOk: function () {
        return api('/users/' + encodeURIComponent(u.id) + '/delete-sso', { method: 'POST', body: {} }).then(function () {
          toast(t('users.deleteSsoDone'), 'success');
          return reloadUsersArea().then(function () { return true; });
        });
      }
    });
    return;
  }
  if (act === 'remove2fa') {
    confirmModal(t('users.remove2faTitle'), t('users.remove2faMsg', { email: u.email }),
      function () { return api('/users/' + encodeURIComponent(u.id) + '/remove-2fa', { method: 'POST', body: {} }).then(function () { toast(t('common.done'), 'success'); return reloadUsersArea().then(function () { return true; }); }); });
    return;
  }
  if (act === 'deauth') {
    confirmModal(t('users.deauthTitle'), t('users.deauthMsg', { email: u.email }),
      function () { return api('/users/' + encodeURIComponent(u.id) + '/deauth', { method: 'POST', body: {} }).then(function () { toast(t('common.done'), 'success'); return reloadUsersArea().then(function () { return true; }); }); });
    return;
  }
  if (act === 'disable') {
    confirmModal(t('users.disableTitle'), t('users.disableMsg', { email: u.email }),
      function () { return api('/users/' + encodeURIComponent(u.id) + '/disable', { method: 'POST', body: {} }).then(function () { toast(t('common.done'), 'success'); return reloadUsersArea().then(function () { return true; }); }); });
    return;
  }
  if (act === 'enable') {
    confirmModal(t('users.enableTitle'), t('users.enableMsg', { email: u.email }),
      function () { return api('/users/' + encodeURIComponent(u.id) + '/enable', { method: 'POST', body: {} }).then(function () { toast(t('common.done'), 'success'); return reloadUsersArea().then(function () { return true; }); }); },
      { danger: false });
    return;
  }
  if (act === 'resend_invite') {
    confirmModal(t('users.resendTitle'), t('users.resendMsg', { email: u.email }),
      function () { return api('/users/' + encodeURIComponent(u.id) + '/resend-invite', { method: 'POST', body: {} }).then(function () { toast(t('common.done'), 'success'); return reloadUsersArea().then(function () { return true; }); }); },
      { danger: false });
    return;
  }
}

export function openOrgRoleModal(user, org) {
  if (!user || user.protected) return;
  var currentType = String(org.type);
  if (!ROLE_META[currentType]) currentType = '2';
  var body =
    '<div class="muted" style="margin-bottom:10px">' + esc(t('users.roleMsg', { email: user.email, org: org.name || t('users.unknownOrg') })) + '</div>' +
    '<div class="radio-list">' +
      ['0', '1', '2', '3', '4'].map(function (tp) {
        return '<label class="radio-item"><input type="radio" name="org-role" value="' + tp + '"' + (tp === currentType ? ' checked' : '') + '><span>' + esc(t('users.role.' + tp)) + '</span></label>';
      }).join('') +
    '</div>';
  openModal({
    title: t('users.roleTitle'),
    bodyHtml: body,
    okText: t('users.roleOk'),
    onOk: function (ctx) {
      var checked = ctx.modal.querySelector('input[name="org-role"]:checked');
      var v = checked ? checked.value : currentType;
      return api('/users/org-type', {
        method: 'POST',
        body: { user_uuid: user.id, org_uuid: org.uuid, user_type: v }
      }).then(function () {
        toast(t('users.roleDone'), 'success');
        return reloadUsersArea().then(function () { return true; });
      });
    }
  });
}

export function openInviteModal() {
  openModal({
    title: t('users.inviteTitle'),
    bodyHtml:
      '<div class="muted" style="margin-bottom:10px">' + esc(t('users.inviteMsg')) + '</div>' +
      '<div class="field"><label class="field-label">' + esc(t('users.inviteEmail')) + '</label>' +
      '<input class="input" id="invite-email" style="width:100%" type="email" placeholder="' + esc(t('users.invitePlaceholder')) + '" autocomplete="off"></div>',
    okText: t('users.inviteOk'),
    onMount: function (ctx) {
      var inp = ctx.modal.querySelector('#invite-email');
      inp.addEventListener('keydown', function (e) { if (e.key === 'Enter' && !ctx.okBtn.disabled) ctx.okBtn.click(); });
    },
    onOk: function (ctx) {
      var email = (ctx.modal.querySelector('#invite-email').value || '').trim();
      if (!email) { toast(t('users.inviteEmail'), 'error'); return false; }
      return api('/users/invite', { method: 'POST', body: { email: email } }).then(function () {
        toast(t('users.inviteDone'), 'success');
        return reloadUsersArea().then(function () { return true; });
      });
    }
  });
}

export function openSyncModal() {
  confirmModal(t('users.syncTitle'), t('users.syncMsg'), function () {
    return api('/users/update-revision', { method: 'POST', body: {} }).then(function () {
      toast(t('users.syncDone'), 'success');
      return reloadUsersArea().then(function () { return true; });
    });
  }, { danger: false, okText: t('users.syncOk') });
}

/* =========================================================
 * 分页组件
 * ========================================================= */
export function paginationHtml(total, q, pages) {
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
      '<button type="button" class="page-btn" data-page-nav="' + (q.page - 1) + '"' + (q.page <= 1 ? ' disabled' : '') + '>' + esc(t('common.prev')) + '</button>' +
      (from > 1 ? '<button type="button" class="page-btn" data-page-nav="1">1</button>' + (from > 2 ? '<span class="muted">…</span>' : '') : '') +
      nums.map(function (n) {
        return '<button type="button" class="page-btn' + (n === q.page ? ' active' : '') + '" data-page-nav="' + n + '">' + n + '</button>';
      }).join('') +
      (to < pages ? (to < pages - 1 ? '<span class="muted">…</span>' : '') + '<button type="button" class="page-btn" data-page-nav="' + pages + '">' + pages + '</button>' : '') +
      '<button type="button" class="page-btn" data-page-nav="' + (q.page + 1) + '"' + (q.page >= pages ? ' disabled' : '') + '>' + esc(t('common.next')) + '</button>';
  }
  return '<div class="pagination">' +
    '<div class="pagination-left"><span>' + esc(t('common.total', { n: total })) + '</span>' +
    '<span>' + esc(t('common.perPage')) + '</span><select class="select input-sm" id="users-page-size">' + sizeOpts + '</select></div>' +
    '<div class="pagination-right">' + right + '</div>' +
  '</div>';
}

/* =========================================================
 * 页面：组织管理
 * ========================================================= */
export function loadOrgs() {
  return api('/orgs').then(function (r) {
    state.cache.orgs = r.data || { headers: [], rows: [] };
  });
}

export function orgsFiltered() {
  var data = state.cache.orgs || { rows: [] };
  var kw = state.orgQuery.search.trim().toLowerCase();
  return (data.rows || []).filter(function (r) {
    if (!kw) return true;
    var hay = ((r.name || '') + ' ' + (r.uuid || '') + ' ' + (r.billing_email || '') + ' ' + (r.cells || []).join(' ')).toLowerCase();
    return hay.indexOf(kw) >= 0;
  });
}

export function renderOrgs() {
  var view = $('#view');
  var data = state.cache.orgs || { headers: [], rows: [] };
  view.innerHTML =
    '<div class="card">' +
      '<div class="card-head">' +
        '<div><div class="card-title">' + esc(t('orgs.title')) + '</div><div class="muted text-small">' + esc(t('common.total', { n: (data.rows || []).length })) + '</div></div>' +
        '<div class="card-extra"><button type="button" class="btn" id="btn-orgs-refresh">' + esc(t('common.refresh')) + '</button></div>' +
      '</div>' +
      '<div class="card-body" style="padding-bottom:4px">' +
        '<div class="toolbar"><input class="input search-input" id="orgs-search" placeholder="' + esc(t('orgs.searchPlaceholder')) + '" value="' + esc(state.orgQuery.search) + '">' +
        '<button type="button" class="btn btn-sm" id="btn-orgs-clear">' + esc(t('common.cancel')) + '</button></div>' +
      '</div>' +
      '<div id="orgs-area"></div>' +
    '</div>';

  function paintArea() {
    var area = $('#orgs-area');
    if (!area) return;
    var list = orgsFiltered();
    var q = state.orgQuery;
    var total = list.length;
    var size = q.pageSize === -1 ? Math.max(total, 1) : q.pageSize;
    var pages = Math.max(1, Math.ceil(total / size));
    if (q.page > pages) q.page = pages;
    if (q.page < 1) q.page = 1;
    var start = (q.page - 1) * size;
    var rows = q.pageSize === -1 ? list : list.slice(start, start + size);
    if (!rows.length) {
      area.innerHTML = '<div class="empty">' + esc(t('orgs.empty')) + '</div>' + orgPagination(total, q, pages);
      bindArea();
      return;
    }
    var colCount = Math.max((data.headers || []).length, 6);
    var headers = [];
    for (var i = 0; i < colCount; i++) {
      var h = (data.headers || [])[i];
      var label = h && h.label ? h.label : '';
      var cls = h && h.class ? h.class : '';
      var key = 'orgs.col.' + i;
      if (cls === 'vw-org-details') label = t('orgs.col.0');
      else if (cls === 'vw-users' || cls === 'vw-org-users') label = t('orgs.col.1');
      else if (cls === 'vw-entries' || cls === 'vw-org-entries') label = t('orgs.col.2');
      else if (cls === 'vw-attachments' || cls === 'vw-org-attachments') label = t('orgs.col.3');
      else if (cls === 'vw-misc' || cls === 'vw-org-misc') label = t('orgs.col.4');
      else if (cls === 'vw-actions' || cls === 'vw-org-actions' || i === colCount - 1) label = t('orgs.col.5');
      if (!label) label = t(key);
      headers.push('<th>' + esc(label) + '</th>');
    }
    var body = rows.map(function (r) {
      var cells = r.cells || [];
      var tds = [];
      for (var i = 0; i < colCount; i++) {
        var h = (data.headers || [])[i];
        var cls = h && h.class ? h.class : '';
        var isAction = cls === 'vw-actions' || cls === 'vw-org-actions' || i === colCount - 1;
        if (isAction) {
          tds.push('<td>' + (state.adminRole === 'primary' ? '<button type="button" class="btn-text danger" data-org-delete="' + esc(r.uuid) + '"' + (!r.uuid ? ' disabled' : '') + '>' + esc(t('common.delete')) + '</button>' : '<span class="muted">—</span>') + '</td>');
        } else if (i === 0) {
          var name = r.name || cells[i] || r.uuid;
          tds.push('<td><div class="cell-main">' + esc(name) + '</div>' + (r.uuid ? '<div class="cell-sub mono">' + esc(r.uuid) + '</div>' : '') + (r.billing_email ? '<div class="cell-sub">' + esc(r.billing_email) + '</div>' : '') + '</td>');
        } else {
          var val = cells[i];
          tds.push('<td>' + esc(val == null || val === '' ? '—' : val) + '</td>');
        }
      }
      return '<tr>' + tds.join('') + '</tr>';
    }).join('');
    area.innerHTML = '<div class="table-wrap"><table class="table" style="min-width:820px"><thead><tr>' + headers.join('') + '</tr></thead><tbody>' + body + '</tbody></table></div>' + orgPagination(total, q, pages);
    bindArea();
  }

  function orgPagination(total, q, pages) {
    var sizes = [10, 25, 50, 100, -1];
    var sizeOpts = sizes.map(function (s) {
      return '<option value="' + s + '"' + (q.pageSize === s ? ' selected' : '') + '>' + (s === -1 ? esc(t('common.allPages')) : s) + '</option>';
    }).join('');
    var right = '';
    if (q.pageSize !== -1 && pages > 1) {
      right =
        '<button type="button" class="page-btn" data-org-page="' + (q.page - 1) + '"' + (q.page <= 1 ? ' disabled' : '') + '>' + esc(t('common.prev')) + '</button>' +
        '<span class="muted" style="padding:0 6px">' + q.page + ' / ' + pages + '</span>' +
        '<button type="button" class="page-btn" data-org-page="' + (q.page + 1) + '"' + (q.page >= pages ? ' disabled' : '') + '>' + esc(t('common.next')) + '</button>';
    }
    return '<div class="pagination">' +
      '<div class="pagination-left"><span>' + esc(t('common.total', { n: total })) + '</span><span>' + esc(t('common.perPage')) + '</span><select class="select input-sm" id="orgs-page-size">' + sizeOpts + '</select></div>' +
      '<div class="pagination-right">' + right + '</div>' +
    '</div>';
  }

  function bindArea() {
    var area = $('#orgs-area');
    if (!area) return;
    var sel = $('#orgs-page-size', area);
    if (sel) sel.addEventListener('change', function () {
      state.orgQuery.pageSize = parseInt(sel.value, 10);
      state.orgQuery.page = 1;
      paintArea();
    });
    $$('[data-org-page]', area).forEach(function (b) {
      b.addEventListener('click', function () {
        var p = parseInt(b.getAttribute('data-org-page'), 10);
        if (!isNaN(p)) { state.orgQuery.page = p; paintArea(); }
      });
    });
    $$('[data-org-delete]', area).forEach(function (b) {
      b.addEventListener('click', function () {
        var uuid = b.getAttribute('data-org-delete');
        var r = (data.rows || []).filter(function (x) { return x.uuid === uuid; })[0] || { uuid: uuid, name: '' };
        typedConfirmModal({
          title: t('orgs.deleteTitle'),
          msg: t('orgs.deleteMsg', { name: r.name || r.uuid }),
          label: t('orgs.deleteConfirmLabel', { uuid: uuid }),
          expected: uuid,
          okText: t('common.delete'),
          onOk: function () {
            return api('/orgs/' + encodeURIComponent(uuid) + '/delete', { method: 'POST', body: {} }).then(function () {
              toast(t('orgs.deleteDone'), 'success');
              return loadOrgs().then(function () { if (state.page === 'orgs') renderOrgs(); return true; });
            });
          }
        });
      });
    });
  }

  var searchInput = $('#orgs-search');
  searchInput.addEventListener('input', debounce(function () {
    state.orgQuery.search = searchInput.value;
    state.orgQuery.page = 1;
    paintArea();
  }, 200));
  $('#btn-orgs-clear').addEventListener('click', function () {
    state.orgQuery.search = '';
    state.orgQuery.page = 1;
    searchInput.value = '';
    paintArea();
  });
  $('#btn-orgs-refresh').addEventListener('click', function () {
    loadOrgs().then(function () { state.cache.orgs = state.cache.orgs; renderOrgs(); }).catch(function (e) { toast(e.message, 'error'); });
  });

  paintArea();
}

/* =========================================================
 * 页面：系统设置
 * ========================================================= */
export function loadSettings() {
  return api('/settings').then(function (r) {
    var data = r.data || { groups: [] };
    state.cache.settings = data;
    state.settingsValues = {};
    data.groups.forEach(function (g) {
      g.fields.forEach(function (f) {
        if (f.readonly) return;
        if (f.name) state.settingsValues[f.name] = f.type === 'checkbox' ? !!f.value : (f.value == null ? '' : String(f.value));
      });
    });
    state.settingsDirty = false;
    if (!state.activeGroup) {
      var first = data.groups.filter(function (g) { return !g.readonly && g.id !== 'database'; })[0];
      state.activeGroup = first ? first.id : null;
    }
    if (state.activeGroup && !data.groups.some(function (g) { return g.id === state.activeGroup; })) {
      state.activeGroup = data.groups.length ? data.groups[0].id : null;
    }
  });
}

export function groupTitle(g) {
  var k = 'settings.group.' + g.id;
  var tr = t(k);
  if (tr !== k) return tr;
  return g.title || g.id;
}

export function fieldLabel(f) {
  if (state.locale === 'zh-CN' && FIELD_ZH[f.key]) return FIELD_ZH[f.key];
  return f.label || f.key;
}

export function fieldDesc(f) {
  if (state.locale === 'zh-CN') {
    if (FIELD_HINTS_ZH[f.key]) return FIELD_HINTS_ZH[f.key];
    return '';
  }
  return f.description || '';
}

export function renderSettings() {
  var view = $('#view');
  var data = state.cache.settings || { groups: [] };
  var groups = (data.groups || []).filter(function (g) { return g.id !== 'database' && (g.fields || []).length; });
  var active = groups.filter(function (g) { return g.id === state.activeGroup; })[0] || groups[0];
  if (!active) {
    view.innerHTML = '<div class="card"><div class="empty">' + esc(t('common.empty')) + '</div></div>';
    return;
  }
  state.activeGroup = active.id;
  var tabs = groups.map(function (g) {
    return '<button type="button" class="tab' + (g.id === active.id ? ' active' : '') + '" data-group="' + esc(g.id) + '">' + esc(groupTitle(g)) + '</button>';
  }).join('');
  var bodyHtml = active.readonly ? renderReadonlyGroup(active) : renderEditableGroup(active);
  if (active.id === 'smtp') {
    bodyHtml =
      '<div class="card" style="box-shadow:none;margin-bottom:12px">' +
        '<div class="card-body" style="padding:10px 12px">' +
          '<div class="card-title" style="margin-bottom:6px">' + esc(t('settings.smtpTest')) + '</div>' +
          '<div class="field-row" style="max-width:520px">' +
            '<input class="input" id="smtp-test-email" type="email" placeholder="' + esc(t('settings.smtpTestPlaceholder')) + '">' +
            '<button type="button" class="btn" id="btn-smtp-test">' + esc(t('settings.smtpTestBtn')) + '</button>' +
          '</div>' +
          '<div class="field-hint">' + esc(t('settings.smtpTestHint')) + '</div>' +
        '</div>' +
      '</div>' + bodyHtml;
  }

  var langCard =
    '<div class="card">' +
      '<div class="card-body settings-lang-row">' +
        '<div><div class="card-title">' + esc(t('settings.language')) + '</div><div class="muted" style="font-size:12px;margin-top:2px">' + esc(t('settings.languageHint')) + '</div></div>' +
        '<div class="segmented" id="settings-locale-switch">' +
          '<button type="button" data-locale="zh-CN" class="' + (state.locale === 'zh-CN' ? 'active' : '') + '">中文</button>' +
          '<button type="button" data-locale="en" class="' + (state.locale === 'en' ? 'active' : '') + '">English</button>' +
        '</div>' +
      '</div>' +
    '</div>';

  var dbBtns = state.adminRole === 'primary'
    ? '<button type="button" class="btn" id="btn-backup">' + esc(t('settings.backup')) + '</button>'
    : '';
  dbBtns += '<button type="button" class="btn btn-danger-ghost" id="btn-reset">' + esc(t('settings.reset')) + '</button>';
  view.innerHTML =
    langCard +
    '<div class="card">' +
      '<div class="card-head">' +
        '<div><div class="card-title">' + esc(t('settings.title')) + '</div><div class="muted text-small" id="dirty-hint">' + (state.settingsDirty ? esc(t('settings.unsaved')) : '') + '</div></div>' +
        '<div class="card-extra">' +
          '<button type="button" class="btn" id="btn-settings-reload">' + esc(t('common.reload')) + '</button>' +
          '<button type="button" class="btn btn-primary" id="btn-settings-save">' + esc(t('common.save')) + '</button>' +
        '</div>' +
      '</div>' +
      '<div class="tabs" id="settings-tabs">' + tabs + '</div>' +
      '<div class="tab-body" id="settings-body">' + bodyHtml + '</div>' +
    '</div>' +
    '<div class="card">' +
      '<div class="card-head"><div class="card-title">' + esc(t('settings.database')) + '</div></div>' +
      '<div class="card-body">' +
        '<div class="actions-row">' +
          dbBtns +
        '</div>' +
        '<div class="field-hint" style="margin-top:8px">' + esc(t('settings.databaseHint')) + '</div>' +
      '</div>' +
    '</div>';

  bindSettingsEvents();
}

export function renderEditableGroup(g) {
  var items = g.fields.map(function (f) {
    if (f.readonly) return '';
    var name = f.name || f.key;
    var val = state.settingsValues[name];
    if (val === undefined) val = f.value == null ? '' : f.value;
    var full = (f.type === 'text' || f.type === 'password' || f.type === 'textarea' || f.type === 'select');
    var control = '';
    if (f.key === 'admin_token') {
      control = '<input class="input" type="text" value="" placeholder="' + esc(t('settings.adminTokenManaged')) + '" disabled>';
    } else if (f.type === 'checkbox') {
      control = '<label class="switch"><input type="checkbox" data-cfg-name="' + esc(name) + '"' + (val ? ' checked' : '') + '><span class="slider"></span></label>';
    } else if (f.type === 'number') {
      control = '<input class="input" type="number" data-cfg-name="' + esc(name) + '" value="' + esc(val) + '" placeholder="' + esc(f.placeholder || '') + '">';
    } else if (f.type === 'password') {
      var ph = f.has_value ? t('settings.passwordSet') : t('settings.passwordEmpty');
      control = '<div class="password-wrap"><input class="input" type="password" data-cfg-name="' + esc(name) + '" value="' + esc(val) + '" placeholder="' + esc(ph) + '" autocomplete="new-password"><button type="button" class="btn btn-sm" data-toggle-pw="' + esc(name) + '">' + esc(t('common.show')) + '</button></div>';
    } else if (f.type === 'textarea') {
      control = '<textarea class="textarea" data-cfg-name="' + esc(name) + '" rows="3">' + esc(val) + '</textarea>';
    } else if (f.type === 'select') {
      control = '<select class="select" data-cfg-name="' + esc(name) + '">' + (f.options || []).map(function (o) {
        return '<option value="' + esc(o.value) + '"' + (String(val) === String(o.value) ? ' selected' : '') + '>' + esc(o.label || o.value) + '</option>';
      }).join('') + '</select>';
    } else {
      control = '<input class="input" type="text" data-cfg-name="' + esc(name) + '" value="' + esc(val) + '" placeholder="' + esc(f.placeholder || '') + '">';
    }
    var desc = fieldDesc(f);
    var overrideTag = f.overridden ? ' <span class="tag tag-orange">' + esc(t('settings.overrideTag')) + '</span>' : '';
    return '<div class="cfg-item' + (full ? ' full' : '') + '">' +
      '<div class="cfg-meta">' +
        '<div class="cfg-label"><span>' + esc(fieldLabel(f)) + '</span>' + overrideTag + '<span class="cfg-key">' + esc(f.key) + '</span></div>' +
        (desc ? '<div class="cfg-desc">' + esc(desc) + '</div>' : '') +
      '</div>' +
      '<div class="cfg-ctrl">' + control + '</div>' +
    '</div>';
  }).join('');
  return '<div class="cfg-grid">' + items + '</div>';
}

export function renderReadonlyGroup(g) {
  var items = g.fields.map(function (f) {
    var val;
    if (f.type === 'password') val = f.has_value ? '•••••••• (' + t('settings.configured') + ')' : t('settings.notSet');
    else if (f.type === 'checkbox') val = f.value ? 'true' : 'false';
    else val = fmtValue(f.value);
    return '<div class="readonly-item"><div class="readonly-label">' + esc(fieldLabel(f)) + '<div class="cfg-key">' + esc(f.key) + '</div></div><div class="readonly-val">' + esc(val) + '</div></div>';
  }).join('');
  return '<div class="tab-note">' + esc(t('settings.readonlyHint')) + '</div><div class="readonly-grid">' + items + '</div>';
}

export function updateDirtyHint() {
  var el = $('#dirty-hint');
  if (el) el.textContent = state.settingsDirty ? t('settings.unsaved') : '';
}

export function bindSettingsEvents() {
  $$('#settings-locale-switch button').forEach(function (b) {
    b.addEventListener('click', function () {
      var l = b.getAttribute('data-locale');
      if (l === state.locale) return;
      state.locale = l;
      localStorage.setItem('vw_admin_locale', l);
      document.documentElement.lang = l === 'zh-CN' ? 'zh-CN' : 'en';
      renderShell();
      // 语言切换使用缓存重新渲染，不丢失未保存的设置
      if (state.cache[state.page] !== undefined && router.pageRender[state.page]) {
        updateHeaderTitle();
        try { router.pageRender[state.page](); } catch (e) { router.openPage(state.page); }
      } else {
        router.openPage(state.page);
      }
    });
  });
  $$('#settings-tabs .tab').forEach(function (b) {
    b.addEventListener('click', function () {
      state.activeGroup = b.getAttribute('data-group');
      renderSettings();
    });
  });

  var body = $('#settings-body');
  if (body) {
    var onChange = function (e) {
      var el = e.target.closest ? e.target.closest('[data-cfg-name]') : null;
      if (!el) return;
      var name = el.getAttribute('data-cfg-name');
      if (!name) return;
      if (el.type === 'checkbox') state.settingsValues[name] = el.checked;
      else state.settingsValues[name] = el.value;
      state.settingsDirty = true;
      updateDirtyHint();
    };
    body.addEventListener('input', onChange);
    body.addEventListener('change', onChange);
    body.addEventListener('click', function (e) {
      var btn = e.target.closest ? e.target.closest('[data-toggle-pw]') : null;
      if (!btn) return;
      var name = btn.getAttribute('data-toggle-pw');
      var inp = body.querySelector('[data-cfg-name="' + name + '"]');
      if (!inp) return;
      var show = inp.type === 'password';
      inp.type = show ? 'text' : 'password';
      btn.textContent = show ? t('common.hide') : t('common.show');
    });
  }

  var trigger = $('#btn-smtp-test');
  if (trigger) {
    trigger.addEventListener('click', function () {
      var email = ($('#smtp-test-email').value || '').trim();
      if (!email) { toast(t('settings.smtpTestPlaceholder'), 'error'); return; }
      trigger.disabled = true;
      var old = trigger.textContent;
      trigger.textContent = t('common.processing');
      api('/settings/test-smtp', { method: 'POST', body: { email: email } }).then(function () {
        toast(t('settings.smtpTestDone'), 'success');
      }).catch(function (e) {
        toast(e.message, 'error');
      }).then(function () {
        trigger.disabled = false;
        trigger.textContent = old;
      });
    });
  }

  $('#btn-settings-reload').addEventListener('click', function () {
    var b = $('#btn-settings-reload');
    b.disabled = true;
    loadSettings().then(function () {
      renderSettings();
      toast(t('common.done'), 'success');
    }).catch(function (e) {
      toast(e.message, 'error');
      b.disabled = false;
    });
  });

  $('#btn-settings-save').addEventListener('click', function () {
    var btn = $('#btn-settings-save');
    if (btn.disabled) return;
    btn.disabled = true;
    btn.textContent = t('common.saving');
    var payload = {};
    var data = state.cache.settings || { groups: [] };
    data.groups.forEach(function (g) {
      if (g.readonly || g.id === 'database') return;
      g.fields.forEach(function (f) {
        if (f.readonly || !f.name || f.key === 'admin_token') return;
        var v = state.settingsValues[f.name];
        if (f.type === 'checkbox') payload[f.name] = !!v;
        else payload[f.name] = v === undefined || v === null ? '' : String(v);
      });
    });
    api('/settings', { method: 'POST', body: payload }).then(function (r) {
      toast((r && r.message) || t('settings.saved'), 'success');
      return loadSettings().then(function () { renderSettings(); });
    }).catch(function (e) {
      toast(e.message, 'error');
    }).then(function () {
      var b = $('#btn-settings-save');
      if (b) { b.disabled = false; b.textContent = t('common.save'); }
    });
  });

  var backupBtn = $('#btn-backup');
  if (backupBtn) backupBtn.addEventListener('click', function () {
    var btn = backupBtn;
    btn.disabled = true;
    api('/settings/backup', { method: 'POST', body: {} }).then(function (r) {
      toast((r && r.message) || t('settings.backupDone'), 'success');
    }).catch(function (e) {
      toast(e.message, 'error');
    }).then(function () {
      btn.disabled = false;
    });
  });

  $('#btn-reset').addEventListener('click', function () {
    typedConfirmModal({
      title: t('settings.resetTitle'),
      msg: t('settings.resetMsg'),
      label: t('settings.resetConfirmLabel'),
      expected: 'DELETE',
      okText: t('settings.reset'),
      onOk: function () {
        return api('/settings/reset', { method: 'POST', body: { confirm: 'DELETE' } }).then(function () {
          toast(t('settings.resetDone'), 'success');
          return loadSettings().then(function () { renderSettings(); return true; });
        });
      }
    });
  });
}

/* =========================================================
 * 页面：诊断与支持
 * ========================================================= */
export function loadDiagnostics() {
  return api('/diagnostics').then(function (r) {
    state.cache.diagnostics = r.data || {};
  });
}

export function renderDiagnostics() {
  var view = $('#view');
  var d = state.cache.diagnostics || {};
  var cur = d.current_release || t('overview.unknown');
  var latest = d.latest_release || '-';
  var commit = d.latest_commit || '-';
  var webVersion = fmtValue(d.active_web_release) + (d.latest_web_release ? ' / ' + d.latest_web_release : '');
  var versionTag = '';
  if (d.current_release && d.latest_release) {
    versionTag = d.current_release === d.latest_release
      ? '<span class="tag tag-green">' + esc(t('overview.upToDate')) + '</span>'
      : '<span class="tag tag-orange">' + esc(t('overview.updateAvailable')) + '</span>';
  }
  var rows = [
    [t('diag.version.current'), cur],
    [t('diag.version.latest'), latest],
    [t('diag.version.commit'), commit],
    [t('diag.version.webActive'), fmtValue(d.active_web_release)],
    [t('diag.version.webLatest'), fmtValue(d.latest_web_release)],
    [t('diag.version.db'), fmtValue(d.db_type) + (d.db_version ? ' ' + d.db_version : '')],
    ['Domain URL', fmtValue(d.admin_url)],
    ['Container', d.running_within_container ? fmtValue(d.container_base_image || 'Docker') : 'Host'],
    ['Host OS / Arch', fmtValue(d.host_os) + ' / ' + fmtValue(d.host_arch)],
    ['config.json', fmtValue(d.config_file_status)],
    ['Invalid env vars', fmtValue(d.invalid_env_vars)],
    ['Invalid feature flags', fmtValue(d.invalid_feature_flags)],
    ['Template overrides', fmtValue(d.template_overrides)],
    ['Reverse proxy', d.uses_proxy ? 'true' : 'false'],
    ['IP header', fmtValue(d.ip_header_name) + ' / exists=' + String(!!d.ip_header_exists) + ' / match=' + String(!!d.ip_header_match)],
    ['Internet access', d.has_http_access ? 'true' : 'false'],
    ['WebSocket', d.enable_websocket ? 'true' : 'false'],
    ['DNS resolved', fmtValue(d.dns_resolved)],
    ['Timezone', fmtValue(d.tz_env)],
    ['Server time', fmtValue(d.server_time)],
    ['Server local time', fmtValue(d.server_time_local)],
    ['NTP time', fmtValue(d.ntp_time)],
    ['Web Vault compare', fmtValue(d.web_vault_compare)],
    ['Web Vault enabled', d.web_vault_enabled ? 'true' : 'false']
  ];

  view.innerHTML =
    '<div class="card">' +
      '<div class="card-head"><div class="card-title">' + esc(t('diag.versions')) + ' ' + versionTag + '</div>' +
        '<div class="card-extra"><button type="button" class="btn" id="btn-diag-refresh">' + esc(t('common.refresh')) + '</button></div>' +
      '</div>' +
      '<div class="card-body"><div class="kv">' +
        kvItem(t('diag.version.current'), cur) +
        kvItem(t('diag.version.latest'), latest + (commit !== '-' ? ' (' + commit + ')' : '')) +
        kvItem(t('diag.version.webActive'), webVersion) +
        kvItem(t('diag.version.db'), fmtValue(d.db_type) + (d.db_version ? ' ' + d.db_version : '')) +
      '</div></div>' +
    '</div>' +
    '<div class="card">' +
      '<div class="card-head"><div class="card-title">' + esc(t('diag.system')) + '</div></div>' +
      '<div class="card-body"><div class="kv">' + rows.map(function (r) { return kvItem(r[0], r[1]); }).join('') + '</div></div>' +
    '</div>' +
    '<div class="card">' +
      '<div class="card-head"><div class="card-title">' + esc(t('diag.checks')) + '</div><div class="card-extra"><button type="button" class="btn btn-sm" id="btn-diag-rerun">' + esc(t('diag.rerunChecks')) + '</button></div></div>' +
      '<div class="card-body" id="diag-checks">' + loadingHtml(t('diag.loadingChecks')) + '</div>' +
    '</div>' +
    (state.adminRole === 'primary'
      ? '<div class="card">' +
          '<div class="card-head"><div class="card-title">' + esc(t('diag.support')) + '</div>' +
            '<div class="card-extra"><button type="button" class="btn" id="btn-support-gen">' + esc(t('diag.supportBtn')) + '</button><button type="button" class="btn" id="btn-support-copy" disabled>' + esc(t('diag.copySupport')) + '</button></div>' +
          '</div>' +
          '<div class="card-body">' +
            '<div class="field-hint" style="margin-top:0">' + esc(t('diag.supportHint')) + '</div>' +
            '<textarea class="textarea support-box mono" id="support-box" readonly placeholder="—"></textarea>' +
          '</div>' +
        '</div>'
      : '');

  var refresh = $('#btn-diag-refresh');
  refresh.addEventListener('click', function () {
    refresh.disabled = true;
    loadDiagnostics().then(function () { renderDiagnostics(); }).catch(function (e) { toast(e.message, 'error'); refresh.disabled = false; });
  });
  $('#btn-diag-rerun').addEventListener('click', runDiagChecks);
  var supportGenBtn = $('#btn-support-gen');
  if (supportGenBtn) supportGenBtn.addEventListener('click', generateSupport);
  var supportCopyBtn = $('#btn-support-copy');
  if (supportCopyBtn) supportCopyBtn.addEventListener('click', copySupport);
  runDiagChecks();
}

export function checkRow(status, title, detail) {
  var cls = status === 'ok' ? 'check-ok' : (status === 'warn' ? 'check-warn' : 'check-bad');
  var icon = status === 'ok' ? '✓' : (status === 'warn' ? '!' : '×');
  return '<div class="check-row">' +
    '<span class="check-icon ' + cls + '">' + icon + '</span>' +
    '<div class="check-info"><div class="check-title">' + esc(title) + '</div>' + (detail ? '<div class="check-detail">' + esc(detail) + '</div>' : '') + '</div>' +
  '</div>';
}

export function webSocketCheck() {
  return new Promise(function (resolve) {
    var proto = window.location.protocol === 'https:' ? 'wss://' : 'ws://';
    var url = proto + window.location.host + '/notifications/anonymous-hub?token=admin-diagnostics';
    var done = false;
    function finish(ok, detail) {
      if (done) return;
      done = true;
      try { ws.close(); } catch (e) {}
      resolve({ ok: ok, detail: detail || url });
    }
    var ws;
    try {
      ws = new WebSocket(url);
    } catch (e) {
      finish(false, e.message || url);
      return;
    }
    var timer = setTimeout(function () { finish(false, 'timeout: ' + url); }, 6000);
    ws.onopen = function () { clearTimeout(timer); finish(true, url); };
    ws.onerror = function () { clearTimeout(timer); finish(false, 'connection failed: ' + url); };
    ws.onclose = function () { clearTimeout(timer); finish(false, 'closed: ' + url); };
  });
}

export function httpCheck(url, expected) {
  return fetch(url, { method: 'GET', credentials: 'same-origin', cache: 'no-store', redirect: 'manual' })
    .then(function (res) { return { url: url, expected: expected, actual: res.status, ok: res.status === expected }; })
    .catch(function (e) { return { url: url, expected: expected, actual: 'ERR', ok: false, err: e.message }; });
}

export function runDiagChecks() {
  var area = $('#diag-checks');
  if (!area) return;
  area.innerHTML = loadingHtml(t('diag.loadingChecks'));
  var d = state.cache.diagnostics || {};
  var origin = window.location.origin;

  var httpJobs = [
    httpCheck(origin + '/api/config', 200),
    httpCheck(origin + '/webauthn-connector.html', 200),
    httpCheck(BASE + '/api/does-not-exist', 404),
    httpCheck(BASE + '/api/diagnostics/http?code=400', 400),
    httpCheck(BASE + '/api/diagnostics/http?code=401', 401),
    httpCheck(BASE + '/api/diagnostics/http?code=403', 403),
    httpCheck(BASE + '/api/diagnostics/http?code=404', 404)
  ];

  var jobs = [webSocketCheck(), Promise.all(httpJobs)];
  Promise.all(jobs).then(function (results) {
    var ws = results[0];
    var httpsRes = results[1];
    if (!$('#diag-checks')) return;
    var results = [];
    function addCheck(status, title, detail) { results.push({ status: status, title: title, detail: detail }); }
    addCheck(ws.ok ? 'ok' : 'bad', t('diag.check.websocket'), ws.detail);

    // 时间
    var serverTime = d.server_time_local || d.server_time;
    var browserNow = new Date();
    var drift = null;
    if (serverTime) {
      var st = new Date(serverTime);
      if (!isNaN(st.getTime())) drift = Math.round((browserNow.getTime() - st.getTime()) / 1000);
    }
    var timeDetail = t('diag.time.browser') + ': ' + browserNow.toLocaleString() + ' · ' + t('diag.time.server') + ': ' + fmtValue(serverTime) + (drift !== null ? ' · ' + t('diag.time.drift') + ': ' + drift + ' ' + t('diag.seconds') : '');
    addCheck(drift === null ? 'warn' : (Math.abs(drift) <= 30 ? 'ok' : 'warn'), t('diag.check.time'), timeDetail);

    // DNS
    var dns = d.dns_resolved;
    var dnsOk = !!dns && String(dns).toLowerCase() !== 'unknown' && String(dns).toLowerCase() !== 'none';
    addCheck(dnsOk ? 'ok' : 'warn', t('diag.check.dns'), fmtValue(dns));

    // HTTPS
    var httpsOk = window.location.protocol === 'https:';
    addCheck(httpsOk ? 'ok' : 'warn', t('diag.check.https'), window.location.origin);

    // 域名配置
    var domainOk = false;
    var domainDetail = '';
    if (d.admin_url) {
      try {
        var adminOrigin = new URL(d.admin_url).origin;
        domainOk = adminOrigin === origin;
        domainDetail = 'admin_url: ' + d.admin_url + ' · browser: ' + origin;
      } catch (e) {
        domainDetail = d.admin_url + ' · browser: ' + origin;
      }
    } else {
      domainDetail = 'admin_url: — · browser: ' + origin;
    }
    addCheck(domainOk ? 'ok' : 'bad', t('diag.check.domain'), domainDetail);

    // 反向代理
    addCheck(d.uses_proxy ? 'ok' : 'warn', t('diag.check.proxy'), 'uses_proxy=' + String(!!d.uses_proxy) + (d.ip_header_name ? ' · ip_header=' + d.ip_header_name : ''));

    // 外网访问
    addCheck(d.has_http_access ? 'ok' : 'bad', t('diag.check.internet'), 'has_http_access=' + String(!!d.has_http_access));

    // HTTP 响应校验
    var failed = httpsRes.filter(function (x) { return !x.ok; });
    var detailLines = httpsRes.map(function (x) {
      return (x.ok ? '✓ ' : '× ') + x.url.replace(origin, '') + ' → ' + x.actual + ' (expected ' + x.expected + ')';
    });
    addCheck(failed.length === 0 ? 'ok' : 'bad', t('diag.check.http'), detailLines.join('\n'));

    var failCount = results.filter(function (r) { return r.status === 'bad'; }).length;
    var warnCount = results.filter(function (r) { return r.status === 'warn'; }).length;
    var summary = '';
    if (failCount > 0) summary = '<div class="modal-warn" style="margin-bottom:10px">' + esc(t('diag.someFailed', { n: failCount })) + '</div>';
    else if (warnCount > 0) summary = '<div class="modal-warn" style="margin-bottom:10px">' + esc(t('diag.someWarn', { n: warnCount })) + '</div>';
    else summary = '<div class="form-success" style="margin-bottom:10px">' + esc(t('diag.allOk')) + '</div>';
    if (!$('#diag-checks')) return;
    var rows = results.map(function (r) { return checkRow(r.status, r.title, r.detail); });
    // checkRow detail 里的换行用 CSS pre-wrap
    area.innerHTML = summary + '<div class="check-list">' + rows.join('') + '</div>';
    $$('.check-detail', area).forEach(function (el) { el.style.whiteSpace = 'pre-wrap'; });
  }).catch(function (e) {
    if ($('#diag-checks')) $('#diag-checks').innerHTML = errorHtml(e.message || t('common.error'));
  });
}

export function generateSupport() {
  var btn = $('#btn-support-gen');
  var copyBtn = $('#btn-support-copy');
  var box = $('#support-box');
  if (!btn || !box) return;
  btn.disabled = true;
  var old = btn.textContent;
  btn.textContent = t('diag.supportGenerating');
  api('/diagnostics/support').then(function (r) {
    var text = JSON.stringify(r.data, null, 2);
    box.value = text;
    if (copyBtn) copyBtn.disabled = false;
    toast(t('diag.supportGenerated'), 'success');
  }).catch(function (e) {
    toast(e.message, 'error');
  }).then(function () {
    btn.disabled = false;
    btn.textContent = old;
  });
}

export function copySupport() {
  var box = $('#support-box');
  if (!box || !box.value) return;
  var text = box.value;
  function fallback() {
    try {
      box.focus();
      box.select();
      document.execCommand('copy');
      toast(t('common.copied'), 'success');
    } catch (e) {
      toast(t('common.error'), 'error');
    }
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(function () { toast(t('common.copied'), 'success'); }, fallback);
  } else {
    fallback();
  }
}

