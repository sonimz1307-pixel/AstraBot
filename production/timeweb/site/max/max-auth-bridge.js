(function () {
  'use strict';

  var API_BASE = (window.location && window.location.origin) ? window.location.origin : 'https://nabex.ru';
  var STATUS_ID = 'maxAuthBridgeStatus';
  var RUN_FLAG = '__nabexMaxAuthBridgeStarted';
  if (window[RUN_FLAG]) return;
  window[RUN_FLAG] = true;

  function escapeHtml(value) {
    return String(value || '').replace(/[&<>"']/g, function (ch) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch] || ch;
    });
  }

  function getStartParam() {
    try {
      var unsafe = window.WebApp && window.WebApp.initDataUnsafe;
      return String((unsafe && (unsafe.start_param || unsafe.startParam)) || '');
    } catch (_) {
      return '';
    }
  }

  function getInitData() {
    try {
      return String((window.WebApp && window.WebApp.initData) || '');
    } catch (_) {
      return '';
    }
  }

  function showStatus(title, text, isError) {
    try {
      var box = document.getElementById(STATUS_ID);
      if (!box) {
        box = document.createElement('div');
        box.id = STATUS_ID;
        document.body.appendChild(box);
      }
      box.className = 'status' + (isError ? ' error' : '');
      box.style.border = isError ? '1px solid rgba(255, 90, 90, .35)' : '1px solid rgba(255,255,255,.08)';
      box.style.background = isError ? 'rgba(255, 70, 70, .12)' : 'rgba(255,255,255,.07)';
      box.innerHTML = '<strong>' + escapeHtml(title) + '</strong><span>' + escapeHtml(text) + '</span>';
    } catch (_) {}
  }

  function closeMaxOnly() {
    try {
      if (window.WebApp && typeof window.WebApp.close === 'function') {
        window.WebApp.close();
        return true;
      }
    } catch (_) {}
    showStatus('Вы авторизовались', 'Можете вернуться на сайт Nabex. Вход уже подтверждён.', false);
    return false;
  }

  async function submitInitData(initData, stateParam) {
    var response = await fetch(API_BASE + '/api/workspace/auth/max/webapp', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ init_data: initData, state: stateParam || '' }),
    });
    var data = null;
    try { data = await response.json(); } catch (_) {}
    if (!response.ok || !data || data.ok === false) {
      throw new Error((data && data.detail) || (data && data.message) || ('MAX auth failed: HTTP ' + response.status));
    }
    return data;
  }

  async function run() {
    var closeBtn = document.getElementById('maxCloseBtn');
    if (closeBtn) closeBtn.addEventListener('click', closeMaxOnly);

    showStatus('MAX', 'Проверяем вход через MAX…', false);

    var deadline = Date.now() + 5000;
    var initData = '';
    while (Date.now() < deadline) {
      initData = getInitData();
      if (initData) break;
      await new Promise(function (resolve) { setTimeout(resolve, 120); });
    }

    if (!initData) {
      showStatus('MAX', 'Открой эту страницу именно внутри MAX mini app. Данные WebApp не получены.', true);
      return;
    }

    try {
      await submitInitData(initData, getStartParam());
      showStatus('Вы авторизовались', 'Можете вернуться на сайт Nabex. Вход уже подтверждён.', false);
    } catch (error) {
      showStatus('MAX ошибка', String((error && error.message) || error || 'Не удалось подтвердить MAX.'), true);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', run, { once: true });
  } else {
    run();
  }
})();
