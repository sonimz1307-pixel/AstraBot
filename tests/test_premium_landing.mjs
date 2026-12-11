import { readFileSync } from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';

const html = readFileSync(new URL('../web_workspace_frontend/index.html', import.meta.url), 'utf8');
const css = readFileSync(new URL('../web_workspace_frontend/premium-landing.css', import.meta.url), 'utf8');
const workspaceCss = readFileSync(new URL('../web_workspace_frontend/styles.css', import.meta.url), 'utf8');
const app = readFileSync(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
const workspaceApi = readFileSync(new URL('../app/routers/web_workspace_api.py', import.meta.url), 'utf8');
const tariffs = readFileSync(new URL('../web_workspace_frontend/tariffs.html', import.meta.url), 'utf8');

function luminance(hex) {
  const rgb = hex.replace('#', '').match(/[a-f0-9]{2}/gi).map(v => parseInt(v, 16) / 255);
  const linear = rgb.map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
}
function contrast(foreground, background) {
  const a = luminance(foreground), b = luminance(background);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

test('premium landing stylesheet is linked and scoped to showcase view', () => {
  assert.match(html, /<link rel="stylesheet" href="\.\/premium-landing\.css"\s*\/>/);
  assert.match(html, /<body[^>]*class="[^"]*showcase-view/);
  assert.match(css, /body\.showcase-view\s*\{/);
});

test('main and secondary text colors meet WCAG AA for normal text', () => {
  assert.ok(contrast('#F4F6FF', '#080B14') >= 4.5);
  assert.ok(contrast('#C4CDE2', '#171D32') >= 4.5);
  assert.ok(contrast('#C4CDE2', '#11172A') >= 4.5);
  assert.match(css, /color:\s*#f4f6ff/i);
  assert.match(css, /color:\s*#c4cde2/i);
});

test('task cards link to existing studios and preserve the workspace action', () => {
  const sectionStart = html.indexOf('id="showcaseUseCases"');
  const sectionEnd = html.indexOf('id="showcaseStudios"', sectionStart);
  assert.ok(sectionStart >= 0 && sectionEnd > sectionStart);
  const section = html.slice(sectionStart, sectionEnd);
  for (const studio of ['image', 'video', 'music', 'voice']) {
    assert.match(section, new RegExp('data-action="open-workspace"[^>]*data-studio="' + studio + '"'));
    assert.match(app, new RegExp('^\\s*' + studio + ':', 'm'));
  }
  assert.match(app, /case 'open-workspace'/);
});

test('focus, mobile layout, and reduced-motion accessibility rules remain present', () => {
  assert.match(css, /:focus-visible/);
  assert.match(css, /@media\s*\(max-width:\s*600px\)/);
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
});

test('premium landing stylesheet has balanced CSS blocks', () => {
  assert.equal((css.match(/\{/g) || []).length, (css.match(/\}/g) || []).length);
});


test('featured model cards are present and route to the matching existing studios', () => {
  const start = html.indexOf('id="showcaseModels"');
  const end = html.indexOf('id="showcaseStudios"', start);
  assert.ok(start >= 0 && end > start);
  const section = html.slice(start, end);
  for (const [label, studio] of [
    ['GPT Image 2.6', 'image'],
    ['Kling 3.0', 'video'],
    ['Veo 3.1', 'video'],
    ['Seedance 2.0', 'video'],
    ['Suno', 'music'],
  ]) {
    assert.ok(section.includes(label), label);
    assert.ok(section.includes('data-studio="' + studio + '"'), studio);
  }
  assert.match(section, /showcase-models__note/);
  assert.match(css, /\.showcase-model-grid/);
  assert.match(css, /\.model-feature-card__description/);
});

test('model showcase cards remain readable and responsive', () => {
  assert.match(css, /\.model-feature-card\s*\{/);
  assert.match(css, /color:\s*#c4cde2/i);
  assert.match(css, /@media\s*\(max-width:\s*620px\)/);
  assert.match(css, /:focus-visible/);
  assert.match(css, /prefers-reduced-motion:\s*reduce/);
});


test('featured cards carry exact provider, model and mode selections', () => {
  const start = html.indexOf('id="showcaseModels"');
  const end = html.indexOf('id="showcaseStudios"', start);
  const section = html.slice(start, end);
  const expected = [
    ['gpt_image_26', 'gpt-image-2.6-sunburst', 'text_to_image'],
    ['kling', 'kling-3.0', 'text_to_video'],
    ['veo', 'veo-3.1-pro', 'text_to_video'],
    ['seedance_kie', 'seedance-kie', 'text_to_video'],
  ];
  for (const [provider, model, mode] of expected) {
    assert.ok(section.includes('data-provider="' + provider + '"'), provider);
    assert.ok(section.includes('data-model="' + model + '"'), model);
    assert.ok(section.includes('data-mode="' + mode + '"'), mode);
  }
  assert.match(section, /data-music-ai="suno"/);
});

test('featured card action applies validated model selection before opening workspace', () => {
  const helperStart = app.indexOf('function applyFeaturedModelSelection');
  const handlerStart = app.indexOf('function handleAction(action');
  assert.ok(helperStart >= 0 && handlerStart > helperStart);
  const helper = app.slice(helperStart, handlerStart);
  assert.match(helper, /IMAGE_REGISTRY\[provider\]/);
  assert.match(helper, /VIDEO_REGISTRY\[provider\]/);
  assert.match(helper, /modelConfig\.modes/);
  assert.match(helper, /keepPrompt:\s*true/);
  assert.match(helper, /keepFiles:\s*true/);
  assert.match(helper, /ensureMusicCompatibility/);
  const openCaseStart = app.indexOf("case 'open-workspace':", handlerStart);
  const openCaseEnd = app.indexOf("case 'show-showcase':", openCaseStart);
  const action = app.slice(openCaseStart, openCaseEnd);
  assert.ok(openCaseStart > handlerStart && openCaseEnd > openCaseStart);
  assert.match(action, /applyFeaturedModelSelection\(dataset\)/);
  assert.ok(action.indexOf('applyFeaturedModelSelection(dataset)') < action.indexOf("activateStudio(dataset.studio"));
});

test('featured provider and model IDs exist in the current frontend registries', () => {
  const registryIds = [
    "'gpt-image-2.6-sunburst'",
    "'kling-3.0'",
    "'veo-3.1-pro'",
    "'seedance-kie'",
  ];
  for (const id of registryIds) assert.ok(app.includes(id), id);
});


function extractBalancedBlock(source, openingIndex) {
  const brace = source.indexOf('{', openingIndex);
  assert.ok(brace >= 0, 'opening brace found');
  let depth = 0;
  for (let i = brace; i < source.length; i += 1) {
    if (source[i] === '{') depth += 1;
    if (source[i] === '}') {
      depth -= 1;
      if (depth === 0) return source.slice(brace, i + 1);
    }
  }
  assert.fail('balanced block not found');
}

test('featured image and video card IDs map to exact nested live registry entries', () => {
  const imageRegistryStart = app.indexOf('const IMAGE_REGISTRY = {');
  const videoRegistryStart = app.indexOf('const VIDEO_REGISTRY = {');
  const imageRegistry = extractBalancedBlock(app, imageRegistryStart);
  const videoRegistry = extractBalancedBlock(app, videoRegistryStart);

  const expectations = [
    { registry: imageRegistry, provider: 'gpt_image_26', model: 'gpt-image-2.6-sunburst', mode: 'text_to_image' },
    { registry: videoRegistry, provider: 'kling', model: 'kling-3.0', mode: 'text_to_video' },
    { registry: videoRegistry, provider: 'veo', model: 'veo-3.1-pro', mode: 'text_to_video' },
    { registry: videoRegistry, provider: 'seedance_kie', model: 'seedance-kie', mode: 'text_to_video' },
  ];

  for (const item of expectations) {
    const providerIndex = item.registry.indexOf(item.provider + ': {');
    assert.ok(providerIndex >= 0, item.provider + ' provider exists');
    const providerBlock = extractBalancedBlock(item.registry, providerIndex);
    const modelIndex = providerBlock.indexOf("'" + item.model + "': {");
    assert.ok(modelIndex >= 0, item.model + ' belongs to ' + item.provider);
    const modelBlock = extractBalancedBlock(providerBlock, modelIndex);
    assert.match(modelBlock, new RegExp(item.mode + ':\\s*\\{'));
    assert.match(modelBlock, /backend:\s*'live'/);
  }
});


test('tariff page keeps muted labels readable and responsive', () => {
  assert.match(tariffs, /--muted-2:\s*rgba\(255,255,255,\.62\)/);
  assert.match(tariffs, /\.muted-note\s*\{[^}]*color:\s*var\(--muted-2\)/);
  assert.match(tariffs, /@media\s*\(max-width:\s*860px\)/);
  assert.match(tariffs, /\.pricing-grid,\s*\.plans-grid\s*\{[^}]*overflow-x:\s*auto/);
  assert.equal((tariffs.match(/class="card-shell (?:lite|plus|pro|ultra|mega)"/g) || []).length, 5);
});

test('showcase provides a working route to the existing tariff page', () => {
  assert.match(html, /href="\.\/tariffs\.html"/);
  assert.match(tariffs, /href="\.\/index\.html"/);
});


test('four AI workspaces share the premium theme without changing application behavior', () => {
  for (const selector of [
    'image-workspace-grid',
    'video-workspace-grid',
    'music-workspace-grid',
    'voice-workspace-grid',
    'inspector.panel',
    'inspector-body .inspector-card',
  ]) {
    assert.ok(css.includes(selector), selector);
  }
  assert.match(css, /body\.workspace-view[\s\S]*?color:\s*#f4f6ff/i);
  assert.match(css, /body\.workspace-view[\s\S]*?color:\s*#c1cbe1/i);
  assert.match(css, /:focus-visible/);
  assert.match(css, /@media\s*\(max-width:\s*600px\)/);
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
  assert.match(app, /function renderImageWorkspace\(\)/);
  assert.match(app, /function renderVideoWorkspace\(\)/);
  assert.match(app, /function renderMusicWorkspace\(\)/);
  assert.match(app, /function renderVoiceWorkspace\(\)/);
  assert.match(app, /case 'run-image'/);
  assert.match(app, /case 'run-voice'/);
  assert.match(app, /case 'run-video'/);
  assert.match(app, /case 'run-music'/);
});


test('mobile AI studios keep comfortable touch targets and safe-area navigation', () => {
  assert.match(css, /Mobile workspace comfort: safe-area spacing/);
  assert.match(css, /mobile-bottom-bar[\s\S]*?bottom:\s*max\(10px,\s*env\(safe-area-inset-bottom\)\)/);
  assert.match(css, /mobile-bottom-item[\s\S]*?min-height:\s*54px/);
  assert.match(css, /mobile-nav-drawer[\s\S]*?rgba\(18,24,43/);
  assert.match(css, /inspector[\s\S]*?padding-bottom:\s*calc\(22px \+ env\(safe-area-inset-bottom\)\)/);
  assert.match(css, /max-width:\s*420px/);
  assert.match(css, /music-tabs[\s\S]*?grid-template-columns:\s*repeat\(2/);
  assert.match(html, /data-action="mobile-open-settings"/);
  assert.match(html, /data-action="mobile-open-history"/);
  assert.match(html, /data-action="mobile-show-create"/);
  assert.match(html, /data-action="mobile-show-result"/);
});


test('workspace uploads and generation states remain discoverable and accessible', () => {
  assert.match(css, /Clearer file selection and upload affordances/);
  assert.match(css, /\.upload-trigger[\s\S]*?min-height:\s*68px/);
  assert.match(css, /\.upload-file-pill\.has-file[\s\S]*?color:\s*#edf0ff/);
  assert.match(css, /\.upload-file-remove[\s\S]*?width:\s*32px/);
  assert.match(css, /\.upload-input-native:focus-visible \+ \.upload-trigger/);
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);

  assert.match(app, /function sectionUpload\(/);
  assert.match(app, /function mediaCard\(/);
  assert.match(app, /function setFile\(/);
  assert.match(app, /function removeUploadFile\(/);
  assert.match(app, /const fileConfig = FILE_INPUT_MAP\[id\]/);
  assert.match(app, /data-action="remove-upload-file"/);
  assert.match(app, /function historyStatusLabel\(/);
  assert.match(app, /function videoStatusLabel\(/);
  assert.match(app, /function getVideoLoadingPhase\(/);
  assert.match(app, /data-action="download-image-result"/);
  assert.match(app, /download="\$\{escapeHtml\(voiceDownloadFilename\(\)\)\}"/);
  assert.match(app, /Скачать видео/);
});

test('image and video workspaces provide explicit loading and final-result states', () => {
  const imageStart = app.indexOf('function renderImageWorkspace()');
  const imageEnd = app.indexOf('function ', imageStart + 20);
  const imageRenderer = app.slice(imageStart, imageEnd);
  assert.match(imageRenderer, /showImageLoading/);
  assert.match(imageRenderer, /Собираю изображение/);
  assert.match(imageRenderer, /download-image-result/);

  const videoStart = app.indexOf('function renderVideoWorkspace()');
  const videoEnd = app.indexOf('function ', videoStart + 20);
  const videoRenderer = app.slice(videoStart, videoEnd);
  assert.match(videoRenderer, /loadingHeadline/);
  assert.match(videoRenderer, /loadingSubline/);
  assert.match(videoRenderer, /Видео появится здесь/);
});


test('generation history cards remain readable and usable on desktop and mobile', () => {
  assert.match(css, /Generation history: readable cards/);
  assert.match(css, /#inspectorBody \.history-item\.compact[\s\S]*?background:\s*#151c2e/);
  assert.match(css, /#inspectorBody \.history-item\.compact\.active[\s\S]*?border-color:\s*#a69aff/);
  assert.match(css, /#inspectorBody \.history-item small[\s\S]*?color:\s*#c4cde2/);
  assert.match(css, /#inspectorBody \.history-item \.btn[\s\S]*?min-height:\s*44px/);
  assert.match(css, /@media\s*\(max-width:\s*600px\)/);
  assert.match(css, /#inspectorBody \.history-delete-btn[\s\S]*?width:\s*44px/);

  for (const action of [
    'delete-image-history-item', 'use-image-history-item',
    'delete-history-item', 'use-history-item',
    'use-music-history-item', 'delete-music-history-item',
    'use-voice-history-item', 'delete-voice-history-item',
  ]) {
    assert.ok(app.includes(`case '${action}'`), action);
  }
  assert.match(app, /function renderImageInspector\(\)/);
  assert.match(app, /function renderVideoInspector\(\)/);
  assert.match(app, /function renderMusicInspector\(\)/);
  assert.match(app, /function renderVoiceWorkspace\(\)/);
  assert.match(app, /function applyImageHistoryItemToWorkspace\(item\)/);
  assert.match(app, /function applyHistoryItemToVideoWorkspace\(item\)/);
});


test('profile workspace presents account overview and wallet data from existing state', () => {
  assert.match(app, /function renderProfileWorkspace\(\)/);
  assert.match(app, /profile-overview-card/);
  assert.match(app, /ЛИЧНЫЙ КАБИНЕТ NABEX/);
  assert.match(app, /formatUserName\(user\)/);
  assert.match(app, /profileBalance/);
  assert.match(app, /state\.balanceHistory\.loaded/);
  assert.match(app, /function renderProfileInspector\(\)/);
  assert.match(app, /balanceHistoryFilteredItems\(\)/);
  assert.match(app, /data-action="balance-history-filter"/);
  assert.match(app, /data-action="refresh-balance-history"/);
  assert.match(app, /function loadBalanceHistory\(options = \{\}\)/);
  assert.match(css, /Premium account overview and wallet summary/);
  assert.match(css, /\.profile-overview-card[\s\S]*?grid-template-columns:/);
  assert.match(css, /\.profile-overview-balance[\s\S]*?background:/);
  assert.match(css, /\.balance-history-item\.income/);
  assert.match(css, /\.balance-history-item\.expense/);
  assert.match(css, /@media\s*\(max-width:\s*680px\)/);
});

test('account profile keeps existing authentication and password actions', () => {
  assert.match(app, /profileLoginBtn/);
  assert.match(app, /profileRegisterStartBtn/);
  assert.match(app, /profileLogoutBtn/);
  assert.match(app, /profileChangePasswordBtn/);
  assert.match(app, /profileLinkEmailStartBtn/);
  assert.match(app, /profileTelegramLinkMount/);
});


test('profile generation statistics read only the existing studio histories', () => {
  assert.match(app, /profileGenerations:\s*\{/);
  assert.match(app, /async function loadProfileGenerationStats\(options = \{\}\)/);
  assert.match(app, /Promise\.allSettled\(sources\.map/);
  for (const endpoint of [
    '/api/workspace/image/history?limit=24&offset=0',
    '/api/workspace/history?limit=24&offset=0',
    '/api/workspace/music/history?limit=24&offset=0',
    '/api/workspace/tts/history?limit=24&offset=0',
  ]) assert.ok(app.includes(endpoint), endpoint);
  assert.match(app, /function profileGenerationStats\(\)/);
  assert.match(app, /completed:\s*items\.filter/);
  assert.match(app, /active:\s*items\.filter/);
  assert.match(app, /failed:\s*items\.filter/);
  assert.match(app, /последних загруженных 24 элементов/i);
  assert.match(app, /data-action="refresh-profile-generations"/);
  assert.match(app, /loadProfileGenerationStats\(\{ silent: true \}\)/);
  assert.match(css, /Profile generation overview: compact, readable studio statistics/);
  assert.match(css, /\.profile-generation-grid[\s\S]*?grid-template-columns:\s*repeat\(4/);
  assert.match(css, /@media\s*\(max-width:\s*760px\)/);
  assert.match(css, /@media\s*\(max-width:\s*420px\)/);
});

test('generation statistics expose partial history errors without discarding successful sources', () => {
  assert.match(app, /const errors = \[\]/);
  assert.match(app, /if \(result\.status === 'fulfilled'\) state\.profileGenerations\.items\[key\] = result\.value\[1\]/);
  assert.match(app, /state\.profileGenerations\.lastError = errors\.join/);
  assert.match(app, /state\.profileGenerations\.loaded = results\.some/);
  assert.match(app, /Не все истории удалось загрузить/);
});


test('English interface localization is account-driven and applies without changing generation actions', () => {
  assert.match(app, /function isEnglishInterface\(\)/);
  assert.match(app, /state\.profilePreferences\?\.language === 'en'/);
  assert.match(app, /function localizedStudioMeta\(key\)/);
  for (const label of ['Video Studio', 'Image Studio', 'Voice Studio', 'Music Studio', 'Prompt Library', 'Partner program']) {
    assert.ok(app.includes(label), label);
  }
  assert.match(app, /function applyInterfaceTranslations\(root = document\)/);
  assert.match(app, /applyInterfaceTranslations\(document\)/);
  assert.match(app, /document\.documentElement\.lang = language/);
  assert.match(app, /case 'run-image'/);
  assert.match(app, /case 'run-video'/);
  assert.match(app, /case 'run-voice'/);
  assert.match(app, /case 'run-music'/);
});

test('language selection updates the visible interface and remains saved through existing profile API', () => {
  assert.match(app, /if \(id === 'profile_preference_language'\)[\s\S]*?applyProfilePreferences\(\);[\s\S]*?render\(\);/);
  assert.match(app, /language: state\.profilePreferences\.language/);
  assert.match(app, /apiFetch\('\/api\/workspace\/profile\/preferences'/);
  assert.match(app, /method: 'PUT'/);
});


test('English translation dictionary covers profile, prompt library, history, billing and voice/music workspaces', () => {
  const dictionaryStart = app.indexOf('const NABEX_EN_TEXT = {');
  const dictionaryEnd = app.indexOf('};', dictionaryStart);
  assert.ok(dictionaryStart >= 0 && dictionaryEnd > dictionaryStart);
  const dictionary = app.slice(dictionaryStart, dictionaryEnd);
  for (const label of [
    'Категории', 'Подборки', 'Открыть', 'Копировать',
    'Личный кабинет NABEX', 'Баланс токенов', 'Мои генерации',
    'Вход и регистрация', 'Вход по почте', 'Регистрация',
    'Как сейчас устроено', 'Подготовленная архитектура', 'Рекомендация',
    'Текст для озвучки', 'Выбранный голос:', 'Скачать звук',
    'Инструменты Suno', 'Текст песни', 'Создание песни',
    'Новый проект сайта', 'Название проекта', 'Бриф сайта',
  ]) {
    assert.ok(dictionary.includes(JSON.stringify(label)), label);
  }
});

test('language switching keeps billing and generation action handlers intact', () => {
  assert.match(app, /function renderBillingWorkspace\(\)/);
  assert.match(app, /function renderImageWorkspace\(\)/);
  assert.match(app, /function renderVideoWorkspace\(\)/);
  assert.match(app, /function renderVoiceWorkspace\(\)/);
  assert.match(app, /function renderMusicWorkspace\(\)/);
  for (const action of ['run-image', 'run-video', 'run-voice', 'run-music']) {
    assert.ok(app.includes("case '" + action + "'"), action);
  }
});


test('English dictionary covers video editor and authentication UI', () => {
  const start = app.indexOf('const NABEX_EN_TEXT = {');
  const end = app.indexOf('};', start);
  assert.ok(start >= 0 && end > start);
  const dictionary = app.slice(start, end);
  for (const label of [
    'Редактор видео', 'Обрезка', 'Сбросить диапазон',
    'Звук видео', 'Аудио-вставки', 'Склейка роликов',
    'Сохранить как новый ролик', 'Кисть', 'Ластик',
    'Продолжить с Telegram', 'Войти в workspace можно через Telegram или по email. Если аккаунт уже создан в Telegram, почту можно привязать в профиле.',
    'Создать аккаунт', 'Сбросить пароль', 'Забыли пароль?',
    'Подтвердить и войти', 'Сохранить новый пароль',
    'Голоса ещё не загружены. Обнови страницу или перезайди во вкладку Voice Studio.',
  ]) {
    assert.ok(dictionary.includes(JSON.stringify(label)), label);
  }
});


test('dynamic toast notifications use the active interface language', () => {
  assert.match(app, /function toast\(type, title, text\)[\s\S]*?const displayTitle = isEnglishInterface\(\) \? \(NABEX_EN_TEXT\[title\] \|\| title\) : title/);
  assert.match(app, /const displayText = isEnglishInterface\(\) \? \(NABEX_EN_TEXT\[text\] \|\| text\) : text/);
  const dictionaryStart = app.indexOf('const NABEX_EN_TEXT = {');
  const dictionaryEnd = app.indexOf('};', dictionaryStart);
  const dictionary = app.slice(dictionaryStart, dictionaryEnd);
  for (const label of ['Нужен вход', 'Настройки сохранены', 'Код отправлен', 'Не удалось войти', 'Генерация запущена']) {
    assert.ok(dictionary.includes(JSON.stringify(label)), label);
  }
});


test('mobile workspace chrome respects English language for menu, balance and generation controls', () => {
  assert.match(app, /function renderMobileChrome\(\)/);
  assert.match(app, /isEnglishInterface\(\) \? 'Profile' : 'Профиль'/);
  assert.match(app, /isEnglishInterface\(\) \? 'New chat' : 'Новый чат'/);
  assert.match(app, /isEnglishInterface\(\) \? 'Sign in' : 'Войти'/);
  assert.match(app, /isEnglishInterface\(\) \? 'Generate' : 'Запуск'/);
  assert.match(app, /isEnglishInterface\(\) \? 'Settings' : 'Настройки'/);
  assert.match(app, /isEnglishInterface\(\) \? 'Video library' : 'Библиотека видео'/);
  assert.match(app, /isEnglishInterface\(\) \? 'Close panel' : 'Закрыть панель'/);
  assert.match(app, /\['image', isEnglishInterface\(\) \? 'Image' : 'Дизайн \/ фото'\]/);
});


test('NABEX mobile layout protects safe areas, touch targets and reduced-motion preferences', () => {
  assert.match(workspaceCss, /@media\s*\(max-width:\s*900px\)[\s\S]*?min-width:\s*320px/);
  assert.match(workspaceCss, /env\(safe-area-inset-top\)/);
  assert.match(workspaceCss, /env\(safe-area-inset-bottom\)/);
  assert.match(workspaceCss, /touch-action:\s*manipulation/);
  assert.match(workspaceCss, /:focus-visible[\s\S]*?outline:\s*2px solid/);
  assert.match(workspaceCss, /-webkit-overflow-scrolling:\s*touch/);
  assert.match(workspaceCss, /overflow-wrap:\s*anywhere/);
  assert.match(workspaceCss, /@media\s*\(max-width:\s*420px\)/);
  assert.match(workspaceCss, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
  assert.match(workspaceCss, /height:\s*calc\(100dvh - 70px - env\(safe-area-inset-top\)\)/);
});


test('mobile viewport and primary touch controls meet minimum usability rules', () => {
  assert.match(html, /<meta name="viewport" content="width=device-width, initial-scale=1\.0"/);
  assert.match(workspaceCss, /\.mobile-icon-btn\s*\{[^}]*width:\s*44px;[^}]*height:\s*44px;/s);
  assert.match(workspaceCss, /\.mobile-bottom-item\s*\{[^}]*min-height:\s*50px;/s);
  assert.match(workspaceCss, /\.mobile-sheet-close\s*\{[^}]*width:\s*42px;[^}]*height:\s*42px;/s);
  assert.match(workspaceCss, /\.inspector\s*\{[^}]*height:\s*calc\(100dvh - 78px\)/s);
  assert.match(workspaceCss, /\.shell\s*\{[^}]*grid-template-columns:\s*1fr/s);
  assert.match(workspaceCss, /@media\s*\(max-width:\s*420px\)/);
  assert.match(workspaceCss, /@media\s*\(max-width:\s*900px\)/);
});


test('profile preferences save action is localized in both interface languages', () => {
  assert.match(app, /data-action="save-profile-preferences"[\s\S]*?state\.profilePreferences\.saving \? \(isEnglishInterface\(\) \? 'Saving…' : 'Сохраняю…'\) : \(isEnglishInterface\(\) \? 'Save preferences' : 'Сохранить настройки'\)/);
  assert.match(app, /language: state\.profilePreferences\.language/);
  assert.match(app, /notify_generation: state\.profilePreferences\.notify_generation/);
  assert.match(app, /product_updates: state\.profilePreferences\.product_updates/);
});


test('profile overview presents an accessible account identity card in both languages', () => {
  assert.match(app, /class="profile-identity"/);
  assert.match(app, /class="profile-identity-avatar"/);
  assert.match(app, /isEnglishInterface\(\) \? 'NABEX ACCOUNT' : 'ЛИЧНЫЙ КАБИНЕТ NABEX'/);
  assert.match(css, /profile-identity-avatar/);
  assert.match(css, /overflow-wrap:\s*anywhere/);
});


test('profile generation statistics are localized and clearly scoped to recent history', () => {
  assert.match(app, /isEnglishInterface\(\) \? 'Images' : 'Изображения'/);
  assert.match(app, /isEnglishInterface\(\) \? 'Video' : 'Видео'/);
  assert.match(app, /isEnglishInterface\(\) \? 'Music' : 'Музыка'/);
  assert.match(app, /isEnglishInterface\(\) \? 'Voice' : 'Озвучка'/);
  assert.match(app, /isEnglishInterface\(\) \? 'My generations' : 'Мои генерации'/);
  assert.match(app, /latest 24 records loaded for each history/);
  assert.match(app, /последних загруженных 24 элементов каждой истории/);
  assert.match(app, /profileGenerationStats\(\)\.stats/);
});


test('profile generation cards render proportional status bars and accessible localized labels', () => {
  assert.match(app, /profile-generation-progress/);
  assert.match(app, /profile-generation-statuses/);
  assert.match(app, /role="img" aria-label=/);
  assert.match(app, /item\.completed \/ item\.total \* 100/);
  assert.match(app, /item\.active \/ item\.total \* 100/);
  assert.match(app, /item\.failed \/ item\.total \* 100/);
  assert.match(app, /isEnglishInterface\(\) \? 'Refresh' : 'Обновить'/);
  assert.match(css, /profile-generation-progress \.is-completed/);
  assert.match(css, /profile-generation-progress \.is-active/);
  assert.match(css, /profile-generation-progress \.is-failed/);
});


test('profile preferences are stored per authenticated account for cross-device restore', () => {
  assert.match(app, /apiFetch\('\/api\/workspace\/profile\/preferences'\)/);
  assert.match(app, /method:\s*'PUT'[\s\S]*?start_page:[\s\S]*?product_updates:/);
  assert.match(workspaceApi, /@router\.get\("\/profile\/preferences"\)/);
  assert.match(workspaceApi, /@router\.put\("\/profile\/preferences"\)/);
  assert.match(workspaceApi, /Depends\(get_current_workspace_user\)/);
  assert.match(workspaceApi, /WORKSPACE_PROFILE_PREFERENCES_KEY_PREFIX\s*=\s*"nabex:profile-preferences:v1"/);
  assert.match(workspaceApi, /_workspace_profile_preferences_key\(account_id\)/);
  assert.match(workspaceApi, /await redis_client\.set\(key,/);
  assert.match(workspaceApi, /await redis_client\.get\(key\)/);
});


test('creative studios share consistent accessible control styling', () => {
  for (const studio of ['image-stage-card', 'video-stage-card', 'music-panel', 'voice-editor-card']) {
    assert.ok(css.includes(studio), `Missing shared studio styles for ${studio}`);
  }
  assert.match(css, /:focus-visible[\s\S]*?outline:\s*2px solid/);
  assert.match(css, /scroll-margin-top:\s*20px/);
  assert.match(css, /letter-spacing:\s*-\.025em/);
});


test('Music and Voice editors expose explicit accessible labels', () => {
  assert.match(app, /id="music_ideaText" aria-label="Описание музыкального трека"/);
  assert.match(app, /id="music_lyricsText" aria-label="Текст песни"/);
  assert.match(app, /id="music_songwriterInput" aria-label="Задание для генератора текста песни"/);
  assert.match(app, /id="voice_text" class="voice-textarea" aria-label="Текст для озвучки"/);
});


test('all creative studios guard against narrow viewport overflow', () => {
  assert.match(css, /Small-screen safeguards for all four creative studios/);
  assert.match(css, /@media \(max-width:\s*760px\)[\s\S]*?min-width:\s*0/);
  assert.match(css, /box-sizing:\s*border-box/);
  assert.match(css, /max-width:\s*100%/);
  assert.match(css, /@media \(max-width:\s*420px\)/);
  assert.match(css, /font-size:\s*16px/);
  for (const studio of ['image-stage-card', 'video-stage-card', 'music-panel', 'voice-editor-card']) {
    assert.ok(css.includes(studio), `Missing mobile layout coverage for ${studio}`);
  }
});


test('dark studio secondary text and placeholders meet the contrast styling contract', () => {
  assert.match(css, /Contrast pass: keep secondary labels readable/);
  assert.match(css, /color:\s*#c7d1e6/);
  assert.match(css, /color:\s*#aab6cf/);
  assert.match(css, /profile-generation-total[\s\S]*?color:\s*#b8c4dc/);
});


test('client language selector is visible as a desktop segmented control, workspace and mobile headers', () => {
  const selectors = html.match(/class="global-language-select"/g) || [];
  assert.equal(selectors.length, 2);
  assert.match(html, /class="language-switcher language-switcher--segmented"/);
  assert.match(html, /class="language-option is-active"[^>]*data-language="ru"/);
  assert.match(html, /class="language-option"[^>]*data-language="en"/);
  assert.match(html, /<option value="ru">RU<\/option>/);
  assert.match(html, /<option value="en">EN<\/option>/);
  assert.match(html, /mobile-appbar__tools/);
  assert.match(html, /language-switcher--mobile/);
  assert.match(workspaceCss, /\.language-switcher\s*\{/);
  assert.match(workspaceCss, /\.mobile-appbar__tools\s*\{/);
});

test('language choice is applied immediately and persisted locally and to the signed-in profile', () => {
  assert.match(app, /safeStorageGet\('nabex:interfaceLanguage', 'ru'\)/);
  assert.match(app, /safeStorageSet\('nabex:interfaceLanguage', language\)/);
  assert.match(app, /document\.documentElement\.lang = language/);
  assert.match(app, /target\.matches\?\.\('\.global-language-select'\)/);
  assert.match(app, /saveProfilePreferences\(\)\.catch/);
  assert.match(app, /language: state\.profilePreferences\.language/);
});


test('global language selector handles change events before the empty-id guard', () => {
  const handlerStart = app.indexOf('function handleInputChange(target, eventType = \'change\')');
  const handlerEnd = app.indexOf('\nfunction ', handlerStart + 10);
  assert.ok(handlerStart >= 0 && handlerEnd > handlerStart);
  const handler = app.slice(handlerStart, handlerEnd);
  const selectorIndex = handler.indexOf("target.matches?.('.global-language-select')");
  const guardIndex = handler.indexOf('if (!id) return;');
  assert.ok(selectorIndex >= 0 && guardIndex > selectorIndex);
});


test('premium homepage navigation preserves the live NABEX destinations', () => {
  const navStart = html.indexOf('class="site-primary-nav"');
  const navEnd = html.indexOf('</nav>', navStart);
  assert.ok(navStart >= 0 && navEnd > navStart);
  const nav = html.slice(navStart, navEnd);
  for (const [label, href] of [
    ['Студии', '#showcaseStudios'],
    ['AI-видео', '/ai-video-generator/'],
    ['Блог', '/blog/'],
    ['Мастерская трендов', '/trends'],
  ]) {
    assert.ok(nav.includes(label), label);
    assert.ok(nav.includes('href="' + href + '"'), href);
  }
  assert.match(html, /data-action="open-workspace"[^>]*data-studio="video"/);
  assert.match(html, /Создавайте Image, Video, Music и Voice в одном месте/);
  assert.match(css, /site-primary-nav/);
  assert.match(css, /#7657f6/i);
  assert.match(css, /#080d20/i);
  assert.match(css, /@media\s*\(max-width:\s*740px\)/);
});

test('approved amber-glass header exposes working profile, theme and RU EN controls', () => {
  const headerStart = html.indexOf('<header class="site-topbar site-topbar--premium"');
  const headerEnd = html.indexOf('</header>', headerStart);
  assert.ok(headerStart >= 0 && headerEnd > headerStart);
  const header = html.slice(headerStart, headerEnd);
  assert.match(header, /site-mark[^>]*>A</);
  assert.match(header, /data-action="switch-studio"[^>]*data-studio="profile"/);
  assert.match(header, /data-action="toggle-theme"/);
  assert.match(header, /data-action="set-language"[^>]*data-language="ru"/);
  assert.match(header, /data-action="set-language"[^>]*data-language="en"/);
  assert.match(header, /data-action="open-workspace"[^>]*data-studio="video"/);
  assert.match(header, /class="site-topbar__brand" href="#showcaseView"/);
  assert.match(header, /data-label-ru="Студии" data-label-en="Studios"/);
  assert.match(header, /data-label-ru="Открыть Workspace" data-label-en="Open Workspace"/);
  assert.match(app, /document\.querySelectorAll\('\[data-label-ru\]\[data-label-en\]'\)/);
  assert.match(css, /site-topbar--premium::before/);
  assert.match(css, /language-switcher--segmented/);
  assert.match(css, /site-workspace-button/);
  const languageAction = app.slice(app.indexOf("case 'set-language':"), app.indexOf("case 'toggle-theme':"));
  assert.match(languageAction, /state\.profilePreferences\.language/);
  assert.match(languageAction, /applyProfilePreferences\(\)/);
  assert.match(app, /document\.querySelectorAll\('\.language-option'\)/);
  for (const [source, translated] of [
    ['Студии', 'Studios'],
    ['AI-видео', 'AI Video'],
    ['Блог', 'Blog'],
    ['Мастерская трендов', 'Trend Studio'],
    ['Открыть Workspace', 'Open Workspace'],
  ]) {
    assert.ok(app.includes('"' + source + '": "' + translated + '"'), source);
  }
});

test('premium homepage navigation preserves accessible keyboard focus and compact mobile layout', () => {
  assert.match(css, /site-primary-nav[\s\S]*?transition:/);
  assert.match(css, /:focus-visible/);
  assert.match(css, /@media\s*\(max-width:\s*390px\)/);
  assert.match(html, /aria-label="Основная навигация"/);
});
