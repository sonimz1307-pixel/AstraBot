/* Recheck an outstanding checkout when the buyer returns to a Telegram Mini App. */
window.NabexTelegramPaymentStatus = function ({ storageKey, tg, uid, onApplied, tbankOnly = false }) {
  let checking = false;
  let timer;

  function pendingId() {
    try { return localStorage.getItem(storageKey) || ""; } catch { return ""; }
  }

  async function check(remaining = 6) {
    if (checking || document.hidden) return;
    clearTimeout(timer);
    const id = pendingId();
    const isTbank = id.startsWith("tb-");
    if (!id || (tbankOnly && !isTbank) || (isTbank && !tg?.initData)) return;

    checking = true;
    let retry = isTbank;
    try {
      const response = await fetch("/api/tg/payment/status", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": tg?.initData || "" },
        body: JSON.stringify({ payment_id: id, uid })
      });
      if (response.status === 403) retry = false;
      if (!response.ok) return;
      const data = await response.json();
      if (!data.ok || id !== pendingId() || document.hidden) return;
      if (data.status !== "applied" && data.status !== "canceled") return;
      if (isTbank && data.status === "applied" && !data.credit_message) return;

      retry = false;
      localStorage.removeItem(storageKey);
      if (data.status === "applied") await onApplied(data);
    } catch {
      // The bank callback also settles orders when the buyer closes Telegram.
    } finally {
      checking = false;
      if (pendingId() && pendingId() !== id) {
        timer = setTimeout(() => check(), 0);
      } else if (retry && remaining > 0 && !document.hidden) {
        timer = setTimeout(() => check(remaining - 1), 3000);
      }
    }
  }

  const resume = () => check();
  window.addEventListener("focus", resume);
  document.addEventListener("visibilitychange", resume);
  if (tg?.onEvent) tg.onEvent("activated", resume);
  return resume;
};
