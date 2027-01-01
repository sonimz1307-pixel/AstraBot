/* NABEX_DEFERRED_WORKSPACE_RUNTIME_V1
 * Keep the public showcase lightweight. Load the existing classic runtime only
 * when a user enters an app action, or eagerly for direct/mobile workspace URLs.
 */
(function () {
  'use strict';

  var loaded = false;
  var pendingClick = null;
  var scriptPromise = null;

  function initShowcaseFallbacks() {
    // NABEX_SHOWCASE_FALLBACK_V1: this tiny safety layer must run even while app.js is deferred.
    var videos = document.querySelectorAll('[data-autoplay-observe]');
    Array.prototype.forEach.call(videos, function (video) {
      if (video.dataset.showcaseFallbackBound === 'true') return;
      video.dataset.showcaseFallbackBound = 'true';
      var markReady = function () {
        video.classList.add('showcase-video--ready');
        video.classList.remove('showcase-video--failed');
      };
      var markFailed = function () {
        video.classList.remove('showcase-video--ready');
        video.classList.add('showcase-video--failed');
      };
      video.addEventListener('loadeddata', markReady);
      video.addEventListener('canplay', markReady);
      video.addEventListener('error', markFailed);
      if (video.readyState >= 2) markReady();
    });
  }

  function shouldLoadImmediately() {
    var query = new URLSearchParams(window.location.search || '');
    var mobile = !!(window.matchMedia && window.matchMedia('(max-width: 900px)').matches);
    var storedView = '';
    try { storedView = localStorage.getItem('astrabot:view') || ''; } catch (_) {}
    return document.body.classList.contains('workspace-view')
      || window.location.hash === '#workspace'
      || storedView === 'workspace'
      || query.get('auth') === 'login'
      || query.has('topup')
      || query.get('nb3_preview') === '1'
      || query.get('seedance25_preview') === '1';
  }

  function loadClassicScript(src) {
    return new Promise(function (resolve, reject) {
      var script = document.createElement('script');
      script.src = src;
      script.async = false;
      script.onload = resolve;
      script.onerror = function () { reject(new Error('Не удалось загрузить ' + src)); };
      document.head.appendChild(script);
    });
  }

  function loadRuntime() {
    if (scriptPromise) return scriptPromise;

    function hasExistingScript(filename) {
        return Array.prototype.some.call(document.scripts, function (script) {
            return script.src && script.src.indexOf(filename) !== -1;
        });
    }

    var paymentsPromise = hasExistingScript('nabex-payments.js')
        ? Promise.resolve(true)
        : loadClassicScript('./nabex-payments.js?v=tg-tbank-20261206');

    scriptPromise = paymentsPromise
        .then(function () {
            if (hasExistingScript('app.js')) return true;
            return loadClassicScript('./app.js?v=mobile-showcase-20261223-v1-happywan-text-staging-seedance26-quote-ui');
        })
        .then(function () {
            loaded = true;
            return true;
        })
        .catch(function (error) {
            scriptPromise = null;
            console.error('[NABEX] Workspace runtime load failed', error);
            return false;
        });

    return scriptPromise;
  }

  function replayPendingClick() {
    if (!pendingClick || !loaded) return;
    var snapshot = pendingClick;
    pendingClick = null;

    // Replay the exact element the user activated. Re-querying by data attributes
    // can select a different duplicate control after the runtime has rendered.
    var target = snapshot.target;
    if (!target || !target.isConnected) {
      var candidates = Array.prototype.slice.call(document.querySelectorAll('[data-action]'));
      target = candidates.find(function (node) {
        if (node.dataset.action !== snapshot.action) return false;
        return Object.keys(snapshot.dataset).every(function (key) {
          return node.dataset[key] === snapshot.dataset[key];
        });
      });
    }
    if (target && target.isConnected) target.click();
  }

  document.addEventListener('click', function (event) {
    if (loaded) return;
    var target = event.target && event.target.closest
      ? event.target.closest('[data-action]')
      : null;
    if (!target) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!pendingClick) {
      pendingClick = {
        target: target,
        action: target.dataset.action || '',
        dataset: Object.assign({}, target.dataset),
      };
    }
    loadRuntime().then(function (ok) {
      if (ok) replayPendingClick();
    });
  }, true);

  initShowcaseFallbacks();

  if (shouldLoadImmediately()) {
    loadRuntime();
  }
})();
