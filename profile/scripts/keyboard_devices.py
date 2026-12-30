"""Read standard keyboard lighting capabilities from sysfs, never key events."""
import os
from pathlib import Path
import re
import time

import hi75
import tuf_lamp

HID = Path("/sys/bus/hid/devices")
LEDS = Path("/sys/class/leds")
BUS = re.compile(r"^(0003|0005|0018):([0-9A-F]{4}):([0-9A-F]{4})\.[0-9A-F]+$", re.I)
KBD_LED = re.compile(r"(?:.*:)?kbd_backlight(?:[-_]\d+)?$")
# HID Usage Tables, page 0x59. Require all fields in wire order with the
# specified bit widths. Report numbers vary even between keyboard revisions.
LAYOUTS = {
    0x02: ((3, 16), (4, 32), (5, 32), (6, 32), (7, 32), (8, 32)),
    0x60: ((0x55, 8), (0x61, 16), (0x62, 16), (0x51, 8), (0x52, 8), (0x53, 8), (0x54, 8)),
    0x70: ((0x71, 8),),
}


def lamp_reports(descriptor):
    """Return (attributes, range, control) IDs only for an unambiguous LampArray."""
    page = report = width = count = offset = 0
    globals_stack, collections, usages = [], [], []
    fields, ids, foreign = {}, {}, set()
    while offset < len(descriptor):
        prefix = descriptor[offset]
        size = (0, 1, 2, 4)[prefix & 3]
        offset += 1
        if prefix == 0xfe or offset + size > len(descriptor):
            return None
        value = int.from_bytes(descriptor[offset:offset+size], "little")
        offset += size
        tag = prefix & 0xfc
        if tag == 0x04:
            page = value
        elif tag == 0x74:
            width = value
        elif tag == 0x84:
            report = value
        elif tag == 0x94:
            count = value
        elif tag == 0xa4:
            globals_stack.append((page, report, width, count))
        elif tag == 0xb4:
            if not globals_stack:
                return None
            page, report, width, count = globals_stack.pop()
        elif tag == 0x08:
            usages.append((value >> 16, value & 0xffff) if size == 4 else (page, value))
        elif prefix & 0x0c == 0:  # Main items consume all local usages.
            if tag == 0xa0:
                usage = usages[0] if len(usages) == 1 else None
                collections.append((value, usage))
            elif tag == 0xc0:
                if not collections:
                    return None
                collections.pop()
            elif tag == 0xb0:
                group = None
                if (len(collections) == 2 and collections[0] == (1, (0x59, 1))
                        and collections[1][0] == 2 and collections[1][1]):
                    group_page, group = collections[1][1]
                    if group_page != 0x59:
                        group = None
                if group in LAYOUTS:
                    if (not 1 <= report <= 255 or not 1 <= count <= 8 or count != len(usages)
                            or any(p != 0x59 for p, _ in usages)
                            or ids.setdefault(group, report) != report):
                        return None
                    fields.setdefault(group, []).extend((u, width) for _, u in usages)
                else:
                    foreign.add(report)
            usages.clear()
    if collections or globals_stack or len(set(ids.values())) != len(LAYOUTS):
        return None
    if foreign.intersection(ids.values()) or any(tuple(fields[k]) != v for k, v in LAYOUTS.items()):
        return None
    return tuple(ids[k] for k in LAYOUTS)


def signature():
    """Two directory listings, with no file opens on unchanged hardware."""
    try:
        return (tuple(sorted(os.listdir(HID))),
                tuple(sorted(name for name in os.listdir(LEDS) if KBD_LED.fullmatch(name))))
    except OSError:
        return (), ()


def lamp_candidates(root=HID):
    for path in sorted(root.glob("*")):
        match = BUS.fullmatch(path.name)
        if not match:
            continue
        identity = tuple(int(part, 16) for part in match.groups())
        # The TUF I2C device has its own strict check. Its USB namesake uses a
        # different protocol. Neither takes the generic path.
        if identity[1:] == tuf_lamp.DEVICE[1:]:
            continue
        try:
            raw = (path / "report_descriptor").read_bytes()
            reports = lamp_reports(raw)
            if not reports:
                continue
            info = (path / "uevent").read_text(errors="replace").splitlines()
            name = next((line[9:] for line in info if line.startswith("HID_NAME=")), "")
            name = " ".join(name.split())[:96] or "HID LampArray"
            for node in (path/"hidraw").glob("hidraw*"):
                if re.fullmatch("hidraw[0-9]+", node.name):
                    yield node, identity, reports, name
        except OSError:
            continue


def led_candidates(root=LEDS):
    for node in sorted(root.glob("*")):
        if KBD_LED.fullmatch(node.name) and (node/"multi_intensity").is_file():
            yield node


