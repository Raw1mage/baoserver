"""Local sherpa-onnx VITS TTS provider (preserves existing worker behavior, strict no-fallback)."""
from __future__ import annotations

import base64
from collections import OrderedDict
import json
import os
import subprocess
import threading
import time

from baoserver.core.config import DEFAULT_RULES_PATH
from baoserver.providers.speech import (
    MODEL_DIR,
    _TTS_WORKER_SCRIPT,
    _resolve_speech_python,
    resolve_tts_speed,
)
from baoserver.providers.tts.base import BaseTtsProvider, TtsProviderError, TtsResult


_TRAD_TO_SIMP_TABLE = str.maketrans(
    {
        "音": "音", "響": "响", "響": "响", "聲": "声", "調": "调", "設": "设", "置": "置", "開": "开",
        "關": "关", "閉": "闭", "藍": "蓝", "連": "连", "接": "接", "切": "切", "換": "换", "播": "播",
        "暫": "暂", "停": "停", "繼": "继", "續": "续", "樂": "乐", "首": "首", "靜": "静", "點": "点",
        "現": "现", "在": "在", "臺": "台", "灣": "湾", "時": "时", "間": "间", "鬧": "闹", "鐘": "钟",
        "計": "计", "倒": "倒", "數": "数", "分": "分", "秒": "秒", "後": "后", "機": "机", "睡": "睡",
        "覺": "觉", "晚": "晚", "準": "准", "備": "备", "請": "请", "幫": "帮", "您": "您", "綁": "绑",
        "定": "定", "帳": "账", "號": "号", "網": "网", "頁": "页", "完": "完", "成": "成", "配": "配",
        "對": "对", "碼": "码", "為": "为", "已": "已", "經": "经", "將": "将", "選": "选", "擇": "择",
        "單": "单", "曲": "曲", "循": "循", "環": "环", "隨": "随", "順": "顺", "序": "序", "目": "目",
        "前": "前", "沒": "没", "有": "有", "氣": "气", "溫": "温", "度": "度", "雲": "云", "陰": "阴",
        "晴": "晴", "雨": "雨", "風": "风", "明": "明", "今": "今", "昨": "昨", "週": "周", "這": "这",
        "個": "个", "們": "们", "說": "说", "話": "话", "聽": "听", "試": "试", "語": "语", "寫": "写",
        "讀": "读", "查": "查", "詢": "询", "錄": "录", "紀": "纪", "儲": "储", "存": "存", "刪": "删",
        "除": "除", "取": "取", "消": "消", "重": "重", "新": "新", "啟": "启", "動": "动", "錯": "错",
        "誤": "误", "失": "失", "敗": "败", "無": "无", "法": "法", "鍵": "键", "鑰": "钥", "憑": "凭",
        "證": "证", "槽": "槽", "位": "位", "與": "与", "或": "或", "進": "进", "行": "行", "裡": "里",
        "邊": "边", "過": "过", "來": "来", "去": "去", "給": "给", "還": "还", "沒": "没", "麼": "么",
        "什": "什", "嗎": "吗", "吧": "吧", "呢": "呢", "啊": "啊", "哦": "哦", "條": "条", "件": "件",
        "數": "数", "資": "资", "訊": "讯", "電": "电", "腦": "脑", "歡": "欢", "迎": "迎", "歸": "归",
        "兩": "两", "萬": "万", "億": "亿", "幾": "几", "歲": "岁", "年": "年", "月": "月", "日": "日",
        "號": "号", "體": "体", "實": "实", "際": "际", "認": "认", "識": "识", "記": "记", "得": "得",
        "藥": "药", "吃": "吃", "喝": "喝", "飯": "饭", "麵": "面", "湯": "汤", "東": "东", "西": "西",
        "區": "区", "縣": "县", "市": "市", "鄉": "乡", "鎮": "镇", "村": "村", "路": "路", "街": "街",
        "並": "并", "內": "内", "別": "别", "務": "务", "問": "问", "囉": "啰", "執": "执", "夢": "梦",
        "復": "复", "戶": "户", "擁": "拥", "斷": "断", "於": "于", "檔": "档", "檢": "检", "減": "减",
        "煩": "烦", "獲": "获", "當": "当", "純": "纯", "級": "级", "絡": "络", "繁": "繁", "著": "着",
        "裝": "装", "複": "复", "輸": "输", "轉": "转", "頻": "频", "題": "题", "類": "类", "鈴": "铃",
        "醒": "醒", "廳": "厅", "臥": "卧", "燈": "灯", "離": "离", "線": "线", "訊": "讯", "預": "预",
        "報": "报", "濕": "湿", "塵": "尘", "霧": "雾", "衛": "卫", "星": "星",
    }
)


def normalize_for_aishell3(text: str) -> str:
    """Convert common Traditional Chinese characters to Simplified for vits-icefall-zh-aishell3."""
    return (text or "").strip().translate(_TRAD_TO_SIMP_TABLE)


