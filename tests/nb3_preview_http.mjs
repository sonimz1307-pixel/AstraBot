import {readFileSync} from 'node:fs';
import {randomUUID} from 'node:crypto';
import {setTimeout as delay} from 'node:timers/promises';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import test from 'node:test';

const origin = 'http://127.0.0.1:8765';
const source = readFileSync(new URL('../web_workspace_frontend/app.js', import.meta.url), 'utf8');
const code = source.slice(source.indexOf('const NB3_RESOLUTIONS ='), source.indexOf('let image26Tariffs = null;'));

test('preview button validates native multipart data with the loopback server', async()=>{
  const messages = [];
  const posts = [];
  const image = {provider:'nano_banana_3', prompt:'test', mode:'image_to_image',
    resolution:'4K', aspectRatio:'auto', nb3Background:'auto', nb3Format:'png'};
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64');
  const files = Array.from({length:14},()=>({file:new Blob([png],{type:'image/png'})}));
  const ctx = vm.createContext({
    NB3_PREVIEW:true, FormData, crypto:{randomUUID}, state:{image}, render:()=>{},
    getFile:()=>files, toast:(...args)=>messages.push(args),
    fetch:async(path,options)=>{
      assert.ok(['/api/workspace/image/nano-banana-3/tariffs','/api/workspace/image/nano-banana-3/validate'].includes(path));
      assert.equal(options.credentials,'omit');
      if(options.method==='POST') posts.push(options.body);
      return fetch(origin+path,options);
    },
  });
  vm.runInContext(code,ctx);
  for(let i=0;i<30 && !await ctx.loadNb3PreviewTariffs();i++) await delay(200);
  assert.equal(ctx.nb3Tariff('4K'),5);
  await Promise.all([ctx.checkNb3Preview(true),ctx.checkNb3Preview(true)]);
  assert.equal(posts.length,1);
  assert.equal(messages[0][1],'Сервер подтвердил параметры');
  assert.equal(posts[0].getAll('source_image').length,14);
  posts[0].set('expected_tokens','1');
  await assert.rejects(ctx.validateNb3Preview(posts[0]),/Тариф изменился/);
  files[0].file=new Blob(['invalid'],{type:'image/png'});
  await ctx.checkNb3Preview(true);
  assert.equal(messages.at(-1)[0],'error');
  image.mode='text_to_image';
  await ctx.checkNb3Preview(true);
  assert.equal(messages.at(-1)[1],'Сервер подтвердил параметры');
  assert.equal(posts.at(-1).has('source_image'),false);
});
