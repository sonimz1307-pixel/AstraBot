/* Standalone administration uses the existing httpOnly admin session. */
(() => {
'use strict';
const $=q=>document.querySelector(q),API='/api/admin/trends',content=$('#ta-content'),dialog=$('#ta-dialog');
const state={section:'moderation',items:[],detail:null,config:null,models:[],cursor:null};
let sectionRequest = 0;
const esc=v=>String(v ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const list=v=>Array.isArray(v)?v:v?.items || [];
const n=v=>Number(v || 0).toLocaleString('ru-RU');
const rub=v=>`${(Number(v || 0)/100).toLocaleString('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:2})} ₽`;
const date=v=>v?new Date(v).toLocaleString('ru-RU'):'—';
const checked=v=>v?' checked':'';
const statuses={moderation:'На модерации',published:'Опубликован',rejected:'Отклонён',suspended:'Приостановлен',hidden:'Скрыт',deleted:'Удалён',pending:'Ожидает',approved:'Одобрен',paid:'Выплачено',cancelled:'Отменён',ready_for_review:'Готов к модерации',test_required:'Нужен тест',test_running:'Тест выполняется',completed:'Завершён',open:'Открыта',resolved:'Рассмотрена'};
const badge=s=>`<span class="tw-badge tw-status-${esc(s)}">${esc(statuses[s] || s)}</span>`;
function safeUrl(value){try{const u=new URL(String(value || ''),location.origin);return value && ['http:','https:'].includes(u.protocol)?u.href:'';}catch{return '';}}
function toast(message,error=false){const t=$('#tw-toast');t.textContent=String(message);t.dataset.error=String(error);t.hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>t.hidden=true,error?9000:4500);}
async function api(path,body,method,isCurrent=()=>true){const opts={method:method || (body===undefined?'GET':'POST'),credentials:'include',headers:{Accept:'application/json'}};if(body!==undefined){opts.headers['Content-Type']='application/json';opts.body=JSON.stringify(body);}const response=await fetch(path,opts);const data=await response.json().catch(()=>({}));if(!response.ok){if(response.status===401 && isCurrent()){$('#ta-login').hidden=false;$('#ta-layout').hidden=true;}const d=data.detail || data.error || data.message;const e=new Error(typeof d==='string'?d:d?.message || `Ошибка ${response.status}`);e.status=response.status;throw e;}return data;}
function table(headers,rows){return `<div class="tw-table-wrap"><table class="tw-table"><thead><tr>${headers.map(h=>`<th scope="col">${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows.length?rows.map(row=>`<tr>${row.map(c=>`<td class="tw-wrap">${c}</td>`).join('')}</tr>`).join(''):`<tr><td colspan="${headers.length}">Пока нет записей</td></tr>`}</tbody></table></div>`;}
function button(label,action,id,style='tw-quiet',extra=''){return `<button class="tw-button ${style} tw-small" data-action="${esc(action)}" data-id="${esc(id)}" ${extra}>${esc(label)}</button>`;}
function metric(label,value){return `<div class="tw-metric"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`;}
function show(html){$('#ta-dialog-content').innerHTML=html;if(!dialog.open)dialog.showModal();}
function itemTitle(t){return `<strong>${esc(t.title || 'Без названия')}</strong><br><small class="tw-muted">${esc(t.id)}</small>`;}
function author(t){const c=t.creator || {};return esc(c.display_name || c.username || t.creator_name || t.creator_id || '—');}
async function section(name,append=false){
  const request = ++sectionRequest;
  const isCurrent = () => request === sectionRequest;
  if (state.section !== name) {
    state.items = [];
    state.cursor = null;
    content.textContent = '';
  }
  state.section = name;
  document.querySelectorAll('[data-section]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.section === name));
  });
  content.setAttribute('aria-busy', 'true');
  const queue = name === 'moderation' || name === 'published';
  let path = `${API}/${name}`;
  if (queue) {
    const params = new URLSearchParams({status: name});
    if (append && state.cursor) params.set('cursor', state.cursor);
    path = `${API}?${params}`;
  } else if (name === 'preview') {
    path = API + '?status=test_required';
  }
  try {
    const data = await api(path, undefined, undefined, isCurrent);
    if (!isCurrent()) return;
    if (queue) {
      state.items = append ? [...state.items, ...list(data)] : list(data);
      state.cursor = data.next_cursor;
      content.innerHTML=`<div class="tw-heading"><h2>${name==='moderation'?'Модерация':'Опубликованные тренды'}</h2>${button('Обновить','refresh','')}</div>${table(['Тренд','Автор','Версия / статус','Цена','Действия'],state.items.map(t=>[itemTitle(t),author(t),`${badge(t.draft_status || t.status)}<br><small>${esc(t.version_number || t.version?.version_number || '')}</small>`,(t.price_tokens ?? t.price?.total_tokens)!=null?`${n(t.price_tokens ?? t.price.total_tokens)} ток.`:`Наценка +${n(t.creator_markup_tokens)}`,button('Рассмотреть','review',t.id)]))}${state.cursor?button('Показать ещё','load-more',''):''}`;
    }
    if(name==='preview'){
      const drafts=list(data).filter(t=>t.version?.preview_asset_id);
      content.innerHTML='<h2>Предварительный просмотр</h2>'+table(['Черновик','Автор','Статус','Превью'],
        drafts.map(t=>[itemTitle(t),author(t),badge(t.draft_status),button('Посмотреть','preview',t.id)]));
    }
    if(name==='reports'){
      state.items=list(data);
      content.innerHTML=`<div class="tw-heading"><h2>Жалобы</h2>${button('Обновить','refresh','')}</div>${table(['Дата','Тренд','Причина','Комментарий','Статус','Действия'],state.items.map(r=>[date(r.created_at),esc(r.trend_title || r.trend_id),esc(r.category),esc(r.comment || r.description),badge(r.status || 'open'),`${button('Открыть тренд','review',r.trend_id)} ${button('Рассмотрено','resolve-report',r.id)}`]))}`;
    }
    if(name==='creators'){
      state.items=list(data);
      content.innerHTML=`<div class="tw-heading"><h2>Авторы и проверка операций</h2>${button('Обновить','refresh','')}</div><p class="tw-muted">Заморозка авторского баланса и выплат не блокирует обычные генерации аккаунта.</p>${table(['Автор','На удержании','Доступно','Выплачено','Ограничения','Действия'],state.items.map(c=>{const w=c.wallet || c;return [`${esc(c.display_name || c.username || 'Автор')}<br><small class="tw-muted">${esc(c.id || c.user_id)}</small>`,rub(w.pending_kopecks),rub(w.available_kopecks),rub(w.paid_kopecks),`${w.balance_frozen?'Баланс заморожен':'Баланс активен'}<br>${w.payouts_frozen?'Выплаты заморожены':'Выплаты активны'}`,button('Проверить / ограничить','creator',c.id || c.user_id)];}))}`;
    }
    if(name==='payouts'){
      state.items=list(data);
      content.innerHTML=`<div class="tw-heading"><h2>Запросы выплат</h2>${button('Обновить','refresh','')}</div><div class="tw-note">Выплата выполняется вручную. Статус «Выплачено» фиксируйте только после подтверждённого перевода.</div>${table(['Создан','Автор','Сумма','Статус','Действия'],state.items.map(p=>[date(p.created_at),esc(p.creator_id || p.user_id),rub(p.amount_kopecks),badge(p.status),button('Открыть','payout',p.id)]))}`;
    }
    if(name==='finance'){
      state.items=list(data.runs);content.innerHTML=`<div class="tw-heading"><h2>Финансы мастерской</h2>${button('Обновить','refresh','')}</div><h3>Кошельки авторов</h3>${table(['Автор','На удержании','Доступно','Зарезервировано','Выплачено','Задолженность'],list(data.wallets).map(w=>[esc(w.user_id),rub(w.pending_kopecks),rub(w.available_kopecks),rub(w.reserved_kopecks),rub(w.paid_kopecks),rub(w.debt_kopecks)]))}<p class="tw-muted tw-text-small">Показаны последние 200 кошельков и операций.</p><h3>Операции</h3>${table(['Дата','Автор','Операция','Сумма','Основание'],list(data.ledger || data.items).map(l=>[date(l.created_at),esc(l.creator_id || l.user_id),esc(l.operation_type || l.kind || l.type),rub(l.amount_kopecks ?? l.delta_kopecks),esc(l.operation_key || l.trend_run_id)]))}<h3>Требуют проверки</h3>${table(['Дата','Тренд','Покупатель','Статус','Действия'],list(data.runs).map(r=>[date(r.created_at),esc(r.trend_id),esc(r.buyer_user_id),esc(r.status),button('Проверка / возврат','refund-dialog',r.id)]))}${archiveTable(data.archives)}`;
    }
    if(name==='config'){
      state.config=data.config || data;const c=state.config;
      const bools=[['marketplace_enabled','Мастерская открыта'],['creation_enabled','Создание трендов открыто'],['author_token_rewards_enabled','Авторам 10% токенами'],['rewards_enabled','Денежный доход авторов'],['payouts_enabled','Запросы денежных выплат открыты'],['allow_zero_markup','Разрешить нулевую наценку']];
      const fields=[['settlement_kopecks_per_markup_token','Выплата за токен наценки, коп.'],['max_backed_settlement_kopecks_per_token','Подтверждённый предел денежного обеспечения, коп./токен'],['marketplace_fee_bps','Комиссия, базисных пунктов (100 = 1%)'],['min_markup_tokens','Минимальная наценка, токены'],['max_markup_tokens','Максимальная наценка, токены'],['min_payout_kopecks','Минимальный вывод, коп.'],['hold_seconds','Удержание, секунды (86400 = 1 день)']];
      content.innerHTML=`<h2>Настройки мастерской</h2><form id="ta-config-form" class="tw-panel tw-stack"><div class="tw-two">${bools.map(([key,label])=>`<label class="tw-checkbox"><input name="${key}" type="checkbox"${checked(c[key])}><span>${esc(label)}</span></label>`).join('')}</div><div class="tw-note">При начислении токенами автор получает 10% от цены успешного запуска. Доли накапливаются до целого токена. Денежные начисления включаются после подтверждения происхождения оплаченных токенов и безопасного курса. Вывод открывается отдельно после определения условий работы с авторами.</div><div class="tw-two">${fields.map(([key,label])=>`<label class="tw-field"><span>${esc(label)}</span><input name="${key}" type="number" min="0" step="1"${key==='marketplace_fee_bps'?' max="10000"':''} value="${esc(c[key] ?? 0)}" required></label>`).join('')}</div><label class="tw-field"><span>Коэффициенты рейтинга, JSON</span><textarea name="ranking_coefficients" rows="8">${esc(JSON.stringify(c.ranking_coefficients || {},null,2))}</textarea></label><button class="tw-button">Сохранить настройки</button></form>`;
    }
    if(name==='models'){
      state.models=list(data);
      content.innerHTML=`<h2>Модели мастерской</h2><p class="tw-muted">Отключение здесь управляет трендами. Обычные генерации Nabex используют свои настройки.</p><form id="ta-models-form" class="tw-stack">${table(['Модель','Тип','Новые рецепты','Запуски опубликованных'],state.models.map(m=>{const key=m.model_key || m.key;return [`<strong>${esc(m.label || m.title || key)}</strong><br><small class="tw-muted">${esc(key)}</small>`,m.type==='video'?'Видео':'Фото',`<label class="tw-checkbox"><input type="checkbox" data-model="${esc(key)}" data-flag="creation_enabled"${checked(m.creation_enabled ?? m.enabled)}><span>Разрешены</span></label>`,`<label class="tw-checkbox"><input type="checkbox" data-model="${esc(key)}" data-flag="run_enabled"${checked(m.run_enabled ?? m.enabled)}><span>Разрешены</span></label>`];}))}<button class="tw-button">Сохранить модели</button></form>`;
    }
  } catch (error) {
    if (isCurrent()) throw error;
  } finally {
    if (isCurrent()) content.setAttribute('aria-busy', 'false');
  }
}
async function review(id){
  const data=await api(`${API}/${encodeURIComponent(id)}`);const raw=data.trend || data,t={...raw,...(raw.review_pending ? raw.review_metadata || {} : {})},v=data.version || t.version || {},r=data.recipe || v.recipe || v.recipe_json || {};
  state.detail={...data,trend:t,version:v,revision:data.revision ?? t.revision};
  const reviewAsset = (t.review_pending && t.author_preview_asset_id) || v.preview_asset_id;
  const preview=reviewAsset ? `${API}/assets/${encodeURIComponent(reviewAsset)}` : safeUrl(v.preview_url || data.preview_url || t.preview_url),cover=t.video_cover_asset_id ? `${API}/assets/${encodeURIComponent(t.video_cover_asset_id)}` : safeUrl(data.cover_url || t.cover_url);
  const assets=r.fixed_assets || data.fixed_assets || [];
  show(`<h2>${esc(t.title)}</h2><div class="tw-stack"><div class="tw-actions">${badge(t.review_pending ? 'moderation' : data.draft_status || v.status || t.status)}<span class="tw-muted">Автор: ${author(t)} · Версия ${esc(v.version_number || '')}</span></div>${preview?`<div class="tw-preview">${t.type==='video'?window.NabexTrendMedia.video(preview,cover):window.NabexTrendMedia.image(preview)}</div>`:'<div class="tw-note tw-error">Успешный тестовый результат не найден.</div>'}${t.type==='video' && cover?`<details><summary>Загруженная обложка</summary>${window.NabexTrendMedia.image(cover,{alt:"Обложка",variant:"thumb"})}</details>`:''}<p class="tw-description">${esc(t.description)}</p><p class="tw-muted">Тестовая генерация: ${esc(v.preview_generation_id || '—')}<br>Наценка: ${n(t.creator_markup_tokens)} токенов</p><details><summary>Рецепт и параметры</summary><pre class="tw-code">${esc(JSON.stringify({...r,slots:data.slots || r.slots || []},null,2))}</pre></details>${assets.length?`<details><summary>Постоянные референсы (${assets.length})</summary><div class="tw-actions">${assets.map((a,i)=>`<a class="tw-button tw-quiet tw-small" target="_blank" rel="noopener noreferrer" href="${API}/assets/${encodeURIComponent(a.asset_id)}">Открыть референс ${i+1}</a>`).join('')}</div></details>`:''}<label class="tw-field"><span>Причина решения / комментарий</span><textarea id="ta-moderation-reason" maxlength="2000" placeholder="Обязательна при отклонении или приостановке"></textarea></label><div class="tw-actions">${t.review_pending || (data.draft_status || v.status || t.status)==='moderation'?`${button('Одобрить','moderate',id,'','data-decision="approve"')}${button('Отклонить','moderate',id,'tw-danger','data-decision="reject"')}`:''}${!t.review_pending && t.status==='published' && t.current_version_id===v.id && v.launch_review_required ? button('Разрешить запуск версии','moderate',id,'','data-decision="allow_launch"') : ''}${t.status==='published'?button(t.featured?'Убрать из «Выбор Nabex»':'В «Выбор Nabex»','featured',id,'tw-quiet',`data-value="${!t.featured}"`):''}${t.status==='suspended'?button('Восстановить','moderate',id,'tw-quiet','data-decision="restore"'):button('Приостановить','moderate',id,'tw-danger','data-decision="suspend"')}</div></div>`);
}
function creatorSignals(signals){
  if (!signals || typeof signals!=='object' || Array.isArray(signals)) return '<p class="tw-muted">Нет дополнительных сигналов проверки.</p>';
  return `<h3>Сигналы проверки</h3><p class="tw-muted">${esc(signals.scope || 'Сигналы требуют ручной проверки.')}</p><div class="tw-money-grid">${metric('Собственные запуски',n(signals.self_uses))}${metric('Уникальные покупатели',n(signals.unique_buyers))}</div><h4>Повторные покупки</h4>${table(['Аккаунт','Успешные запуски'],list(signals.repeated_buyers).map(b=>[esc(b.user_id),n(b.successful_runs)]))}<h4>Встречные генерации</h4>${list(signals.circular_generation_accounts).length?`<p>${signals.circular_generation_accounts.map(esc).join(', ')}</p>`:'<p class="tw-muted">Не обнаружены в этой выборке.</p>'}<details><summary>Последние запуски (${list(signals.recent_runs).length})</summary>${table(['Дата','Покупатель','Статус','Тип'],list(signals.recent_runs).map(r=>[date(r.created_at),esc(r.buyer_user_id),badge(r.status),r.is_test?'Тест':'Генерация']))}</details>`;
}
function archiveTable(jobs){
  const labels={pending:'Ожидает повтора',running:'Сохраняется',needs_review:'Нужна проверка'},errors={archive_too_large:'Превышен лимит Storage',source_unavailable:'Исходный файл недоступен',archive_error:'Ошибка сохранения',archive_pending:'Ожидает сохранения'};
  return `<h3>Сохранение готовых видео</h3><p class="tw-muted">Обычные видео и видео трендов: первые 100 незавершённых сохранений. После устранения ошибки можно повторить сохранение без новой генерации и оплаты.</p>${table(['Генерация / пользователь','Статус','Попытки','Следующий повтор','Причина','Действие'],list(jobs).map(j=>[`${esc(j.generation_id)}<br>${esc(j.user_id)}`,esc(labels[j.status] || j.status),n(j.attempts),j.status==='needs_review'?'После ручной проверки':date(j.next_attempt_at),esc(errors[j.last_error_code] || '—'),['pending','needs_review'].includes(j.status)?button('Повторить сохранение','archive-retry',j.generation_id):'Сохранение выполняется']))}`;
}
async function creator(id){
  const data=await api(`${API}/creators/${encodeURIComponent(id)}`);const c=data.creator || data,w=data.wallet || c.wallet || c;
  show(`<h2>Автор: ${esc(c.display_name || c.username || id)}</h2><div class="tw-stack"><div class="tw-money-grid">${metric('На удержании',rub(w.pending_kopecks))}${metric('Доступно',rub(w.available_kopecks))}</div><form id="ta-freeze-form" data-id="${esc(id)}" class="tw-stack"><label class="tw-checkbox"><input name="balance_frozen" type="checkbox"${checked(w.balance_frozen)}><span>Заморозить авторский баланс</span></label><label class="tw-checkbox"><input name="payouts_frozen" type="checkbox"${checked(w.payouts_frozen)}><span>Заморозить выплаты</span></label><label class="tw-field"><span>Причина</span><textarea name="reason" maxlength="2000" required>${esc(w.freeze_reason || '')}</textarea></label><button class="tw-button">Сохранить ограничения</button></form><div class="tw-actions">${button(c.status==='suspended'?'Разрешить создание трендов':'Заблокировать автора в мастерской','creator-status',id,c.status==='suspended'?'tw-quiet':'tw-danger',`data-status="${c.status==='suspended'?'active':'suspended'}"`)}</div>${creatorSignals(data.signals)}${table(['Дата','Операция','Сумма'],list(data.ledger).map(l=>[date(l.created_at),esc(l.operation_type || l.kind || l.type),rub(l.amount_kopecks ?? l.delta_kopecks)]))}</div>`);
}
function payout(id){
  const p=state.items.find(x=>String(x.id)===String(id));if(!p)throw new Error('Обновите список выплат.');
  show(`<h2>Запрос выплаты</h2><div class="tw-stack"><div class="tw-actions">${badge(p.status)}<strong>${rub(p.amount_kopecks)}</strong></div><p>Автор: ${esc(p.creator_id || p.user_id)}</p><p class="tw-description">${esc(typeof (p.payout_details || p.details)==='object'?JSON.stringify(p.payout_details || p.details,null,2):p.payout_details || p.details || '')}</p><label class="tw-field"><span>Комментарий</span><textarea id="ta-payout-note" maxlength="2000"></textarea></label><label class="tw-field"><span>Номер / подтверждение перевода</span><input id="ta-payment-reference" maxlength="300" placeholder="Обязательно при отметке о выплате"></label><div class="tw-actions">${p.status==='pending'?button('Одобрить','payout-action',id,'','data-decision="approve"'):''}${p.status==='approved'?button('Перевод выполнен','payout-action',id,'','data-decision="paid"'):''}${['pending','approved'].includes(p.status)?button('Отклонить','payout-action',id,'tw-danger','data-decision="reject"'):''}</div></div>`);
}
async function action(button){
 const name=button.dataset.action,id=button.dataset.id;
 if(name==='close-dialog'){dialog.close();return;}
 if(name==='refresh')return section(state.section);
 if(name==='load-more')return section(state.section,true);
 if(name==='preview'){
   const draft=await api(API+'/'+encodeURIComponent(id));
   if(state.section!=='preview')return;
   if(draft.draft_status!=='test_required' || !draft.version?.preview_asset_id)
     throw new Error('Версия черновика изменилась. Обновите список.');
   const assetUrl=asset=>API+'/assets/'+encodeURIComponent(asset);
   const cover=draft.video_cover_asset_id ? assetUrl(draft.video_cover_asset_id) : '';
   const media=window.NabexTrendMedia;
   const preview=assetUrl(draft.version.preview_asset_id);
   show('<h2>'+esc(draft.title)+'</h2>'+badge(draft.draft_status)+
     (cover?media.image(cover,{alt:'Обложка тренда',variant:'thumb'}):'')+
     (draft.type==='video'?media.video(preview,cover):media.image(preview)));
   return;
 }
 if(name==='review')return review(id);
 if(name==='creator')return creator(id);
 if(name==='payout')return payout(id);
 if(name==='archive-retry'){const result=await api(`${API}/video-archives/${encodeURIComponent(id)}/retry`,{});toast(result.scheduled?'Повторное сохранение поставлено в очередь.':'Сохранение уже выполняется или завершено.');return section('finance');}
 if(name==='creator-status'){const reason=$('#ta-freeze-form').elements.reason.value.trim();if(!reason)throw new Error('Укажите причину изменения статуса автора.');await api(`${API}/creators/${encodeURIComponent(id)}/status`,{status:button.dataset.status,reason});toast('Статус автора обновлён.');return creator(id);}
 if(name==='featured'){await api(`${API}/${encodeURIComponent(id)}/featured`,{featured:button.dataset.value==='true'});toast('Подборка обновлена.');return review(id);}
 if(name==='refund-dialog'){show(`<h2>Проверка операции</h2><p class="tw-muted">Проверьте генерацию у провайдера и историю оплаты. Возврат вернёт всё списание, включая наценку, и отменит доход автора.</p><form id="ta-refund-form" data-id="${esc(id)}" class="tw-stack"><label class="tw-field"><span>Основание возврата</span><textarea name="reason" required maxlength="2000"></textarea></label><button class="tw-button tw-danger">Подтвердить полный возврат</button></form>`);return;}
 if(name==='moderate'){const decision=button.dataset.decision,reason=$('#ta-moderation-reason').value.trim();if(['reject','suspend'].includes(decision) && !reason)throw new Error('Укажите причину решения.');await api(`${API}/${encodeURIComponent(id)}/moderate`,{action:decision,reason,revision:state.detail.revision,version_id:state.detail.version.id});dialog.close();toast('Решение сохранено.');return section(state.section);}
 if(name==='resolve-report'){await api(`${API}/reports/${encodeURIComponent(id)}`,{status:'resolved'});toast('Жалоба отмечена рассмотренной.');return section('reports');}
 if(name==='payout-action'){const decision=button.dataset.decision,note=$('#ta-payout-note').value.trim(),reference=$('#ta-payment-reference').value.trim();if(decision==='paid' && !reference)throw new Error('Укажите подтверждение фактически выполненного перевода.');if(decision==='reject' && !note)throw new Error('Укажите причину отклонения.');await api(`${API}/payouts/${encodeURIComponent(id)}`,{action:decision,note,payment_reference:reference});dialog.close();toast('Статус выплаты обновлён.');return section('payouts');}
}
document.addEventListener('click',async event=>{const button=event.target.closest('[data-action],[data-section]');if(!button || button.disabled)return;event.preventDefault();button.disabled=true;try{if(button.dataset.section)await section(button.dataset.section);else await action(button);}catch(e){toast(e.message,true);}finally{if(button.isConnected)button.disabled=false;}});
document.addEventListener('submit',async event=>{const form=event.target;if(!['ta-login-form','ta-config-form','ta-models-form','ta-freeze-form','ta-refund-form'].includes(form.id))return;event.preventDefault();const button=form.querySelector('button');if(button.disabled)return;button.disabled=true;try{
 if(form.id==='ta-login-form'){await api('/api/admin-auth/login',{token:form.elements.token.value});form.elements.token.value='';$('#ta-login').hidden=true;$('#ta-layout').hidden=false;await section('moderation');}
 if(form.id==='ta-config-form'){const body={};for(const input of form.elements){if(!input.name)continue;body[input.name]=input.type==='checkbox'?input.checked:input.type==='number'?Number(input.value):input.value;}try{body.ranking_coefficients=JSON.parse(body.ranking_coefficients);}catch{throw new Error('Проверьте JSON коэффициентов рейтинга.');}if(body.ranking_coefficients===null || Array.isArray(body.ranking_coefficients) || typeof body.ranking_coefficients!=='object')throw new Error('Коэффициенты рейтинга должны быть JSON-объектом.');await api(`${API}/config`,body,'PATCH');toast('Настройки сохранены.');await section('config');}
 if(form.id==='ta-models-form'){const models=state.models.map(m=>({model_key:m.model_key || m.key,creation_enabled:false,run_enabled:false}));form.querySelectorAll('[data-model]').forEach(i=>{const m=models.find(m=>m.model_key===i.dataset.model);m[i.dataset.flag]=i.checked;});await api(`${API}/models`,{models},'PATCH');toast('Настройки моделей сохранены.');await section('models');}
 if(form.id==='ta-refund-form'){await api(`${API}/runs/${encodeURIComponent(form.dataset.id)}/refund`,{reason:form.elements.reason.value.trim()});dialog.close();toast('Возврат выполнен.');await section('finance');}
 if(form.id==='ta-freeze-form'){await api(`${API}/creators/${encodeURIComponent(form.dataset.id)}/freeze`,{balance_frozen:form.elements.balance_frozen.checked,payouts_frozen:form.elements.payouts_frozen.checked,reason:form.elements.reason.value.trim()});dialog.close();toast('Ограничения обновлены.');await section('creators');}
}catch(e){toast(e.message,true);}finally{if(button.isConnected)button.disabled=false;}});
async function boot(){try{await api('/api/admin-auth/me');$('#ta-layout').hidden=false;await section('moderation');}catch(e){$('#ta-login').hidden=false;if(e.status!==401)toast(e.message,true);}}
boot();
})();
