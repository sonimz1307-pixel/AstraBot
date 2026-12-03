import os
from urllib.parse import urlsplit


def _storage_url(url: str, source_base: str, target_base: str) -> str:
    if not source_base or not target_base:
        return url

    try:
        source = urlsplit(source_base.strip().rstrip("/"))
        target = urlsplit(target_base.strip().rstrip("/"))
        link = urlsplit(url)
    except ValueError:
        return url
    if not (
        source.scheme == target.scheme == link.scheme == "https"
        and source.hostname and target.hostname
        and source.username is None and target.username is None
        and source.netloc.lower().removesuffix(":443") == link.netloc.lower().removesuffix(":443")
        and link.path.startswith(source.path + "/storage/v1/")
    ):
        return url

    path = target.path + link.path[len(source.path):]
    return link._replace(netloc=target.netloc, path=path).geturl()


def workspace_storage_download_url(url: str) -> str:
    """Fetch this project's Storage links through the worker's own Supabase URL."""
    return _storage_url(url, os.getenv("WORKSPACE_STORAGE_PUBLIC_URL", ""), os.getenv("SUPABASE_URL", ""))


def workspace_storage_public_url(url: str) -> str:
    """Publish Storage links using the origin reachable by users and providers."""
    return _storage_url(url, os.getenv("SUPABASE_URL", ""), os.getenv("WORKSPACE_STORAGE_PUBLIC_URL", ""))
