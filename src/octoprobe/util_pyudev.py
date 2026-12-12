from __future__ import annotations

import abc
import dataclasses
import logging
import pathlib
import re
import select
import syslog
import time
import typing
from collections.abc import Iterator
from typing import Any, Self

import pyudev

logger = logging.getLogger(__name__)


class UdevFailException(Exception):
    pass


class UdevTimeoutException(Exception):
    pass


class UdevEventBase(abc.ABC):
    @abc.abstractmethod
    def __init__(self, device: pyudev.Device): ...


def get_tty(usb_location: str, config_intf: str | None = None) -> str | None:
    """
    usb_location: e.g. '3-4.3.3' -> returns e.g. '/dev/ttyACM17'
    config_intf: e.g. '1.2': Only return the tty of this usb interface.
      Required for devices exposing more than one tty, for example ALIF:
        3-4.3.3:1.0 -> /dev/ttyACM17 (SE: flashing)
        3-4.3.3:1.2 -> /dev/ttyACM18 (REPL)
      None: Return the first tty found.
    """
    assert isinstance(config_intf, str | None)
    context = pyudev.Context()
    for device in context.list_devices(subsystem="tty"):
        usb_device = device.find_parent("usb", "usb_device")
        if usb_device is None:
            continue
        if usb_device.sys_name != usb_location:
            continue
        if config_intf is not None:
            if PathParser(sys_path=device.sys_path).config_intf != config_intf:
                continue
        assert isinstance(device.device_node, str)
        return device.device_node
    return None


_TIMEOUT_MOUNT_S = 5.0


def get_device_debug(device_event: pyudev.Device, subsystem_filtered: str) -> str:
    assert isinstance(device_event, pyudev.Device)
    lines: list[str] = []
    lines.append(
        f"subsystem={device_event.subsystem} {device_event.action=} {device_event.sys_path=}"
    )
    parser = PathParser(sys_path=device_event.sys_path)
    lines.append(
        f"  usb_location (parsed sys_path)={parser.usb_location}:{parser.config_intf}"
    )

    lines.append(f"  {device_event.device_node=}")
    lines.append(f"  {device_event.device_type=}")
    if device_event.action == "add" and device_event.device_type == "disk":
        if subsystem_filtered == "block":
            # We only log the mount point if we also filtered for "block".
            # For example the pico would not get here, as we filter for "tty"
            assert isinstance(device_event.device_node, str)
            mount_point = UdevFilter.get_mount_point(
                device_node=device_event.device_node, allow_partition_mount=True
            )
            lines.append(f"  mount_point={mount_point}")

    def get_value(tag: str) -> str:
        value = device_event.properties.get(tag, None)
        if value is None:
            return "-"
        value_int = int(value, 16)
        return f"0x{value_int:04X}({value_int})"

    tags = ("ID_USB_VENDOR_ID", "ID_USB_MODEL_ID")
    tags_text = "/".join(tags)
    values_text = "/".join([get_value(tag) for tag in tags])
    lines.append(f"  device.properties['{tags_text}']={values_text}")
    return "\n".join(lines)


