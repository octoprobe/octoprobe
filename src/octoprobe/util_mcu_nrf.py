"""
This file implements generic logic for all NRF boards
"""

import logging
import pathlib
import subprocess
import sys
import time
import typing

from .lib_tentacle import TentacleBase
from .util_baseclasses import (
    BootApplicationUsbID,
    OctoprobeTestException,
    UsbID,
)
from .util_dut_programmer_abc import DutProgrammerABC, enter_boot_mode_double_tap
from .util_firmware_spec import FirmwareBuildSpec, FirmwareSpecBase
from .util_mcu import (
    FILENAME_FLASHING,
    UdevApplicationModeEvent,
)
from .util_pyudev import UdevEventBase, UdevPoller
from .util_subprocess import subprocess_run

logger = logging.getLogger(__name__)

ARDUINO_NANO_33_USB_ID = BootApplicationUsbID(
    boot=UsbID(0x2341, 0x005A),
    application=UsbID(0x2341, 0x025A),
)
SEEED_XIAO_NRF52_USB_ID = BootApplicationUsbID(
    # The bootloader and micropython use the same USB ID!
    boot=UsbID(0x2886, 0x0045),
    application=UsbID(0x2886, 0x0045),
)


class DutProgrammerBossac(DutProgrammerABC):
    LABEL = "bossac"

    def enter_boot_mode(
        self, tentacle: TentacleBase, udev: UdevPoller
    ) -> UdevEventBase:
        """
        https://micropython.org/download/ARDUINO_NANO_33_BLE_SENSE/
        Double tap the reset button to enter the bootloader...
        """
        tentacle.dut.mp_remote_close()

        time.sleep(0.5)  # Ok: 5.0, 1.0, 0.5, 0.2 Wrong: 0.1

        return enter_boot_mode_double_tap(
            tentacle=tentacle,
            udev=udev,
            durations_ms=[500, 100, 100],
            timeout_s=3.0,
        )

    def flash(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
        directory_logs: pathlib.Path,
        firmware_spec: FirmwareSpecBase,
    ) -> None:
        """ """
        assert isinstance(tentacle, TentacleBase)
        assert isinstance(directory_logs, pathlib.Path)
        assert isinstance(firmware_spec, FirmwareBuildSpec)
        assert tentacle.dut is not None

        event = self.enter_boot_mode(tentacle=tentacle, udev=udev)
        assert isinstance(event, UdevApplicationModeEvent)
        # Give some time for the device to settle after entering boot mode
        time.sleep(1.0)
        filename_dfu = firmware_spec.filename
        # See: https://micropython.org/download/ARDUINO_NANO_33_BLE_SENSE/
        args = [
            "bossac",
            "--erase",
            "--write",
            *tentacle.tentacle_spec_base.programmer_args,
            "--port",
            event.tty,
            "--info",
            # "--debug",
            "--usb-port",
            "--reset",
            str(filename_dfu),
        ]
        subprocess_run(
            args=args,
            cwd=directory_logs,
            logfile=directory_logs / FILENAME_FLASHING,
            timeout_s=60.0,
        )


class DutProgrammerAdafruitNrfutil(DutProgrammerABC):
    """
    Boards with the Adafruit nRF52 bootloader, for example SEEED_XIAO_NRF52.

    See: https://github.com/adafruit/Adafruit_nRF52_Bootloader
    See: https://github.com/adafruit/Adafruit_nRF52_nrfutil

    'programmer_args' are passed to 'adafruit-nrfutil dfu genpkg'.
    """

    LABEL = "adafruit-nrfutil"
    TEXT_SUCCESS = "Device programmed."
    ATTEMPTS = 3
    FLASH_TIMEOUT_S = 45.0
    """
    Flashing takes about 17s.
    'adafruit-nrfutil' hangs forever if the bootloader stops responding. This happens sporadically.
    """
    BOOTLOADER_SETTLE_S = 5.0
    """
    The bootloader also exposes a USB drive, which linux attaches after about 2s.
    Flashing stalled when it was started after 1s:
    'Timed out waiting for acknowledgement from device'
    """

    @typing.override
    def enter_boot_mode(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> UdevEventBase:
        tentacle.dut.mp_remote_close()
        tentacle.power_dut_off_and_wait()

        return enter_boot_mode_double_tap(
            tentacle=tentacle,
            udev=udev,
            durations_ms=[500, 100, 100],  # Pulse ok: 50, 100, 200
            timeout_s=5.0,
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
        assert isinstance(directory_logs, pathlib.Path)
        assert isinstance(firmware_spec, FirmwareBuildSpec)
        assert tentacle.dut is not None

        args_nrfutil = [sys.executable, "-m", "nordicsemi", "dfu"]
        filename_package = directory_logs / "firmware_dfu.zip"
        logfile = directory_logs / FILENAME_FLASHING
        subprocess_run(
            args=[
                *args_nrfutil,
                "genpkg",
                *tentacle.tentacle_spec_base.programmer_args,
                "--application",
                str(firmware_spec.filename),
                str(filename_package),
            ],
            cwd=directory_logs,
            logfile=logfile.with_stem(f"{logfile.stem}_genpkg"),
            timeout_s=20.0,
        )

        for attempt in range(1, self.ATTEMPTS + 1):
            event = self.enter_boot_mode(tentacle=tentacle, udev=udev)
            assert isinstance(event, UdevApplicationModeEvent)
            time.sleep(self.BOOTLOADER_SETTLE_S)
            # A separate logfile for every attempt: The reason of a failure must not be overwritten.
            logfile_attempt = logfile.with_stem(f"{logfile.stem}_attempt{attempt}")
            try:
                subprocess_run(
                    args=[
                        *args_nrfutil,
                        "serial",
                        "--package",
                        str(filename_package),
                        "--port",
                        event.tty,
                        "--baudrate",
                        "115200",
                        "--singlebank",
                    ],
                    cwd=directory_logs,
                    logfile=logfile_attempt,
                    timeout_s=self.FLASH_TIMEOUT_S,
                )
            except subprocess.TimeoutExpired:
                # The bootloader survives: Powercycle and try again.
                logger.warning(f"{tentacle.dut.label}: Flashing timed out")
            output = logfile_attempt.read_text()
            # The last attempt is also available using the common filename
            logfile.write_text(output)
            # 'adafruit-nrfutil' returns 0 even if flashing failed!
            if self.TEXT_SUCCESS in output:
                return
            logger.warning(
                f"{tentacle.dut.label}: Flashing failed: Attempt {attempt}({self.ATTEMPTS}): {logfile_attempt}"
            )

        raise OctoprobeTestException(
            f"{tentacle.dut.label}: Flashing failed: '{self.TEXT_SUCCESS}' not found in: {directory_logs}/{logfile.stem}_attempt*{logfile.suffix}"
        )
