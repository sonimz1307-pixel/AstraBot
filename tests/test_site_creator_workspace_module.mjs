import assert from 'node:assert/strict';
import test from 'node:test';
import { renderHistoryWorkspace } from '../web_workspace_frontend/nabex-site-creator-workspace.mjs';

function context(overrides = {}) {
  const state = {
    authToken: '',
    me: null,
    balance: 0,
    siteBuilder: {
      projects: [], versions: [], jobs: [], selectedProjectId: '',
      prices: { create: 30, revision: 10 },
      create: { title: '', briefRaw: '', extraTextsRaw: '' },
      revisionText: '',
      lastError: '',
      loading: false,
    },
  };
  const { state: stateOverrides = {}, ...helperOverrides } = overrides;
  return {
    state: {
      ...state,
      ...stateOverrides,
      siteBuilder: { ...state.siteBuilder, ...(stateOverrides.siteBuilder || {}) },
    },
    siteBuilderHiddenSet: () => new Set(),
    siteBuilderProjectHideKey: () => '',
    siteBuilderSelectedProject: () => null,
    siteBuilderVersionHideKey: () => '',
    siteBuilderJobHideKey: () => '',
    escapeHtml: (value) => String(value ?? ''),
    siteBuilderStatusTone: () => 'muted',
    siteBuilderStatusLabel: (value) => String(value || ''),
    formatDate: (value) => String(value || ''),
    renderInlineUploadField: () => '<input data-test="upload-field">',
    SITE_BUILDER_BRIEF_SAMPLE_URL: '/brief.txt',
    ...helperOverrides,
  };
}

test('logged-out Site Creator renders sign-in guidance without side effects', () => {
  const html = renderHistoryWorkspace(context());
  assert.match(html, /Site Creator/);
  assert.match(html, /нужен вход через Telegram/);
  assert.match(html, /data-studio="profile"/);
});

test('authenticated empty Site Creator renders local workspace state', () => {
  const ctx = context({
    state: {
      authToken: 'test-token',
      me: { id: 'test-user' },
    },
  });
  const html = renderHistoryWorkspace(ctx);
  assert.match(html, /Новый проект сайта/);
  assert.match(html, /Создать проект/);
  assert.match(html, /Проекты сайтов/);
  assert.match(html, /Скачать образец брифа/);
});

test('empty-state render remains side-effect-free', () => {
  let forbiddenCalls = 0;
  const ctx = context({
    state: { authToken: 'test-token', me: { id: 'test-user' } },
    renderInlineUploadField: () => { forbiddenCalls += 1; return ''; },
  });
  renderHistoryWorkspace(ctx);
  assert.equal(forbiddenCalls, 0, 'upload field is only rendered for an existing selected project');
});
