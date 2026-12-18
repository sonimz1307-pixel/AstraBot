import assert from 'node:assert/strict';
import test from 'node:test';
import { renderMusicWorkspace } from '../web_workspace_frontend/nabex-music-workspace.mjs';

function context({ ai = 'suno', activeTab = 'idea', extra = {} } = {}) {
  const calls = [];
  const state = {
    studio: 'music',
    music: {
      ai, backend: '', mode: 'idea', activeTab, lastEditorTab: 'idea',
      toolAction: 'upload-cover', model: 'V4_5', instrumental: false,
      vocalGender: 'auto', personaId: '', ideaText: 'A cinematic pop song',
      lyricsText: '[Verse] Hello world', songwriter: { messages: [], input: '', loading: false },
      toolTaskStatus: 'idle', toolTaskId: '', toolTracks: [], toolPrompt: '',
      uploadFileName: '', continueAt: 60, personaResult: null, status: 'idle',
      isGenerating: false, results: [], showAdvancedPanel: false, ...extra,
    },
    musicHistory: { items: [], selectedItem: null, selectedId: '' },
  };
  return {
    calls, state,
    ensureMusicCompatibility: (options) => { calls.push(['compatibility', options]); },
    musicSelectedItem: () => null,
    musicCurrentTracks: () => [],
    musicExpectedTrackCount: () => ai === 'suno' ? 2 : 1,
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;'),
    musicToolActionMeta: () => ({ title: 'Кавер по файлу' }),
    renderMusicWorkspaceStage: (options) => { calls.push(['stage', options]); return '<div data-test="music-stage"></div>'; },
    renderMusicAdvancedSettingsPanel: (options) => { calls.push(['advanced', options]); return '<div data-test="music-advanced"></div>'; },
    musicToolPromptMeta: () => ({ label: 'Текст для инструмента', hint: 'Описание', placeholder: 'Введите текст' }),
    musicToolStatusText: () => 'Статус инструмента',
  };
}

test('Music Studio renders Suno idea editor and workspace stage', () => {
  const ctx = context();
  const html = renderMusicWorkspace(ctx);
  assert.match(html, /Описание трека/);
  assert.match(html, /A cinematic pop song/);
  assert.match(html, /data-test="music-stage"/);
  assert.equal(ctx.calls[0][0], 'compatibility');
  assert.equal(ctx.calls[0][1].preserveLyricsTab, false);
});

test('Music Studio renders lyrics editor only for Suno', () => {
  const ctx = context({ activeTab: 'lyrics' });
  const html = renderMusicWorkspace(ctx);
  assert.match(html, /Готовый текст песни/);
  assert.match(html, /\[Verse\] Hello world/);
  assert.match(html, /music-open-songwriter/);
});

test('Music Studio renders songwriter composer and escaped messages', () => {
  const ctx = context({ activeTab: 'songwriter', extra: { songwriter: {
    messages: [{ role: 'assistant', content: '<draft>' }], input: 'Make a chorus', loading: false,
  } } });
  const html = renderMusicWorkspace(ctx);
  assert.match(html, /Генератор текста песни/);
  assert.match(html, /&lt;draft&gt;/);
  assert.match(html, /Make a chorus/);
  assert.match(html, /songwriter-send/);
});

test('Music Studio renders Suno audio tools and upload controls', () => {
  const ctx = context({ activeTab: 'tools', extra: { toolTaskId: 'task-123' } });
  const html = renderMusicWorkspace(ctx);
  assert.match(html, /Инструменты для готового аудио/);
  assert.match(html, /Кавер по файлу/);
  assert.match(html, /music_sourceAudio/);
  assert.match(html, /task-123/);
});

test('Udio falls back to idea tab without exposing Suno-only tools', () => {
  const ctx = context({ ai: 'udio', activeTab: 'tools' });
  const html = renderMusicWorkspace(ctx);
  assert.match(html, /Описание трека для Udio/);
  assert.doesNotMatch(html, /Инструменты для готового аудио/);
});

test('renderer is UI-only and performs no network, billing, or generation operations', () => {
  const html = renderMusicWorkspace(context());
  assert.equal(typeof html, 'string');
  assert.doesNotMatch(html, /fetch\(|XMLHttpRequest|charge|refund|generation/i);
});
