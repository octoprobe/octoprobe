"""
This file implements logic for the Infineon PSOC Edge boards (port 'psoc-edge').

See: https://github.com/micropython/micropython/tree/master/ports/psoc-edge
See: https://github.com/micropython/micropython/pull/18910

The board (for example KIT_PSE84_AI) has an onboard KitProg3 debugger.
The DUT USB of the tentacle is connected to the KitProg3 USB-C connector:

* Flashing: Infineon OpenOCD via KitProg3 (SWD).
  This is the same command as 'make deploy' / 'make qdeploy' in ports/psoc-edge.
* REPL: KitProg3 USB-UART bridge (P6_5/P6_7, 115200 baud).
  The tty is provided by KitProg3 and does NOT depend on the firmware running on the target.

The firmware artifact is 'firmware.zip' as created by 'make BOARD=KIT_PSE84_AI':
  firmware.hex       secure boot + non secure application, signed and merged
  PSE84_SMIF.FLM     QSPI flash loader
  qspi_config.cfg    SMIF bank layout for OpenOCD
"""

from __future__ import annotations

import logging
import os
import pathlib
import tempfile
import typing
import zipfile

import pyudev

from .lib_tentacle import TentacleBase
from .util_baseclasses import BootApplicationUsbID, UsbID
from .util_constants import DIRECTORY_OCTOPROBE_DOWNLOADS
from .util_dut_programmer_abc import DutProgrammerABC
from .util_firmware_spec import FirmwareSpecBase
from .util_mcu import FILENAME_FLASHING
from .util_pyudev import UdevEventBase, UdevFilter, UdevPoller
from .util_subprocess import subprocess_run

logger = logging.getLogger(__name__)

# KitProg3 in 'CMSIS-DAP Bulk' mode (default mode).
# TODO: Verify with 'lsusb' as soon as the board is connected.
#   KitProg3 CMSIS-DAP Bulk: 04b4:f155
#   KitProg3 CMSIS-DAP HID:  04b4:f154 (not supported: press the 'mode' button on the board)
KITPROG3_USB_ID = BootApplicationUsbID(
    boot=UsbID(0x04B4, 0xF155),
    application=UsbID(0x04B4, 0xF155),
)

ENV_OPENOCD_INFINEON = "OCTOPROBE_OPENOCD_INFINEON"
"""
Optional: Path to the Infineon openocd directory (the directory containing 'bin/openocd').
"""

DIRECTORY_OPENOCD_INFINEON_DEFAULT = DIRECTORY_OCTOPROBE_DOWNLOADS / "openocd-infineon"
"""
Installed by 'op install'.
"""

URL_OPENOCD_INFINEON = "https://github.com/Infineon/openocd/releases/download/release-v5.16.1/openocd-5.16.1.4486-linux.tar.gz"

OPENOCD_TARGET_CFG = {
    "KIT_PSE84_AI": "target/infineon/pse84xgxs2.cfg",
}
"""
Key: board name
Value: The openocd target config file.
See 'boards' in ports/psoc-edge/tools/mp-ifx-flash.py.
"""

OPENOCD_TIMEOUT_S = 120.0


def directory_openocd_infineon() -> pathlib.Path:
    directory = os.environ.get(ENV_OPENOCD_INFINEON, None)
    if directory is not None:
        return pathlib.Path(directory).expanduser()
    return DIRECTORY_OPENOCD_INFINEON_DEFAULT


class KitProg3UdevEvent(UdevEventBase):
    """
    The KitProg3 USB-UART bridge tty.
    'serial' is the KitProg3 serial number required by 'openocd adapter serial'.
    """

    def __init__(self, device: pyudev.Device):
        self.tty: str = device.device_node
        assert isinstance(self.tty, str)
        self.serial: str = device.properties.get("ID_SERIAL_SHORT", "")
        assert isinstance(self.serial, str)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(tty={self.tty}, serial={self.serial})"


def kitprog3_udev_filter(usb_location: str, usb_id: UsbID) -> UdevFilter:
    assert isinstance(usb_id, UsbID)
    return UdevFilter(
        label="KitProg3 USB-UART bridge",
        usb_location=usb_location,
        udev_event_class=KitProg3UdevEvent,
        id_vendor=usb_id.vendor_id,
        id_product=usb_id.product_id,
        subsystem="tty",
        device_type=None,
        actions=["add"],
    )


