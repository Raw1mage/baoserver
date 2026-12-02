"""Unit tests for answer.type="TA" vs "A" audio chaining in baoserver.core.mapper."""
from __future__ import annotations

import unittest

from baoserver.core.mapper import ReplyMapper, legacy_dict_to_turn_reply
from baoserver.core.turns import TurnReply


class MapperAudioTypeTATest(unittest.TestCase):
    def setUp(self) -> None:
        self.mapper = ReplyMapper()

    def test_audio_url_with_intro_text_emits_type_ta(self) -> None:
        reply = TurnReply(
            speak_text="好的，為您播放測試音檔",
            commands=[],
            session="end_session",
            audio_url="http://192.168.50.12/ainirobot/smoke_test.m4a",
            domain="music",
            intent="play",
        )
        mapped = self.mapper.map_with_meta(reply, sid="sid-ta", transcript="測試播放 M4A")
        self.assertEqual(mapped.reply_kind, "play")
        ip = mapped.intent_protocol
        self.assertEqual(ip["domain"], "music")
        self.assertEqual(ip["english_domain"], "music")
        self.assertEqual(ip["intent"], "play")
        self.assertEqual(
            ip["answer"],
            {
                "type": "TA",
                "audio": "http://192.168.50.12/ainirobot/smoke_test.m4a",
                "text": "好的，為您播放測試音檔",
                "needHistoryReport": False,
            },
        )

    def test_audio_url_with_empty_text_preserves_type_a(self) -> None:
        reply = TurnReply(
            speak_text="",
            commands=[],
            session="end_session",
            audio_url="http://192.168.50.12/ainirobot/m1.mp3",
            domain="music",
            intent="play",
        )
        mapped = self.mapper.map_with_meta(reply, sid="sid-a", transcript="")
        self.assertEqual(mapped.reply_kind, "play")
        self.assertEqual(
            mapped.intent_protocol["answer"],
            {
                "type": "A",
                "audio": "http://192.168.50.12/ainirobot/m1.mp3",
                "text": "",
                "needHistoryReport": False,
            },
        )

    def test_audio_url_with_whitespace_only_text_preserves_type_a(self) -> None:
        reply = TurnReply(
            speak_text="   \t\n ",
            commands=[],
            session="end_session",
            audio_url="http://192.168.50.12/ainirobot/m1.mp3",
            domain="music",
            intent="play",
        )
        mapped = self.mapper.map_with_meta(reply, sid="sid-blank", transcript="")
        self.assertEqual(mapped.reply_kind, "play")
        self.assertEqual(mapped.intent_protocol["answer"]["type"], "A")

    def test_legacy_play_dict_with_text_emits_type_ta(self) -> None:
        legacy = {
            "kind": "play",
            "domain": "music",
            "intent": "play",
            "text": "現在為您播放音樂",
            "audio_url": "http://192.168.50.12/ainirobot/smoke_test.mp3",
        }
        tr = legacy_dict_to_turn_reply(legacy)
        mapped = self.mapper.map_with_meta(tr, sid="sid-legacy-ta", transcript="播音樂")
        self.assertEqual(mapped.reply_kind, "play")
        self.assertEqual(mapped.intent_protocol["answer"]["type"], "TA")
        self.assertEqual(mapped.intent_protocol["answer"]["text"], "現在為您播放音樂")
        self.assertEqual(
            mapped.intent_protocol["answer"]["audio"],
            "http://192.168.50.12/ainirobot/smoke_test.mp3",
        )

    def test_audio_url_with_intro_defaults_to_play_audio_and_ta(self) -> None:
        for blank_intent in ("", "   \t "):
            reply = TurnReply(
                speak_text="現在為您播放測試音檔",
                commands=[],
                session="end_session",
                audio_url="http://192.168.50.12/ainirobot/smoke_test.m4a",
                domain="music",
                intent=blank_intent,
            )
            mapped = self.mapper.map_with_meta(reply, sid="sid-default-intent", transcript="播放測試二")
            self.assertEqual(mapped.reply_kind, "play")
            ip = mapped.intent_protocol
            self.assertEqual(ip["domain"], "music")
            self.assertEqual(ip["english_domain"], "music")
            self.assertEqual(ip["intent"], "play_audio")
            self.assertEqual(ip["answer"]["type"], "TA")
            self.assertEqual(ip["answer"]["text"], "現在為您播放測試音檔")
            self.assertEqual(
                ip["answer"]["audio"],
                "http://192.168.50.12/ainirobot/smoke_test.m4a",
            )


if __name__ == "__main__":
    unittest.main()
