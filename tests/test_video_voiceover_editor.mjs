import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../web_workspace_frontend/video_editor_v2/app.js', import.meta.url), 'utf8');
const editor = source.slice(source.indexOf('const VOICEOVER_JOB_KEY'), source.indexOf('function clamp('));

function storage() {
  const items = new Map();
  return {
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => items.set(key, value),
    removeItem: (key) => items.delete(key),
  };
}

test('the editor recovers an accepted voiceover after the response is lost and the page reloads', async () => {
  const localStorage = storage();
  const sessionStorage = storage();
  const ledger = [];
  const displayedVideos = [];
  const quote = {
    job_id: 'fixture-job', source_id: 'fixture-video', source_type: 'upload',
    text: 'Тестовая озвучка', original_volume: 0, voice_id: 'fixture-voice', quoted_tokens: 2,
  };
  let job;
  let postCount = 0;
  let offline = false;

  function loadEditor(savedQuote) {
    const elements = new Map();
    const state = {
      token: 'fixture-session', voiceoverJobId: '', voiceoverQuote: savedQuote,
      project: { video_clips: [{ source_type: quote.source_type, source_id: quote.source_id, volume: 0 }] },
    };
    const context = vm.createContext({
      state, voiceoverMode: true, window: { localStorage, sessionStorage }, crypto: webcrypto, TextEncoder,
      clearTimeout() {}, setTimeout() { return 1; }, authHeaders() { return {}; },
      $(id) {
        if (!elements.has(id)) elements.set(id, {
          value: id === 'voiceoverText' ? quote.text : quote.voice_id,
          classList: { add() {}, remove() {} }, addEventListener() {}, replaceChildren() {},
          set src(url) { displayedVideos.push(url); },
        });
        return elements.get(id);
      },
      async api(path, options) {
        if (path.endsWith('/options')) return { enabled: true, voices: [] };
        if (options.method === 'POST') {
          postCount++;
          const request = JSON.parse(options.body);
          assert.equal(localStorage.getItem('nabex:voiceover:active-job'), request.job_id);
          ledger.push(-request.quoted_tokens);
          job = { status: 'processing' };
          offline = true;
          throw new TypeError('response lost');
        }
        if (offline) throw new TypeError('offline');
        assert.ok(path.endsWith(`/${quote.job_id}`));
        return job;
      },
    });
    vm.runInContext(editor, context);
    return context;
  }

  await vm.runInContext('startVoiceover()', loadEditor(quote));
  assert.equal(localStorage.getItem('nabex:voiceover:active-job'), quote.job_id);
  offline = false;
  const mp4 = 'https://fixtures.invalid/result.mp4';
  job = { status: 'completed', video_url: mp4 };
  await vm.runInContext('initTextVoiceover()', loadEditor(null));

  assert.equal(postCount, 1);
  assert.deepEqual(ledger, [-2]);
  assert.deepEqual(displayedVideos, [mp4]);
  assert.equal(sessionStorage.getItem('nabex:voiceover:pending-submission'), null);
});
