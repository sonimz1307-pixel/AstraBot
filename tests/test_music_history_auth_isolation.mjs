import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

const source = await readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
const start = source.indexOf('async function loadMusicHistory(options = {}) {');
const end = source.indexOf('\nasync function loadMusicHistoryItem(', start);
assert.ok(start >= 0 && end > start, 'loadMusicHistory function must exist');
const fn = source.slice(start, end);

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function harness() {
  const context = {
    state: {
      authToken: 'token-old',
      musicHistory: {
        items: [], selectedId: '', selectedItem: null, loaded: false,
        loading: false, lastError: '', limit: 24, offset: 0,
      },
    },
    runtime: { historyLoadedAt: { music: 0 } },
    apiFetch: async () => { throw new Error('apiFetch mock not configured'); },
    render() {},
    toast() {},
    URLSearchParams,
    Date,
    String,
    Array,
  };
  vm.runInNewContext(fn, context);
  return context;
}

test('music history response from a previous login is ignored', async () => {
  const h = harness();
  const gate = deferred();
  h.apiFetch = async () => gate.promise;
  const pending = h.loadMusicHistory({ silent: true });

  // Simulate logout followed by a new login while the old request is pending.
  h.state.authToken = 'token-new';
  h.state.musicHistory.items = [];
  h.state.musicHistory.selectedId = '';
  h.state.musicHistory.selectedItem = null;
  h.state.musicHistory.loaded = false;
  h.state.musicHistory.loading = false;
  h.state.musicHistory.lastError = '';

  gate.resolve({ json: async () => ({ items: [{ id: 'old-account-item' }] }) });
  const result = await pending;

  assert.deepEqual(Array.from(result), []);
  assert.deepEqual(Array.from(h.state.musicHistory.items), []);
  assert.equal(h.state.musicHistory.loaded, false);
  assert.equal(h.state.musicHistory.loading, false);
  assert.equal(h.runtime.historyLoadedAt.music, 0);
});

test('music history response is applied when the login is unchanged', async () => {
  const h = harness();
  h.apiFetch = async () => ({ json: async () => ({ items: [{ id: 'current-item' }] }) });
  const result = await h.loadMusicHistory({ silent: true });

  assert.deepEqual(Array.from(result, item => item.id), ['current-item']);
  assert.deepEqual(Array.from(h.state.musicHistory.items, item => item.id), ['current-item']);
  assert.equal(h.state.musicHistory.loaded, true);
  assert.equal(h.state.musicHistory.loading, false);
  assert.ok(h.runtime.historyLoadedAt.music > 0);
});

test('logout clears music history and its loading state', () => {
  const logoutStart = source.indexOf('async function logoutWorkspace() {');
  const logoutEnd = source.indexOf('\nfunction openAuthModal(', logoutStart);
  assert.ok(logoutStart >= 0 && logoutEnd > logoutStart, 'logoutWorkspace function must exist');
  const logout = source.slice(logoutStart, logoutEnd);
  assert.match(logout, /state\.musicHistory\.items = \[\]/);
  assert.match(logout, /state\.musicHistory\.selectedId = ''/);
  assert.match(logout, /state\.musicHistory\.selectedItem = null/);
  assert.match(logout, /state\.musicHistory\.loading = false/);
  assert.match(logout, /state\.musicHistory\.loaded = false/);
});

test('invalid auth token clears music history and its loading state', () => {
  const authStart = source.indexOf('async function loadMe() {');
  const authEnd = source.indexOf('\\nasync function ', authStart + 1);
  assert.ok(authStart >= 0 && authEnd > authStart, 'loadMe function must exist');
  const authFailure = source.slice(authStart, authEnd);
  assert.match(authFailure, /state\\.authToken = ''/);
  assert.match(authFailure, /state\\.musicHistory\\.items = \\[\\]/);
  assert.match(authFailure, /state\\.musicHistory\\.selectedId = ''/);
  assert.match(authFailure, /state\\.musicHistory\\.selectedItem = null/);
  assert.match(authFailure, /state\\.musicHistory\\.loading = false/);
  assert.match(authFailure, /state\\.musicHistory\\.loaded = false/);
});
