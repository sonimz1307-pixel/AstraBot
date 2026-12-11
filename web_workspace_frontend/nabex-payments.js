/* Return the single supported provider for new token and tariff purchases. */
(function () {
  'use strict';

  async function choose(loadMethods) {
    const english = typeof document !== 'undefined'
      && document.documentElement.lang.toLowerCase().startsWith('en');
    const unavailable = english ? 'T-Bank checkout is currently unavailable.' : 'Оплата через Т-Банк сейчас недоступна.';
    const response = await loadMethods();
    if (!response.ok) throw new Error(unavailable);
    const data = await response.json();
    if (!data || !data.ok || !Array.isArray(data.methods) ||
        !data.methods.some(method => method && method.id === 'tbank')) {
      throw new Error(unavailable);
    }
    return 'tbank';
  }

  window.NabexPayments = Object.freeze({ choose });
})();