class PathParser:
    _RE_USB_LOCATION = re.compile(
        r".*/(?P<location>\d+-\d+(\.\d+)*)(:(?P<config_intf>\d+\.\d+))?"
    )
    """
    Input:
        /sys/devices/pci0000:00/0000:00:14.0/usb3/3-5/3-5.2/3-5.2.3/3-5.2.3:1.0/ttyACM1
        /sys/devices/pci0000:00/0000:00:14.0/usb3/3-5/3-5.2/3-5.2.3/3-5.2.3:1.1
        /sys/devices/pci0000:00/0000:00:14.0/usb3/3-5/3-5.2/3-5.2.3/3-5.2.3:1.0/tty/ttyACM
        /sys/devices/pci0000:00/0000:00:14.0/usb3/3-5/3-5.2/3-5.2.3
        /sys/devices/pci0000:00/0000:00:14.0/usb3/3-1
    match <location>:3-5.2.3
    match <config_intf>:1.0
    """

    def __init__(self, sys_path: str) -> None:
        self.usb_location: str | None = None
        """
        Example: /sys/devices/pci0000:00/0000:00:14.0/usb3/3-5/3-5.2/3-5.2.3/3-5.2.3:1.0/ttyACM1
        Returns: 3-5.2.3
        """

        self.config_intf: str | None = None
        """
        Example: /sys/devices/pci0000:00/0000:00:14.0/usb3/3-5/3-5.2/3-5.2.3/3-5.2.3:1.0/ttyACM1
        Returns: 1.0
        """

        match = self._RE_USB_LOCATION.match(sys_path)
        if match is None:
            return
        # Example 'match': '3-5.2.3'
        usb_location = match.group("location")
        assert usb_location != "0000"
        self.usb_location = usb_location

        config_intf = match.group("config_intf")
        self.config_intf = config_intf


@dataclasses.dataclass(slots=True)
class UdevFilter:
    label: str
    usb_location: str
    udev_event_class: type[UdevEventBase]
    """
    Use Generics to propagate the return type of UdevPoller.expect_event()
    """
    id_vendor: int | None
    id_product: int | None
    subsystem: str
    device_type: None | str
    actions: list[str]
    config_intf: str | None = None
    """
    Events:
        /sys/devices/pci0000:00/0000:00:14.0/usb3/3-5/3-5.2/3-5.2.3/3-5.2.3:1.0/ttyACM1
        /sys/devices/pci0000:00/0000:00:14.0/usb3/3-5/3-5.2/3-5.2.3/3-5.2.3:1.1
    config_intf="1.2" would match the second event.
    """

    def __post_init__(self) -> None:
        assert isinstance(self.label, str)
        assert isinstance(self.usb_location, str)
        assert issubclass(self.udev_event_class, UdevEventBase)
        assert isinstance(self.id_vendor, int | None)
        assert isinstance(self.id_product, int | None)
        assert isinstance(self.subsystem, str)
        assert isinstance(self.device_type, None | str)
        assert isinstance(self.actions, list)
        assert isinstance(self.config_intf, str | None)

    @property
    def id_vendor_str(self) -> str:
        return f"{self.id_vendor:04x}"

    @property
    def id_product_str(self) -> str:
        return f"{self.id_product:04x}"

    @property
    def debug_text(self) -> str:
        id_vendor = "*" if self.id_vendor is None else self.id_vendor_str
        id_product = "*" if self.id_product is None else self.id_product_str
        return " ".join(
            (
                f"{id_vendor}:{id_product}",
                f"{self.usb_location}:{self.config_intf}",
                f"subsystem={self.subsystem}",
                f"device_type={self.device_type}",
                f"actions={self.actions}",
            )
        )

    @staticmethod
    def usb_config_rejected(device: pyudev.Device) -> bool | None:
        """
        The usb configuration may be rejected due to power overload:

        [78236.278558] usb 3-2.2.4.2.1: new full-speed USB device number 21 using xhci_hcd
        [78236.364211] usb 3-2.2.4.2.1: New USB device found, idVendor=2e8a, idProduct=0003, bcdDevice= 1.00
        [78236.364223] usb 3-2.2.4.2.1: New USB device strings: Mfr=1, Product=2, SerialNumber=3
        [78236.364226] usb 3-2.2.4.2.1: Product: RP2 Boot
        [78236.364228] usb 3-2.2.4.2.1: Manufacturer: Raspberry Pi
        [78236.364230] usb 3-2.2.4.2.1: SerialNumber: E0C9125B0D9B
        [78236.364550] usb 3-2.2.4.2.1: rejected 1 configuration due to insufficient available bus power
        [78236.364554] usb 3-2.2.4.2.1: no configuration chosen from 1 choice

        This is expected to follow (see udev/49-octoprobe_bconfigurationvalue.rules)

        [ 6451.343770] usb 3-2.2.4.2.1: new config #1 exceeds power limit by 150mA
        [ 6451.353044] cdc_acm 3-2.2.4.2.1:1.0: ttyACM0: USB ACM device
        """
        if device.device_type != "usb_device":
            return None
        value = device.attributes.get("bConfigurationValue")
        if value is None:
            # Attribute not readable (e.g. device already removed): no evidence of rejection.
            return False
        # A rejected device shows an empty bConfigurationValue (never '0').
        # A successfully configured device shows e.g. b'1\n'.
        if value.strip() != b"":
            return False
        return True

    @staticmethod
    def get_mount_point(device_node: str, allow_partition_mount: bool = False) -> str:
        """
        Example 'device_node': /dev/sda
        If 'allow_partition_mount': /dev/sda1 will be considered as allowed.
        """
        begin_s = time.monotonic()
        while time.monotonic() < begin_s + _TIMEOUT_MOUNT_S:
            for line in pathlib.Path("/proc/mounts").read_text().splitlines():
                partition, mount_point, _ = line.split(" ", maxsplit=2)
                if allow_partition_mount:
                    if partition.startswith(device_node):
                        return mount_point
                if partition == device_node:
                    return mount_point
            time.sleep(0.1)

        raise UdevTimeoutException(f"Waiting for '{device_node}' to be mounted.")

    def matches(self, device_event: pyudev.Device) -> bool:
        if device_event.action not in self.actions:
            return False
        if device_event.subsystem != self.subsystem:
            return False
        parser = PathParser(sys_path=device_event.sys_path)
        if self.usb_location != parser.usb_location:
            return False

        try:
            id_vendor = device_event.properties["ID_USB_VENDOR_ID"]
            id_product = device_event.properties["ID_USB_MODEL_ID"]
        except KeyError:
            return False
        if self.id_vendor is not None:
            if id_vendor != self.id_vendor_str:
                return False
        if self.id_product is not None:
            if id_product != self.id_product_str:
                return False
        if device_event.device_type != self.device_type:
            return False

        if self.usb_config_rejected(device=device_event):
            # This may happen if a pico connects to a BUS powered hub:
            # dmesg: rejected 1 configuration due to insufficient available bus power
            # When udev/49-octoprobe_bconfigurationvalue.rules triggers:
            # dmesg: new config #1 exceeds power limit by 400mA
            return False

        if self.config_intf is not None:
            # Example: self.config_intf="1.2"
            # This then would match "3-4.3.3:1.2" but NOT "3-4.3.3:1.0"
            # cdc_acm 3-4.3.3:1.0: ttyACM17: USB ACM device
            # cdc_acm 3-4.3.3:1.2: ttyACM18: USB ACM device
            if self.config_intf != parser.config_intf:
                return False
        return True


