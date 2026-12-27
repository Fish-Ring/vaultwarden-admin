import { $, $$, BASE, BRAND, BRAND_SHORT, PAGE_META, esc, router, state, t } from './console-core.js';

/* ---------- API ---------- */
export function api(path, opts) {
  opts = opts || {};
  var method = opts.method || 'GET';
  var headers = { 'Accept': 'application/json' };
  if (method !== 'GET' && method !== 'HEAD') headers['X-VW-Admin'] = '1';
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  if (opts.headers) Object.keys(opts.headers).forEach(function (k) { headers[k] = opts.headers[k]; });
  return fetch(BASE + '/api' + path, {
    method: method,
    headers: headers,
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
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
        var msg = (data && (data.error || data.message)) || ('HTTP ' + res.status);
        throw new Error(msg);
      }
      return data;
    });
  });
}

/* ---------- Toast ---------- */
export function toast(msg, type, duration) {
  type = type || 'info';
  var root = $('#toast-root');
  var el = document.createElement('div');
  el.className = 'toast ' + type;
  var icons = { success: '✓', error: '!', warning: '!', info: 'i' };
  el.innerHTML = '<span class="toast-icon">' + (icons[type] || 'i') + '</span><div>' + esc(msg) + '</div>';
  root.appendChild(el);
  setTimeout(function () {
    el.style.opacity = '0';
    el.style.transition = 'opacity .2s';
    setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 220);
  }, duration || (type === 'error' ? 5500 : 3500));
}

/* ---------- Modal ---------- */
export var modalCleanup = null;
export function closeModal() {
  if (modalCleanup) { modalCleanup(); modalCleanup = null; }
  $('#modal-root').innerHTML = '';
}

export function openModal(opts) {
  var previousFocus = document.activeElement;
  closeModal();
  var root = $('#modal-root');
  var danger = !!opts.danger;
  root.innerHTML =
    '<div class="modal-mask">' +
      '<div class="modal' + (opts.wide ? ' modal-wide' : '') + '" role="dialog" aria-modal="true" tabindex="-1">' +
        '<div class="modal-head">' +
          '<div class="modal-title">' + esc(opts.title || '') + '</div>' +
          '<button type="button" class="modal-x" data-close aria-label="Close">&times;</button>' +
        '</div>' +
        '<div class="modal-body">' + (opts.bodyHtml || '') + '</div>' +
        '<div class="modal-foot">' +
          (opts.extraFootHtml || '') +
          '<button type="button" class="btn" data-close>' + esc(opts.cancelText || t('common.cancel')) + '</button>' +
          '<button type="button" class="btn ' + (danger ? 'btn-danger' : 'btn-primary') + '" id="modal-ok"' + (opts.okDisabled ? ' disabled' : '') + '>' + esc(opts.okText || t('common.confirm')) + '</button>' +
        '</div>' +
      '</div>' +
    '</div>';
  var modal = root.querySelector('.modal');
  var okBtn = root.querySelector('#modal-ok');
  var busy = false;
  function onKey(e) {
    if (e.key === 'Escape') { closeModal(); return; }
    if (e.key !== 'Tab') return;
    var focusables = $$('a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])', modal).filter(function (el) {
      return el.offsetParent !== null;
    });
    if (!focusables.length) { e.preventDefault(); modal.focus(); return; }
    var first = focusables[0], last = focusables[focusables.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }
  document.addEventListener('keydown', onKey);
  modalCleanup = function () {
    document.removeEventListener('keydown', onKey);
    try { if (previousFocus && previousFocus.isConnected) previousFocus.focus(); } catch (e) {}
  };
  root.querySelectorAll('[data-close]').forEach(function (b) {
    b.addEventListener('click', closeModal);
  });
  root.querySelector('.modal-mask').addEventListener('mousedown', function (e) {
    if (e.target.classList.contains('modal-mask')) closeModal();
  });
  okBtn.addEventListener('click', function () {
    if (busy) return;
    if (!opts.onOk) { closeModal(); return; }
    busy = true;
    var original = okBtn.textContent;
    okBtn.disabled = true;
    okBtn.textContent = opts.okBusyText || t('common.processing');
    Promise.resolve().then(function () {
      return opts.onOk({ close: closeModal, modal: modal, okBtn: okBtn });
    }).then(function (res) {
      busy = false;
      if (res !== false) closeModal();
      else if (okBtn.isConnected) { okBtn.disabled = false; okBtn.textContent = original; }
    }).catch(function (e) {
      busy = false;
      if (okBtn.isConnected) { okBtn.disabled = false; okBtn.textContent = original; }
      toast(e.message || t('common.error'), 'error');
    });
  });
  if (opts.onMount) opts.onMount({ close: closeModal, modal: modal, okBtn: okBtn });
  var focusEl = modal.querySelector('input, select, textarea') || okBtn;
  if (focusEl) setTimeout(function () { try { focusEl.focus(); } catch (e) {} }, 30);
  return { close: closeModal, modal: modal };
}

export function confirmModal(title, msg, onOk, opts) {
  opts = opts || {};
  openModal({
    title: title,
    bodyHtml: '<div class="modal-warn">' + esc(msg) + '</div>',
    danger: opts.danger !== false,
    okText: opts.okText || t('common.confirm'),
    onOk: function () { return onOk(); }
  });
}

export function typedConfirmModal(opts) {
  openModal({
    title: opts.title,
    bodyHtml:
      '<div class="modal-warn">' + esc(opts.msg) + '</div>' +
      '<div class="field"><label class="field-label">' + esc(opts.label) + '</label>' +
      '<input class="input" id="modal-confirm-input" style="width:100%" autocomplete="off" placeholder="' + esc(opts.expected) + '"></div>',
    danger: true,
    okText: opts.okText || t('common.delete'),
    okDisabled: true,
    onMount: function (ctx) {
      var inp = ctx.modal.querySelector('#modal-confirm-input');
      inp.addEventListener('input', function () {
        ctx.okBtn.disabled = inp.value !== opts.expected;
      });
      inp.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && !ctx.okBtn.disabled) ctx.okBtn.click();
      });
    },
    onOk: function (ctx) {
      var inp = ctx.modal.querySelector('#modal-confirm-input');
      if (!inp || inp.value !== opts.expected) {
        toast(t('modal.mismatch'), 'error');
        return false;
      }
      return opts.onOk();
    }
  });
}

