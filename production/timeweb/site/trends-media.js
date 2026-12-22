/* Display-only derivatives and visible loading/error states for both studios. */
(() => {
  'use strict';
  const escape = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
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
    const picture=frame(`<img data-trend-media src="${escape(src)}" alt="${escape(alt)}" loading="${lazy ? 'lazy' : 'eager'}" decoding="async">`, small);
    return variant==='preview' ? `<span class="tw-media-with-original">${picture}<a class="tw-original" href="${escape(displayUrl(value, ''))}" target="_blank" rel="noopener noreferrer">Открыть оригинал</a></span>` : picture;
  }
  function video(value, cover = '') {
    const src = displayUrl(value, '');
    if (!src) return '';
    return frame(`<video data-trend-media src="${escape(src)}"${cover ? ` poster="${escape(displayUrl(cover))}"` : ''} controls playsinline preload="metadata" controlslist="nodownload" aria-label="Результат тестовой генерации"></video>`);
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
  document.addEventListener('error', e => status(e.target, 'error'), true);
  function retry(event) {
    const button = event.target.closest?.('[data-media-retry]');
    if (!button || event.type === 'keydown' && !['Enter',' '].includes(event.key)) return;
    event.preventDefault(); event.stopPropagation();
    const el = button.closest('.tw-media').querySelector('[data-trend-media]');
    status(el, 'loading');
    // Same authorized URL: no expiring signed links or cache-busting copies.
    const src = el.getAttribute('src'); el.removeAttribute('src'); el.setAttribute('src', src);
    if (el.tagName === 'VIDEO') el.load();
  }
  document.addEventListener('click', retry, true);
  document.addEventListener('keydown', retry, true);
  window.NabexTrendMedia = {image, video, displayUrl};
})();
