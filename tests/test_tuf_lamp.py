"""An isolated I²C LampArray. Never open a real hidraw device in the test suite."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("light_tuf", ROOT / "profile/scripts/keyboard-light.py")
light = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(light)
tuf = light.tuf_lamp
# Lighting report IDs and usages from the ITE51368 on the FA608UHI.
PAGE = bytes.fromhex("05 59 09 01 a1 01 85 41 09 02 85 45 09 60 85 46 09 70 c0 c0")
TONE = bytes.fromhex("45 01 00 00 00 00 b1 8d 75 ff")


class LampFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.node = self.device()
        self.sent = []
        self.identity = (0x18, 0x0B05, 0x19B6)
        self.attributes = struct.pack("<BH5I", 0x41, 1, 310500, 144000, 9000, 1, 10000)
        self.info = SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(243, 7))
        calls = Mock(wraps=os, O_RDWR=os.O_RDWR, O_NONBLOCK=os.O_NONBLOCK, O_CLOEXEC=os.O_CLOEXEC, O_NOFOLLOW=os.O_NOFOLLOW)
        self.enterContext(patch.object(tuf, "os", calls))
        self.handles = calls.open
        self.handles.return_value = 98765
        self.closed = calls.close
        self.closed.return_value = None
        calls.fstat.return_value = self.info
        self.enterContext(patch.object(tuf.fcntl, "ioctl", self.ioctl))

    def device(self, bus="0018", model="ITE51368", page=PAGE, suffix="0005"):
        device = self.home / (bus+":0B05:19B6."+suffix)
        node = device / "hidraw/hidraw7"
        node.mkdir(parents=True)
        (device / "uevent").write_text("HID_NAME="+model+":00 0B05:19B6\n")
        (device / "report_descriptor").write_bytes(page)
        (node / "dev").write_text("243:7\n")
        return node

    def ioctl(self, fd, command, buf, mutable=False):
        self.assertEqual(fd, 98765)
        if command == 0x80084803:
            return struct.pack("<IHH", *self.identity)
        self.assertTrue(mutable)
        if command == 0xc0174807:
            self.assertEqual(buf, b"\x41"+bytes(22))
            buf[:] = self.attributes
            return len(buf)
        self.assertIn(command, (0xc0024806, 0xc00a4806))
        self.sent.append(bytes(buf))
        return len(buf)

    def test_only_internal_lighting_descriptor(self):
        self.device(bus="0003")
        self.device(model="Other", suffix="0001")
        self.device(page=PAGE.replace(b"\x05\x59", b"\x06\x59\xff"), suffix="0002")
        self.device(page=PAGE.replace(b"\x85\x45", b"\x85\x35"), suffix="0003")
        self.assertEqual(tuf.find_device(self.home), self.node)
        (self.node.parent.parent / "report_descriptor").unlink()
        self.assertIsNone(tuf.find_device(self.home))
        other = self.device(model="ITE5570", suffix="0006")
        self.assertEqual(tuf.find_device(self.home), other)
        self.handles.assert_not_called()

    def test_refuse_reassigned_or_non_keyboard_device(self):
        for identity, dev, count, kind in [
            (tuf.DEVICE, 8, 1, 1), ((3, 0x0B05, 0x19B6), 7, 1, 1), ((0x18, 0x3554, 0xF58E), 7, 1, 1),
            (tuf.DEVICE, 7, 2, 1), (tuf.DEVICE, 7, 1, 2), (tuf.DEVICE, 7, 0, 1)
        ]:
            with self.subTest(identity=identity, dev=dev, count=count, kind=kind):
                self.identity = identity
                self.info.st_rdev = os.makedev(243, dev)
                self.attributes = struct.pack("<BH5I", 0x41, count, 0, 0, 0, kind, 15000)
                with self.assertRaises(OSError):
                    tuf.TufLamp(self.node)
                self.assertEqual(self.sent, [])
                self.closed.assert_called_with(98765)

    def test_attribute_query_is_read_only(self):
        lamp = tuf.TufLamp(self.node)
        self.assertEqual(lamp.count, 1)
        self.assertEqual(self.handles.call_args.args[0], "/dev/hidraw7")
        lamp.close()
        self.assertEqual(self.sent, [])
        self.closed.assert_called_once_with(98765)

    def test_native_palette_cues_retry_and_release_no_sdk(self):
        fd, writer = os.pipe()
        try:
            with (patch.object(tuf, "find_device", return_value=self.node),
                  patch.object(light.Server, "connection", side_effect=AssertionError("unexpected SDK")),
                  patch.object(light, "capture", side_effect=AssertionError("unexpected screen capture")),
                  patch.object(light.time, "monotonic", return_value=10) as now,
                  contextlib.redirect_stdout(io.StringIO())):
                worker = light.Light()
                worker.configure(b'{"style":"palette","color":"#b18d75","brightness":100,"start":true}')
                worker.step(fd)
                self.assertEqual(worker.status["lamp"], "active")
                self.assertEqual(worker.status["color"], "#b18d75")
                self.assertFalse(worker.status["managed"])
                self.assertEqual(worker.next_step, float("inf"))
                self.assertEqual(self.sent, [b"\x46\x00", TONE])
                worker.step(fd)
                self.assertEqual(len(self.sent), 2)
                worker.configure(b"retry")
                worker.step(fd)
                self.assertEqual(self.sent, [b"\x46\x00", TONE]*2)
                worker.configure(b'{"event":"layout","color":"#00ff00"}')
                now.return_value = 10.22
                worker.step(fd)
                self.assertNotEqual(self.sent[-1], TONE)
                now.return_value = 11.5
                worker.step(fd)
                self.assertEqual(self.sent[-1], TONE)
                worker.configure(b'{"openrgb":true,"style":"palette","color":"#b18d75"}')
                self.assertEqual(self.sent[-1], b"\x46\x01")
                self.assertIsNone(worker.lamp)
                self.closed.assert_called_once_with(98765)
        finally:
            os.close(fd)
            os.close(writer)

    def test_missing_permission_can_be_retried(self):
        worker = light.Light()
        with (patch.object(tuf, "find_device", return_value=self.node),
              patch.object(worker.server, "connection", side_effect=light.Issue("server")) as sdk):
            worker.configure(b'{"style":"palette","color":"#b18d75"}')
            self.handles.side_effect = PermissionError()
            with self.assertRaisesRegex(light.Issue, "server"):
                worker.connect()
            self.assertEqual(worker.lamp_status, "access")
            self.handles.side_effect = None
            worker.configure(b"retry")
            worker.connect()
            self.assertEqual(worker.lamp_status, "active")
            worker.close()
            self.assertEqual(sdk.call_count, 1)
            worker.configure(b'{"style":"palette","color":"#b18d75","openrgb":true}')
            with self.assertRaisesRegex(light.Issue, "server"):
                worker.connect()
            self.assertEqual(worker.lamp_status, "disabled")
            self.assertEqual(sdk.call_count, 2)
            self.assertEqual(self.sent, [])


@unittest.skipUnless(shutil.which("bash") and os.getuid(), "installer runs as a regular user")
class RuleInstaller(unittest.TestCase):
    def test_only_the_detected_controller_is_triggered(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            # Keep sudo and all external commands isolated from the host.
            for name in ("dirname", "realpath"):
                (folder/name).symlink_to(shutil.which(name))
            for name, body in (
                    ("sudo", 'echo "$*" >> "$HOME/commands"'),
                    ("python3", 'echo "$*" >> "$HOME/commands"\n'
                                'if [ "$3" = path ]; then echo /dev/hidraw7; fi')):
                program = folder/name
                program.write_text("#!/bin/sh\n"+body+"\n")
                program.chmod(0o700)
            subprocess.run([shutil.which("bash"), str(ROOT/"install-access.sh")],
                           cwd=folder, env={"PATH":directory, "HOME":directory}, check=True, timeout=5)
            self.assertEqual((folder/"commands").read_text().splitlines(), [
                "-IB profile/scripts/tuf_lamp.py path",
                "install -Dm644 70-revelation-tuf.rules /etc/udev/rules.d/70-revelation-tuf.rules",
                "udevadm control --reload-rules",
                "udevadm trigger --action=change --settle /sys/class/hidraw/hidraw7",
                "-IB profile/scripts/tuf_lamp.py info"])
