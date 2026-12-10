/* NABEX premium navigation and global appearance controls.
 * Theme is shared by the landing page and workspace; language labels remain scoped to public navigation.
 */
(() => {
  'use strict';

  const header = document.querySelector('.site-topbar--premium');
  if (!header) return;
  // Header labels are managed here, not by the legacy V3 DOM translator.
  header.setAttribute('translate', 'no');
  const legacySelector = 'select[data-nabex-language]';

  const THEME_KEY = 'nabex:interfaceTheme';
  const LANGUAGE_KEY = 'nabex:interfaceLanguage';

  const readPreference = (key, fallback, allowed) => {
    try {
      const value = window.localStorage.getItem(key);
      return allowed.includes(value) ? value : fallback;
    } catch (_) {
      return fallback;
    }
  };

  let theme = readPreference(THEME_KEY, 'dark', ['dark', 'light']);
  let language = readPreference(LANGUAGE_KEY, 'ru', ['ru', 'en']);

  const applyTheme = () => {
    document.documentElement.dataset.theme = theme;
    const light = theme === 'light';

    header.querySelectorAll('.site-primary-nav a').forEach((link) => {
      if (light) link.style.setProperty('color', '#403322', 'important');
      else link.style.removeProperty('color');
    });
    header.querySelectorAll('.site-icon-button').forEach((control) => {
      if (light) control.style.setProperty('color', '#332416', 'important');
      else control.style.removeProperty('color');
    });
    header.querySelectorAll('.language-option:not(.is-active)').forEach((control) => {
      if (light) control.style.setProperty('color', '#594b3b', 'important');
      else control.style.removeProperty('color');
    });

    const label = language === 'en'
      ? (light ? 'Switch entire NABEX to dark theme' : 'Switch entire NABEX to light theme')
      : (light ? 'Включить тёмную тему всего NABEX' : 'Включить светлую тему всего NABEX');
    document.querySelectorAll('[data-header-action="toggle-theme"]').forEach((button) => {
      button.setAttribute('aria-label', label);
      button.setAttribute('title', label);
      button.setAttribute('aria-pressed', String(light));
      const icon = button.querySelector('.theme-toggle-icon');
      if (icon) icon.textContent = light ? '☾' : '☀';
    });
  };

  const applyLanguage = () => {
    header.querySelectorAll('[data-label-ru][data-label-en]').forEach((element) => {
      element.textContent = language === 'en' ? element.dataset.labelEn : element.dataset.labelRu;
    });
    header.querySelectorAll('[data-header-label-ru][data-header-label-en]').forEach((element) => {
      element.textContent = language === 'en' ? element.dataset.headerLabelEn : element.dataset.headerLabelRu;
    });

    const labels = language === 'en'
      ? {
          brand: 'NABEX — Home',
          nav: 'Main navigation',
          language: 'Navigation language',
          profile: 'Profile'
        }
      : {
          brand: 'NABEX — главная',
          nav: 'Основная навигация',
          language: 'Язык навигации',
          profile: 'Профиль'
        };

    header.querySelector('.site-topbar__brand')?.setAttribute('aria-label', labels.brand);
    header.querySelector('.site-primary-nav')?.setAttribute('aria-label', labels.nav);
    header.querySelector('.language-switcher--segmented')?.setAttribute('aria-label', labels.language);
    const profile = header.querySelector('.site-profile-button');
    if (profile) {
      profile.setAttribute('aria-label', labels.profile);
      profile.setAttribute('title', labels.profile);
    }

    header.querySelectorAll('.language-option').forEach((button) => {
      const active = button.dataset.language === language;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    applyTheme();
  };

  const persist = (key, value) => {
    try { window.localStorage.setItem(key, value); } catch (_) {}
  };

  document.addEventListener('click', (event) => {
    const control = event.target.closest('[data-header-action]');
    if (!control) return;

    if (control.dataset.headerAction === 'toggle-theme') {
      theme = theme === 'light' ? 'dark' : 'light';
      persist(THEME_KEY, theme);
      applyTheme();
      return;
    }

    if (control.dataset.headerAction === 'set-language') {
      if (!header.contains(control)) return;
      language = control.dataset.language === 'en' ? 'en' : 'ru';
      persist(LANGUAGE_KEY, language);
      applyLanguage();
      const legacy = document.querySelector(legacySelector);
      if (legacy) {
        legacy.value = language;
        legacy.dispatchEvent(new Event('change', { bubbles: true }));
      }
    }
  });

  document.addEventListener('change', (event) => {
    if (!event.target.matches?.(legacySelector)) return;
    language = event.target.value === 'en' ? 'en' : 'ru';
    persist(LANGUAGE_KEY, language);
    applyLanguage();
  });

  window.addEventListener('storage', (event) => {
    if (event.key === THEME_KEY && ['dark', 'light'].includes(event.newValue)) {
      theme = event.newValue;
      applyTheme();
    }
    if (event.key === LANGUAGE_KEY && ['ru', 'en'].includes(event.newValue)) {
      language = event.newValue;
      applyLanguage();
    }
  });

  applyLanguage();
})();
