let initialized = false;
let showcaseMediaObserver = null;

export function initShowcaseMedia() {
  // The showcase DOM is static; keep one observer instead of rebuilding it on every render.
  if (initialized) return;
  const videos = Array.from(document.querySelectorAll('[data-autoplay-observe]'));
  if (!videos.length) return;
  initialized = true;

  // NABEX_SHOWCASE_FALLBACK_V1: keep the category artwork visible until a real video frame is ready.
  const bindVideoFallback = (video) => {
    if (video.dataset.showcaseFallbackBound === 'true') return;
    video.dataset.showcaseFallbackBound = 'true';

    const markReady = () => {
      video.classList.add('showcase-video--ready');
      video.classList.remove('showcase-video--failed');
    };
    const markFailed = () => {
      video.classList.remove('showcase-video--ready');
      video.classList.add('showcase-video--failed');
    };

    video.addEventListener('loadeddata', markReady);
    video.addEventListener('canplay', markReady);
    video.addEventListener('error', markFailed);
    if (video.readyState >= 2) markReady();
  };
  videos.forEach(bindVideoFallback);

  const prefersReducedMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const playVideo = (video) => {
    video.muted = true;
    video.playsInline = true;
    if (prefersReducedMotion) {
      if (video.dataset.showcaseSrc && !video.getAttribute('src')) {
        video.preload = 'metadata';
        video.src = video.dataset.showcaseSrc;
      }
      return;
    }
    // NABEX_SHOWCASE_LAZY_V1
    if (video.dataset.showcaseSrc && !video.getAttribute('src')) {
      video.src = video.dataset.showcaseSrc;
    }
    const playPromise = video.play();
    if (playPromise && typeof playPromise.catch === 'function') playPromise.catch(() => {});
  };

  if (!('IntersectionObserver' in window)) {
    videos.forEach(playVideo);
    return;
  }

  const observer = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      const video = entry.target;
      if (entry.isIntersecting && entry.intersectionRatio >= 0.35) {
        playVideo(video);
      } else {
        try { video.pause(); } catch (_) {}
      }
    });
  }, { threshold: [0, 0.35, 0.65] });

  videos.forEach((video) => observer.observe(video));
  showcaseMediaObserver = observer;
}

