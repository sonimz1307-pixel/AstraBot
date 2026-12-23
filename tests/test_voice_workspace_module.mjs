import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import { renderVoiceWorkspace } from '../web_workspace_frontend/nabex-voice-workspace.mjs';

for (const path of ['web_workspace_frontend/app.js', 'production/timeweb/site/app.js']) {
  test(`${path} requires a new voice selection for retired history voices`, async () => {
    const source = readFileSync(new URL(`../${path}`, import.meta.url), 'utf8');
    const functions = ['selectedVoiceData', 'supportedVoiceModel', 'voiceLanguageForRequest',
      'applyVoiceHistoryItemToWorkspace', 'runVoice'];
    const declarations = functions.map((name) =>
      source.match(new RegExp(`^(?:async )?function ${name}\\([\\s\\S]*?^}`, 'm'))?.[0]
      ?? assert.fail(`Missing ${name}`));
    const constants = source.match(/^const VOICE_FIXED_OUTPUT_FORMAT[^\n]*\nconst VOICE_MODEL_OPTIONS = \[[\s\S]*?^\];/m);
    assert.ok(constants);

    const voice = { voices: [{ voice_id: 'catalog-voice' }], languageCode: 'ru' };
    const requests = [];
    const messages = [];
    const noop = () => {};
    const runtime = runInNewContext(`${constants[0]}\n${declarations.join('\n')}\n({ applyVoiceHistoryItemToWorkspace, runVoice })`, {
      state: { voice, voiceHistory: {} },
      requireAuth: () => true,
      stopVoicePolling: noop, revokeVoiceAudioUrl: noop, saveState: noop, render: noop, pushRun: noop,
      voiceHistoryAudioUrl: (item) => item.audio_url,
      voiceHistoryDownloadUrl: (item) => item.audio_url,
      toast: (...message) => messages.push(message),
      apiFetch: async (route, options) => {
        requests.push({ route, body: JSON.parse(options.body) });
        return { json: async () => ({}) };
      },
    });

    runtime.applyVoiceHistoryItemToWorkspace({
      id: 'legacy', voice_id: 'retired-voice', model: 'eleven_flash_v2_5', text: 'Пример',
      audio_url: 'https://example.test/recording.mp3',
    }, { silent: true });
    assert.equal(voice.audioUrl, 'https://example.test/recording.mp3');
    assert.equal(voice.modelId, 'eleven_multilingual_v2');
    await runtime.runVoice();
    assert.equal(requests.length, 0);
    assert.match(messages.at(-1)[2], /Выбери доступный голос/);

    voice.voiceId = 'catalog-voice';
    await runtime.runVoice();
    assert.equal(requests[0].body.language_code, 'auto');
    voice.modelId = 'eleven_turbo_v2_5';
    await runtime.runVoice();
    assert.equal(requests[1].body.language_code, 'ru');
  });
}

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
