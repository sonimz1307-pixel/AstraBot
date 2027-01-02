/* Nabex Trend Marketplace. Prices and generation recipes resolve on the server. */
(() => {
  'use strict';
  const $ = (q, root = document) => root.querySelector(q);
  const app = $('#tw-app');
  const dialog = $('#tw-dialog');
  const API = '/api/trends';
  const CREATOR = '/api/creator';
  const telegramAuthPath = '/api/workspace/auth/telegram/webapp';
  const telegramSessionKey = 'nabex:workshopTelegramSession';
  const nativeTelegram = window.TelegramWebviewProxy?.postEvent
    || window.webkit?.messageHandlers?.performAction?.postMessage;
  const workshopSurface = nativeTelegram ? 'telegram' : 'web';
  let telegramSession = '';
  let exchangedTelegramLaunch = null;
  if (nativeTelegram) {
    try { telegramSession = sessionStorage.getItem(telegramSessionKey) || ''; } catch {}
  }
  let initialCatalog = window.nabexWorkshopCatalogStart;
  delete window.nabexWorkshopCatalogStart;
  if (telegramSession) window.NabexTrendMedia?.setPrivateAssetSession?.(() => telegramSession);

  function setTelegramSession(token) {
    telegramSession = token;
    if (token) window.NabexTrendMedia?.setPrivateAssetSession?.(() => telegramSession);
    try {
      if (token) sessionStorage.setItem(telegramSessionKey, token);
      else sessionStorage.removeItem(telegramSessionKey);
    } catch {}
  }
  const intentMemory = new Map();
  const buyerFilePreviews = new Map();
  const state = {user: null, config: {}, models: [], items: [], detail: null, editor: null, step: 0, quote: null, quoteRequest: 0, inputs: {}, busy: false, formTask: null, view: '', polls: new Set()};
  let catalogRequest = 0;
  const formTaskControls = new Map();
  const statuses = {draft:'Черновик',test_required:'Нужна тестовая генерация',test_running:'Тестовая генерация',ready_for_review:'Готов к модерации',moderation:'На модерации',published:'Опубликован',rejected:'Отклонён',hidden:'Скрыт',suspended:'Приостановлен',archived:'В архиве',deleted:'Удалён',queued:'В очереди',running:'Создаётся',processing:'Создаётся',completed:'Готово',success:'Готово',failed:'Ошибка',cancelled:'Отменено',refunded:'Возврат',reserved:'Запрос принят',submitting:'Отправляем на генерацию',needs_reconciliation:'Проверяем статус — повторная оплата не требуется',pending:'Ожидает',available:'Доступно',approved:'Одобрен',paid:'Выплачено'};
  const sorts = [['trending','В тренде'],['popular','Популярные'],['new','Новые'],['loved','Самые любимые'],['featured','Выбор Nabex']];
  const photoCollections = [['for-two','Для двоих'], ['portraits','Портреты'], ['winter','Зима']];
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const list = v => Array.isArray(v) ? v : (v?.items || []);
  const n = v => Number(v || 0).toLocaleString('ru-RU');
  const tokens = v => { const value=Number(v || 0), last=Math.abs(value)%10, pair=Math.abs(value)%100; return `${n(value)} ${Number.isInteger(value) && last===1 && pair!==11 ? 'токен' : Number.isInteger(value) && last>=2 && last<=4 && (pair<12 || pair>14) ? 'токена' : 'токенов'}`; };
  const rub = v => `${(Number(v || 0) / 100).toLocaleString('ru-RU', {minimumFractionDigits:2, maximumFractionDigits:2})} ₽`;
  const when = v => v ? new Date(v).toLocaleString('ru-RU') : '—';
  const uid = () => crypto.randomUUID();
  const attr = v => esc(v);
  const checked = v => v ? ' checked' : '';
  const selected = (a,b) => String(a) === String(b) ? ' selected' : '';
  function safeUrl(value) { try { const u = new URL(String(value || ''), location.origin); return ['http:','https:'].includes(u.protocol) && value ? u.href : ''; } catch { return ''; } }
  function toast(message, error = false) { const el = $('#tw-toast'); el.textContent = String(message); el.dataset.error = String(error); el.hidden = false; clearTimeout(toast.timer); toast.timer = setTimeout(() => { el.hidden = true; }, error ? 9000 : 5000); }
  function requireIdleForm() {
    if (state.formTask) throw new Error('Дождитесь завершения загрузки и сохранения файлов.');
  }
  function syncFormTask() {
    const progress=$('#tw-form-progress');if(progress){progress.hidden=!state.formTask;progress.textContent=state.formTask || '';}

    if (state.formTask) {
      app.setAttribute('aria-busy','true');
      for (const control of app.querySelectorAll('button, input, select, textarea')) {
        const progress = control.dataset.action === 'editor-next' || control.id === 'tw-generate';
        if (!formTaskControls.has(control)) formTaskControls.set(control,{disabled:control.disabled,text:progress ? control.textContent : null});
        control.disabled = true;
        if (progress) control.textContent = state.formTask;
      }
    } else {
      for (const [control,previous] of formTaskControls) {
        if (!control.isConnected) continue;
        control.disabled = previous.disabled || control.dataset.locked === 'true';
        if (previous.text !== null) control.textContent = previous.text;
      }
      formTaskControls.clear();
      app.setAttribute('aria-busy','false');
    }
    syncBuyerControls();
  }
  async function withFormTask(label, operation) {
    requireIdleForm();
    if (state.busy) throw new Error('Дождитесь завершения текущего запроса.');
    // Set before the first await: upload, draft binding and step changes share
    // one lock, including controls recreated by an asynchronous render.
    state.formTask = label;
    syncFormTask();
    try { return await operation(); }
    finally { state.formTask = null; syncFormTask(); }
  }
  async function api(path, body, method, signal, initialRead) {
    const options = {method: method || (body === undefined ? 'GET' : 'POST'), credentials:'include', cache:'no-store', headers:{Accept:'application/json'}, signal};
    if (path.startsWith(`${API}?`)) options.headers['X-Nabex-Workshop-Surface'] = workshopSurface;
    const session = path.startsWith('/api/') && path !== telegramAuthPath ? telegramSession : '';
    if (session) options.headers.Authorization = 'Bearer ' + session;
    if (body !== undefined) { options.body = body instanceof FormData ? body : JSON.stringify(body); if (!(body instanceof FormData)) options.headers['Content-Type'] = 'application/json'; }
    const response = initialRead ? await initialRead.response : await fetch(path, options);
    if (!response) throw new TypeError('Не удалось загрузить каталог.');
    const data = await response.json().catch(() => {
      if (signal && response.ok) throw new TypeError('Сервер не вернул данные Мастерской.');
      return {};
    });
    if (!response.ok) {
      if (response.status === 401 && session && session === telegramSession) setTelegramSession('');
      const detail = data.detail || data.message || data.error;
      const message = typeof detail === 'string' ? detail : detail?.message || (Array.isArray(detail) ? 'Проверьте заполнение полей.' : `Не удалось выполнить действие (${response.status}).`);
      const error = new Error(message);
      error.status = response.status;
      error.data = data;
      error.telegramAccountConflict = path === telegramAuthPath && response.status === 409;
      throw error;
    }
    return data;
  }
  function isTemporaryReadFailure(error) {
    return error instanceof TypeError || ['AbortError', 'TimeoutError'].includes(error.name)
      || [502, 503, 504].includes(error.status);
  }
  function isLegalConsentRequired(error) {
    return error.status === 428 && error.data?.detail?.code === 'LEGAL_CONSENT_REQUIRED';
  }
  async function timedApi(path, body, method, timeoutMs, initialRead) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      return await api(path, body, method, controller.signal, initialRead);
    } catch (error) {
      if (controller.signal.aborted) throw new DOMException('Сервер не ответил вовремя.', 'TimeoutError');
      throw error;
    } finally {
      clearTimeout(timer);
      initialRead?.finish();
    }
  }
  async function publicRead(path, timeoutMs = 12000, attempts = 2, initialRead) {
    for (let attempt = 1; ; attempt++) {
      try {
        return await timedApi(path, undefined, 'GET', timeoutMs, attempt === 1 ? initialRead : undefined);
      } catch (error) {
        if (attempt >= attempts || !isTemporaryReadFailure(error)) throw error;
        if (attempt === 2) await new Promise(resolve => setTimeout(resolve, 350));
      }
    }
  }
  function errorPanel(error, retry = false, retryAction = 'retry-public-page') {
    const title = error.status === 401 ? 'Войдите в Nabex' : error.status === 404 || error.status === 410 ? 'Этот тренд недоступен' : 'Не удалось загрузить';
    const message = error.name === 'AbortError' ? 'Загрузка прервалась. Попробуйте ещё раз.' : error.message;
    const primaryAction = retry
      ? `<button type="button" class="tw-button" data-action="${retryAction}">Повторить</button>`
      : `<a class="tw-button" href="/index.html${error.status === 401 ? '?auth=login' : ''}#workspace">${error.status === 401 ? 'Войти' : 'Открыть Nabex'}</a>`;
    app.innerHTML = `<div class="tw-empty"><h2>${title}</h2><p>${esc(message)}</p><div class="tw-actions">${primaryAction}<a class="tw-button tw-quiet" href="/trends">В каталог</a></div></div>`;
  }
  function needAuth() {
    if (state.user) return true;
    if (telegramAccountConflict) showDialog(accountErrorContent());
    else showDialog('<h2>Войдите, чтобы продолжить</h2><p class="tw-muted">Используйте свой аккаунт Nabex. После входа вернитесь к этому тренду.</p><div class="tw-spacer"></div><a class="tw-button" href="/index.html?auth=login#workspace">Войти в Nabex</a>');
    return false;
  }
  function showDialog(html) { $('#tw-dialog-content').innerHTML = html; if (!dialog.open) dialog.showModal(); }
  function markNav(name) { document.querySelectorAll('[data-nav]').forEach(a => { if (a.dataset.nav === name) a.setAttribute('aria-current','page'); else a.removeAttribute('aria-current'); }); }
  function pendingTelegramHash() {
    return nativeTelegram && new URLSearchParams(location.hash.slice(1)).has('tgWebAppData') ? location.hash : '';
  }
  function badge(value) { return `<span class="tw-badge tw-status-${attr(value)}">${esc(statuses[value] || value || 'Черновик')}</span>`; }
  function creatorName(item) { const c = item.creator || {}; return c.display_name || (c.username ? `@${c.username}` : '') || item.creator_name || 'Автор Nabex'; }
  function creatorId(item) { return item.creator?.id || item.creator?.user_id || item.creator_id; }
  function trendUrl(item) { return `/trend/${encodeURIComponent(item.slug || item.id)}`; }
  const publicPreviews = {
    'trend-170b9b299659488699fc743547c4fbaf': {
      'f5396fd5-b7a4-5e54-836f-dd060d59406d': 'panda-high-five.mp4',
      '71b07af0-09f4-41e0-a0a5-9eef11ddeb39': 'panda-cover.webp',
    },
    'trend-99d8fd4bc5224507bec4a15cbcc9fe97': {
      'adb3c1de-6b87-595c-9d48-99cca9724375': 'osoat.mp4',
      'f657c129-d97b-47af-8a81-3bd3575d4173': 'osoat-cover.png',
    },
  };
  function publicPreviewUrl(item, value) {
    const url = safeUrl(value);
    const assets = Object.hasOwn(publicPreviews, item.slug) ? publicPreviews[item.slug] : null;
    if (!url || !assets || (item.type || item.trend_type) !== 'video') return url;
    const source = new URL(url);
    if (source.origin !== location.origin) return url;
    const id = source.pathname.match(/^\/api\/trends\/media\/([a-f0-9-]+)$/)?.[1];
    const filename = id && assets[id];
    return filename ? new URL('/studio-previews-h264-v1/' + filename, location.origin).href : url;
  }
  function previewUrl(item) {
    return publicPreviewUrl(item, item.preview_url || item.preview_asset_url);
  }
  function media(item, detail = false) {
    const type = item.type || item.trend_type;
    const cover = publicPreviewUrl(item, item.cover_url);
    let src = type === 'video' && !detail ? cover : previewUrl(item);
    if (!src) return '<div class="tw-media-empty">Результат появится после тестовой генерации</div>';
    const renderer = window.NabexTrendMedia;
    if (typeof renderer?.image !== 'function') return `<img src="${attr(src)}" alt="${attr(item.title || '')}">`;
    if (!detail) {
      const url = new URL(src);
      if (url.origin === location.origin && /^\/api\/trends\/media\/[^/]+$/.test(url.pathname)) {
        url.searchParams.set('workshop_surface', workshopSurface);
        src = url.href;
      }
    }
    return renderer.image(src, {alt:item.title || 'Результат генерации', variant:detail ? 'preview' : 'thumb', lazy:!detail});
  }
  function viewBadge(item) {
    if (item.views_count == null) return '';
    const count = n(item.views_count);
    return `<span class="tw-views" role="img" title="Просмотры" aria-label="Просмотры: ${count}" style="display:inline-flex;align-items:center;gap:4px;white-space:nowrap;vertical-align:middle;font-variant-numeric:tabular-nums"><svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M2 12Q12 -3 22 12Q12 27 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>${count}</span>`;
  }
  function catalogMedia(item) {
    const src=previewUrl(item);
    if (item.type!=='video' || !src) return `<a class="tw-card-media" href="${trendUrl(item)}">${media(item)}<span class="tw-badge">${item.type==='video' ? 'Видео' : 'Фото'}</span></a>`;
    return publishedVideo(item,src);
  }
  function publishedVideo(item,src,{detail=false}={}) {
    return `<div class="tw-card-media tw-catalog-preview" data-catalog-src="${attr(src)}" data-catalog-title="${attr(item.title || 'Видеотренд')}"${detail ? ' data-detail-preview' : ''}>
      <span class="tw-catalog-poster">${media(item)}</span>
      <button type="button" class="tw-catalog-play" data-catalog-play aria-label="Смотреть видео: ${attr(item.title || 'Видеотренд')}"><span class="tw-catalog-play-icon" aria-hidden="true">${editorIcon('play')}</span></button>
      ${detail ? '' : '<span class="tw-badge">Видео</span>'}
      <p class="tw-catalog-video-status" role="status" hidden></p>
      <button type="button" class="tw-catalog-retry" data-catalog-play hidden>Повторить загрузку</button>
    </div>`;
  }
  let accountReady;
  let accountCheckFailed = false;
  let accountCheckMessage = '';
  let telegramAccountConflict = false;
  let switchingTelegramAccount = false;
  function accountErrorContent() {
    if (telegramAccountConflict) {
      return '<h2>В Nabex открыт другой аккаунт</h2><p>Чтобы продолжить, выйдите из текущего аккаунта Nabex и войдите под аккаунтом, из которого открыли Мастерскую в Telegram.</p><button type="button" class="tw-button" data-action="switch-telegram-account">Выйти и войти через Telegram</button>';
    }
    return `<h2>Не удалось проверить вход</h2><p>${esc(accountCheckMessage || 'Попробуйте проверить сессию ещё раз.')}</p><button type="button" class="tw-button" data-action="retry-account">Повторить проверку входа</button>`;
  }
  function authorAccountError() {
    markNav('studio');
    app.innerHTML = `<div class="tw-empty">${accountErrorContent()} <a class="tw-button tw-quiet" href="/trends">В каталог</a></div>`;
  }
  function canChangeLike() {
    if (accountCheckFailed) {
      showDialog(accountErrorContent());
      return false;
    }
    return needAuth();
  }
  function paintLike(b,t) {
    b.setAttribute('aria-pressed',String(!!t.liked));
    b.style.color=t.liked?'#ff754d':'inherit';
    b.title=t.liked?'Снять лайк':'Поставить лайк';
    b.textContent=(t.liked?'♥ ':'♡ ')+n(t.likes_count);
  }
  function likeKey(id) {
    const owner=state.user?.id || state.user?.workspace_user_id || state.user?.telegram_user_id;
    return owner && 'nabex:heart:'+owner+':'+id;
  }
  function rememberLike(t) {
    try {
      const key=likeKey(t.id);
      if(key) t.liked ? sessionStorage.setItem(key,'1') : sessionStorage.removeItem(key);
    } catch {}
  }
  async function saveLike(trend, remove) {
    const path = API + '/' + encodeURIComponent(trend.id) + '/like';
    let result;
    try {
      result = await api(path, remove ? undefined : {}, remove ? 'DELETE' : 'POST');
    } catch (error) {
      if (!isLegalConsentRequired(error)) throw error;
      showDialog(legalConsentForm('Чтобы менять лайки, подтвердите условия для текущего аккаунта.'));
      return false;
    }
    if (result.liked !== !remove || !Number.isSafeInteger(result.likes_count) || result.likes_count < 0) {
      throw new Error('Сервер не подтвердил изменение лайка. Обновите страницу и проверьте состояние.');
    }
    Object.assign(trend, {liked: result.liked, likes_count: result.likes_count});
    rememberLike(trend);
    return true;
  }
  async function detailLike(button) {
    await accountReady;
    if (!button.isConnected || !canChangeLike()) return;
    const trend = state.detail;
    if (await saveLike(trend, trend.liked) && button.isConnected) paintLike(button, trend);
  }
  async function loadLikes() {
    const items=state.items;
    await accountReady;
    if(!state.user||items!==state.items)return;
    for(const b of app.querySelectorAll('[data-action="card-like"]')){
      if(!b.isConnected)return;
      const t=items.find(x=>x.id===b.dataset.id);
      if(!t||b.disabled)continue;
      if(!Number(t.likes_count)){rememberLike({...t,liked:false});continue;}
      let cached=false;
      try {
        const key=likeKey(t.id);
        cached=!!key && sessionStorage.getItem(key)==='1';
        if(cached)paintLike(b,{...t,liked:true});
      } catch {}
      b.disabled=true;
      try{
        const data=await readDetail(t.slug||t.id), row=data.trend||data;
        if(row.id===t.id&&b.isConnected){rememberLike(row);paintLike(b,row);}
      }catch{if(!cached){b.removeAttribute('aria-pressed');b.title='Уточнить состояние лайка';}}
      finally{b.disabled=false;}
    }
  }
  async function cardLike(b,id) {
    await accountReady;
    if(!canChangeLike())return;
    const t=state.items.find(x=>x.id===id);
    if(!t||!b.isConnected)return;
    const pressed=b.getAttribute('aria-pressed');
    if(pressed===null){
      const data=await readDetail(t.slug||id), row=data.trend||data;
      if(row.id!==id||!b.isConnected)return;
      rememberLike(row);paintLike(b,row);return;
    }
    if (!await saveLike(t, pressed==='true') || !b.isConnected) return;
    paintLike(b,t);
    if(state.view==='liked' && b.isConnected && t.liked===false){
      state.items=state.items.filter(item=>item.id!==id);
      b.closest('.tw-card').remove();
      if(!state.items.length)$('#tw-liked-grid').outerHTML=likedEmpty();
    }
  }
  function likedEmpty(){
    return '<div class="tw-empty" role="status"><h2>Здесь пока пусто</h2><p>Нажмите на сердечко в каталоге, чтобы сохранить тренд.</p><a class="tw-button" href="/trends">В каталог</a></div>';
  }
  async function likedPage(){
    state.view='liked';
    markNav('liked');
    const heading='<div class="tw-heading"><h1>Понравившиеся</h1></div>';
    app.innerHTML=heading+'<p role="status">Загружаем ваши тренды…</p>';
    await accountReady;
    if (accountCheckFailed) {
      app.innerHTML = heading + '<div class="tw-empty">' + retryAccount + '</div>';
      return;
    }
    if(!state.user){
      app.innerHTML=heading+'<div class="tw-empty"><h2>Войдите, чтобы увидеть свои лайки</h2><a class="tw-button" href="/index.html?auth=login#workspace">Войти в Nabex</a></div>';
      return;
    }
    const rows=new Map();
    let cursor=0;
    do {
      const page=await publicRead(API+'?sort=new&cursor='+cursor);
      for(const item of list(page)){
        if(!Number(item.likes_count)||rows.has(item.id))continue;
        let data;
        try {
          data = await readDetail(item.slug || item.id);
        } catch (error) {
          if (error.status !== 404 && error.status !== 410) throw error;
          rememberLike({...item, liked: false});
          continue;
        }
        const row = data.trend || data;
        if(row.id!==item.id||typeof row.liked!=='boolean')throw new Error('Не удалось проверить лайки.');
        rememberLike(row);
        if(row.liked)rows.set(item.id,row);
      }
      if(page.next_cursor==null)break;
      if(!(Number(page.next_cursor)>cursor))throw new Error('Не удалось загрузить список.');
      cursor=Number(page.next_cursor);
    } while(state.view==='liked');
    if(state.view!=='liked')return;
    state.items=[...rows.values()];
    app.innerHTML=heading+(rows.size?'<div class="tw-grid" id="tw-liked-grid">'+state.items.map(i=>card(i)).join('')+'</div>':likedEmpty());
    for(const b of app.querySelectorAll('[data-action="card-like"]'))paintLike(b,rows.get(b.dataset.id));
  }
  function creatorStatus(item) {
    if (item.review_pending) return 'moderation';
    if (['hidden','suspended','archived','deleted'].includes(item.status)) return item.status;
    return item.draft_status || item.status;
  }
  function card(item, own = false) {
    const ownStatus = own ? creatorStatus(item) : null;
    const income = own
      ? `<span class="tw-muted tw-text-small" data-studio-cash-income${state.config.marketplace_enabled && !state.config.author_token_rewards_enabled ? '' : ' hidden'}>Доход: ${item.earned_kopecks == null ? 'в статистике' : rub(item.earned_kopecks)}</span>`
      : '';
    const price = item.price_tokens ?? item.price?.total_tokens;
    const photoCount = item.required_photo_count;
    const photoDetails = !own && Number.isInteger(photoCount) && photoCount > 0;
    const cardPrice = price == null ? '—' : photoDetails ? tokens(price) : `${n(price)} ток.`;
    return `<article class="tw-card">${own ? `<a class="tw-card-media" href="/trends?edit=${encodeURIComponent(item.id)}">${media(item)}<span class="tw-badge">${item.type==='video' ? 'Видео' : 'Фото'}</span></a>` : catalogMedia(item)}<div class="tw-card-body"><h3><a href="${own ? `/trends?edit=${encodeURIComponent(item.id)}` : trendUrl(item)}">${esc(item.title || 'Без названия')}</a></h3>${own ? `<div>${badge(ownStatus)}</div>` : `<a class="tw-card-author" href="/trends?creator=${encodeURIComponent(creatorId(item) || '')}">${esc(creatorName(item))}</a>`}<div class="tw-card-bottom"><span>${own?'♡ '+n(item.likes_count):`<button type="button" data-action="card-like" data-id="${attr(item.id)}" aria-pressed="${!!item.liked}" aria-label="Нравится: ${attr(item.title)}" title="Поставить лайк" style="background:transparent;border:0;cursor:pointer;color:inherit;padding:7px 4px;min-width:42px;font:inherit;font-size:16px;white-space:nowrap">${item.liked?'♥':'♡'} ${n(item.likes_count)}</button>`} ${viewBadge(item)} · Сделали ${n(item.successful_runs ?? item.successful_uses ?? item.successful_count)}</span><span class="tw-price">${cardPrice}${photoDetails ? ` · ${n(photoCount)} фото` : ''}</span></div>${own ? `${income}<div class="tw-actions"><a class="tw-button tw-quiet tw-small" href="/trends?edit=${encodeURIComponent(item.id)}">Редактировать</a><button class="tw-button tw-quiet tw-small" data-action="stats" data-id="${attr(item.id)}">Статистика</button>${item.status === 'hidden' && item.current_version_id ? `<button class="tw-button tw-quiet tw-small" data-action="restore" data-id="${attr(item.id)}">Вернуть в каталог</button>` : ''}${item.status === 'published' ? `<button class="tw-button tw-quiet tw-small" data-action="share" data-id="${attr(item.id)}">Поделиться</button><button class="tw-button tw-quiet tw-small" data-action="hide" data-id="${attr(item.id)}">Скрыть</button>` : ''}<button class="tw-button tw-danger tw-small" data-action="delete" data-id="${attr(item.id)}">Удалить</button></div>` : `<a class="tw-button tw-quiet tw-small tw-card-create" href="${trendUrl(item)}">Смотреть тренд</a>`}</div></article>`;
  }
  async function catalog(append = false) {
    if (append && !state.cursor) return;
    if (!append) state.cursor = null;
    const request = ++catalogRequest;
    const {pathname, search} = location;
    // Telegram sign-in removes launch data from the hash while the catalog loads.
    const isCurrent = () => request === catalogRequest && pathname === location.pathname
      && search === location.search && state.view === 'catalog';
    state.view='catalog';
    markNav('catalog');
    const params = new URLSearchParams(location.search);
    const query = new URLSearchParams({sort: params.get('sort') || 'trending'});
    const type = params.get('type') || '';
    if (type) query.set('type',type);
    if (params.get('q')) query.set('q',params.get('q'));
    const collection = params.get('collection');
    const launchable = params.get('launchable') === '1';
    if (type !== 'video') {
      if (photoCollections.some(([key]) => key === collection)) query.set('collection', collection);
      if (launchable) query.set('launchable', '1');
    }

    if (append) query.set('cursor',state.cursor);
    const early = request === 1 && initialCatalog?.matches(workshopSurface, telegramSession)
      && pathname === '/trends' && !search ? initialCatalog : undefined;
    if (request === 1 && initialCatalog && !early) {
      initialCatalog.finish();
      performance.clearMarks(initialCatalog.mark);
    }
    initialCatalog = undefined;
    const timingMark = early?.mark || `nabex.workshop.catalog.start.${request}`;
    const timingMeasure = `nabex.workshop.catalog.${append ? 'next' : 'first'}.${workshopSurface}`;
    if (!early) performance.mark(timingMark);
    const data = await publicRead(`${API}?${query}`, 8000, 2, early).catch(error => {
      performance.clearMarks(timingMark);
      if (isCurrent()) throw error;
    });
    if (!isCurrent()) {
      performance.clearMarks(timingMark);
      return;
    }
    state.items = append ? [...state.items,...list(data)] : list(data); state.cursor = data.next_cursor;
    const photoFilters = type === 'video' ? '' : `<div class="tw-photo-filters">
      <div class="tw-tabs" role="group" aria-label="Подборки фототрендов">${photoCollections.map(([key, label]) => `<button type="button" class="tw-tab" data-action="filter-collection" data-collection="${key}" aria-pressed="${collection === key}">${label}</button>`).join('')}</div>
      <button type="button" class="tw-tab" data-action="filter-launchable" aria-pressed="${launchable}" title="Фототренды, доступные после входа">Можно запустить</button>
    </div>`;
    app.innerHTML = `<div class="tw-heading"><div><div class="tw-eyebrow">Nabex / Мастерская</div><h1>Выберите эффект.<br>Сделайте его своим.</h1><p>Готовые рецепты фото и видео: загрузите свои материалы и создайте результат.</p></div><span id="tw-catalog-create"${state.config.marketplace_enabled && state.config.creation_enabled ? '' : ' hidden'}><a class="tw-button" href="/trends?create=1">+ Создать тренд</a></span></div><div class="tw-filters"><div class="tw-tabs" aria-label="Тип тренда">${[['','Все'],['video','Видео'],['photo','Фото']].map(([v,t])=>`<button class="tw-tab" data-action="filter-type" data-type="${v}" aria-pressed="${(params.get('type') || '') === v}">${t}</button>`).join('')}</div><form class="tw-search" id="tw-search"><input aria-label="Поиск тренда" name="q" type="search" value="${attr(params.get('q') || '')}" placeholder="Найти тренд…"></form><select id="tw-sort" aria-label="Сортировка">${sorts.map(([v,t])=>`<option value="${v}"${selected(v,query.get('sort'))}>${t}</option>`).join('')}</select>${photoFilters}</div>${state.items.length ? `<div class="tw-grid">${state.items.map(i=>card(i)).join('')}</div>` : query.has('collection') || launchable ? '<div class="tw-empty"><h2>Подходящих фототрендов нет</h2></div>': '<div class="tw-empty"><h2>Трендов пока нет</h2><p>Здесь появятся опубликованные рецепты авторов.</p></div>'}${state.cursor ? '<div class="tw-pager"><button class="tw-button tw-quiet" data-action="load-more">Показать ещё</button></div>' : ''}`;
    performance.clearMeasures(timingMeasure);
    performance.measure(timingMeasure, timingMark);
    performance.clearMarks(timingMark);
    void loadLikes();
  }
  function inputSlots(slots, test = false) { return (slots || []).map(s => `<div class="tw-upload"><strong>${esc(s.title || 'Ваш файл')}${s.required ? ' <span class="tw-required">*</span>' : ''}</strong>${s.instruction ? `<p>${esc(s.instruction)}</p>` : ''}<input type="file" data-slot="${attr(s.id)}" data-input-type="${attr(s.input_type || 'image')}" data-test="${test}" aria-label="${attr(s.title || 'Ваш файл')}" accept="${(s.input_type || 'image')==='image' ? 'image/jpeg,image/png,image/webp' : `${attr(s.input_type)}/*`}"${Number(s.max_files || 1) > 1 ? ' multiple' : ''}><p>Файлов: ${Number(s.min_files ?? (s.required ? 1 : 0))}–${Number(s.max_files || 1)}. ${s.input_type === 'video' ? 'Видео' : s.input_type === 'audio' ? 'Аудио' : 'JPG, PNG, WEBP'}.${s.validation_json?.max_bytes ? ` До ${n(s.validation_json.max_bytes/1048576)} МБ.` : ''}${s.validation_json?.min_width || s.validation_json?.min_height ? ` Минимум ${n(s.validation_json.min_width || 1)} × ${n(s.validation_json.min_height || 1)} px.` : ''}</p><div id="tw-slot-${attr(s.id)}" class="tw-file-list"></div></div>`).join(''); }
  function buyerRunLabel() { return state.quote ? `Создать за ${tokens(state.quote.total_tokens)}` : 'Уточняем стоимость…'; }
  function buyerQuoteMarkup(quote, disabled=true) {
    const price = quote?.total_tokens;
    const priceNote = (!state.user || state.detail?.generation_paused === true) && price != null
      ? `Стоимость одного запуска — ${tokens(price)}` : 'Стоимость одного запуска';
    return `<button class="tw-button" id="tw-generate" data-action="run"${disabled ? ' disabled' : ''}>${price != null ? `Создать за ${tokens(price)}` : 'Уточняем стоимость…'}</button><p class="tw-buyer-price-note">${priceNote}</p><p id="tw-buyer-input-hint" class="tw-buyer-input-hint" role="status" hidden></p>`;
  }
  function syncBuyerControls() {
    if (!app.querySelector('.tw-trend-page')) return;
    const button=$('#tw-generate'), item=state.detail;
    if (!button || !item) return;
    const occupied=!!(state.busy || state.formTask || button.dataset.locked==='true');
    const unavailable=item.available===false || item.generation_paused===true;
    app.querySelectorAll('.tw-buyer-upload input, .tw-buyer-upload button').forEach(el=>{el.disabled=occupied || unavailable;});
    if (button.dataset.action!=='run') return;
    const slots=item.slots || item.input_slots || [];
    const complete=slots.every(slot=>{const count=(state.inputs[slot.id] || []).length;return count>=Number(slot.min_files ?? (slot.required ? 1 : 0)) && count<=Number(slot.max_files || 1);});
    button.disabled=occupied || unavailable || !!state.user && (!state.quote || !complete);
    const hint=$('#tw-buyer-input-hint');
    if (hint) {hint.hidden=occupied || !state.user || unavailable || complete;hint.textContent=complete ? '' : 'Сначала загрузите все обязательные материалы.';}
  }
  function detailInputSlots(slots) {
    return (slots || []).map(slot=>{
      const type=slot.input_type || 'image', max=Number(slot.max_files || 1), min=Number(slot.min_files ?? (slot.required ? 1 : 0));
      const pick=type==='image' ? 'фото' : type==='video' ? 'видео' : 'аудио';
      const title=slot.title || 'Ваш файл';
      const showTitle=slots.length>1 || !['Ваше фото','Ваш файл'].includes(title);
      return `<div class="tw-upload tw-buyer-upload" data-buyer-slot="${attr(slot.id)}">
        ${showTitle ? `<strong>${esc(title)}${slot.required ? ' <span class="tw-required">*</span>' : ''}</strong>` : ''}
        ${slot.instruction ? `<p class="tw-buyer-instruction">${esc(slot.instruction)}</p>` : ''}
        <div id="tw-slot-${attr(slot.id)}" class="tw-file-list" aria-live="polite"></div>
        <label class="tw-buyer-drop">
          <input class="tw-buyer-file-input" type="file" data-slot="${attr(slot.id)}" data-input-type="${attr(type)}" data-test="false" aria-label="${attr(title)}" accept="${type==='image' ? 'image/jpeg,image/png,image/webp' : `${attr(type)}/*`}"${max>1 ? ' multiple' : ''}>
          <span class="tw-buyer-upload-icon" aria-hidden="true">${editorIcon('upload')}</span>
          <span class="tw-buyer-pick-label">Выберите ${pick}</span>
          <span class="tw-buyer-drop-hint">или перетащите ${max>1 ? 'файлы' : 'файл'} сюда</span>
        </label>
        <p class="tw-buyer-rules">${!slot.required && min===0 ? 'Необязательно · ' : ''}${max===1 ? `1 ${pick}` : `Файлов: ${min}–${max}`}${type==='image' ? ' · JPG, PNG, WEBP' : ''}${slot.validation_json?.max_bytes ? ` · До ${n(slot.validation_json.max_bytes/1048576)} МБ` : ''}${slot.validation_json?.min_width || slot.validation_json?.min_height ? ` · Минимум ${n(slot.validation_json.min_width || 1)} × ${n(slot.validation_json.min_height || 1)} px` : ''}</p>
      </div>`;
    }).join('');
  }
  function releaseBuyerPreviews(slotId) {
    for (const [id,files] of buyerFilePreviews) {
      if (slotId!=null && String(id)!==String(slotId)) continue;
      files.forEach(file=>{if(file.url)URL.revokeObjectURL(file.url);});buyerFilePreviews.delete(id);
    }
  }
  function renderBuyerFiles(slotId) {
    const target=$(`#tw-slot-${CSS.escape(slotId)}`), group=target?.closest('.tw-buyer-upload');
    if (!group) return;
    const files=state.inputs[slotId] || [], previews=buyerFilePreviews.get(slotId) || [];
    const slot=(state.detail.slots || state.detail.input_slots || []).find(s=>String(s.id)===String(slotId));
    group.classList.toggle('tw-has-files',files.length>0);
    const pick=slot?.input_type==='video' ? 'видео' : slot?.input_type==='audio' ? 'аудио' : 'фото';
    group.querySelector('.tw-buyer-pick-label').textContent=files.length ? `Заменить ${Number(slot?.max_files || 1)>1 ? 'файлы' : pick}` : `Выберите ${pick}`;
    target.innerHTML=files.map((file,i)=>`<div class="tw-buyer-file">${previews[i]?.url ? `<img src="${attr(previews[i].url)}" alt="${attr(file.name || 'Выбранное фото')}">` : `<span class="tw-buyer-file-symbol" aria-hidden="true">${editorIcon('file')}</span>`}<span class="tw-buyer-file-info"><span>${esc(file.name || `Файл ${i+1}`)}</span><small>Загружено</small></span><button type="button" class="tw-buyer-remove" data-action="remove-buyer-file" data-slot-id="${attr(slotId)}" data-index="${i}" aria-label="Убрать ${attr(file.name || `файл ${i+1}`)}">${editorIcon('close')}</button></div>`).join('');
  }
  function detailMedia(item) {
    const src = (item.type || item.trend_type) === 'video' && previewUrl(item);
    if (src) return publishedVideo(item,src,{detail:true});
    return media(item,true).replace('>Открыть оригинал</a>',` aria-label="Открыть оригинал в полном размере">${editorIcon('expand')}</a>`);
  }
  function detailSlug() {
    const slug = location.pathname.match(/^\/trend\/([^/]+)\/?$/)?.[1];
    return slug ? decodeURIComponent(slug) : null;
  }
  function readDetail(slug) {
    return publicRead(`${API}/${encodeURIComponent(slug)}`, 8000);
  }
  app.addEventListener('click', event => {
    const link = event.target.closest('.tw-grid a[href]');
    if (state.view !== 'catalog' || !link || link.target || event.defaultPrevented ||
        event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const item = state.items.find(row => row.slug === 'ya-lechu' && link.origin === location.origin && link.pathname === trendUrl(row));
    if (!item) return;
    const cover = link.closest('article')?.querySelector('.tw-catalog-poster img');
    const price = item.price_tokens ?? item.price?.total_tokens;
    event.preventDefault();
    history.pushState(null, '', link.href);
    document.title = `${item.title} — Мастерская Nabex`;
    app.innerHTML = `<section class="tw-trend-page"><a class="tw-trend-back" href="/trends">Все тренды</a>
      <h1>${esc(item.title)}</h1>${price != null ? `<p>Стоимость одного запуска — ${tokens(price)}</p>` : ''}</section>`;
    if (cover) {
      cover.loading = 'eager';
      cover.style.cssText = 'width:min(100%,420px);max-height:55vh;object-fit:contain';
      app.firstElementChild.append(cover);
    }
    window.scrollTo(0,0);
    route().catch(errorPanel);
  });
  async function detail(slug) {
    releaseBuyerPreviews();
    state.view='detail';
    markNav('catalog'); state.inputs = {}; state.quote = null;
    const data = await readDetail(slug);
    if (detailSlug() !== slug) return;
    const item = data.trend || data; state.detail = item;
    document.title = `${item.title} — Мастерская Nabex`;
    const slots=item.slots || item.input_slots || [], author=creatorName(item), authorId=creatorId(item);
    const uses=Number(item.successful_runs ?? item.successful_uses ?? item.successful_count ?? 0);
    const authorContent=`<span class="tw-buyer-avatar" aria-hidden="true">${esc(Array.from(author.trim())[0]?.toUpperCase() || 'N')}</span><span>Автор <b>${esc(author)}</b></span>`;
    const photoSlot=slots.length===1 && (slots[0].input_type || 'image')==='image';
    const pilotOnly = item.generation_paused !== true && item.generation_allowed === false;
    const price = item.price_tokens ?? item.price?.total_tokens;
    app.innerHTML = `<div class="tw-trend-page">
      <a class="tw-trend-back" href="/trends">${editorIcon('back')}Все тренды</a>
      <div class="tw-trend-layout">
        <div class="tw-trend-visual"><div class="tw-trend-preview">${detailMedia(item)}<span class="tw-result-tag">${editorIcon('sparkles')}Результат автора</span></div><p class="tw-result-caption">Пример результата автора. Эффект зависит от загруженных материалов.</p></div>
        <div class="tw-trend-copy">
          <div class="tw-trend-meta"><span class="tw-trend-kind">${editorIcon(item.type==='video' ? 'video' : 'photo')}${item.type==='video' ? 'Видеотренд' : 'Фототренд'}</span>${authorId ? `<a class="tw-trend-author" href="/trends?creator=${encodeURIComponent(authorId)}">${authorContent}</a>` : `<span class="tw-trend-author">${authorContent}</span>`}</div>
          <h1>${esc(item.title)}</h1>
          ${item.description ? `<p class="tw-description">${esc(item.description)}</p>` : ''}
          <div class="tw-trend-social"><button type="button" class="tw-button tw-quiet tw-small" data-action="like" aria-pressed="${!!item.liked}" aria-label="Нравится"><span id="tw-like-label">${item.liked ? '♥' : '♡'} ${n(item.likes_count ?? item.likes)}</span></button>${viewBadge(item)}<button type="button" class="tw-button tw-quiet tw-small" data-action="share-detail">${editorIcon('share')}Поделиться</button>${uses>0 ? `<span class="tw-trend-uses">Создано: ${n(uses)}</span>` : ''}</div>
          ${pilotOnly ? `<section class="tw-buyer-panel" aria-label="Доступ к запуску">
            <p class="tw-note">Запуск доступен только участникам пилота.</p>
            ${price != null ? `<p class="tw-buyer-price-note">Стоимость одного запуска — ${tokens(price)}</p>` : ''}
          </section>` : `<section class="tw-buyer-panel" aria-labelledby="tw-buyer-title"><h2 id="tw-buyer-title">${photoSlot ? 'Попробовать со своим фото' : slots.length ? 'Создать со своими материалами' : 'Создать такой же'}</h2>
            <div class="tw-buyer-inputs">${detailInputSlots(slots)}</div>
            ${!slots.length ? '<p class="tw-buyer-no-inputs">Загружать файлы не нужно — всё уже настроено автором.</p>' : ''}
            <div id="tw-form-progress" class="tw-note" role="status" hidden></div>
            <div id="tw-quote" class="tw-buyer-quote">${buyerQuoteMarkup({total_tokens:price})}</div>
            <div id="tw-run-status" aria-live="polite"></div>
          </section>`}
          <div class="tw-trend-report-row"><button type="button" class="tw-trend-report" data-action="report">${editorIcon('flag')}Пожаловаться</button></div>
        </div>
      </div>
    </div>`;
    const preview = app.querySelector('.tw-trend-preview video');
    const sendView = () => {
      if (state.detail !== item || state.view !== 'detail') return;
      const query = new URLSearchParams(location.search);
      return timedApi(`${API}/${encodeURIComponent(item.id)}/view`, {
        session_id: sessionId(),
        utm_source: query.get('utm_source') || null,
        utm_medium: query.get('utm_medium') || null,
        utm_campaign: query.get('utm_campaign') || null,
        ref: query.get('ref') || null,
        referrer: document.referrer || null,
      }, 'POST', 20000);
    };
    const recordView = async () => {
      // The guest cookie can only be shared after the first POST responds.
      // Keep the lock origin-wide because the same cookie covers every trend.
      const result = await (navigator.locks
        ? navigator.locks.request('nabex:trend-view-cookie', sendView)
        : sendView());
      if (item.views_count == null || state.detail !== item || state.view !== 'detail') return;
      if (result?.recorded === true) {
        item.views_count = Number(item.views_count) + 1;
      } else if (result?.recorded === false) {
        const data = await readDetail(slug);
        const count = (data.trend || data).views_count;
        if (count == null || state.detail !== item || state.view !== 'detail') return;
        item.views_count = count;
      } else {
        return;
      }
      const badge = app.querySelector('.tw-trend-social .tw-views');
      if (badge) badge.outerHTML = viewBadge(item);
    };
    const trackView = () => recordView().catch(() => {});
    if (!preview || preview.readyState || preview.error) trackView();
    else {
      // Avoid competing with cover/signing requests. Never replay a view POST.
      const events = new AbortController();
      const once = () => {
        if (events.signal.aborted) return;
        events.abort();
        clearTimeout(timer);
        if (preview.isConnected && state.detail === item) trackView();
      };
      const timer = setTimeout(once, 10000);
      const opts = {signal: events.signal};
      preview.addEventListener('loadedmetadata', once, opts);
      preview.addEventListener('error', once, opts);
      window.addEventListener('pagehide', once, opts);
    }
    if (pilotOnly) {
      if (item.id === 'de426c14-c2d8-40d3-a6b3-8eed0bd59d16' &&
          item.current_version_id === '45fd7c42-8c89-4741-93cb-961e4887c1ee' && item.available) {
        const notice = app.querySelector('.tw-buyer-panel .tw-note');
        notice.textContent = 'Проверяем доступ…';
        await accountReady;
        if (!notice.isConnected) return;
        if (state.user) notice.textContent = 'Запуск доступен только участникам пилота.';
        else if (accountCheckFailed) notice.textContent = 'Не удалось проверить вход. Обновите страницу.';
        else notice.innerHTML = '<a class="tw-button" href="/index.html?auth=login#workspace">Войти и создать</a>';
      }
      return;
    }
    if (item.generation_paused === true) {
      $('#tw-generate').textContent = 'Новые запуски на паузе';
    } else if (item.available === false) {
      $('#tw-run-status').innerHTML='<div class="tw-note">Этот тренд временно недоступен.</div>';
    } else if (state.user) {
      await updateQuote(false).then(current=>current && resumeIntent(item,false)).catch(error=>toast(error.message,true));
    } else {
      $('#tw-generate').disabled = false;
      $('#tw-generate').textContent = 'Войти и создать';
    }
    syncBuyerControls();
  }
  function sessionId() { try { let value = sessionStorage.getItem('nabex:trend-view-session'); if (!value) { value = uid(); sessionStorage.setItem('nabex:trend-view-session',value); } return value; } catch { return uid(); } }
  async function updateQuote(test) {
    const item = test ? state.editor : state.detail;
    const target = $('#tw-quote'), user = state.user, request = ++state.quoteRequest;
    const current = () => target?.isConnected && $('#tw-quote')===target && user===state.user && item===(test ? state.editor : state.detail) && request===state.quoteRequest;
    state.quote = null;
    const button = $('#tw-generate'); if (button) button.disabled=true;
    try {
      // A quote only reads pricing and signs an estimate. Never retry a run here.
      let quote;
      for (let attempt = 0; ; attempt++) {
        try {
          quote = await timedApi(`${API}/${encodeURIComponent(item.id)}/quote`, {test:!!test}, 'POST', 20000);
          break;
        } catch (error) {
          if (!current()) return false;
          if (attempt >= 2 || !isTemporaryReadFailure(error)) throw error;
          await new Promise(resolve => setTimeout(resolve, 500 * (attempt + 1)));
          if (!current()) return false;
        }
      }
      if (!current()) return false;
      state.quote = quote;
      if (target) target.innerHTML = test ? `<div><span class="tw-muted tw-text-small">Тестовая генерация</span><br><strong>${tokens(state.quote.total_tokens)}</strong></div><button class="tw-button" id="tw-generate" data-action="test-run">Оплатить и запустить тест</button>` : buyerQuoteMarkup(state.quote,false);
      syncFormTask();
      if (test && $('#tw-author-price')) $('#tw-author-price').innerHTML = priceLines(state.quote);
      return true;
    } catch (error) { if (!current()) return false; const el = $('#tw-run-status'); if (el) el.innerHTML = `<div class="tw-note tw-error">${esc(error.message)}</div>`; throw error; }
  }
  function priceLines(q) { return `<div class="tw-price-lines"><div><span>Базовая стоимость сейчас</span><strong>${n(q.base_tokens)} ток.</strong></div><div><span>Ваша наценка</span><strong>+${n(state.editor?.creator_markup_tokens ?? q.markup_tokens)} ток.</strong></div><div><span>Цена покупателю</span><strong>${q.buyer_total_tokens == null ? '—' : n(q.buyer_total_tokens)} ток.</strong></div></div><p class="tw-muted tw-text-small">Ориентировочный доход: ${rub(q.estimated_creator_reward_kopecks ?? q.expected_creator_reward_kopecks ?? q.creator_reward_kopecks)} за успешную покупку. Собственные запуски оплачиваются по базовой цене.</p>`; }
  function showSelectedFiles(input, files) {
    if (typeof URL.createObjectURL!=='function') return () => {};
    const box=document.createElement('div');box.className='tw-local-files';
    const urls=[];
    for (const file of files) {
      if (!file.type.startsWith('image/')) continue;
      const img=document.createElement('img');const url=URL.createObjectURL(file);urls.push(url);
      img.src=url;img.alt=file.name;box.append(img);
    }
    (input.closest?.('.tw-buyer-drop') || input).insertAdjacentElement('afterend',box);
    return () => {box.remove();urls.forEach(url=>URL.revokeObjectURL(url));};
  }
  async function upload(file, kind, trend, resultType, versionId) {
    const form = new FormData(); form.append('file',file); form.append('kind',kind); form.append('trend_id',String(trend.id)); form.append('result_type',resultType);
    if (versionId) form.append('trend_version_id',String(versionId));
    return api(`${API}/assets`,form);
  }
  async function slotUpload(input, droppedFiles) {
    if (!needAuth()) { input.value = ''; return; }
    const test = input.dataset.test === 'true'; const trend = test ? state.editor : state.detail;
    const slots = test ? state.editor.recipe.slots : trend.slots || trend.input_slots || [];
    const slot = slots.find(s=>String(s.id) === input.dataset.slot); const files = [...(droppedFiles || input.files)];
    if (!files.length) return;
    requireIdleForm();
    if (!slot) throw new Error('Слот больше недоступен. Обновите страницу.');
    if (files.length > Number(slot.max_files || 1)) { input.value=''; throw new Error(`В этот слот можно загрузить не больше ${slot.max_files || 1} файлов.`); }
    for(const file of files){if(slot.validation_json?.max_bytes && file.size>slot.validation_json.max_bytes)throw new Error(`Файл превышает размер, разрешённый для слота «${slot.title}».`);}
    return withFormTask('Загружаем файлы…',async () => {
    const buyer=!test && !!input.closest?.('.tw-buyer-upload');
    if (buyer) releaseBuyerPreviews(slot.id);
    const cleanup=showSelectedFiles(input,files);
    const target = $(`#tw-slot-${CSS.escape(slot.id)}`); state.inputs[slot.id] = [];
    if (buyer) renderBuyerFiles(slot.id);
    target.textContent = 'Сохраняем файлы…';
    try {
      const assets = [];
      for (const file of files) { const result = await upload(file,test ? 'test_input' : 'input',trend,slot.input_type || 'image', test ? state.editor.version?.id || state.editor.draft_version_id || state.editor.current_version_id : state.detail.current_version_id); assets.push({id:result.id || result.asset?.id,name:file.name}); }
      if (buyer && (state.detail!==trend || !target.isConnected)) return;
      state.inputs[slot.id] = assets;
      if (buyer) {
        buyerFilePreviews.set(slot.id,files.map(file=>({url:file.type.startsWith('image/') && typeof URL.createObjectURL==='function' ? URL.createObjectURL(file) : ''})));
        renderBuyerFiles(slot.id);
      } else target.innerHTML = assets.map(a=>`<span class="tw-file-chip">✓ ${esc(a.name)}</span>`).join('');
    } catch (error) { target.textContent = 'Загрузка не завершена. Выберите файлы ещё раз.'; throw error; }
    finally { input.value = ''; cleanup(); }
    });
  }
  function validateInputs(test) {
    const slots = test ? state.editor.recipe.slots : state.detail.slots || state.detail.input_slots || [];
    for (const slot of slots) { const count = (state.inputs[slot.id] || []).length; if (count < Number(slot.min_files ?? (slot.required ? 1 : 0)) || count > Number(slot.max_files || 1)) throw new Error(`Проверьте файлы в слоте «${slot.title}».`); }
    if ([...document.querySelectorAll('input[data-slot]')].some(i=>i.disabled)) throw new Error('Дождитесь завершения загрузки файлов.');
  }
  function intentStorageKey(id,test=false) {return `nabex:trend-intent:${state.user?.id || state.user?.workspace_user_id || state.user?.telegram_user_id || 'anonymous'}:${test ? 'test' : 'run'}:${id}`;}
  // Persist only the opaque operation key. Resolve it through the buyer-scoped API.
  function recoveryKey(id,test=false) {
    const owner=state.user?.id || state.user?.workspace_user_id || state.user?.telegram_user_id;
    return owner && !test && !String(id).startsWith('payout:') ? 'pending:'+intentStorageKey(id,false) : null;
  }
  function savedIntent(id,test=false) {
    const key=intentStorageKey(id,test);
    let record=intentMemory.get(key);
    if (!record) try {record=JSON.parse(sessionStorage.getItem(key) || 'null');} catch {}
    const durable=recoveryKey(id,test);
    if (durable) {
      try {
        const pending=localStorage.getItem(durable);
        if (pending && pending!==record?.id) return {id:pending};
      } catch {}
    }
    // V1's unscoped key is only recovered by an authenticated, buyer-scoped API
    // lookup. Never assume a run belongs to the newly signed-in account.
    if (!record) try {const legacy=JSON.parse(sessionStorage.getItem(`nabex:trend-intent:${id}`) || 'null');if(legacy)record={...legacy,legacy:true};} catch {}
    return record && typeof record.id==='string' ? record : null;
  }
  function storeIntent(id,record,test=false) {
    const key=intentStorageKey(id,test);intentMemory.set(key,record);
    try {sessionStorage.setItem(key,JSON.stringify(record));} catch {}
  }
  function intentKey(item,quote,slotAssets,test=false) {
    const fingerprint=JSON.stringify({version:quote.current_version_id || quote.trend_version_id || quote.quote_id,slots:slotAssets});
    const old=savedIntent(item.id,test);
    if (old?.fingerprint===fingerprint) {storeIntent(item.id,old,test);return old.id;}
    // A fresh tab can receive 404 while the original POST is still committing.
    // Reuse its key so a late commit cannot be charged twice.
    const record={fingerprint,id:old && !old.fingerprint && !old.legacy && !test && recoveryKey(item.id) ? old.id : uid()};storeIntent(item.id,record,test);return record.id;
  }
  function forgetIntent(id,test=false) {
    const key=intentStorageKey(id,test), durable=recoveryKey(id,test);
    const previous=intentMemory.get(key);
    if (durable && previous) {
      try {if (localStorage.getItem(durable)===previous.id) localStorage.removeItem(durable);} catch {}
    }
    intentMemory.delete(key);
    try {sessionStorage.removeItem(key);sessionStorage.removeItem(`nabex:trend-intent:${id}`);} catch {}
  }
  async function resumeIntent(item,test=false) {
    const record=savedIntent(item.id,test);if (!record) return false;
    const btn=$('#tw-generate');
    const setButton=(disabled,text)=>{if (btn) {btn.disabled=disabled;btn.textContent=text;const previous=formTaskControls.get(btn);if(previous){previous.disabled=disabled;previous.text=text;}}};
    setButton(true,'Проверяем предыдущий запуск…');
    const target=$('#tw-run-status'),user=state.user,inputs=JSON.stringify(state.inputs);
    const current=()=>target?.isConnected && $('#tw-run-status')===target && $('#tw-generate')===btn && user===state.user && item===(test ? state.editor : state.detail);
    try {
      const data=await api(record.run_id ? `${API}/runs/${encodeURIComponent(record.run_id)}` : `${API}/operations/${encodeURIComponent(record.id)}`);
      if (!current()) return false;
      const runItem=data.run || data;
      if (String(runItem.trend_id)!==String(item.id)) throw new Error('Не удалось сопоставить запуск. Проверьте историю Nabex.');
      if (!!runItem.is_test!==!!test) {
        if (!record.legacy) throw new Error('Не удалось сопоставить запуск. Проверьте историю Nabex.');
        forgetIntent(item.id,test);
        storeIntent(item.id,{...record,legacy:false,run_id:runItem.id},!!runItem.is_test);
        setButton(false,test ? 'Оплатить и запустить тест' : buyerRunLabel());
        return false;
      }
      record.run_id=runItem.id;storeIntent(item.id,record,test);
      if (btn) btn.dataset.locked='true';setButton(true,'Генерация запущена');
      pollRun(runItem.id,test,item.id,runItem);return true;
    } catch (error) {
      if (!current()) return false;
      if (error.status===404 && !record.run_id) {
        // The request may still be in flight. Keep its key and saved asset IDs
        // for an explicit retry; never create a new automatic paid operation.
        if (record.slot_assets && !state.formTask && JSON.stringify(state.inputs)===inputs) state.inputs=Object.fromEntries(Object.entries(record.slot_assets).map(([k,ids])=>[k,ids.map(id=>({id}))]));
        if (btn && !test) btn.dataset.action='run';
        setButton(false,'Повторить запрос');
        return false;
      }
      setButton(false,'Проверить запуск');if (btn) btn.dataset.action=test ? 'resume-test' : 'resume-run';
      throw error;
    } finally {syncFormTask();}
  }
  async function run(test) {
    if (!needAuth() || state.busy) return;
    requireIdleForm();
    if (test) return submitRun(true);
    const item=state.detail, key=recoveryKey(item.id), button=$('#tw-generate');
    if (!key || !globalThis.navigator?.locks?.request) {
      throw new Error('Для безопасного запуска откройте Мастерскую в современном браузере через HTTPS.');
    }
    // Hold the buyer/card lock through the POST. A waiting tab must look up
    // the winner before it can allocate an operation key of its own.
    return navigator.locks.request(key,async()=>{
      if (item!==state.detail || key!==recoveryKey(item.id) || button!==$('#tw-generate') ||
          button?.dataset.locked==='true' || state.busy) return;
      requireIdleForm();
      const pending=localStorage.getItem(key);
      if (pending) {
        const found=await resumeIntent(item,false);
        if (found || item!==state.detail || key!==recoveryKey(item.id) ||
            button!==$('#tw-generate') || button?.dataset.action!=='run') return;
        // Only an explicit retry of a missing operation can proceed, with
        // the original key even if the other tab uploaded a separate file.
        if (localStorage.getItem(key)!==pending) return;
      }
      return submitRun(false,pending);
    });
  }
  async function submitRun(test,pending=null) {
    const existingItem=test ? state.editor : state.detail;
    if (savedIntent(existingItem.id,test)?.run_id) {await resumeIntent(existingItem,test);return;}
    validateInputs(test);
    if (!state.quote) { if (!await updateQuote(test)) return; throw new Error('Стоимость обновлена. Проверьте её и нажмите кнопку ещё раз.'); }
    const item = test ? state.editor : state.detail; const slotAssets = Object.fromEntries(Object.entries(state.inputs).map(([key,values])=>[key,values.map(v=>v.id)]));
    state.busy = true; const btn = $('#tw-generate'); if (btn) { btn.disabled=true; btn.textContent='Принимаем запрос…'; }
    syncBuyerControls();
    let accepted = false;
    try {
      const payload = {quote_id:state.quote.quote_id,slot_assets:slotAssets,idempotency_key:pending || intentKey(item,state.quote,slotAssets,test)};
      const record=savedIntent(item.id,test);record.slot_assets=slotAssets;storeIntent(item.id,record,test);
      const durable=recoveryKey(item.id,test);
      if (durable) {
        try {
          localStorage.setItem(durable,record.id);
          if (localStorage.getItem(durable)!==record.id) throw new Error();
        } catch {
          throw new Error('Не удалось сохранить ключ запуска. Разрешите хранение данных сайта и проверьте историю.');
        }
      }
      const result = await api(test ? `${CREATOR}/trends/${encodeURIComponent(item.id)}/test-generate` : `${API}/${encodeURIComponent(item.id)}/run`,payload);
      accepted = true; if (test) {item._testPending=true;syncTestNavigation();} if (btn) btn.dataset.locked='true'; const runItem = result.run || result; const runId = runItem.id || runItem.trend_run_id || runItem.run_id;
      if (!runId) { $('#tw-run-status').innerHTML='<div class="tw-note tw-success">Запрос принят. Результат появится в истории генераций.</div>'; return; }
      record.run_id=runId;storeIntent(item.id,record,test);
      $('#tw-run-status').innerHTML = '<div class="tw-note">Генерация запущена. Результат также появится в вашей истории Nabex.</div>';
      if (btn) btn.textContent='Генерация запущена';
      pollRun(runId,test,item.id);
    } catch (error) {
      if (error.status===409 && /(цен|услов|расч[её]т)/i.test(error.message)) {state.quote=null;await updateQuote(test);throw new Error('Стоимость обновлена. Проверьте цену и подтвердите запуск ещё раз.');}
      throw error;
    } finally { state.busy = false; if (btn && !accepted) { btn.disabled=false; btn.textContent=test ? 'Оплатить и запустить тест' : buyerRunLabel(); } syncBuyerControls(); }
  }
  function pollRun(id,test,trendId,initial=null) {
    let count=0;
    const originalTarget=$('#tw-run-status'),user=state.user;
    const current=()=>originalTarget?.isConnected && $('#tw-run-status')===originalTarget && user===state.user;
    const tick = async () => {
      if (!document.body.contains(app) || !current() || count++ > 1440) return;
      if (test && (state.view && state.view!=='editor' || String(state.editor?.id)!==String(trendId))) return;
      if (state.formTask) {const timer=setTimeout(()=>{state.polls.delete(timer);tick();},3000);state.polls.add(timer);return;}
      try {
        const data = initial || await api(`${API}/runs/${encodeURIComponent(id)}`); initial=null;
        if (!current()) return;
        if (test && (state.view && state.view!=='editor' || String(state.editor?.id)!==String(trendId))) return;
        if (state.formTask) {initial=data;const timer=setTimeout(()=>{state.polls.delete(timer);tick();},3000);state.polls.add(timer);return;}
        const item = data.run || data; const status = item.status;
        const target = $('#tw-run-status'); if (!target) return;
        target.innerHTML = `<div class="tw-note${['completed','success'].includes(status) ? ' tw-success' : ['failed','refunded','cancelled'].includes(status) ? ' tw-error' : ''}">${esc(item.message || statuses[status] || 'Генерация выполняется')}${['failed','refunded'].includes(status) ? '. Возврат списанных токенов обрабатывается автоматически.' : ''}</div><div class="tw-spacer"></div><a class="tw-button tw-quiet tw-small" href="/index.html#workspace">Открыть историю в Nabex</a>`;
        if (['completed','success','failed','cancelled','refunded'].includes(status)) {
          if (!test && savedIntent(trendId,false)?.run_id===id) forgetIntent(trendId,false);
          if (test && ['completed','success'].includes(status)) {
            await edit(trendId,3,id,current);
            toast('Тест готов. Посмотрите результат и нажмите «Далее».');
          }
          else if (test) {
            const btn = $('#tw-generate');
            if (btn) { btn.disabled=false; delete btn.dataset.locked; btn.dataset.action='test-run'; btn.textContent='Оплатить и запустить тест'; }
            // Reload the version and price after terminal failure. A fresh paid
            // operation is created only by the author's next explicit click.
            await edit(trendId,3,id,current);
            toast(item.message || 'Тест не завершён. Можно подготовить и запустить новый тест.',true);
          }
          else if (!test) { const btn = $('#tw-generate'); if (btn) { btn.disabled=false; delete btn.dataset.locked; btn.dataset.action='new-run'; btn.textContent='Создать ещё'; } }
          return;
        }
      } catch (error) { if (error.status===401) return; }
      const timer=setTimeout(()=>{state.polls.delete(timer);tick();},3000); state.polls.add(timer);
    }; return tick();
  }
  let studioRequest = 0;
  let studioConfigRequest;
  function studioConfig() {
    if (!studioConfigRequest) {
      studioConfigRequest = publicRead(`${API}/config`, 8000, 3)
        .then(config => (state.config = config), () => null)
        .finally(() => { studioConfigRequest = null; });
    }
    return studioConfigRequest;
  }
  function workshopClosed() {
    app.innerHTML='<div class="tw-empty"><h2>Мастерская скоро откроется</h2><p>Пока вы можете создавать фото и видео в обычных студиях Nabex.</p><div class="tw-actions"><a class="tw-button" href="/index.html#workspace">Открыть Nabex</a></div></div>';
    app.setAttribute('aria-busy','false');
  }
  async function updateStudioMetrics(configRequest, data, request) {
    const current = () => state.view === 'studio' && request === studioRequest;
    const config = await configRequest;
    if (!current() || !config) return;
    if (!config.marketplace_enabled) { workshopClosed(); return; }
    $('#tw-studio-create').hidden = !config.creation_enabled;
    const income = $('#tw-studio-metrics');
    const message = $('#tw-studio-income-status');
    const tokenMode = config.author_token_rewards_enabled === true;
    app.querySelectorAll('[data-studio-cash-income]').forEach(el => { el.hidden = tokenMode; });
    message.hidden = true;
    if (!tokenMode) {
      income.innerHTML = metric('Доход', rub(data.stats?.earned_kopecks ?? list(data).reduce((sum, item) => sum + Number(item.earned_kopecks || 0), 0)));
      return;
    }
    const earnings = await publicRead(`${CREATOR}/token-rewards`, 8000).then(result => result.token_rewards, () => null);
    if (!current() || !income.isConnected) return;
    income.innerHTML = metric('Зачислено токенов', earnings ? n(earnings.credited_tokens) : '—')
      + metric('Накоплено долями', earnings ? `${n(Math.max(0, earnings.pending_tenths) / 10)} ток.` : '—');
    message.hidden = Boolean(earnings);
  }
  function legalConsentForm(message) {
    return `<h2>Примите условия Nabex</h2>
      <p>${esc(message)}</p>
      <form class="tw-stack" data-workshop-legal-consent>
        <p><a href="/terms.html" target="_blank" rel="noopener">Условия использования</a> ·
          <a href="/privacy.html" target="_blank" rel="noopener">Политика конфиденциальности</a> ·
          <a href="/consent-personal-data.html" target="_blank" rel="noopener">Текст согласия</a></p>
        <label class="tw-checkbox"><input type="checkbox" name="terms_accepted" required><span>Принимаю условия использования</span></label>
        <label class="tw-checkbox"><input type="checkbox" name="personal_data_accepted" required><span>Даю согласие на обработку персональных данных</span></label>
        <div class="tw-actions"><button type="submit" class="tw-button">Принять и продолжить</button></div>
      </form>`;
  }
  function studioLegalConsent() {
    state.view = 'studio-legal';
    app.innerHTML = `<div class="tw-empty">${legalConsentForm('Чтобы открыть «Мои тренды», подтвердите условия для текущего аккаунта.')}</div>`;
  }
  async function acceptWorkshopLegalConsent(form) {
    const button = form.querySelector('button[type="submit"]');
    if (button.disabled || !form.reportValidity()) return;
    const inDialog = form.closest('dialog') === dialog;
    button.disabled = true;
    try {
      const session = telegramSession;
      const result = await timedApi('/api/workspace/legal/accept-current', {
        terms_accepted: form.elements.terms_accepted.checked,
        personal_data_accepted: form.elements.personal_data_accepted.checked,
      }, 'POST', 12000);
      if (nativeTelegram && telegramSession === session && result.access_token) setTelegramSession(result.access_token);
      if (!form.isConnected) return;
      if (inDialog) {
        if (!dialog.open) return;
        dialog.close();
        toast('Условия приняты. Нажмите на сердечко ещё раз.');
      } else {
        await route();
      }
    } catch (error) {
      if (form.isConnected) toast(error.message, true);
    } finally {
      button.disabled = false;
    }
  }
  async function studio() {
    state.view='studio';
    const request = ++studioRequest;
    const previousFilter=$('#tw-own-status')?.value || '';
    markNav('studio'); if (!needAuth()) { app.innerHTML='<div class="tw-empty"><h2>Мои тренды</h2><p>Войдите в Nabex, чтобы создавать рецепты и видеть статистику.</p><div class="tw-actions"><a class="tw-button" href="/index.html?auth=login#workspace">Войти</a></div></div>'; return; }
    const configRequest = studioConfig();
    let data;
    try {
      data = await publicRead(`${CREATOR}/trends`, 8000, 3);
    } catch (error) {
      if (!isLegalConsentRequired(error)) throw error;
      if (state.view === 'studio' && request === studioRequest) studioLegalConsent();
      return;
    }
    if (state.view !== 'studio' || request !== studioRequest) return;
    if (state.config.marketplace_enabled === false) { workshopClosed(); return; }
    const snapshot=JSON.stringify(data);
    if ($('#tw-own-status') && state.studioSnapshot === snapshot) {
      void updateStudioMetrics(configRequest, data, request);
      return;
    }
    state.studioSnapshot=snapshot;state.items=list(data);
    app.innerHTML=`<div class="tw-heading"><div><div class="tw-eyebrow">Creator Studio</div><h1>Мои тренды</h1><p>Ваши идеи, генерации и доход.</p></div><div class="tw-actions"><button class="tw-button tw-quiet" data-action="refresh-studio">Обновить статусы</button><button class="tw-button tw-quiet" data-action="wallet">Кошелёк автора</button><a class="tw-button" id="tw-studio-create" href="/trends?create=1" hidden>+ Создать тренд</a></div></div><div class="tw-money-grid">${metric('Опубликовано',n(data.stats?.published ?? data.stats?.published_trends ?? state.items.filter(i=>i.status==='published').length))}${metric('Лайки',n(data.stats?.likes ?? state.items.reduce((s,i)=>s+Number(i.likes_count || 0),0)))}${metric('Успешные создания',n(data.stats?.successful_runs ?? data.stats?.successful_generations ?? state.items.reduce((s,i)=>s+Number(i.successful_runs || 0),0)))}<div id="tw-studio-metrics" style="display:contents"></div></div><p class="tw-muted" id="tw-studio-income-status" hidden>Не удалось загрузить начисления. Попробуйте обновить статусы.</p><div class="tw-spacer"></div><div class="tw-filters"><select id="tw-own-status" aria-label="Статус тренда"><option value="">Все статусы</option>${['draft','test_required','test_running','ready_for_review','moderation','published','rejected','hidden','suspended'].map(s=>`<option value="${s}">${statuses[s]}</option>`).join('')}</select></div><div id="tw-own-list">${state.items.length ? `<div class="tw-grid">${state.items.map(i=>card(i,true)).join('')}</div>` : '<div class="tw-empty"><h2>Первый тренд начинается с идеи</h2><p>Настройте рецепт, создайте пробный результат и отправьте его на публикацию.</p></div>'}</div>`;
    const filter=$('#tw-own-status');if(filter && previousFilter){filter.value=previousFilter;filter.dispatchEvent(new Event('change',{bubbles:true}));}
    void updateStudioMetrics(configRequest, data, request);
  }
  function metric(label,value) { return `<div class="tw-metric"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`; }
  async function creatorProfile(id) {
    state.view='creator';
    markNav('catalog'); const data = await api(`${API}/creators/${encodeURIComponent(id)}`); const creator=data.creator || data; state.items=list(data.trends || data.items);
    app.innerHTML=`<a class="tw-back" href="/trends">← В каталог</a><div class="tw-heading"><div class="tw-profile">${safeUrl(creator.avatar_url) ? `<img class="tw-avatar" src="${attr(safeUrl(creator.avatar_url))}" alt="">` : ''}<div><div class="tw-eyebrow">Автор Nabex</div><h1>${esc(creator.display_name || creator.username || 'Автор')}</h1><p>${n(creator.published_count ?? creator.published_trends ?? state.items.length)} трендов · ${n(creator.likes_count)} лайков · ${n(creator.successful_runs)} созданий</p></div></div></div>${state.items.length ? `<div class="tw-grid">${state.items.map(i=>card(i)).join('')}</div>` : '<div class="tw-empty">Пока нет опубликованных трендов.</div>'}`;
    void loadLikes();
  }
  async function loadModels() { if (!state.models.length) state.models=list(await api(`${API}/models`)); }
  function modelOf(editor=state.editor) { return state.models.find(m=>(m.model_key || m.key)===editor?.recipe?.model_key); }
  function defaultSlot() { return {id:uid(),position:0,input_type:'image',title:'Ваше фото',instruction:'Загрузите чёткое фото, подходящее для этого эффекта.',required:true,min_files:1,max_files:1,provider_mapping:'references'}; }
  function isTextMode(mode) { return ['text_to_image','text_to_video','t2i','t2v'].includes(mode); }
  function creationModes(model) { return (model?.modes || []).filter(mode=>!isTextMode(mode)); }
  function unchangedRecipe(editor=state.editor) { return !!editor.id && !!editor._saved && JSON.stringify(editor.recipe)===JSON.stringify(editor._saved.recipe); }
  function hasBuyerSlot(recipe) { return (recipe.slots || []).some(slot=>slot.required===true && Number(slot.min_files ?? 1)>=1); }
  function recipeModeField(model,recipe) {
    const modes=creationModes(model);
    const legacy=state.editor.id && state.editor._saved?.recipe?.model_key===recipe.model_key && isTextMode(state.editor._saved.recipe.mode) && recipe.mode===state.editor._saved.recipe.mode;
    if (legacy) modes.unshift(recipe.mode);
    if (!modes.length) return '<div class="tw-note">Для этой модели пока нет режима с материалами покупателя.</div>';
    const control=modes.length===1 ? `<div class="tw-recipe-mode" aria-label="Режим">${esc(modeLabel(modes[0]))}</div>` : `<select name="mode">${modes.map(mode=>`<option value="${attr(mode)}"${selected(mode,recipe.mode)}>${esc(modeLabel(mode))}</option>`).join('')}</select>`;
    return `<div class="tw-field"><span>Режим</span>${control}</div>${legacy ? '<div class="tw-note">Сохранённый текстовый рецепт продолжает работать. Для изменения промпта или параметров выберите режим с материалами покупателя.</div>' : ''}`;
  }
  function chooseModel(key) {
    const model=state.models.find(m=>(m.model_key || m.key)===key); if (!model) return;
    const modes=creationModes(model);if(!modes.length)throw new Error('У этой модели пока нет режима с материалами покупателя.');
    state.editor.recipe={model_key:key,mode:modes[0],prompt:'',settings:{...(model.defaults || {})},slots:[],fixed_assets:[]};
    if (Number(model.max_references)>0 && state.editor.recipe.mode !== 'text_to_video' && state.editor.recipe.mode !== 'text_to_image') state.editor.recipe.slots=[defaultSlot()];
  }
  async function edit(id,step=0,finishedRunId=null,guard=()=>true) {
    if (!guard()) return;
    state.view='editor';
    markNav('studio'); if (!needAuth()) { app.innerHTML='<div class="tw-empty">Для создания тренда войдите в Nabex.</div>'; return; }
    await loadModels(); if (!guard()) return;
    if (id) {
      const data=await api(`${CREATOR}/trends/${encodeURIComponent(id)}`); const trend=data.trend || data; const version=data.version || trend.version || {};
      if (!guard()) return;
      state.inputs={};state.quote=null;state.step=step;
      state.editor={...trend,revision:data.revision ?? trend.revision,version,recipe:JSON.parse(JSON.stringify(data.recipe || version.recipe || version.recipe_json || trend.recipe || {}))};
      const r=state.editor.recipe; r.slots = r.slots || data.slots || version.slots || []; r.fixed_assets=r.fixed_assets || data.fixed_assets || version.fixed_assets || []; r.settings=r.settings || {}; r.prompt=r.prompt || version.prompt || ''; r.model_key=r.model_key || version.model_key;
      if (trend.pending_metadata) Object.assign(state.editor,trend.pending_metadata);
      state.editor._saved=editorSnapshot(state.editor);
      // Clear recovery only after the current version has been loaded successfully.
      if (finishedRunId && savedIntent(id,true)?.run_id===finishedRunId) forgetIntent(id,true);
    } else {
      state.inputs={};state.quote=null;state.step=step;
      if (!state.config.creation_enabled) throw new Error('Создание новых трендов временно закрыто.');
      state.editor={type:'photo',title:'',description:'',language:'ru',creator_markup_tokens:Math.max(Number(state.config.min_markup_tokens || 0),state.config.allow_zero_markup===false ? 1 : 0),recipe:{}};
      const model=state.models.find(m=>m.type==='photo' && creationModes(m).length); if (model) chooseModel(model.model_key || model.key);
    }
    renderEditor();
  }
  function field(label,name,value,type='text',extra='') { return `<label class="tw-field"><span>${esc(label)}</span><input name="${attr(name)}" type="${attr(type)}" value="${attr(value)}" ${extra}></label>`; }
  function settingsFields(model) {
    const fields=model?.fields || Object.entries(model?.settings || {}).map(([key,values])=>({key,label:key,type:'select',options:values,default:model.defaults?.[key]}));
    return fields.map(f=>{ const val=state.editor.recipe.settings[f.key] ?? f.default;
      if (f.type==='boolean') return `<label class="tw-checkbox"><input type="checkbox" data-setting="${attr(f.key)}"${checked(val)}><span>${esc(f.label || f.key)}</span></label>`;
      if (f.type==='select' || Array.isArray(f.options)) return `<label class="tw-field"><span>${esc(f.label || f.key)}</span><select data-setting="${attr(f.key)}" data-value-type="${typeof (f.options?.[0]?.value ?? f.options?.[0])}">${(f.options || []).map(o=>{const v=typeof o==='object' ? o.value : o;return `<option value="${attr(v)}"${selected(v,val)}>${esc(typeof o==='object' ? o.label : v)}</option>`;}).join('')}</select></label>`;
      return `<label class="tw-field"><span>${esc(f.label || f.key)}</span><input type="number" data-setting="${attr(f.key)}" value="${attr(val)}"${f.min!=null ? ` min="${attr(f.min)}"` : ''}${f.max!=null ? ` max="${attr(f.max)}"` : ''}></label>`;
    }).join('');
  }
  function renderSubmission() {
    state.view='submitted';
    app.innerHTML=`<section class="tw-editor tw-panel tw-stack tw-submitted"><span class="tw-badge tw-status-moderation">Ожидает проверки</span><h1>Тренд отправлен на модерацию</h1><p>Ожидайте проверки. Статус и решение модератора можно посмотреть в разделе «Мои тренды».</p><div class="tw-actions"><a class="tw-button" href="/trends.html?studio=1">Перейти в мои тренды</a></div></section>`;
    syncFormTask();
  }
  function renderPublished() {
    app.innerHTML=`<section class="tw-editor tw-panel tw-stack tw-submitted"><span class="tw-badge tw-status-published">Опубликован</span><h1>Тренд опубликован</h1><div class="tw-preview">${media(state.editor,true)}</div><p>Тренд появился в каталоге. Статистика доступна в разделе «Мои тренды».</p><div class="tw-actions"><a class="tw-button" href="/trends.html?studio=1">Мои тренды</a><button class="tw-button tw-quiet" data-action="share-editor">Поделиться</button><button class="tw-button tw-quiet" data-action="editor-step" data-step="0">Редактировать</button></div></section>`;
    syncFormTask();
  }
  function pollTestVersion(editor) {
    const target=$('#tw-run-status'),user=state.user;
    const current=()=>state.editor===editor && state.step===3 && state.view==='editor' && state.user===user && target?.isConnected && $('#tw-run-status')===target;
    let count=0;
    const schedule=()=>{if (!current()) return;const timer=setTimeout(()=>{state.polls.delete(timer);tick();},5000);state.polls.add(timer);};
    const tick=async()=>{
      if (!current() || count++>=1440) return;
      if (state.formTask) {schedule();return;}
      try {
        const data=await api(`${CREATOR}/trends/${encodeURIComponent(editor.id)}`);
        if (!current()) return;
        if ((data.version || data.trend?.version)?.status!=='test_running') {await edit(editor.id,3,null,current);return;}
      } catch (error) {if (error.status===401) return;}
      schedule();
    };
    schedule();
  }
  function testReady(e=state.editor) {
    const v=e?.version;
    if (!v?.id || e._testPending || v.status==='test_running' || savedIntent(e.id,true)?.run_id) return false;
    if (String(e.draft_version_id || e.current_version_id || v.id)!==String(v.id)) return false;
    if (e._saved && JSON.stringify(e.recipe)!==JSON.stringify(e._saved.recipe)) return false;
    // An old published preview must never qualify a new draft for publication.
    return ['ready_for_review','rejected','published','hidden'].includes(v.status) && !!(v.preview_asset_id || v.preview_url);
  }
  const authorPreviewHint = 'Готовое превью можно отправить на модерацию';
  function authorPreview(e=state.editor) {
    return e?._authorPreview?.version === e?.draft_version_id ? e?._authorPreview?.file : null;
  }
  function syncTestNavigation() {
    if (state.view && state.view!=='editor') return;
    const ready=testReady() || !!authorPreview();
    document.querySelectorAll('[data-action="editor-step"][data-step="4"], [data-action="editor-next"]').forEach(button=>{
      const needsTest=button.dataset.action==='editor-step' || state.step===3;
      if (needsTest && !ready) {button.disabled=true;button.dataset.locked='true';}
      else {delete button.dataset.locked;if (!state.formTask) button.disabled=false;}
    });
  }
  // Inline decorative icons keep the editor independent of external icon libraries.
  function editorIcon(name) {
    const shapes={
      upload:'<rect x="3" y="4" width="16" height="17" rx="2"/><path d="m3 17 5-5 4 4m3-13h6m-3-3v6"/>',
      file:'<path d="M14 2H5v20h14V7l-5-5Zm0 0v5h5M8 12h8M8 16h8"/>',
      close:'<path d="m6 6 12 12M6 18 18 6"/>',
      expand:'<path d="M14 3h7v7m0-7-8 8M10 21H3v-7m0 7 8-8"/>',
      share:'<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m9 10 6-4M9 14l6 4"/>',
      flag:'<path d="M4 22V3c5-4 10 4 16 0v11c-6 4-11-4-16 0"/>',
      sparkles:'<path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5L12 3ZM20 2v4m-2-2h4"/>',
      back:'<path d="m14 6-6 6 6 6M8 12h12"/>',
      photo:'<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8" cy="8" r="1.5"/><path d="m21 15-5-5L5 21"/>',
      video:'<path d="m3 8 17-4-1-3L2 5l1 3v12h18V8H3Zm3-4 3 3m3-5 3 3M3 12h18"/>',
      play:'<path d="M8 5a1 1 0 0 1 1.5-.85l10 7a1 1 0 0 1 0 1.7l-10 7A1 1 0 0 1 8 19Z"/>',
      check:'<path d="m5 12 4 4L19 6"/>'
    };
    return `<svg class="tw-editor-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${shapes[name] || ''}</svg>`;
  }
  function renderEditor() {
    const e=state.editor,r=e.recipe,m=modelOf(), steps=['Формат','Рецепт','Материалы','Превью','Модерация'];
    if (e.review_pending) {renderSubmission();return;}
    if (state.step===4 && e.status==='published' && !e.draft_version_id && !Object.keys(e.pending_metadata || {}).length) {renderPublished();return;}
    if (e._authorPreview && e._authorPreview.version !== e.draft_version_id) delete e._authorPreview;
    const ready=testReady(e),pending=!!(e._testPending || e.version?.status==='test_running' || savedIntent(e.id,true)?.run_id);
    const meetingDraft = e.id === 'de426c14-c2d8-40d3-a6b3-8eed0bd59d16' &&
      e.version?.id === '631476c7-2f87-4a48-84f1-e89da6f68ba7' && e.version.status === 'test_required';
    const showPreview = ready || (meetingDraft && e.version.preview_asset_id === '7dee39ed-4712-4bb8-bb32-c39b3b088940');
    if (state.step===4 && !ready && !authorPreview(e)) state.step=3;
    let content='';
    if (state.step===0) {
      const video=e.type==='video';
      const titleHint=video ? 'Например, «Оживший постер»' : 'Например, «Космический портрет»';
      const descriptionHint=video ? 'Например, короткий ролик с вашим фото в стиле кинопостера' : 'Например, портрет в скафандре на Марсе по вашему фото';
      content=`<div class="tw-type-options" role="group" aria-label="Формат тренда">
        ${[['photo','Фототренд'],['video','Видеотренд']].map(([v,t])=>`
          <button class="tw-type tw-format-choice tw-format-${v}" type="button" data-action="editor-type" data-type="${v}" aria-pressed="${e.type===v}"${e.id ? ' disabled' : ''}>
            ${editorIcon(v)}<strong>${t}</strong>
            <span class="tw-format-art" aria-hidden="true">${v==='photo' ? '<span class="tw-format-frame"></span><span class="tw-format-frame"></span>' : editorIcon('play')}</span>
            <span class="tw-format-check" aria-hidden="true">${editorIcon('check')}</span>
          </button>`).join('')}
        </div>
        ${field('Название тренда','title',e.title,'text',`maxlength="100" required placeholder="${attr(titleHint)}"`)}
        <label class="tw-field"><span>Что получится у покупателя?</span><textarea name="description" maxlength="2000" rows="3" required placeholder="${attr(descriptionHint)}">${esc(e.description)}</textarea></label>`;
    }
    if (state.step===1) content=`<label class="tw-field"><span>Модель</span><select name="model_key">${state.models.filter(x=>x.type===e.type && (creationModes(x).length || (x.model_key || x.key)===r.model_key)).map(x=>`<option value="${attr(x.model_key || x.key)}"${selected(x.model_key || x.key,r.model_key)}>${esc(x.label || x.title || x.model_key || x.key)}</option>`).join('')}</select></label>${!m ? '<div class="tw-note">Для этого типа пока нет доступных моделей.</div>' : `${recipeModeField(m,r)}<label class="tw-field"><span>Промпт</span><textarea name="prompt" maxlength="10000" required placeholder="Опишите эффект и роль каждого референса…">${esc(r.prompt || '')}</textarea><small>Промпт доступен вам и модерации. Покупатели видят только результат и поля для своих файлов.</small></label>${(m.fields || []).some(f=>f.key==='negative_prompt') ? `<label class="tw-field"><span>Негативный промпт</span><textarea name="negative_prompt">${esc(r.negative_prompt || '')}</textarea></label>` : ''}<div class="tw-two">${settingsFields(m)}</div>`}`;
    if (state.step===2) content=(isTextMode(r.mode) ? '<div class="tw-note">Этот сохранённый рецепт создаёт результат по промпту. Слоты и постоянные референсы в текстовом режиме не используются.</div>' : `<div><h3>Материалы покупателя</h3><p class="tw-muted tw-text-small">Создайте по одному слоту для каждого нужного материала: например, «Ваше лицо» и «Фото одежды». Покупатель загрузит в них свои файлы. Свои фото для пробной генерации вы загрузите на следующем этапе «Тест». Сначала модель получает файлы из слотов, затем постоянные референсы.</p></div><div id="tw-slots" class="tw-stack">${(r.slots || []).map((s,i)=>`<div class="tw-slot" data-slot-editor="${attr(s.id)}"><div class="tw-slot-head"><h3>Слот ${i+1}</h3><button type="button" class="tw-button tw-danger tw-small" data-action="remove-slot" data-id="${attr(s.id)}">Удалить</button></div><div class="tw-two"><label class="tw-field"><span>Название</span><input data-slot-field="title" value="${attr(s.title)}" maxlength="100" required></label><label class="tw-field"><span>Тип файла</span><select data-slot-field="input_type">${(m?.input_types || ['image']).map(t=>`<option value="${t}"${selected(t,s.input_type)}>${t==='image' ? 'Фото' : t==='video' ? 'Видео' : 'Аудио'}</option>`).join('')}</select></label></div><label class="tw-field"><span>Подсказка</span><textarea data-slot-field="instruction" maxlength="500">${esc(s.instruction)}</textarea></label><label class="tw-checkbox"><input type="checkbox" data-slot-field="required"${checked(s.required)}><span>Обязательный материал</span></label><p class="tw-muted tw-text-small">${Number(s.max_files || 1)===1 ? 'Один файл в этом слоте.' : `До ${Number(s.max_files)} файлов в этом слоте.`}</p><details${Number(s.max_files || 1)>1 ? ' open' : ''}><summary>Несколько файлов в одном слоте</summary><p class="tw-muted tw-text-small">Используйте, например, для нескольких ракурсов одного лица. Для разных материалов добавьте отдельные слоты.</p><div class="tw-two"><label class="tw-field"><span>Минимум файлов</span><input type="number" data-slot-field="min_files" min="${s.required ? 1 : 0}" max="${Number(m?.max_references || 0)}" value="${Number(s.min_files ?? (s.required ? 1 : 0))}"></label><label class="tw-field"><span>Максимум файлов</span><input type="number" data-slot-field="max_files" min="1" max="${Number(m?.max_references || 0)}" value="${Number(s.max_files || 1)}"></label></div></details>${slotRuleFields(s,m)}</div>`).join('')}</div><button class="tw-button tw-quiet" type="button" data-action="add-slot"${Number(m?.max_references || 0)===0 ? ' disabled' : ''}>+ Добавить слот</button><div class="tw-slot"><h3>Постоянные референсы</h3><p class="tw-muted tw-text-small">Необязательные материалы автора, которые используются при каждом запуске: например, стиль или фон. Личное фото для пробного запуска загрузите на этапе «Тест» в нужный слот.</p><div class="tw-file-list">${(r.fixed_assets || []).map((a,i)=>`<span class="tw-file-chip">${window.NabexTrendMedia.image(`${API}/assets/${encodeURIComponent(a.asset_id)}`,{alt:`Референс ${i+1}`,variant:"thumb",small:true})}Референс ${i+1}<button type="button" data-action="remove-fixed" data-id="${attr(a.asset_id)}" aria-label="Убрать референс ${i+1}">×</button></span>`).join('')}</div><input type="file" id="tw-fixed-upload" multiple accept="${(m?.input_types || ['image']).map(t=>`${t}/*`).join(',')}" aria-label="Постоянные референсы"${Number(m?.max_references || 0)===0 ? ' disabled' : ''}><small class="tw-muted">Всего постоянных референсов и файлов покупателя: не больше ${Number(m?.max_references || 0)}.</small></div>`) + `${e.type==='video' ? `<div class="tw-slot"><h3>Обложка видео</h3>${safeUrl(e.cover_url) ? `<div class="tw-cover-preview">${window.NabexTrendMedia.image(e.cover_url,{alt:"Обложка",variant:"thumb"})}</div>` : ''}<input id="tw-cover-upload" type="file" accept="image/jpeg,image/png,image/webp" aria-label="Обложка видео"><p class="tw-muted tw-text-small">Для каталога и ссылки на тренд. Сам демонстрационный ролик появится только после генерации.</p>${e.video_cover_asset_id ? '<span class="tw-text-small">✓ Обложка сохранена</span>' : ''}</div>` : ''}`;
    if (state.step===3) content=`<div class="tw-note">Загрузите свои пробные материалы в слоты ниже — так же, как это сделает покупатель. Эти файлы не станут постоянными референсами. Тест оплачивается по базовой цене модели, без авторской наценки.</div><div class="tw-preview">${media({...e,preview_url:showPreview ? (e.version?.preview_url || e.preview_url) : null,preview_asset_id:showPreview ? e.version.preview_asset_id : null},true)}</div>${meetingDraft && !e.version.preview_asset_id ? '<label>Импорт готового MP4 <input type="file" id="tw-meeting-preview" accept="video/mp4"></label>' : ''}${ready ? '<div class="tw-note tw-success">Тест готов. Посмотрите результат выше, затем нажмите «Далее», чтобы перейти к публикации.</div>' : pending ? '' : inputSlots(r.slots,true)}<div id="tw-quote" class="tw-pay">${ready || pending ? '' : '<span class="tw-muted">Уточняем стоимость…</span>'}</div><div id="tw-run-status" aria-live="polite">${ready ? '' : '<div class="tw-note">Дождитесь успешного результата теста. После этого станет доступна кнопка «Далее».</div>'}</div>`;
    const canAttach = e.draft_version_id && !ready && !pending && !e.version?.preview_asset_id;
    if (state.step===3 && canAttach) {
      const accept = e.type === 'video' ? 'video/mp4' : 'image/jpeg,image/png,image/webp';
      content = `<label class="tw-field">Готовое превью для модерации<input type="file" id="tw-author-preview" accept="${accept}"></label>
        <p role="status" id="tw-preview-selection">${authorPreview(e) ? esc(authorPreview(e).name)+' · '+authorPreviewHint : 'Выберите файл и нажмите «Далее». Платный тест для заявки не требуется.'}</p>` + (e._showTest ? content : '<button type="button" class="tw-button tw-quiet" data-action="show-author-test">Перейти к платному тесту</button>');
    }
    if (state.step===4) { const status=e.review_pending ? 'moderation' : e.draft_status || e.version?.status || e.status; const attached=authorPreview(e);
      const ready=testReady(e) || !!attached;
      const notice=attached ? `<div class="tw-note tw-success">${authorPreviewHint}</div>` : `<div>${badge(status)}</div>`;
      const result=attached ? '' : `<div class="tw-preview">${media({...e,preview_url:e.version?.preview_url || e.preview_url},true)}</div>`;
      content=`${notice}${e.rejection_reason || e.moderation_reason || e.version?.rejection_reason ? `<div class="tw-note tw-error">${esc(e.rejection_reason || e.moderation_reason || e.version?.rejection_reason)}</div>` : ''}${result}${field('Ваша наценка, токенов','creator_markup_tokens',e.creator_markup_tokens,'number',`min="${Math.max(Number(state.config.min_markup_tokens || 0),state.config.allow_zero_markup===false ? 1 : 0)}" max="${Number(state.config.max_markup_tokens ?? 10000)}" step="1"`)}<div class="tw-panel tw-stack" id="tw-author-price"><p class="tw-muted">${authorPreview(e) ? 'Готовое превью: '+esc(authorPreview(e).name) : 'Сохраните изменения, чтобы увидеть актуальную стоимость.'}</p></div><div class="tw-note">${e.current_version_id && e.draft_version_id ? 'Опубликованная версия продолжит работать до одобрения новой. Модератор проверит новую версию и её превью.' : 'Первая публикация проходит модерацию. Приложите готовое превью или результат теста текущего рецепта.'}</div><button type="button" class="tw-button" data-action="submit"${ready ? '' : ' disabled'}>Отправить на модерацию</button>${!ready ? '<p class="tw-muted tw-text-small">Для отправки добавьте готовое превью или результат теста.</p>' : ''}`; }
    app.innerHTML=`<div class="tw-editor tw-editor-flow${state.step===0 ? ' tw-format-step' : ''}">
      <div class="tw-editor-heading">
        <a class="tw-editor-home" href="/trends?studio=1" aria-label="Вернуться в мои тренды" title="Мои тренды">${editorIcon('back')}</a>
        <h1>${e.id ? 'Редактировать тренд' : 'Новый тренд'}</h1>
        <span class="tw-step-count">Шаг ${state.step+1} из ${steps.length}</span>
        ${e.id ? '<button class="tw-button tw-quiet tw-small tw-editor-save" type="button" data-action="save-draft">Сохранить</button>' : ''}
      </div>
      <nav class="tw-stepper" aria-label="Этапы создания">
        ${steps.map((s,i)=>`<button class="tw-step" type="button" data-action="editor-step" data-step="${i}" aria-label="Шаг ${i+1}: ${s}"${state.step===i ? ' aria-current="step"' : ''}><span class="tw-step-number" aria-hidden="true">${i+1}</span><span class="tw-step-label">${s}</span></button>`).join('')}
      </nav>
      <section class="tw-panel" aria-labelledby="tw-editor-step-title">
        <div class="tw-step-title"><h2 id="tw-editor-step-title">${state.step===0 ? 'Какой тренд создадим?' : steps[state.step]}</h2></div>
        <form id="tw-editor-form" class="tw-stack">${content}</form>
        <div id="tw-form-progress" class="tw-note" role="status" hidden></div>
        <div class="tw-editor-footer">
          ${state.step>0 ? '<button class="tw-button tw-quiet" type="button" data-action="editor-back">Назад</button>' : ''}
          ${state.step<4 ? `<button class="tw-button" type="button" data-action="editor-next">${state.step===0 ? 'К настройке рецепта' : 'Далее'}</button>` : '<button class="tw-button tw-quiet" type="button" data-action="save-draft">Сохранить изменения</button>'}
        </div>
      </section>
    </div>`;
    syncFormTask();
    syncTestNavigation();
    if (state.step===3 && e.id && pending) {
      $('#tw-run-status').innerHTML='<div class="tw-note">Генерация выполняется. Дождитесь результата здесь — после завершения появится превью и станет доступна кнопка «Далее».</div><button class="tw-button tw-quiet tw-small" data-action="refresh-test">Проверить результат</button>';
      if (savedIntent(e.id,true)) resumeIntent(e,true).catch(error=>toast(error.message,true));
      else pollTestVersion(e);
    }
    if (state.step===3 && e.id && !ready && !pending && (!canAttach || e._showTest)) updateQuote(true).then(current=>current && resumeIntent(e,true)).catch(error=>toast(error.message,true));
    if (state.step===4 && e.id && !authorPreview(e)) {const priceTarget=$('#tw-author-price');api(`${API}/${encodeURIComponent(e.id)}/quote`,{test:true}).then(q=>{if (priceTarget?.isConnected && $('#tw-author-price')===priceTarget && state.editor===e) priceTarget.innerHTML=priceLines(q);}).catch(()=>{});}
  }
  function slotRuleFields(slot,model) {
    const rules=slot.validation_json || {};
    return `<details><summary>Требования к файлам</summary><div class="tw-spacer"></div><div class="tw-inline-fields"><label class="tw-field"><span>Максимальный размер, МБ</span><input type="number" data-slot-rule="max_bytes" min="1" max="${Number(model?.max_input_bytes || 10485760)/1048576}" step="1" value="${rules.max_bytes ? rules.max_bytes/1048576 : ''}" placeholder="До ${Number(model?.max_input_bytes || 10485760)/1048576}"></label>${[['min_width','Мин. ширина, px'],['min_height','Мин. высота, px'],['max_width','Макс. ширина, px'],['max_height','Макс. высота, px']].map(([key,label])=>`<label class="tw-field"><span>${label}</span><input type="number" data-slot-rule="${key}" min="1" max="30000" step="1" value="${attr(rules[key] || '')}" placeholder="Без ограничения"></label>`).join('')}</div></details>`;
  }
  function modeLabel(v) { return ({image:'Фото',video:'Видео',text_to_image:'Text → Image',image_to_image:'Image → Image',text_to_video:'Text → Video',image_to_video:'Image → Video',reference_to_video:'Reference → Video',t2i:'Text → Image',i2i:'Image → Image',t2v:'Text → Video',i2v:'Image → Video',reference:'Reference',omni_reference:'Omni Reference'})[v] || v; }
  function captureEditor() {
    if (!state.editor) return; const e=state.editor,r=e.recipe, form=$('#tw-editor-form'); if (!form) return;
    for (const name of ['title','description','language']) { const el=form.elements.namedItem(name); if (el) e[name]=el.value.trim(); }
    if (form.elements.namedItem('creator_markup_tokens')) e.creator_markup_tokens=Number(form.elements.namedItem('creator_markup_tokens').value);
    for (const name of ['mode','prompt','negative_prompt']) { const el=form.elements.namedItem(name); if (el) r[name]=el.value; }
    form.querySelectorAll('[data-setting]').forEach(el=>{ r.settings[el.dataset.setting] = el.type==='checkbox' ? el.checked : el.type==='number' || el.dataset.valueType==='number' ? Number(el.value) : el.dataset.valueType==='boolean' ? el.value==='true' : el.value; });
    form.querySelectorAll('[data-slot-editor]').forEach(el=>{ const slot=r.slots.find(s=>s.id===el.dataset.slotEditor); if (!slot) return; el.querySelectorAll('[data-slot-field]').forEach(input=>{slot[input.dataset.slotField]=input.type==='checkbox' ? input.checked : input.type==='number' ? Number(input.value) : input.value;}); el.querySelectorAll('[data-slot-rule]').forEach(input=>{slot.validation_json=slot.validation_json || {};if(!input.value)delete slot.validation_json[input.dataset.slotRule];else slot.validation_json[input.dataset.slotRule]=Number(input.value)*(input.dataset.slotRule==='max_bytes' ? 1048576 : 1);}); });
    r.slots?.forEach((s,i)=>{s.position=i;s.provider_mapping='references';});
    r.fixed_assets?.forEach((a,i)=>{a.position=i;a.provider_mapping='references';});
  }
  function validateEditor() {
    const e=state.editor,r=e.recipe,m=modelOf();
    if (!e.title) throw new Error('Введите название тренда.');
    if (!e.description?.trim()) throw new Error('Добавьте короткое описание эффекта.');
    if (!m) throw new Error('Выберите доступную модель.');
    if (!r.prompt?.trim()) throw new Error('Заполните промпт на этапе «Рецепт».');
    if (!unchangedRecipe(e)) {
      if (isTextMode(r.mode)) throw new Error('Выберите режим с изображениями или референсами для нового рецепта.');
      if (!hasBuyerSlot(r)) throw new Error('Добавьте хотя бы один обязательный слот для материала покупателя.');
    }
    const max=Number(m.max_references || 0); const total=(r.fixed_assets || []).length+(r.slots || []).reduce((v,s)=>v+Number(s.max_files || 1),0);
    if (total>max) throw new Error(`Эта модель поддерживает до ${max} референсов. Уменьшите количество файлов или слотов.`);
    for (const s of r.slots || []) if (!s.title?.trim() || s.min_files<0 || s.max_files<1 || s.max_files<s.min_files || s.required && s.min_files<1) throw new Error('Проверьте названия и ограничения слотов. У обязательного слота минимум один файл.');
  }
  function editorSnapshot(e) {return JSON.parse(JSON.stringify({title:e.title,description:e.description || '',language:e.language || 'ru',creator_markup_tokens:e.creator_markup_tokens,video_cover_asset_id:e.video_cover_asset_id || null,recipe:e.recipe}));}
  async function saveDraft(silent=false) {
    captureEditor(); const e=state.editor;
    const payload={revision:e.revision,type:e.type,...editorSnapshot(e)};
    if (!e.id || !e._saved || JSON.stringify(payload.recipe)!==JSON.stringify(e._saved.recipe)) validateEditor();
    if (!e.title?.trim()) throw new Error('Введите название тренда.');
    if (e.id && e._saved) for (const key of Object.keys(e._saved)) if (JSON.stringify(payload[key])===JSON.stringify(e._saved[key])) delete payload[key];
    if (e.id && e._saved && !Object.keys(payload).some(k=>!['revision','type'].includes(k))) {if (!silent) toast('Изменения сохранены.');return e;}
    const data=await api(`${CREATOR}/trends${e.id ? `/${encodeURIComponent(e.id)}` : ''}`,payload,e.id ? 'PATCH' : 'POST');
    const saved=data.trend || data; const version=data.version || saved.version || {}; const previousRecipe=e.recipe;
    Object.assign(e,saved); if (version.id) e.version=version;
    const savedRecipe=data.recipe || version.recipe || version.recipe_json || previousRecipe;
    e.recipe=JSON.parse(JSON.stringify({...savedRecipe,slots:data.slots || version.slots || savedRecipe.slots || previousRecipe.slots || [],fixed_assets:data.fixed_assets || version.fixed_assets || savedRecipe.fixed_assets || previousRecipe.fixed_assets || []}));
    if (data.revision != null) e.revision=data.revision;
    if (saved.pending_metadata) Object.assign(e,saved.pending_metadata);
    e._saved=editorSnapshot(e);
    if (e.id) history.replaceState({},'',`/trends?edit=${encodeURIComponent(e.id)}`);
    if (!silent) toast('Тренд сохранён.'); return e;
  }
  async function changeStep(next) {
    requireIdleForm();
    if (state.busy) throw new Error('Дождитесь подтверждения запуска генерации.');
    if (next===state.step) return;
    const form=$('#tw-editor-form');if(next>state.step && form && !form.reportValidity())return;
    return withFormTask('Сохраняем…',async () => {
    captureEditor();
    if (next>0 && !state.editor.title) throw new Error('Сначала введите название тренда.');
    if (next>=2) await saveDraft(true);
    if (next>=4 && !testReady() && !authorPreview()) {syncTestNavigation();throw new Error('Добавьте готовое превью или дождитесь результата теста.');}
    if (next!==state.step) state.inputs={}; state.quote=null; state.step=Math.max(0,Math.min(4,next));renderEditor();
    });
  }
  async function uploadEditor(input,fixed) {
    const files=[...input.files]; if (!files.length) return;
    if (fixed && isTextMode(state.editor.recipe.mode)) throw new Error('Текстовый режим не использует референсы.');
    return withFormTask('Загружаем и сохраняем…',async () => {
    const cleanup=showSelectedFiles(input,files);
    try {
      await saveDraft(true);
      const e=state.editor,m=modelOf(); const total=(e.recipe.fixed_assets || []).length+(e.recipe.slots || []).reduce((s,x)=>s+Number(x.max_files || 1),0)+files.length;
      if (fixed && total>Number(m.max_references || 0)) throw new Error('Превышено допустимое число референсов модели.');
      for (const file of files) {
        const type=file.type.split('/')[0]; if (!(fixed ? m.input_types : ['image']).includes(type)) throw new Error('Этот тип файла не поддерживается.');
        const result=await upload(file,fixed ? 'fixed' : 'cover',e,type,e.version?.id || e.draft_version_id || e.current_version_id);
        if (fixed) e.recipe.fixed_assets.push({asset_id:result.id || result.asset?.id,position:e.recipe.fixed_assets.length,provider_mapping:'references'});
        else {e.video_cover_asset_id=result.id || result.asset?.id;e.cover_url=result.url || result.cover_url || result.asset?.url || '';}
      }
      await saveDraft(true); renderEditor(); toast(fixed ? 'Постоянные референсы сохранены.' : 'Обложка сохранена.');
    } finally { input.value=''; cleanup(); }
    });
  }
  async function stats(id) {
    const data=await api(`${CREATOR}/trends/${encodeURIComponent(id)}/stats`);const s=data.stats || data;
    const days=list(data.days || data.daily); const sources=list(data.sources || data.traffic);
    showDialog(`<h2>Статистика тренда</h2><div class="tw-money-grid">${metric('Просмотры',n(s.views))}${metric('Уникальные просмотры',n(s.unique_views))}${metric('Лайки',n(s.likes ?? s.likes_count))}${metric('Успешные создания',n(s.successful_runs ?? s.successful_generations))}${metric('Ошибки генерации',n(s.failed_runs ?? s.failed_generations))}${metric('Созданий на 100 просмотров',`${Number(s.conversion || 0).toLocaleString('ru-RU',{maximumFractionDigits:2})}`)}${metric('Доход',rub(s.earned_kopecks))}${metric('На удержании',rub(s.pending_kopecks))}${metric('Прошло удержание',rub(s.available_earned_kopecks ?? s.available_kopecks))}</div>${days.length ? `<div class="tw-spacer"></div><h3>По дням</h3>${table(['Дата','Просмотры','Создания','Доход'],days.map(d=>[esc(d.day || d.date),n(d.views),n(d.successful_runs ?? d.successful_generations),d.earned_kopecks == null ? '—' : rub(d.earned_kopecks)]))}` : '<div class="tw-spacer"></div><p class="tw-muted">Дневная статистика появится после первых посещений.</p>'}${sources.length ? `<div class="tw-spacer"></div><h3>Источники переходов</h3>${table(['Источник','Переходы'],sources.map(s=>[esc(s.source || 'direct'),n(s.views || s.count)]))}` : ''}`);
  }
  function table(headers,rows) { return `<div class="tw-table-wrap"><table class="tw-table"><thead><tr>${headers.map(h=>`<th scope="col">${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows.length ? rows.map(row=>`<tr>${row.map(c=>`<td>${c}</td>`).join('')}</tr>`).join('') : `<tr><td colspan="${headers.length}">Пока нет операций</td></tr>`}</tbody></table></div>`; }
  async function wallet() {
    if (!needAuth()) return;
    const results=await Promise.all([api(`${CREATOR}/wallet`),api(`${CREATOR}/ledger`),api(`${CREATOR}/payouts`)]);
    const data=results[0],w=data.wallet || data;
    showDialog(`<h2>Кошелёк автора</h2><div class="tw-money-grid">${metric('На удержании',rub(w.pending_kopecks))}${metric('Доступно',rub(w.available_kopecks))}${metric('Выплачено',rub(w.paid_kopecks))}${metric('В выплатах',rub(w.reserved_kopecks || w.payout_pending_kopecks))}</div><div class="tw-spacer"></div>${w.balance_frozen || w.payouts_frozen ? '<div class="tw-note">Выплаты временно приостановлены. Обратитесь в поддержку.</div>' : ''}${state.config.payouts_enabled ? `<form id="tw-payout-form" class="tw-stack"><label class="tw-field"><span>Сумма вывода, ₽</span><input name="amount" type="number" min="${Number(state.config.min_payout_kopecks || 0)/100}" max="${Number(w.available_kopecks || 0)/100}" step="0.01" required><small>Минимум ${rub(state.config.min_payout_kopecks)}.</small></label><label class="tw-field"><span>Реквизиты для выплаты</span><textarea name="details" maxlength="2000" required placeholder="Укажите реквизиты по условиям работы с авторами"></textarea></label><button class="tw-button"${w.balance_frozen || w.payouts_frozen ? ' disabled' : ''}>Запросить вывод</button></form>` : '<div class="tw-note">Вывод средств пока закрыт. Доступность выплат будет объявлена отдельно.</div>'}<div class="tw-spacer"></div><h3>История выплат</h3>${table(['Дата','Сумма','Статус','Действие'],list(results[2]).map(p=>[when(p.created_at),rub(p.amount_kopecks),badge(p.status),p.status==='pending' ? `<button class="tw-button tw-quiet tw-small" data-action="cancel-payout" data-id="${attr(p.id)}">Отменить</button>` : '—']))}<div class="tw-spacer"></div><h3>Движение авторских средств</h3>${table(['Дата','Операция','Сумма'],list(results[1]).map(l=>[when(l.created_at),esc(ledgerLabel(l.operation_type || l.kind || l.type)),rub(l.amount_kopecks ?? l.delta_kopecks)]))}`);
  }
  function ledgerLabel(v) { return ({reward_pending:'Доход на удержании',reward_released:'Доход доступен',reward_reversed:'Доход отменён',manual_adjustment:'Корректировка',payout_requested:'Запрос выплаты',payout_paid:'Выплата',payout_rejected:'Выплата отклонена',chargeback_adjustment:'Корректировка возврата'})[v] || v || 'Операция'; }
  async function share(item) {
    const shared=new URL(trendUrl(item),location.origin);if(creatorId(item))shared.searchParams.set('ref',String(creatorId(item)));const url=shared.href;
    showDialog(`<h2>Поделиться трендом</h2><p>${esc(item.title || 'Тренд Nabex')}</p><div class="tw-spacer"></div><input id="tw-share-url" value="${attr(url)}" readonly aria-label="Ссылка на тренд"><div class="tw-spacer"></div><div class="tw-actions"><button class="tw-button" data-action="copy-share">Скопировать ссылку</button><a class="tw-button tw-quiet" target="_blank" rel="noopener noreferrer" href="https://t.me/share/url?url=${encodeURIComponent(url)}&text=${encodeURIComponent(item.title || '')}">Telegram</a><a class="tw-button tw-quiet" target="_blank" rel="noopener noreferrer" href="https://vk.com/share.php?url=${encodeURIComponent(url)}">VK</a></div>`);
  }
  function deleteDialog(id) { showDialog(`<h2>Удалить тренд?</h2><p>Он исчезнет из каталога, а новые запуски станут недоступны. Это действие нельзя отменить.</p><div class="tw-spacer"></div><p class="tw-muted">Уже оплаченные генерации завершатся. Результаты покупателей и ваш заработок сохранятся.</p><div class="tw-spacer"></div><div class="tw-actions"><button class="tw-button tw-danger" data-action="confirm-delete" data-id="${attr(id)}">Удалить тренд</button><button class="tw-button tw-quiet" data-action="close-dialog">Отмена</button></div>`); }
  async function navigateCatalog(key, value) {
    const params = new URLSearchParams(location.search);
    if (key === 'type' && value !== 'photo') {
      params.delete('collection');
      params.delete('launchable');
    }
    if ((key === 'collection' || key === 'launchable') && value) params.set('type', 'photo');
    if (value) params.set(key, value);
    else params.delete(key);
    // Older iOS WebViews support serialization but do not expose URLSearchParams.size.
    const query = params.toString();
    history.pushState({}, '', (query ? `/trends?${query}` : '/trends') + pendingTelegramHash());
    await route();
  }
  async function action(button) {
    const name=button.dataset.action,id=button.dataset.id;
    if (name==='close-dialog') {dialog.close();return;}
    requireIdleForm();
    if (name==='remove-buyer-file') {
      if (state.busy || $('#tw-generate')?.dataset.locked==='true') throw new Error('Дождитесь завершения текущего запуска.');
      const slotId=button.dataset.slotId,index=Number(button.dataset.index),files=state.inputs[slotId] || [],previews=buyerFilePreviews.get(slotId) || [];
      if (!Number.isInteger(index) || index<0 || index>=files.length) return;
      files.splice(index,1);const removed=previews.splice(index,1)[0];if(removed?.url)URL.revokeObjectURL(removed.url);
      renderBuyerFiles(slotId);syncBuyerControls();return;
    }
    if (name==='filter-type') return navigateCatalog('type',button.dataset.type);
    if (name === 'filter-collection') return navigateCatalog('collection', button.getAttribute('aria-pressed') === 'true' ? '' : button.dataset.collection);
    if (name === 'filter-launchable') return navigateCatalog('launchable', button.getAttribute('aria-pressed') === 'true' ? '' : '1');
    if (name==='load-more') {
      try {
        return await catalog(true);
      } catch (error) {
        if (isTemporaryReadFailure(error) && button.isConnected) button.textContent = 'Повторить';
        throw error;
      }
    }
    if (name==='resume-run' || name==='resume-test') return resumeIntent(name==='resume-test' ? state.editor : state.detail,name==='resume-test');
    if (name==='run' || name==='test-run') return run(name==='test-run');
    if (name==='new-run') {releaseBuyerPreviews();state.inputs={};document.querySelectorAll('input[data-slot]').forEach(i=>{i.value='';const el=$(`#tw-slot-${CSS.escape(i.dataset.slot)}`);if(el)el.textContent='';if(i.dataset.test!=='true')renderBuyerFiles(i.dataset.slot);});await updateQuote(false);$('#tw-run-status').innerHTML='';return;}
    if (name==='card-like') return cardLike(button,id);
    if (name==='switch-telegram-account') {
      if (!telegramAccountConflict || switchingTelegramAccount) return;
      switchingTelegramAccount = true;
      try {
        const result = await timedApi('/api/workspace/logout', undefined, 'POST', 12000);
        if (result.ok !== true) throw new Error('Не удалось выйти из текущего аккаунта. Попробуйте ещё раз.');
        setTelegramSession('');
        try {
          for (const key of ['astrabot:authToken', 'astrabot:me', 'astrabot:partnerState']) localStorage.removeItem(key);
        } catch {}
        await checkWorkshopAccount();
        if (dialog.open) dialog.close();
        return await route();
      } finally {
        switchingTelegramAccount = false;
      }
    }
    if (name==='retry-account') {
      button.textContent = 'Проверяем вход…';
      await checkWorkshopAccount();
      if (dialog.open) dialog.close();
      return route();
    }
    if (name==='retry-boot') return boot().catch(bootError);
    if (name==='retry-liked' || name==='retry-public-page') return route();
    if (name==='like') return detailLike(button);
    if (name==='share-detail') return share(state.detail);
    if (name==='share') return share(state.items.find(i=>String(i.id)===String(id)) || {id});
    if (name==='copy-share') {const el=$('#tw-share-url');try{await navigator.clipboard.writeText(el.value);toast('Ссылка скопирована.');}catch{el.select();toast('Выделите и скопируйте ссылку.');}return;}
    if (name==='report') {if(!needAuth())return;showDialog('<h2>Пожаловаться на тренд</h2><form id="tw-report-form" class="tw-stack"><label class="tw-field"><span>Причина</span><select name="category"><option value="misleading">Результат вводит в заблуждение</option><option value="rights">Нарушение прав</option><option value="unsafe">Недопустимое содержание</option><option value="spam">Спам</option><option value="other">Другая причина</option></select></label><label class="tw-field"><span>Комментарий</span><textarea name="comment" maxlength="2000" required></textarea></label><button class="tw-button">Отправить жалобу</button></form>');return;}
    if (name==='share-editor') return share(state.editor);
    if (name==='refresh-studio') return studio();
    if (name==='wallet') return wallet();
    if (name==='cancel-payout') {await api(`${CREATOR}/payouts/${encodeURIComponent(id)}/cancel`,{});toast('Запрос на выплату отменён.');return wallet();}
    if (name==='stats') return stats(id);
    if (name==='delete') return deleteDialog(id);
    if (name==='confirm-delete') {await api(`${CREATOR}/trends/${encodeURIComponent(id)}`,undefined,'DELETE');dialog.close();toast('Тренд удалён.');return studio();}
    if (name==='restore') {const item=state.items.find(i=>String(i.id)===String(id));await api(`${CREATOR}/trends/${encodeURIComponent(id)}/restore`,{revision:item?.revision});toast('Тренд снова опубликован.');return studio();}
    if (name==='hide') {await api(`${CREATOR}/trends/${encodeURIComponent(id)}/hide`,{});toast('Тренд скрыт.');return studio();}
    if (name==='editor-type') {captureEditor();state.editor.type=button.dataset.type;const m=state.models.find(m=>m.type===state.editor.type && creationModes(m).length);if(m)chooseModel(m.model_key || m.key);else state.editor.recipe={settings:{},slots:[],fixed_assets:[],prompt:''};return renderEditor();}
    if (name==='show-author-test') {
      delete state.editor._authorPreview;
      state.editor._showTest = true;
      return renderEditor();
    }
    if (name==='refresh-test') return edit(state.editor.id,3);
    if (name==='editor-next') return changeStep(state.step+1);
    if (name==='editor-back') return changeStep(state.step-1);
    if (name==='editor-step') return changeStep(Number(button.dataset.step));
    if (name==='save-draft') return withFormTask('Сохраняем…',async () => {await saveDraft();return renderEditor();});
    if (name==='add-slot') {captureEditor();if(isTextMode(state.editor.recipe.mode))throw new Error('Текстовый режим не использует материалы.');const r=state.editor.recipe,max=Number(modelOf()?.max_references || 0);if(r.slots.length+(r.fixed_assets || []).length>=max)throw new Error('Достигнуто максимальное количество референсов модели.');r.slots.push({...defaultSlot(),position:r.slots.length});return renderEditor();}
    if (name==='remove-slot') {captureEditor();state.editor.recipe.slots=state.editor.recipe.slots.filter(s=>s.id!==id);return renderEditor();}
    if (name==='remove-fixed') {captureEditor();state.editor.recipe.fixed_assets=state.editor.recipe.fixed_assets.filter(s=>s.asset_id!==id);return renderEditor();}
    if (name==='submit') return withFormTask('Отправляем на модерацию…',async () => {
      await saveDraft(true);
      const draft = state.editor;
      const base = `${CREATOR}/trends/${encodeURIComponent(draft.id)}`;
      let data;
      if (draft._authorPreview) {
        const file = authorPreview(draft);
        if (!file) throw new Error('Рецепт изменился. Выберите превью для текущей версии.');
        const form = new FormData();
        form.append('file',file);
        form.append('version_id',draft.draft_version_id);
        form.append('revision',String(draft.revision));
        data = await api(base + '/submit-preview',form);
      } else {
        data = await api(base + '/submit',{revision:draft.revision});
      }
      Object.assign(state.editor,data.trend || data,{review_pending:true});
      state.polls.forEach(clearTimeout);state.polls.clear();
      renderSubmission();
    });
  }
  document.addEventListener('click',async event=>{if(state.formTask && event.target.closest('a[href]')){event.preventDefault();toast('Дождитесь завершения загрузки и сохранения файлов.');return;}const button=event.target.closest('[data-action]');if(!button || button.disabled)return;event.preventDefault();button.disabled=true;try{await action(button);}catch(error){toast(error.message,true);}finally{if(button.isConnected && button.dataset.locked!=='true' && !state.formTask)button.disabled=false;syncTestNavigation();syncBuyerControls();}});
  function buyerDropTarget(event) {return event.target.closest?.('.tw-trend-page .tw-buyer-drop');}
  document.addEventListener('dragover',event=>{const drop=buyerDropTarget(event);if(!drop)return;event.preventDefault();if(!drop.querySelector('input').disabled)drop.classList.add('tw-drag-over');});
  document.addEventListener('dragleave',event=>{buyerDropTarget(event)?.classList.remove('tw-drag-over');});
  document.addEventListener('drop',async event=>{
    const drop=buyerDropTarget(event);if(!drop)return;event.preventDefault();drop.classList.remove('tw-drag-over');
    const input=drop.querySelector('input');if(input.disabled)return;
    try {await slotUpload(input,[...(event.dataTransfer?.files || [])]);}catch(error){toast(error.message,true);}finally{syncBuyerControls();}
  });
  document.addEventListener('change',async event=>{const input=event.target;try{
    requireIdleForm();
    if(input.id==='tw-sort')await navigateCatalog('sort',input.value);
    if(input.dataset.slotField==='required'){const minimum=input.closest('[data-slot-editor]').querySelector('[data-slot-field="min_files"]');minimum.min=input.checked?'1':'0';minimum.value=input.checked?Math.max(1,Number(minimum.value)):0;}
    if(input.dataset.slot)await slotUpload(input);
    if (input.id === 'tw-author-preview') {
      const e = state.editor;
      const file = input.files?.[0];
      if (file && e._showTest) e._showTest = false;
      e._authorPreview = file ? {version:e.draft_version_id,file} : null;
      $('#tw-preview-selection').textContent = file ? file.name+' · '+authorPreviewHint : 'Выберите превью.';
      syncTestNavigation();
      return;
    }
    if (input.id === 'tw-meeting-preview' && input.files?.length) {
      const draft = state.editor;
      const data = new FormData();
      data.append('file', input.files[0]);
      input.disabled = true;
      try {
        await api(`${API}/${draft.id}/versions/${draft.version.id}/meeting-preview`, data);
        location.reload();
      } finally {
        input.disabled = false;
      }
      return;
    }
    if(input.id==='tw-fixed-upload' || input.id==='tw-cover-upload')await uploadEditor(input,input.id==='tw-fixed-upload');
    if(input.name==='model_key'){const previous=state.editor.recipe.model_key;if((state.editor.recipe.prompt || state.editor.recipe.fixed_assets?.length) && !window.confirm('Смена модели сбросит параметры, слоты и выбранные референсы этого черновика. Продолжить?')){input.value=previous;return;}captureEditor();chooseModel(input.value);renderEditor();}
    if(input.name==='mode'){const r=state.editor.recipe,next=input.value,previous=r.mode;if(!creationModes(modelOf()).includes(next)){input.value=previous;throw new Error('Выберите режим с материалами покупателя.');}r.mode=next;if(!r.slots?.length)r.slots=[defaultSlot()];}
    if(input.id==='tw-own-status'){const values=state.items.filter(i=>!input.value || creatorStatus(i)===input.value);$('#tw-own-list').innerHTML=values.length ? `<div class="tw-grid">${values.map(i=>card(i,true)).join('')}</div>` : '<div class="tw-empty">Трендов с этим статусом нет.</div>';}
  }catch(error){toast(error.message,true);}});
  document.addEventListener('submit', event => {
    if (!event.target.hasAttribute('data-workshop-legal-consent')) return;
    event.preventDefault();
    void acceptWorkshopLegalConsent(event.target);
  });
  document.addEventListener('submit',async event=>{const form=event.target;if(!['tw-search','tw-report-form','tw-payout-form','tw-editor-form'].includes(form.id))return;event.preventDefault();const button=form.querySelector('button[type="submit"],button:not([type])');if(button?.disabled)return;if(button)button.disabled=true;try{
    if(form.id==='tw-search')await navigateCatalog('q',form.elements.q.value.trim());
    if(form.id==='tw-report-form'){await api(`${API}/${encodeURIComponent(state.detail.id)}/reports`,{category:form.elements.category.value,comment:form.elements.comment.value});dialog.close();toast('Жалоба отправлена на рассмотрение.');}
    if(form.id==='tw-payout-form'){const amountText=form.elements.amount.value;if(!/^\d+(\.\d{1,2})?$/.test(amountText))throw new Error('Введите сумму с точностью до копейки.');const [major,minor='']=amountText.split('.');const amount=Number(major)*100+Number(minor.padEnd(2,'0'));if(!Number.isSafeInteger(amount) || amount<1)throw new Error('Проверьте сумму выплаты.');const details=form.elements.details.value.trim(),payoutKey=intentKey({id:'payout:'+String(state.user.id || state.user.workspace_user_id || '')},{quote_id:String(amount)},{details});await api(`${CREATOR}/payouts`,{amount_kopecks:amount,payout_details:details,idempotency_key:payoutKey});forgetIntent('payout:'+String(state.user.id || state.user.workspace_user_id || ''));toast('Запрос на вывод создан.');await wallet();}
  }catch(error){toast(error.message,true);}finally{if(button?.isConnected)button.disabled=false;}});
  dialog.addEventListener('click',event=>{if(event.target===dialog){const r=dialog.getBoundingClientRect();if(event.clientX<r.left || event.clientX>r.right || event.clientY<r.top || event.clientY>r.bottom)dialog.close();}});
  $('[data-nav="studio"]')?.addEventListener('click', async event => {
    const hash = pendingTelegramHash();
    if (!hash) return;
    event.preventDefault();
    history.pushState({}, '', '/trends?studio=1' + hash);
    await accountReady;
    await route().catch(bootError);
  });
  $('#tw-account')?.addEventListener('click', event => {
    if (!telegramAccountConflict) return;
    event.preventDefault();
    showDialog(accountErrorContent());
  });
  window.addEventListener('popstate',()=>route().catch(errorPanel));
  let studioRefresh = null, lastStudioRefresh = 0;
  function refreshStudioOnReturn() {
    if (document.hidden || state.view!=='studio' || dialog.open || state.formTask || studioRefresh || Date.now()-lastStudioRefresh<1500) return;
    lastStudioRefresh=Date.now();
    studioRefresh=studio().catch(e=>toast(e.message,true)).finally(()=>{studioRefresh=null;});
    return studioRefresh;
  }
  window.addEventListener('focus',refreshStudioOnReturn);
  document.addEventListener('visibilitychange',refreshStudioOnReturn);
  async function route() {
    releaseBuyerPreviews();
    if(location.pathname.replace(/\/$/,'')==='/trends' && new URLSearchParams(location.search).has('liked')){
      app.setAttribute('aria-busy', 'true');
      try {
        await likedPage();
      } catch (error) {
        if (!isTemporaryReadFailure(error)) throw error;
        app.innerHTML = '<h1>Понравившиеся</h1><div class="tw-empty"><h2>Не удалось загрузить</h2><button type="button" class="tw-button" data-action="retry-liked">Повторить</button></div>';
      } finally {
        app.setAttribute('aria-busy', 'false');
      }
      return;
    }
    state.polls.forEach(clearTimeout);state.polls.clear(); app.setAttribute('aria-busy','true');
    const p = new URLSearchParams(location.search), slug = detailSlug();
    const authorPage = !slug && !p.has('creator') && ['create', 'edit', 'studio'].some(key => p.has(key));
    try {
      if (authorPage && accountCheckFailed) authorAccountError();
      else if (slug) await detail(slug);
      else if (p.has('creator')) await creatorProfile(p.get('creator'));
      else if (p.has('create')) await edit();
      else if (p.has('edit')) await edit(p.get('edit'));
      else if (p.has('studio')) await studio();
      else await catalog();
    } catch (error) {
      if (slug && detailSlug() !== slug) return;
      if (!isTemporaryReadFailure(error)) throw error;
      errorPanel(error, true);
    } finally {
      app.setAttribute('aria-busy','false');
    }
  }
  async function workshopAccount() {
    const launch = new URLSearchParams(location.hash.slice(1));
    // A copied launch URL in a regular browser must not sign that browser in.
    const initData = nativeTelegram && launch.has('tgWebAppPlatform') && launch.get('tgWebAppData');
    if (initData && initData !== exchangedTelegramLaunch) {
      setTelegramSession('');
      const login = await timedApi(telegramAuthPath, {init_data: initData}, 'POST', 12000);
      if (login.access_token) setTelegramSession(login.access_token);
      exchangedTelegramLaunch = initData;
    }
    const account = await publicRead('/api/workspace/me', 8000, 3);
    if (initData) {
      launch.delete('tgWebAppData');
      history.replaceState(history.state, '', location.pathname + location.search + '#' + launch);
      exchangedTelegramLaunch = null;
    }
    return account;
  }
  function checkWorkshopAccount() {
    accountReady = workshopAccount().then(result => {
      accountCheckFailed = false;
      accountCheckMessage = '';
      telegramAccountConflict = false;
      state.user = result.user || result.account || null;
      $('#tw-account').textContent = state.user ? 'Мой Nabex' : 'Войти';
      if (!state.user) return;
      if (state.view === 'detail' && state.detail?.available !== false && state.detail?.generation_paused !== true && state.detail?.generation_allowed !== false && $('#tw-generate')) {
        updateQuote(false).then(current => current && resumeIntent(state.detail, false)).catch(error => toast(error.message, true));
      }
    }, error => {
      state.user = null;
      const pendingTelegramLaunch = Boolean(pendingTelegramHash());
      telegramAccountConflict = error.telegramAccountConflict === true;
      accountCheckFailed = error.status !== 401 || pendingTelegramLaunch;
      accountCheckMessage = isTemporaryReadFailure(error) ? 'Связь с Nabex временно недоступна.' : error.message;
      if (pendingTelegramLaunch && !telegramAccountConflict) toast(error.message, true);
      $('#tw-account').textContent = telegramAccountConflict ? 'Сменить аккаунт' : accountCheckFailed ? 'Открыть Nabex' : 'Войти';
    });
    return accountReady;
  }
  function bootError(error) {
    app.setAttribute('aria-busy', 'false');
    errorPanel(error, isTemporaryReadFailure(error), 'retry-boot');
  }
  async function boot() {
    const nav=$('[data-nav="catalog"]');
    if(nav && !$('[data-nav="liked"]')){
      nav.parentElement.style.flexWrap='wrap';
      nav.insertAdjacentHTML('afterend','<a href="/trends?liked=1" data-nav="liked">Понравившиеся</a>');
    }
    const account = accountReady && !accountCheckFailed ? accountReady : checkWorkshopAccount();
    // The detail endpoint already enforces marketplace access and publication.
    if (detailSlug()) {
      await route();
      return;
    }
    const params = new URLSearchParams(location.search);
    if (params.has('studio') && !['create', 'edit', 'creator', 'liked'].some(key => params.has(key))) {
      await account;
      await route();
      return;
    }
    const needsAccount = ['create', 'edit', 'studio'].some(key => params.has(key));
    if (!needsAccount && !params.has('creator')) {
      // The catalog endpoint enforces the marketplace gate. Config supplies only optional controls here.
      void account.then(() => publicRead(`${API}/config`)).then(config => {
        state.config = config;
        const create = $('#tw-catalog-create');
        if (create) create.hidden = !(config.marketplace_enabled && config.creation_enabled);
      }, () => {});
      await route();
      return;
    }
    // On production, creation_enabled is scoped to the authenticated account.
    if (needsAccount) await account;
    state.config = await publicRead(`${API}/config`, 8000, 3);
    if (!state.config.marketplace_enabled) { workshopClosed(); return; }
    await route();
  }
  boot().catch(bootError);
})();
