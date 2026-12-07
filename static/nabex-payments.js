/* Return the single supported provider for new token and tariff purchases. */
(function () {
  'use strict';

  async function choose(loadMethods) {
    const response = await loadMethods();
    if (!response.ok) throw new Error('Не удалось проверить доступность оплаты. Попробуйте ещё раз.');
    const data = await response.json();
    if (!data || !data.ok || !Array.isArray(data.methods) ||
        !data.methods.some(method => method && method.id === 'tbank')) {
      throw new Error('Оплата через Т-Банк сейчас недоступна.');
    }
    return 'tbank';
  }

  window.NabexPayments = Object.freeze({ choose });
})();
