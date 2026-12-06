
"""Discover keyboard-capable Linux input devices."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from evdev import InputDevice, ecodes, list_devices

from .input_state import KEY_A, KEY_D, KEY_S, KEY_W


MOVEMENT_KEYS = frozenset({KEY_W, KEY_A, KEY_S, KEY_D})


@dataclass(frozen=True, slots=True)
class KeyboardDeviceInfo:
    """Read-only description of a keyboard-capable input device."""

    path: str
    name: str
    phys: str
    uniq: str
    sysfs_path: str
    vendor: int
    product: int
    version: int
    bustype: int
    key_codes: tuple[int, ...]
    event_types: tuple[int, ...]
    is_virtual: bool

    @property
    def supports_movement(self) -> bool:
        return MOVEMENT_KEYS.issubset(self.key_codes)

    @property
    def has_left_ctrl(self) -> bool:
        return ecodes.KEY_LEFTCTRL in self.key_codes


def _is_virtual_device(sysfs_path: str) -> bool:
    return "/devices/virtual/" in sysfs_path


def discover_keyboards(
    *,
    include_virtual: bool = False,
    paths: list[str] | None = None,
    device_factory: Callable[[str], InputDevice] = InputDevice,
    list_devices_fn: Callable[[], list[str]] = list_devices,
    sysfs_root: str | Path = "/sys/class/input",
) -> list[KeyboardDeviceInfo]:
    """Find devices exposing all four WASD movement keys.

    Devices are opened only long enough to inspect their metadata.
    No device is grabbed, and no input events are consumed.
    """

    device_paths = paths if paths is not None else list_devices_fn()
    discovered: list[KeyboardDeviceInfo] = []
    root = Path(sysfs_root)

    for path in device_paths:
        device = None

        try:
            device = device_factory(path)

            capabilities = device.capabilities(absinfo=False)
            key_codes = tuple(
                sorted(capabilities.get(ecodes.EV_KEY, ()))
            )

            if not MOVEMENT_KEYS.issubset(key_codes):
                continue

            event_types = tuple(sorted(capabilities))
            sysfs_path = str(
                (root / Path(path).name / "device").resolve()
            )
            is_virtual = _is_virtual_device(sysfs_path)

            if is_virtual and not include_virtual:
                continue

            info = device.info

            discovered.append(
                KeyboardDeviceInfo(
                    path=path,
                    name=device.name or "",
                    phys=device.phys or "",
                    uniq=device.uniq or "",
                    sysfs_path=sysfs_path,
                    vendor=info.vendor,
                    product=info.product,
                    version=info.version,
                    bustype=info.bustype,
                    key_codes=key_codes,
                    event_types=event_types,
                    is_virtual=is_virtual,
                )
            )

        except OSError:
            # A device may disappear or become inaccessible during discovery.
            continue

        finally:
            if device is not None:
                device.close()

    return discovered
