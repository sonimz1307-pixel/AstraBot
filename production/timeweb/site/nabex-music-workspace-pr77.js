/* NABEX_MUSIC_WORKSPACE_MODULE_V1
 * UI-only lazy chunk. State and helper dependencies are explicit.
 * Existing music API, task queue, auth and billing actions remain in app.js.
 */
export function renderMusicWorkspace(ctx) {
  const {
    state,
    ensureMusicCompatibility,
    musicSelectedItem,
    musicCurrentTracks,
    musicExpectedTrackCount,
    escapeHtml,
    musicToolActionMeta,
    renderMusicWorkspaceStage,
    renderMusicAdvancedSettingsPanel,
    musicToolPromptMeta,
    musicToolStatusText,
  } = ctx;
  ensureMusicCompatibility({ preserveLyricsTab: false });
  const isSuno = state.music.ai === 'suno';
  const allowedTabs = isSuno
    ? ['idea', 'lyrics', 'songwriter', 'tools', 'results']
    : ['idea', 'results'];
  const fallbackTab = isSuno && state.music.mode === 'lyrics' ? 'lyrics' : 'idea';
  const activeTab = allowedTabs.includes(String(state.music.activeTab || ''))
    ? String(state.music.activeTab || '')
    : fallbackTab;
  if (state.music.activeTab !== activeTab) state.music.activeTab = activeTab;
  const editorAuxTabs = isSuno ? ['songwriter'] : [];

  const selected = musicSelectedItem();
  const selectedTracks = selected && Array.isArray(selected.tracks) ? selected.tracks : [];
  const historyItems = Array.isArray(state.musicHistory.items) ? state.musicHistory.items : [];
  const currentTracks = musicCurrentTracks();
  const expectedCount = musicExpectedTrackCount();
  const statusTone = state.music.status === 'completed' ? 'ok' : state.music.status === 'failed' ? 'warn' : 'muted';
  const toolStatusTone = state.music.toolTaskStatus === 'completed' ? 'ok' : state.music.toolTaskStatus === 'failed' ? 'warn' : 'muted';
  const songwriterSeedText = 'Давай быстро соберём вводные: 1) жанр/стиль 2) настроение 3) язык 4) о чём песня 5) нужен ли припев с хук-фразой.';
  const songwriterMessages = Array.isArray(state.music.songwriter.messages)
    ? state.music.songwriter.messages.filter((msg) => String(msg?.content || '').trim() !== songwriterSeedText)
    : [];
  const songThread = songwriterMessages.length ? songwriterMessages.map((msg) => `
    <div class="music-chat-bubble ${msg.role === 'user' ? 'user' : 'assistant'}">
      <div>${escapeHtml(msg.content || '')}</div>
    </div>
  `).join('') : '';

  const currentModeLabel = activeTab === 'tools'
    ? 'Инструменты Suno'
    : (isSuno && state.music.mode === 'lyrics' ? 'Текст песни' : 'Описание трека');
  const workzoneMeta = activeTab === 'tools'
    ? `${isSuno ? 'Suno' : 'Udio'} · ${currentModeLabel} · ${musicToolActionMeta().title}`
    : `${isSuno ? 'Suno' : 'Udio'} · ${currentModeLabel} · ${isSuno ? '2 трека' : '1 трек'}`;
  const editorTitle = activeTab === 'songwriter'
    ? 'Генератор текста песни'
    : activeTab === 'tools'
      ? 'Инструменты Suno'
      : 'Создание песни';
  const vocalLabel = state.music.instrumental
    ? 'Инструментал'
    : state.music.vocalGender === 'f'
      ? 'Женский вокал'
      : state.music.vocalGender === 'm'
        ? 'Мужской вокал'
        : 'Вокал авто';
  const advancedSummaryParts = [
    `Модель: ${state.music.model || 'V4_5'}`,
    vocalLabel,
  ];
  if (state.music.personaId) advancedSummaryParts.push('persona подключена');
  const advancedSummary = advancedSummaryParts.join(' · ');
  const showCenteredAdvanced = isSuno && ['idea', 'lyrics'].includes(activeTab);

  return `
    <div class="workspace-grid single music-workspace-grid">
      <div class="workspace-main scroll music-workspace-main">
        <div class="music-clean-shell music-layout-shell">
          <div class="music-panel music-workzone-card music-workzone-card--clean">
            ${renderMusicWorkspaceStage({
              isSuno,
              currentModeLabel,
              currentTracks,
              expectedCount,
              selected,
              toolMode: activeTab === 'tools' && isSuno,
            })}
          </div>

          <div class="music-panel music-editor-card music-editor-card--stage">


            ${activeTab === 'idea' ? `
              <div class="music-editor-shell ${showCenteredAdvanced ? 'music-editor-shell--with-advanced' : ''}">
                <div class="field-head">
                  <div>
                    <h4>${isSuno ? 'Описание трека' : 'Описание трека для Udio'}</h4>
                    <div class="help-text">${isSuno ? 'Опиши звучание, вокал, динамику и общий вайб будущего трека.' : 'Это главный текст запуска для Udio. Чем точнее описание, тем лучше результат.'}</div>
                  </div>
                  <div class="actions compact-gap music-helper-actions">
                    <button class="btn ghost small" data-action="music-fill-template">Шаблон</button>
                  </div>
                </div>
                <textarea id="music_ideaText" rows="15" placeholder="Например: современный вдохновляющий трек для рекламы школы танцев, яркий коммерческий припев, уверенный рост энергии, премиальный urban vibe, чистый современный вокал">${escapeHtml(state.music.ideaText)}</textarea>
              </div>
            ` : ''}

            ${activeTab === 'lyrics' && isSuno ? `
              <div class="music-editor-shell ${showCenteredAdvanced ? 'music-editor-shell--with-advanced' : ''}">
                <div class="field-head">
                  <div>
                    <h4>Готовый текст песни</h4>
                    <div class="help-text">Suno запустит генерацию по этому тексту. Удобно держать структуру в формате [Verse], [Chorus], [Bridge].</div>
                  </div>
                </div>
                <div class="actions compact-gap" style="margin:0 0 12px; flex-wrap:wrap;">
                  <button class="btn ghost small active" data-action="music-open-editor">Редактор</button>
                  <button class="btn ghost small" data-action="music-open-songwriter">Генератор текста</button>
                </div>
                <textarea id="music_lyricsText" rows="18" placeholder="[Verse]
...

[Chorus]
...

[Bridge]
...">${escapeHtml(state.music.lyricsText)}</textarea>
              </div>
            ` : ''}

            ${showCenteredAdvanced ? renderMusicAdvancedSettingsPanel({ advancedSummary, centered: true }) : ''}

            ${activeTab === 'songwriter' ? `
              <div class="music-editor-shell">
                <div class="field-head">
                  <div>
                    <h4>Генератор текста песни</h4>
                    <div class="help-text">Собери куплеты, припев, правки и несколько вариантов текста прямо внутри Music Studio.</div>
                  </div>
                </div>
                <div class="actions compact-gap" style="margin:0 0 12px; flex-wrap:wrap;">
                  <button class="btn ghost small" data-action="music-open-editor">Редактор</button>
                  <button class="btn ghost small active" data-action="music-open-songwriter">Генератор текста</button>
                </div>
                <div class="music-chat-thread">${songThread}</div>
                <div class="music-chat-composer">
                  <textarea id="music_songwriterInput" rows="3" placeholder="Напиши задачу, например: сделай цепкий русский припев для рекламы школы танцев, 2 куплета и припев">${escapeHtml(state.music.songwriter.input || '')}</textarea>
                  <div class="actions compact-gap" style="flex-wrap:wrap;">
                    <button class="btn primary ${state.music.songwriter.loading ? 'loading' : ''}" data-action="songwriter-send" ${state.music.songwriter.loading ? 'disabled' : ''}>${state.music.songwriter.loading ? 'Генерация...' : 'Сгенерировать текст'}</button>
                  </div>
                </div>
              </div>
            ` : ''}

            ${activeTab === 'tools' && isSuno ? `
              <div class="music-panel music-tools-panel music-tools-panel--embedded">
                <div class="field-head">
                  <div>
                    <h4>Инструменты для готового аудио</h4>
                    <div class="help-text">Выбери действие, затем заполни только нужные поля ниже. Лишние технические поля убраны.</div>
                  </div>
                  <span class="badge ${toolStatusTone}">${escapeHtml(state.music.toolTaskStatus || 'idle')}</span>
                </div>

                <div class="music-tool-action-grid">
                  <button class="music-tool-card ${state.music.toolAction === 'upload-cover' ? 'active' : ''}" data-action="music-set-tool-action" data-value="upload-cover">
                    <strong>Кавер по файлу</strong>
                    <small>Загрузи аудио и введи текст или описание для новой версии</small>
                  </button>
                  <button class="music-tool-card ${state.music.toolAction === 'upload-extend' ? 'active' : ''}" data-action="music-set-tool-action" data-value="upload-extend">
                    <strong>Продлить из файла</strong>
                    <small>Загрузи аудио и укажи, с какой секунды продолжать</small>
                  </button>
                  <button class="music-tool-card ${state.music.toolAction === 'add-vocals' ? 'active' : ''}" data-action="music-set-tool-action" data-value="add-vocals">
                    <strong>Добавить вокал</strong>
                    <small>Загрузи инструментал и впиши слова или описание нужного вокала</small>
                  </button>
                </div>


                <input id="music_sourceAudio" type="file" accept="audio/*,.mp3,.wav,.m4a,.aac,.flac" style="display:none">
                <div class="music-tool-step-card">
                  <div class="music-tool-step-index">1</div>
                  <div class="music-tool-step-body">
                    <strong>Загрузи аудиофайл</strong>
                    <small>Подходит MP3, WAV, M4A, AAC и FLAC.</small>
                    <div class="music-upload-box music-upload-box--tool">
                      <div>
                        <strong>Файл для загрузки</strong>
                        <small>${escapeHtml(state.music.uploadFileName || 'Файл ещё не выбран')}</small>
                      </div>
                      <button class="btn ghost" data-action="music-pick-source-audio">Выбрать аудио</button>
                    </div>
                  </div>
                </div>

                ${['upload-cover', 'add-vocals'].includes(state.music.toolAction) ? `
                  <div class="music-tool-step-card">
                    <div class="music-tool-step-index">2</div>
                    <div class="music-tool-step-body">
                      <strong>${escapeHtml(musicToolPromptMeta().label)}</strong>
                      <small>${escapeHtml(musicToolPromptMeta().hint)}</small>
                      <textarea id="music_toolPrompt" rows="8" placeholder="${escapeHtml(musicToolPromptMeta().placeholder)}">${escapeHtml(state.music.toolPrompt || '')}</textarea>
                    </div>
                  </div>
                ` : ''}

                ${state.music.toolAction === 'upload-extend' ? `
                  <div class="music-tool-step-card">
                    <div class="music-tool-step-index">2</div>
                    <div class="music-tool-step-body">
                      <strong>Укажи точку продолжения</strong>
                      <small>С какой секунды начать продолжение загруженного файла.</small>
                      <div class="music-form-grid music-tool-form-grid">
                        <label>Продолжить с секунды
                          <input id="music_continueAt" type="number" min="0" step="0.1" value="${Number(state.music.continueAt ?? 60)}">
                        </label>
                      </div>
                    </div>
                  </div>
                ` : ''}

                <div class="music-live-status music-live-status--tool">
                  <strong>${escapeHtml(musicToolStatusText())}</strong>
                  <small>${state.music.toolTaskId ? `ID задачи ${escapeHtml(state.music.toolTaskId)} · результат появится в верхней рабочей зоне.` : 'После запуска статус обновится здесь, а результат появится в верхней рабочей зоне.'}</small>
                </div>

                <div class="actions compact-gap music-tool-actions-row">
                  <button class="btn ghost" data-action="music-refresh-tool-status" ${!state.music.toolTaskId ? 'disabled' : ''}>Обновить статус</button>
                </div>

                ${state.music.personaResult ? `<div class="music-mini-card"><strong>Последняя persona</strong><small>${escapeHtml(state.music.personaResult.name || '')} · ${escapeHtml(state.music.personaResult.personaId || '')}</small></div>` : ''}
              </div>
            ` : ''}
          </div>

        </div>
      </div>
    </div>
  `;
}
