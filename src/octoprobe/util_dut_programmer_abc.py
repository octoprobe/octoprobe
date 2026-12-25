from __future__ import annotations

import abc
import logging
import pathlib
import typing

from .util_firmware_spec import FirmwareSpecBase
from .util_mcu import udev_filter_application_mode
from .util_pyudev import UdevEventBase, UdevPoller

if typing.TYPE_CHECKING:
    from .lib_tentacle import TentacleBase


logger = logging.getLogger(__name__)


IDX1_RELAYS_DUT_BOOT = 1


def enter_boot_mode_double_tap(
    *,
    tentacle: TentacleBase,
    udev: UdevPoller,
    durations_ms: list[int],
    timeout_s: float,
) -> UdevEventBase:
    """
    Double tap RESET (relay 1) to enter the bootloader.

    The DUT has to be powered off when calling this function.
    It is powered on while RESET is pressed: This does not depend on the installed firmware.

    durations_ms: Starting with RESET pressed: Wait for the duration, then toggle RESET.
      Example: [500, 100, 100]: 500ms pressed, 100ms released, 100ms pressed, released
    """
    assert tentacle.tentacle_spec_base.mcu_usb_id is not None

    with tentacle.infra.mcu_infra.relays_ctx(
        "Press reset button", relays_close=[IDX1_RELAYS_DUT_BOOT]
    ):
        tentacle.switches.dut = True

        with udev.guard as guard:
            tentacle.infra.mcu_infra.relays_pulse(
                relays=IDX1_RELAYS_DUT_BOOT,
                initial_closed=True,
                durations_ms=durations_ms,
            )

            return guard.expect_event(
                udev_filter=udev_filter_application_mode(
                    usb_id=tentacle.tentacle_spec_base.mcu_usb_id.boot,
                    usb_location=tentacle.infra.usb_location_dut,
                ),
                text_where=tentacle.dut.label,
                text_expect="Expect bootloader to become visible on udev after double tap of reset",
                timeout_s=timeout_s,
            )


class DutProgrammerABC(abc.ABC):
    LABEL = "dummy"

    @abc.abstractmethod
    def flash(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
        directory_logs: pathlib.Path,
        firmware_spec: FirmwareSpecBase,
    ) -> None: ...

    def enter_boot_mode(
        self,
        tentacle: TentacleBase,
        udev: UdevPoller,
    ) -> UdevEventBase:
        msg = f"{self.LABEL}: enter_boot_mode() is not supported"
        raise NotImplementedError(msg)
