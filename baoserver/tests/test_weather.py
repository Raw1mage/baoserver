"""Offline unit tests for baoserver.agent.tools.weather (P3.2)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import tempfile
import unittest
import urllib.parse

from baoserver.agent.tools import (
    GET_WEATHER_DECLARATION,
    CwaWeatherTool,
    WeatherToolError,
    normalize_taiwan_location,
)

TAIPEI_TZ = timezone(timedelta(hours=8))


def _write_key(directory: str, value: str = "CWA-TEST-KEY-001", mode: int = 0o600) -> str:
    path = os.path.join(directory, "weather.key")
    with open(path, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    os.chmod(path, mode)
    return path


def _sample_36h_payload(location: str = "臺北市") -> dict:
    return {
        "success": "true",
        "records": {
            "location": [
                {
                    "locationName": location,
                    "weatherElement": [
                        {
                            "elementName": "Wx",
                            "time": [
                                {
                                    "startTime": "2026-12-02 06:00:00",
                                    "endTime": "2026-12-02 18:00:00",
                                    "parameter": {"parameterName": "多雲時晴"},
                                },
                                {
                                    "startTime": "2026-12-02 18:00:00",
                                    "endTime": "2026-12-03 06:00:00",
                                    "parameter": {"parameterName": "多雲短暫雨"},
                                },
                                {
                                    "startTime": "2026-12-03 06:00:00",
                                    "endTime": "2026-12-03 18:00:00",
                                    "parameter": {"parameterName": "晴時多雲"},
                                },
                            ],
                        },
                        {
                            "elementName": "PoP",
                            "time": [
                                {
                                    "startTime": "2026-12-02 06:00:00",
                                    "endTime": "2026-12-02 18:00:00",
                                    "parameter": {"parameterName": "20"},
                                },
                                {
                                    "startTime": "2026-12-02 18:00:00",
                                    "endTime": "2026-12-03 06:00:00",
                                    "parameter": {"parameterName": "40"},
                                },
                                {
                                    "startTime": "2026-12-03 06:00:00",
                                    "endTime": "2026-12-03 18:00:00",
                                    "parameter": {"parameterName": "10"},
                                },
                            ],
                        },
                        {
                            "elementName": "MinT",
                            "time": [
                                {
                                    "startTime": "2026-12-02 06:00:00",
                                    "endTime": "2026-12-02 18:00:00",
                                    "parameter": {"parameterName": "18"},
                                },
                                {
                                    "startTime": "2026-12-02 18:00:00",
                                    "endTime": "2026-12-03 06:00:00",
                                    "parameter": {"parameterName": "16"},
                                },
                                {
                                    "startTime": "2026-12-03 06:00:00",
                                    "endTime": "2026-12-03 18:00:00",
                                    "parameter": {"parameterName": "17"},
                                },
                            ],
                        },
                        {
                            "elementName": "MaxT",
                            "time": [
                                {
                                    "startTime": "2026-12-02 06:00:00",
                                    "endTime": "2026-12-02 18:00:00",
                                    "parameter": {"parameterName": "24"},
                                },
                                {
                                    "startTime": "2026-12-02 18:00:00",
                                    "endTime": "2026-12-03 06:00:00",
                                    "parameter": {"parameterName": "20"},
                                },
                                {
                                    "startTime": "2026-12-03 06:00:00",
                                    "endTime": "2026-12-03 18:00:00",
                                    "parameter": {"parameterName": "25"},
                                },
                            ],
                        },
                    ],
                }
            ]
        },
    }


def _sample_weekly_payload(location: str = "高雄市") -> dict:
    return {
        "success": "true",
        "records": {
            "Locations": [
                {
                    "Location": [
                        {
                            "LocationName": location,
                            "WeatherElement": [
                                {
                                    "ElementName": "天氣現象",
                                    "Time": [
                                        {
                                            "StartTime": "2026-12-04T06:00:00+08:00",
                                            "EndTime": "2026-12-04T18:00:00+08:00",
                                            "ElementValue": [{"Weather": "晴朗穩定"}],
                                        },
                                        {
                                            "StartTime": "2026-12-04T18:00:00+08:00",
                                            "EndTime": "2026-12-05T06:00:00+08:00",
                                            "ElementValue": [{"Weather": "晴時多雲"}],
                                        },
                                    ],
                                },
                                {
                                    "ElementName": "最低溫度",
                                    "Time": [
                                        {
                                            "StartTime": "2026-12-04T06:00:00+08:00",
                                            "EndTime": "2026-12-04T18:00:00+08:00",
                                            "ElementValue": [{"MinTemperature": "21"}],
                                        },
                                    ],
                                },
                                {
                                    "ElementName": "最高溫度",
                                    "Time": [
                                        {
                                            "StartTime": "2026-12-04T06:00:00+08:00",
                                            "EndTime": "2026-12-04T18:00:00+08:00",
                                            "ElementValue": [{"MaxTemperature": "28"}],
                                        },
                                    ],
                                },
                                {
                                    "ElementName": "12小時降雨機率",
                                    "Time": [
                                        {
                                            "StartTime": "2026-12-04T06:00:00+08:00",
                                            "EndTime": "2026-12-04T18:00:00+08:00",
                                            "ElementValue": [{"ProbabilityOfPrecipitation": "10"}],
                                        },
                                    ],
                                },
                            ],
                        }
                    ]
                }
            ]
        },
    }


class CwaWeatherToolTest(unittest.TestCase):
    def test_location_normalization_and_declaration(self):
        self.assertEqual(normalize_taiwan_location("台北"), "臺北市")
        self.assertEqual(normalize_taiwan_location("台北市"), "臺北市")
        self.assertEqual(normalize_taiwan_location("新北"), "新北市")
        self.assertEqual(normalize_taiwan_location("台中"), "臺中市")
        self.assertEqual(normalize_taiwan_location("台南"), "臺南市")
        self.assertEqual(normalize_taiwan_location("高雄"), "高雄市")
        self.assertEqual(normalize_taiwan_location("桃園"), "桃園市")
        self.assertEqual(normalize_taiwan_location("馬祖"), "連江縣")
        with self.assertRaises(WeatherToolError) as ctx:
            normalize_taiwan_location("東京")
        self.assertEqual(ctx.exception.code, "invalid_location")

        self.assertEqual(GET_WEATHER_DECLARATION["name"], "get_weather")
        self.assertIn("location", GET_WEATHER_DECLARATION["parameters"]["properties"])
        self.assertIn("day_offset", GET_WEATHER_DECLARATION["parameters"]["properties"])

    def test_36h_today_tomorrow_and_ttl_cache(self):
        with tempfile.TemporaryDirectory() as td:
            key_path = _write_key(td, "cwa-secret-xyz")
            now_mono = [100.0]
            calls = []
            fixed_now = datetime(2026, 12, 2, 10, 0, tzinfo=TAIPEI_TZ)

            def fake_get(url, headers, timeout_s):
                calls.append((url, headers, timeout_s))
                return 200, json.dumps(_sample_36h_payload("臺北市")).encode("utf-8")

            tool = CwaWeatherTool(
                key_file=key_path,
                cache_ttl_s=900.0,
                http_get=fake_get,
                clock=lambda: now_mono[0],
                now_dt=lambda: fixed_now,
            )

            res_today = tool.get_weather("台北", day_offset=0)
            self.assertEqual(res_today.location, "臺北市")
            self.assertEqual(res_today.dataset, "F-C0032-001")
            self.assertEqual(res_today.wx, "多雲時晴")
            self.assertEqual(res_today.min_temp_c, 16)
            self.assertEqual(res_today.max_temp_c, 24)
            self.assertEqual(res_today.pop_pct, 40)
            self.assertFalse(res_today.cached)
            self.assertIn("臺北市今天多雲時晴", res_today.summary)
            self.assertIn("16到24度", res_today.summary)
            self.assertIn("降雨機率40%", res_today.summary)

            # Verify secret is sent in Authorization header and NOT in URL
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1]["Authorization"], "cwa-secret-xyz")
            self.assertNotIn("cwa-secret-xyz", calls[0][0])
            self.assertIn(urllib.parse.quote("臺北市"), calls[0][0])

            # Cache hit within 15 min TTL
            now_mono[0] = 500.0
            res_cached = tool.get_weather("臺北市", day_offset=0)
            self.assertTrue(res_cached.cached)
            self.assertEqual(len(calls), 1)

            # Tomorrow (day_offset=1) uses 36h dataset, different cache key
            res_tmrw = tool.get_weather("台北", day_offset=1)
            self.assertEqual(res_tmrw.wx, "晴時多雲")
            self.assertEqual(res_tmrw.min_temp_c, 17)
            self.assertEqual(res_tmrw.max_temp_c, 25)
            self.assertEqual(res_tmrw.pop_pct, 10)
            self.assertIn("臺北市明天晴時多雲", res_tmrw.summary)
            self.assertEqual(len(calls), 2)

            # Cache expires after TTL
            now_mono[0] = 1005.0
            res_expired = tool.get_weather("台北", day_offset=0)
            self.assertFalse(res_expired.cached)
            self.assertEqual(len(calls), 3)

    def test_weekly_dataset_day_offset_2(self):
        with tempfile.TemporaryDirectory() as td:
            key_path = _write_key(td)
            fixed_now = datetime(2026, 12, 2, 10, 0, tzinfo=TAIPEI_TZ)
            seen_urls = []

            def fake_get(url, headers, timeout_s):
                del headers, timeout_s
                seen_urls.append(url)
                return 200, json.dumps(_sample_weekly_payload("高雄市")).encode("utf-8")

            tool = CwaWeatherTool(
                key_file=key_path,
                http_get=fake_get,
                now_dt=lambda: fixed_now,
            )
            res = tool.get_weather("高雄", day_offset=2)
            self.assertEqual(res.dataset, "F-D0047-091")
            self.assertEqual(res.location, "高雄市")
            self.assertEqual(res.wx, "晴朗穩定")
            self.assertEqual(res.min_temp_c, 21)
            self.assertEqual(res.max_temp_c, 28)
            self.assertEqual(res.pop_pct, 10)
            self.assertIn("高雄市後天晴朗穩定", res.summary)
            self.assertIn("F-D0047-091", seen_urls[0])

    def test_key_permission_errors_and_no_error_caching(self):
        with tempfile.TemporaryDirectory() as td:
            missing = os.path.join(td, "missing.key")
            t_missing = CwaWeatherTool(key_file=missing)
            with self.assertRaises(WeatherToolError) as ctx1:
                t_missing.get_weather("台北")
            self.assertEqual(ctx1.exception.code, "key_missing")

            bad_perm = _write_key(td, "secret-key", mode=0o644)
            t_perm = CwaWeatherTool(key_file=bad_perm)
            with self.assertRaises(WeatherToolError) as ctx2:
                t_perm.get_weather("台北")
            self.assertEqual(ctx2.exception.code, "key_permission")

            good_key = _write_key(td, "cwa-flaky-secret", mode=0o600)
            calls = {"n": 0}
            fixed_now = datetime(2026, 12, 2, 10, 0, tzinfo=TAIPEI_TZ)

            def flaky_get(url, headers, timeout_s):
                del url, headers, timeout_s
                calls["n"] += 1
                if calls["n"] == 1:
                    return 503, b"service unavailable cwa-flaky-secret"
                return 200, json.dumps(_sample_36h_payload("臺中市")).encode("utf-8")

            t_flaky = CwaWeatherTool(key_file=good_key, http_get=flaky_get, now_dt=lambda: fixed_now)
            with self.assertRaises(WeatherToolError) as ctx3:
                t_flaky.get_weather("台中")
            self.assertEqual(ctx3.exception.code, "http_503")
            self.assertNotIn("cwa-flaky-secret", str(ctx3.exception))
            self.assertIn("<REDACTED>", str(ctx3.exception))

            # Errors must never be cached
            res_ok = t_flaky.get_weather("台中")
            self.assertEqual(res_ok.location, "臺中市")
            self.assertEqual(calls["n"], 2)

            with self.assertRaises(WeatherToolError) as ctx_day:
                t_flaky.get_weather("台中", day_offset=7)
            self.assertEqual(ctx_day.exception.code, "invalid_day_offset")


if __name__ == "__main__":
    unittest.main()
