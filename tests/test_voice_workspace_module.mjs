import assert from 'node:assert/strict';
import test from 'node:test';
import { renderVoiceWorkspace } from '../web_workspace_frontend/nabex-voice-workspace.mjs';

function context({ voice = {} } = {}) {
  const calls = [];
  const selected = voice.selected || null;
  const history = voice.historyItem || null;
  const state = {
    studio: 'voice',
    voice: {
      text: '',
      audioUrl: '',
      downloadUrl: '',
      modelId: 'eleven_multilingual_v2',
      isGenerating: false,
      errorText: '',
      lastGeneratedAt: '',
      ...voice,
    },
  };
  return {
    calls,
    state,
    selectedVoiceData: () => selected,
    voiceHistorySelectedItem: () => history,
    voiceHistoryAudioUrl: (item) => item?.audio_url || '',
    voiceHistoryDownloadUrl: (item) => item?.download_url || item?.audio_url || '',
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;'),
    voiceEstimatedDurationText: () => 'около 5 сек.',
    voiceModelLabel: (id) => id || 'Модель не выбрана',
    formatDate: (value) => String(value),
    voiceDownloadFilename: () => 'nabex-voice.mp3',
  };
}

test('Voice Studio renders editor and empty result state', () => {
  const html = renderVoiceWorkspace(context({ voice: { text: 'Привет, NABEX!' } }));
  assert.match(html, /Текст для озвучки/);
  assert.match(html, /Привет, NABEX!/);
  assert.match(html, /Пока результата нет/);
  assert.match(html, /voice_text/);
});

test('Voice Studio renders audio player and download link', () => {
  const html = renderVoiceWorkspace(context({ voice: {
    text: 'Тест озвучки',
    audioUrl: 'https://cdn.example.test/audio.mp3',
    downloadUrl: 'https://cdn.example.test/download.mp3',
    selected: { name: 'Demo voice' },
  } }));
  assert.match(html, /<audio/);
  assert.match(html, /https:\/\/cdn\.example\.test\/audio\.mp3/);
  assert.match(html, /https:\/\/cdn\.example\.test\/download\.mp3/);
  assert.match(html, /Demo voice/);
});

test('Voice Studio displays generation progress and escaped errors', () => {
  const html = renderVoiceWorkspace(context({ voice: {
    isGenerating: true,
    errorText: '<provider error>',
  } }));
  assert.match(html, /Генерирую аудио/);
  assert.match(html, /&lt;provider error&gt;/);
});

test('Voice Studio restores selected history audio and download URL', () => {
  const html = renderVoiceWorkspace(context({ voice: {
    historyItem: { audio_url: 'https://cdn.example.test/history.mp3', download_url: 'https://cdn.example.test/history-download.mp3', voice_name: 'History voice' },
  } }));
  assert.match(html, /history\.mp3/);
  assert.match(html, /history-download\.mp3/);
  assert.match(html, /History voice/);
});

test('renderer is UI-only and performs no network, billing, or generation operations', () => {
  const html = renderVoiceWorkspace(context());
  assert.equal(typeof html, 'string');
  assert.doesNotMatch(html, /fetch\(|XMLHttpRequest|charge|refund|generation/i);
});
