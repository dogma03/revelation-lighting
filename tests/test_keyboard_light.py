"""A private SDK peer, synthetic PPM frames and offscreen QML. No real devices or displays."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import select
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("keyboard_light", ROOT / "profile/scripts/keyboard-light.py")
light = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(light)
CONFIG = b'{"output":"eDP-1","width":1920,"brightness":80,"tempo":"fast","style":"dominant"}'


class Sampling(unittest.TestCase):
    def test_wallpaper_hue_transparency_and_ascii_ink(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"обои #1 %.png"
            picture = Image.new("RGBA",(480,240),(255,0,0,0))
            picture.paste((70,36,120,255),(0,0,400,240))
            picture.save(path)
            self.assertEqual(light.wallpaper_colors(str(path),"initial",False),
                             ((70,36,120),(100,51,171)))
            picture = Image.new("RGB",(480,240))
            for x in range(2,480,20):
                picture.paste((12,165,180),(x,0,x+1,240))
            picture.save(path)
            self.assertEqual(light.wallpaper_colors(str(path),"sparse",True)[0], (12,165,180))
            Image.new("RGB",(8,8)).save(path)
            self.assertEqual(light.wallpaper_colors(str(path),"black",True)[0], (0,0,0))
            path.write_bytes(b"broken png")
            with self.assertRaisesRegex(light.Issue,"wallpaper"):
                light.wallpaper_colors(str(path),"broken",False)
            path.unlink()
            with self.assertRaisesRegex(light.Issue,"wallpaper"):
                light.wallpaper_colors(str(path),"missing",False)

    def test_calibration_white_floor_saturation_and_channel_balance(self):
        def tuned(rgb, power=100, **opts):
            config = light.settings(dict(output="DP-1", brightness=power, calibration=opts))
            return light.calibrate(rgb, config)
        self.assertEqual(tuned((200,100,150)), (200,100,150))
        self.assertEqual(tuned((200,100,150), saturation=0), (200,200,200))
        self.assertEqual(tuned((200,100,150), saturation=200), (200,0,100))
        self.assertEqual(tuned((128,100,150), red=150, green=0, blue=50),(192,0,75))
        self.assertEqual(tuned((8,4,2), minimum=40),(102,51,26))
        self.assertEqual(tuned((0,0,0), minimum=20),(51,51,51))
        self.assertEqual(tuned((0,0,0), 20, minimum=90, red=0),(0,51,51))
        self.assertEqual(tuned((80,40,20), 40, red=150), (102,34,17))
        self.assertEqual(tuned((33,44,55),red=True,green=-1,blue=151,minimum=300,saturation="1"),(33,44,55))
        for value in (None, "#fee", "#12345678", "blue", "#0000xx"):
            with self.assertRaises(ValueError):
                light.settings(dict(style="palette", color=value))

    def test_two_notice_peaks_and_one_layout_cue(self):
        base, ink = (45,13,100), (120,200,235)
        for i, elapsed in enumerate((0, .34, .68, 1.02)):
            self.assertEqual(light.overlay(base, ink,"notice",elapsed), ink if i%2 else base)
        self.assertIsNone(light.overlay(base,ink,"notice",1.36))
        self.assertNotEqual(light.overlay(base,base,"notice",.34),base)
        self.assertEqual(light.overlay(base,ink,"layout",.3),ink)
        self.assertIsNone(light.overlay(base,ink,"layout",1))

    def test_ppm_first_pixel_can_contain_spaces_and_newlines(self):
        data = bytes((10, 13, 32, 255, 0, 1))
        for header in (b"P6\n2 1\n255\n", b"P6\r\n2 1\r\n255\r\n"):
            self.assertEqual(light.pixels(header + data), data)
        for bad in (b"", b"P3\n1 1\n255\nxyz", b"P6\n2 1\n255\nxx", b"P6\n1 1\n255\nxxxx",
                    b"P6\n0 0\n255\n", b"P6\n1 1\n15\nxyz", b"P6\n400 400\n255\n" + data * 80000):
            with self.assertRaisesRegex(light.Issue, "capture"):
                light.pixels(bad)

    def test_dominant_hue_not_diluted_by_text_or_triggered_by_one_icon(self):
        red = b"\xf0\x10\x10"
        for style in ("average", "dominant"):
            self.assertEqual(light.screen_color(red * 3, style, 100), (240, 16, 16))
            self.assertEqual(light.screen_color(b"\0" * 9, style, 80), (0, 0, 0))
            self.assertEqual(light.screen_color(b"\xff" * 9, style, 80), (204, 204, 204))
        mixed = red * 40 + b"\xe0\xe0\xe0" * 60
        self.assertEqual(light.screen_color(mixed, "dominant", 100), (240, 16, 16))
        self.assertGreater(light.screen_color(mixed, "average", 100)[1], 160)
        self.assertLess(max(light.screen_color(red + b"\0\0\0" * 999, "dominant", 100)), 15)
        blue = b"\x10\x10\xf0"
        before = light.screen_color(red * 500 + blue * 501, "dominant", 100)
        after = light.screen_color(red * 501 + blue * 500, "dominant", 100)
        self.assertLessEqual(max(abs(a-b) for a,b in zip(before, after)), 2)
        self.assertEqual(light.screen_color(b"\x00\xff\x00" * 50, "dominant", 60), (0, 153, 0))
        self.assertEqual(light.screen_color(b"\x00\x00\xff" * 50, "dominant", 60), (0, 0, 153))

    def test_smooth_transition_without_overshoot(self):
        start, target = (0, 244, 0), (255, 0, 1)
        slow = light.smooth(start, target, 0.1, light.TEMPO["soft"][1])
        fast = light.smooth(start, target, 0.1, light.TEMPO["fast"][1])
        self.assertTrue(0 < slow[0] < fast[0] < 255 and 244 > slow[1] > fast[1] > 0)
        for _ in range(80):
            slow = light.smooth(slow, target, 0.1, light.TEMPO["soft"][1])
        self.assertEqual(slow, target)

    def test_prefer_lighter_shades_and_keep_brightness_as_a_cap(self):
        purple = bytes.fromhex("462478")
        for style in ("dominant", "average"):
            self.assertEqual(light.screen_color(purple, style, 100, False), (70, 36, 120))
            self.assertEqual(light.screen_color(purple, style, 100), (100, 51, 171))
            self.assertEqual(light.screen_color(purple, style, 80), (80, 41, 136))
            for level in (10, 55, 100):
                ramp = [light.screen_color(bytes([v]*3), style, level) for v in range(256)]
                self.assertEqual(ramp, sorted(ramp))
                self.assertTrue(all(r == g == b <= round(255*level/100) for r,g,b in ramp))
                for v in range(256):
                    self.assertGreaterEqual(ramp[v][0], round(v*level/100))
                    if v <= 12 or v >= 240:
                        self.assertEqual(ramp[v][0], round(v*level/100))

    def test_lighter_samples_within_dominant_hue_do_not_switch_to_a_bright_icon(self):
        dark = bytes((12, 24, 72))
        bright = bytes((36, 72, 216))
        scene = dark * 900 + bright * 100 + b"\xff\x00\x00"
        old = light.screen_color(scene, "dominant", 100, False)
        new = light.screen_color(scene, "dominant", 100)
        self.assertEqual(old, (18, 36, 108))
        # A brighter blue sample contributes more than a flat gain on the old average.
        self.assertGreater(new[2], light.screen_color(bytes(old), "dominant", 100)[2])
        self.assertAlmostEqual(new[0] / new[2], 1 / 6, delta=0.005)
        self.assertAlmostEqual(new[1] / new[2], 1 / 3, delta=0.005)

    def test_grim_uses_only_one_output_and_an_in_memory_pipe(self):
        config = light.settings(json.loads(CONFIG))
        sample = subprocess.CompletedProcess([], 0, b"P6\n1 1\n255\n\x0a\x14\x1e")
        with patch.object(subprocess, "run", return_value=sample) as run:
            self.assertEqual(light.capture(config), (12, 24, 36))
            self.assertEqual(light.capture(light.settings(dict(config, brighten=False))), (8, 16, 24))
            command, = run.call_args.args
            self.assertEqual(command, ["grim", "-o", "eDP-1", "-s", "0.025000", "-t", "ppm", "-"])
            self.assertEqual(run.call_args.kwargs["stdout"], subprocess.PIPE)
            self.assertGreater(run.call_args.kwargs["timeout"], 0)
        for error, reason in ((FileNotFoundError(), "grim"), (subprocess.TimeoutExpired("grim", 2), "capture")):
            with patch.object(subprocess, "run", side_effect=error), self.assertRaisesRegex(light.Issue, reason):
                light.capture(config)
        for output in ("", "-x", "DP-1\n", "eDP-1;touch", None):
            with self.assertRaises(ValueError):
                light.settings({"output": output})
        clean = light.settings({"output":"DP-2", "width":0, "brightness":True, "start":"yes", "tempo":[]})
        self.assertEqual((clean["width"], clean["brightness"], clean["tempo"], clean["start"]),
                         (1920, 80, "normal", False))


def word(n):
    return struct.pack("<I", n)


def string(label):
    data = label.encode() + b"\0"
    return struct.pack("<H", len(data)) + data


def mode(label, value, colors=b""):
    fields = struct.pack("<12I", value, 1 << 5, 0, 0, 0, 3, 0, 0, 0, 2, 0, 1)
    return string(label) + fields + struct.pack("<H", len(colors)//4) + colors


SAVED = b"\x0a\x1e\x32\0"
DIRECT = mode("Direct", 22)
ORIGINAL = mode("Static", 0, SAVED)


def controller(name="ASUS TUF Laptop Keyboard", kind=5, direct=DIRECT, active=1, color=SAVED, location="usb",
               modes=None, count=1):
    meta = b"".join(map(string, ("ASUS", "Asus TUF Device", "1.0", "private-serial", location)))
    modes = [direct, ORIGINAL] if modes is None else modes
    zones = struct.pack("<H", 1) + string("Keyboard Backlight zone") + struct.pack("<IIIIH", 0, count, count, count, 0)
    led = struct.pack("<H", count) + b"".join(string("Key") + word(i) for i in range(count))
    body = (word(kind) + string(name) + meta + struct.pack("<Hi", len(modes), active) + b"".join(modes)
            + zones + led + struct.pack("<H", count) + color*count)
    return word(len(body) + 4) + body


def frame(index, code, data=b""):
    return struct.pack("<4sIII", b"ORGB", index, code, len(data)) + data


class SDKFixture:
    """Exercise select and fragmented reads, without needing network access."""
    def __init__(self):
        self.reader, self.writer = os.pipe()
        self.sent = bytearray()

    def reply(self, data):
        os.write(self.writer, data)

    def fileno(self):
        return self.reader

    def sendall(self, data):
        self.sent.extend(data)

    def recv(self, size):
        if not select.select([self], [], [], 0)[0]:
            raise AssertionError("unexpected read")
        return os.read(self.reader, min(7, size))

    def close(self):
        if self.reader is not None:
            os.close(self.reader)
            os.close(self.writer)
            self.reader = None


def outgoing(peer):
    stream = peer.sent.copy()
    records = []
    while stream:
        magic, index, code, size = struct.unpack_from("<4sIII", stream)
        if magic != b"ORGB" or len(stream) < 16 + size:
            raise AssertionError("broken SDK packet")
        records.append((index, code, bytes(stream[16:16+size])))
        del stream[:16+size]
    return records


class Protocol(unittest.TestCase):
    def setUp(self):
        # A test machine can have a real LampArray with an active login ACL.
        self.discovery = patch.object(light.tuf_lamp, "find_device", return_value=None)
        self.find_lamp = self.discovery.start()
        self.addCleanup(self.discovery.stop)
        devices = light.keyboard_devices
        self.enterContext(patch.object(devices, "signature", return_value=((), ())))
        self.enterContext(patch.object(devices, "lamp_candidates", return_value=[]))
        self.enterContext(patch.object(devices, "led_candidates", return_value=[]))
        self.enterContext(patch.object(devices.hi75, "candidates", return_value=[]))
        self.enterContext(patch.object(devices, "other_keyboard", return_value=False))

    def peer(self, *devices):
        peer = SDKFixture()
        self.addCleanup(peer.close)
        if devices:
            peer.reply(frame(0, 40, word(5)) + frame(0, 0, word(len(devices))) +
                       b"".join(frame(i, 1, data) for i, data in enumerate(devices)))
        return peer

    def test_all_brands_independent_baselines_and_nonkeyboards(self):
        # A mirror of one controller, two keyboards with the same name, a
        # malformed keyboard and three non-keyboard devices on the same server.
        first = controller("Model One", location="/dev/hidraw30", count=3)
        blue = b"\x0a\x1b\xee\0"
        conn = self.peer(controller("Mouse", kind=6), first, controller("Laptop lid", kind=19),
                         controller("Model One", location="/dev/hidraw31", active=0, color=blue, count=2),
                         controller("Mousepad", kind=7), controller("Not available")[:-1], first,
                         controller("Brand B Keyboard", kind=19, location="kbd", active=0))
        client = light.OpenRGB(conn)
        client.detect()
        self.assertEqual([d.index for d in client.devices], [1, 3, 7])
        self.assertEqual(client.skipped, 1)
        for _ in range(3):
            client.update((18, 35, 52))
        client.close()
        packets = [r for r in outgoing(conn) if r[1] > 1000]
        self.assertEqual([(i, code) for i, code, _ in packets],
                         [(1, 1101), (1, 1050), (3, 1050), (7, 1050), (1, 1050),
                          (1, 1101), (3, 1050), (7, 1050)])
        pixel = b"\x12\x23\x34\0"
        self.assertEqual(packets[1][2][6:], pixel*3)
        self.assertEqual(packets[2][2][6:], pixel*2)
        self.assertEqual(packets[4][2][6:], SAVED*3)
        self.assertEqual(packets[-2][2][6:], blue*2)

    def test_sdk_ignores_native_paths_but_allows_two_identical_usb_devices(self):
        same = controller("Compact", location="USB", active=0)
        conn = self.peer(same, controller("Native", location="HID: /dev/hidraw14"),
                         controller("Linux", location="/sys/class/leds/acme:rgb:kbd_backlight"), same)
        client = light.OpenRGB(conn)
        client.detect(native_nodes={"hidraw14", "acme:rgb:kbd_backlight"})
        self.assertEqual([d.index for d in client.devices], [0, 3])
        client.update((15, 90, 200))
        conn.reply(frame(0, 100))
        # No stable identifier to tell these two apart across a hotplug.
        self.assertEqual(client.close(), {})
        self.assertEqual([r[0] for r in outgoing(conn) if r[1] == 1050], [0, 3])

    def test_fallback_mode_specific_color_and_ignore_flash_and_dynamic_effects(self):
        def solid(flags):
            body = struct.pack("<12I", 82, flags, 0, 0, 0, 0, 1, 1, 0, 0, 0, 2)
            return string("Solid") + body + b"\x01\x00" + SAVED
        fixed = solid(1 << 6)
        automatic = solid((1 << 6) | (1 << 9))
        conn = self.peer(controller("Persistent", modes=[automatic], active=0),
                         controller("Rainbow", modes=[mode("Rainbow", 4)], active=0),
                         controller("Single LED", modes=[fixed], active=0, count=0),
                         controller("Matrix", modes=[ORIGINAL], active=0, count=3))
        client = light.OpenRGB(conn)
        client.detect()
        self.assertEqual(client.skipped, 2)
        client.update((40, 90, 120))
        client.close()
        packets = [r for r in outgoing(conn) if r[1] > 1000]
        self.assertEqual([(r[0],r[1]) for r in packets], [(2,1101),(3,1050),(2,1101),(3,1050)])
        self.assertEqual(packets[0][2][8:], fixed[:-4] + bytes([40,90,120,0]))
        self.assertEqual(packets[2][2][8:], fixed)

    def test_hotplug_reorders_all_controllers_and_keeps_separate_saved_colors(self):
        a, b = b"\x01\x02\x03\0", b"\xa0\xb0\xc0\0"
        last = (20, 45, 70)
        previous = self.peer(controller("A", location="a", color=a), controller("B", location="b", color=b))
        client = light.OpenRGB(previous)
        client.detect()
        client.update(last)
        previous.reply(frame(0, 100))
        snapshot = client.close()
        self.assertEqual(len(snapshot), 2)
        self.assertEqual(len([p for p in outgoing(previous) if p[1] > 1000]), 4)
        color = bytes(last)+b"\0"
        current = self.peer(controller("B", active=0, location="b", color=color),
                            controller("Mouse", kind=6),
                            controller("A", active=0, location="a", color=color))
        client = light.OpenRGB(current)
        client.detect(snapshot)
        client.update(last)
        client.close()
        packets = [r for r in outgoing(current) if r[1] > 1000]
        self.assertEqual([(r[0],r[1]) for r in packets], [(0,1050),(0,1101),(2,1050),(2,1101)])
        self.assertEqual(packets[0][2][-4:], b)
        self.assertEqual(packets[2][2][-4:], a)

    def test_change_between_two_writes_invalidates_the_entire_inventory(self):
        peer = self.peer(controller("A", active=0), controller("B", active=0))
        client = light.OpenRGB(peer)
        client.detect()
        send = peer.sendall
        def interrupt(data):
            send(data)
            peer.reply(frame(0, 100))
        with patch.object(peer, "sendall", side_effect=interrupt):
            with self.assertRaisesRegex(light.Issue, "detecting"):
                client.update((17, 55, 22))
        client.close()
        writes = [r for r in outgoing(peer) if r[1] > 1000]
        self.assertEqual([(r[0],r[1]) for r in writes], [(0,1050)])

    def test_openrgb_coexists_with_native_tuf_without_duplicate_or_extra_capture(self):
        self.find_lamp.return_value = Path("hidraw21")
        lamp = Mock()
        lamp.name = "ASUS TUF · LampArray"
        self.enterContext(patch.object(light.tuf_lamp, "TufLamp", return_value=lamp))
        conn = self.peer(controller(kind=light.LAPTOP), controller("External", count=2), controller("Second"))
        fd, writer = os.pipe()
        self.addCleanup(os.close, fd)
        self.addCleanup(os.close, writer)
        service = light.Light()
        with patch.object(service.server, "connection", return_value=conn), \
                patch.object(light, "capture", return_value=(50, 80, 100)) as capture, \
                contextlib.redirect_stdout(io.StringIO()) as log:
            service.configure(CONFIG)
            service.step(fd)
            service.next_sample = float("inf")
            service.configure(json.dumps(dict(json.loads(CONFIG),allKeyboards=True)).encode())
            service.step(fd)
            self.assertEqual([d["name"] for d in service.status["keyboards"]],
                             [lamp.name, "External", "Second"])
            self.assertNotIn("private-serial", log.getvalue())
            self.assertEqual([p[0] for p in outgoing(conn) if p[1] == 1050], [1,2])
            self.assertEqual(lamp.update.call_args.args[0], service.rgb.last)
            service.configure(CONFIG)
            service.step(fd)
            self.assertEqual([p[0] for p in outgoing(conn) if p[1] == 1050], [1,2,1,2])
            self.assertIs(service.lamp, lamp)
            self.assertIsNone(service.rgb)
            capture.assert_called_once()
            lamp.close.assert_not_called()
            service.close()

    def test_sdk_disconnect_and_reconnect_leave_native_lighting_steady(self):
        self.find_lamp.return_value = Path("hidraw9")
        lamp = Mock()
        lamp.name = "ASUS TUF"
        self.enterContext(patch.object(light.tuf_lamp, "TufLamp", return_value=lamp))
        light.keyboard_devices.other_keyboard.return_value = True
        first = self.peer(controller("Compact", active=0))
        second = self.peer(controller("Compact", active=0, color=b"\x11\x33\xee\0"))
        service = light.Light()
        self.addCleanup(service.close)
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        with patch.object(service.server, "connection", side_effect=[first, light.Issue("server"), second]), \
                patch.object(light, "capture") as capture, contextlib.redirect_stdout(io.StringIO()):
            service.configure(b'{"allKeyboards":true,"style":"palette","color":"#1133ee","brightness":100}')
            service.step(reader)
            self.assertEqual(len(service.status["keyboards"]), 2)
            first.reply(frame(0, 100))
            service.sdk_lost()
            service.sdk_due = 0
            service.step(reader)
            self.assertEqual((service.status["state"],service.status["sdk"]), ("sync","server"))
            self.assertEqual(len(service.status["keyboards"]), 1)
            lamp.close.assert_not_called()
            service.sdk_due = 0
            service.step(reader)
            self.assertEqual(len(service.status["keyboards"]), 2)
            self.assertEqual(service.status["color"], "#1133ee")
            lamp.close.assert_not_called()
            capture.assert_not_called()
            service.close()
            self.assertEqual(outgoing(second)[-1][2][-4:], SAVED)

    def test_repeat_detection_until_owned_server_finishes_starting(self):
        empty = self.peer()
        empty.reply(frame(0, 40, word(3)) + frame(0, 0, word(0)))
        keyboard = self.peer(controller("USB RGB", active=0))
        service = light.Light()
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        service.server.child = Mock()
        service.server.started = time.monotonic()
        with patch.object(service.server, "connection", side_effect=[empty, keyboard]), \
                patch.object(light, "capture", return_value=(75,85,105)) as capture, \
                contextlib.redirect_stdout(io.StringIO()):
            service.configure(b'{"output":"DP-1","allKeyboards":true,"start":true}')
            service.step(reader)
            self.assertEqual(service.status["state"], "detecting")
            self.assertLess(service.sdk_due - time.monotonic(), 1)
            capture.assert_not_called()
            service.sdk_due = 0
            service.step(reader)
            self.assertEqual(service.status["device"], "USB RGB")
            capture.assert_called_once()
            service.server.child = None
            service.close()

    def test_disconnected_desktop_never_captures_until_an_external_keyboard_arrives(self):
        no_keyboard = self.peer(controller("Sound card", kind=8))
        keyboard = self.peer(controller("Keychron", active=0))
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        service = light.Light()
        with patch.object(service.server, "connection", side_effect=[no_keyboard, keyboard]), \
                patch.object(light,"capture",return_value=(22,30,80)) as capture, \
                contextlib.redirect_stdout(io.StringIO()):
            service.configure(b'{"output":"DP-1","allKeyboards":true}')
            service.step(reader)
            self.assertEqual(service.status["state"],"keyboard")
            capture.assert_not_called()
            light.keyboard_devices.signature.return_value = (("0003:0001:0002.0004",), ())
            service.next_scan = 0
            service.step(reader)
            self.assertEqual(service.status["state"], "sync")
            self.assertEqual(service.status["device"], "Keychron")
            capture.assert_called_once()
            service.close()

    def test_wallpaper_samples_once_per_revision_with_no_screen_access(self):
        conn = self.peer(controller(kind=light.LAPTOP))
        fd, writer = os.pipe()
        self.addCleanup(os.close,fd)
        self.addCleanup(os.close,writer)
        service = light.Light()
        reports = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(service.server,"connection",return_value=conn), \
                patch.object(light,"capture",side_effect=AssertionError("wallpaper triggered grim")), \
                patch.object(light.time,"monotonic",return_value=1) as now, \
                patch.object(Image,"open",wraps=Image.open) as decode, contextlib.redirect_stdout(reports):
            path = Path(directory)/"filtered-1.png"
            Image.new("RGB",(256,160),(70,36,120)).save(path)
            def apply(revision, **extra):
                config = dict(style="wallpaper", output="unplugged", brightness=100, tempo="fast",
                              wallpaper=dict(path=str(path), revision=revision))
                service.configure(json.dumps({**config,**extra}).encode())
                for _ in range(9):
                    now.return_value += .25
                    service.step(fd)
                self.assertEqual(service.next_step,float("inf"))
                return service.rgb.last
            self.assertEqual(apply("first"),(100,51,171))
            self.assertEqual(apply("first",brighten=False,brightness=50), (35,18,60))
            self.assertEqual(apply("first",brighten=False,brightness=50,calibration={"blue":50}), (35,18,30))
            self.assertEqual(decode.call_count,1)
            before = len(conn.sent)
            now.return_value += 3600
            service.step(fd)
            self.assertEqual(len(conn.sent),before)
            Image.new("RGB",(256,160),(16,240,18)).save(path)
            self.assertEqual(apply("second"),(16,240,18))
            self.assertEqual(decode.call_count,2)
            service.close()
            self.assertNotIn(str(path),reports.getvalue())
            self.assertTrue(all(json.loads(line)["output"]=="wallpaper" for line in reports.getvalue().splitlines()))
            self.assertEqual(outgoing(conn)[-2][2][-4:], SAVED)

    def test_static_palette_sleeps_no_capture_and_cues_restore_calibrated_color(self):
        conn = self.peer(controller(kind=light.LAPTOP))
        fd, writer = os.pipe()
        self.addCleanup(os.close,fd)
        self.addCleanup(os.close,writer)
        config = dict(style="palette",color="#283c64",brightness=100,tempo="fast")
        service = light.Light()
        with patch.object(service.server, "connection", return_value=conn), \
                patch.object(light,"capture",side_effect=AssertionError("palette triggered grim")), \
                patch.object(light.time,"monotonic",return_value=1) as now, contextlib.redirect_stdout(io.StringIO()):
            def tick(t):
                now.return_value=t
                service.step(fd)
                return service.rgb.last
            service.configure(json.dumps(config).encode())
            tick(1)
            for i in range(1,9):
                tick(1+i*0.25)
            self.assertEqual(service.rgb.last,(40,60,100))
            self.assertEqual(service.next_step, float("inf"))
            service.configure(json.dumps(dict(config, calibration={"red":150})).encode())
            base = tick(3.1)
            self.assertEqual(base, (60,60,100))
            service.configure(b'{"event":"notice","color":"#0014ff"}')
            self.assertEqual(tick(3.44),(0,20,255))
            service.configure(b'{"event":"notice","color":"#ff0000"}')
            self.assertEqual(tick(3.78),base)
            self.assertEqual(tick(4.12),(0,20,255))
            self.assertEqual(tick(4.5),base)
            self.assertEqual(service.next_step, float("inf"))
            service.configure(b'{"event":"layout","color":"#103070"}')
            self.assertEqual(tick(4.9),(24,48,112))
            self.assertEqual(tick(5.6),base)
            self.assertEqual(service.next_step, float("inf"))
            service.close()
            self.assertEqual(outgoing(conn)[-2][2][-4:],SAVED)

    def test_retry_resends_direct_and_unchanged_palette_once_without_losing_restore(self):
        conn = self.peer(controller(kind=light.LAPTOP, active=0))
        fd, writer = os.pipe()
        self.addCleanup(os.close, fd)
        self.addCleanup(os.close, writer)
        service = light.Light()
        color = (177, 141, 117)
        with patch.object(service.server, "connection", return_value=conn) as connection, \
                patch.object(light, "capture", side_effect=AssertionError("palette read the screen")), \
                contextlib.redirect_stdout(io.StringIO()):
            service.configure(b'{"style":"palette","color":"#b18d75","brightness":100}')
            for _ in range(12):
                service.previous -= .45
                service.step(fd)
            self.assertEqual(service.status["color"], "#b18d75")
            self.assertEqual(service.next_step, float("inf"))
            count = len(outgoing(conn))
            service.configure(b'{"event":"layout","color":"#ff00ff"}')
            service.configure(b"retry")
            service.step(fd)
            self.assertIsNone(service.cue)
            self.assertEqual(service.next_step, float("inf"))
            service.rgb.update(color)
            self.assertEqual(outgoing(conn)[count:], [
                (0, 1101, word(8+len(DIRECT)) + word(0) + DIRECT),
                (0, 1050, word(10) + b"\x01\0\xb1\x8d\x75\0")])
            connection.assert_called_once()
            service.close()
            self.assertEqual(outgoing(conn)[-1][2][-4:], SAVED)

    def test_calibration_drags_reuse_the_last_screen_frame(self):
        conn = self.peer(controller())
        fd, writer = os.pipe()
        self.addCleanup(os.close,fd)
        self.addCleanup(os.close,writer)
        service = light.Light()
        with patch.object(service.server,"connection",return_value=conn), \
                patch.object(light,"capture",return_value=(60,110,150)) as sample, \
                contextlib.redirect_stdout(io.StringIO()):
            service.configure(CONFIG)
            service.step(fd)
            for level in range(0, 151, 10):
                service.configure(json.dumps(dict(json.loads(CONFIG),calibration={"red":level})).encode())
                service.step(fd)
                self.assertEqual(service.rgb.last,(round(60*level/100),110,150))
            sample.assert_called_once()
            service.close()

    def test_builtin_only_select_by_type_and_name_update_once_and_restore_original_mode(self):
        conn = self.peer(controller(kind=6), controller("Other keyboard"), controller())
        client = light.OpenRGB(conn)
        client.detect(all_keyboards=False)
        client.update((15, 32, 255))
        client.update((15, 32, 255))
        client.close()
        self.assertEqual(outgoing(conn), [
            (0, 40, word(3)), (0, 50, b"Revelation Shell\0"), (0, 0, b""),
            (0, 1, word(3)), (1, 1, word(3)), (2, 1, word(3)),
            (2, 1101, word(8+len(DIRECT)) + word(0) + DIRECT),
            (2, 1050, word(10) + b"\x01\0\x0f\x20\xff\0"),
            (2, 1050, word(10) + b"\x01\0" + SAVED),
            (2, 1101, word(8+len(ORIGINAL)) + word(1) + ORIGINAL)])

    def test_openrgb_1_1_tuf_laptop_and_duplicate_controller(self):
        # The same WMI keyboard can appear as both local and remote in OpenRGB.
        laptop = controller(kind=19, location="/sys/devices/platform/asus-nb-wmi/leds/asus::kbd_backlight")
        self.assertIsNone(light.keyboard(controller("Other laptop", kind=19), 0))
        self.assertIsNone(light.keyboard(controller("ASUS TUF Gaming M3", kind=19), 0))
        for copies in (1, 2):
            with self.subTest(copies=copies):
                conn = self.peer()
                conn.reply(frame(0, 40, word(6)) + frame(0, 0, word(copies)) +
                           b"".join(frame(i, 1, laptop) for i in range(copies)))
                client = light.OpenRGB(conn)
                client.detect()
                self.assertEqual(client.device.name, "ASUS TUF Laptop Keyboard")
                self.assertEqual(client.device.count, 1)
                client.update((8, 99, 151))
                client.close()
                packets = outgoing(conn)
                self.assertTrue(all(index == 0 for index, code, _ in packets if code > 1000))
                self.assertEqual([code for _, code, _ in packets], [40, 50, 0] + [1]*copies + [1101, 1050, 1050, 1101])
                self.assertEqual(packets[-3][2][-4:], b"\x08\x63\x97\0")
                self.assertEqual(packets[-2][2][-4:], SAVED)

    def test_owned_server_gets_a_read_barrier_after_restore(self):
        conn = self.peer(controller())
        client = light.OpenRGB(conn)
        client.detect()
        client.update((10, 90, 200))
        send = conn.sendall

        def ack(packet):
            send(packet)
            if packet == frame(0, 0):
                conn.reply(frame(0, 0, word(1)))

        with patch.object(conn, "settimeout", create=True) as timeout, patch.object(conn, "sendall", ack):
            client.close(managed=True)
            timeout.assert_called_once()
        self.assertEqual([p[1] for p in outgoing(conn)][-3:], [1050, 1101, 0])

    def test_direct_mode_and_hotplug_never_write_to_a_stale_index(self):
        conn = self.peer(controller("ASUS TUF Keyboard", active=0))
        client = light.OpenRGB(conn)
        client.detect()
        client.update((1, 2, 3))
        client.reapply = True
        conn.reply(frame(0, 100))
        with self.assertRaisesRegex(light.Issue, "detecting"):
            client.update((4, 5, 6))
        client.close()
        self.assertEqual([p[1] for p in outgoing(conn)], [40, 50, 0, 1, 1050])

    def test_hotplug_reuses_the_baseline_only_for_the_same_unchanged_keyboard(self):
        last = b"\x10\x20\x30\0"
        other = b"\x70\x80\x90\0"
        for location, color, resume in [("usb", last, True), ("usb", other, False), ("usb2", last, False)]:
            with self.subTest(location=location, color=color):
                first = self.peer(controller())
                second = self.peer(controller(kind=6), controller(active=0, color=color, location=location))
                service = light.Light()
                service.configure(CONFIG)
                fd, writer = os.pipe()
                self.addCleanup(os.close, fd)
                self.addCleanup(os.close, writer)
                with patch.object(service.server, "connection", side_effect=[first, second]), \
                        patch.object(light, "capture", return_value=(100, 110, 120)), \
                        contextlib.redirect_stdout(io.StringIO()):
                    service.step(fd)
                    service.rgb.update(tuple(last[:3]))
                    first.reply(frame(0, 100))
                    service.disconnect()
                    service.step(fd)
                    service.close()
                self.assertEqual(outgoing(first)[-1], (0, 1050, word(10) + b"\x01\0" + last))
                writes = [p for p in outgoing(second) if p[1] >= 1000]
                self.assertTrue(all(index == 1 for index, _, _ in writes))
                if resume:
                    self.assertEqual(writes[-2], (1, 1050, word(10) + b"\x01\0" + SAVED))
                    self.assertEqual(writes[-1], (1, 1101, word(8+len(ORIGINAL)) + word(1) + ORIGINAL))
                else:
                    self.assertTrue(all(code == 1050 for _, code, _ in writes))
                    self.assertEqual(writes[-1], (1, 1050, word(10) + b"\x01\0" + color))

    def test_incompatible_devices_invalid_lengths_and_versions_never_change_lighting(self):
        for dev, code in [(controller("Other"), "keyboard"), (controller(kind=6), "keyboard"),
                          (controller(direct=mode("Breathing", 1)), "mode"), (controller()[:-1], "protocol"),
                          (controller(active=-1), "mode"), (word(10) + word(5) + b"\xff\xff", "protocol")]:
            conn = self.peer(dev)
            client = light.OpenRGB(conn)
            with self.assertRaisesRegex(light.Issue, code):
                client.detect(all_keyboards=False)
            client.close()
            self.assertEqual([p[1] for p in outgoing(conn)], [40, 50, 0, 1])
        for packet in (frame(0, 40, word(2)), frame(3, 40), frame(0, 40)[:12] + word(2**30), frame(0, 1)):
            conn = self.peer()
            conn.reply(packet)
            client = light.OpenRGB(conn)
            with self.assertRaisesRegex(light.Issue, "protocol"):
                client.detect()
            client.close()
            self.assertEqual(outgoing(conn), [(0, 40, word(3))])

    def test_stop_during_grim_discards_frame_and_quits_without_writes(self):
        conn = self.peer(controller())
        fd, writer = os.pipe()
        self.addCleanup(os.close, fd)
        self.addCleanup(os.close, writer)
        os.write(writer, CONFIG + b"\n")
        service = light.Light()

        def pause(_):
            os.write(writer, b"stop\n")
            return 255, 0, 255

        with patch.object(service.server, "connection", return_value=conn), patch.object(light, "capture", pause):
            service.run(fd)
            service.close()
        self.assertEqual([p[1] for p in outgoing(conn)], [40, 50, 0, 1])

    def test_reconnect_eco_and_reconfigure_when_colour_is_unchanged(self):
        conn = self.peer(controller())
        again = self.peer(controller())
        fd, writer = os.pipe()
        self.addCleanup(os.close, fd)
        self.addCleanup(os.close, writer)
        service = light.Light()
        reports = io.StringIO()
        with patch.object(service.server, "connection", side_effect=[conn, again]), \
                patch.object(light, "capture", return_value=tuple(SAVED[:3])) as capture, \
                contextlib.redirect_stdout(reports):
            service.configure(CONFIG)
            service.step(fd)
            service.configure(b'{"output":"eDP-1","eco":true}')
            service.step(fd)
            self.assertGreater(service.next_step - time.monotonic(), 1.3)
            service.disconnect()
            service.step(fd)
            self.assertEqual(capture.call_count, 3)
            service.close()
        data = [json.loads(line) for line in reports.getvalue().splitlines()]
        self.assertEqual([d["color"] for d in data], ["#0a1e32"] * 2)
        self.assertNotIn("private-serial", reports.getvalue())
        for peer in (conn, again):
            self.assertEqual([p[1] for p in outgoing(peer)][-4:], [1101, 1050, 1050, 1101])

    def test_start_only_own_loopback_server_and_leave_existing_gui_alone(self):
        manager = light.Server()
        with patch.object(socket, "create_connection", side_effect=ConnectionRefusedError), \
                patch.object(light.shutil, "which", return_value="/usr/bin/openrgb"), \
                patch.object(light, "gui_running", return_value=True) as gui, patch.object(subprocess, "Popen") as launch:
            with self.assertRaisesRegex(light.Issue, "server"):
                manager.connection(False)
            with self.assertRaisesRegex(light.Issue, "gui"):
                manager.connection(True)
            launch.assert_not_called()
            gui.return_value = False
            launch.return_value.poll.return_value = None
            for _ in range(2):
                with self.assertRaisesRegex(light.Issue, "starting"):
                    manager.connection(True)
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0][:7],
                             ["/usr/bin/openrgb", "--noautoconnect", "--server",
                              "--server-host", "127.0.0.1", "--server-port", "6742"])
            manager.close()
            launch.return_value.terminate.assert_called_once()
        with patch.object(socket, "create_connection") as connect, patch.object(subprocess, "Popen") as launch:
            self.assertIs(manager.connection(True), connect.return_value)
            self.assertEqual(connect.call_args.args[0], ("127.0.0.1", 6742))
            manager.close()
            launch.assert_not_called()

    def test_relaunch_after_server_crash_but_never_spin_on_failed_start(self):
        manager = light.Server()
        with patch.object(socket, "create_connection", side_effect=ConnectionRefusedError) as connect, \
                patch.object(light.shutil, "which", return_value="/usr/bin/openrgb"), \
                patch.object(light, "gui_running", return_value=False), patch.object(subprocess, "Popen") as launch:
            launch.return_value.poll.return_value = None
            with self.assertRaisesRegex(light.Issue, "starting"):
                manager.connection(True)
            connect.side_effect = None
            self.assertIs(manager.connection(True), connect.return_value)
            connect.side_effect = ConnectionRefusedError
            launch.return_value.poll.return_value = 1
            with self.assertRaisesRegex(light.Issue, "server"):
                manager.connection(True)
            manager.started -= 60
            with self.assertRaisesRegex(light.Issue, "starting"):
                manager.connection(True)
            manager.started -= 60
            with self.assertRaisesRegex(light.Issue, "server"):
                manager.connection(True)
            self.assertEqual(launch.call_count, 2)
            manager.close()
