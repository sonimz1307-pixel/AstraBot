/* NABEX_VOICE_WORKSPACE_MODULE_V1
 * UI-only lazy chunk. State and helper dependencies are explicit.
 * No API calls, event listeners, billing, or generation actions run on import.
 */
export function renderVoiceWorkspace(ctx) {
  const {
    state,
    selectedVoiceData,
    voiceHistorySelectedItem,
    voiceHistoryAudioUrl,
    voiceHistoryDownloadUrl,
    escapeHtml,
    voiceEstimatedDurationText,
    voiceModelLabel,
    formatDate,
    voiceDownloadFilename,
  } = ctx;
  const selectedVoice = selectedVoiceData();
  const historyItem = voiceHistorySelectedItem();
  const activeAudioUrl = state.voice.audioUrl || voiceHistoryAudioUrl(historyItem);
  const activeDownloadUrl = state.voice.downloadUrl || state.voice.audioUrl || voiceHistoryDownloadUrl(historyItem);
  const voiceName = selectedVoice?.name || historyItem?.voice_name || 'Голос не выбран';
  const textLength = String(state.voice.text || '').length;
  const hasAudio = !!activeAudioUrl;

  return `
    <div class="workspace-grid single voice-workspace-grid">
      <div class="workspace-main scroll voice-workspace-main">
        <div class="voice-editor-card">
          <div class="voice-editor-head">
            <div>
              <h3>Текст для озвучки</h3>
              <p>Главная рабочая зона Voice Studio: пишешь текст, запускаешь генерацию и сразу получаешь готовый звук ниже.</p>
            </div>
            <div class="voice-toolbar-meta">
              <span class="badge muted">${textLength} симв.</span>
              <span class="badge muted">${escapeHtml(voiceEstimatedDurationText())}</span>
              <span class="badge ${selectedVoice || historyItem ? 'ok' : 'warn'}">${escapeHtml(voiceName)}</span>
            </div>
          </div>

          <textarea id="voice_text" class="voice-textarea" placeholder="Вставь текст для озвучки. Например: приветствие, дикторский текст для рекламы, voice-over для видео, CTA, сценарий ролика...">${escapeHtml(state.voice.text || '')}</textarea>

          <div class="voice-toolbar">
            <div class="help-text">Выбранный голос: <strong>${escapeHtml(voiceName)}</strong> · ${escapeHtml(voiceModelLabel(state.voice.modelId))}</div>
            <div class="actions compact-gap" style="flex-wrap:wrap;">
              <button class="btn outline" data-action="clear-voice-stage">Очистить результат</button>
            </div>
          </div>
        </div>

        <div class="voice-result-card">
          <div class="field-head" style="margin-bottom:14px; align-items:flex-start; gap:12px;">
            <div>
              <h4 style="margin:0 0 6px;">Результат</h4>
              <div class="help-text">Здесь появляется готовый audio-файл с прослушиванием и скачиванием.</div>
            </div>
            ${state.voice.lastGeneratedAt ? `<span class="badge muted">${escapeHtml(formatDate(state.voice.lastGeneratedAt))}</span>` : ''}
          </div>

          ${hasAudio ? `
            <div class="voice-result-shell">
              <audio class="voice-audio-player" controls src="${escapeHtml(activeAudioUrl)}"></audio>
              <div class="actions compact-gap" style="flex-wrap:wrap;">
                <a class="btn primary" href="${escapeHtml(activeDownloadUrl || activeAudioUrl)}" download="${escapeHtml(voiceDownloadFilename())}">Скачать звук</a>
              </div>
              ${historyItem ? `<div class="help-text">Открыта сохранённая озвучка из истории Voice Studio.</div>` : ''}
            </div>
          ` : `
            <div class="voice-result-empty">
              <strong>${state.voice.isGenerating ? 'Генерирую аудио...' : 'Пока результата нет'}</strong>
              <div>${state.voice.isGenerating ? 'Как только ElevenLabs вернёт файл, здесь появится плеер и кнопка скачивания.' : 'Напиши текст, выбери голос справа и запусти генерацию.'}</div>
            </div>
          `}

          ${state.voice.errorText ? `<div class="planner-card" style="margin-top:16px;"><h4>Ошибка</h4><div class="help-text">${escapeHtml(state.voice.errorText)}</div></div>` : ''}
        </div>
      </div>
    </div>
  `;
}
