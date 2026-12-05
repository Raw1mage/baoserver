"""Canonical normalization and ranking-preserving deduplication for ytlite search results."""
from __future__ import annotations

import re
from typing import Any, Mapping, TypeVar
import unicodedata

_T = TypeVar("_T")

_NOISE_ATOM = (
    r"(?:official(?:\s+(?:music\s+)?(?:video|m/?v|mv|audio|lyric(?:s)?(?:\s+video)?|visualizer|channel))?"
    r"|music\s+video|lyric(?:s)?(?:\s*(?:video|mv))?|m/?v|mv|audio|visualizer"
    r"|live(?:\s*(?:版|version|ver\.?))?|純享版?|完整版|歌詞版?|動態歌詞|拼音歌詞"
    r"|字幕版?|中字(?:幕)?|高音質|無損(?:音質)?|乾淨無廣告版?|無廣告版?"
    r"|hd|hq|4k|uhd|1080p|720p|full\s*(?:ver\.?|version)|pure(?:\s*version)?|topic)"
)
_NOISE_FULL_RX = re.compile(rf"^{_NOISE_ATOM}(?:[\s/|·•\-–—_,+]+{_NOISE_ATOM})*$")
_BRACKET_RX = re.compile(r"([(\[【〔])([^)\]}】〕]{1,80})([)\]}】〕])")
_TRAILING_TITLE_RX = re.compile(rf"(?:\s*[-–—|·•/]+\s*|\s+){_NOISE_ATOM}\s*$")
_TRAILING_AUTHOR_RX = re.compile(r"(?:\s*[-–—|·•/]+\s*topic|\s+official(?:\s+channel)?)\s*$")
_DURATION_MATCH_MAX_DELTA_S = 5


def _collapse_punct(text: str) -> str:
    cleaned = "".join(" " if unicodedata.category(ch)[0] in ("P", "S") else ch for ch in text)
    return " ".join(cleaned.split())


def canonical_title(raw: Any) -> str:
    """Normalize a YouTube track/playlist title while preserving distinct non-noise titles."""
    base = " ".join(unicodedata.normalize("NFKC", str(raw or "")).strip().lower().split())
    if not base:
        return ""
    cur = base
    for _ in range(4):
        nxt = _BRACKET_RX.sub(
            lambda m: " " if _NOISE_FULL_RX.fullmatch(m.group(2).strip()) else m.group(0),
            cur,
        )
        nxt = _TRAILING_TITLE_RX.sub("", nxt).strip()
        if nxt == cur:
            break
        cur = nxt
    out = _collapse_punct(cur)
    return out or base


def canonical_author(raw: Any) -> str:
    """Normalize channel/uploader names (including `- Topic` art-track suffixes)."""
    base = " ".join(unicodedata.normalize("NFKC", str(raw or "")).strip().lower().split())
    if not base:
        return ""
    cur = _TRAILING_AUTHOR_RX.sub("", base).strip()
    out = _collapse_punct(cur)
    return out or base


def _get(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def dedup_tracks(items: list[_T]) -> list[_T]:
    """Deduplicate tracks in ranking order using exact video_id and canonical track matching."""
    kept: list[_T] = []
    seen_vids: set[str] = set()
    seen_title_authors: set[tuple[str, str]] = set()
    seen_no_meta_titles: set[str] = set()
    seen_title_durs: dict[str, list[int]] = {}

    for item in items or []:
        vid = str(_get(item, "video_id", "") or "").strip()
        if vid and vid in seen_vids:
            continue
        ct = canonical_title(_get(item, "title", ""))
        ca = canonical_author(_get(item, "author", ""))
        try:
            dur = max(0, int(_get(item, "length_seconds", 0) or 0))
        except (TypeError, ValueError):
            dur = 0

        if ct:
            if ca and (ct, ca) in seen_title_authors:
                continue
            if not ca and dur == 0 and ct in seen_no_meta_titles:
                continue
            if dur > 0 and any(abs(dur - prev_dur) <= _DURATION_MATCH_MAX_DELTA_S for prev_dur in seen_title_durs.get(ct, ())):
                continue

        kept.append(item)
        if vid:
            seen_vids.add(vid)
        if ct:
            if ca:
                seen_title_authors.add((ct, ca))
            elif dur == 0:
                seen_no_meta_titles.add(ct)
            if dur > 0:
                seen_title_durs.setdefault(ct, []).append(dur)
    return kept


def dedup_playlists(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate public playlist summaries in ranking order by playlist_id and canonical (title, author)."""
    kept: list[dict[str, Any]] = []
    seen_pids: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()

    for pl in items or []:
        pid = str(_get(pl, "playlist_id", "") or "").strip()
        if pid and pid in seen_pids:
            continue
        ct = canonical_title(_get(pl, "title", ""))
        ca = canonical_author(_get(pl, "author", ""))
        if ct and (ct, ca) in seen_keys:
            continue
        kept.append(pl)
        if pid:
            seen_pids.add(pid)
        if ct:
            seen_keys.add((ct, ca))
    return kept


__all__ = ["canonical_author", "canonical_title", "dedup_playlists", "dedup_tracks"]
