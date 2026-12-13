from urllib.parse import urlsplit

from flask import request


def safe_return(value, default=None):
    """Devuelve una URL local segura o ``default`` si no es valida."""
    if not value:
        return default
    value = value.strip()
    if not value.startswith("/"):
        return default
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return default
    return value


def current_return():
    """Query string actual (sin '?') para conservar filtros."""
    return request.full_path.rstrip("?")
