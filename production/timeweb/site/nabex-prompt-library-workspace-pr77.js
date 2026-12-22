/* NABEX_PROMPT_LIBRARY_WORKSPACE_MODULE_V1
 * UI-only lazy chunk. Prompt data and helper dependencies are explicit.
 * No fetches, mutations, event listeners, or generation actions run on import.
 */
export function renderLibraryWorkspace(ctx) {
  const {
    state,
    promptSelectedGroup,
    shouldAutoOpenSinglePromptGroup,
    promptLibraryMediaUrl,
    escapeHtml,
  } = ctx;
  const selectedGroup = promptSelectedGroup();
  const selectedCategoryTitle = state.prompts.categories.find((c) => c.slug === state.prompts.selectedCategory)?.title || state.prompts.selectedCategory || '';
  const autoOpenSingleGroup = shouldAutoOpenSinglePromptGroup();

  const categories = state.prompts.categories.map((c) => `
    <button
      class="chip ${state.prompts.selectedCategory === c.slug ? 'active' : ''}"
      data-action="select-category"
      data-category="${escapeHtml(c.slug)}"
      style="padding:8px 12px; min-height:36px; font-size:13px; border-radius:999px;"
    >${escapeHtml(c.title || c.slug)}</button>
  `).join('');

  const groups = state.prompts.groups.map((g) => {
    const coverUrl = promptLibraryMediaUrl(g);
    const isActive = String(state.prompts.selectedGroupId) === String(g.id);
    return `
      <article
        class="prompt-group-card ${isActive ? 'active' : ''}"
        style="border:1px solid ${isActive ? 'rgba(255,177,66,0.38)' : 'rgba(255,255,255,0.08)'}; background:linear-gradient(180deg, rgba(255,255,255,0.05), rgba(255,255,255,0.025)); border-radius:24px; padding:14px; display:flex; flex-direction:column; gap:10px; box-shadow:${isActive ? '0 16px 40px rgba(255,177,66,0.12)' : 'none'};"
      >
        <button data-action="select-group" data-group-id="${escapeHtml(g.id)}" style="all:unset; cursor:pointer; display:block;">
          ${coverUrl ? `<div style="width:100%; aspect-ratio: 1.28 / 1; border-radius:18px; overflow:hidden; border:1px solid rgba(255,255,255,0.07); background:rgba(255,255,255,0.03);"><img src="${escapeHtml(coverUrl)}" alt="${escapeHtml(g.title)}" loading="lazy" decoding="async" style="width:100%; height:100%; object-fit:cover; display:block;"></div>` : `<div style="width:100%; aspect-ratio: 1.28 / 1; border-radius:18px; border:1px solid rgba(255,255,255,0.07); background:rgba(255,255,255,0.03); display:grid; place-items:center; color:rgba(255,255,255,0.42); font-size:12px;">Нет cover</div>`}
          <div style="margin-top:10px;">
            <div style="font-size:15px; font-weight:700; line-height:1.3;">${escapeHtml(g.title || 'Группа')}</div>
            <div style="margin-top:6px; color:rgba(255,255,255,0.64); font-size:12px;">${isActive ? 'Открыта подборка' : 'Нажми, чтобы открыть карточки'}</div>
          </div>
        </button>
      </article>
    `;
  }).join('');

  const items = state.prompts.items.map((item) => {
    const previewUrl = promptLibraryMediaUrl(item, promptLibraryMediaUrl(selectedGroup));
    const previewText = (item.prompt_text || '').trim();
    return `
      <article style="border:1px solid rgba(255,255,255,0.08); background:linear-gradient(180deg, rgba(255,255,255,0.045), rgba(255,255,255,0.02)); border-radius:22px; padding:12px; display:flex; flex-direction:column; gap:10px;">
        <button data-action="open-prompt-item" data-item-id="${escapeHtml(item.id)}" style="all:unset; cursor:pointer; display:block;">
          ${previewUrl ? `<div style="width:100%; aspect-ratio: 1 / 1; border-radius:18px; overflow:hidden; border:1px solid rgba(255,255,255,0.07); background:rgba(6,10,20,0.92); padding:8px;"><img src="${escapeHtml(previewUrl)}" alt="${escapeHtml(item.title || 'Prompt')}" loading="lazy" decoding="async" style="width:100%; height:100%; object-fit:contain; object-position:center top; display:block; border-radius:12px;"></div>` : ''}
          <div style="margin-top:${previewUrl ? '10px' : '0'};">
            <div style="font-size:15px; font-weight:700; line-height:1.3;">${escapeHtml(item.title || 'Prompt')}</div>
            <div style="margin-top:4px; color:rgba(255,255,255,0.62); font-size:12px;">${escapeHtml(item.model_hint || 'Без model hint')}</div>
            <div style="margin-top:8px; color:rgba(255,255,255,0.8); font-size:13px; line-height:1.5;">${escapeHtml(previewText.slice(0, 140))}${previewText.length > 140 ? '…' : ''}</div>
          </div>
        </button>
        <div style="display:flex; gap:8px; flex-wrap:wrap;">
          <button class="btn ghost small" data-action="open-prompt-item" data-item-id="${escapeHtml(item.id)}">Открыть</button>
          <button class="btn outline small" data-action="copy-prompt" data-prompt="${encodeURIComponent(item.prompt_text || '')}">Копировать</button>
        </div>
      </article>
    `;
  }).join('');

  return `
    <div class="workspace-grid single">
      <div class="workspace-main scroll">
        <section class="library-card" style="padding:18px 18px 16px;">
          <div class="field-head" style="align-items:flex-start; gap:12px;">
            <div>
              <h4 style="margin:0;">Категории</h4>
              <div class="help-text" style="margin-top:6px;">Доступ к промтам открыт только для авторизованных пользователей.</div>
            </div>
            <button class="btn ghost small" data-action="refresh-prompts">Обновить</button>
          </div>
          <div class="quick-chips" style="margin-top:14px; gap:8px;">${categories || '<span class="muted">Категории ещё не загружены.</span>'}</div>
        </section>

        ${state.prompts.selectedCategory ? `
          ${autoOpenSingleGroup ? '' : `
            <section class="library-card" style="margin-top:16px; padding:18px;">
              <div class="field-head" style="align-items:flex-start; gap:12px;">
                <div>
                  <h4 style="margin:0;">Подборки · ${escapeHtml(selectedCategoryTitle || 'Категория')}</h4>
                  <div class="help-text" style="margin-top:6px;">Нажми на подборку — ниже откроются карточки этой категории.</div>
                </div>
              </div>
              ${groups
                ? `<div style="margin-top:14px; display:grid; grid-template-columns:repeat(auto-fit, minmax(210px, 1fr)); gap:14px;">${groups}</div>`
                : `<div class="empty-state" style="margin-top:14px;">Нет групп в этой категории.</div>`}
            </section>
          `}
        ` : `
          <section class="library-card" style="margin-top:16px; padding:18px;">
            <div class="empty-state">Выбери категорию сверху — затем откроются её подборки.</div>
          </section>
        `}

        ${state.prompts.selectedGroupId ? `
          <section class="library-card" style="margin-top:16px; padding:18px;">
            <div class="field-head" style="align-items:flex-start; gap:12px;">
              <div>
                <h4 style="margin:0;">${autoOpenSingleGroup ? `Промты · ${escapeHtml(selectedCategoryTitle || 'Видео')}` : `Карточки · ${escapeHtml(selectedGroup?.title || 'Подборка')}`}</h4>
                <div class="help-text" style="margin-top:6px;">${autoOpenSingleGroup ? 'Промты открываются сразу без промежуточной кнопки группы.' : 'Карточки открываются отдельно, не на весь экран.'}</div>
              </div>
            </div>
            ${items
              ? `<div style="margin-top:14px; display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:14px; align-items:start;">${items}</div>`
              : `<div class="empty-state" style="margin-top:14px;">${autoOpenSingleGroup ? 'В этой категории пока нет карточек.' : 'В этой подборке пока нет карточек.'}</div>`}
          </section>
        ` : ''}

      </div>
    </div>
  `;
}
