"""Short-lived, process-local access to full MCP results behind bounded previews."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from collections import OrderedDict

from pydantic import StrictInt

_TTL = 600
_CAPACITY = 64 * 1024 * 1024
_CHUNK = 32768
_cache: OrderedDict[str, tuple[float, bytes, str]] = OrderedDict()
_lock = threading.Lock()


def _expire(now: float) -> None:
    while _cache and next(iter(_cache.values()))[0] <= now:
        _cache.popitem(last=False)


def keep(payload: dict) -> dict:
    """Keep an immutable pre-clamp snapshot. Tokens grant read access, never accept paths."""
    data = json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":")).encode()
    if len(data) > _CAPACITY:
        return dict(
            available=False, total_bytes=len(data), reason="Response exceeds cache capacity"
        )
    token = secrets.token_hex(24)
    digest = hashlib.sha256(data).hexdigest()
    with _lock:
        now = time.monotonic()
        _expire(now)
        size = sum(len(row[1]) for row in _cache.values())
        while size + len(data) > _CAPACITY:
            size -= len(_cache.popitem(last=False)[1][1])
        _cache[token] = (now + _TTL, data, digest)
    return dict(
        available=True,
        response_id=token,
        total_bytes=len(data),
        sha256=digest,
        ttl_sec=_TTL,
        tool="read_response_chunk",
    )


def read_response_chunk(response_id: str, offset: StrictInt = 0) -> dict:
    """Read full JSON from _full_response on this MCP process. Start at byte offset 0.
    Decode each data_base64 separately, follow next_offset until null, concatenate bytes,
    verify sha256 then decode UTF-8. Handles expire after 10 minutes or earlier on eviction.
    """
    with _lock:
        _expire(time.monotonic())
        row = _cache.get(response_id) if isinstance(response_id, str) else None
    if row is None:
        return dict(
            status="ERROR", error_code="INVALID_PARAMETER", message="Unknown or expired response"
        )
    _, data, digest = row
    if type(offset) is not int or not 0 <= offset < len(data):
        return dict(status="ERROR", error_code="INVALID_PARAMETER", message="Invalid byte offset")
    end = min(len(data), offset + _CHUNK)
    return dict(
        status="SUCCESS",
        offset=offset,
        next_offset=end if end < len(data) else None,
        total_bytes=len(data),
        sha256=digest,
        data_base64=base64.b64encode(data[offset:end]).decode("ascii"),
    )
