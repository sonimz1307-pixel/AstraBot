"""ToAPIs task interface for Nano Banana Pro. The caller persists the task ID."""

from urllib.parse import quote, urlsplit

import httpx


MODEL = "gemini-3-pro-image-preview"
ENDPOINT = "https://api.toapis.com/v1/images/generations"


async def submit(client: httpx.AsyncClient, key: str, prompt: str, resolution: str,
                 aspect_ratio: str, image_urls: tuple[str, ...] = ()) -> str:
    if not key or not prompt.strip() or resolution not in {"1K", "2K", "4K"}:
        raise ValueError("Missing key, prompt or supported resolution")
    if len(image_urls) > 14:
        raise ValueError("Too many reference images")
    payload = {"model": MODEL, "prompt": prompt, "metadata": {"resolution": resolution}, "n": 1}
    if aspect_ratio != "match_input_image":
        payload["size"] = aspect_ratio
    for url in image_urls:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.hostname == "api.telegram.org":
            raise ValueError("A hosted image URL is required")
    if image_urls:
        payload["image_urls"] = list(image_urls)
    response = await client.post(ENDPOINT, json=payload, headers={"Authorization": f"Bearer {key}"})
    response.raise_for_status()
    task = response.json()
    if not isinstance(task.get("id"), str) or not task["id"].strip():
        raise ValueError("Missing ToAPIs task ID")
    return task["id"]


async def read_result(client: httpx.AsyncClient, key: str, task_id: str) -> str | None:
    response = await client.get(f"{ENDPOINT}/{quote(task_id, safe='')}",
                                headers={"Authorization": f"Bearer {key}"})
    response.raise_for_status()
    task = response.json()
    if task.get("status") in {"queued", "pending", "in_progress", "processing"}:
        return None
    if task.get("status") != "completed":
        raise ValueError(f"Unexpected or unsuccessful image task status: {task.get('status')}")
    for image in (task.get("result") or {}).get("data", []):
        url = image.get("url")
        if isinstance(url, str) and urlsplit(url).scheme == "https" and urlsplit(url).hostname:
            return url
    raise ValueError("Completed image task contains no image URL")
