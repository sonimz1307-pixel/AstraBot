import { readFileSync } from 'node:fs';
import vm from 'node:vm';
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
  const ctx=vm.createContext({NB3_PREVIEW:preview, fetch:async(...args)=>{calls.push(args);return {ok:true,json:async()=>data};}});
  vm.runInContext(between('const NB3_RESOLUTIONS =','let image26Tariffs = null;'),ctx);
  return {ctx,calls};
}
test('preview is restricted to local loopback and explicitly opted in',()=>{
  const code=between('const NB3_PREVIEW =','const PARTNER_REF_KEY');
  for(const [hostname,query,expected] of [['localhost','?nb3_preview=1',true],['127.0.0.1','',false],['nabex.ru','?nb3_preview=1',false]]){
    const c=vm.createContext({window:{location:{hostname}},BOOT_QUERY:new URLSearchParams(query)});
    assert.equal(vm.runInContext(code+'NB3_PREVIEW',c),expected);
  }
  assert.ok(source.includes('hidden: !NB3_PREVIEW'));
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
  const ctx=vm.createContext({state:{image:{provider:'nano_banana_3'}},toast:()=>{},requireAuth:()=>{throw Error('must not authenticate');}});
  vm.runInContext(between('async function runImage()', 'async function runMidjourneyAction'),ctx);
  await ctx.runImage();
  assert.ok(source.includes("state.image.isGenerating || state.image.provider === 'nano_banana_3' ? 'disabled'"));
});
