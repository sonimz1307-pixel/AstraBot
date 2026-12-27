"""Local Russian transcription for the isolated Telegram staging endpoint."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile


MODEL_DIR = Path(__file__).resolve().parent / "vosk-model-small-ru-0.22"
MAX_FILE_SIZE = 1024 * 1024
MAX_SECONDS = 15
_model = None
_slot = threading.BoundedSemaphore()


def install_model() -> None:
    if MODEL_DIR.is_dir():
        return
    client = build_opener(NoRedirect())
    url = f"https://alphacephei.com/vosk/models/{MODEL_DIR.name}.zip"
    with tempfile.TemporaryDirectory(dir=MODEL_DIR.parent) as tmp:
        archive = Path(tmp) / "model.zip"
        with client.open(url, timeout=40) as source, archive.open("wb") as target:
            shutil.copyfileobj(source, target)
        with archive.open("rb") as source:
            digest = sha256()
            for chunk in iter(lambda: source.read(65536), b""):
                digest.update(chunk)
        if digest.hexdigest() != "961d5ff98a17f4aa6de69864d0aa71fa5bac682301d2b5d17a3f24c5c99a46d4":
            raise ValueError("Unexpected Vosk model checksum")
        with ZipFile(archive) as model_zip:
            model_zip.extractall(tmp)
        (Path(tmp) / MODEL_DIR.name).rename(MODEL_DIR)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _download_voice(file_id: str) -> bytes:
    token = os.environ["STAGING_TELEGRAM_BOT_TOKEN"]
    base = "https://api.telegram.org"
    client = build_opener(NoRedirect())
    request = Request(
        f"{base}/bot{token}/getFile",
        json.dumps({"file_id": file_id}).encode(),
        {"Content-Type": "application/json"},
    )
    with client.open(request, timeout=4) as response:
        path = json.load(response)["result"]["file_path"]
    if not re.fullmatch(r"voice/[A-Za-z0-9_.-]+", path):
        raise ValueError("Unexpected Telegram voice path")
    with client.open(f"{base}/file/bot{token}/{quote(path)}", timeout=4) as response:
        audio = response.read(MAX_FILE_SIZE + 1)
    if not 0 < len(audio) <= MAX_FILE_SIZE:
        raise ValueError("Invalid voice file size")
    return audio


def transcribe(audio: bytes) -> str:
    from imageio_ffmpeg import get_ffmpeg_exe
    from vosk import KaldiRecognizer, Model

    global _model
    pcm = subprocess.run(
        [get_ffmpeg_exe(), "-nostdin", "-v", "error", "-protocol_whitelist", "pipe",
         "-f", "ogg", "-i", "pipe:0", "-t", str(MAX_SECONDS), "-ar", "16000",
         "-ac", "1", "-f", "s16le", "pipe:1"],
        input=audio, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=5, check=True,
    ).stdout
    if _model is None:
        _model = Model(str(MODEL_DIR))
    recognizer = KaldiRecognizer(_model, 16000)
    phrases = []
    for offset in range(0, len(pcm), 8000):
        if recognizer.AcceptWaveform(pcm[offset:offset + 8000]):
            phrases.append(json.loads(recognizer.Result())["text"])
    phrases.append(json.loads(recognizer.FinalResult())["text"])
    return " ".join(filter(None, phrases))


def voice_reply(voice: dict) -> str:
    if (type(voice.get("duration")) is not int or not 1 <= voice["duration"] <= MAX_SECONDS
            or not isinstance(voice.get("file_id"), str) or not voice["file_id"]):
        return f"Запишите голосовой вопрос длительностью до {MAX_SECONDS} секунд."
    if not _slot.acquire(blocking=False):
        return "Распознавание занято. Попробуйте ещё раз через несколько секунд."
    try:
        text = transcribe(_download_voice(voice["file_id"]))
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return "Не удалось распознать голосовое. Попробуйте отправить его ещё раз."
    finally:
        _slot.release()
    if not text:
        return "Не удалось разобрать речь. Попробуйте записать вопрос в тихом месте."
    answer = "Понял вопрос. В этом тестовом режиме можно проверить распознавание речи."
    if re.search(r"\bдва плюс два\b", text):
        answer = "Два плюс два — четыре."
    return f"Распознано · Staging\n{text}\n\n{answer}"


def send_voice_reply(chat_id: int, voice: dict) -> None:
    text = voice_reply(voice)
    token = os.environ["STAGING_TELEGRAM_BOT_TOKEN"]
    request = Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json.dumps({"chat_id": chat_id, "text": text}).encode(),
        {"Content-Type": "application/json"},
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=5) as response:
            if not json.load(response).get("ok"):
                raise RuntimeError("Telegram declined staging voice reply")
    except (OSError, ValueError) as error:
        raise RuntimeError("Failed to deliver staging voice reply") from None


if __name__ == "__main__":
    install_model()
