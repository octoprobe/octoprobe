"""
This file implements generic logic for all NRF boards
"""

import logging
import pathlib
import subprocess
import sys
import time
import typing

import serial

from .lib_tentacle import TentacleBase
from .util_baseclasses import (
    BootApplicationUsbID,
    OctoprobeTestException,
    UsbID,
)
from .util_dut_programmer_abc import DutProgrammerABC, IDX1_RELAYS_DUT_BOOT
from .util_firmware_spec import FirmwareBuildSpec, FirmwareSpecBase
from .util_mcu import (
    FILENAME_FLASHING,
    UdevApplicationModeEvent,
    udev_filter_application_mode,
)
from .util_pyudev import UdevEventBase, UdevPoller, UdevTimeoutException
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

        with tentacle.infra.mcu_infra.relays_ctx(
            "Press boot button", relays_close=[IDX1_RELAYS_DUT_BOOT]
        ):
            tentacle.switches.dut = True

            with udev.guard as guard:
                # Now double tab. If the device is in application mode, this will bring it into boot mode.
                wait_ms = 500
                pulse_ms = 100
                tentacle.infra.mcu_infra.relays_pulse(
                    relays=IDX1_RELAYS_DUT_BOOT,
                    initial_closed=True,
                    durations_ms=[
                        wait_ms,
                        pulse_ms,
                        pulse_ms,
                        # pulse_ms,
                        # pulse_ms,
                    ],
                )

                assert tentacle.tentacle_spec_base.mcu_usb_id is not None
                udev_filter = udev_filter_application_mode(
                    usb_id=tentacle.tentacle_spec_base.mcu_usb_id.boot,
                    usb_location=tentacle.infra.usb_location_dut,
                )

                return guard.expect_event(
                    udev_filter=udev_filter,
                    text_where=tentacle.dut.label,
                    text_expect="Expect mcu to become visible on udev after power on",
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
        """
        RESET is not wired to a relay: Opening the tty with 1200 baud starts the bootloader.

        This requires a running application (micropython or circuitpython).
        If the application is broken: Double tap the reset button on the board.
        """
        assert tentacle.tentacle_spec_base.mcu_usb_id is not None
        tentacle.dut.mp_remote_close()
        tentacle.power_dut_off_and_wait()

        with udev.guard as guard:
            tentacle.switches.dut = True
            event = guard.expect_event(
                udev_filter=udev_filter_application_mode(
                    usb_id=tentacle.tentacle_spec_base.mcu_usb_id.application,
                    usb_location=tentacle.infra.usb_location_dut,
                ),
                text_where=tentacle.dut.label,
                text_expect="Expect mcu to become visible on udev after power on",
                timeout_s=5.0,
            )
        assert isinstance(event, UdevApplicationModeEvent)
        # Give some time for the application to boot
        time.sleep(1.0)

        with udev.guard as guard:
            try:
                with serial.Serial(event.tty, baudrate=1200) as tty:
                    tty.dtr = False
            except OSError as e:
                # The device may disconnect before the tty is closed
                logger.debug(f"{tentacle.dut.label}: 1200 baud touch: {e!r}")

            try:
                return guard.expect_event(
                    udev_filter=udev_filter_application_mode(
                        usb_id=tentacle.tentacle_spec_base.mcu_usb_id.boot,
                        usb_location=tentacle.infra.usb_location_dut,
                    ),
                    text_where=tentacle.dut.label,
                    text_expect="Expect bootloader to become visible on udev after 1200 baud touch",
                    timeout_s=5.0,
                )
            except UdevTimeoutException:
                # Without a valid application, the bootloader is started on power on.
                logger.warning(
                    f"{tentacle.dut.label}: No reaction to 1200 baud touch: Assume that the bootloader is already running."
                )
                return event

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
                    logfile=logfile,
                    timeout_s=self.FLASH_TIMEOUT_S,
                )
            except subprocess.TimeoutExpired:
                # The bootloader survives: Powercycle and try again.
                logger.warning(f"{tentacle.dut.label}: Flashing timed out")
            # 'adafruit-nrfutil' returns 0 even if flashing failed!
            if self.TEXT_SUCCESS in logfile.read_text():
                return
            logger.warning(
                f"{tentacle.dut.label}: Flashing failed: Attempt {attempt}({self.ATTEMPTS}): {logfile}"
            )

        raise OctoprobeTestException(
            f"{tentacle.dut.label}: Flashing failed: '{self.TEXT_SUCCESS}' not found in: {logfile}"
        )