class Guard:
    """
    Make sure we flush the puller befor the stimuli which will create a event.
    This is to avoid race or out of sync conditions.
    """

    def __init__(self, udev_poller: UdevPoller):
        self._udev_poller = udev_poller

    def __enter__(self) -> UdevPoller:
        return self._udev_poller

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        pass


class UdevPoller:
    def __init__(self) -> None:
        self.context = pyudev.Context()
        self.context.log_priority = syslog.LOG_NOTICE

        self.monitor = pyudev.Monitor.from_netlink(self.context)
        self.monitor.start()
        self.monitor.filter_by(subsystem="tty")
        self.monitor.filter_by(subsystem="usb", device_type="usb_device")
        self.monitor.filter_by(subsystem="block", device_type="disk")
        self.epoll = select.epoll()
        self.epoll.register(self.monitor.fileno(), select.POLLIN)

    def __repr__(self) -> str:
        return "UdevPoller"

    def __enter__(self) -> Self:
        return self

    # mypy: allow-untyped-def
    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def flush_events(self) -> None:
        flushed_events = self.epoll.poll(timeout=0.001)
        flushed_events_count = len(flushed_events)
        if flushed_events_count > 0:
            logger.debug(f"{flushed_events_count} events flushed")

    @property
    def guard(self) -> Guard:
        self.flush_events()
        return Guard(self)

    def expect_event(
        self,
        udev_filter: UdevFilter,
        text_where: str,
        text_expect: str,
        timeout_s: float = 1.0,
    ) -> UdevEventBase:
        logger.debug(f"{text_where}: Expect UdevFilter: {udev_filter.debug_text}")
        while True:
            for _udev_filter_matched, event in self._do_poll(
                udev_filters=[udev_filter],
                text_where=text_where,
                text_expect=text_expect,
                timeout_s=timeout_s,
            ):
                return event

    def _do_poll(
        self,
        udev_filters: list[UdevFilter],
        text_where: str,
        text_expect: str,
        fail_filters: None | list[UdevFilter] = None,
        timeout_s: float = 1.0,
    ) -> Iterator[tuple[UdevFilter, UdevEventBase]]:
        assert isinstance(udev_filters, list)
        assert isinstance(fail_filters, None | list)
        assert isinstance(timeout_s, float)
        for f in udev_filters:
            assert isinstance(f, UdevFilter)
        if fail_filters is not None:
            for f in fail_filters:
                assert isinstance(f, UdevFilter)

        begin_s = time.monotonic()
        while True:
            duration_s = time.monotonic() - begin_s
            duration_text = f"{text_where}: {text_expect}: duration_s {duration_s:0.2f}s of {timeout_s:0.2f}s"
            if duration_s > timeout_s:
                raise UdevTimeoutException(duration_text)
            events = self.epoll.poll(timeout=0.5)
            duration_text = f"{text_where}: {text_expect}: duration_s {duration_s:0.2f}s of {timeout_s:0.2f}s"
            if len(events) == 0:
                logger.debug(duration_text)
                continue

            for fileno, _ in events:
                if fileno != self.monitor.fileno():
                    continue
                device_event = self.monitor.poll()
                for udev_filter in udev_filters:
                    if udev_filter.matches(device_event=device_event):
                        logger.debug(
                            f"{duration_text}: matched:\n{get_device_debug(device_event=device_event, subsystem_filtered=udev_filter.subsystem)}"
                        )
                        yield (
                            udev_filter,
                            udev_filter.udev_event_class(device=device_event),
                        )
                        continue
                    logger.debug(
                        f"{duration_text}: not matched:\n{get_device_debug(device_event=device_event, subsystem_filtered=udev_filter.subsystem)}"
                    )

                if fail_filters is None:
                    continue

                for udev_filter in fail_filters:
                    if udev_filter.matches(device_event=device_event):
                        raise UdevFailException(
                            f"Device event '{device_event}' matches '{udev_filter.label}'!"
                        )

            # Handle the timeout AFTER all events have been processed.
            # This is especially useful during debug session: One can debug all events at slow pace.
            duration_s = time.monotonic() - begin_s
            if duration_s > timeout_s:
                raise UdevTimeoutException(
                    f"{text_where}: {text_expect}: timeout after {duration_s:0.2f}s (timeout_s={timeout_s:0.2f}s)"
                )

            if len(events) == 0:
                logger.debug(duration_text)
                continue

    def close(self) -> None:
        self.epoll.close()


class UdevPollerLazy:
    def __init__(self) -> None:
        self._udev_poller: UdevPoller | None = None

    @property
    def udev_poller(self) -> UdevPoller:
        if self._udev_poller is None:
            self._udev_poller = UdevPoller()
        return self._udev_poller

    def close(self) -> None:
        if self._udev_poller is None:
            return
        self._udev_poller.close()
        self._udev_poller = None

    def __enter__(self) -> UdevPollerLazy:
        return self

    def __exit__(
        self, exc_type: typing.Any, exc_value: typing.Any, traceback: typing.Any
    ) -> None:
        self.close()


UDEV_POLLER_LAZY = UdevPollerLazy()


def main() -> None:
    pass


if __name__ == "__main__":
    main()
