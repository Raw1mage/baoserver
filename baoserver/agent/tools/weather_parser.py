"""Taiwan county canonicalization and CWA 36h/weekly payload parsers (A43)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any

DATASET_36H = "F-C0032-001"
DATASET_WEEKLY = "F-D0047-091"
TAIPEI_TZ = timezone(timedelta(hours=8))

CANONICAL_LOCATIONS: tuple[str, ...] = (
    "臺北市", "新北市", "桃園市", "臺中市", "臺南市", "高雄市",
    "基隆市", "新竹市", "新竹縣", "苗栗縣", "彰化縣", "南投縣",
    "雲林縣", "嘉義市", "嘉義縣", "屏東縣", "宜蘭縣", "花蓮縣",
    "臺東縣", "澎湖縣", "金門縣", "連江縣",
)

_LOCATION_ALIASES: dict[str, str] = {
    "台北": "臺北市", "台北市": "臺北市", "臺北": "臺北市", "臺北市": "臺北市", "taipei": "臺北市",
    "新北": "新北市", "新北市": "新北市", "newtaipei": "新北市",
    "桃園": "桃園市", "桃園市": "桃園市", "桃園縣": "桃園市", "taoyuan": "桃園市",
    "台中": "臺中市", "台中市": "臺中市", "臺中": "臺中市", "臺中市": "臺中市", "taichung": "臺中市",
    "台南": "臺南市", "台南市": "臺南市", "臺南": "臺南市", "臺南市": "臺南市", "tainan": "臺南市",
    "高雄": "高雄市", "高雄市": "高雄市", "kaohsiung": "高雄市",
    "基隆": "基隆市", "基隆市": "基隆市", "keelung": "基隆市",
    "新竹": "新竹市", "新竹市": "新竹市", "hsinchu": "新竹市", "新竹縣": "新竹縣",
    "苗栗": "苗栗縣", "苗栗縣": "苗栗縣", "miaoli": "苗栗縣",
    "彰化": "彰化縣", "彰化縣": "彰化縣", "changhua": "彰化縣",
    "南投": "南投縣", "南投縣": "南投縣", "nantou": "南投縣",
    "雲林": "雲林縣", "雲林縣": "雲林縣", "yunlin": "雲林縣",
    "嘉義": "嘉義市", "嘉義市": "嘉義市", "chiayi": "嘉義市", "嘉義縣": "嘉義縣",
    "屏東": "屏東縣", "屏東縣": "屏東縣", "pingtung": "屏東縣",
    "宜蘭": "宜蘭縣", "宜蘭縣": "宜蘭縣", "yilan": "宜蘭縣",
    "花蓮": "花蓮縣", "花蓮縣": "花蓮縣", "hualien": "花蓮縣",
    "台東": "臺東縣", "台東市": "臺東縣", "台東縣": "臺東縣", "臺東": "臺東縣", "臺東市": "臺東縣", "臺東縣": "臺東縣", "taitung": "臺東縣",
    "澎湖": "澎湖縣", "澎湖縣": "澎湖縣", "penghu": "澎湖縣",
    "金門": "金門縣", "金門縣": "金門縣", "kinmen": "金門縣",
    "連江": "連江縣", "連江縣": "連江縣", "馬祖": "連江縣", "matsu": "連江縣",
}

_NUM_RX = re.compile(r"-?\d+")


class WeatherToolError(RuntimeError):
    """Typed error raised on CWA weather config, key, network, or parse failures (D-7)."""

    def __init__(self, code: str, message: str, *, http_status: int | None = None, location: str = ""):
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
        "location", "day_offset", "summary", "wx",
        "min_temp_c", "max_temp_c", "pop_pct", "dataset",
        "start_time", "end_time", "cached",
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
        self.location, self.day_offset, self.summary, self.wx = location, day_offset, summary, wx
        self.min_temp_c, self.max_temp_c, self.pop_pct = min_temp_c, max_temp_c, pop_pct
        self.dataset, self.start_time, self.end_time, self.cached = dataset, start_time, end_time, cached

    def to_dict(self) -> dict[str, Any]:
        return {
            "location": self.location, "day_offset": self.day_offset, "summary": self.summary,
            "wx": self.wx, "min_temp_c": self.min_temp_c, "max_temp_c": self.max_temp_c,
            "pop_pct": self.pop_pct, "dataset": self.dataset,
            "start_time": self.start_time, "end_time": self.end_time, "cached": self.cached,
        }

    def copy(self, *, cached: bool | None = None) -> "WeatherResult":
        return WeatherResult(
            location=self.location, day_offset=self.day_offset, summary=self.summary, wx=self.wx,
            min_temp_c=self.min_temp_c, max_temp_c=self.max_temp_c, pop_pct=self.pop_pct,
            dataset=self.dataset, start_time=self.start_time, end_time=self.end_time,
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
    raise WeatherToolError("invalid_location", f"unsupported Taiwan location: {raw!r}", location=text)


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
        return dt.replace(tzinfo=TAIPEI_TZ) if dt.tzinfo is None else dt.astimezone(TAIPEI_TZ)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=TAIPEI_TZ)
        except ValueError:
            continue
    return None


def _day_label(day_offset: int) -> str:
    return {0: "今天", 1: "明天", 2: "後天"}.get(day_offset, f"{day_offset}天後")


def format_spoken_summary(
    *, location: str, day_offset: int, wx: str, min_temp_c: int | None, max_temp_c: int | None, pop_pct: int | None
) -> str:
    day_word = _day_label(day_offset)
    parts: list[str] = [f"{location}{day_word}{wx}" if wx else f"{location}{day_word}"]
    if min_temp_c is not None and max_temp_c is not None:
        if min_temp_c == max_temp_c:
            parts.append(f"氣溫{min_temp_c}度")
        else:
            parts.append(f"氣溫{min(min_temp_c, max_temp_c)}到{max(min_temp_c, max_temp_c)}度")
    elif max_temp_c is not None:
        parts.append(f"最高溫{max_temp_c}度")
    elif min_temp_c is not None:
        parts.append(f"最低溫{min_temp_c}度")
    if pop_pct is not None:
        parts.append(f"降雨機率{pop_pct}%")
    return "，".join(parts) + "。"


def _slot_starts_on_date(slot: dict[str, Any], target_date: Any) -> bool:
    st_dt = _parse_cwa_dt(str(slot.get("startTime") or slot.get("StartTime") or "").strip())
    return st_dt is not None and st_dt.date() == target_date


def _slot_matches_date(slot: dict[str, Any], target_date: Any) -> bool:
    if _slot_starts_on_date(slot, target_date):
        return True
    st_dt = _parse_cwa_dt(str(slot.get("startTime") or slot.get("StartTime") or "").strip())
    et_dt = _parse_cwa_dt(str(slot.get("endTime") or slot.get("EndTime") or "").strip())
    if st_dt is None or et_dt is None:
        return False
    return (st_dt + (et_dt - st_dt) / 2).date() == target_date


def _matching_slot_indices(times: list[dict[str, Any]], target_date: Any) -> list[int]:
    direct = [i for i, s in enumerate(times) if isinstance(s, dict) and _slot_starts_on_date(s, target_date)]
    return direct if direct else [i for i, s in enumerate(times) if isinstance(s, dict) and _slot_matches_date(s, target_date)]


def _pick_slot_index(times: list[dict[str, Any]], target_date: Any, day_offset: int) -> int:
    matched = _matching_slot_indices(times, target_date)
    if matched:
        for idx in matched:
            st = _parse_cwa_dt(str(times[idx].get("startTime") or times[idx].get("StartTime") or ""))
            if st is not None and 6 <= st.hour < 18:
                return idx
        return matched[0]
    if day_offset == 0:
        return 0
    return day_offset if day_offset < len(times) else len(times) - 1


def parse_36h_payload(payload: dict[str, Any], *, location: str, day_offset: int, now_dt: datetime) -> WeatherResult:
    """Parse CWA F-C0032-001 36-hour payload into `WeatherResult`."""
    if not isinstance(payload, dict):
        raise WeatherToolError("bad_payload", "CWA 36h response is not a JSON object", location=location)
    records = payload.get("records")
    if not isinstance(records, dict):
        raise WeatherToolError("bad_payload", "CWA 36h response missing records", location=location)
    locations = records.get("location")
    if not isinstance(locations, list) or not locations:
        raise WeatherToolError("no_forecast", f"no 36h forecast returned for {location}", location=location)

    loc_obj = next((item for item in locations if isinstance(item, dict) and item.get("locationName") == location), None)
    if loc_obj is None:
        if len(locations) == 1 and isinstance(locations[0], dict) and not locations[0].get("locationName"):
            loc_obj = locations[0]
        else:
            raise WeatherToolError("no_forecast", f"location {location!r} not found in 36h forecast", location=location)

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
    matched_indices = _matching_slot_indices(wx_times, target_date) or [slot_idx]

    def _param(el_name: str, idx: int) -> str | None:
        arr = elems.get(el_name) or []
        if 0 <= idx < len(arr) and isinstance(arr[idx], dict):
            param = arr[idx].get("parameter") or {}
            if isinstance(param, dict) and param.get("parameterName") is not None:
                return str(param["parameterName"]).strip()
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
    return WeatherResult(
        location=location, day_offset=day_offset,
        summary=format_spoken_summary(location=location, day_offset=day_offset, wx=wx, min_temp_c=min_t, max_temp_c=max_t, pop_pct=pop),
        wx=wx, min_temp_c=min_t, max_temp_c=max_t, pop_pct=pop, dataset=DATASET_36H,
        start_time=str(slot0.get("startTime") or ""), end_time=str(slot0.get("endTime") or ""), cached=False,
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
        for k in (*preferred_keys, "value", "Value"):
            if k in ev and ev[k] not in (None, "", "-"):
                return str(ev[k]).strip()
    return None


def parse_weekly_payload(payload: dict[str, Any], *, location: str, day_offset: int, now_dt: datetime) -> WeatherResult:
    """Parse CWA F-D0047-091 1-week payload into `WeatherResult`."""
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

    loc_obj = next((i for i in loc_list if str(i.get("LocationName") or i.get("locationName") or "").strip() == location), None)
    if loc_obj is None:
        if len(loc_list) == 1 and not (loc_list[0].get("LocationName") or loc_list[0].get("locationName")):
            loc_obj = loc_list[0]
        else:
            raise WeatherToolError("no_forecast", f"location {location!r} not found in weekly forecast", location=location)

    elems: dict[str, list[dict[str, Any]]] = {}
    for el in loc_obj.get("WeatherElement") or loc_obj.get("weatherElement") or []:
        if not isinstance(el, dict):
            continue
        ename = str(el.get("ElementName") or el.get("elementName") or "").strip()
        times = el.get("Time") or el.get("time") or []
        if ename and isinstance(times, list):
            elems[ename] = times

    wx_times = elems.get("天氣現象") or elems.get("Wx") or []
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
        matched_idx = _matching_slot_indices(times, target_date) or [_pick_slot_index(times, target_date, day_offset)]
        return [v for v in (_parse_int(_extract_element_value(times[idx], keys)) for idx in matched_idx) if v is not None]

    min_vals = _collect_ints(elems.get("最低溫度") or elems.get("MinT") or [], ("MinTemperature", "minTemperature"))
    max_vals = _collect_ints(elems.get("最高溫度") or elems.get("MaxT") or [], ("MaxTemperature", "maxTemperature"))
    pop_vals = _collect_ints(elems.get("12小時降雨機率") or elems.get("PoP12h") or [], ("ProbabilityOfPrecipitation", "probabilityOfPrecipitation"))
    min_t, max_t, pop = (min(min_vals) if min_vals else None), (max(max_vals) if max_vals else None), (max(pop_vals) if pop_vals else None)
    return WeatherResult(
        location=location, day_offset=day_offset,
        summary=format_spoken_summary(location=location, day_offset=day_offset, wx=wx, min_temp_c=min_t, max_temp_c=max_t, pop_pct=pop),
        wx=wx, min_temp_c=min_t, max_temp_c=max_t, pop_pct=pop, dataset=DATASET_WEEKLY,
        start_time=str(wx_slot.get("StartTime") or wx_slot.get("startTime") or ""),
        end_time=str(wx_slot.get("EndTime") or wx_slot.get("endTime") or ""), cached=False,
    )


__all__ = [
    "CANONICAL_LOCATIONS", "DATASET_36H", "DATASET_WEEKLY", "TAIPEI_TZ",
    "WeatherResult", "WeatherToolError", "format_spoken_summary",
    "normalize_taiwan_location", "parse_36h_payload", "parse_weekly_payload",
]
