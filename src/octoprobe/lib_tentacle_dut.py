from __future__ import annotations

import logging
import os
import pathlib
import time
import typing

from mpremote.transport_serial import TransportError  # type: ignore

from octoprobe.lib_mpremote import ExceptionCmdFailed

from .lib_mpremote import MpRemote
from .util_baseclasses import OctoprobeTestException, VersionMismatchException
from .util_constants import TAG_MCU, TAG_PROGRAMMER
from .util_dut_programmers import dut_programmer_factory
from .util_firmware_spec import FirmwareDownloadSpec, FirmwareSpecBase
from .util_pyudev import UdevPoller, UdevTimeoutException

logger = logging.getLogger(__name__)

if typing.TYPE_CHECKING:
    from .lib_tentacle import TentacleBase

VERSION_IMPLEMENTATION_SEPARATOR = ";"


class TentacleDut:
    """
    The DUT side of a tentacle PCB.
    Only valid if the DUT contains a MCU.

    * Allows to program the MCU
    * Allows to run micropython code on the MCU.
    """

    def __init__(self, label: str, tentacle: TentacleBase) -> None:
        # pylint: disable=import-outside-toplevel
        from .lib_tentacle import TentacleBase
        from .util_dut_mcu import dut_mcu_factory

        assert isinstance(label, str)
        assert isinstance(tentacle, TentacleBase)

        self._tentacle = tentacle

        self.label = label
        self._mp_remote: MpRemote | None = None
        self.dut_mcu = dut_mcu_factory(tags=tentacle.tentacle_spec_base.tags)
        self.dut_programmer = dut_programmer_factory(
            tags=tentacle.tentacle_spec_base.tags
        )
        self.dut_flashed_variant_normalized: str = "not flashed yet"

        # Validate consistency
        # for tag in TAG_MCU, TAG_BOARDS, TAG_PROGRAMMER:
        for tag in TAG_MCU, TAG_PROGRAMMER:
            tentacle.tentacle_spec_base.get_tag_mandatory(tag)

    @property
    def mp_remote(self) -> MpRemote:
        if self._mp_remote is None:
            print("Expect self._mp_remote not to be None")
        assert self._mp_remote is not None
        return self._mp_remote

    @property
    def mp_remote_is_initialized(self) -> bool:
        return self._mp_remote is not None

    def get_tty(self) -> str:
        """
        Returns the tty (/dev/ttyACM1).
        Frees the tty by calling: self.mp_remote_close()
        """
        tty = self.mp_remote.state.transport.device_name
        assert isinstance(tty, str), tty
        self.mp_remote_close()
        return tty

    def mp_remote_close(self) -> None:
        """
        Return the serial port which was closed.
        Errors will be silently ignored.
        """
        if self._mp_remote is None:
            return
        try:
            self._mp_remote.close()
        except OSError as e:
            logger.debug(f"{self.label}: mp_remote.close() raised {e!r}")
        finally:
            self._mp_remote = None

    def init_mp_remote_dut(self, tty: str) -> None:
        if self._mp_remote is not None:
            logger.debug(
                f"{self.label}: init_mp_remote_dut(): mp_remote was still connected...!"
            )
            # self.mp_remote_close()
            return
        self._mp_remote = MpRemote(tty=tty, label=self.label)

    def boot_and_init_mp_remote_dut(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> None:
        """
        Eventually, self._mp_remote will be initialized
        """
        # pylint: disable=import-outside-toplevel
        from .lib_tentacle import TentacleBase

        assert isinstance(tentacle, TentacleBase)
        tty = self.dut_mcu.application_mode_power_up(tentacle=tentacle, udev=udev)
        self.application_mode_power_up_delay()
        self.init_mp_remote_dut(tty=tty)

    def dut_installed_firmware_full_version_text(self) -> str:
        """
        Example:
        >>> import sys
        >>> sys.version
        '3.4.0; MicroPython v1.20.0 on 2023-04-26'
        >>> sys.implementation._machine
        'Raspberry Pi Pico2 with RP2350-RISCV'

        Will return both strings with a ',' inbetween.
        """
        assert self.mp_remote is not None
        cmd = f"""
import sys
l = []
try:
    l.append(sys.implementation._build)
except AttributeError:
    pass
l.append(sys.version)
l.append(sys.implementation._build)
print('{VERSION_IMPLEMENTATION_SEPARATOR}'.join(l))
        """
        version_implementation = self.mp_remote.exec_raw(cmd=cmd, timeout=2)
        return version_implementation.strip()

    def is_dut_required_firmware_already_installed(
        self,
        udev: UdevPoller,
        firmware_spec: FirmwareSpecBase,
        exception_text: str | None = None,
    ) -> bool:
        assert isinstance(firmware_spec, FirmwareSpecBase)
        assert isinstance(exception_text, str | None)

        if firmware_spec.requires_flashing:
            return False

        # TODO: Should the two following lines go into one method: 'boot_and_init_mp_remote_dut_if_xxx()'?
        if self._mp_remote is None:
            self.boot_and_init_mp_remote_dut(tentacle=self._tentacle, udev=udev)

        installed_full_version = self.dut_installed_firmware_full_version_text()
        logger.info(f"{self.label}: Version installed: {installed_full_version}")
        versions_equal = (
            firmware_spec.micropython_full_version_text == installed_full_version
        )
        if exception_text is not None:
            if not versions_equal:
                raise VersionMismatchException(
                    msg=exception_text,
                    version_expected=firmware_spec.micropython_full_version_text,
                    version_installed=installed_full_version,
                )
        return versions_equal

    def is_dut_required_firmware_already_installed_with_retries(
        self,
        udev: UdevPoller,
        firmware_spec: FirmwareSpecBase,
        exception_text: str | None = None,
        max_attempts: int = 2,
    ) -> bool:
        """
        Same as 'is_dut_required_firmware_already_installed()' but retries
        if the DUT could not be accessed (for example 'could not enter raw repl').

        Before every retry, mp_remote is closed: This forces a powercycle
        and reconnect of the DUT.

        A 'VersionMismatchException' is NOT retried.
        """
        assert max_attempts >= 1
        for attempt in range(1, max_attempts + 1):
            try:
                return self.is_dut_required_firmware_already_installed(
                    udev=udev,
                    firmware_spec=firmware_spec,
                    exception_text=exception_text,
                )
            except (UdevTimeoutException, TransportError) as e:
                self.mp_remote_close()
                if attempt >= max_attempts:
                    raise
                logger.warning(
                    f"{self.label}: Attempt {attempt}({max_attempts}) to read firmware version failed: {e!r}. Retrying..."
                )
        raise AssertionError("Unreachable")

    def application_mode_power_up_delay(self) -> None:
        power_on_delay_s = self._tentacle.tentacle_spec_base.power_on_delay_s
        if power_on_delay_s is not None:
            logger.debug(
                f"application_mode_power_up_delay(): time.sleep({power_on_delay_s=})"
            )
            time.sleep(power_on_delay_s)

    def flash_dut_picotool(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
        firmware_url: str,
        directory_logs: pathlib.Path,
    ) -> None:
        """
        This assumes the relay 1 controls the powermode
        """
        # pylint: disable=import-outside-toplevel
        from .lib_tentacle import TentacleBase
        from .util_mcu_pico import DutProgrammerPicotool, picotool_flash

        assert isinstance(tentacle, TentacleBase)
        assert isinstance(udev, UdevPoller)
        assert isinstance(firmware_url, str)
        assert isinstance(directory_logs, pathlib.Path)

        firmware = FirmwareDownloadSpec.file_or_http_download(url=firmware_url)

        if not firmware.is_file():
            logger.error(f"Firmware does not exist: {firmware}")
            return

        programmer = DutProgrammerPicotool()
        event = programmer.enter_boot_mode(tentacle=tentacle, udev=udev)
        picotool_flash(
            event=event,
            directory_logs=directory_logs,
            filename_firmware=firmware,
        )
        return

    def flash_dut_micropython(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
        directory_logs: pathlib.Path,
        firmware_spec: FirmwareSpecBase,
    ) -> None:
        """
        Will flash the firmware if it is not already flashed.

        Eventually self._mp_remote will be initialized
        """
        # pylint: disable=import-outside-toplevel
        from .lib_tentacle import TentacleBase

        assert isinstance(tentacle, TentacleBase)
        assert isinstance(udev, UdevPoller)
        assert isinstance(directory_logs, pathlib.Path)
        assert isinstance(firmware_spec, FirmwareSpecBase)

        try:
            # self.boot_and_init_mp_remote_dut(tentacle=tentacle, udev=udev)
            if not firmware_spec.do_flash:
                return

            if tentacle.tentacle_state.flash_force:
                logger.info(
                    f"{self.label}: '--flash-force' was choosen so we require flashing!"
                )
            else:
                if firmware_spec.requires_flashing:
                    logger.info(
                        f"{self.label}: Firmware spec requires flashing '{firmware_spec.board_variant.name_normalized}'!"
                    )
                else:
                    if self.is_dut_required_firmware_already_installed_with_retries(
                        udev=udev,
                        firmware_spec=firmware_spec,
                    ):
                        logger.info(f"{self.label}: Firmware is already installed")
                        self.filesystem_heal()
                        return

        except (UdevTimeoutException, TransportError) as e:
            logger.warning(f"{self.label}: Seems to have NO firmware installed: {e!r}")

        with tentacle.active_led_on:
            logger.info(
                f"{self.label}: About to flash '{firmware_spec.board_variant.name_normalized}'!"
            )
            try:
                if firmware_spec.do_flash:
                    self.dut_programmer.flash(
                        tentacle=tentacle,
                        udev=udev,
                        directory_logs=directory_logs,
                        firmware_spec=firmware_spec,
                    )
            except UdevTimeoutException as e:
                msg = f"Failed to flash the firmware. Is USB connected? {e!r}"
                logger.warning(f"{self.label}: {msg}")
                raise OctoprobeTestException(msg) from e

            def verify_firmware_version() -> None:
                """
                return if success
                else: exception
                """
                logger.debug(f"{self.label}: Successfully flashed. Powercycling...")

                tty = self.dut_mcu.application_mode_power_up(
                    tentacle=tentacle,
                    udev=udev,
                )

                logger.debug(
                    f"{self.label}: Successfully flashed: tty={tty}. Connect mpremote..."
                )
                self.application_mode_power_up_delay()
                self._mp_remote = MpRemote(tty=tty, label=self.label)
                logger.debug(
                    f"{self.label}: Successfully flashed: tty={tty}. Verify firmware version..."
                )
                self.is_dut_required_firmware_already_installed_with_retries(
                    udev=udev,
                    firmware_spec=firmware_spec,
                    exception_text=f"{self.label}: After installing {firmware_spec.filename}",
                )
                tentacle.tentacle_state.last_firmware_flashed = firmware_spec
                self.dut_flashed_variant_normalized = (
                    firmware_spec.board_variant.name_normalized
                )

            verify_firmware_version()
            self.filesystem_heal()

        # flashing was successful!
        tentacle.tentacle_state.flash_force = False

    def filesystem_heal(self) -> None:
        """
        Repair the filesystem of the DUT if it is corrupt.
        Only implemented for some MCUs, see 'DutMcu.filesystem_heal()'.
        """
        self.dut_mcu.filesystem_heal(mp_remote=self.mp_remote, label=self.label)

    def dut_power_cycle(self, udev: UdevPoller) -> None:
        self._tentacle.power_dut_off_and_wait()
        self._tentacle.dut_boot_and_init_mp_remote(udev=udev)

    def inspection_exit(self) -> typing.NoReturn:
        msg = "Exiting without cleanup. "
        if (self._mp_remote is None) or (self._mp_remote.state.transport is None):
            msg += "mp_remote is not initialized and the serial port not known"
        else:
            msg += (
                "You may now take over the MCU on port="
                + self.mp_remote.state.transport.serial.port
            )

        logger.warning(msg)
        os._exit(42)

    def mpremote_success(self, cmd: str) -> bool:
        """
        Return True if 'cmd' succeeds
        """
        try:
            _ret = self.mp_remote.exec_raw2_unwrapped(cmd)
            return True
        except ExceptionCmdFailed as e:
            msg = f"{self.label}: '{cmd}: {e}"
            logger.debug(msg)
            return False
