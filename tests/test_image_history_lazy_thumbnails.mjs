import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const appSource = await readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
const renderStart = appSource.indexOf('function renderImageInspector()');
assert.ok(renderStart >= 0, 'Could not locate renderImageInspector()');
const renderEnd = appSource.indexOf('\nfunction ', renderStart + 1);
const renderBlock = appSource.slice(renderStart, renderEnd > renderStart ? renderEnd : undefined);
const imageTag = renderBlock.match(/<img src="\$\{escapeHtml\(previewUrl\)\}"[^>]*>/);
assert.ok(imageTag, 'Could not locate image history preview image tag');
assert.match(imageTag[0], /\sloading="lazy"/, 'History thumbnails must use native lazy loading');
assert.match(imageTag[0], /\sdecoding="async"/, 'History thumbnails must decode asynchronously');
assert.match(imageTag[0], /\sfetchpriority="low"/, 'History thumbnails must not compete with critical images');
assert.match(imageTag[0], /\swidth="320"/, 'History thumbnails must reserve intrinsic width');
assert.match(imageTag[0], /\sheight="132"/, 'History thumbnails must reserve intrinsic height');
assert.match(imageTag[0], /src="\$\{escapeHtml\(previewUrl\)\}"/, 'Original preview URL must remain unchanged');

console.log('Image history lazy-thumbnail contract passed.');
