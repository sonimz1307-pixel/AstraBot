from pathlib import Path
import os
import re
import shutil
import sys
import tempfile


def change_app(raw):
    def insert(anchor, value, *, after=False):
        nonlocal raw
        assert raw.count(anchor) == 1, f"Unexpected source near {anchor!r}"
        raw = raw.replace(anchor, anchor + value if after else value + anchor, 1)

    ending = b"\r\n" if b"video-workspace-main\">\r\n" in raw else b"\n"
    block = 'async function openVideoDubbing() {\n  if (!requireAuth()) return;\n  const current = document.getElementById(\'videoDubbingDialog\');\n  if (current) return;\n  const base = \'/api/workspace/video/dubbing\';\n  let options;\n  try {\n    options = await (await apiFetch(`${base}/options`)).json();\n  } catch (error) {\n    toast(\'error\', \'Перевод видео недоступен\', error.message);\n    return;\n  }\n  if (!options.enabled) {\n    toast(\'error\', \'Перевод видео пока недоступен\');\n    return;\n  }\n  if (document.getElementById(\'videoDubbingDialog\')) return;\n  const dialog = document.createElement(\'dialog\');\n  dialog.id = \'videoDubbingDialog\';\n  dialog.className = \'result-card\';\n  dialog.setAttribute(\'aria-labelledby\', \'videoDubbingHeading\');\n  dialog.style.cssText = \'width:min(480px, calc(100% - 28px)); max-height:85vh; padding:20px; color:inherit\';\n  dialog.innerHTML = `\n    <form>\n      <h2 id="videoDubbingHeading">Перевести видео</h2>\n      <label class="field">Видео MP4 или MOV до 20 МБ<input type="file" name="file" accept=".mp4,.mov" required></label>\n      <label class="field">Язык озвучки<select name="target_language">${Object.entries(options.languages).map(([code, label]) =>\n        `<option value="${escapeHtml(code)}">${escapeHtml(label)}</option>`).join(\'\')}</select></label>\n      <p>Тариф — 1 токен за каждые начатые ${Number(options.seconds_per_token)} секунд.</p>\n      <p data-dubbing-status role="status" aria-live="polite"></p>\n      <div class="actions compact-gap">\n        <button class="btn primary" type="submit">Рассчитать цену</button>\n        <button class="btn outline" type="button" data-dubbing-close>Закрыть</button>\n      </div>\n      <div class="actions compact-gap" data-dubbing-result></div>\n    </form>`;\n  document.body.append(dialog);\n  dialog.showModal();\n  const form = dialog.querySelector(\'form\');\n  const action = form.querySelector(\'[type="submit"]\');\n  const notice = form.querySelector(\'[data-dubbing-status]\');\n  const result = form.querySelector(\'[data-dubbing-result]\');\n  const activeKey = \'nabex:videoDubbingJob\';\n  let quote = null;\n  let pollTimer;\n  let lastStatus;\n\n  function show(job) {\n    notice.textContent = job.status === \'completed\' ? \'Перевод готов.\' : job.status === \'failed\'\n      ? (job.refunded_tokens ? `Перевод не удался. Возвращено ${job.refunded_tokens} ток.` : job.error_message || \'Перевод не удался.\')\n      : \'Перевожу видео…\';\n    if (job.status !== lastStatus && [\'processing\', \'completed\', \'failed\'].includes(job.status)) {\n      loadBalance().catch(() => {});\n    }\n    lastStatus = job.status;\n    if (job.status === \'completed\') {\n      const video = document.createElement(\'a\');\n      video.className = \'btn outline\';\n      video.href = job.video_url;\n      video.target = \'_blank\';\n      video.rel = \'noopener noreferrer\';\n      video.textContent = \'Открыть MP4\';\n      const subtitles = document.createElement(\'button\');\n      subtitles.type = \'button\';\n      subtitles.className = \'btn outline\';\n      subtitles.textContent = \'Скачать SRT\';\n      subtitles.addEventListener(\'click\', async () => {\n        subtitles.disabled = true;\n        try {\n          const file = await apiFetch(`${base}/${encodeURIComponent(job.id)}/subtitles`);\n          const url = URL.createObjectURL(await file.blob());\n          const download = document.createElement(\'a\');\n          download.href = url;\n          download.download = \'subtitles.srt\';\n          download.click();\n          setTimeout(() => URL.revokeObjectURL(url), 1000);\n        } catch (error) {\n          notice.textContent = error.message;\n        } finally {\n          subtitles.disabled = false;\n        }\n      });\n      result.append(video, subtitles);\n    }\n    if ([\'completed\', \'failed\'].includes(job.status)) {\n      action.disabled = false;\n      action.textContent = \'Рассчитать цену\';\n      form.file.disabled = form.target_language.disabled = false;\n      quote = null;\n      return true;\n    }\n    return false;\n  }\n\n  async function poll(id) {\n    if (!dialog.open) return;\n    try {\n      if (show(await (await apiFetch(`${base}/${encodeURIComponent(id)}`)).json())) return;\n    } catch (error) {\n      if ([401, 403, 404].includes(error.status)) {\n        sessionStorage.removeItem(activeKey);\n        action.disabled = form.file.disabled = form.target_language.disabled = false;\n        notice.textContent = error.message;\n        return;\n      }\n      notice.textContent = `Не удалось обновить статус. Повторяю проверку. ${error.message}`;\n    }\n    if (dialog.open) pollTimer = setTimeout(() => poll(id), 4000);\n  }\n\n  function watch(id) {\n    sessionStorage.setItem(activeKey, id);\n    action.disabled = form.file.disabled = form.target_language.disabled = true;\n    notice.textContent = \'Перевожу видео…\';\n    void poll(id);\n  }\n\n  form.addEventListener(\'change\', () => {\n    quote = null;\n    action.textContent = \'Рассчитать цену\';\n    notice.textContent = \'\';\n    result.replaceChildren();\n  });\n  form.addEventListener(\'submit\', async (event) => {\n    event.preventDefault();\n    action.disabled = true;\n    result.replaceChildren();\n    let watching = false;\n    try {\n      if (quote) {\n        form.file.disabled = form.target_language.disabled = true;\n        await apiFetch(`${base}/run`, {\n          method: \'POST\', headers: { \'Content-Type\': \'application/json\' },\n          body: JSON.stringify({ quote_id: quote.id, cost_tokens: quote.cost_tokens }),\n        });\n        watch(quote.id);\n        watching = true;\n      } else {\n        sessionStorage.removeItem(activeKey);\n        const submitted = new FormData(form);\n        notice.textContent = \'Проверяю длительность видео…\';\n        form.file.disabled = form.target_language.disabled = true;\n        quote = await (await apiFetch(`${base}/quote`, { method: \'POST\', body: submitted })).json();\n        notice.textContent = `Длительность — ${quote.duration_sec} сек. Стоимость — ${quote.cost_tokens} ток.`;\n        action.textContent = `Перевести · ${quote.cost_tokens} ток.`;\n      }\n    } catch (error) {\n      notice.textContent = error.message;\n    } finally {\n      if (!watching) action.disabled = form.file.disabled = form.target_language.disabled = false;\n    }\n  });\n  form.querySelector(\'[data-dubbing-close]\').addEventListener(\'click\', () => dialog.close());\n  dialog.addEventListener(\'close\', () => { clearTimeout(pollTimer); dialog.remove(); });\n  const activeId = sessionStorage.getItem(activeKey);\n  if (activeId) watch(activeId);\n}\n\n'.encode().replace(b"\n", ending)
    insert(b"function renderVideoWorkspace() {", block)
    insert(b'      <div class="workspace-main scroll video-workspace-main">' + ending,
           '        <div class="actions compact-gap"><button class="btn outline" type="button" data-action="open-video-dubbing">Перевести видео</button></div>'.encode() + ending, after=True)
    insert(b"    case 'clear-video-run':", "    case 'open-video-dubbing': void openVideoDubbing(); break;".encode() + ending)
    return raw


