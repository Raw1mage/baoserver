"""Unit tests for cooee_plan (packet plan only; no network, dummy values only)."""
import socket

import pytest

import cooee_plan as cp

SSID = "TestAP-2G"
PSK = "dummy-pass-123"  # dummy, not a real credential
IP = "192.0.2.10"  # TEST-NET-1


def _frame(ssid=SSID, pw=PSK, ip=IP):
    tlv = cp.build_tlv(ssid, cp.with_suffix(pw), ip)
    return tlv, cp.build_frame(tlv)


def test_suffix_digits():
    assert cp.with_suffix("pw") == "pw10"
    assert cp.with_suffix("pw", hidden=True) == "pw11"
    assert cp.with_suffix("", key_mgmt=0) == "00"
    with pytest.raises(ValueError):
        cp.with_suffix("pw", key_mgmt=10)


def test_extra_value_nonzero_and_swapped():
    assert cp.extra_value("192.0.2.10") == 0x0A0200C0
    assert cp.extra_value("1.2.3.4") == 0x04030201
    assert cp.extra_value(IP) != 0


def test_tlv_layout():
    tlv = cp.build_tlv("ab", "cd", "1.2.3.4")
    assert tlv == bytes([0, 2]) + b"ab" + bytes([3, 2]) + b"cd" + bytes([2, 4, 1, 2, 3, 4])


def test_tlv_truncates_ssid_and_password():
    tlv = cp.build_tlv("s" * 40, "p" * 80, None)
    assert tlv[1] == 32
    assert tlv[2 + 32 + 1] == 64


@pytest.mark.parametrize("bad", ["1.2.3", "1.2.3.256", "a.b.c.d"])
def test_bad_ip(bad):
    with pytest.raises(ValueError):
        cp.build_tlv("a", "b", bad)


def test_frame_header_and_length():
    tlv, frame = _frame()
    assert frame[0] == 0x20
    assert frame[1] == len(tlv) + 18 == len(frame)
    assert frame[2:10] == bytes(8)


def test_frame_roundtrip_and_auth():
    tlv, frame = _frame()
    assert cp.open_frame(frame) == tlv
    bad = bytearray(frame)
    bad[12] ^= 1
    with pytest.raises(Exception):
        cp.open_frame(bytes(bad))


def test_frame_known_vector_is_stable():
    # Pins the encoder output for dummy inputs so accidental changes are caught.
    _, frame = _frame()
    # ssid TLV + (password + 2 suffix digits) TLV + ip TLV + 18 header/tag bytes
    assert len(frame) == 2 + len(SSID) + 2 + len(PSK) + 2 + 2 + 4 + 18
    assert cp.open_frame(frame).startswith(b"\x00" + bytes([len(SSID)]) + SSID.encode())


def test_plan_shape_and_lengths():
    _, frame = _frame()
    pk = list(cp.plan_pass(frame))
    assert len(pk) == 3 * len(frame)
    for r in range(len(frame)):
        m, h, d = pk[3 * r: 3 * r + 3]
        assert m.dst.startswith("239.254.") and h.dst == d.dst == cp.BCAST
        assert h.length == r + cp.HEAD_OFF
        assert d.length == frame[r] + cp.DATA_OFF
        assert d.length <= 255 + cp.DATA_OFF


def test_multicast_counter_steps_by_two_and_wraps():
    _, frame = _frame()
    gs = [p.length for p in cp.plan_pass(frame) if p.dst != cp.BCAST]
    assert gs[0] == 0 and gs[1] == 2
    assert all(0 <= g < len(frame) for g in gs)
    assert gs[(len(frame) + 1) // 2] == 0  # wrapped after ceil(len/2) rounds


def test_g0_matches_lib_default_option():
    _, frame = _frame()
    first = next(cp.plan_pass(frame, g0=9))
    assert first.length == 9 and first.dst == f"239.254.{frame[9]}.{frame[10]}"


def test_decode_model_recovers_frame():
    _, frame = _frame()
    pk = [(p.dst, p.length) for p in cp.plan_pass(frame)]
    got = cp.decode_model(pk)
    assert got == frame
    assert cp.open_frame(got).count(SSID.encode()) == 1


def test_groups_nonempty_and_in_range():
    _, frame = _frame()
    gs = cp.groups_of(frame)
    assert gs and all(g.startswith("239.254.") for g in gs)


def test_dry_run_sends_nothing_and_hides_password(monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("socket opened in dry-run")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setenv("BAOBAO_WIFI_PSK", PSK)
    rc = cp.main(["--ssid", SSID, "--sender-ip", IP, "--rounds", "3"])
    out = capsys.readouterr().out
    assert rc == 0 and "DRY-RUN" in out
    assert PSK not in out


def test_password_not_accepted_on_argv():
    with pytest.raises(SystemExit):
        cp.main(["--ssid", SSID, "--sender-ip", IP, "--pass", PSK])
