"""
This file implements generic logic for the baochip

"""

import logging
import pathlib
import sys
import time
import typing

from .lib_tentacle import TentacleBase
from .util_baseclasses import BootApplicationUsbID, UsbID
from .util_dut_programmer_abc import DutProgrammerABC, IDX1_RELAYS_DUT_BOOT
from .util_firmware_spec import FirmwareBuildSpec, FirmwareSpecBase
from .util_mcu import (
    FILENAME_FLASHING,
    UdevApplicationModeEvent,
    udev_filter_application_mode,
)
from .util_pyudev import UdevEventBase, UdevFilter, UdevPoller
from .util_subprocess import subprocess_run

logger = logging.getLogger(__name__)

DABAO_USB_ID = BootApplicationUsbID(
    boot=UsbID(0x1D50, 0x6196),
    application=UsbID(0xF055, 0x9802),
)


class DutProgrammerDabao(DutProgrammerABC):
    LABEL = "dabao-serial-flash"

    @typing.override
    def enter_boot_mode(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> UdevEventBase:
        # Press Boot Button
        tentacle.power_dut_off_and_wait()

        with udev.guard as guard:
            with tentacle.infra.mcu_infra.relays_ctx(
                "Press boot button", relays_close=[IDX1_RELAYS_DUT_BOOT]
            ):
                tentacle.switches.dut = True

                # The boot button has to be released before the device appears
                time.sleep(1.0)

            assert tentacle.tentacle_spec_base.mcu_usb_id is not None
            udev_filter = udev_filter_application_mode(
                usb_location=tentacle.infra.usb_location_dut,
                usb_id=tentacle.tentacle_spec_base.mcu_usb_id.boot,
            )

            return guard.expect_event(
                udev_filter=udev_filter,
                text_where=tentacle.dut.label,
                text_expect="Expect mcu to become visible on udev after power on",
                timeout_s=6.0,
            )

    @typing.override
    def flash(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
        directory_logs: pathlib.Path,
        firmware_spec: FirmwareSpecBase,
    ) -> None:
        assert isinstance(tentacle, TentacleBase)
        assert isinstance(udev, UdevPoller)
        assert isinstance(directory_logs, pathlib.Path)
        assert isinstance(firmware_spec, FirmwareSpecBase)
        assert tentacle.dut is not None

        if tentacle.tentacle_spec_base.mcu_usb_id is not None:
            # The boards vender/product is defined
            # We powercycle the board and set the boot button
            event = self.enter_boot_mode(tentacle=tentacle, udev=udev)
            assert isinstance(event, UdevApplicationModeEvent)
            tty = event.tty
        else:
            # The boards vender/product is NOT defined
            # We just flash the board without pressing the boot button
            assert tentacle.dut.mp_remote_is_initialized
            tty = tentacle.dut.mp_remote.close()
            assert tty is not None

        filename_dfu = firmware_spec.filename
        # Corresponds to `dabao-serial-flash`
        args = [
            sys.executable,
            "-m",
            "serial_flash",
            tty,
            *tentacle.tentacle_spec_base.programmer_args,
            str(filename_dfu),
        ]

        subprocess_run(
            args=args,
            cwd=directory_logs,
            logfile=directory_logs / FILENAME_FLASHING,
            timeout_s=60.0,
        )
