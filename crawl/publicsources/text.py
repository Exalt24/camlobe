"""Cleaning helpers shared by the pipelines. No Scrapy imports, so they are easy to test."""
import hashlib
import html
import re
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

_INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿­"), None)
_TRACKING = {"fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "ref", "ref_src", "spm"}
_WS = re.compile(r"\s+")
_BLOCK_TAGS = re.compile(r"</?(p|div|br|li|ul|ol|h[1-6]|blockquote|tr)\b[^>]*>", re.I)
_SCRIPTS = re.compile(r"<(script|style)\b.*?</\1>", re.I | re.S)
_TAGS = re.compile(r"</?[A-Za-z!][^>]*>")


def clean_text(value):
    """Plain text from text or HTML: tags dropped, entities decoded, one space between words."""
    if value is None:
        return ""
    text = str(value)
    if "<" in text:
        text = _SCRIPTS.sub(" ", text)
        text = _BLOCK_TAGS.sub(" ", text)
        text = _TAGS.sub("", text)
    text = html.unescape(text)
    text = unicodedata.normalize("NFKC", text).translate(_INVISIBLE)
    return _WS.sub(" ", text).strip()


def canonical_url(url, base=None):
    """One address per page: lower case host, no fragment, no tracking parameters, sorted query."""
    if not url:
        return ""
    url = str(url).strip()
    if base:
        url = urljoin(base, url)
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    port = parts.port
    if port and not ((parts.scheme == "http" and port == 80) or (parts.scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    query = sorted(
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING
    )
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return urlunsplit((parts.scheme, host, path, urlencode(query), ""))


def parse_date(value):
    """An aware UTC datetime from an RFC 822 date, an ISO 8601 string or epoch seconds. None if unreadable."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        dt = datetime.fromtimestamp(float(value), tz=timezone.utc)
    else:
        text = str(value).strip()
        if re.fullmatch(r"\d{9,11}(\.\d+)?", text):
            dt = datetime.fromtimestamp(float(text), tz=timezone.utc)
        else:
            try:
                dt = parsedate_to_datetime(text)
            except (TypeError, ValueError, IndexError):
                dt = None
            if dt is None:
                try:
                    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
                except ValueError:
                    return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def stable_key(source, address):
    """The same mention gets the same key on every run: a hash of its source and its canonical address."""
    return hashlib.sha256(f"{source}\n{address}".encode("utf-8")).hexdigest()[:32]


MIN_BODY_FOR_CONTENT_HASH = 40


def content_hash(author, title, body):
    """Hash of the words, for the same text posted under two addresses. None for a body too short to prove anything."""
    if len(body or "") < MIN_BODY_FOR_CONTENT_HASH:
        return None
    norm = "\n".join(re.sub(r"[^\w]+", " ", (s or "").casefold()).strip() for s in (author, title, body))
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]
