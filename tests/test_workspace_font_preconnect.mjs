import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const html = await readFile(new URL('../web_workspace_frontend/index.html', import.meta.url), 'utf8');
const googleFonts = html.indexOf('href="https://fonts.googleapis.com/css2?family=Inter');
const preconnectApi = html.indexOf('<link rel="preconnect" href="https://fonts.googleapis.com">');
const preconnectStatic = html.indexOf('<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>');
assert.ok(preconnectApi >= 0, 'Google Fonts API origin must be preconnected');
assert.ok(preconnectStatic >= 0, 'Google Fonts static origin must be preconnected with crossorigin');
assert.ok(preconnectApi < googleFonts && preconnectStatic < googleFonts,
  'Font preconnect hints must appear before the stylesheet');
console.log('Workspace font preconnect contract passed.');
