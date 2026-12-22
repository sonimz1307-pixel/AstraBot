/* Shared NABEX appearance preference; no Workspace or payment dependencies. */
(() => {
  'use strict';
  const key = 'nabex:interfaceTheme';
  const normalize = value => value === 'light' ? 'light' : 'dark';
  const read = () => {
    try { return normalize(localStorage.getItem(key)); }
    catch (_) { return normalize(document.documentElement.dataset.theme); }
  };
  const apply = value => {
    const theme = normalize(value);
    document.documentElement.dataset.theme = theme;
    document.querySelectorAll('[data-blog-theme-toggle]').forEach(button => {
      const label = theme === 'light'
        ? 'Включить тёмную тему всего NABEX'
        : 'Включить светлую тему всего NABEX';
      button.textContent = theme === 'light' ? '☾ Тёмная тема' : '☀ Светлая тема';
      button.setAttribute('aria-label', label);
      button.setAttribute('title', label);
      button.setAttribute('aria-pressed', String(theme === 'light'));
    });
  };
  const nav = document.querySelector('.topbar .nav, .hw-nav');
  if (nav) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn blog-theme-toggle';
    button.setAttribute('data-blog-theme-toggle', '');
    button.addEventListener('click', () => {
      const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
      apply(next);
      try { localStorage.setItem(key, next); } catch (_) {}
    });
    nav.appendChild(button);
  }
  apply(read());
  window.addEventListener('pageshow', () => apply(read()));
  window.addEventListener('storage', event => {
    if (event.key === key || event.key === null) apply(read());
  });
})();
