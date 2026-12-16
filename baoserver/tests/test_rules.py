"""Unit tests for baoserver.core.rules and W1a carrier generation."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from baoserver.agent.hook import RuleTableHook, utterance
from baoserver.core.rules import parse_device_command, parse_volume_command
from baoserver.edge.nlu import build_intent_protocol


class W1aRulesTest(unittest.TestCase):
    def _assert_cmd(self, text, expected_intent, expected_slots=None, expect_answer_text=True):
        r = parse_device_command(text)
        self.assertIsNotNone(r, f"expected command for {text!r}, got None")
        self.assertEqual(r["kind"], "command", text)
        self.assertEqual(r["domain"], "general_command", text)
        self.assertEqual(r["intent"], expected_intent, text)
        if expected_slots is not None:
            self.assertEqual(r["slots"], expected_slots, text)
        if expect_answer_text:
            self.assertTrue(r.get("text"), f"expected non-empty answer text for {text!r}")

        ip = build_intent_protocol(r, "sid-test", text)
        self.assertEqual(ip["code"], "200")
        self.assertEqual(ip["domain"], "general_command")
        self.assertEqual(ip["english_domain"], "general_command")
        self.assertEqual(ip["intent"], expected_intent)
        self.assertEqual(ip["answer"]["type"], "T")
        self.assertEqual(ip["slots"], r["slots"])
        return r, ip

    def test_volume_absolute_0_to_10_zh_and_arabic(self):
        for text, want in [
            ("音量調到0", "0"),
            ("音量调到零", "0"),
            ("音量調到一", "1"),
            ("把声音设为两", "2"),
            ("音量調到三", "3"),
            ("音量调到3。", "3"),
            ("音量調到五", "5"),
            ("音量调到十", "10"),
            ("音量10", "10"),
            ("volume 7", "7"),
        ]:
            self._assert_cmd(
                text,
                "set_command",
                {"command_value": [{"slot_type": "number", "text": want, "value": want}]},
                expect_answer_text=False,
            )
            self.assertIsNotNone(parse_volume_command(text))

    def test_volume_percent_0_to_100(self):
        for text, want in [
            ("音量调到0%", "0"),
            ("音量調到百分之零", "0"),
            ("音量調到5%", "1"),
            ("音量调到50%", "5"),
            ("音量調到百分之五十", "5"),
            ("音量设为百分之六十五", "7"),
            ("音量调到100%", "10"),
            ("音量调到百分之一百", "10"),
        ]:
            self._assert_cmd(
                text,
                "set_command",
                {"command_value": [{"slot_type": "number", "text": want, "value": want}]},
            )

    def test_volume_relative_up_down_and_steps(self):
        for text in (
            "大聲一點", "大声一点", "調大", "调大", "把音量調高", "音量加大一點", "声音大点", "大声",
            "音量+", "大一點", "聲音大一點吧",
        ):
            self._assert_cmd(text, "up_command", {})
        for text in (
            "小聲一點", "小声一点", "調小", "调小", "把音量調低", "音量減小一點", "声音小点", "小声",
            "音量-", "小一點", "幫我把聲音調小一下",
        ):
            self._assert_cmd(text, "down_command", {})

        for text, want in [("調高兩格", "2"), ("调高2格", "2"), ("音量加大三格", "3"), ("大声一格", "1")]:
            self._assert_cmd(
                text,
                "up_command",
                {"command_value": [{"slot_type": "number", "text": want, "value": want}]},
            )
        for text, want in [("調低兩格", "2"), ("调小3格", "3"), ("音量减小一格", "1")]:
            self._assert_cmd(
                text,
                "down_command",
                {"command_value": [{"slot_type": "number", "text": want, "value": want}]},
            )

    def test_volume_mute_unmute_max_min_ask(self):
        for text in ("靜音", "静音", "把聲音關掉", "关闭声音", "mute"):
            self._assert_cmd(text, "mute", {})
        for text in ("取消靜音", "取消静音", "解除静音", "恢復聲音", "打开声音", "unmute"):
            self._assert_cmd(text, "unmute", {})
        for text in ("最大聲", "最大声", "音量调到最大", "最大音量"):
            self._assert_cmd(text, "max_command", {})
        for text in ("最小聲", "最小声", "音量调到最小", "最小音量"):
            self._assert_cmd(text, "min_command", {})
        for text in ("現在音量多少", "目前声音几格", "当前音量"):
            self._assert_cmd(text, "ask_volume", {})

    def test_bluetooth_commands(self):
        for text in ("打開藍牙", "打开蓝牙", "開啟藍芽配對", "蓝牙打开"):
            self._assert_cmd(text, "open_command", {})
        for text in ("關閉藍牙", "关闭蓝牙", "斷開藍芽", "蓝牙关掉"):
            self._assert_cmd(text, "close_command", {})
        for text in ("連接藍牙", "连接蓝牙", "連上藍芽", "蓝牙连接"):
            self._assert_cmd(text, "connect_command", {})

    def test_playback_transport_commands(self):
        for text in ("停止", "停止播放", "停下來", "别播了"):
            self._assert_cmd(text, "stop", {})
        for text in ("暫停", "暂停", "暫停播放", "先暂停一下"):
            self._assert_cmd(text, "pause", {})
        for text in ("繼續播放", "继续播放", "恢復播放", "接著播放", "繼續放"):
            self._assert_cmd(text, "play", {})
        for text in ("下一首", "播放下一首", "切歌", "換一首歌"):
            self._assert_cmd(text, "next", {})
        for text in ("上一首", "播放上一曲", "前一首"):
            self._assert_cmd(text, "previous", {})

    def test_negative_utterances_not_misclassified(self):
        negatives = [
            "",
            "   ",
            "今天天氣很好",
            "現在幾點了",
            "明天台北會下雨嗎",
            "音量調到11",
            "音量調到15",
            "音量调到105%",
            "音量調高0格",
            "音量調高12格",
            "打開藍牙音箱說明書是什麼",
            "為什麼今天這麼大聲的雷聲",
            "小报小报。",
            "小朋友吃太多巧克力会怎么样？",
            "小康小胖。",
            "小狗喜歡吃什麼？",
            "大家早安",
            "大象有多重？",
            "降低膽固醇的方法",
            "提高免疫力怎麼做",
            "加大碼衣服",
            "今天聲音好小聲",
            "這部電影的上一首插曲是誰唱的",
            "停止線前面要停嗎",
            "暫停鍵在哪裡",
            "播放列表有什麼",
            "播放",
            "播放。",
            "請播放",
            "關閉藍牙功能怎麼用",
        ]
        for text in negatives:
            self.assertIsNone(parse_device_command(text), f"unexpected match for negative {text!r}")

    def test_rule_table_hook_integration(self):
        with tempfile.TemporaryDirectory() as td:
            rp = os.path.join(td, "rules.json")
            with open(rp, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "business": {
                            "BizSpeaker.longTermPress": {
                                "kind": "play",
                                "audio_url": "@media/m1.mp3",
                                "text": "",
                                "domain": "music",
                                "intent": "play",
                            }
                        },
                        "utterances": [],
                        "asr_default": {"kind": "none"},
                    },
                    f,
                )
            hook = RuleTableHook(path=rp, media_base="http://192.168.50.12/ainirobot")
            r1 = hook.handle(utterance("s1", "asr", "打開藍牙"))
            self.assertEqual(r1["intent"], "open_command")
            r2 = hook.handle(utterance("s2", "asr", "今天天氣不錯"))
            self.assertEqual(r2["kind"], "none")


if __name__ == "__main__":
    unittest.main()
