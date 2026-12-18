import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const source = await readFile(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');

const activateStart = source.indexOf('function activateStudio(');
const activateEnd = source.indexOf('\nfunction setAppView(', activateStart);
assert.ok(activateStart >= 0 && activateEnd > activateStart, 'activateStudio must exist');
const activateStudio = source.slice(activateStart, activateEnd);

assert.match(source, /historyLoadedAt:\s*\{[^}]*balance:\s*0/,
  'balance history must have a runtime freshness timestamp');
assert.match(activateStudio, /state\.studio === 'profile'[\s\S]*?!historyCacheFresh\('balance'\)[\s\S]*!state\.balanceHistory\.loading/,
  'profile navigation must load balance history only when stale and not already loading');
assert.doesNotMatch(activateStudio, /loadBalanceHistory\(\{[^}]*force:\s*true/,
  'profile navigation must not force a network refresh on every studio visit');
assert.match(source, /state\.balanceHistory\.loaded = true;\s*runtime\.historyLoadedAt\.balance = Date\.now\(\);/,
  'successful balance history reads must update the freshness timestamp');

const historyBlock = activateStudio.match(/if \(state\.studio === 'history' && state\.authToken\) \{[\s\S]*?\n  \}/)?.[0] || '';
assert.ok(historyBlock, 'history studio activation block must exist');
assert.match(historyBlock, /loadSiteBuilderProjects\(/,
  'history studio must load the project list');
assert.doesNotMatch(historyBlock, /loadSiteBuilderMeta\(/,
  'history studio must not separately request metadata already loaded by loadSiteBuilderProjects');

console.log('Workspace navigation request-cache regression passed.');