def kitprog3_power_up(tentacle: TentacleBase, udev: UdevPoller) -> KitProg3UdevEvent:
    """
    Power cycle the board and wait for the KitProg3 tty.
    """
    assert tentacle.tentacle_spec_base.mcu_usb_id is not None

    tentacle.power_dut_off_and_wait()

    with udev.guard as guard:
        tentacle.switches.dut = True

        udev_filter = kitprog3_udev_filter(
            usb_location=tentacle.infra.usb_location_dut,
            usb_id=tentacle.tentacle_spec_base.mcu_usb_id.application,
        )
        event = guard.expect_event(
            udev_filter=udev_filter,
            text_where=tentacle.dut.label,
            text_expect="Expect KitProg3 to become visible on udev after power on",
            timeout_s=5.0,
        )
    assert isinstance(event, KitProg3UdevEvent)
    return event


def openocd_flash_args(
    directory_openocd: pathlib.Path,
    directory_firmware: pathlib.Path,
    target_cfg: str,
    kitprog3_serial: str,
) -> list[str]:
    """
    Equivalent to 'flash_target' in ports/psoc-edge/Makefile.
    """
    filename_openocd = directory_openocd / "bin" / "openocd"
    filename_hex = directory_firmware / "firmware.hex"
    filename_flm = directory_firmware / "PSE84_SMIF.FLM"
    for filename in (filename_openocd, filename_hex, filename_flm):
        assert filename.is_file(), f"File does not exist: {filename}"

    args = [
        str(filename_openocd),
        "-s",
        str(directory_openocd / "scripts"),
        "-s",
        str(directory_firmware),
        "-c",
        f"set QSPI_FLASHLOADER {filename_flm}",
        "-c",
        "source [find interface/kitprog3.cfg]",
    ]
    if kitprog3_serial != "":
        args += ["-c", f"adapter serial {kitprog3_serial}"]
    args += [
        "-c",
        "transport select swd",
        "-c",
        f"source [find {target_cfg}]",
        "-c",
        "init",
        "-c",
        "reset init",
        "-c",
        "adapter speed 12000",
        "-c",
        f"flash write_image erase {filename_hex}",
        "-c",
        f"verify_image {filename_hex}",
        "-c",
        "reset run",
        "-c",
        "shutdown",
    ]
    return args


class DutProgrammerOpenocdKitprog3(DutProgrammerABC):
    LABEL = "openocd-kitprog3"

    @typing.override
    def enter_boot_mode(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> UdevEventBase:
        """
        No boot mode required: SWD always works.
        Just power up and return the KitProg3 event (contains the KitProg3 serial).
        """
        return kitprog3_power_up(tentacle=tentacle, udev=udev)

    @typing.override
    def flash(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
        directory_logs: pathlib.Path,
        firmware_spec: FirmwareSpecBase,
    ) -> None:
        assert isinstance(tentacle, TentacleBase)
        assert isinstance(firmware_spec, FirmwareSpecBase)
        assert tentacle.dut is not None

        board = firmware_spec.board_variant.board
        try:
            target_cfg = OPENOCD_TARGET_CFG[board]
        except KeyError as e:
            raise ValueError(
                f"Board '{board}': Missing in 'OPENOCD_TARGET_CFG'. Valid boards: {sorted(OPENOCD_TARGET_CFG)}"
            ) from e

        directory_openocd = directory_openocd_infineon()
        if not (directory_openocd / "bin" / "openocd").is_file():
            raise FileNotFoundError(
                f"Infineon openocd not found in '{directory_openocd}'. Run 'op install' or set '{ENV_OPENOCD_INFINEON}'."
            )

        event = self.enter_boot_mode(tentacle=tentacle, udev=udev)
        assert isinstance(event, KitProg3UdevEvent)

        filename_firmware = firmware_spec.filename
        assert filename_firmware.suffix == ".zip", (
            f"Expected 'firmware.zip' but got: {filename_firmware}"
        )

        with tempfile.TemporaryDirectory(prefix="psoc_edge_tmp_") as _temp_dir:
            temp_dir = pathlib.Path(_temp_dir)
            with zipfile.ZipFile(filename_firmware) as z:
                z.extractall(temp_dir)

            args = openocd_flash_args(
                directory_openocd=directory_openocd,
                directory_firmware=temp_dir,
                target_cfg=target_cfg,
                kitprog3_serial=event.serial,
            )
            subprocess_run(
                args=args,
                cwd=temp_dir,
                logfile=directory_logs / FILENAME_FLASHING,
                timeout_s=OPENOCD_TIMEOUT_S,
            )
