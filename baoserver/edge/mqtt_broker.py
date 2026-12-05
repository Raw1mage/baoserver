"""MQTT downlink broker & PushProtocol facade (A23 compatibility re-exports)."""
from __future__ import annotations

from baoserver.edge.mqtt_codec import (
    _MQTT_PROTOCOL_NAMES,
    _read_utf8,
    _recv_exact,
    topic_matches as _topic_matches,
    build_connack,
    build_pingresp,
    build_puback,
    build_publish,
    build_suback,
    check_tls_san,
    encode_mqtt_str,
    encode_remaining_length,
    parse_connect_packet,
    parse_publish_packet,
    parse_subscribe_packet,
    read_mqtt_packet,
)
from baoserver.edge.mqtt_push import (
    MqttBrokerError,
    build_alarm_push,
    build_alarm_push_sequence,
    build_bigmaster_alarm_push,
    build_dnd_push,
    build_inverse_control_push,
    build_push_protocol_envelope,
    push_audio_to_speaker,
)
from baoserver.edge.mqtt_server import MqttDownlinkBroker, _MqttClientSession
from baoserver.edge.ports import alarm_uuid_to_int_id

__all__ = [
    "MqttBrokerError",
    "MqttDownlinkBroker",
    "_MqttClientSession",
    "_MQTT_PROTOCOL_NAMES",
    "_read_utf8",
    "_recv_exact",
    "_topic_matches",
    "alarm_uuid_to_int_id",
    "build_alarm_push",
    "build_alarm_push_sequence",
    "build_bigmaster_alarm_push",
    "build_connack",
    "build_dnd_push",
    "build_inverse_control_push",
    "build_pingresp",
    "build_puback",
    "build_publish",
    "build_push_protocol_envelope",
    "build_suback",
    "check_tls_san",
    "encode_mqtt_str",
    "encode_remaining_length",
    "parse_connect_packet",
    "parse_publish_packet",
    "parse_subscribe_packet",
    "push_audio_to_speaker",
    "read_mqtt_packet",
]