/* =========================================================
 * 界面骨架
 * ========================================================= */
export var ICONS = {
  overview: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>',
  users: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="8" r="3.2"/><path d="M2.8 20c.6-3.4 3-5.2 6.2-5.2s5.6 1.8 6.2 5.2"/><circle cx="17" cy="9" r="2.4"/><path d="M16.4 14.6c2.5.2 4.2 1.7 4.8 4.4"/></svg>',
  orgs: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 21V5.5L12 3l8 2.5V21"/><path d="M2.5 21h19"/><path d="M8 8.5h2M8 12h2M8 15.5h2M14 8.5h2M14 12h2M14 15.5h2"/></svg>',
  settings: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1.03 1.56V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1.11-1.56 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.7 1.7 0 0 0 4.6 15a1.7 1.7 0 0 0-1.56-1.03H3a2 2 0 1 1 0-4h.09A1.7 1.7 0 0 0 4.65 8.9a1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.7 1.7 0 0 0 9 4.6a1.7 1.7 0 0 0 1.03-1.56V3a2 2 0 1 1 4 0v.09A1.7 1.7 0 0 0 15.1 4.65a1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.7 1.7 0 0 0 19.4 9c.24.62.82 1.03 1.48 1.03H21a2 2 0 1 1 0 4h-.09A1.7 1.7 0 0 0 19.4 15z"/></svg>',
  diagnostics: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12h4l2.2-6 4.2 12 2.2-6H21"/></svg>',
  backups: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5.5" rx="7.5" ry="2.8"/><path d="M4.5 5.5v6c0 1.55 3.36 2.8 7.5 2.8s7.5-1.25 7.5-2.8v-6"/><path d="M4.5 11.5v6c0 1.55 3.36 2.8 7.5 2.8s7.5-1.25 7.5-2.8v-6"/></svg>',
  audit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7 3h10a1 1 0 0 1 1 1v17l-3-2-3 2-3-2-3 2V4a1 1 0 0 1 1-1z"/><path d="M9 8h6M9 12h6M9 16h4"/></svg>'
};

