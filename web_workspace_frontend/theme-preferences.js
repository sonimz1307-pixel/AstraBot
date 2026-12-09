(() => {
  const STORAGE_KEY = 'nabex:interfaceTheme';

  function normalizeTheme(value) {
    return value === 'light' ? 'light' : 'dark';
  }

  function applyTheme(value) {
    const theme = normalizeTheme(value);
    document.documentElement.dataset.theme = theme;
    document.documentElement.style.colorScheme = theme;
    const themeColor = document.querySelector('meta[name="theme-color"]');
    if (themeColor) themeColor.setAttribute('content', theme === 'light' ? '#f7f4ee' : '#08090c');

    const light = theme === 'light';
    const label = light ? 'Включить тёмную тему' : 'Включить светлую тему';
    document.querySelectorAll('[data-theme-toggle]').forEach((button) => {
      button.textContent = light ? '☾' : '☀';
      button.setAttribute('aria-label', label);
      button.setAttribute('title', label);
      button.setAttribute('aria-pressed', String(light));
    });
  }

  let currentTheme = 'dark';
  try {
    currentTheme = normalizeTheme(localStorage.getItem(STORAGE_KEY));
  } catch (_) {}

  // Apply before the page body is painted so separate NABEX pages share the saved preference.
  applyTheme(currentTheme);

  document.addEventListener('DOMContentLoaded', () => applyTheme(currentTheme), { once: true });

  document.addEventListener('click', (event) => {
    const target = event.target;
    const button = target && typeof target.closest === 'function'
      ? target.closest('[data-theme-toggle]')
      : null;
    if (!button) return;

    currentTheme = currentTheme === 'light' ? 'dark' : 'light';
    try {
      localStorage.setItem(STORAGE_KEY, currentTheme);
    } catch (_) {}
    applyTheme(currentTheme);
  });

  window.addEventListener('storage', (event) => {
    if (event.key !== STORAGE_KEY) return;
    currentTheme = normalizeTheme(event.newValue);
    applyTheme(currentTheme);
  });
})();
