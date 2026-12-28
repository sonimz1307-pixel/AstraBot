const main = document.querySelector('#tw-app');
const sessionKey = 'nabex-workshop-mini-app';
const catalogKey = 'nabex-workshop-catalog-return';
const restoreParam = 'tg_catalog_return';

function readSession(key) {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeSession(key, value) {
  try {
    sessionStorage.setItem(key, value);
  } catch {
    // The catalog link remains usable when storage is disabled.
  }
}

const launched = new URLSearchParams(location.hash.slice(1)).has('tgWebAppPlatform');
if (launched) writeSession(sessionKey, '1');

if (main && (launched || readSession(sessionKey) === '1')) {
  const detailPage = /^\/trend\/[^/]+\/?$/.test(location.pathname);
  const page = new URL(location.href);
  const restoreRequested = page.searchParams.has(restoreParam);
  page.searchParams.delete(restoreParam);
  let saved;
  try {
    saved = JSON.parse(readSession(catalogKey));
  } catch {
    saved = null;
  }

  function returnUrl() {
    const destination = new URL('/trends', location.origin);
    if (saved?.detailPath === location.pathname) {
      const previous = new URL(saved.catalogUrl, location.origin);
      if (previous.origin === location.origin && previous.pathname === '/trends') {
        destination.search = previous.search;
        destination.searchParams.set(restoreParam, '1');
      }
    }
    return destination;
  }

  if (location.pathname === '/trends') {
    main.addEventListener('click', (event) => {
      const link = event.target.closest('a[href]');
      if (!link || !main.querySelector('.tw-grid')) return;
      const detail = new URL(link.href);
      if (detail.origin !== location.origin || !/^\/trend\/[^/]+\/?$/.test(detail.pathname)) return;
      const catalogUrl = new URL(location.href);
      catalogUrl.searchParams.delete(restoreParam);
      writeSession(catalogKey, JSON.stringify({
        catalogUrl: catalogUrl.pathname + catalogUrl.search,
        detailPath: detail.pathname,
        scrollY: window.scrollY,
      }));
    }, {capture: true});
  }

  if (detailPage || (restoreRequested && location.pathname === '/trends')) {
    const syncNavigation = () => {
      if (detailPage) {
        const backLink = main.querySelector('.tw-trend-back');
        if (!backLink) return;
        backLink.href = returnUrl().href;
        // The first paint may be replaced by the full card or a successful retry.
        return;
      } else {
        if (!main.querySelector('.tw-grid')) return;
        history.replaceState(history.state, '', page.pathname + page.search + page.hash);
        if (saved?.catalogUrl === page.pathname + page.search && Number.isFinite(saved.scrollY)) {
          requestAnimationFrame(() => window.scrollTo(0, saved.scrollY));
        }
      }
      observer.disconnect();
    };
    const observer = new MutationObserver(syncNavigation);
    observer.observe(main, {childList: true, subtree: true});
    syncNavigation();
  }

  function connectTelegram() {
    const button = window.Telegram?.WebApp?.BackButton;
    if (!button || !detailPage) return;
    const showBack = () => button.show();
    button.onClick(() => {
      button.hide();
      location.assign(returnUrl());
    });
    window.addEventListener('pageshow', showBack);
    window.addEventListener('pagehide', () => button.hide());
    showBack();
  }

  if (window.Telegram?.WebApp) {
    connectTelegram();
  } else {
    const sdk = document.createElement('script');
    sdk.src = 'https://telegram.org/js/telegram-web-app.js?65';
    sdk.onload = connectTelegram;
    document.head.append(sdk);
  }
}
