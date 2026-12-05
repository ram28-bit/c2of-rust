"""Offline token counting.

Uses tiktoken when it (and its BPE file) is available, otherwise a deterministic
~4-chars-per-token heuristic. These counts are *estimates used for budgeting and
for the "measurement gap" diagnostic*; real billing always comes from API usage fields.
"""
from __future__ import annotations
import math

_enc = None
_tried = False


def _get_encoder():
    global _enc, _tried
    if not _tried:
        _tried = True
        try:
            import tiktoken  # type: ignore
            _enc = tiktoken.get_encoding("cl100k_base")
        except Exception:
            _enc = None
    return _enc


def count_tokens(text: str) -> int:
    if not text:
        return 0
    enc = _get_encoder()
    if enc is not None:
        try:
            return len(enc.encode(text, disallowed_special=()))
        except Exception:
            pass
    return int(math.ceil(len(text) / 4.0))


def backend_name() -> str:
    return "tiktoken:cl100k_base" if _get_encoder() is not None else "heuristic:chars/4"
