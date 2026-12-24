"""Serve the pinned frontend and restricted Workspace API on one CI origin."""
import re
from pathlib import Path
from fastapi.responses import Response
from starlette.staticfiles import StaticFiles
from workshop_release_staging import app as staging_api

SITE = Path(__file__).resolve().parents[1] / "production/timeweb/site"
static = StaticFiles(directory=SITE, html=True)

async def app(scope, receive, send):
    path = scope.get("path", "")
    if scope["type"] == "lifespan" or path.startswith("/api/") or path == "/qa-health":
        await staging_api(scope, receive, send)
    elif path == "/nabex-payments.js":
        # The protected production asset is absent from the snapshot, but the
        # frontend loader waits for it. Payments stay disabled in this run.
        await Response("// Payments disabled in Workspace staging QA.", media_type="application/javascript")(scope, receive, send)
    elif path == "/qa-video-library":
        await Response(library_page(), media_type="text/html")(scope, receive, send)
    elif path in {"/", "/index.html"}:
        html = (SITE / "index.html").read_text(encoding="utf-8")
        # Start the same runtime eagerly on CI and preserve the full DOM.
        html = html.replace("</body>", '<script defer src="/app.js?v=video-history-render-v1"></script></body>', 1)
        await Response(html, media_type="text/html")(scope, receive, send)
    elif path == "/app.js":
        source = (SITE / "app.js").read_text(encoding="utf-8")
        source, count = re.subn(r"^const FIXED_API_BASE = [\s\S]*?;\n",
                                "const FIXED_API_BASE = window.location.origin;\n", source, count=1, flags=re.MULTILINE)
        assert count == 1
        await Response(source, media_type="application/javascript")(scope, receive, send)
    else:
        await static(scope, receive, send)


def library_page():
    source = (SITE / "app.js").read_text(encoding="utf-8")
    functions = []
    for name in ("setVideoPanel", "loadVideoHistory", "renderVideoInspector", "downloadWorkspaceVideo"):
        match = re.search(r"^(?:async )?function " + name + r"\([^\n]*\) \{[\s\S]*?^\}", source, re.M)
        if not match:
            raise RuntimeError("Missing expected frontend function: " + name)
        functions.append(match[0])
    return '''<!doctype html><meta charset="utf-8"><title>Workspace video library QA</title>
<button data-action="show-video-library" id="open">История видео</button><main id="view"></main>
<script>
const state={authToken:localStorage.getItem('astrabot:authToken'),studio:'video',video:{panel:'params',provider:'kling',model:'preview',mode:'text'},history:{items:[],limit:24}};
const VIDEO_REGISTRY={kling:{name:'Kling'}};
const syncVideoSelection=()=>{},saveState=()=>{},videoProviderConfig=()=>({models:{}}),videoModelConfig=()=>({modes:{}});
const escapeHtml=(x)=>String(x??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),trimText=(x)=>x,historyStatusTone=()=>'',historyStatusLabel=()=> 'Готово',formatDate=()=>'';
const queueWorkspaceHistoryRead=(kind,options,read)=>read(state.authToken);
const apiFetch=async(path)=>{const r=await fetch(path,{headers:{Authorization:'Bearer '+state.authToken}});if(!r.ok)throw Error('HTTP '+r.status);return r;};
const requireAuth=()=>Boolean(state.authToken),toast=()=>{};
function render(){document.querySelector('#view').innerHTML=state.video.panel==='library'?renderVideoInspector():'';};
''' + "\n".join(functions) + '''
document.querySelector('#open').onclick=()=>setVideoPanel('library');
document.querySelector('#view').onclick=event=>{
  const source=event.target.closest('[data-action="use-history-item"]');
  if(!source)return;
  const id=source.dataset.generationId;
  const button=document.createElement('button');
  button.textContent='Скачать видео';
  button.dataset.action='download-video-result';
  button.dataset.generationId=id;
  button.onclick=()=>downloadWorkspaceVideo(id);
  document.querySelector('#view').appendChild(button);
};
</script>'''
