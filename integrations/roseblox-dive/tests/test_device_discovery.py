
from types import SimpleNamespace

from evdev import ecodes

from roseblox_dive import device_discovery
from roseblox_dive.input_state import KEY_A, KEY_D, KEY_S, KEY_W


class FakeDevice:
    def __init__(
        self,
        path,
        *,
        name="Test Keyboard",
        keys=None,
        phys="usb-test",
        sysfs_path="/sys/devices/pci0000:00/usb1/input/input1",
    ):
        self.path = path
        self.name = name
        self.phys = phys
        self.uniq = ""
        self.info = SimpleNamespace(
            vendor=0x1234,
            product=0x5678,
            version=1,
            bustype=3,
        )
        self.keys = keys if keys is not None else {
            KEY_W,
            KEY_A,
            KEY_S,
            KEY_D,
            ecodes.KEY_LEFTCTRL,
        }
        self.sysfs_path = sysfs_path
        self.closed = False

    def capabilities(self, absinfo=False):
        return {
            ecodes.EV_KEY: list(self.keys),
            ecodes.EV_MSC: [ecodes.MSC_SCAN],
        }

    def close(self):
        self.closed = True


def make_discovery(monkeypatch, devices):
    opened = []

    def factory(path):
        device = devices[path]
        opened.append(device)
        return device

    monkeypatch.setattr(
        device_discovery,
        "_is_virtual_device",
        lambda path: "/devices/virtual/" in path,
    )

    return factory, opened


def test_discovers_physical_keyboard(monkeypatch):
    device = FakeDevice("/dev/input/event9")
    factory, opened = make_discovery(
        monkeypatch, {device.path: device}
    )

    result = device_discovery.discover_keyboards(
        paths=[device.path],
        device_factory=factory,
    )

    assert len(result) == 1
    assert result[0].path == "/dev/input/event9"
    assert result[0].name == "Test Keyboard"
    assert result[0].vendor == 0x1234
    assert result[0].product == 0x5678
    assert result[0].supports_movement
    assert result[0].has_left_ctrl
    assert not result[0].is_virtual
    assert opened[0].closed


def test_excludes_virtual_devices_by_default(monkeypatch):
    device = FakeDevice(
        "/dev/input/event28",
        sysfs_path="/sys/devices/virtual/input/input1",
    )
    factory, _ = make_discovery(
        monkeypatch, {device.path: device}
    )

    result = device_discovery.discover_keyboards(
        paths=[device.path],
        device_factory=factory,
    )

    assert result == []


def test_can_include_virtual_devices(monkeypatch):
    device = FakeDevice(
        "/dev/input/event28",
        sysfs_path="/sys/devices/virtual/input/input1",
    )
    factory, _ = make_discovery(
        monkeypatch, {device.path: device}
    )

    result = device_discovery.discover_keyboards(
        include_virtual=True,
        paths=[device.path],
        device_factory=factory,
    )

    assert len(result) == 1
    assert result[0].is_virtual


def test_ignores_devices_without_all_movement_keys(monkeypatch):
    device = FakeDevice(
        "/dev/input/event10",
        keys={KEY_W, KEY_A, KEY_S},
    )
    factory, _ = make_discovery(
        monkeypatch, {device.path: device}
    )

    result = device_discovery.discover_keyboards(
        paths=[device.path],
        device_factory=factory,
    )

    assert result == []


def test_closes_device_even_when_not_a_keyboard(monkeypatch):
    device = FakeDevice(
        "/dev/input/event10",
        keys={ecodes.KEY_ENTER},
    )
    factory, opened = make_discovery(
        monkeypatch, {device.path: device}
    )

    device_discovery.discover_keyboards(
        paths=[device.path],
        device_factory=factory,
    )

    assert opened[0].closed


def test_closes_device_after_discovery(monkeypatch):
    device = FakeDevice("/dev/input/event9")
    factory, opened = make_discovery(
        monkeypatch, {device.path: device}
    )

    device_discovery.discover_keyboards(
        paths=[device.path],
        device_factory=factory,
    )

    assert opened[0].closed


def test_handles_unavailable_device(monkeypatch):
    def factory(path):
        raise OSError("Device disappeared")

    result = device_discovery.discover_keyboards(
        paths=["/dev/input/event9"],
        device_factory=factory,
    )

    assert result == []


def test_discovers_multiple_keyboards(monkeypatch):
    first = FakeDevice("/dev/input/event9")
    second = FakeDevice(
        "/dev/input/event5",
        name="Second Keyboard",
    )
    factory, _ = make_discovery(
        monkeypatch,
        {
            first.path: first,
            second.path: second,
        },
    )

    result = device_discovery.discover_keyboards(
        paths=[first.path, second.path],
        device_factory=factory,
    )

    assert [item.path for item in result] == [
        "/dev/input/event9",
        "/dev/input/event5",
    ]


def test_discovery_does_not_grab_devices(monkeypatch):
    device = FakeDevice("/dev/input/event9")
    factory, _ = make_discovery(
        monkeypatch, {device.path: device}
    )

    device_discovery.discover_keyboards(
        paths=[device.path],
        device_factory=factory,
    )

    assert not hasattr(device, "grab")
