"""HID LampArray transport and the specific ASUS TUF I²C detection rules."""
import fcntl
import os
from pathlib import Path
import re
import stat
import struct
import sys

# linux/hidraw.h and HID Lighting and Illumination, usage page 0x59.
# The USB 0B05:19B6 is a different controller. Match the internal I²C bus too.
DEVICE = (0x18, 0x0B05, 0x19B6)
ROOT = Path("/sys/bus/hid/devices")
ATTRIBUTES = struct.Struct("<BH5I")
RANGE = struct.Struct("<BBHHBBBB")


def find_device(root=ROOT):
    for hid in sorted(root.glob("0018:0B05:19B6.*")):
        try:
            info = (hid / "uevent").read_text()
            if not re.search(r"^HID_NAME=ITE(?:51368|5570):\d+ 0B05:19B6$", info, re.M):
                continue
            # Only accept the expected lighting collection, not ASUS's
            # vendor-defined mirror on page 0xff59.
            desc = (hid / "report_descriptor").read_bytes()
            start = desc.find(b"\x05\x59\x09\x01\xa1\x01")
            if start < 0:
                continue
            page = desc[start:].split(b"\xc0\xc0", 1)[0]
            if not all(tag in page for tag in (b"\x85\x41\x09\x02", b"\x85\x45\x09\x60",
                                               b"\x85\x46\x09\x70")):
                continue
            for node in sorted((hid / "hidraw").glob("hidraw*")):
                if re.fullmatch(r"hidraw[0-9]+", node.name):
                    return node
        except OSError:
            continue
    return None


def feature(fd, report, *, read=False):
    # HIDIOCGFEATURE / HIDIOCSFEATURE include the report ID in the length.
    buf = bytearray(report)
    request = (3 << 30) | (len(buf) << 16) | (ord("H") << 8) | (7 if read else 6)
    n = fcntl.ioctl(fd, request, buf, True)
    if read and (n != len(buf) or buf[0] != report[0]):
        raise OSError("invalid LampArray response")
    return bytes(buf)


class KeyboardLamp:
    """Use only the standard attributes, control and contiguous range features."""
    def __init__(self, node, identity, reports, name, *, internal=False):
        attributes_id, self.range_id, self.control_id = reports
        self.name = name
        self.node = node
        major, minor = map(int, (node / "dev").read_text().strip().split(":"))
        # External lighting collections can share an interface with key events.
        access = os.O_RDWR if internal else os.O_WRONLY
        self.fd = os.open("/dev/" + node.name, access | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        self.changed = False
        self.last = None
        self.reapply = False
        try:
            dev = os.fstat(self.fd)
            if not stat.S_ISCHR(dev.st_mode) or dev.st_rdev != os.makedev(major, minor):
                raise OSError("device changed")
            info = fcntl.ioctl(self.fd, 0x80084803, bytes(8))  # HIDIOCGRAWINFO
            if struct.unpack("<IHH", info) != identity:
                raise OSError("unexpected HID identity")
            if not internal:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            attributes = feature(self.fd, bytes([attributes_id])+bytes(ATTRIBUTES.size-1), read=True)
            _, self.count, _, _, _, self.kind, self.interval = ATTRIBUTES.unpack(attributes)
            if self.kind != 1 or not self.count or (internal and self.count != 1):
                raise UnsupportedLamp(f"unsupported LampArray count={self.count} kind={self.kind}")
        except BaseException:
            os.close(self.fd)
            raise

    def update(self, color):
        if self.last == color and not self.reapply:
            return
        if not self.changed or self.reapply:
            feature(self.fd, bytes([self.control_id, 0]))  # Give the host control of the lights.
            self.changed = True
        feature(self.fd, RANGE.pack(self.range_id, 1, 0, self.count-1, *color, 255))
        self.last = color
        self.reapply = False

    def close(self, restore=True):
        try:
            if self.changed and restore:
                feature(self.fd, bytes([self.control_id, 1]))  # Return control to the firmware.
        except OSError:
            pass
        finally:
            os.close(self.fd)


class UnsupportedLamp(OSError):
    """A valid lighting controller that is not a compatible keyboard."""


class TufLamp(KeyboardLamp):
    def __init__(self, node):
        super().__init__(node, DEVICE, (0x41, 0x45, 0x46), "ASUS TUF · LampArray", internal=True)


def main(action):
    node = find_device()
    if not node:
        raise OSError("ASUS I2C LampArray not found")
    if action == "path":
        print("/dev/" + node.name)
        return
    lamp = TufLamp(node)
    try:
        print(f"ASUS {node.name} · LampCount={lamp.count} · Kind={lamp.kind}")
        if action == "test":
            lamp.update((177, 141, 117))
            print("LampArray · #b18d75")
        elif action == "release":
            feature(lamp.fd, b"\x46\x01")
            print("LampArray · auto")
    finally:
        lamp.close(restore=lamp.last is None)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("path", "test", "release", "info"):
        sys.exit("Usage: tuf_lamp.py path|info|test|release")
    try:
        main(sys.argv[1])
    except OSError as exc:
        sys.exit(str(exc))
