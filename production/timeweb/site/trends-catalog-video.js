/* Catalog playback uses the author's saved result. No generation or billing API. */
(() => {
  'use strict';
  const players=new Map();
  let active=null;
  function status(record,message='',retry=false) {
    if (!record.frame.isConnected) return;
    const text=record.frame.querySelector('.tw-catalog-video-status');
    text.textContent=message;text.hidden=!message;
    record.frame.querySelector('.tw-catalog-retry').hidden=!retry;
  }
  function pause(record) {
    clearTimeout(record.waitTimer);
    record.serial++;
    record.video.pause();
    if (active===record) active=null;
    if (!record.failed) status(record);
  }
  function waiting(record) {
    clearTimeout(record.waitTimer);
    status(record,'Загружаем видео…');
    record.waitTimer=setTimeout(()=>{
      if(active!==record || !record.frame.isConnected)return;
      record.failed=true;
      pause(record);
      status(record,'Не удалось загрузить видео.',true);
    },10000);
  }
  function activate(record) {
    for (const other of players.values()) if (other!==record && (!other.video.paused || other.pending!==null)) pause(other);
    active=record;
  }
  const observer=typeof IntersectionObserver==='function' ? new IntersectionObserver(entries=>{
    for (const entry of entries) if (!entry.isIntersecting) {
      const record=players.get(entry.target);
      if (record && (!record.video.paused || record.pending!==null)) pause(record);
    }
  },{threshold:0}) : null;
  function create(frame) {
    const url=new URL(frame.dataset.catalogSrc,location.origin);
    if (!['http:','https:'].includes(url.protocol)) return null;
    const video=document.createElement('video');
    video.controls=true;video.playsInline=true;video.muted=!frame.hasAttribute('data-detail-preview');video.preload='none';
    video.className='tw-catalog-video';
    video.setAttribute('aria-label',frame.dataset.catalogTitle || 'Видеотренд');
    const poster=frame.querySelector('.tw-catalog-poster img');
    if(poster?.complete && poster.naturalWidth)video.poster=poster.currentSrc || poster.src;
    // The video element and its source appear only after an explicit click.
    video.src=url.href;
    const record={frame,video,serial:0,pending:null,failed:false};
    players.set(frame,record);
    video.addEventListener('play',()=>{
      if (!frame.isConnected || (record.pending!==null && record.pending!==record.serial)) {video.pause();return;}
      activate(record);
    });
    video.addEventListener('playing',()=>{clearTimeout(record.waitTimer);status(record);});
    video.addEventListener('waiting',()=>{if(active===record)waiting(record);});
    video.addEventListener('pause',()=>{clearTimeout(record.waitTimer);if(active===record)active=null;if(!record.failed)status(record);});
    video.addEventListener('ended',()=>{clearTimeout(record.waitTimer);if(active===record)active=null;status(record);});
    video.addEventListener('error',()=>{record.failed=true;pause(record);status(record,'Не удалось загрузить видео.',true);});
    frame.querySelector('.tw-catalog-play').hidden=true;
    frame.querySelector('.tw-catalog-poster').hidden=true;
    frame.insertBefore(video,frame.firstChild);
    observer?.observe(frame);
    return record;
  }
  async function play(frame) {
    const record=players.get(frame) || create(frame);
    if (!record) return;
    if (record.pending!==null && record.pending===record.serial && !record.failed) return;
    activate(record);
    const serial=++record.serial;record.pending=serial;
    if (record.failed) {record.failed=false;record.video.load();}
    waiting(record);
    try {
      await record.video.play();
      if (serial!==record.serial || !frame.isConnected) return;
      clearTimeout(record.waitTimer);
      status(record);
    } catch (error) {
      if (serial!==record.serial || !frame.isConnected) return;
      clearTimeout(record.waitTimer);
      if (error.name==='NotAllowedError') status(record,'Нажмите ▶ в плеере для просмотра.');
      else if (error.name!=='AbortError') {record.failed=true;status(record,'Не удалось запустить видео.',true);}
    } finally {if(record.pending===serial)record.pending=null;}
  }
  function cleanup() {
    for (const [frame,record] of players) if (!frame.isConnected) {
      pause(record);observer?.unobserve(frame);players.delete(frame);
      record.video.removeAttribute('src');record.video.load();
    }
  }
  document.addEventListener('click',event=>{
    if(event.target.closest?.('[data-media-retry]'))return;
    const button=event.target.closest?.('[data-catalog-play]');
    if(!button || button.disabled)return;
    const frame=button.closest('.tw-catalog-preview');if(!frame)return;
    event.preventDefault();event.stopPropagation();
    play(frame).catch(()=>{const record=players.get(frame);if(record)status(record,'Не удалось загрузить видео.',true);});
  },true);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)for(const record of players.values())pause(record);});
  window.addEventListener('pagehide',()=>{for(const record of players.values())pause(record);});
  // Older browsers without IntersectionObserver still stop off-screen players.
  if(!observer)window.addEventListener('scroll',()=>{
    if(!active)return;const rect=active.frame.getBoundingClientRect();
    if(rect.bottom<=0 || rect.top>=window.innerHeight)pause(active);
  },{passive:true});
  new MutationObserver(cleanup).observe(document.getElementById('tw-app'),{childList:true,subtree:true});
})();
