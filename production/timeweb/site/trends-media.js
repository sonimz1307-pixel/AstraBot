/* Display-only derivatives and visible loading/error states for both studios. */
(() => {
  'use strict';
  const escape = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let readPrivateSession = () => '';
  let privateObserver;
  const privateLoads = new WeakMap();
  const privateMedia = '[data-trend-private-src]';

  function privateAsset(url) {
    if (!url) return false;
    const asset = new URL(url, location.origin);
    return asset.origin === location.origin && /^\/api\/trends\/assets\/[^/]+$/.test(asset.pathname);
  }
  function needsPrivateSession(url) {
    return Boolean(readPrivateSession()) && privateAsset(url);
  }
  function sourceAttribute(url) {
    return `${needsPrivateSession(url) ? 'data-trend-private-src' : 'src'}="${escape(url)}"`;
  }
  async function privateBlob(url, signal) {
    const session = readPrivateSession();
    if (!session || !privateAsset(url)) throw new Error('Нет доступа к файлу');
    const response = await fetch(url, {
      headers: {Authorization: 'Bearer ' + session}, credentials: 'include', cache: 'no-store', redirect: 'error', signal,
    });
    if (!response.ok) throw new Error('Не удалось загрузить файл');
    const blob = await response.blob();
    if (session !== readPrivateSession()) throw new Error('Сессия изменилась');
    return blob;
  }
  function releasePrivateMedia(el) {
    const load = privateLoads.get(el);
    if (!load) return;
    load.controller.abort();
    if (load.url) URL.revokeObjectURL(load.url);
    privateLoads.delete(el);
  }
  async function loadPrivateMedia(el) {
    releasePrivateMedia(el);
    const controller = new AbortController();
    const load = {controller, url: ''};
    privateLoads.set(el, load);
    try {
      const blob = await privateBlob(el.dataset.trendPrivateSrc, controller.signal);
      if (!el.isConnected || controller.signal.aborted) return;
      load.url = URL.createObjectURL(blob);
      el.src = load.url;
    } catch {
      if (el.isConnected && !controller.signal.aborted) status(el, 'error');
    }
  }
  function setPrivateAssetSession(readSession) {
    readPrivateSession = readSession;
    if (privateObserver) return;
    const apply = (node, callback) => {
      if (node.nodeType !== Node.ELEMENT_NODE) return;
      if (node.matches(privateMedia)) callback(node);
      node.querySelectorAll(privateMedia).forEach(callback);
    };
    const lazy = typeof IntersectionObserver === 'function' ? new IntersectionObserver(entries => {
      for (const {target, isIntersecting} of entries) {
        if (!isIntersecting) continue;
        lazy.unobserve(target);
        if (target.isConnected && !privateLoads.has(target)) void loadPrivateMedia(target);
      }
    }, {rootMargin: '160px'}) : null;
    const start = el => {
      if (!el.isConnected || privateLoads.has(el)) return;
      if (lazy && el.loading === 'lazy') lazy.observe(el);
      else void loadPrivateMedia(el);
    };
    const stop = el => {
      if (el.isConnected) return;
      lazy?.unobserve(el);
      releasePrivateMedia(el);
    };
    privateObserver = new MutationObserver(records => {
      for (const record of records) {
        record.removedNodes.forEach(node => apply(node, stop));
        record.addedNodes.forEach(node => apply(node, start));
      }
    });
    privateObserver.observe(document.body, {childList: true, subtree: true});
    apply(document.body, start);
  }
  function displayUrl(value, variant = 'preview') {
    try {
      const u = new URL(value, location.origin);
      if (!['http:','https:'].includes(u.protocol)) return '';
      if (u.origin === location.origin && /^\/api\/(?:admin\/)?trends\/(?:assets|media)\/[^/]+$/.test(u.pathname)) {if(variant)u.searchParams.set('display', variant);else u.searchParams.delete('display');}
      return u.href;
    } catch { return ''; }
  }
  function frame(element, small = false) {
    return `<span class="tw-media${small ? ' tw-media-small' : ''}" data-media-state="loading">${element}<span class="tw-media-status" role="status"><span class="tw-media-loading">Загружаем…</span><span class="tw-media-error" hidden>Не удалось загрузить.<br><span class="tw-media-retry" role="button" tabindex="0" data-media-retry>Повторить загрузку</span></span></span></span>`;
  }
  function image(value, {alt = 'Результат генерации', variant = 'preview', lazy = false, small = false} = {}) {
    const src = displayUrl(value, variant);
    if (!src) return '';
    const picture=frame(`<img data-trend-media ${sourceAttribute(src)} alt="${escape(alt)}" loading="${lazy ? 'lazy' : 'eager'}" decoding="async">`, small);
    if (variant !== 'preview') return picture;
    const original = displayUrl(value, '');
    const link = needsPrivateSession(original)
      ? `<button type="button" class="tw-button tw-quiet tw-small tw-original" data-trend-private-download="${escape(original)}">Скачать оригинал</button>`
      : `<a class="tw-original" href="${escape(original)}" target="_blank" rel="noopener noreferrer">Открыть оригинал</a>`;
    return `<span class="tw-media-with-original">${picture}${link}</span>`;
  }
  function video(value, cover = '') {
    const src = displayUrl(value, '');
    if (!src) return '';
    const poster = cover && displayUrl(cover);
    const publicPreview = publicMedia(src);
    return frame(`<video data-trend-media ${sourceAttribute(src)}${poster && !needsPrivateSession(poster) ? ` poster="${escape(poster)}"` : ''} controls playsinline preload="metadata" ${publicPreview ? 'aria-label="Превью тренда"' : 'controlslist="nodownload" aria-label="Результат тестовой генерации"'}></video>`);
  }
  function status(el, value) {
    if (!el?.matches?.('[data-trend-media]')) return;
    const box = el.closest('.tw-media');
    if (!box) return;
    box.dataset.mediaState = value;
    box.querySelector('.tw-media-status').hidden = value === 'ready';
    box.querySelector('.tw-media-loading').hidden = value !== 'loading';
    box.querySelector('.tw-media-error').hidden = value !== 'error';
  }
  document.addEventListener('load', e => status(e.target, 'ready'), true);
  document.addEventListener('loadeddata', e => status(e.target, 'ready'), true);
  document.addEventListener('loadedmetadata', e => status(e.target, 'ready'), true);
  function publicMedia(url) {
    return url.startsWith(location.origin + '/api/trends/media/');
  }
  const previewTimers = new WeakMap();
  function stopPreviewTimer(player) {
    clearTimeout(previewTimers.get(player));
    previewTimers.delete(player);
  }
  function watchPreview({target: player}) {
    if (!player.matches?.('video[data-trend-media]') || !publicMedia(player.src) || previewTimers.has(player)) return;
    if (player.paused && player.readyState >= 1) return;
    previewTimers.set(player, setTimeout(() => {
      stopPreviewTimer(player);
      if (!player.isConnected || player.readyState >= 3) return;
      player.pause();
      status(player, 'error');
    }, 10000));
  }
  for (const event of ['loadstart', 'waiting']) document.addEventListener(event, watchPreview, true);
  for (const event of ['loadedmetadata', 'playing', 'pause', 'abort', 'error', 'emptied']) {
    document.addEventListener(event, ({target}) => stopPreviewTimer(target), true);
  }
  const attempts = new WeakMap();
  document.addEventListener('error', ({target: el}) => {
    if (el.matches?.('[data-trend-media]') && publicMedia(el.src)) {
      const n = attempts.get(el) || 0;
      if (n < 2 && !el.currentTime) {
        attempts.set(el, n + 1);
        const url = el.src;
        setTimeout(() => {
          if (!el.isConnected || el.src !== url) return;
          if (el.tagName === 'VIDEO') {
            if (el.error) el.load();
          } else el.src = url;
        }, 1000 * (n + 1));
        return;
      }
    }
    status(el, 'error');
  }, true);
  function retry(event) {
    const button = event.target.closest?.('[data-media-retry]');
    if (!button || event.type === 'keydown' && !['Enter',' '].includes(event.key)) return;
    event.preventDefault(); event.stopPropagation();
    const el = button.closest('.tw-media').querySelector('[data-trend-media]');
    attempts.delete(el);
    status(el, 'loading');
    if (el.matches(privateMedia)) { void loadPrivateMedia(el); return; }
    // Same authorized URL: no expiring signed links or cache-busting copies.
    const src = el.getAttribute('src'); el.removeAttribute('src'); el.setAttribute('src', src);
    if (el.tagName === 'VIDEO') el.load();
  }
  document.addEventListener('click', retry, true);
  document.addEventListener('keydown', retry, true);
  document.addEventListener('click', async event => {
    const button = event.target.closest?.('[data-trend-private-download]');
    if (!button) return;
    button.disabled = true;
    try {
      const blob = await privateBlob(button.dataset.trendPrivateDownload);
      const extension = {'image/png':'png','image/jpeg':'jpg','image/webp':'webp'}[blob.type] || 'bin';
      const url = URL.createObjectURL(blob);
      const link = Object.assign(document.createElement('a'), {href: url, download: 'nabex-original.' + extension});
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      button.textContent = 'Скачать оригинал';
    } catch {
      button.textContent = 'Повторить скачивание';
    } finally {
      button.disabled = false;
    }
  });
  window.NabexTrendMedia = {image, video, displayUrl, setPrivateAssetSession};
})();
