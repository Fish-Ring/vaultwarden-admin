(function () {
  'use strict';
  var cfg = document.body.dataset;
  var BASE = cfg.base || '/vw-admin';
  var step1 = document.getElementById('step1');
  var step2 = document.getElementById('step2');
  var err = document.getElementById('err');
  var btn1 = document.getElementById('btn1');
  var btn2 = document.getElementById('btn2');
  var codeInput = document.getElementById('code');
  var challenge = null;

  function showErr(msg) { err.textContent = msg; err.classList.add('show'); }
  function clearErr() { err.classList.remove('show'); }

  async function post(url, body) {
    var res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify(body)
    });
    var data = await res.json().catch(function () { return {}; });
    return { res: res, data: data };
  }

  function resetToStep1() {
    challenge = null;
    document.getElementById('password').value = '';
    codeInput.value = '';
    clearErr();
    step2.classList.add('hidden');
    step1.classList.remove('hidden');
  }

  step1.addEventListener('submit', async function (e) {
    e.preventDefault();
    clearErr();
    var email = document.getElementById('email').value.trim();
    var password = document.getElementById('password').value;
    btn1.disabled = true; btn1.textContent = '登录中…';
    try {
      var r = await post(BASE + '/api/login', { email: email, password: password });
      if (r.res.ok && r.data.ok) { window.location.href = r.data.redirect || BASE + '/'; return; }
      if (r.data.need_2fa) {
        if (r.data.totp_available === false) {
          showErr('主账号当前只启用了通行密钥（Passkey）两步验证，网关暂不支持；请先在 Vaultwarden 主站启用身份验证器（Authenticator）两步验证后再登录。');
          return;
        }
        if (!r.data.challenge) {
          showErr('登录状态已失效，请重新登录');
          return;
        }
        challenge = r.data.challenge;
        document.getElementById('password').value = '';
        step1.classList.add('hidden');
        step2.classList.remove('hidden');
        codeInput.value = '';
        setTimeout(function () { codeInput.focus(); }, 30);
        return;
      }
      showErr(r.data.error || '登录失败，请稍后再试');
    } catch (_) {
      showErr('网络异常，请稍后再试');
    } finally {
      btn1.disabled = false; btn1.textContent = '登录';
    }
  });

  step2.addEventListener('submit', async function (e) {
    e.preventDefault();
    clearErr();
    if (!challenge) { resetToStep1(); return; }
    var code = codeInput.value.replace(/\s/g, '');
    if (!/^\d{6}$/.test(code)) { showErr('请输入 6 位数字验证码'); return; }
    btn2.disabled = true; btn2.textContent = '验证中…';
    try {
      var r = await post(BASE + '/api/login/2fa', { challenge: challenge, code: code });
      if (r.res.ok && r.data.ok) { window.location.href = r.data.redirect || BASE + '/'; return; }
      showErr(r.data.error || '验证失败，请重试');
      if (r.res.status === 401 && /失效|重新登录|错误次数/.test(r.data.error || '')) {
        resetToStep1();
        showErr('登录状态已失效，请重新登录');
        return;
      }
      codeInput.select();
    } catch (_) {
      showErr('网络异常，请稍后再试');
    } finally {
      btn2.disabled = false; btn2.textContent = '验证并登录';
    }
  });

  document.getElementById('back').addEventListener('click', resetToStep1);
})();