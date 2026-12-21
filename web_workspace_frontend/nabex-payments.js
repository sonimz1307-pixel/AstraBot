/* Shared checkout chooser. Availability is enforced again by the backend. */
(function () {
  'use strict';
  let selectionOpen = false;

  async function choose(loadMethods) {
    let response;
    try {
      response = await loadMethods();
    } catch (error) {
      // apiFetch throws on non-2xx; direct fetch returns the same HTTP status.
      if ([401, 403, 404].includes(Number(error && error.status))) return '';
      throw error;
    }
    // Supports frontend-first rollout and the existing sign-in redirect.
    if ([401, 403, 404].includes(response.status)) return '';
    if (!response.ok) throw new Error('Не удалось загрузить способы оплаты. Попробуйте ещё раз.');
    const data = await response.json();
    if (!data || !data.ok || !Array.isArray(data.methods)) {
      throw new Error('Не удалось загрузить способы оплаты.');
    }
    const methods = data.methods.filter(item => item && ['legacy', 'new', 'tbank'].includes(item.id));
    if (!methods.length) return ''; // Existing Telegram Stars fallback.
    if (methods.length === 1) return methods[0].id;
    if (selectionOpen) throw new Error('Сначала завершите выбор способа оплаты.');
    selectionOpen = true;

    return new Promise(resolve => {
      const previousFocus = document.activeElement;
      const dialog = document.createElement('dialog');
      dialog.className = 'payment-method-dialog';
      dialog.setAttribute('aria-label', 'Способ оплаты');
      const title = document.createElement('h2');
      title.textContent = 'Способ оплаты';
      title.style.cssText = 'margin:0 0 10px;font-size:22px;';
      const hint = document.createElement('p');
      hint.textContent = 'Выберите, как перейти к оплате';
      hint.style.cssText = 'margin:0 0 18px;font-size:14px;';
      dialog.append(title, hint);

      let done = false;
      function finish(value) {
        if (done) return;
        done = true;
        if (typeof dialog.close === 'function' && dialog.open) dialog.close();
        dialog.remove();
        selectionOpen = false;
        if (previousFocus && typeof previousFocus.focus === 'function') previousFocus.focus();
        resolve(value);
      }
      for (const method of methods) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = method.label;
        button.className = 'payment-method-dialog__option';
        if (method.id === data.default) button.classList.add('is-default');
        button.addEventListener('click', () => finish(method.id));
        dialog.append(button);
      }
      const cancel = document.createElement('button');
      cancel.type = 'button';
      cancel.textContent = 'Отмена';
      cancel.className = 'payment-method-dialog__cancel';
      cancel.addEventListener('click', () => finish(null));
      dialog.append(cancel);
      dialog.addEventListener('cancel', event => { event.preventDefault(); finish(null); });
      document.body.append(dialog);
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else {
        dialog.setAttribute('open', '');
        dialog.style.position = 'fixed';
        dialog.style.top = '20vh';
        dialog.style.left = '50%';
        dialog.style.margin = '0';
        dialog.style.transform = 'translateX(-50%)';
      }
      const first = dialog.querySelector('button');
      if (first) first.focus();
    });
  }

  window.NabexPayments = Object.freeze({ choose });
})();
