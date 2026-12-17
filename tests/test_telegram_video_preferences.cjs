const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '..', 'webapp_kling.html'), 'utf8');
const start = html.indexOf('    function videoPreferenceKeys(){');
const end = html.indexOf('    // Init\n    initRememberedSettingsUi();', start);
assert.ok(start >= 0 && end > start);
function environment(userId, shared = new Map(), search = ''){
  const reads = [], writes = [];
  const toggle = {checked: true, addEventListener() {}};
  const ctx = vm.createContext({
    window: {Telegram: {WebApp: {initDataUnsafe: {user: {id:userId}}}}, location:{search}},
    URLSearchParams,
    localStorage: {getItem(k){reads.push(k); return shared.get(k) ?? null;},
                   setItem(k,v){writes.push(k); shared.set(k,String(v));}},
    qs(s){return s === '#remember_video_settings' ? toggle : null;},
    qsa(){return [];},
    getProvider(){return 'happywan';},
    updateProviderUI(){}, updateCostUI(){},
  });
  vm.runInContext(html.slice(start,end), ctx);
  vm.runInContext(`
    captureRememberedSettings = () => ({provider:'happywan', resolution:'720P', duration:5, enable_audio:true, prompt:'secret', kling3NewShots:[{prompt:'secret'}], photo_file_ids:['secret']});
    getCurrentRememberedModelKey = () => 'happywan::happywan/video';
    applyRememberedSettings = (value) => { globalThis.restored = value; return true; };
  `,ctx);
  return {ctx,reads,writes,toggle,shared,run:s=>vm.runInContext(s,ctx)};
}
test('device preferences isolated by Telegram account and exclude drafts',()=>{
  const a=environment(101);
  a.run('persistRememberedSettings()');
  assert.equal(a.writes.length,2);
  assert.ok(a.writes.every(k=>k.endsWith(':v2:101')));
  const stored=JSON.parse(a.shared.get('astrabot:tgVideoRememberedSettings:v2:101'));
  assert.deepEqual(stored['happywan::happywan/video'],{provider:'happywan',resolution:'720P',duration:5,enable_audio:true});
  const b=environment(202,a.shared);
  b.run('restoreRememberedSettings()');
  assert.ok(b.reads.every(k=>k.endsWith(':v2:202')));
  assert.equal(b.ctx.restored?.resolution,undefined);
  a.run('restoreRememberedSettings()');
  assert.equal(a.ctx.restored.resolution,'720P');
});
test('unknown account neither reads nor writes shared keys',()=>{
  const a=environment(undefined);
  a.run('initRememberedSettingsUi(); persistRememberedSettings(); restoreRememberedSettings()');
  assert.equal(a.toggle.disabled,true);
  assert.equal(a.reads.length,0);
  assert.equal(a.writes.length,0);
});
test('old unscoped data is not read or restored',()=>{
  const shared=new Map([['astrabot:tgVideoRememberedSettings',JSON.stringify({__last_key:'happywan::happywan/video','happywan::happywan/video':{resolution:'1080P',prompt:'private'}})],['astrabot:tgVideoSettingsLock','1']]);
  const a=environment(101,shared);
  a.run('initRememberedSettingsUi(); restoreRememberedSettings()');
  assert.equal(a.toggle.checked,false);
  assert.ok(a.reads.every(k=>k.endsWith(':v2:101')));
  assert.equal(a.ctx.restored,undefined);
});
test('malformed storage and injected nested fields fail safely',()=>{
  const a=environment(101);
  a.shared.set('astrabot:tgVideoRememberedSettings:v2:101','null');
  assert.equal(a.run('restoreRememberedSettings()'),false);
  a.run('persistRememberedSettings()');
  assert.ok(a.shared.get('astrabot:tgVideoRememberedSettings:v2:101').includes('720P'));
  const clean=a.run("sanitizeVideoPreferences({provider:'kling',duration:5,kling3NewShots:[{prompt:'secret'}],aspect_ratio:{x:1},prompt:'secret'})");
  assert.deepEqual(JSON.parse(JSON.stringify(clean)),{provider:'kling',duration:5});
});

test('reply keyboard without initData restores only its opaque device namespace',()=>{
  const scopeA='a'.repeat(64), scopeB='b'.repeat(64);
  const a=environment(undefined,new Map(),'?video_pref_scope='+scopeA);
  a.run('persistRememberedSettings()');
  assert.equal(a.writes.length,2);
  assert.ok(a.writes.every(k=>k.endsWith(':scope:'+scopeA)));
  const b=environment(undefined,a.shared,'?video_pref_scope='+scopeB);
  assert.equal(b.run('restoreRememberedSettings()'),false);
  assert.ok(b.reads.every(k=>k.endsWith(':scope:'+scopeB)));
  const reopened=environment(undefined,a.shared,'?video_pref_scope='+scopeA);
  assert.equal(reopened.run('restoreRememberedSettings()'),true);
  assert.equal(reopened.ctx.restored.resolution,'720P');
});
test('invalid launch scope rejected and actual Telegram user takes precedence',()=>{
  const invalid=environment(undefined,new Map(),'?video_pref_scope=123');
  invalid.run('initRememberedSettingsUi(); persistRememberedSettings()');
  assert.equal(invalid.toggle.disabled,true);
  assert.equal(invalid.writes.length,0);
  const identified=environment(202,new Map(),'?video_pref_scope='+'a'.repeat(64));
  identified.run('persistRememberedSettings()');
  assert.ok(identified.writes.every(k=>k.endsWith(':v2:202')));
});
