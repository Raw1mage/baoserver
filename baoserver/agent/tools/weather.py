"""CWA OpenData Taiwan weather tool for server-side agent tool execution (P3.2).

Reads the CWA OpenData API authorization key from `/etc/baoserver/weather.key`
via `check_secret_file` (never world-readable, never logged, never placed in URLs).
Queries CWA F-C0032-001 (36-hour) for day_offset 0..1 and F-D0047-091 (1-week)
for day_offset 2..6, returning a concise spoken Mandarin summary.
"""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
import re
import socket
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file

DEFAULT_WEATHER_KEY_FILE = "/etc/baoserver/weather.key"
CWA_API_BASE = "https://opendata.cwa.gov.tw/api/v1/rest/datastore"
DATASET_36H = "F-C0032-001"
DATASET_WEEKLY = "F-D0047-091"
DEFAULT_TIMEOUT_S = 8.0
DEFAULT_CACHE_TTL_S = 900.0  # 15 minutes
DEFAULT_CACHE_MAX_ENTRIES = 64

TAIPEI_TZ = timezone(timedelta(hours=8))

CANONICAL_LOCATIONS: tuple[str, ...] = (
    "臺北市",
    "新北市",
    "桃園市",
    "臺中市",
    "臺南市",
    "高雄市",
    "基隆市",
    "新竹市",
    "新竹縣",
    "苗栗縣",
    "彰化縣",
    "南投縣",
    "雲林縣",
    "嘉義市",
    "嘉義縣",
    "屏東縣",
    "宜蘭縣",
    "花蓮縣",
    "臺東縣",
    "澎湖縣",
    "金門縣",
    "連江縣",
)

_LOCATION_ALIASES: dict[str, str] = {
    "台北": "臺北市",
    "台北市": "臺北市",
    "臺北": "臺北市",
    "臺北市": "臺北市",
    "taipei": "臺北市",
    "新北": "新北市",
    "新北市": "新北市",
    "newtaipei": "新北市",
    "桃園": "桃園市",
    "桃園市": "桃園市",
    "桃園縣": "桃園市",
    "taoyuan": "桃園市",
    "台中": "臺中市",
    "台中市": "臺中市",
    "臺中": "臺中市",
    "臺中市": "臺中市",
    "taichung": "臺中市",
    "台南": "臺南市",
    "台南市": "臺南市",
    "臺南": "臺南市",
    "臺南市": "臺南市",
    "tainan": "臺南市",
    "高雄": "高雄市",
    "高雄市": "高雄市",
    "kaohsiung": "高雄市",
    "基隆": "基隆市",
    "基隆市": "基隆市",
    "keelung": "基隆市",
    "新竹": "新竹市",
    "新竹市": "新竹市",
    "hsinchu": "新竹市",
    "新竹縣": "新竹縣",
    "苗栗": "苗栗縣",
    "苗栗縣": "苗栗縣",
    "miaoli": "苗栗縣",
    "彰化": "彰化縣",
    "彰化縣": "彰化縣",
    "changhua": "彰化縣",
    "南投": "南投縣",
    "南投縣": "南投縣",
    "nantou": "南投縣",
    "雲林": "雲林縣",
    "雲林縣": "雲林縣",
    "yunlin": "雲林縣",
    "嘉義": "嘉義市",
    "嘉義市": "嘉義市",
    "chiayi": "嘉義市",
    "嘉義縣": "嘉義縣",
    "屏東": "屏東縣",
    "屏東縣": "屏東縣",
    "pingtung": "屏東縣",
    "宜蘭": "宜蘭縣",
    "宜蘭縣": "宜蘭縣",
    "yilan": "宜蘭縣",
    "花蓮": "花蓮縣",
    "花蓮縣": "花蓮縣",
    "hualien": "花蓮縣",
    "台東": "臺東縣",
    "台東市": "臺東縣",
    "台東縣": "臺東縣",
    "臺東": "臺東縣",
    "臺東市": "臺東縣",
    "臺東縣": "臺東縣",
    "taitung": "臺東縣",
    "澎湖": "澎湖縣",
    "澎湖縣": "澎湖縣",
    "penghu": "澎湖縣",
    "金門": "金門縣",
    "金門縣": "金門縣",
    "kinmen": "金門縣",
    "連江": "連江縣",
    "連江縣": "連江縣",
    "馬祖": "連江縣",
    "matsu": "連江縣",
}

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

