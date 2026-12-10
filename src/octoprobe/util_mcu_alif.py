"""
This file implements logic the ALIF boards.
"""

import logging
import pathlib
import sys
import tempfile
import typing
import zipfile

from .lib_tentacle import TentacleBase
from .util_baseclasses import BootApplicationUsbID, UsbID
from .util_dut_programmer_abc import DutProgrammerABC
from .util_firmware_spec import FirmwareSpecBase
from .util_mcu import (
    FILENAME_FLASHING,
    UdevApplicationModeEvent,
    udev_filter_application_mode,
)
from .util_pyudev import UdevEventBase, UdevPoller
from .util_subprocess import subprocess_run

logger = logging.getLogger(__name__)


ALIF_USB_ID = BootApplicationUsbID(
    boot=UsbID(0x04B4, 0x0005),
    application=UsbID(0x04B4, 0x0005),
)


def alif_flash(
    tty: str,
    directory_logs: pathlib.Path,
    filename_firmware: pathlib.Path,
) -> None:
    assert isinstance(tty, str)
    assert filename_firmware.is_file(), str(filename_firmware)

    with tempfile.TemporaryDirectory(prefix="alif_ensemble_tmp_") as _temp_dir:
        temp_dir = pathlib.Path(_temp_dir)
        alif_directory = temp_dir / "build-ALIF_ENSEMBLE"
        with zipfile.ZipFile(filename_firmware) as z:
            z.extractall(temp_dir)
        assert alif_directory.is_dir(), alif_directory
        filename_package_ds = alif_directory / "application_package.ds"
        assert filename_package_ds.is_file(), filename_package_ds
        executable = pathlib.Path(sys.executable).parent / "alif-app-write-mram"
        assert executable.is_file(), executable
        args = [
            str(executable),
            f"--port={tty}",
            "--baudrate=57600",
            # "--baudrate=115200",
            # "--baudrate=230400",
            # "--switch",
            "--cfg-part=AE722F80F55D5LS",
            "--cfg-rev=B4",
            "--pad",
            f"--images=file:{filename_package_ds}",
        ]
        subprocess_run(
            args=args,
            cwd=temp_dir,
            logfile=directory_logs / FILENAME_FLASHING,
            timeout_s=30.0,
        )


class DutProgrammerALIF(DutProgrammerABC):
    LABEL = "alif-security-toolkit"

    @typing.override
    def enter_boot_mode(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> UdevEventBase:
        tentacle.infra.power_dut_off_and_wait()

        with udev.guard as guard:
            tentacle.switches.dut = True

            assert tentacle.tentacle_spec_base.mcu_usb_id is not None
            # usb 3-4.3.3: new full-speed USB device number 111 using xhci_hcd
            # usb 3-4.3.3: New USB device found, idVendor=04b4, idProduct=0005, bcdDevice= 0.00
            # usb 3-4.3.3: New USB device strings: Mfr=1, Product=2, SerialNumber=0
            # usb 3-4.3.3: Product: USB-Serial (Dual Channel)
            # usb 3-4.3.3: Manufacturer: Cypress Semiconductor
            # cdc_acm 3-4.3.3:1.0: ttyACM17: USB ACM device
            # cdc_acm 3-4.3.3:1.2: ttyACM18: USB ACM device
            udev_filter = udev_filter_application_mode(
                usb_id=tentacle.tentacle_spec_base.mcu_usb_id.boot,
                usb_location=tentacle.infra.usb_location_dut,
                config_intf="1.0",
            )

            event = guard.expect_event(
                udev_filter=udev_filter,
                text_where=tentacle.dut.label,
                text_expect="Expect to become visible on udev after power on",
                timeout_s=2.0,
            )
            return event

    def flash(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
        directory_logs: pathlib.Path,
        firmware_spec: FirmwareSpecBase,
    ) -> None:
        """ """
        assert isinstance(tentacle, TentacleBase)
        assert isinstance(firmware_spec, FirmwareSpecBase)
        assert tentacle.dut is not None

        event = self.enter_boot_mode(tentacle=tentacle, udev=udev)
        assert isinstance(event, UdevApplicationModeEvent)

        alif_flash(
            tty=event.tty,
            directory_logs=directory_logs,
            filename_firmware=firmware_spec.filename,
        )
