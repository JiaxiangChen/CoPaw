# -*- coding: utf-8 -*-
"""Represent model media without retaining binary data or remote URLs."""

from urllib.parse import unquote, urlsplit


def media_descriptor(value):
    """Project recognized image/audio blocks to a small, stable descriptor."""
    if not isinstance(value, dict):
        return None
    kind = value.get("type")
    media_type = {
        "image": "image",
        "image_url": "image",
        "input_image": "image",
        "audio": "audio",
        "audio_url": "audio",
        "input_audio": "audio",
        "output_audio": "audio",
    }.get(kind)
    if media_type is None:
        return None
    source = value.get("source")
    candidate = None
    if isinstance(source, dict) and source.get("type") == "url":
        candidate = source.get("url")
    if candidate is None:
        candidate = (
            value.get("image_url")
            or value.get("audio_url")
            or value.get("url")
            or (value.get("data") if media_type == "audio" else None)
        )
    if isinstance(candidate, dict):
        candidate = candidate.get("url")
    reference = _local_reference(candidate)
    result = {"type": media_type, "media_reference": reference}
    return result


def _local_reference(value):
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    parsed = urlsplit(value)
    if parsed.scheme == "file" and not parsed.netloc:
        path = unquote(parsed.path)
    elif not parsed.scheme and not parsed.netloc:
        path = unquote(parsed.path)
        for prefix in ("/api/files/preview/", "/files/preview/"):
            if path.startswith(prefix):
                path = "/" + path[len(prefix) :].lstrip("/")
                break
    else:
        return None
    if not path.startswith("/") or "\x00" in path:
        return None
    return path


def iter_media_references(value):
    if isinstance(value, dict):
        reference = value.get("media_reference")
        if value.get("type") in ("image", "audio") and isinstance(
            reference,
            str,
        ):
            yield reference
        for item in value.values():
            yield from iter_media_references(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from iter_media_references(item)


def contains_media_reference(value, reference):
    return any(
        candidate == reference for candidate in iter_media_references(value)
    )