class LinuxKeyboard:
    """Linux LED multicolor class. Leave the user's hardware brightness alone."""
    interval = 0

    def __init__(self, node):
        self.node = node
        self.name = node.name
        self.path = node / "multi_intensity"
        channels = (node/"multi_index").read_text().split()
        self.maximum = int((node/"max_brightness").read_text())
        self.original = self.values()
        if (sorted(channels) != ["blue", "green", "red"] or not 1 <= self.maximum <= 65535
                or len(self.original) != 3 or any(not 0 <= x <= self.maximum for x in self.original)):
            raise tuf_lamp.UnsupportedLamp("not a three-channel keyboard")
        self.order = tuple(("red", "green", "blue").index(channel) for channel in channels)
        self.fd = os.open(self.path, os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        self.last = None
        self.reapply = False

    def values(self):
        return tuple(map(int, self.path.read_text().split()))

    def write(self, values):
        data = (" ".join(map(str, values))+"\n").encode()
        if os.pwrite(self.fd, data, 0) != len(data):
            raise OSError("incomplete keyboard LED write")

    def update(self, color):
        values = tuple(round(color[i]*self.maximum/255) for i in self.order)
        if values != self.last or self.reapply:
            self.write(values)
            self.last = values
            self.reapply = False

    def close(self):
        try:
            if self.last is not None and self.values() == self.last:
                self.write(self.original)
        except (OSError, ValueError):
            pass
        finally:
            os.close(self.fd)


def physical(hid):
    """USB control interfaces and typing interfaces often have separate nodes."""
    resolved = hid.resolve()
    return resolved.parent.parent if hid.name.startswith("0003:") else resolved


def sibling_nodes(device):
    """OpenRGB may identify another HID interface on the same USB port."""
    if device.name.startswith("0003:"):
        for other in physical(device).glob("*:*/0003:*/hidraw/hidraw*"):
            yield other.name


def other_keyboard(claimed, root=HID):
    """Hint for starting our own SDK server. Never a filter on SDK discovery."""
    for path in root.glob("*"):
        if not BUS.fullmatch(path.name) or physical(path) in claimed:
            continue
        try:
            # Mouse receivers can expose keyboard collections for extra buttons.
            info = (path/"uevent").read_text(errors="replace")
            if re.search(r"^HID_NAME=.*\bmouse\b", info, re.I | re.M):
                continue
            # Linux capability bitmap only (Enter, A, Z and Space), no event reads.
            for keys in path.glob("input/input*/capabilities/key"):
                bits = int("".join(keys.read_text().split()), 16)
                if all(bits & (1 << code) for code in (28, 30, 44, 57)):
                    return True
        except (OSError, ValueError):
            continue
    return False


class Native:
    """Track lamps by kernel instance, never by a reusable hidraw number."""
    def __init__(self):
        self.outputs = {}
        self.errors = {}
        self.ready_at = {}
        self.aliases = {}
        self.extra_keyboard = False

    @property
    def mirrors(self):
        return [lamp for lamp in self.outputs.values() if isinstance(lamp, hi75.Mirror)]

    @property
    def ready(self):
        return any(getattr(lamp, "state", "active") in ("ready", "active") for lamp in self.outputs.values())

    @property
    def owned(self):
        names = set()
        for node, lamp in self.outputs.items():
            if getattr(lamp, "state", "active") in ("ready", "active", "connecting"):
                names.add(node.name)
                names.update(self.aliases.get(node, ()))
        return names

    def list(self):
        rows = []
        for lamp in self.outputs.values():
            if getattr(lamp, "state", "") == "unsupported":
                continue  # A shared USB ID doesn't identify a HI75.
            via = ("usb" if isinstance(lamp, hi75.Mirror) else
                   "linux" if isinstance(lamp, LinuxKeyboard) else "lamp")
            rows.append(dict(name=lamp.name, via=via, state=getattr(lamp, "state", "active")))
        rows.extend(self.errors.values())
        return rows

    def remove(self, node):
        self.outputs.pop(node).close()
        self.ready_at.pop(node, None)
        self.aliases.pop(node, None)

    def close(self):
        for node in list(self.outputs):
            self.remove(node)
        self.errors.clear()

    def scan(self, *, retry=False):
        options = {}
        for node, identity, reports, name in lamp_candidates():
            options[node] = (name, "lamp", tuf_lamp.KeyboardLamp, (node, identity, reports, name))
        for node, version in hi75.candidates():
            if version == hi75.VERSION:
                options[node] = (hi75.Mirror.name, "usb", hi75.Mirror, (None, node))
        for node in led_candidates():
            options[node] = (node.name, "linux", LinuxKeyboard, (node,))
        for node, lamp in list(self.outputs.items()):
            if node not in options or (retry and getattr(lamp, "state", "active") != "active"):
                self.remove(node)
        self.errors.clear()
        claimed = set()
        for node, (name, via, factory, args) in options.items():
            # Don't let two different drivers write to the same USB keyboard.
            if via == "linux" and any(path in node.resolve().parents for path in claimed):
                if node in self.outputs:
                    self.remove(node)
                continue
            if node not in self.outputs:
                try:
                    self.outputs[node] = factory(*args)
                except tuf_lamp.UnsupportedLamp:
                    continue  # LampArray also describes mice and other lights.
                except (OSError, ValueError, RuntimeError) as exc:
                    reason = ("access" if isinstance(exc, PermissionError) else
                              "busy" if isinstance(exc, BlockingIOError) else "error")
                    self.errors[node] = dict(name=name, via=via, state=reason)
                    continue
            if via != "linux" and node.name in self.owned:
                claimed.add(physical(node.parent.parent))
                self.aliases[node] = tuple(sibling_nodes(node.parent.parent))
        self.extra_keyboard = other_keyboard(claimed)

    def update(self, color):
        # A slower lamp defers only its own next frame. If the source is static,
        # wake once to deliver the final colour after its minimum interval.
        now = time.monotonic()
        due = float("inf")
        for node, lamp in list(self.outputs.items()):
            if isinstance(lamp, hi75.Mirror):
                lamp.update(color)
                continue
            if isinstance(lamp, tuf_lamp.KeyboardLamp):
                if lamp.last == color and not lamp.reapply:
                    continue
                if self.ready_at.get(node, 0) > now:
                    due = min(due, self.ready_at[node])
                    continue
            try:
                lamp.update(color)
                self.ready_at[node] = now + lamp.interval/1_000_000
            except OSError:
                self.remove(node)
                via = "linux" if isinstance(lamp, LinuxKeyboard) else "lamp"
                self.errors[node] = dict(name=lamp.name, via=via, state="error")
        return due
