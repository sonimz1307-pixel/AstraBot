const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '..', 'webapp_kling.html'), 'utf8').replace(/\r\n/g, '\n');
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

/* Exercise actual capture/apply functions; only DOM controls and unrelated
 * layout updates are simulated. No live Telegram or generation calls. */
function actualVideoEnvironment(provider, values, getters){
  const controls = new Map(Object.entries(values).map(([id,value])=>[
    '#'+id, typeof value==='boolean'?{checked:value}:{value:String(value)}
  ]));
  controls.set('#remember_video_settings',{checked:true,addEventListener(){}});
  const selected={provider}, shared=new Map();
  const ctx=vm.createContext({
    window:{Telegram:{WebApp:{initDataUnsafe:{user:{id:101}}}},location:{search:''}},
    URLSearchParams,
    localStorage:{getItem:k=>shared.get(k)??null,setItem:(k,v)=>shared.set(k,String(v))},
    qs:s=>controls.get(s)??null,
    qsa:s=>{
      const match=s.match(/name="([^"]+)"/);
      if(!match)return [];
      const name=match[1];
      return ['text','image','omni','edit','extend','happywan','wan3','seedance','kling','25','kie','3_0_new','high','standard','seedance-2.5'].map(value=>({
        value,get checked(){return selected[name]===value;},
        set checked(flag){if(flag)selected[name]=value;else if(selected[name]===value)delete selected[name];}
      }));
    },
    getProvider:()=>selected.provider,
    updateProviderUI(){},updateCostUI(){},updateKlingUI(){},updateSeedanceUI(){},
    updateWan3UI(){},updateHappyWanUI(){},updateGrokUI(){},updateOmniUI(){},
    setVeoAdvancedEnabled(){},
    ...getters
  });
  vm.runInContext(html.slice(start,end),ctx);
  return {ctx,controls,selected,shared,run:s=>vm.runInContext(s,ctx)};
}
test('real HappyWan capture and restore preserves edit constraints and audio',()=>{
  const a=actualVideoEnvironment('happywan',
    {happywan_duration:8,happywan_resolution:'1080P',happywan_aspect:'16:9',happywan_audio:false},
    {getHappyWanFlow:()=> 'edit'});
  a.run('persistRememberedSettings()');
  const saved=JSON.parse(a.shared.get('astrabot:tgVideoRememberedSettings:v2:101'))['happywan::happywan/video'];
  assert.equal(saved.duration,-1);
  assert.equal(saved.aspect_ratio,'adaptive');
  assert.equal(saved.enable_audio,false);
  a.controls.get('#happywan_resolution').value='480P';
  a.controls.get('#happywan_audio').checked=true;
  assert.equal(a.run('restoreRememberedSettings()'),true);
  assert.equal(a.controls.get('#happywan_resolution').value,'1080P');
  assert.equal(a.controls.get('#happywan_audio').checked,false);
  assert.equal(a.controls.get('#happywan_duration').value,'8');
});
test('real Wan 3 capture and restore keeps duration and selected resolution',()=>{
  const a=actualVideoEnvironment('wan3',
    {wan3_duration:12,wan3_resolution:'720p',wan3_aspect:'16:9',wan3_audio:false},
    {getWan3Flow:()=> 'omni'});
  a.run('persistRememberedSettings()');
  a.controls.get('#wan3_duration').value='5';
  a.controls.get('#wan3_resolution').value='480p';
  assert.equal(a.run('restoreRememberedSettings()'),true);
  assert.equal(a.controls.get('#wan3_duration').value,'12');
  assert.equal(a.controls.get('#wan3_resolution').value,'720p');
  assert.equal(a.selected.wan3_flow,'omni');
});
test('real Seedance 2.5 capture and restore keeps the selected variant',()=>{
  const a=actualVideoEnvironment('seedance',
    {seedance_duration:10,seedance_aspect:'9:16'},
    {getSeedanceVariant:()=> '25',getSeedance25Model:()=> 'seedance-2.5',getSeedance25Flow:()=> 'image'});
  a.run('persistRememberedSettings()');
  a.controls.get('#seedance_duration').value='5';
  assert.equal(a.run('restoreRememberedSettings()'),true);
  assert.equal(a.selected.seedance_variant,'25');
  assert.equal(a.selected.seedance25_model,'seedance-2.5');
  assert.equal(a.selected.seedance25_flow,'image');
  assert.equal(a.controls.get('#seedance_duration').value,'10');
});
test('real Kling capture does not read or restore private shot drafts',()=>{
  const a=actualVideoEnvironment('kling',
    {kling3_new_duration:5,kling3_new_aspect:'16:9',kling3_new_audio:true},
    {getKlingVersion:()=> '3_0_new',getKling3NewGenMode:()=> 'text',
     getKling3NewQuality:()=> 'high',getKling3NewAudio:()=>true,
     getKling3NewDuration:()=>5,getKling3NewAspect:()=> '16:9',
     getK3NShotStore(){throw Error('private shots must not be read');}});
  a.ctx.window.__k3n_shots_store=[{prompt:'private draft'}];
  a.run('persistRememberedSettings()');
  const stored=JSON.parse(a.shared.get('astrabot:tgVideoRememberedSettings:v2:101'));
  assert.equal(stored['kling::3_0_new'].quality,'high');
  assert.equal(JSON.stringify(stored).includes('private draft'),false);
  assert.equal(a.run('restoreRememberedSettings()'),true);
  assert.equal(a.ctx.window.__k3n_shots_store[0].prompt,'private draft');
});
