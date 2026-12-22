/* Marketplace links are hidden unless its own server flag is enabled. */
(() => {
  'use strict';
  fetch('/api/trends/config', {credentials:'same-origin',headers:{Accept:'application/json'}})
    .then(response => response.ok ? response.json() : null)
    .then(config => { if (config?.marketplace_enabled) document.querySelectorAll('[data-trend-marketplace-link]').forEach(link => { link.hidden=false; link.style.removeProperty('display'); }); })
    .catch(() => {});
})();
