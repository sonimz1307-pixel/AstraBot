"""SunoAPI.org V6 client. No billing side effects; callers own idempotent token charging."""
import json
import os
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

BASE_URL = "https://api.sunoapi.org"
MODELS = {"V6", "V6_WILD", "V6_MINI"}
SUNOAPI_MODELS = MODELS | {"V4", "V4_5", "V4_5PLUS", "V4_5ALL", "V5"}


def build_music_generation_payload(
    *, prompt: str, custom_mode: bool, instrumental: bool, model: str,
    title: str = "", style: str = "",
) -> dict:
    """Build the common website and Telegram request for Suno music generation."""
    is_v6 = model in MODELS
    content_field = "lyrics" if is_v6 and custom_mode else "prompt"
    payload = {
        content_field: prompt,
        "customMode": bool(custom_mode),
        "instrumental": bool(instrumental),
        "model": model,
    }
    if is_v6 and not custom_mode:
        title = ""
        style = style or "Follow the musical style described in the prompt"
    if title:
        payload["title"] = title
    if style:
        payload["style"] = style
    return payload


class SunoAPIError(RuntimeError):
    pass

class SunoClient:
    def __init__(self, api_key=None, opener=urlopen):
        self.api_key = api_key or os.environ.get("SUNOAPI_API_KEY")
        if not self.api_key:
            raise ValueError("SUNOAPI_API_KEY is required")
        self._opener = opener

    def _request(self, method, path, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        req = Request(BASE_URL + path, data=body, method=method,
                      headers={"Authorization":"Bearer "+self.api_key,
                               "Content-Type":"application/json",
                               "Accept":"application/json"})
        try:
            with self._opener(req, timeout=30) as response:
                result = json.loads(response.read())
        except (HTTPError, URLError, TimeoutError, ValueError) as exc:
            raise SunoAPIError("SunoAPI request failed") from exc
        if not isinstance(result, dict) or result.get("code") != 200:
            raise SunoAPIError("SunoAPI rejected request")
        data = result.get("data")
        return {} if data is None else data

    def generate_music(self, *, prompt="", style="", lyrics="", model="V6",
                       instrumental=False, callback_url, custom_mode=False,
                       title=None, duration=None):
        if model not in MODELS:
            raise ValueError("Unsupported Suno model")
        if not isinstance(callback_url, str) or not callback_url.startswith("https://"):
            raise ValueError("HTTPS callback URL required")
        if custom_mode and not any((style, lyrics, prompt)):
            raise ValueError("Custom mode requires style, lyrics or prompt")
        if not custom_mode and not any((prompt, style, lyrics)):
            raise ValueError("A prompt, style or lyrics is required")
        if len(prompt)>3000 or len(style)>1000 or len(lyrics)>5000:
            raise ValueError("Prompt, style or lyrics exceeds V6 limits")
        if title is not None and (not custom_mode or len(title)>80):
            raise ValueError("Title requires custom mode and max 80 chars")
        if duration is not None and (not custom_mode or not 10<=duration<=360):
            raise ValueError("Duration requires custom mode and range 10-360")
        payload={"customMode":custom_mode,"instrumental":bool(instrumental),
                 "model":model,"callBackUrl":callback_url}
        for key,value in (("prompt",prompt),("style",style),("lyrics",lyrics),
                          ("title",title),("duration",duration)):
            if value not in (None,""):
                payload[key]=value
        return self._request("POST","/api/v1/generate",payload)

    def get_remaining_credits(self):
        """Read the account credit balance without starting a generation task."""
        balance = self._request("GET", "/api/v1/generate/credit")
        if isinstance(balance, bool) or not isinstance(balance, int) or balance < 0:
            raise SunoAPIError("SunoAPI returned an invalid credit balance")
        return balance

    def get_music_details(self, task_id):
        if not task_id or len(task_id)>128:
            raise ValueError("Invalid task id")
        return self._request("GET","/api/v1/generate/record-info?taskId="+task_id)