def publish(root):
    changes = {}
    for name in ("app.js", "nabex-workspace-loader.js", "index.html"):
        path = root / name
        raw = path.read_bytes()
        if name == "app.js":
            if b"async function openVideoDubbing()" in raw:
                continue
            updated = change_app(raw)
        else:
            pattern = rb"(app\.js\?v=[A-Za-z0-9._-]+)"
            updated, count = re.subn(
                pattern,
                lambda match: match[0] if match[0].endswith(b"-video-dubbing-v1") else match[0] + b"-video-dubbing-v1",
                raw,
            )
            assert count >= 1, name
        if updated != raw:
            changes[path] = (raw, updated)
    if not changes:
        print("VIDEO DUBBING UI ALREADY PRESENT")
        return
    backup = Path(tempfile.mkdtemp(prefix="nabex-video-dubbing-", dir=str(root) if len(sys.argv) > 1 else "/root"))
    for path in changes:
        shutil.copy2(path, backup / path.name)

    def write(path, data):
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as temporary:
            temporary.write(data)
        temp = Path(temporary.name)
        try:
            shutil.copymode(path, temp)
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                stat = path.stat()
                os.chown(temp, stat.st_uid, stat.st_gid)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    written = []
    try:
        for path, (raw, updated) in changes.items():
            assert path.read_bytes() == raw, f"{path.name} changed during publish"
            write(path, updated)
            written.append(path)
    except BaseException:
        for path in reversed(written):
            raw, updated = changes[path]
            if path.read_bytes() == updated:
                write(path, raw)
        raise
    print("VIDEO DUBBING UI PUBLISHED", backup)


if __name__ == "__main__":
    publish(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/var/www/nabex-site"))
