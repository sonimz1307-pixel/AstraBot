import os


def music_cost_tokens(ai: str) -> int:
    if ai == "udio":
        key, default = "WORKSPACE_UDIO_COST_TOKENS", "0"
    else:
        key, default = "WORKSPACE_MUSIC_COST_TOKENS", "2"
    return max(0, int(os.getenv(key) or default))


def render_music_tariffs(html: str) -> str:
    for ai in ("suno", "udio"):
        html = html.replace(f"<!--{ai}-tariff-->", f" • {music_cost_tokens(ai)} ток.", 1)
    return html
