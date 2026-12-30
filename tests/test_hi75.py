"""Exercise the USB mirror through fake HID features and the real worker loop."""
import contextlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import select
import stat
import struct
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("lighting_usb", ROOT / "profile/scripts/keyboard-light.py")
light = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(light)
usb = light.keyboard_devices.hi75
TONE = (177, 141, 117)
PACKET = bytes.fromhex("06 08 00 00 01 00 7a 01") + bytes(TONE) * 96 + bytes(224)
PALETTE = dict(style="palette", color="#b18d75", brightness=100, hi75=True)


class Device(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "devices"
        self.root.mkdir()

    def keyboard(self, index, bus="0003", interface="01", name="BY Tech Gaming Keyboard",
                 descriptor=bytes.fromhex("06 00 ff 09 01 a1 01 85 06 15 00 26 ff 00 75 08 96 07 02 b1 02 c0")):
        hid = self.root.parent / str(index) / "interface/hid"
        path = self.root / f"{bus}:258A:010C.{index:04X}"
        node = hid / "hidraw" / f"hidraw{index}"
        node.mkdir(parents=True)
        path.symlink_to(hid)
        (hid/"uevent").write_text(f"HID_ID=0003:0000258A:0000010C\nHID_NAME={name}\n")
        (hid/"report_descriptor").write_bytes(descriptor)
        (hid.parent/"bInterfaceNumber").write_text(interface)
        (hid.parent.parent/"bcdDevice").write_text("0500")
        (node/"dev").write_text(f"243:{index}\n")
        return path / "hidraw" / node.name

    def test_only_interface_01_with_expected_520_byte_feature(self):
        self.keyboard(1, bus="0018")
        self.keyboard(2, interface="00")
        self.keyboard(3, name="Another keyboard")
        self.keyboard(4, descriptor=usb.VENDOR + b"\xc0" + usb.FEATURE)
        self.keyboard(5, descriptor=usb.VENDOR + b"\x75\x08\x95\x05\xb1\x02\xc0")
        self.keyboard(6, descriptor=usb.VENDOR.replace(b"\x85\x06", b"\x85\x05") + usb.FEATURE)
        node = self.keyboard(7)
        self.assertEqual(list(usb.candidates(self.root)), [(node, "0500")])

    def test_open_is_write_only_and_revalidates_device(self):
        node = self.keyboard(7)
        api = Mock(O_WRONLY=os.O_WRONLY, O_NONBLOCK=os.O_NONBLOCK, O_NOFOLLOW=os.O_NOFOLLOW,
                   O_CLOEXEC=os.O_CLOEXEC, makedev=os.makedev)
        api.open.return_value = 90009
        char = SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(243, 7))
        api.fstat.return_value = char
        with patch.object(usb, "os", api), patch.object(usb.fcntl, "flock") as lock, \
                patch.object(usb.fcntl, "ioctl", return_value=struct.pack("<IHH", *usb.IDENTITY)) as ioctl:
            self.assertEqual(usb.open_device(node), 90009)
            path, flags = api.open.call_args.args
            self.assertEqual(path, "/dev/hidraw7")
            self.assertEqual(flags & os.O_ACCMODE, os.O_WRONLY)
            lock.assert_called_once_with(90009, usb.fcntl.LOCK_EX | usb.fcntl.LOCK_NB)
            ioctl.return_value = struct.pack("<IHH", 3, 0x3554, 0xf58e)
            with self.assertRaises(OSError):
                usb.open_device(node)
            char.st_rdev = os.makedev(243, 8)
            with self.assertRaises(OSError):
                usb.open_device(node)
            self.assertEqual(api.close.call_count, 2)
            api.read.assert_not_called()

    def test_native_and_padded_model_replies_and_direct_frame(self):
        def ioctl(fd, request, buf, mutable):
            self.assertEqual(fd, 99001)
            self.assertTrue(mutable)
            self.assertEqual(len(buf), 520)
            if request == 0xC2084806:
                self.assertEqual(buf, bytes.fromhex("06 82 01 00 01 00 06 00") + bytes(512))
                return 520
            self.assertEqual(request, 0xC2084807)
            buf[:14] = bytes.fromhex("06 82 01 00 01 00 06 00 00 00 00 00 00 9b")
            return length
        with patch.object(usb.fcntl, "ioctl", side_effect=ioctl), patch.object(usb.time, "sleep"):
            for length in (14, 520):
                self.assertEqual(usb.model(99001), 0x9B)
            for length in (0, 13, 15, 519):
                with self.assertRaises(OSError):
                    usb.model(99001)
        with patch.object(usb.fcntl, "ioctl", return_value=14):
            with self.assertRaises(OSError):
                usb.send(99001, PACKET)
        self.assertEqual(usb.frame(TONE), PACKET)
        self.assertEqual(len(PACKET), 520)