_NUM_RX = re.compile(r"-?\d+")


class WeatherToolError(RuntimeError):
    """Typed error raised on CWA weather config, key, network, or parse failures (D-7)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        location: str = "",
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.location = location

    def __str__(self) -> str:
        parts = [self.code]
        if self.http_status is not None:
            parts.append(f"http={self.http_status}")
        return f"[weather:{':'.join(parts)}] {self.message}"


class WeatherResult:
    """Structured CWA forecast result with concise spoken Mandarin summary."""

    __slots__ = (
        "location",
        "day_offset",
        "summary",
        "wx",
        "min_temp_c",
        "max_temp_c",
        "pop_pct",
        "dataset",
        "start_time",
        "end_time",
        "cached",
    )

    def __init__(
        self,
        *,
        location: str,
        day_offset: int,
        summary: str,
        wx: str,
        min_temp_c: int | None,
        max_temp_c: int | None,
        pop_pct: int | None,
        dataset: str,
        start_time: str = "",
        end_time: str = "",
        cached: bool = False,
    ):
        self.location = location
        self.day_offset = day_offset
        self.summary = summary
        self.wx = wx
        self.min_temp_c = min_temp_c
        self.max_temp_c = max_temp_c
        self.pop_pct = pop_pct
        self.dataset = dataset
        self.start_time = start_time
        self.end_time = end_time
        self.cached = cached

    def to_dict(self) -> dict[str, Any]:
        return {
            "location": self.location,
            "day_offset": self.day_offset,
            "summary": self.summary,
            "wx": self.wx,
            "min_temp_c": self.min_temp_c,
            "max_temp_c": self.max_temp_c,
            "pop_pct": self.pop_pct,
            "dataset": self.dataset,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "cached": self.cached,
        }

    def copy(self, *, cached: bool | None = None) -> "WeatherResult":
        return WeatherResult(
            location=self.location,
            day_offset=self.day_offset,
            summary=self.summary,
            wx=self.wx,
            min_temp_c=self.min_temp_c,
            max_temp_c=self.max_temp_c,
            pop_pct=self.pop_pct,
            dataset=self.dataset,
            start_time=self.start_time,
            end_time=self.end_time,
            cached=self.cached if cached is None else cached,
        )


def normalize_taiwan_location(raw: str) -> str:
    """Map common Taiwan city/county names and 台/臺 variants to canonical CWA names."""
    text = (raw or "").strip()
    if not text:
        raise WeatherToolError("invalid_location", "location must not be empty")
    compact = re.sub(r"\s+", "", text)
    low = compact.lower()
    if compact in _LOCATION_ALIASES:
        return _LOCATION_ALIASES[compact]
    if low in _LOCATION_ALIASES:
        return _LOCATION_ALIASES[low]
    normalized_tai = compact.replace("台", "臺")
    if normalized_tai in _LOCATION_ALIASES:
        return _LOCATION_ALIASES[normalized_tai]
    if normalized_tai in CANONICAL_LOCATIONS:
        return normalized_tai
    raise WeatherToolError(
        "invalid_location",
        f"unsupported Taiwan location: {raw!r}",
        location=text,
    )


def _default_http_get(
    url: str,
    headers: dict[str, str],
    timeout_s: float,
) -> tuple[int, bytes]:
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
        raise WeatherToolError(
            "timeout",
            f"CWA weather request timed out after {timeout_s}s: {e}",
        ) from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise WeatherToolError(
                "timeout",
                f"CWA weather request timed out after {timeout_s}s: {reason}",
            ) from e
        raise WeatherToolError(
            "network_error",
            f"CWA weather request failed: {reason}",
        ) from e
    except (http.client.HTTPException, OSError) as e:
        raise WeatherToolError(
            "network_error",
            f"CWA weather connection failed: {type(e).__name__}: {e}",
        ) from e


def _parse_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(round(val))
    m = _NUM_RX.search(str(val))
    if not m:
        return None
    try:
        return int(m.group(0))
    except ValueError:
        return None


def _parse_cwa_dt(raw: str) -> datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=TAIPEI_TZ)
        return dt.astimezone(TAIPEI_TZ)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=TAIPEI_TZ)
        except ValueError:
            continue
    return None


def _day_label(day_offset: int) -> str:
    if day_offset == 0:
        return "今天"
    if day_offset == 1:
        return "明天"
    if day_offset == 2:
        return "後天"
    return f"{day_offset}天後"


def _format_spoken_summary(
    *,
    location: str,
    day_offset: int,
    wx: str,
    min_temp_c: int | None,
    max_temp_c: int | None,
    pop_pct: int | None,
) -> str:
    day_word = _day_label(day_offset)
    parts: list[str] = [f"{location}{day_word}{wx}" if wx else f"{location}{day_word}"]
    if min_temp_c is not None and max_temp_c is not None:
        if min_temp_c == max_temp_c:
            parts.append(f"氣溫{min_temp_c}度")
        else:
            lo = min(min_temp_c, max_temp_c)
            hi = max(min_temp_c, max_temp_c)
            parts.append(f"氣溫{lo}到{hi}度")
    elif max_temp_c is not None:
        parts.append(f"最高溫{max_temp_c}度")
    elif min_temp_c is not None:
        parts.append(f"最低溫{min_temp_c}度")
    if pop_pct is not None:
        parts.append(f"降雨機率{pop_pct}%")
    return "，".join(parts) + "。"


def _slot_starts_on_date(slot: dict[str, Any], target_date: Any) -> bool:
    st_s = str(slot.get("startTime") or slot.get("StartTime") or "").strip()
    st_dt = _parse_cwa_dt(st_s)
    return st_dt is not None and st_dt.date() == target_date


def _slot_matches_date(slot: dict[str, Any], target_date: Any) -> bool:
    if _slot_starts_on_date(slot, target_date):
        return True
    st_s = str(slot.get("startTime") or slot.get("StartTime") or "").strip()
    et_s = str(slot.get("endTime") or slot.get("EndTime") or "").strip()
    st_dt = _parse_cwa_dt(st_s)
    et_dt = _parse_cwa_dt(et_s)
    if st_dt is None:
        return False
    if et_dt is not None:
        # Fallback: include slot if its midpoint falls on target_date
        mid_dt = st_dt + (et_dt - st_dt) / 2
        if mid_dt.date() == target_date:
            return True
    return False


def _matching_slot_indices(times: list[dict[str, Any]], target_date: Any) -> list[int]:
    direct = [i for i, slot in enumerate(times) if isinstance(slot, dict) and _slot_starts_on_date(slot, target_date)]
    if direct:
        return direct
    return [i for i, slot in enumerate(times) if isinstance(slot, dict) and _slot_matches_date(slot, target_date)]


def _pick_slot_index(times: list[dict[str, Any]], target_date: Any, day_offset: int) -> int:
    matched = _matching_slot_indices(times, target_date)
    if matched:
        # Prefer daytime slot (06:00-18:00 start) when multiple slots exist for the target date
        for idx in matched:
            st = _parse_cwa_dt(str(times[idx].get("startTime") or times[idx].get("StartTime") or ""))
            if st is not None and 6 <= st.hour < 18:
                return idx
        return matched[0]
    if day_offset == 0:
        return 0
    if day_offset < len(times):
        return day_offset
    return len(times) - 1


def _parse_36h_payload(
    payload: dict[str, Any],
    *,
    location: str,
    day_offset: int,
    now_dt: datetime,
) -> WeatherResult:
    if not isinstance(payload, dict):
        raise WeatherToolError("bad_payload", "CWA 36h response is not a JSON object", location=location)
    records = payload.get("records")
    if not isinstance(records, dict):
        raise WeatherToolError("bad_payload", "CWA 36h response missing records", location=location)
    locations = records.get("location")
    if not isinstance(locations, list) or not locations:
        raise WeatherToolError("no_forecast", f"no 36h forecast returned for {location}", location=location)

    loc_obj = None
    for item in locations:
        if isinstance(item, dict) and item.get("locationName") == location:
            loc_obj = item
            break
    if loc_obj is None:
        if len(locations) == 1 and isinstance(locations[0], dict) and not locations[0].get("locationName"):
            loc_obj = locations[0]
        else:
            raise WeatherToolError(
                "no_forecast",
                f"location {location!r} not found in 36h forecast",
                location=location,
            )

    elems: dict[str, list[dict[str, Any]]] = {}
    for el in loc_obj.get("weatherElement") or []:
        if isinstance(el, dict) and el.get("elementName"):
            times = el.get("time") or []
            if isinstance(times, list):
                elems[str(el["elementName"])] = times

    wx_times = elems.get("Wx") or []
    if not wx_times:
        raise WeatherToolError("no_forecast", f"missing Wx forecast slots for {location}", location=location)

    target_date = (now_dt.astimezone(TAIPEI_TZ) + timedelta(days=day_offset)).date()
    slot_idx = _pick_slot_index(wx_times, target_date, day_offset)

    # Gather matching slots for target_date to compute accurate min/max/max-PoP across the day
    matched_indices = _matching_slot_indices(wx_times, target_date)
    if not matched_indices:
        matched_indices = [slot_idx]

    def _param(el_name: str, idx: int) -> str | None:
        arr = elems.get(el_name) or []
        if 0 <= idx < len(arr) and isinstance(arr[idx], dict):
            param = arr[idx].get("parameter") or {}
            if isinstance(param, dict):
                val = param.get("parameterName")
                if val is not None:
                    return str(val).strip()
        return None

    wx = _param("Wx", slot_idx) or ""
    if not wx:
        raise WeatherToolError("no_forecast", f"empty weather description for {location}", location=location)

    min_vals = [v for v in (_parse_int(_param("MinT", i)) for i in matched_indices) if v is not None]
    max_vals = [v for v in (_parse_int(_param("MaxT", i)) for i in matched_indices) if v is not None]
    pop_vals = [v for v in (_parse_int(_param("PoP", i)) for i in matched_indices) if v is not None]

    min_t = min(min_vals) if min_vals else _parse_int(_param("MinT", slot_idx))
    max_t = max(max_vals) if max_vals else _parse_int(_param("MaxT", slot_idx))
    pop = max(pop_vals) if pop_vals else _parse_int(_param("PoP", slot_idx))

    slot0 = wx_times[slot_idx]
    start_time = str(slot0.get("startTime") or "")
    end_time = str(slot0.get("endTime") or "")
    summary = _format_spoken_summary(
        location=location,
        day_offset=day_offset,
        wx=wx,
        min_temp_c=min_t,
        max_temp_c=max_t,
        pop_pct=pop,
    )
    return WeatherResult(
        location=location,
        day_offset=day_offset,
        summary=summary,
        wx=wx,
        min_temp_c=min_t,
        max_temp_c=max_t,
        pop_pct=pop,
        dataset=DATASET_36H,
        start_time=start_time,
        end_time=end_time,
        cached=False,
    )


def _extract_element_value(slot: dict[str, Any], preferred_keys: tuple[str, ...]) -> str | None:
    ev_list = slot.get("ElementValue") or slot.get("elementValue") or []
    if isinstance(ev_list, dict):
        ev_list = [ev_list]
    if not isinstance(ev_list, list):
        return None
    for ev in ev_list:
        if not isinstance(ev, dict):
            continue
        for k in preferred_keys:
            if k in ev and ev[k] not in (None, "", "-"):
                return str(ev[k]).strip()
        for k in ("value", "Value"):
            if k in ev and ev[k] not in (None, "", "-"):
                return str(ev[k]).strip()
    return None


def _parse_weekly_payload(
    payload: dict[str, Any],
    *,
    location: str,
    day_offset: int,
    now_dt: datetime,
) -> WeatherResult:
    if not isinstance(payload, dict):
        raise WeatherToolError("bad_payload", "CWA weekly response is not a JSON object", location=location)
    records = payload.get("records")
    if not isinstance(records, dict):
        raise WeatherToolError("bad_payload", "CWA weekly response missing records", location=location)

    loc_groups = records.get("Locations") or records.get("locations") or []
    loc_list: list[dict[str, Any]] = []
    if isinstance(loc_groups, list):
        for grp in loc_groups:
            if isinstance(grp, dict):
                sub = grp.get("Location") or grp.get("location") or []
                if isinstance(sub, list):
                    loc_list.extend(x for x in sub if isinstance(x, dict))
    if not loc_list:
        direct = records.get("Location") or records.get("location") or []
        if isinstance(direct, list):
            loc_list.extend(x for x in direct if isinstance(x, dict))

    if not loc_list:
        raise WeatherToolError("no_forecast", f"no weekly forecast returned for {location}", location=location)

    loc_obj = None
    for item in loc_list:
        name = str(item.get("LocationName") or item.get("locationName") or "").strip()
        if name == location:
            loc_obj = item
            break
    if loc_obj is None:
        if len(loc_list) == 1 and not (loc_list[0].get("LocationName") or loc_list[0].get("locationName")):
            loc_obj = loc_list[0]
        else:
            raise WeatherToolError(
                "no_forecast",
                f"location {location!r} not found in weekly forecast",
                location=location,
            )

    raw_elems = loc_obj.get("WeatherElement") or loc_obj.get("weatherElement") or []
    elems: dict[str, list[dict[str, Any]]] = {}
    for el in raw_elems:
        if not isinstance(el, dict):
            continue
        ename = str(el.get("ElementName") or el.get("elementName") or "").strip()
        times = el.get("Time") or el.get("time") or []
        if ename and isinstance(times, list):
            elems[ename] = times

    wx_times = elems.get("天氣現象") or elems.get("Wx") or []
    min_times = elems.get("最低溫度") or elems.get("MinT") or []
    max_times = elems.get("最高溫度") or elems.get("MaxT") or []
    pop_times = elems.get("12小時降雨機率") or elems.get("PoP12h") or []

    if not wx_times:
        raise WeatherToolError("no_forecast", f"missing weekly Wx slots for {location}", location=location)

    target_date = (now_dt.astimezone(TAIPEI_TZ) + timedelta(days=day_offset)).date()
    wx_idx = _pick_slot_index(wx_times, target_date, day_offset)
    wx_slot = wx_times[wx_idx]
    wx = _extract_element_value(wx_slot, ("Weather", "weather")) or ""
    if not wx:
        raise WeatherToolError("no_forecast", f"empty weekly weather description for {location}", location=location)

    def _collect_ints(times: list[dict[str, Any]], keys: tuple[str, ...]) -> list[int]:
        if not times:
            return []
        matched_idx = _matching_slot_indices(times, target_date)
        if not matched_idx:
            matched_idx = [_pick_slot_index(times, target_date, day_offset)]
        out: list[int] = []
        for idx in matched_idx:
            val = _parse_int(_extract_element_value(times[idx], keys))
            if val is not None:
                out.append(val)
        return out

    min_vals = _collect_ints(min_times, ("MinTemperature", "minTemperature"))
    max_vals = _collect_ints(max_times, ("MaxTemperature", "maxTemperature"))
    pop_vals = _collect_ints(pop_times, ("ProbabilityOfPrecipitation", "probabilityOfPrecipitation"))

    min_t = min(min_vals) if min_vals else None
    max_t = max(max_vals) if max_vals else None
    pop = max(pop_vals) if pop_vals else None

    start_time = str(wx_slot.get("StartTime") or wx_slot.get("startTime") or "")
    end_time = str(wx_slot.get("EndTime") or wx_slot.get("endTime") or "")
    summary = _format_spoken_summary(
        location=location,
        day_offset=day_offset,
        wx=wx,
        min_temp_c=min_t,
        max_temp_c=max_t,
        pop_pct=pop,
    )
    return WeatherResult(
        location=location,
        day_offset=day_offset,
        summary=summary,
        wx=wx,
        min_temp_c=min_t,
        max_temp_c=max_t,
        pop_pct=pop,
        dataset=DATASET_WEEKLY,
        start_time=start_time,
        end_time=end_time,
        cached=False,
    )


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

        self._key_lock = threading.Lock()
        self._cached_key: str | None = None
        self._cached_stat: tuple[int, int] | None = None

        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, int], tuple[float, WeatherResult]] = OrderedDict()

    def _load_api_key(self) -> str:
        with self._key_lock:
            try:
                check_secret_file(self.key_file, required=True)
            except SecretPermissionError as e:
                self._cached_key = None
                self._cached_stat = None
                raise WeatherToolError("key_permission", str(e)) from e
            except ConfigError as e:
                self._cached_key = None
                self._cached_stat = None
                raise WeatherToolError("key_missing", str(e)) from e

            try:
                st = os.stat(self.key_file)
                sig = (int(st.st_mtime_ns), int(st.st_size))
                if self._cached_key is not None and self._cached_stat == sig:
                    return self._cached_key
                with open(self.key_file, encoding="utf-8") as f:
                    api_key = f.read().strip()
            except OSError as e:
                self._cached_key = None
                self._cached_stat = None
                raise WeatherToolError("key_read_error", f"failed to read weather key file {self.key_file}: {e}") from e

            if not api_key or any(ch in api_key for ch in ("\r", "\n")):
                self._cached_key = None
                self._cached_stat = None
                raise WeatherToolError("key_invalid", f"weather key file is empty or multi-line: {self.key_file}")

            self._cached_key = api_key
            self._cached_stat = sig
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
            raise WeatherToolError(
                "invalid_day_offset",
                f"day_offset must be between 0 and 6, got {day_offset}",
            )

        norm_loc = normalize_taiwan_location(location)
        cache_key = (norm_loc, day_offset)
        hit = self._cache_get(cache_key)
        if hit is not None:
            return hit

        api_key = self._load_api_key()
        dataset = DATASET_36H if day_offset <= 1 else DATASET_WEEKLY
        param_key = "locationName" if dataset == DATASET_36H else "LocationName"
        query = urllib.parse.urlencode({param_key: norm_loc})
        url = f"{self.api_base}/{dataset}?{query}"

        headers = {
            "Authorization": api_key,
            "Accept": "application/json",
        }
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
            raise WeatherToolError(
                f"http_{status}",
                f"CWA {dataset} returned HTTP {status}: {detail}",
                http_status=status,
                location=norm_loc,
            )

        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise WeatherToolError(
                "bad_payload",
                f"CWA {dataset} response is not valid JSON: {e}",
                http_status=status,
                location=norm_loc,
            ) from e

        if payload.get("success") is False or str(payload.get("success", "")).lower() == "false":
            raise WeatherToolError(
                "api_error",
                f"CWA {dataset} reported success=false",
                http_status=status,
                location=norm_loc,
            )

        now_dt = self._now_dt()
        if dataset == DATASET_36H:
            res = _parse_36h_payload(payload, location=norm_loc, day_offset=day_offset, now_dt=now_dt)
        else:
            res = _parse_weekly_payload(payload, location=norm_loc, day_offset=day_offset, now_dt=now_dt)

        self._cache_put(cache_key, res)
        return res


__all__ = [
    "CANONICAL_LOCATIONS",
    "CWA_API_BASE",
    "CwaWeatherTool",
    "DATASET_36H",
    "DATASET_WEEKLY",
    "DEFAULT_CACHE_MAX_ENTRIES",
    "DEFAULT_CACHE_TTL_S",
    "DEFAULT_TIMEOUT_S",
    "DEFAULT_WEATHER_KEY_FILE",
    "GET_WEATHER_DECLARATION",
    "WeatherResult",
    "WeatherToolError",
    "normalize_taiwan_location",
]
