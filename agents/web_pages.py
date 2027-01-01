"""Compares the addresses of web pages."""
from urllib.parse import urlsplit


def same_page(address: str) -> str:
    """Without the parts that do not change which page it is."""
    parts = urlsplit(address.strip())
    return f"{(parts.hostname or '').removeprefix('www.')}{parts.path.rstrip('/')}?{parts.query}"
