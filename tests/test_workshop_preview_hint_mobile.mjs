import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
const {chromium}=createRequire(import.meta.url)('playwright');
const browser=await chromium.launch({channel:process.env.NABEX_TEST_BROWSER_CHANNEL || 'msedge'});
const site=new URL('../production/timeweb/site/',import.meta.url);
const origin='http://127.0.0.1:8798';
const hint='Готовое превью можно отправить на модерацию';
try {
 for(const [type,file] of [['photo','cover.png'],['video','preview.mp4']]){
  const page=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  const id='11111111-1111-4111-8111-111111111111',version='22222222-2222-4222-8222-222222222222';
  const draft={id,draft_version_id:version,type,title:'Проверка подсказки',description:'Проверка готового превью',language:'ru',creator_markup_tokens:0,revision:0,version:{id:version,status:'test_required',recipe_json:{model_key:'fixture',mode:type==='photo'?'image_to_image':'image_to_video',prompt:'Fixture'}}};
  const writes=[];
  await page.route('**/*',async route=>{
   const req=route.request(),url=new URL(req.url()),path=url.pathname;
   if(req.method()!=='GET'){writes.push(path);return route.abort();}
   if(url.origin!==origin)return route.abort();
   const fixtures={'/api/workspace/me':{user:{workspace_user_id:31001}},'/api/trends/config':{marketplace_enabled:true,creation_enabled:true},'/api/trends/models':{items:[{model_key:'fixture',type}]},['/api/creator/trends/'+id]:draft};
   if(Object.hasOwn(fixtures,path))return route.fulfill({json:fixtures[path]});
   if(path==='/trends'||/^\/trends[\w-]*\.(js|css)$/.test(path)){
    return route.fulfill({path:fileURLToPath(new URL(path==='/trends'?'trends.html':path.slice(1),site))});
   }
   return route.fulfill({status:404,body:''});
  });
  await page.goto(origin+'/trends?edit='+id);
  await page.locator('[data-action="editor-step"][data-step="3"]').tap();
  assert.equal(await page.getByText(hint,{exact:false}).count(),0);
  await page.getByLabel('Готовое превью для модерации').setInputFiles(fileURLToPath(new URL('./fixtures/ya-lechu/'+file,import.meta.url)));
  await page.getByText(hint,{exact:false}).waitFor();
  await page.getByRole('button',{name:'Далее',exact:true}).tap();
  await page.getByText(hint,{exact:true}).waitFor();
  for(const stale of ['Нужна тестовая генерация','Результат появится после тестовой генерации']){
   assert.equal(await page.getByText(stale,{exact:true}).count(),0);
  }
  assert.ok(await page.getByRole('button',{name:'Отправить на модерацию'}).isEnabled());
  assert.deepEqual(writes,[]);
  console.log(file,'PASS','write requests:',writes.length);
  await page.close();
 }
}finally{await browser.close();}
