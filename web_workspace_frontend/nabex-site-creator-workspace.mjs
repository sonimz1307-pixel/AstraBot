/* NABEX_SITE_CREATOR_WORKSPACE_MODULE_V1
 * UI-only lazy chunk. All mutable state and helper dependencies are explicit.
 * No API calls, task starts, billing operations, or listeners run on import.
 */
export function renderHistoryWorkspace(ctx) {
  const {
    state,
    siteBuilderHiddenSet,
    siteBuilderProjectHideKey,
    siteBuilderSelectedProject,
    siteBuilderVersionHideKey,
    siteBuilderJobHideKey,
    escapeHtml,
    siteBuilderStatusTone,
    siteBuilderStatusLabel,
    formatDate,
    renderInlineUploadField,
    SITE_BUILDER_BRIEF_SAMPLE_URL,
  } = ctx;
  const hiddenProjects = siteBuilderHiddenSet('hiddenProjects');
  const hiddenVersions = siteBuilderHiddenSet('hiddenVersions');
  const hiddenJobs = siteBuilderHiddenSet('hiddenJobs');
  const projects = (Array.isArray(state.siteBuilder.projects) ? state.siteBuilder.projects : []).filter((item) => !hiddenProjects.has(siteBuilderProjectHideKey(item)));
  const selected = projects.find((item) => String(item.id || '') === String(state.siteBuilder.selectedProjectId || '')) || (siteBuilderSelectedProject() && !hiddenProjects.has(siteBuilderProjectHideKey(siteBuilderSelectedProject())) ? siteBuilderSelectedProject() : null);
  const selectedProjectId = String(selected?.id || state.siteBuilder.selectedProjectId || '').trim();
  const versions = (Array.isArray(state.siteBuilder.versions) ? state.siteBuilder.versions : []).filter((item) => !hiddenVersions.has(siteBuilderVersionHideKey(selectedProjectId, item)));
  const jobs = (Array.isArray(state.siteBuilder.jobs) ? state.siteBuilder.jobs : []).filter((item) => !hiddenJobs.has(siteBuilderJobHideKey(selectedProjectId, item)));
  const canBuild = !!selected && Number(selected.current_version || 0) <= 0 && !['queued', 'payment_pending', 'generating'].includes(String(selected.status || ''));
  const revisionPrice = selected && !selected.free_revision_used ? 0 : Number(state.siteBuilder.prices?.revision || 10);
  const buildPrice = Number(state.siteBuilder.prices?.create || 30);

  if (!state.authToken || !state.me) {
    return `
      <div class="workspace-grid single">
        <div class="workspace-main scroll">
          <div class="profile-card">
            <h4>Site Creator</h4>
            <small>Чтобы создавать сайты, нужен вход через Telegram. После входа здесь появятся проекты, версии и запуск сборки через воркер.</small>
            <div class="actions compact-gap" style="margin-top:14px; flex-wrap:wrap;">
              <button class="btn primary" data-action="switch-studio" data-studio="profile">Перейти ко входу</button>
              <button class="btn ghost" data-action="show-showcase">Назад к витрине</button>
            </div>
          </div>
        </div>
      </div>
    `;
  }

  return `
    <div class="workspace-grid site-creator-grid">
      <div class="workspace-main scroll">
        <div class="profile-card site-builder-card site-builder-hero-card">
          <div class="field-head" style="align-items:flex-start; flex-wrap:wrap; gap:12px;">
            <div>
              <h4>Новый проект сайта</h4>
              <small>Собирается лендинг в ZIP: index.html, styles.css, script.js и README.txt.</small>
            </div>
            <span class="badge muted">${buildPrice} ток.</span>
          </div>
          <div class="field-grid two" style="margin-top:12px;">
            <div class="input-group">
              <label class="label">Название проекта</label>
              <input id="site_project_title" type="text" placeholder="Например: NeiroAstra Dance School" value="${escapeHtml(state.siteBuilder.create.title || '')}">
            </div>
            <div class="input-group">
              <label class="label">Баланс</label>
              <input type="text" value="${escapeHtml(state.balance == null ? '—' : `${state.balance} ток.`)}" disabled>
            </div>
          </div>
          <div class="input-group" style="margin-top:12px;">
            <div class="field-head site-brief-head">
              <label class="label" for="site_project_brief">Бриф сайта</label>
              <a
                class="btn outline small site-brief-sample-btn"
                href="${escapeHtml(SITE_BUILDER_BRIEF_SAMPLE_URL)}"
                download="brief.txt"
              >Скачать образец брифа</a>
            </div>
            <textarea id="site_project_brief" placeholder="Кто вы, что продаёте, для кого сайт, какие блоки нужны, какой стиль, какие офферы и контакты должны быть на странице.">${escapeHtml(state.siteBuilder.create.briefRaw || '')}</textarea>
          </div>
          <div class="input-group" style="margin-top:12px;">
            <label class="label">Готовые тексты и доп. материалы</label>
            <textarea id="site_project_extraTexts" placeholder="Сюда можно вставить описание компании, преимущества, тарифы, FAQ, блоки услуг, адрес, телефон, CTA и любые обязательные формулировки.">${escapeHtml(state.siteBuilder.create.extraTextsRaw || '')}</textarea>
          </div>
          <div class="actions compact-gap" style="margin-top:14px; flex-wrap:wrap;">
            <button class="btn primary" data-action="site-create-project">Создать проект</button>
            <button class="btn ghost" data-action="site-clear-draft">Очистить поля</button>
            <button class="btn outline" data-action="refresh-site-projects">Обновить список</button>
          </div>
          ${state.siteBuilder.lastError ? `<div class="help-text" style="margin-top:12px;">${escapeHtml(state.siteBuilder.lastError)}</div>` : ''}
        </div>

        <div class="profile-card site-builder-card" style="margin-top:16px;">
          <div class="field-head" style="align-items:flex-start; flex-wrap:wrap; gap:12px;">
            <div>
              <h4>${escapeHtml(selected?.title || 'Выбери проект')}</h4>
              <small>${selected ? 'Запуск сборки, версия сайта и дальнейшие правки.' : 'После создания или выбора проекта справа здесь появятся действия.'}</small>
            </div>
            ${selected ? `<span class="badge ${siteBuilderStatusTone(selected.status)}">${escapeHtml(siteBuilderStatusLabel(selected.status))}</span>` : ''}
          </div>
          ${selected ? `
            <div class="tableish" style="margin-top:12px;">
              <div class="table-row"><span class="muted">Текущая версия</span><span>v${escapeHtml(Number(selected.current_version || 0))}</span><span class="badge muted">versions</span></div>
              <div class="table-row"><span class="muted">Бесплатная правка</span><span>${selected.free_revision_used ? 'уже использована' : 'доступна'}</span><span class="badge muted">revision</span></div>
              <div class="table-row"><span class="muted">Обновлён</span><span>${escapeHtml(formatDate(selected.updated_at || selected.created_at))}</span><span class="badge muted">sync</span></div>
            </div>
            <div class="actions compact-gap" style="margin-top:14px; flex-wrap:wrap;">
              <button class="btn primary" data-action="site-run-build" data-project-id="${escapeHtml(selected.id || '')}" ${canBuild ? '' : 'disabled'}>${canBuild ? `Создать сайт за ${buildPrice} ток.` : 'Сайт уже создаётся / создан'}</button>
              <button class="btn ghost" data-action="site-open-project" data-project-id="${escapeHtml(selected.id || '')}">Обновить проект</button>
            </div>
            <div class="input-group" style="margin-top:14px;">
              <label class="label">Пакет правок</label>
              <textarea id="site_revision_text" placeholder="Например: сделать первый экран светлее, усилить CTA, добавить блок с тарифами и FAQ, сократить текст о компании.">${escapeHtml(state.siteBuilder.revisionText || '')}</textarea>
            </div>
            ${renderInlineUploadField('Фото и скриншоты для правки', 'site_revision_files', 'Можно приложить примеры блоков, скриншоты сайта и фото, чтобы правка была точнее.', true, 'image/*')}
            <div class="actions compact-gap" style="margin-top:12px; flex-wrap:wrap;">
              <button class="btn secondary" data-action="site-run-revision" data-project-id="${escapeHtml(selected.id || '')}" ${Number(selected.current_version || 0) > 0 ? '' : 'disabled'}>${revisionPrice === 0 ? 'Запустить бесплатную правку' : `Запустить правку за ${revisionPrice} ток.`}</button>
            </div>
          ` : `<div class="empty-state" style="margin-top:14px;">Пока проект не выбран.</div>`}
        </div>
      </div>

      <div class="workspace-side scroll">
        <div class="result-card site-builder-card">
          <div class="field-head"><h4>Проекты сайтов</h4><span class="badge muted">${projects.length}</span></div>
          <small>${state.siteBuilder.loading ? 'Обновляю список...' : 'Выбери проект, чтобы открыть версии и статус.'}</small>
          <div class="mini-list" style="margin-top:14px;">
            ${projects.length ? projects.map((item) => `
              <div class="history-item compact ${String(selected?.id || '') === String(item.id || '') ? 'active' : ''}">
                <button class="history-delete-btn" data-action="dismiss-site-project" data-project-id="${escapeHtml(item.id || '')}" title="Убрать проект из списка" aria-label="Убрать проект из списка">×</button>
                <div class="history-item-row"><strong>${escapeHtml(item.title || 'Сайт')}</strong><span class="badge ${siteBuilderStatusTone(item.status)}">${escapeHtml(siteBuilderStatusLabel(item.status))}</span></div>
                <small>v${escapeHtml(Number(item.current_version || 0))} · ${escapeHtml(formatDate(item.updated_at || item.created_at))}</small>
                <div class="actions compact-gap" style="margin-top:10px; flex-wrap:wrap;">
                  <button class="btn outline small" data-action="site-open-project" data-project-id="${escapeHtml(item.id || '')}">Открыть</button>
                </div>
              </div>
            `).join('') : `<div class="empty-state">Пока нет проектов сайта.</div>`}
          </div>
        </div>

        <div class="result-card site-builder-card">
          <div class="field-head"><h4>Версии</h4><span class="badge muted">${versions.length}</span></div>
          <div class="mini-list" style="margin-top:14px;">
            ${versions.length ? versions.map((version) => `
              <div class="history-item compact">
                <button class="history-delete-btn" data-action="dismiss-site-version" data-project-id="${escapeHtml(selectedProjectId)}" data-version-number="${escapeHtml(String(version.id || version.version_number || version.created_at || ''))}" title="Убрать версию из списка" aria-label="Убрать версию из списка">×</button>
                <div class="history-item-row"><strong>v${escapeHtml(Number(version.version_number || 0))}</strong><span class="badge muted">${escapeHtml(String(version.source_type || 'build'))}</span></div>
                <small>${escapeHtml(formatDate(version.created_at))}</small>
                <div class="actions compact-gap" style="margin-top:10px; flex-wrap:wrap;">
                  <button class="btn outline small" data-action="site-download-version" data-project-id="${escapeHtml(selected?.id || '')}" data-version-number="${escapeHtml(Number(version.version_number || 0))}">Скачать ZIP</button>
                </div>
              </div>
            `).join('') : `<div class="empty-state">Версий ещё нет.</div>`}
          </div>
        </div>

        <div class="result-card site-builder-card">
          <div class="field-head"><h4>Очередь и статусы</h4><span class="badge muted">${jobs.length}</span></div>
          <div class="mini-list" style="margin-top:14px;">
            ${jobs.length ? jobs.map((job) => `
              <div class="history-item compact">
                <button class="history-delete-btn" data-action="dismiss-site-job" data-project-id="${escapeHtml(selectedProjectId)}" data-job-key="${escapeHtml(String(job.id || job.job_id || job.created_at || ''))}" data-job-type="${escapeHtml(String(job.job_type || 'job'))}" title="Убрать запуск из списка" aria-label="Убрать запуск из списка">×</button>
                <div class="history-item-row"><strong>${escapeHtml(String(job.job_type || 'job').toUpperCase())}</strong><span class="badge ${siteBuilderStatusTone(job.status)}">${escapeHtml(siteBuilderStatusLabel(job.status))}</span></div>
                <small>${escapeHtml(formatDate(job.updated_at || job.created_at))}</small>
                <small>${job.is_free_revision ? 'Бесплатная правка' : `${escapeHtml(Number(job.tokens_cost || 0))} ток.`}</small>
              </div>
            `).join('') : `<div class="empty-state">Запусков пока нет.</div>`}
          </div>
        </div>
      </div>
    </div>
  `;
}
