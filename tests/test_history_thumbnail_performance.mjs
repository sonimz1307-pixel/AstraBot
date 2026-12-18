import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const app = await readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');

function sectionBetween(source, start, end) {
  const from = source.indexOf(start);
  assert.notEqual(from, -1, 'Missing section: ' + start);
  const to = source.indexOf(end, from + start.length);
  assert.notEqual(to, -1, 'Missing end marker: ' + end);
  return source.slice(from, to);
}

const imageHistoryLoader = sectionBetween(app, 'async function loadImageHistory(', 'async function loadImageHistoryItem(');
const videoHistoryLoader = sectionBetween(app, 'async function loadVideoHistory(', 'async function loadImageHistory(');
const imageHistoryRenderer = sectionBetween(app, 'function renderImageInspector()', 'function renderImageModeFields()');
const videoHistoryRenderer = sectionBetween(app, 'function renderVideoInspector()', 'function renderKling3NewShotsPanel()');

for (const [name, loader] of [['image', imageHistoryLoader], ['video', videoHistoryLoader]]) {
  assert.match(loader, /limit:\s*String\(limit\)/, name + ' history must request a bounded page size');
  assert.match(loader, /offset:\s*String\(requestOffset\)/, name + ' history must use offset pagination');
  assert.match(loader, /append\s*\?\s*Math\.max\(0,\s*Number\(state\.[\w]+\.offset\)/, name + ' history must advance pages without restarting at zero');
  assert.match(loader, /knownIds\s*=\s*new Set/, name + ' history must deduplicate appended rows');
}

assert.match(imageHistoryRenderer, /item\.thumbnail_url\s*\|\|\s*imageHistoryUrl\(item\)/, 'Image history should prefer a lightweight thumbnail when available');
assert.match(imageHistoryRenderer, /loading="lazy" decoding="async" fetchpriority="low"/, 'Image history thumbnails must be lazy, asynchronously decoded and low priority');
assert.match(videoHistoryRenderer, /item\.thumbnail_url[\s\S]{0,260}loading="lazy" decoding="async" fetchpriority="low"/, 'Video history thumbnails must be lazy, asynchronously decoded and low priority');
assert.match(imageHistoryRenderer, /width="320" height="132"/, 'Image thumbnail dimensions should reserve layout space');
assert.match(videoHistoryRenderer, /width="320" height="132"/, 'Video thumbnail dimensions should reserve layout space');

console.log('NABEX history performance contract passed: bounded pagination, append deduplication, lazy low-priority thumbnails and reserved thumbnail dimensions.');
