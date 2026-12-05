"""CWA OpenData Taiwan weather tool facade with HTTP fetch & TTL cache (A43)."""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
import http.client
import json
import os
import socket
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from baoserver.agent.tools.weather_parser import (
    CANONICAL_LOCATIONS,
    DATASET_36H,
    DATASET_WEEKLY,
    TAIPEI_TZ,
    WeatherResult,
    WeatherToolError,
    normalize_taiwan_location,
    parse_36h_payload,
    parse_weekly_payload,
)
from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file

DEFAULT_WEATHER_KEY_FILE = "/etc/baoserver/weather.key"
CWA_API_BASE = "https://opendata.cwa.gov.tw/api/v1/rest/datastore"
DEFAULT_TIMEOUT_S = 8.0
DEFAULT_CACHE_TTL_S = 900.0
DEFAULT_CACHE_MAX_ENTRIES = 64

GET_WEATHER_DECLARATION: dict[str, Any] = {
    "name": "get_weather",
    "description": "查詢台灣各縣市天氣預報（支援今天到一週內）",
    "parameters": {
        "type": "object",
        "properties": {
            "location": {
                "type": "string",
                "description": "台灣縣市名稱，例如臺北市、新北市、桃園市、臺中市、臺南市、高雄市",
            },
            "day_offset": {
                "type": "integer",
                "description": "距離今天的天數，0代表今天、1代表明天、2代表後天，範圍0到6",
                "minimum": 0,
                "maximum": 6,
            },
        },
        "required": ["location"],
    },
}

HttpGetFn = Callable[[str, dict[str, str], float], tuple[int, bytes]]


