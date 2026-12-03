"""Externally visible URLs. One rule: PUBLIC_BASE_URL wins when set, else derive from the request."""
from urllib.parse import urlparse

from django.conf import settings


def public_base() -> str:
    return getattr(settings, "PUBLIC_BASE_URL", "") or ""


def absolute_url(request, path: str | None = None) -> str:
    """Absolute URL for `path` (default: the request's own full path incl. query string)."""
    base = public_base()
    if path is None:
        path = request.get_full_path()
    if base:
        return base + (path if path.startswith("/") else "/" + path)
    return request.build_absolute_uri(path)


def websocket_url(request, path: str) -> str:
    """wss:// (or ws:// for an http origin) URL for a WebSocket route on this site."""
    base = public_base()
    if base:
        u = urlparse(base)
        return f"{'wss' if u.scheme == 'https' else 'ws'}://{u.netloc}{path}"
    return f"{'wss' if request.is_secure() else 'ws'}://{request.get_host()}{path}"
