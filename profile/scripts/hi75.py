"""LEOBOG Hi75 USB lighting. Only HID features, never keyboard input reports."""
import fcntl
import os
from pathlib import Path
import re
import stat
import struct
import sys
import time

ROOT = Path("/sys/bus/hid/devices")
IDENTITY = (0x03, 0x258A, 0x010C)
# Other keyboards share the same USB VID, PID and product string.
VERSION, MODEL = "0500", 0x9B
# Interface 01, vendor collection FF00:0001, feature 06, 519 bytes + report ID.
VENDOR = bytes.fromhex("06 00 ff 09 01 a1 01 85 06")
FEATURE = bytes.fromhex("75 08 96 07 02 b1 02")
SIZE = 520
# SinoWealth 010C identification request. This does not change any settings.
IDENTIFY = bytes.fromhex("06 82 01 00 01 00 06 00").ljust(SIZE, b"\0")
# Live mode on the Hi75. The controller returns to its own effect after a
# short timeout. There is no save-profile command or firmware write.
# https://github.com/NollieL/SignalRgb_CN_Key/blob/main/Leobog%20Hi75.js
DIRECT = bytes.fromhex("06 08 00 00 01 00 7a 01")
# On the wired 0x9B revision sparse updates are ignored, even for a solid
# colour. Keep the same cadence as the hardware test, independent of sampling.
INTERVAL = 0.04


def frame(color):
    return (DIRECT + bytes(color) * 96).ljust(SIZE, b"\0")


def candidates(root=ROOT):
    for hid in sorted(root.glob("0003:258A:010C.*")):
        try:
            info = (hid / "uevent").read_text().splitlines()
            if ("HID_ID=0003:0000258A:0000010C" not in info
                    or "HID_NAME=BY Tech Gaming Keyboard" not in info):
                continue
            if (hid / "../bInterfaceNumber").read_text().strip() != "01":
                continue
            page = (hid / "report_descriptor").read_bytes().partition(VENDOR)[2]
            if FEATURE not in page.split(b"\xc0", 1)[0]:
                continue
            version = (hid / "../../bcdDevice").read_text().strip()
            for node in sorted((hid / "hidraw").glob("hidraw*")):
                if re.fullmatch(r"hidraw[0-9]+", node.name):
                    yield node, version
        except (OSError, UnicodeError):
            continue


def open_device(node):
    major, minor = map(int, (node / "dev").read_text().split(":"))
    # The same interface also carries NKRO input. A write-only descriptor
    # allows the two feature ioctls without permission to read input events.
    fd = os.open("/dev/" + node.name, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        dev = os.fstat(fd)
        if not stat.S_ISCHR(dev.st_mode) or dev.st_rdev != os.makedev(major, minor):
            raise OSError("device changed")
        info = fcntl.ioctl(fd, 0x80084803, bytes(8))  # HIDIOCGRAWINFO
        if struct.unpack("<IHH", info) != IDENTITY:
            raise OSError("unexpected HID identity")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


def send(fd, data):
    if fcntl.ioctl(fd, 0xC2084806, bytearray(data), True) != SIZE:  # HIDIOCSFEATURE(520)
        raise OSError("short HID feature transfer")


def model(fd):
    send(fd, IDENTIFY)
    time.sleep(0.025)
    response = bytearray(SIZE)
    response[0] = 6
    count = fcntl.ioctl(fd, 0xC2084807, response, True)  # HIDIOCGFEATURE(520)
    # The wired Hi75 returns just the 8-byte header and 6-byte payload.
    # Other HID stacks pad the same response to the full feature size.
    if count not in (14, SIZE) or response[0] != 6 or not any(response[8:14]):
        raise OSError(f"invalid HID identification response ({count} bytes)")
    return response[13]


class Mirror:
    """Send only the most recent colour. Wake the main loop on state changes."""

    name = "LEOBOG HI75"

    def __init__(self, color, node=None):
        import threading
        self.node = node
        self.state = "connecting"
        self.color = color
        self.packet = frame(color) if color is not None else None
        self.stop = threading.Event()
        self.reader, self.writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.thread = threading.Thread(target=self._run, name="hi75", daemon=True)
        try:
            self.thread.start()
        except (OSError, RuntimeError):
            os.close(self.reader)
            os.close(self.writer)
            raise

    def update(self, color):
        if self.color != color:
            # Replace an immutable packet, never edit a frame mid-transfer.
            self.packet = frame(color)
            self.color = color

    def _notify(self, state):
        if state != self.state:
            self.state = state
            try:
                os.write(self.writer, b"*")
            except (BlockingIOError, BrokenPipeError):
                pass  # Already readable or shutting down.

    def _stream(self):
        found = list(candidates())
        if not found:
            return "missing"
        wired = [node for node, version in found
                 if version == VERSION and (self.node is None or self.node == node)]
        if not wired:
            return "unsupported"
        if len(wired) != 1:
            return "ambiguous"
        fd = open_device(wired[0])
        try:
            if model(fd) != MODEL:
                return "unsupported"
            while not self.stop.is_set():
                if self.packet is None:
                    self._notify("ready")
                else:
                    send(fd, self.packet)
                    self._notify("active")
                self.stop.wait(INTERVAL)
        finally:
            os.close(fd)

    def _run(self):
        try:
            while not self.stop.is_set():
                try:
                    state = self._stream()
                except PermissionError:
                    state = "access"
                except BlockingIOError:
                    state = "busy"
                except FileNotFoundError:
                    state = "missing"
                except (OSError, ValueError):
                    state = "error"
                if self.stop.is_set():
                    return
                self._notify(state)
                if self.node is not None and state in ("missing", "unsupported"):
                    # The inventory owns removal and re-enumeration for this path.
                    self.stop.wait()
                    return
                self.stop.wait(5 if state in ("missing", "error", "busy") else 20)
        finally:
            os.close(self.writer)

    def close(self):
        self.stop.set()
        os.close(self.reader)
        # A stalled USB request must not hold up the built-in keyboard.
        self.thread.join(timeout=0.15)


def main(action):
    found = list(candidates())
    if not found:
        raise OSError("BY Tech 258a:010c interface 01 not found")
    if action != "info" and (len(found) != 1 or found[0][1] != VERSION):
        raise OSError("expected one wired Hi75 USB 0500")
    for node, version in found:
        print(f"{node.name} · 258a:010c · USB {version}", flush=True)
        fd = open_device(node)
        try:
            number = model(fd)
            print(f"Model ID = 0x{number:02X}", flush=True)
            if action != "info":
                if number != MODEL:
                    raise OSError("unsupported keyboard model")
                for color in ((255, 0, 35), (0, 255, 40)):
                    print("HI75 · #" + bytes(color).hex() + " · 6 s", flush=True)
                    until = time.monotonic() + 6
                    while time.monotonic() < until:
                        send(fd, frame(color))
                        time.sleep(INTERVAL)
                print("HI75 · test complete")
        finally:
            os.close(fd)


if __name__ == "__main__":
    if sys.argv[1:] not in (["info"], ["test"], ["stream"]):
        sys.exit("Usage: hi75.py info|test|stream")
    try:
        main(sys.argv[1])
    except OSError as exc:
        sys.exit(str(exc))
