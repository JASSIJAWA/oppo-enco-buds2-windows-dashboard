"""Unit tests for OPOv1 frame encoding, decoding, and battery/state parsing."""

import tempfile
import unittest
import unittest.mock
from pathlib import Path

from opov1_client import (
    EncoMonitor,
    build_opov1_frame,
    decode_battery_byte,
    decode_component_state,
    extract_opov1_frames,
    find_target_device,
    parse_firmware_versions,
)


class Opov1Tests(unittest.TestCase):
    def test_build_and_extract_short_frame(self):
        pkt = build_opov1_frame(0x0106, seq=0x0F)
        self.assertEqual(pkt.hex(" "), "aa 07 00 00 06 01 0f 00 00")
        buf = bytearray(pkt)
        frames = extract_opov1_frames(buf)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["cmd"], 0x0106)
        self.assertEqual(frames[0]["seq"], 0x0F)
        self.assertEqual(len(buf), 0)

    def test_extract_varint_long_frame_and_concatenated_frames(self):
        long_payload = b"x" * 173
        long_frame = build_opov1_frame(0x0204, seq=0x25, payload=long_payload)
        self.assertEqual(len(long_frame), 183)
        self.assertEqual(long_frame[1:3], b"\xb4\x01")

        short_frame = bytes.fromhex("aa 0d 00 00 06 81 01 06 00 00 02 01 64 02 5a")
        buf = bytearray(b"\x00\xff" + long_frame + short_frame[:5])
        frames_part1 = extract_opov1_frames(buf)
        self.assertEqual(len(frames_part1), 1)
        self.assertEqual(frames_part1[0]["cmd"], 0x0204)
        self.assertEqual(len(frames_part1[0]["payload"]), 173)

        buf.extend(short_frame[5:])
        frames_part2 = extract_opov1_frames(buf)
        self.assertEqual(len(frames_part2), 1)
        self.assertEqual(frames_part2[0]["cmd"], 0x8106)

    def test_decode_battery_byte(self):
        self.assertEqual(decode_battery_byte(0x64), (100, False))
        self.assertEqual(decode_battery_byte(0x5A), (90, False))
        self.assertEqual(decode_battery_byte(0x80 | 45), (45, True))
        self.assertEqual(decode_battery_byte(0xFF), (None, True))
        self.assertEqual(decode_battery_byte(0x7F), (None, False))

    def test_decode_component_state(self):
        # 0x00 = bud docked in case; 0x03 = bud active out of case; 0x04 = offline
        self.assertEqual(decode_component_state("left", 0x00)["label"], "In Case")
        self.assertTrue(decode_component_state("left", 0x00)["in_case"])
        self.assertEqual(decode_component_state("right", 0x03)["label"], "Active")
        self.assertFalse(decode_component_state("right", 0x03)["in_case"])
        self.assertTrue(decode_component_state("left", 0x80)["state_charging"])
        self.assertEqual(decode_component_state("case", 0x04, case_live=True)["label"], "Lid Open")
        self.assertEqual(decode_component_state("case", 0x00, case_live=True)["label"], "Lid Closed")
        self.assertEqual(decode_component_state("case", 0x04, case_live=False)["label"], "Buds Out · Cached")

    def test_parse_firmware_versions(self):
        raw = bytes.fromhex(
            "00 09 31 2c 31 2c 31 31 31 2c 31 2c 32 2c 31 31 35 2c "
            "31 2c 33 2c 31 31 35 2c 32 2c 31 2c 31 31 31 2c 32 2c "
            "32 2c 31 31 35 2c 32 2c 33 2c 31 31 35 2c 33 2c 31 2c "
            "31 31 31 2c 33 2c 32 2c 31 37 37 2c 33 2c 33 2c 31 37 37"
        )
        fw = parse_firmware_versions(raw)
        self.assertEqual(
            fw,
            {"left": "111.115.115", "right": "111.115.115", "case": "111.177.177"},
        )

    def test_push_0204_docking_and_case_live_preserved_with_state_4(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            mon = EncoMonitor(cache_path=cache_path)

            # 1) Unsolicited 0x0204 push when buds are docked in open case:
            #    battery push: L=100%, R=90% charging (0x80|90=0xDA), Case=85% (0x55)
            push_batt = bytes.fromhex("aa 0f 00 00 04 02 10 08 00 01 03 01 64 02 da 03 55")
            f1 = extract_opov1_frames(bytearray(push_batt))[0]
            changed, persist, need_poll = mon._handle_frame(f1)
            self.assertTrue(changed)
            self.assertTrue(persist)
            self.assertFalse(need_poll)

            # 2) State push / poll says L=0x00 (In Case), R=0x00 (In Case), Case=0x04 (Lid Open)
            push_state = bytes.fromhex("aa 0f 00 00 04 02 11 08 00 02 03 01 00 02 00 03 04")
            f2 = extract_opov1_frames(bytearray(push_state))[0]
            changed2, _persist2, need_poll2 = mon._handle_frame(f2)
            self.assertTrue(changed2)
            self.assertTrue(need_poll2)

            snap = mon.get_snapshot()
            self.assertEqual(snap["left"]["level"], 100)
            self.assertEqual(snap["left"]["state_label"], "In Case")
            self.assertTrue(snap["left"]["in_case"])
            self.assertEqual(snap["right"]["level"], 90)
            self.assertTrue(snap["right"]["charging"])
            self.assertEqual(snap["right"]["state_label"], "In Case · Charging")
            # Case MUST stay live=True and Lid Open even though state_code=4!
            self.assertEqual(snap["case"]["level"], 85)
            self.assertTrue(snap["case"]["live"])
            self.assertEqual(snap["case"]["state_label"], "Lid Open")

            # 3) Later poll when buds are removed omits id=3 -> case becomes cached=85%
            poll_out = bytes.fromhex("aa 0d 00 00 06 81 02 06 00 00 02 01 63 02 59")
            f3 = extract_opov1_frames(bytearray(poll_out))[0]
            mon._handle_frame(f3)
            snap2 = mon.get_snapshot()
            self.assertEqual(snap2["case"]["level"], 85)
            self.assertFalse(snap2["case"]["live"])
            self.assertEqual(snap2["case"]["state_label"], "Buds Out · Cached")

    def test_eq_read_set_and_ignore_diagnostic_pushes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            mon = EncoMonitor(cache_path=cache_path)

            # 0x810F response with preset=1 (Bass Boost)
            eq_pkt = bytes.fromhex("aa 09 00 00 0f 81 02 02 00 00 01")
            f_eq = extract_opov1_frames(bytearray(eq_pkt))[0]
            changed, persist, need_poll = mon._handle_frame(f_eq)
            self.assertTrue(changed)
            self.assertTrue(persist)
            self.assertFalse(need_poll)
            mon._save_cache()

            snap = mon.get_snapshot()
            self.assertEqual(snap["eq_preset"], 1)
            self.assertEqual(snap["eq_label"], "Bass Boost")

            # Diagnostic 0x0204 push subtypes 0xF2 / 0xF4 should be ignored silently
            diag_pkt = build_opov1_frame(0x0204, seq=3, payload=b"\xf2hello")
            f_diag = extract_opov1_frames(bytearray(diag_pkt))[0]
            self.assertEqual(mon._handle_frame(f_diag), (False, False, False))

            # Reloading from cache preserves eq_preset and eq_label
            mon2 = EncoMonitor(cache_path=cache_path)
            snap2 = mon2.get_snapshot()
            self.assertEqual(snap2["eq_preset"], 1)
            self.assertEqual(snap2["eq_label"], "Bass Boost")

    def test_game_mode_read_set_and_push(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            mon = EncoMonitor(cache_path=cache_path)

            # 0x810D response with status=0, count=1, featureId=6 (Game Mode), val=1
            gm_pkt = build_opov1_frame(0x810D, seq=1, payload=bytes([0, 1, 6, 1]))
            f_gm = extract_opov1_frames(bytearray(gm_pkt))[0]
            changed, persist, need_poll = mon._handle_frame(f_gm)
            self.assertTrue(changed)
            self.assertTrue(persist)
            self.assertFalse(need_poll)
            self.assertIs(mon.get_snapshot()["game_mode"], True)

            # 0x0204 push subtype 0x05 with val=0 turns Game Mode OFF
            push_off = build_opov1_frame(0x0204, seq=2, payload=bytes([0x05, 0x00]))
            f_push = extract_opov1_frames(bytearray(push_off))[0]
            changed2, persist2, need_poll2 = mon._handle_frame(f_push)
            self.assertTrue(changed2)
            self.assertTrue(persist2)
            self.assertFalse(need_poll2)
            mon._save_cache()

            snap = mon.get_snapshot()
            self.assertIs(snap["game_mode"], False)

            # Reloading from cache preserves game_mode=False
            mon2 = EncoMonitor(cache_path=cache_path)
            snap2 = mon2.get_snapshot()
            self.assertIs(snap2["game_mode"], False)

    def test_connect_bluetooth_handling_and_connecting_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            mon = EncoMonitor(cache_path=cache_path)
            mon._snapshot.address = "AA:BB:CC:DD:EE:01"
            mon._snapshot.device_name = "OPPO Enco Buds2"
            self.assertIs(mon.get_snapshot()["connecting"], False)

            with unittest.mock.patch("opov1_client.find_target_device", return_value={"name": "OPPO Enco Buds2", "address": "AA:BB:CC:DD:EE:01", "connected": True, "remembered": True, "channel": 15}), \
                 unittest.mock.patch("opov1_client.is_bluetooth_device_connected", return_value=True), \
                 unittest.mock.patch("opov1_client.connect_paired_bluetooth_audio", return_value=(2, 2)) as mock_conn:
                mon._snapshot.rfcomm_connected = True
                snap = mon.connect_bluetooth()
                self.assertIs(snap["connecting"], False)
                self.assertIs(snap["bluetooth_connected"], True)
                self.assertIsNone(snap["error"])
                mock_conn.assert_not_called()

            # When disconnected and earbuds ignore page, verify clean message and connecting reset
            with unittest.mock.patch("opov1_client.find_target_device", return_value={"name": "OPPO Enco Buds2", "address": "AA:BB:CC:DD:EE:01", "connected": False, "remembered": True, "channel": None}), \
                 unittest.mock.patch("opov1_client.is_bluetooth_device_connected", return_value=False), \
                 unittest.mock.patch("opov1_client.connect_paired_bluetooth_audio", return_value=(2, 2)), \
                 unittest.mock.patch("opov1_client.socket.socket") as mock_sock, \
                 unittest.mock.patch("opov1_client.time.sleep", return_value=None):
                mock_sock.return_value.connect.side_effect = OSError("timed out")
                snap2 = mon.connect_bluetooth()
                self.assertIs(snap2["connecting"], False)
                self.assertIn("locked to another device", snap2["error"])

    def test_find_target_device_prefers_oppo_and_cached_address(self):
        fake_devs = [
            {"name": "Other Buds", "address": "AA:BB:CC:DD:EE:02", "connected": False, "remembered": True},
            {"name": "OPPO Enco Buds2", "address": "AA:BB:CC:DD:EE:01", "connected": False, "remembered": True},
        ]
        with unittest.mock.patch("opov1_client.list_paired_bluetooth_devices", return_value=fake_devs):
            picked = find_target_device()
            self.assertIsNotNone(picked)
            self.assertEqual(picked["address"], "AA:BB:CC:DD:EE:01")

        # Also recognizes other HeyMelody / OPOv1 brands (OnePlus / realme / DIZO)
        other_devs = [
            {"name": "realme Buds Air 5 Pro", "address": "AA:BB:CC:DD:EE:03", "connected": False, "remembered": True},
        ]
        with unittest.mock.patch("opov1_client.list_paired_bluetooth_devices", return_value=other_devs):
            picked2 = find_target_device()
            self.assertIsNotNone(picked2)
            self.assertEqual(picked2["address"], "AA:BB:CC:DD:EE:03")


if __name__ == "__main__":
    unittest.main(verbosity=2)
