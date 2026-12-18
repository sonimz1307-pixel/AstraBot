import assert from 'node:assert/strict';
import test from 'node:test';
import { renderProfileWorkspace } from '../web_workspace_frontend/nabex-profile-workspace.mjs';

function context({ user = null, profileTab = 'login', registerPendingEmail = '', linkPendingEmail = '' } = {}) {
  const calls = [];
  return {
    calls,
    state: { me: user, authUi: { profileTab, registerPendingEmail, linkPendingEmail } },
    renderTelegramAuthSlot: (mountId) => { calls.push(mountId); return '<div data-test="telegram-login"></div>'; },
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;'),
    formatUserName: (value) => value?.display_name || value?.username || 'User',
    authMethodsLabel: (value) => value?.email ? 'Email + Telegram' : 'Telegram',
  };
}

test('logged-out Profile renders login and registration controls', () => {
  const ctx = context();
  const html = renderProfileWorkspace(ctx);
  assert.match(html, /Вход и регистрация/);
  assert.match(html, /profile-tab-login/);
  assert.match(html, /profile-tab-register/);
  assert.match(html, /data-test="telegram-login"/);
  assert.deepEqual(ctx.calls, ['profileTelegramLoginMount']);
});

test('logged-out Profile preserves pending email and selected registration tab', () => {
  const html = renderProfileWorkspace(context({ profileTab: 'register', registerPendingEmail: 'demo@example.test' }));
  assert.match(html, /Регистрация/);
  assert.match(html, /value="demo@example\.test"/);
  assert.match(html, /profileRegisterStartBtn/);
});

test('authenticated Profile renders account and linked-login status', () => {
  const html = renderProfileWorkspace(context({ user: {
    display_name: 'Demo User',
    email: 'demo@example.test',
    email_verified: true,
    username: 'demo',
    linked_telegram_user_id: 123,
  } }));
  assert.match(html, /Профиль/);
  assert.match(html, /Demo User/);
  assert.match(html, /demo@example\.test/);
  assert.match(html, /@demo/);
  assert.match(html, /profileLogoutBtn/);
});

test('Profile renderer is UI-only and performs no auth or billing operations', () => {
  const ctx = context();
  const html = renderProfileWorkspace(ctx);
  assert.equal(typeof html, 'string');
  assert.equal(ctx.calls.length, 1);
  assert.doesNotMatch(html, /fetch\(|XMLHttpRequest|charge|refund|generation/i);
});
