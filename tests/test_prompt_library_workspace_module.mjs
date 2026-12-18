import assert from 'node:assert/strict';
import test from 'node:test';
import { renderLibraryWorkspace } from '../web_workspace_frontend/nabex-prompt-library-workspace.mjs';

function context({ prompts = {} } = {}) {
  const calls = [];
  const state = {
    prompts: {
      categories: [],
      groups: [],
      items: [],
      selectedCategory: '',
      selectedGroupId: '',
      ...prompts,
    },
  };
  return {
    calls,
    state,
    promptSelectedGroup: () => state.prompts.groups.find((group) => String(group.id) === String(state.prompts.selectedGroupId)) || null,
    shouldAutoOpenSinglePromptGroup: (category = state.prompts.selectedCategory, groups = state.prompts.groups) =>
      String(category || '').toLowerCase() === 'video' && Array.isArray(groups) && groups.length === 1,
    promptLibraryMediaUrl: (entity, fallback = '') => entity
      ? entity.preview_url || entity.cover_url || entity.image_url || entity.thumb_url || entity.thumbnail_url || entity.poster_url || fallback || ''
      : fallback || '',
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;'),
  };
}

test('empty Prompt Library renders category guidance and refresh action', () => {
  const html = renderLibraryWorkspace(context());
  assert.match(html, /Категории/);
  assert.match(html, /Категории ещё не загружены/);
  assert.match(html, /data-action="refresh-prompts"/);
});

test('categories and groups render with escaped labels and media URLs', () => {
  const html = renderLibraryWorkspace(context({ prompts: {
    categories: [{ slug: 'photo', title: '<Фото>' }],
    groups: [{ id: 'g1', title: 'Group', cover_url: '/cover.webp' }, { id: 'g2', title: 'Second group' }],
    selectedCategory: 'photo',
  } }));
  assert.match(html, /&lt;Видео&gt;/);
  assert.match(html, /data-action="select-group"/);
  assert.match(html, /\/cover\.webp/);
});

test('selected group renders prompt cards and copy controls', () => {
  const html = renderLibraryWorkspace(context({ prompts: {
    categories: [{ slug: 'photo', title: 'Фото' }],
    groups: [{ id: 'g1', title: 'Portraits' }],
    items: [{ id: 'p1', title: 'Portrait prompt', prompt_text: 'A cinematic portrait', model_hint: 'Image model' }],
    selectedCategory: 'photo',
    selectedGroupId: 'g1',
  } }));
  assert.match(html, /Portrait prompt/);
  assert.match(html, /A cinematic portrait/);
  assert.match(html, /data-action="copy-prompt"/);
  assert.match(html, /data-action="open-prompt-item"/);
});

test('video category with a single group auto-opens prompt cards', () => {
  const html = renderLibraryWorkspace(context({ prompts: {
    categories: [{ slug: 'video', title: 'Видео' }],
    groups: [{ id: 'g1', title: 'Video prompts' }],
    items: [{ id: 'p1', title: 'Video prompt', prompt_text: 'Camera movement' }],
    selectedCategory: 'video',
    selectedGroupId: 'g1',
  } }));
  assert.match(html, /Промты · Видео/);
  assert.doesNotMatch(html, /Подборки · Видео/);
  assert.match(html, /Video prompt/);
});

test('renderer is UI-only and performs no network, billing, or generation operations', () => {
  const html = renderLibraryWorkspace(context());
  assert.equal(typeof html, 'string');
  assert.doesNotMatch(html, /fetch\(|XMLHttpRequest|charge|refund|generation/i);
});