class SherpaVitsTtsProvider(BaseTtsProvider):
    """sherpa-onnx vits-icefall-zh-aishell3 subprocess worker provider."""

    name = "sherpa_vits"

    def __init__(
        self,
        *,
        tts_speed: float | None = None,
        rules_path: str = DEFAULT_RULES_PATH,
        model_dir: str = "",
        python_bin: str = "",
        warm_phrases: tuple[str, ...] = ("音量调到五", "音量调到十", "你好"),
        cache_max_entries: int = 64,
    ):
        self.tts_speed = resolve_tts_speed(tts_speed, rules_path)
        self.model_dir = model_dir or os.environ.get("BAOSERVER_TTS_MODEL_DIR", "").strip() or MODEL_DIR
        self.python_bin = _resolve_speech_python(python_bin)
        self.cache_max_entries = max(0, int(cache_max_entries))

        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._ready = False
        self._pcm_cache: OrderedDict[tuple[str, float], tuple[bytes, dict]] = OrderedDict()

        self._has_sherpa = os.path.isfile(self.python_bin) and os.path.isfile(
            os.path.join(self.model_dir, "model.onnx")
        )
        if self._has_sherpa:
            self._spawn_worker()
            if warm_phrases:
                threading.Thread(
                    target=self._warmup,
                    args=(warm_phrases,),
                    name="baoserver-sherpa-warmup",
                    daemon=True,
                ).start()

    def _spawn_worker(self) -> None:
        try:
            self._proc = subprocess.Popen(
                [self.python_bin, "-c", _TTS_WORKER_SCRIPT, self.model_dir],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            self._ready = False
        except Exception as e:
            self._proc = None
            self._ready = False
            raise TtsProviderError(
                "worker_spawn_failed",
                f"failed to spawn sherpa_vits worker: {e}",
                provider=self.name,
            ) from e

    def _ensure_ready(self) -> None:
        if not self._has_sherpa:
            raise TtsProviderError(
                "model_or_python_missing",
                f"sherpa_vits python ({self.python_bin}) or model ({self.model_dir}) missing",
                provider=self.name,
            )
        if self._ready and self._proc is not None and self._proc.poll() is None:
            return
        if self._proc is None or self._proc.poll() is not None:
            self._spawn_worker()
        assert self._proc is not None and self._proc.stdout is not None
        line = self._proc.stdout.readline()
        if not line:
            self._ready = False
            raise TtsProviderError(
                "worker_eof",
                "sherpa_vits worker closed stdout before ready",
                provider=self.name,
            )
        try:
            msg = json.loads(line)
        except Exception as e:
            self._ready = False
            raise TtsProviderError(
                "worker_bad_handshake",
                f"invalid sherpa_vits handshake: {e}",
                provider=self.name,
            ) from e
        if not msg.get("ready"):
            self._ready = False
            raise TtsProviderError(
                "worker_not_ready",
                f"sherpa_vits worker did not report ready: {msg}",
                provider=self.name,
            )
        self._ready = True

    def _warmup(self, phrases: tuple[str, ...]) -> None:
        for phrase in phrases:
            try:
                self.synthesize_pcm(phrase)
            except Exception:
                break

    def synthesize_pcm(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float | None = None,
        bypass_cache: bool = False,
    ) -> TtsResult:
        del voice
        clean_text = normalize_for_aishell3(text)
        if not clean_text:
            raise TtsProviderError("empty_text", "cannot synthesize empty text", provider=self.name)
        spd = self.tts_speed if speed is None else float(speed)
        ckey = (clean_text, spd)

        with self._lock:
            if not bypass_cache and self.cache_max_entries > 0 and ckey in self._pcm_cache:
                self._pcm_cache.move_to_end(ckey)
                pcm, meta = self._pcm_cache[ckey]
                return TtsResult(
                    ok=True,
                    pcm_s16le_16k=pcm,
                    source_format="pcm16k",
                    latency_ms=0.0,
                    engine="sherpa_vits_aishell3",
                    cached=True,
                    meta=dict(meta),
                )

            self._ensure_ready()
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            t0 = time.monotonic()
            try:
                self._proc.stdin.write(
                    json.dumps({"text": clean_text, "sid": 0, "speed": spd}, ensure_ascii=False) + "\n"
                )
                self._proc.stdin.flush()
                line = self._proc.stdout.readline()
            except Exception as e:
                self._ready = False
                raise TtsProviderError(
                    "worker_io_error",
                    f"sherpa_vits worker I/O failed: {e}",
                    provider=self.name,
                ) from e

            if not line:
                self._ready = False
                raise TtsProviderError(
                    "worker_eof",
                    "sherpa_vits worker returned EOF",
                    provider=self.name,
                )
            try:
                res = json.loads(line)
            except Exception as e:
                self._ready = False
                raise TtsProviderError(
                    "worker_bad_response",
                    f"invalid JSON from sherpa_vits worker: {e}",
                    provider=self.name,
                ) from e

            if not res.get("ok"):
                raise TtsProviderError(
                    "worker_synth_error",
                    str(res.get("error") or "sherpa_vits synthesis failed"),
                    provider=self.name,
                )
            pcm = base64.b64decode(res["pcm_b64"])
            dt_ms = (time.monotonic() - t0) * 1000.0
            meta = {
                "tts_speed": spd,
                "pcm_samples": res["samples"],
                "pcm_rms": res["pcm_rms"],
            }
            if not bypass_cache and self.cache_max_entries > 0:
                self._pcm_cache[ckey] = (pcm, meta)
                self._pcm_cache.move_to_end(ckey)
                while len(self._pcm_cache) > self.cache_max_entries:
                    self._pcm_cache.popitem(last=False)

            return TtsResult(
                ok=True,
                pcm_s16le_16k=pcm,
                source_format="pcm16k",
                latency_ms=dt_ms,
                engine="sherpa_vits_aishell3",
                cached=False,
                meta=meta,
            )

    def close(self) -> None:
        with self._lock:
            p = self._proc
            self._proc = None
            self._ready = False
        if p is not None:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
