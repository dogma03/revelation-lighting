"""Standard HID keyboard lighting and Linux LED fixtures. No live device access."""
from pathlib import Path
import os
import runpy
import stat
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
devices = runpy.run_path(str(ROOT / "profile/scripts/keyboard-light.py"))["keyboard_devices"]
hid = devices.tuf_lamp

# A composite device with completely different report IDs from ASUS and a
# vendor-defined interface adjacent to the standard lighting collection.
LAYOUT = bytes.fromhex("""
 06 59 ff 09 01 a1 01 85 14 09 70 75 08 95 01 b1 02 c0
 05 59 09 01 a1 01
 85 12 09 02 a1 02 09 03 75 10 95 01 b1 03
 09 04 09 05 09 06 09 07 09 08 75 20 95 05 b1 03 c0
 85 19 09 60 a1 02 09 55 75 08 95 01 b1 02
 09 61 09 62 75 10 95 02 b1 02
 09 51 09 52 09 53 09 54 75 08 95 04 b1 02 c0
 85 1e 09 70 a1 02 09 71 95 01 b1 02 c0 c0
""")


class LightingDevices(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(patch.object(devices.hi75, "candidates", return_value=[]))
        self.enterContext(patch.object(devices, "lamp_candidates", return_value=[]))
        self.enterContext(patch.object(devices, "led_candidates", return_value=[]))
        self.enterContext(patch.object(devices, "other_keyboard", return_value=False))
        self.native = devices.Native()
        self.addCleanup(self.native.close)

    def test_descriptor_requires_full_standard_usage_page_and_unique_feature_fields(self):
        self.assertEqual(devices.lamp_reports(LAYOUT), (0x12,0x19,0x1e))
        for data in (LAYOUT[:-1], LAYOUT+b"\x75", b"\xc0"+LAYOUT, LAYOUT*2,
                     LAYOUT.replace(b"\x05\x59", b"\x06\x59\xff"),
                     LAYOUT.replace(b"\x85\x1e", b"\x85\x14"),
                     LAYOUT.replace(b"\x85\x1e", b"\x85\x19"),
                     LAYOUT.replace(b"\x09\x71", b"\x09\x52"),
                     LAYOUT.replace(b"\x95\x04", b"\x95\xff"),
                     LAYOUT.replace(b"\x75\x20", b"\x75\x08")):
            self.assertIsNone(devices.lamp_reports(data))

    def test_usb_bluetooth_and_i2c_discovery_skips_unrelated_nodes(self):
        for i, name in enumerate(("0003:1234:123B.0001","0005:0123:000B.0002","0018:AAAA:BEEF.0003",
                                 "0003:0B05:19B6.0004","0006:0023:0002.0005","0003:1111:1111.0006")):
            item = self.root/name
            (item/"hidraw"/f"hidraw{i}").mkdir(parents=True)
            (item/"uevent").write_text(f"HID_NAME=Test {i}\nHID_UNIQ=not-for-display\n")
            (item/"report_descriptor").write_bytes(LAYOUT if i != 5 else b"\x05\x01")
        result = list(self.discover(self.root))
        self.assertEqual([(row[1][0],row[3]) for row in result], [(3,"Test 0"),(5,"Test 1"),(24,"Test 2")])

    def test_usb_siblings_and_other_keyboard_hint_use_capabilities_only(self):
        bus = self.root / "bus"
        bus.mkdir()
        def interface(port, index, nr, name):
            hid = self.root / port / f"{port}:1.{index}" / f"0003:1234:AAAA.{nr:04X}"
            (hid / "hidraw" / f"hidraw{nr}").mkdir(parents=True)
            (hid / "uevent").write_text(f"HID_NAME={name}\n")
            (bus / hid.name).symlink_to(hid, target_is_directory=True)
            if not index:
                caps = hid / "input/input0/capabilities"
                caps.mkdir(parents=True)
                keys = sum(1 << n for n in (28,30,44,57))
                (caps / "key").write_text(f"0 0 {keys:x}\n")
            return bus / hid.name
        interface("1-3", 0, 6, "Keyboard")
        led = interface("1-3", 1, 7, "Keyboard")
        interface("1-4", 0, 8, "Gaming Mouse")
        claimed = {devices.physical(led)}
        self.assertEqual(set(devices.sibling_nodes(led)), {"hidraw6", "hidraw7"})
        self.assertFalse(self.other(claimed, bus))
        second = interface("1-5", 0, 9, "Keyboard")
        self.assertTrue(self.other(claimed, bus))
        self.assertFalse(self.other(claimed | {devices.physical(second)}, bus))

    def configure_lamp(self):
        node = self.root/"hidraw18"
        node.mkdir()
        (node/"dev").write_text("243:18\n")
        desc = (node, (3,0xabcd,0x1234), (0x12,0x19,0x1e), "External RGB")
        devices.lamp_candidates.return_value = [desc]
        api = Mock(O_WRONLY=os.O_WRONLY, O_CLOEXEC=os.O_CLOEXEC, O_NONBLOCK=os.O_NONBLOCK,
                   O_NOFOLLOW=os.O_NOFOLLOW, makedev=os.makedev)
        self.enterContext(patch.object(hid,"os",api))
        api.open.return_value = 90210
        api.fstat.return_value = SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(243,18))
        self.enterContext(patch.object(hid.fcntl,"flock"))
        self.enterContext(patch.object(hid.fcntl,"ioctl",self.ioctl))
        self.kind, self.count = 1, 105
        self.sent = []
        self.identity = desc[1]
        return api

    def ioctl(self, fd, cmd, buf, mutable=False):
        self.assertEqual(fd, 90210)
        if cmd == 0x80084803:
            return struct.pack("<IHH",*self.identity)
        self.assertTrue(mutable)
        if cmd == 0xc0174807:
            self.assertEqual(buf[0],0x12)
            buf[:] = struct.pack("<BH5I",0x12,self.count,310000,140000,10000,self.kind,150000)
        else:
            self.assertIn(cmd,(0xc0024806,0xc00a4806))
            self.sent.append(bytes(buf))
        return len(buf)

    def test_standard_keyboard_full_range_timing_dedup_and_release(self):
        api = self.configure_lamp()
        self.native.scan()
        self.assertEqual(self.sent,[])
        self.assertEqual(self.native.owned, {"hidraw18"})
        self.assertEqual(api.open.call_args.args[1] & os.O_ACCMODE, os.O_WRONLY)
        with patch.object(devices.time,"monotonic",return_value=10) as clock:
            self.native.update((18,33,128))
            self.assertEqual(self.sent, [b"\x1e\0",bytes.fromhex("19 01 00 00 68 00 12 21 80 ff")])
            self.native.update((18,33,128))
            self.assertEqual(self.native.update((255,0,0)), 10.15)
            self.assertEqual(len(self.sent),2)
            clock.return_value=10.16
            self.native.update((255,0,0))
            self.assertEqual(self.sent[-1], bytes.fromhex("19 01 00 00 68 00 ff 00 00 ff"))
        devices.lamp_candidates.return_value = []
        self.native.scan()
        self.assertFalse(self.native.ready)
        self.assertEqual(self.sent[-1], b"\x1e\x01")
        api.close.assert_called_once_with(90210)

    def test_nonkeyboard_empty_and_reassigned_nodes_receive_no_lighting_writes(self):
        self.configure_lamp()
        for self.kind,self.count,self.identity in ((2,110,(3,0xabcd,0x1234)), (1,0,(3,0xabcd,0x1234)),
                                                   (1,80,(3,0x0000,0x0011))):
            self.native.scan()
            self.native.update((255,1,1))
            self.assertFalse(self.native.ready)
            self.assertEqual(self.sent,[])

    def test_linux_rgb_only_reorders_channels_scales_and_restores_brightness_untouched(self):
        for name in ("brand:rgb:kbd_backlight","mouse:rgb:logo","input1::capslock","other:rgb:status"):
            led = self.root/name
            led.mkdir()
            for attr,value in [("multi_index","blue red green"),("max_brightness","100"),
                               ("multi_intensity","1 2 3"),("brightness","48")]:
                (led/attr).write_text(value+"\n")
        selected = list(self.leds(self.root))
        self.assertEqual([device.name for device in selected], ["brand:rgb:kbd_backlight"])
        devices.led_candidates.return_value = selected
        self.native.scan()
        control = selected[0]/"multi_intensity"
        # On real sysfs the entire attribute is replaced at offset zero.
        def replace(fd,data,offset):
            self.assertEqual(offset,0)
            control.write_bytes(data)
            return len(data)
        with patch.object(os,"pwrite",side_effect=replace) as write:
            self.native.update((255,128,51))
            self.native.update((255,128,51))
            self.assertEqual(control.read_text(),"20 100 50\n")
            self.assertEqual(write.call_count,1)
            self.native.close()
            self.assertEqual(control.read_text(),"1 2 3\n")
            self.native.scan()
            self.native.update((10,20,30))
            control.write_text("0 0 70\n")
            self.native.close()
            self.assertEqual(control.read_text(),"0 0 70\n")
        self.assertEqual((selected[0]/"brightness").read_text(),"48\n")

    discover = staticmethod(devices.lamp_candidates)
    leds = staticmethod(devices.led_candidates)
    other = staticmethod(devices.other_keyboard)
