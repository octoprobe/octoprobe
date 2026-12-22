from __future__ import annotations

import abc
import logging
import typing

from .lib_tentacle import TentacleBase
from .util_baseclasses import PropertyString
from .util_constants import TAG_MCU
from .util_mcu import UdevApplicationModeEvent, udev_filter_application_mode
from .util_pyudev import UdevPoller

if typing.TYPE_CHECKING:
    from .lib_mpremote import MpRemote

logger = logging.getLogger(__name__)


class DutMcu(abc.ABC):
    config_intf_application: str | None = None
    """
    The usb interface of the REPL tty in application mode.
    None: The DUT exposes only one tty.
    """

    @abc.abstractmethod
    def application_mode_power_up(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> str:
        """
        Power up and wait for udev-event.
        Return tty of pybard
        """

    def filesystem_heal(self, mp_remote: MpRemote, label: str) -> None:
        """
        Called after the firmware version has been verified.
        Repairs the filesystem of the DUT if it is corrupt.

        Default: Do nothing.
        """
        return


class DutMicropythonALIF(DutMcu):
    # cdc_acm 3-4.3.3:1.0: ttyACM17: USB ACM device (SE: flashing)
    # cdc_acm 3-4.3.3:1.2: ttyACM18: USB ACM device (REPL)
    config_intf_application = "1.2"

    def application_mode_power_up(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
        trap_device_number0: int = 0,
    ) -> str:
        """
        Power up and wait for udev-event.
        Return tty of pybard
        """
        assert isinstance(tentacle, TentacleBase)
        assert isinstance(trap_device_number0, int)
        assert tentacle.dut is not None

        tentacle.power_dut_off_and_wait()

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
                usb_location=tentacle.infra.usb_location_dut,
                usb_id=tentacle.tentacle_spec_base.mcu_usb_id.application,
                config_intf=self.config_intf_application,
            )
            event = guard.expect_event(
                udev_filter=udev_filter,
                text_where=tentacle.dut.label,
                text_expect="Expect mcu to become visible on udev after power on",
                timeout_s=3.0,
            )

        assert isinstance(event, UdevApplicationModeEvent)
        tty = event.tty
        assert isinstance(tty, str)
        return tty


