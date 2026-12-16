import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';

const source = readFileSync(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
function between(start, end) {
  const a = source.indexOf(start), b = source.indexOf(end, a + start.length);
  assert.ok(a >= 0 && b > a, start);
  return source.slice(a, b);
}
function harness({refs = 0, mode = 'text_to_image', prices = [2,4], model = 'gpt-image-2.6-flare', preview = false} = {}) {
  const posts = [];
  let current = prices;
  const files = Array.from({length: refs}, (_, i) => ({file: new Blob(['x'], {type:'image/png'}), name: 'ref'+i+'.png'}));
  const state = {image:{provider:'gpt_image_26', model, mode, prompt:'test', resolution:'1K', aspectRatio:'1:1', image26Quality:'high', image26Background:'transparent', image26Format:'webp', isGenerating:false}};
  const noop = () => {};
  const ctx = vm.createContext({state, FormData, GPT_IMAGE26_PREVIEW:preview, requireAuth:()=>true, syncImageSelection:noop,
    getFile:key=>key==='image.sourceImage'?files:null, imageNeedsSourceImage:()=>mode==='image_to_image',
    imageNeedsBaseImage:()=>false, toast:noop, saveState:noop, render:noop, pushRun:noop,
    currentMeta:()=>({provider:'GPT',model:'test'}), startImagePolling:noop,
    loadImageHistory:async()=>{}, loadBalance:async()=>{},
    apiFetch:async(path, opts)=>{
      if(path.endsWith('/tariffs')) return {json:async()=>({tokens:{'gpt-image-2.6-flare':current[0],'gpt-image-2.6-sunburst':current[1]}})};
      assert.equal(path,'/api/workspace/image/run');
      posts.push(opts.body);
      return {json:async()=>({generation_id:'test-id'})};
    }});
  vm.runInContext(between('let image26Tariffs = null;', 'function syncVideoSelection()') +
    between('async function runImage()', 'async function runMidjourneyAction'), ctx);
  return {state, posts, run:()=>ctx.runImage(), load:()=>ctx.loadImage26Tariffs(), cost:()=>ctx.imageRunCost(), setPrices:p=>{current=p;}};
}

test('Render GPT Image 2.6 staging preview derives its matching API and leaves production unchanged',()=>{
  const start = source.indexOf('const PRODUCTION_API_BASE');
  const end = source.indexOf('const DEFAULT_API_BASE', start);
  assert.ok(start >= 0 && end > start);
  const bootstrap = source.slice(start, end);
  const resolve = hostname => vm.runInNewContext(bootstrap + '\nFIXED_API_BASE', {
    window: { location: { hostname } },
  });
  assert.equal(resolve('nabex-gpt-image26-staging-0a4c.onrender.com'), 'https://nabex-gpt-image26-backend-staging-0a4c.onrender.com');
  assert.equal(resolve('nabex-gpt-image26-staging-z91x.onrender.com'), 'https://nabex-gpt-image26-backend-staging-z91x.onrender.com');
  assert.equal(resolve('nabex.ru'), 'https://nabex.ru');
  assert.equal(resolve('other.onrender.com'), 'https://nabex.ru');
});

test('switching Flare and Sunburst preserves edit mode, prompt, and reference files',()=>{
  const state = {image:{provider:'gpt_image_26',model:'gpt-image-2.6-sunburst',mode:'image_to_image',panel:'params',prompt:'keep this prompt'}};
  const IMAGE_REGISTRY = {gpt_image_26:{models:{
    'gpt-image-2.6-flare':{modes:{text_to_image:{},image_to_image:{}}},
    'gpt-image-2.6-sunburst':{modes:{text_to_image:{},image_to_image:{}}},
  }}};
  const references = [{name:'21211.jpg'}];
  let clearOptions = null;
  const clearImageRunState = (options) => {
    clearOptions = options;
    if (!options.keepFiles) references.length = 0;
    if (!options.keepPrompt) state.image.prompt = '';
  };
  const ctx = vm.createContext({state, IMAGE_REGISTRY, clearImageRunState});
  vm.runInContext(between('function selectImageModel(', 'function clearImageRunState('), ctx);
  ctx.selectImageModel('gpt-image-2.6-flare');
  assert.equal(state.image.mode,'image_to_image');
  assert.equal(state.image.prompt,'keep this prompt');
  assert.equal(references[0].name,'21211.jpg');
  assert.deepEqual(JSON.parse(JSON.stringify(clearOptions)),{keepPrompt:true,keepFiles:true});
  ctx.selectImageModel('gpt-image-2.6-sunburst');
  assert.equal(state.image.mode,'image_to_image');
  assert.equal(references[0].name,'21211.jpg');
});

test('server tariffs replace fixed values for both models', async()=>{
  const h=harness({prices:[7,11]});
  assert.equal(h.cost(),null);
  await h.load();
  assert.equal(h.cost(),7);
  h.state.image.model='gpt-image-2.6-sunburst';
  assert.equal(h.cost(),11);
});
test('sixteen references and settings reach actual FormData', async()=>{
  const h=harness({refs:16,mode:'image_to_image'});
  await h.load(); await h.run();
  assert.equal(h.posts.length,1);
  const f=h.posts[0];
  assert.equal(f.getAll('source_image').length,16);
  assert.equal(f.get('quality'),'high');
  assert.equal(f.get('background'),'transparent');
  assert.equal(f.get('output_format'),'webp');
  assert.equal(f.get('expected_tokens'),'2');
});
test('missing or excessive references block submission', async()=>{
  for(const refs of [0,17]){
    const h=harness({refs,mode:'image_to_image'});
    await h.load(); await h.run();
    assert.equal(h.posts.length,0);
  }
});
test('changed price requires a new confirmation', async()=>{
  const h=harness();
  await h.load(); h.setPrices([5,8]); await h.run();
  assert.equal(h.posts.length,0);
  assert.equal(h.cost(),5);
  await h.run();
  assert.equal(h.posts[0].get('expected_tokens'),'5');
});
test('concurrent click and active generation do not send a duplicate POST', async()=>{
  const h=harness();
  await h.load();
  await Promise.all([h.run(),h.run()]);
  await h.run();
  assert.equal(h.posts.length,1);
});
test('invalid tariff blocks generation', async()=>{
  const h=harness({prices:[0,4]});
  assert.equal(await h.load(),false);
  await h.run();
  assert.equal(h.posts.length,0);
});

test('GPT Image 2.6 staging preview is host-gated and never submits a generation', async()=>{
  assert.match(source, /const GPT_IMAGE26_PREVIEW = !!STAGING_PREVIEW_MATCH && BOOT_QUERY\.get\('gpt_image26_preview'\) === '1'/);
  assert.match(source, /state\.image\.provider === 'gpt_image_26' && GPT_IMAGE26_PREVIEW\) \{\s*toast\([\s\S]*?return;/);
  const h = harness({preview:true});
  await h.run();
  assert.equal(h.posts.length,0);
});