def _default_http_get(url: str, headers: dict[str, str], timeout_s: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as e:
        err_body = b""
        try:
            err_body = e.read()
        except Exception:
            pass
        return int(e.code), err_body
    except (TimeoutError, socket.timeout) as e:
        raise WeatherToolError("timeout", f"CWA weather request timed out after {timeout_s}s: {e}") from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise WeatherToolError("timeout", f"CWA weather request timed out after {timeout_s}s: {reason}") from e
        raise WeatherToolError("network_error", f"CWA weather request failed: {reason}") from e
    except (http.client.HTTPException, OSError) as e:
        raise WeatherToolError("network_error", f"CWA weather connection failed: {type(e).__name__}: {e}") from e


class CwaWeatherTool:
    """CWA OpenData weather query tool with secret-file key check and bounded TTL cache."""

    def __init__(
        self,
        *,
        key_file: str = DEFAULT_WEATHER_KEY_FILE,
        api_base: str = CWA_API_BASE,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        cache_ttl_s: float = DEFAULT_CACHE_TTL_S,
        cache_max_entries: int = DEFAULT_CACHE_MAX_ENTRIES,
        http_get: HttpGetFn | None = None,
        clock: Callable[[], float] | None = None,
        now_dt: Callable[[], datetime] | None = None,
    ):
        self.key_file = (key_file or "").strip() or DEFAULT_WEATHER_KEY_FILE
        self.api_base = (api_base or CWA_API_BASE).strip().rstrip("/")
        if float(timeout_s) <= 0:
            raise WeatherToolError("invalid_config", f"timeout_s must be > 0, got {timeout_s}")
        self.timeout_s = float(timeout_s)
        self.cache_ttl_s = max(0.0, float(cache_ttl_s))
        self.cache_max_entries = max(0, int(cache_max_entries))
        self._http_get = http_get or _default_http_get
        self._clock = clock or time.monotonic
        self._now_dt = now_dt or (lambda: datetime.now(TAIPEI_TZ))
        self._key_lock, self._cached_key, self._cached_stat = threading.Lock(), None, None
        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, int], tuple[float, WeatherResult]] = OrderedDict()

    def _load_api_key(self) -> str:
        with self._key_lock:
            try:
                check_secret_file(self.key_file, required=True)
            except SecretPermissionError as e:
                self._cached_key = self._cached_stat = None
                raise WeatherToolError("key_permission", str(e)) from e
            except ConfigError as e:
                self._cached_key = self._cached_stat = None
                raise WeatherToolError("key_missing", str(e)) from e
            try:
                st = os.stat(self.key_file)
                sig = (int(st.st_mtime_ns), int(st.st_size))
                if self._cached_key is not None and self._cached_stat == sig:
                    return self._cached_key
                with open(self.key_file, encoding="utf-8") as f:
                    api_key = f.read().strip()
            except OSError as e:
                self._cached_key = self._cached_stat = None
                raise WeatherToolError("key_read_error", f"failed to read weather key file {self.key_file}: {e}") from e
            if not api_key or any(ch in api_key for ch in ("\r", "\n")):
                self._cached_key = self._cached_stat = None
                raise WeatherToolError("key_invalid", f"weather key file is empty or multi-line: {self.key_file}")
            self._cached_key, self._cached_stat = api_key, sig
            return api_key

    def _cache_get(self, key: tuple[str, int]) -> WeatherResult | None:
        if self.cache_ttl_s <= 0 or self.cache_max_entries <= 0:
            return None
        now = self._clock()
        with self._cache_lock:
            item = self._cache.get(key)
            if item is None:
                return None
            expires_at, res = item
            if now >= expires_at:
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return res.copy(cached=True)

    def _cache_put(self, key: tuple[str, int], res: WeatherResult) -> None:
        if self.cache_ttl_s <= 0 or self.cache_max_entries <= 0:
            return
        expires_at = self._clock() + self.cache_ttl_s
        with self._cache_lock:
            self._cache[key] = (expires_at, res.copy(cached=False))
            self._cache.move_to_end(key)
            while len(self._cache) > self.cache_max_entries:
                self._cache.popitem(last=False)

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    def get_weather(self, location: str, day_offset: int = 0) -> WeatherResult:
        if isinstance(day_offset, bool) or not isinstance(day_offset, int):
            raise WeatherToolError("invalid_day_offset", f"day_offset must be an integer, got {day_offset!r}")
        if day_offset < 0 or day_offset > 6:
            raise WeatherToolError("invalid_day_offset", f"day_offset must be between 0 and 6, got {day_offset}")

        norm_loc = normalize_taiwan_location(location)
        cache_key = (norm_loc, day_offset)
        hit = self._cache_get(cache_key)
        if hit is not None:
            return hit

        api_key = self._load_api_key()
        dataset = DATASET_36H if day_offset <= 1 else DATASET_WEEKLY
        param_key = "locationName" if dataset == DATASET_36H else "LocationName"
        url = f"{self.api_base}/{dataset}?{urllib.parse.urlencode({param_key: norm_loc})}"
        headers = {"Authorization": api_key, "Accept": "application/json"}
        try:
            status, raw = self._http_get(url, headers, self.timeout_s)
        except WeatherToolError as e:
            if not e.location:
                e.location = norm_loc
            raise

        if status != 200:
            detail = raw.decode("utf-8", "replace")[:200]
            if api_key and api_key in detail:
                detail = detail.replace(api_key, "<REDACTED>")
            raise WeatherToolError(f"http_{status}", f"CWA {dataset} returned HTTP {status}: {detail}", http_status=status, location=norm_loc)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise WeatherToolError("bad_payload", f"CWA {dataset} response is not valid JSON: {e}", http_status=status, location=norm_loc) from e
        if payload.get("success") is False or str(payload.get("success", "")).lower() == "false":
            raise WeatherToolError("api_error", f"CWA {dataset} reported success=false", http_status=status, location=norm_loc)

        now_dt = self._now_dt()
        res = (
            parse_36h_payload(payload, location=norm_loc, day_offset=day_offset, now_dt=now_dt)
            if dataset == DATASET_36H
            else parse_weekly_payload(payload, location=norm_loc, day_offset=day_offset, now_dt=now_dt)
        )
        self._cache_put(cache_key, res)
        return res


__all__ = [
    "CANONICAL_LOCATIONS", "CWA_API_BASE", "CwaWeatherTool", "DATASET_36H", "DATASET_WEEKLY",
    "DEFAULT_CACHE_MAX_ENTRIES", "DEFAULT_CACHE_TTL_S", "DEFAULT_TIMEOUT_S",
    "DEFAULT_WEATHER_KEY_FILE", "GET_WEATHER_DECLARATION", "WeatherResult",
    "WeatherToolError", "normalize_taiwan_location",
]