class DutMicropythonSTM32(DutMcu):
    def application_mode_power_up(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> str:
        """
        Power up and wait for udev-event.
        Return tty of pybard
        """
        assert isinstance(tentacle, TentacleBase)
        assert tentacle.dut is not None

        tentacle.power_dut_off_and_wait()

        with udev.guard as guard:
            tentacle.switches.dut = True

            assert tentacle.tentacle_spec_base.mcu_usb_id is not None
            udev_filter = udev_filter_application_mode(
                usb_location=tentacle.infra.usb_location_dut,
                usb_id=tentacle.tentacle_spec_base.mcu_usb_id.application,
            )
            event = guard.expect_event(
                udev_filter=udev_filter,
                text_where=tentacle.dut.label,
                text_expect="Expect STM32 to become visible on udev after DfuUtil programming",
                timeout_s=3.0,
            )

        assert isinstance(event, UdevApplicationModeEvent)
        tty = event.tty
        assert isinstance(tty, str)
        return tty


_RP2_FILESYSTEM_CHECK = """
import os
def _fs_check():
    buf = bytearray(1024)
    stack = ['/']
    n = 0
    while stack:
        d = stack.pop()
        for e in os.ilistdir(d):
            name, typ = e[0], e[1]
            if (not name) or ('/' in name):
                raise OSError('bogus entry %r in %r' % (name, d))
            n += 1
            if n > 2000:
                raise OSError('too many entries')
            p = d.rstrip('/') + '/' + name
            if typ == 0x4000:
                stack.append(p)
            else:
                with open(p, 'rb') as f:
                    while f.readinto(buf):
                        pass
    return n
try:
    print('FS_OK', _fs_check())
except Exception as e:
    print('FS_CORRUPT', repr(e))
del _fs_check
"""

_RP2_FILESYSTEM_FORMAT = """
import os, vfs, rp2
os.chdir('/')
vfs.umount('/')
bdev = rp2.Flash()
vfs.VfsLfs2.mkfs(bdev, progsize=256)
vfs.mount(vfs.VfsLfs2(bdev, progsize=256), '/')
del bdev
"""


class DutMicropythonPico(DutMcu):
    def filesystem_heal(self, mp_remote: MpRemote, label: str) -> None:
        """
        The littlefs filesystem of RPI_PICO_W got corrupted several times
        ('OSError: 84' = LFS_ERR_CORRUPT): The cause is still unknown.
        Every following test failed, for example in 'mip install unittest'.

        Self-healing: Walk the filesystem: list every directory and read every file.
        If this fails: Reformat the filesystem (like 'ports/rp2/modules/_boot.py' does).
        The tests copy the files they need ('mip install', certificates) anyway.

        Only reformat if corrupt:
        * The WARNING in the log shows how often this happens.
        * No flash wear on healthy filesystems.
        """
        output = mp_remote.exec_raw(cmd=_RP2_FILESYSTEM_CHECK, timeout=30)
        if "FS_OK" in output:
            logger.info(f"{label}: Filesystem check: {output.strip()}")
            return

        logger.warning(
            f"{label}: Filesystem is corrupt: {output.strip()}. Reformatting the filesystem (self-healing)!"
        )
        mp_remote.exec_raw(cmd=_RP2_FILESYSTEM_FORMAT, timeout=30)

        output = mp_remote.exec_raw(cmd=_RP2_FILESYSTEM_CHECK, timeout=30)
        if "FS_OK" not in output:
            raise OSError(
                f"{label}: Filesystem still corrupt after reformatting: {output.strip()}"
            )
        logger.info(f"{label}: Filesystem reformatted successfully (self-healing).")

    def application_mode_power_up(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> str:
        """
        Power up and wait for udev-event.
        Return tty of pybard
        """
        assert isinstance(tentacle, TentacleBase)
        assert tentacle.dut is not None

        tentacle.power_dut_off_and_wait()

        with udev.guard as guard:
            tentacle.switches.dut = True

            assert tentacle.tentacle_spec_base.mcu_usb_id is not None
            udev_filter = udev_filter_application_mode(
                usb_location=tentacle.infra.usb_location_dut
            )

            event = guard.expect_event(
                udev_filter=udev_filter,
                text_where=tentacle.dut.label,
                text_expect="Expect RP2 to become visible",
                timeout_s=5.0,
            )

        assert isinstance(event, UdevApplicationModeEvent)
        tty = event.tty
        assert isinstance(tty, str)
        return tty


class DutMicropythonEsp8266(DutMcu):
    def application_mode_power_up(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> str:
        """
        Power up and wait for udev-event.
        Return tty of pybard
        """
        assert isinstance(tentacle, TentacleBase)
        assert tentacle.dut is not None

        tentacle.power_dut_off_and_wait()

        with udev.guard as guard:
            tentacle.switches.dut = True

            assert tentacle.tentacle_spec_base.mcu_usb_id is None
            udev_filter = udev_filter_application_mode(
                usb_location=tentacle.infra.usb_location_dut
            )

            event = guard.expect_event(
                udev_filter=udev_filter,
                text_where=tentacle.dut.label,
                text_expect="Expect ESP8266 to become visible",
                timeout_s=3.0,
            )

        assert isinstance(event, UdevApplicationModeEvent)
        tty = event.tty
        assert isinstance(tty, str)
        return tty


class DutMicropythonEsp32(DutMcu):
    def application_mode_power_up(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> str:
        """
        Power up and wait for udev-event.
        Return tty of pybard
        """
        assert isinstance(tentacle, TentacleBase)
        assert tentacle.dut is not None

        tentacle.power_dut_off_and_wait()

        with udev.guard as guard:
            tentacle.switches.dut = True

            mcu_usb_id = tentacle.tentacle_spec_base.mcu_usb_id
            udev_filter = udev_filter_application_mode(
                usb_location=tentacle.infra.usb_location_dut,
                usb_id=None if mcu_usb_id is None else mcu_usb_id.application,
            )

            event = guard.expect_event(
                udev_filter=udev_filter,
                text_where=tentacle.dut.label,
                text_expect="Expect ESP32/ESP32_Cx/ESP32_Sx to become visible",
                timeout_s=6.0,
            )

        assert isinstance(event, UdevApplicationModeEvent)
        tty = event.tty
        assert isinstance(tty, str)
        return tty


class DutMicropythonNrf(DutMcu):
    def application_mode_power_up(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> str:
        """
        Power up and wait for udev-event.
        Return tty of nrf
        """
        assert isinstance(tentacle, TentacleBase)
        assert tentacle.dut is not None

        tentacle.power_dut_off_and_wait()

        with udev.guard as guard:
            tentacle.switches.dut = True

            assert tentacle.tentacle_spec_base.mcu_usb_id is not None
            udev_filter = udev_filter_application_mode(
                usb_location=tentacle.infra.usb_location_dut,
                usb_id=tentacle.tentacle_spec_base.mcu_usb_id.application,
            )

            event = guard.expect_event(
                udev_filter=udev_filter,
                text_where=tentacle.dut.label,
                text_expect="Expect NRF to become visible",
                timeout_s=3.0,
            )

        assert isinstance(event, UdevApplicationModeEvent)
        tty = event.tty
        assert isinstance(tty, str)
        return tty


class DutMicropythonMimxrt(DutMcu):
    def application_mode_power_up(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> str:
        """
        Power up and wait for udev-event.
        Return tty of nrf
        """
        assert isinstance(tentacle, TentacleBase)
        assert tentacle.dut is not None
        assert tentacle.tentacle_spec_base.mcu_usb_id is not None

        tentacle.power_dut_off_and_wait()

        with udev.guard as guard:
            tentacle.switches.dut = True

            udev_filter = udev_filter_application_mode(
                usb_location=tentacle.infra.usb_location_dut,
                usb_id=tentacle.tentacle_spec_base.mcu_usb_id.application,
            )

            event = guard.expect_event(
                udev_filter=udev_filter,
                text_where=tentacle.dut.label,
                text_expect="Expect Mimxrt to become visible",
                timeout_s=3.0,
            )

        assert isinstance(event, UdevApplicationModeEvent)
        tty = event.tty
        assert isinstance(tty, str)
        return tty


class DutMicropythonSamd(DutMcu):
    def application_mode_power_up(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> str:
        """
        Power up and wait for udev-event.
        Return tty of nrf
        """
        assert isinstance(tentacle, TentacleBase)
        assert tentacle.dut is not None
        assert tentacle.tentacle_spec_base.mcu_usb_id is not None

        tentacle.power_dut_off_and_wait()

        with udev.guard as guard:
            tentacle.switches.dut = True

            udev_filter = udev_filter_application_mode(
                usb_location=tentacle.infra.usb_location_dut,
                usb_id=tentacle.tentacle_spec_base.mcu_usb_id.application,
            )

            event = guard.expect_event(
                udev_filter=udev_filter,
                text_where=tentacle.dut.label,
                text_expect="Expect Samd to become visible",
                timeout_s=3.0,
            )

        assert isinstance(event, UdevApplicationModeEvent)
        tty = event.tty
        assert isinstance(tty, str)
        return tty


class DutMicropythonPsocEdge(DutMcu):
    """
    Infineon PSOC Edge (port 'psoc-edge').
    The REPL tty is the KitProg3 USB-UART bridge: It does not depend on the firmware.
    """

    def application_mode_power_up(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> str:
        # pylint: disable=import-outside-toplevel
        from .util_mcu_psoc_edge import kitprog3_power_up

        assert isinstance(tentacle, TentacleBase)
        assert tentacle.dut is not None

        event = kitprog3_power_up(tentacle=tentacle, udev=udev)
        return event.tty


def dut_mcu_factory(tags: str) -> DutMcu:
    """
    Example 'tags': mcu=stm32,programmer=picotool,xy=5
    """
    mcu = PropertyString(tags).get_tag_mandatory(TAG_MCU)
    if mcu == "alif":
        return DutMicropythonALIF()
    if mcu == "stm32":
        return DutMicropythonSTM32()
    if mcu == "rp2":
        return DutMicropythonPico()
    if mcu == "esp8266":
        return DutMicropythonEsp8266()
    if mcu == "esp32":
        return DutMicropythonEsp32()
    if mcu == "nrf":
        return DutMicropythonNrf()
    if mcu == "mimxrt":
        return DutMicropythonMimxrt()
    if mcu == "samd":
        return DutMicropythonSamd()
    if mcu == "psoc-edge":
        return DutMicropythonPsocEdge()
    raise ValueError(f"Unknown '{mcu}' in '{tags}'!")
