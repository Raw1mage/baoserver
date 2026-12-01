"""Unit tests for baoserver.core.mapper (P1.3, design §5.1, §7, D-5)."""
from __future__ import annotations

import unittest

from baoserver.core.mapper import (
    COMMAND_INTENTS,
    DEVICE_COMMAND_DOMAIN,
    FREEFORM_DOMAIN,
    FREEFORM_INTENT,
    MapperError,
    ReplyMapper,
    command_to_carrier,
    legacy_dict_to_turn_reply,
    map_reply_to_intent_protocol,
    turn_reply_to_legacy_dict,
)
from baoserver.core.turns import CommandAction, TurnReply


class ReplyMapperTest(unittest.TestCase):
    def setUp(self):
        self.mapper = ReplyMapper()

    def test_freeform_speak_reply_maps_to_chat_reply_type_t(self):
        reply = TurnReply(speak_text="今天天氣很好", commands=[], session="end_session")
        mapped = self.mapper.map_with_meta(reply, sid="sid-1", transcript="今天天氣很好")
        self.assertEqual(mapped.reply_kind, "speak")
        self.assertIsNone(mapped.command_intent)
        self.assertEqual(mapped.dropped_commands, ())

        ip = mapped.intent_protocol
        self.assertEqual(ip["code"], "200")
        self.assertEqual(ip["sid"], "sid-1")
        self.assertEqual(ip["text"], "今天天氣很好")
        self.assertEqual(ip["domain"], FREEFORM_DOMAIN)
        self.assertEqual(ip["english_domain"], FREEFORM_DOMAIN)
        self.assertEqual(ip["intent"], FREEFORM_INTENT)
        self.assertEqual(ip["answer"], {"type": "T", "text": "今天天氣很好"})
        self.assertNotIn("slots", ip)

    def test_all_frozen_and_w1a_commands_map_to_general_command_carriers(self):
        cases = [
            (CommandAction("volume_set", 5), "set_command", {"command_value": [{"slot_type": "number", "text": "5", "value": "5"}]}),
            (CommandAction("volume_up", None), "up_command", {}),
            (CommandAction("volume_up", 2), "up_command", {"command_value": [{"slot_type": "number", "text": "2", "value": "2"}]}),
            (CommandAction("volume_down", None), "down_command", {}),
            (CommandAction("volume_down", 3), "down_command", {"command_value": [{"slot_type": "number", "text": "3", "value": "3"}]}),
            (CommandAction("volume_max"), "max_command", {}),
            (CommandAction("volume_min"), "min_command", {}),
            (CommandAction("mute"), "mute", {}),
            (CommandAction("unmute"), "unmute", {}),
            (CommandAction("ask_volume"), "ask_volume", {}),
            (CommandAction("bt_open"), "open_command", {}),
            (CommandAction("bt_close"), "close_command", {}),
            (CommandAction("bt_connect"), "connect_command", {}),
            (CommandAction("play"), "play", {}),
            (CommandAction("pause"), "pause", {}),
            (CommandAction("stop"), "stop", {}),
            (CommandAction("next"), "next", {}),
            (CommandAction("previous"), "previous", {}),
        ]
        seen_names = set()
        for cmd, want_intent, want_slots in cases:
            seen_names.add(cmd.name)
            dom, intent, slots = command_to_carrier(cmd)
            self.assertEqual(dom, DEVICE_COMMAND_DOMAIN)
            self.assertEqual(intent, want_intent)
            self.assertEqual(slots, want_slots)

            ip = map_reply_to_intent_protocol(
                TurnReply(speak_text="好的", commands=[cmd], session="end_session"),
                sid="sid-cmd",
                transcript="指令",
            )
            self.assertEqual(ip["domain"], "general_command")
            self.assertEqual(ip["english_domain"], "general_command")
            self.assertEqual(ip["intent"], want_intent)
            self.assertEqual(ip["slots"], want_slots)
            self.assertEqual(ip["answer"], {"type": "T", "text": "好的"})

        self.assertEqual(seen_names, set(COMMAND_INTENTS.keys()))

    def test_multiple_commands_uses_first_and_records_dropped(self):
        reply = TurnReply(
            speak_text="已調大並暫停",
            commands=[CommandAction("volume_up"), CommandAction("pause"), CommandAction("bt_open")],
            session="continue",
        )
        mapped = self.mapper.map_with_meta(reply, sid="sid-multi", transcript="大聲一點並暫停")
        self.assertEqual(mapped.reply_kind, "command")
        self.assertEqual(mapped.command_intent, "up_command")
        self.assertEqual(mapped.dropped_commands, ("pause", "bt_open"))
        self.assertEqual(mapped.intent_protocol["intent"], "up_command")
        self.assertEqual(mapped.intent_protocol["answer"]["text"], "已調大並暫停")

    def test_media_audio_url_maps_to_type_a(self):
        reply = TurnReply(
            speak_text="",
            commands=[],
            session="end_session",
            audio_url="http://192.168.50.12/ainirobot/m1.mp3",
            domain="music",
            intent="play",
        )
        mapped = self.mapper.map_with_meta(reply, sid="sid-media", transcript="")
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

    def test_empty_reply_maps_to_none(self):
        mapped = self.mapper.map_with_meta(TurnReply(), sid="sid-empty", transcript="嗯")
        self.assertEqual(mapped.reply_kind, "none")
        self.assertEqual(mapped.intent_protocol, {"code": "200", "sid": "sid-empty", "text": "嗯"})

    def test_invalid_command_value_raises_mapper_error(self):
        with self.assertRaises(MapperError):
            command_to_carrier(CommandAction("volume_set", None))
        with self.assertRaises(MapperError):
            command_to_carrier(CommandAction("mute", 3))
        with self.assertRaises(MapperError):
            self.mapper.map("not-a-reply", sid="sid-err")  # type: ignore[arg-type]

    def test_legacy_dict_roundtrip(self):
        legacy = {
            "kind": "command",
            "domain": "general_command",
            "intent": "set_command",
            "slots": {"command_value": [{"slot_type": "number", "text": "3", "value": "3"}]},
            "text": "",
        }
        tr = legacy_dict_to_turn_reply(legacy)
        self.assertEqual(tr.commands, [CommandAction("volume_set", 3)])
        self.assertEqual(turn_reply_to_legacy_dict(tr), legacy)


if __name__ == "__main__":
    unittest.main()
