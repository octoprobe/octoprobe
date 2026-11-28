"""
This file implements generic logic for all boards
"""

import pyudev

from .util_baseclasses import UsbID
from .util_pyudev import UdevEventBase, UdevFilter

FILENAME_FLASHING = "flashing_stdout.txt"


class UdevApplicationModeEvent(UdevEventBase):
    def __init__(self, device: pyudev.Device):
        self.tty: str = device.device_node
        assert isinstance(self.tty, str)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(tty={self.tty})"


def udev_filter_application_mode(
    usb_location: str,
    usb_id: UsbID | None = None,
    trap_occurence0: int = 0,
) -> UdevFilter:
    """
    Trap first or second or third occurence...

    For example ALIF exposes to tty's:
    trap_occurence0=0 => /dev/ttyACM0: Flashing
    trap_occurence0=1 => /dev/ttyACM1: REPL
    """

    assert isinstance(usb_location, str)
    assert isinstance(usb_id, UsbID | None)
    assert isinstance(trap_occurence0, int)
    assert trap_occurence0 >= 0, trap_occurence0

    return UdevFilter(
        label="Application Mode",
        usb_location=usb_location,
        udev_event_class=UdevApplicationModeEvent,
        id_vendor=None if usb_id is None else usb_id.vendor_id,
        id_product=None if usb_id is None else usb_id.product_id,
        subsystem="tty",
        device_type=None,
        actions=["add"],
        trap_occurence0=trap_occurence0,
    )