class Stream(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.entry = [(Path("hidraw7"), "0500")]
        # Even if discovery regresses, these fixtures cannot open real HID nodes.
        self.discover = self.enterContext(patch.object(usb, "candidates", return_value=self.entry))
        self.open = self.enterContext(patch.object(usb, "open_device",
                                                  side_effect=lambda node: os.open(os.devnull, os.O_WRONLY)))
        self.model = self.enterContext(patch.object(usb, "model", return_value=0x9B))
        self.send = self.enterContext(patch.object(usb, "send", side_effect=lambda fd, data: self.sent.append(data)))
        self.lamp = Mock()
        self.lamp.name = "ASUS TUF"
        self.enterContext(patch.object(light.tuf_lamp, "find_device", return_value=True))
        self.enterContext(patch.object(light.tuf_lamp, "TufLamp", return_value=self.lamp))
        self.enterContext(patch.object(light.keyboard_devices, "lamp_candidates", return_value=[]))
        self.enterContext(patch.object(light.keyboard_devices, "led_candidates", return_value=[]))
        self.enterContext(patch.object(light.keyboard_devices, "other_keyboard", return_value=False))
        self.server = self.enterContext(patch.object(light.Server, "connection", side_effect=light.Issue("server")))
        self.capture = self.enterContext(patch.object(light, "capture", return_value=TONE))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def wait_for(self, ok):
        end = time.monotonic() + 2
        while not ok() and time.monotonic() < end:
            time.sleep(.005)
        self.assertTrue(ok())

    def test_no_writes_to_unknown_ambiguous_or_denied_keyboard(self):
        for devices, state in (([], "missing"), (self.entry*2, "ambiguous"),
                               ([(Path("hidraw7"), "1100")], "unsupported"), (self.entry, "unsupported"),
                               (self.entry, "access"), (self.entry, "busy")):
            with self.subTest(state=state):
                self.discover.return_value = devices
                self.model.return_value = 0xCD
                if state == "access":
                    self.open.side_effect = PermissionError()
                elif state == "busy":
                    self.open.side_effect = BlockingIOError()
                worker = usb.Mirror(TONE)
                try:
                    self.assertTrue(select.select([worker.reader], [], [], 1)[0])
                    self.assertEqual(worker.state, state)
                    self.send.assert_not_called()
                finally:
                    worker.close()
                self.assertFalse(worker.thread.is_alive())

    def test_toggle_and_cues_without_an_extra_capture(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        service = light.Light()
        self.addCleanup(service.close)
        base = dict(output="DP-1", brightness=100)
        for enabled in (None, "true", 1, False):
            service.configure(json.dumps(dict(base, hi75=enabled)).encode())
            service.step(reader)
            self.assertNotIn("hi75", service.status)
            self.discover.assert_not_called()
        self.capture.reset_mock()
        service.next_sample = math.inf
        service.configure(json.dumps(dict(base, hi75=True)).encode())
        service.step(reader)
        self.wait_for(lambda: len(self.sent) >= 3)
        self.assertEqual(set(self.sent), {PACKET})
        worker = service.native.mirrors[0]
        self.server.assert_called_once_with(False)
        self.assertIsNotNone(worker)
        service.configure(b'{"event":"layout","color":"#00ff00"}')
        service.cue = ("layout", (0, 255, 0), time.monotonic()-.3)
        service.step(reader)
        cue = self.lamp.update.call_args.args[0]
        self.assertNotEqual(cue, TONE)
        self.wait_for(lambda: usb.frame(cue) in self.sent)
        service.cue = None
        service.step(reader)
        self.wait_for(lambda: self.sent[-1] == PACKET)
        service.configure(json.dumps(base).encode())
        service.step(reader)
        self.assertNotIn("hi75", service.status)
        self.assertFalse(service.native.mirrors)
        self.assertFalse(worker.thread.is_alive())
        self.assertEqual(self.lamp.update.call_args.args[0], TONE)
        self.capture.assert_not_called()

    @contextlib.contextmanager
    def worker_loop(self):
        service = light.Light()
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        errors = []
        def run():
            try:
                service.run(reader)
            except Exception as exc:
                errors.append(exc)
            finally:
                service.close()
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            yield service, writer
        finally:
            os.write(writer, b"stop\n")
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors, errors)
        self.assertFalse(service.native.mirrors)

    def test_two_standalone_keyboards_without_asus_or_openrgb(self):
        light.tuf_lamp.find_device.return_value = None
        self.discover.return_value = self.entry + [(Path("hidraw9"), "0500")]
        with self.worker_loop() as (service, writer):
            os.write(writer, b'{"allKeyboards":true,"start":true,"output":"DP-1","brightness":100}\n')
            def both():
                rows = (service.status or {}).get("keyboards", [])
                return len(rows) == 2 and all(d["state"] == "active" for d in rows)
            self.wait_for(both)
            self.assertEqual(self.open.call_count, 2)
            self.assertEqual(self.model.call_count, 2)
            self.assertEqual(set(self.sent), {PACKET})
            self.server.assert_called_once_with(False)
            self.capture.assert_called_once()
            self.lamp.update.assert_not_called()

    def test_wallpaper_error_stops_usb_until_new_source_without_screen_capture(self):
        with self.worker_loop() as (service, writer):
            os.write(writer, json.dumps(PALETTE).encode()+b"\n")
            self.wait_for(lambda: (service.status or {}).get("hi75") == "active")
            os.write(writer, b'{"allKeyboards":true,"style":"wallpaper","wallpaper":{}}\n')
            self.wait_for(lambda: (service.status or {}).get("state") == "wallpaper")
            self.assertFalse(service.native.mirrors)
            self.assertEqual(service.next_scan, math.inf)
            self.lamp.close.assert_not_called()
            os.write(writer, json.dumps(PALETTE).encode()+b"\n")
            self.wait_for(lambda: (service.status or {}).get("hi75") == "active")
            self.assertEqual(self.model.call_count, 2)
            self.capture.assert_not_called()

    def test_worker_loop_reports_usb_loss_without_waking_idle_asus(self):
        with self.worker_loop() as (service, writer):
            def status():
                return (service.status or {}).get("hi75")
            os.write(writer, json.dumps(PALETTE).encode()+b"\n")
            self.wait_for(lambda: status() == "active" and len(self.sent) >= 3)
            self.assertEqual(service.status["lamp"], "active")
            self.assertEqual(service.next_step, math.inf)
            self.assertEqual(service.status["color"], "#b18d75")
            self.send.side_effect = FileNotFoundError()
            self.wait_for(lambda: status() == "missing")
            self.assertEqual(service.status["state"], "sync")
            self.lamp.update.assert_called_once_with(TONE)
            self.send.side_effect = lambda fd, data: self.sent.append(data)
            os.write(writer, b"retry\n")
            self.wait_for(lambda: status() == "active" and self.model.call_count >= 2)
            self.capture.assert_not_called()

        self.lamp.close.assert_called_once()
