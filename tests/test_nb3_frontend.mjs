import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { webcrypto } from 'node:crypto';
import test from 'node:test';
import assert from 'node:assert/strict';
const source = readFileSync(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
function between(start,end) {
  const a=source.indexOf(start), b=source.indexOf(end,a+start.length);
  assert.ok(a>=0 && b>a,start);
  return source.slice(a,b);
}
function harness(preview, data) {
  const calls=[];
  const apiCalls=[];
  const ctx=vm.createContext({
    NB3_PREVIEW:preview, nb3LiveAvailable:false,
    IMAGE_REGISTRY:{nano_banana_3:{hidden:true}},
    fetch:async(...args)=>{calls.push(args);return {ok:true,json:async()=>data};},
    apiFetch:async(...args)=>{apiCalls.push(args);return {ok:true,json:async()=>data};},
  });
  vm.runInContext(between('const NB3_RESOLUTIONS =','let image26Tariffs = null;'),ctx);
  return {ctx,calls,apiCalls};
}
test('preview is restricted to local loopback and explicitly opted in',()=>{
  const code=between('const NB3_PREVIEW =','const PARTNER_REF_KEY');
  for(const [hostname,query,expected] of [['localhost','?nb3_preview=1',true],['127.0.0.1','',false],['nabex.ru','?nb3_preview=1',false]]){
    const c=vm.createContext({window:{location:{hostname}},BOOT_QUERY:new URLSearchParams(query)});
    assert.equal(vm.runInContext(code+'NB3_PREVIEW',c),expected);
  }
  assert.ok(source.includes('hidden: !(NB3_PREVIEW || nb3LiveAvailable)'));
});
test('all supported resolutions and transparent JPEG normalization',()=>{
  const {ctx}=harness(true);
  for(const resolution of ['1K','2K','4K','8K']){
    const image={resolution,aspectRatio:'21:9',nb3Background:'transparent',nb3Format:'jpeg'};
    ctx.normalizeNb3Settings(image);
    assert.equal(image.resolution,resolution);
    assert.equal(image.nb3Format,'png');
    assert.equal(image.aspectRatio,'21:9');
  }
});
test('preview quote is same-origin and sends no credentials',async()=>{
  const {ctx,calls}=harness(true,{available:true,generation_enabled:false,tokens:{'1K':2,'2K':3,'4K':5,'8K':9}});
  assert.equal(await ctx.loadNb3PreviewTariffs(),true);
  assert.equal(ctx.nb3Tariff('8K'),9);
  assert.equal(calls[0][0],'/api/workspace/image/nano-banana-3/tariffs');
  assert.equal(calls[0][1].credentials,'omit');
});

test('live NB3 tariffs require explicit server generation opt-in',async()=>{
  const data={available:true,generation_enabled:true,preview_validation:false,tokens:{'1K':4,'2K':6,'4K':9,'8K':18}};
  const {ctx,apiCalls}=harness(false,data);
  assert.equal(await ctx.loadNb3LiveTariffs(),true);
  assert.equal(ctx.nb3LiveAvailable,true);
  assert.equal(ctx.IMAGE_REGISTRY.nano_banana_3.hidden,false);
  assert.equal(ctx.nb3Tariff('8K'),18);
  assert.equal(apiCalls[0][0],'/api/workspace/image/nano-banana-3/tariffs');
});

test('live NB3 remains hidden when server generation is disabled or response is preview-only',async()=>{
  const disabled=harness(false,{available:true,generation_enabled:false,tokens:{'1K':4,'2K':6,'4K':9,'8K':18}});
  assert.equal(await disabled.ctx.loadNb3LiveTariffs(),false);
  assert.equal(disabled.ctx.nb3LiveAvailable,false);
  assert.equal(disabled.ctx.IMAGE_REGISTRY.nano_banana_3.hidden,true);
  const previewOnly=harness(false,{available:true,generation_enabled:true,preview_validation:true,tokens:{'1K':4,'2K':6,'4K':9,'8K':18}});
  assert.equal(await previewOnly.ctx.loadNb3LiveTariffs(),false);
  assert.equal(previewOnly.ctx.nb3LiveAvailable,false);
});
test('disabled preview or invalid tariffs never offer a price',async()=>{
  const h=harness(false,{});
  assert.equal(await h.ctx.loadNb3PreviewTariffs(),false);
  assert.equal(h.calls.length,0);
  const bad=harness(true,{available:true,generation_enabled:false,tokens:{'1K':0}});
  assert.equal(await bad.ctx.loadNb3PreviewTariffs(),false);
  assert.equal(bad.ctx.nb3Tariff('1K'),null);
});
test('reference types and size respect provider constraints',()=>{
  const {ctx}=harness(true);
  assert.equal(ctx.nb3ReferenceAllowed({type:'image/webp',size:5},'auto'),true);
  assert.equal(ctx.nb3ReferenceAllowed({type:'image/webp',size:5},'opaque'),false);
  assert.equal(ctx.nb3ReferenceAllowed({type:'image/jpeg',size:51*1024*1024},'auto'),false);
  assert.equal(ctx.nb3ReferenceAllowed({type:'image/png',size:5},'transparent'),true);
});
test('runImage exits before auth or network even if invoked directly',async()=>{
  const messages=[];
  const ctx=vm.createContext({NB3_PREVIEW:true,state:{image:{provider:'nano_banana_3'}},toast:(...args)=>messages.push(args),requireAuth:()=>{throw Error('must not authenticate');}});
  vm.runInContext(between('async function runImage()', 'async function runMidjourneyAction'),ctx);
  await ctx.runImage();
  assert.equal(messages.length,1);
  assert.match(messages[0][2],/генерации пока отключены/);
});

function previewForm() {
  const tariffs = {available:true, generation_enabled:false, tokens:{'1K':2,'2K':3,'4K':5,'8K':9}};
  const {ctx,calls} = harness(true, tariffs);
  const image = {
    provider:'nano_banana_3', mode:'image_to_image', prompt:' test ',
    resolution:'4K', aspectRatio:'16:9', nb3Background:'auto', nb3Format:'webp',
  };
  Object.assign(ctx, {FormData, state:{image}, crypto:{randomUUID:()=> 'test-id'}});
  return {ctx,calls,image,tariffs};
}

test('NB3 serializes 14 files and all server fields and excludes stale references in text mode', async()=>{
  const {ctx,image} = previewForm();
  await ctx.loadNb3PreviewTariffs();
  const files = Array.from({length:14},()=>new Blob(['x'],{type:'image/png'}));
  const form = ctx.buildNb3PreviewForm(image,files,'request');
  assert.equal(form.getAll('source_image').length,14);
  form.delete('source_image');
  assert.deepEqual(Object.fromEntries(form), {
    provider:'nano_banana_3',model:'nano-banana-3',request_id:'request',prompt:'test',
    mode:'image_to_image',resolution:'4K',aspect_ratio:'16:9',background:'auto',
    output_format:'webp',expected_tokens:'5',
  });
  assert.throws(()=>ctx.buildNb3PreviewForm(image,[...files,files[0]],'request'));
  assert.throws(()=>ctx.buildNb3PreviewForm(image,[],'request'));
  image.mode='text_to_image';
  assert.equal(ctx.buildNb3PreviewForm(image,files,'request').has('source_image'),false);
});

test('NB3 rejects combined size and incompatible references after a background change',async()=>{
  const {ctx,image} = previewForm();
  await ctx.loadNb3PreviewTariffs();
  const file = {type:'image/webp',size:40*1024*1024};
  assert.throws(()=>ctx.buildNb3PreviewForm(image,[file,file,file],'request'),/100 МБ/);
  image.nb3Background='transparent';
  assert.throws(()=>ctx.buildNb3PreviewForm(image,[file],'request'),/WebP/);
});

test('NB3 duplicate checks send only one tariff GET and discard unavailable quotes',async()=>{
  const {ctx,calls,image,tariffs} = previewForm();
  image.mode='text_to_image';
  const messages=[];
  Object.assign(ctx,{toast:(...args)=>messages.push(args),render:()=>{},getFile:()=>[]});
  await Promise.all([ctx.checkNb3Preview(),ctx.checkNb3Preview()]);
  assert.equal(calls.length,1);
  assert.match(messages[0][2],/5 ток/);
  tariffs.available=false;
  await ctx.checkNb3Preview();
  assert.equal(ctx.nb3Tariff('4K'),null);
  assert.equal(messages[1][0],'error');
  assert.ok(calls.every(([url,options])=>url.endsWith('/tariffs') && !options.body && !options.method));
});


test('live run transmits UUID and 14 references; retries lost response with same UUID', async()=>{
  const tariffs={available:true,generation_enabled:true,tokens:{'1K':2,'2K':3,'4K':5,'8K':9}};
  const {ctx}=harness(false,tariffs);
  const files=Array.from({length:14},(_,i)=>({file:new Blob([String(i)],{type:'image/png'})}));
  const image={provider:'nano_banana_3',model:'nano-banana-3',mode:'image_to_image',prompt:'test',
    resolution:'4K',aspectRatio:'16:9',nb3Background:'auto',nb3Format:'png'};
  const storage=new Map(),posts=[],messages=[];
  let lost=true;
  Object.assign(ctx,{
    FormData,TextEncoder,crypto:webcrypto,
    safeStorageGet:(key,fallback)=>storage.get(key)??fallback,
    safeStorageSet:(key,value)=>{storage.set(key,value);return true;},
    safeStorageRemove:key=>storage.delete(key),
    state:{image,me:{workspace_user_id:42},authToken:'synthetic'},
    requireAuth:()=>true,syncImageSelection:()=>{},getFile:key=>key==='image.sourceImage'?files:null,
    imageNeedsSourceImage:()=>true,imageNeedsBaseImage:()=>false,saveState:()=>{},render:()=>{},
    toast:(...args)=>messages.push(args),loadBalance:async()=>{},loadImageHistory:async()=>{},
    startImagePolling:()=>{},pushRun:()=>{},currentMeta:()=>({provider:'NB3',model:'NB3'}),
    apiFetch:async(path,options)=>{
      if(path.endsWith('/tariffs')) return {ok:true,json:async()=>tariffs};
      assert.equal(path,'/api/workspace/image/run');
      posts.push(options.body);
      if(lost) throw Error('lost response');
      return {ok:true,json:async()=>({ok:true,generation_id:'synthetic-generation',status:'queued'})};
    },
  });
  await ctx.loadNb3LiveTariffs();
  vm.runInContext(between('async function runImage()', 'async function runMidjourneyAction'),ctx);
  await Promise.all([ctx.runImage(),ctx.runImage()]);
  assert.equal(posts.length,1);
  assert.equal(posts[0].getAll('source_image').length,14);
  assert.equal(posts[0].get('expected_tokens'),'5');
  const id=posts[0].get('request_id');
  assert.match(id,/^[0-9a-f-]{36}$/);
  assert.equal(storage.size,1);
  assert.equal(image.isGenerating,false);
  lost=false;
  await ctx.runImage();
  assert.equal(posts.length,2);
  assert.equal(posts[1].get('request_id'),id);
  assert.equal(storage.size,0);
  assert.equal(image.generationId,'synthetic-generation');
});

test('NB3 pending request survives tariff change and does not store raw prompt or files', async()=>{
  const tariffs={available:true,generation_enabled:true,tokens:{'1K':2,'2K':3,'4K':5,'8K':9}};
  const {ctx}=harness(false,tariffs);
  const storage=new Map();
  Object.assign(ctx,{FormData,TextEncoder,crypto:webcrypto,
    safeStorageGet:(key,fallback)=>storage.get(key)??fallback,
    safeStorageSet:(key,value)=>{storage.set(key,value);return true;},
    safeStorageRemove:key=>storage.delete(key)});
  const image={provider:'nano_banana_3',mode:'text_to_image',prompt:'private example',
    resolution:'1K',aspectRatio:'auto',nb3Background:'auto',nb3Format:'png'};
  await ctx.loadNb3LiveTariffs();
  const first=await ctx.prepareNb3LiveForm(image,[],42);
  tariffs.tokens['1K']=3;
  await ctx.loadNb3LiveTariffs();
  const retry=await ctx.prepareNb3LiveForm(image,[],42);
  assert.equal(first.requestId,retry.requestId);
  assert.equal(retry.form.get('expected_tokens'),'3');
  assert.equal(JSON.stringify([...storage]).includes(image.prompt),false);
  assert.throws(()=>ctx.confirmNb3LiveRequest(retry,{ok:true}),/не подтвердил/);
  assert.equal(storage.size,1);
  const other=await ctx.prepareNb3LiveForm(image,[],43);
  assert.notEqual(other.requestId,retry.requestId);
  assert.equal(storage.size,2);
  Object.assign(ctx,{safeStorageSet:()=>false});
  await assert.rejects(ctx.prepareNb3LiveForm({...image,prompt:'different'},[],42),/безопасно сохранить/);
});