export function renderShell() {
  if (!renderShell._docBound) {
    renderShell._docBound = true;
    document.addEventListener('click', function (e) {
      var menu = $('#user-menu');
      if (menu && !menu.contains(e.target)) closeUserDropdown();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') closeUserDropdown();
    });
  }
  document.title = t('app.title', { brand: BRAND });
  var app = $('#app');
  app.innerHTML =
    '<div class="layout">' +
      '<header class="topbar">' +
        '<div class="brand">' +
          '<div class="brand-logo">' + esc(BRAND_SHORT) + '</div>' +
          '<div class="brand-text"><div class="brand-title">' + esc(t('app.title', { brand: BRAND })) + '</div><div class="brand-sub">' + esc(t('app.sub')) + '</div></div>' +
        '</div>' +
        '<div class="user-menu" id="user-menu">' +
          '<button type="button" class="avatar-btn" id="btn-user-menu" aria-haspopup="true" aria-expanded="false" title="' + esc(state.email || 'admin') + '">' +
            '<span class="avatar avatar-lg">' + esc((state.email || 'A').slice(0, 1).toUpperCase()) + '</span>' +
          '</button>' +
          '<div class="user-dropdown" id="user-dropdown" hidden>' +
            '<div class="user-dropdown-head">' +
              '<span class="avatar">' + esc((state.email || 'A').slice(0, 1).toUpperCase()) + '</span>' +
              '<span class="user-dropdown-info">' +
                '<span class="user-dropdown-email" title="' + esc(state.email) + '">' + esc(state.email || 'admin') + '</span>' +
                (state.adminRole ? '<span class="user-dropdown-role' + (state.adminRole === 'primary' ? ' primary' : '') + '">' + esc(t('role.' + state.adminRole)) + '</span>' : '') +
              '</span>' +
            '</div>' +
            '<button type="button" class="user-dropdown-item" id="btn-logout-all">' + esc(t('common.logoutAll')) + '</button>' +
            '<button type="button" class="user-dropdown-item danger" id="btn-logout">' + esc(t('common.logout')) + '</button>' +
          '</div>' +
        '</div>' +
      '</header>' +
      '<div class="layout-body">' +
        '<aside class="sidebar">' +
          '<nav class="menu" id="menu">' +
            PAGE_META.map(function (m) {
              return '<button type="button" class="menu-item' + (m.id === state.page ? ' active' : '') + '" data-page="' + m.id + '">' +
                ICONS[m.id] + '<span>' + esc(t(m.key)) + '</span></button>';
            }).join('') +
          '</nav>' +
        '</aside>' +
        '<div class="main">' +
          '<div class="header">' +
            '<div class="header-title" id="page-title"></div>' +
          '</div>' +
          '<main class="content" id="view"></main>' +
        '</div>' +
      '</div>' +
    '</div>';

  $$('#menu .menu-item').forEach(function (b) {
    b.addEventListener('click', function () {
      var p = b.getAttribute('data-page');
      if (('#' + '/') && window.location.hash !== '#/' + p) window.location.hash = '#/' + p;
      else router.openPage(p);
    });
  });
  var userBtn = $('#btn-user-menu');
  var dropdown = $('#user-dropdown');
  if (userBtn && dropdown) {
    userBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      var open = dropdown.hidden;
      dropdown.hidden = !open;
      userBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
  }
  $('#btn-logout').addEventListener('click', function () {
    api('/logout', { method: 'POST', body: {} }).catch(function () {}).then(function () {
      window.location.href = BASE + '/';
    });
  });
  var logoutAll = $('#btn-logout-all');
  if (logoutAll) logoutAll.addEventListener('click', function () {
    api('/logout-all', { method: 'POST', body: {} }).catch(function () {}).then(function () {
      window.location.href = BASE + '/';
    });
  });
  updateMenuActive();
}

export function closeUserDropdown() {
  var dropdown = $('#user-dropdown');
  var userBtn = $('#btn-user-menu');
  if (dropdown) dropdown.hidden = true;
  if (userBtn) userBtn.setAttribute('aria-expanded', 'false');
}

export function updateMenuActive() {
  $$('#menu .menu-item').forEach(function (b) {
    b.classList.toggle('active', b.getAttribute('data-page') === state.page);
  });
  updateHeaderTitle();
}

export function updateHeaderTitle() {
  var meta = PAGE_META.filter(function (m) { return m.id === state.page; })[0];
  var el = $('#page-title');
  if (el && meta) el.textContent = t(meta.key);
}

