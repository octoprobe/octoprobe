import json
import logging
import logging.config
import pathlib
import time

from .. import lib_usb2514B
from ..lib_tentacle_infra import TentacleInfra
from ..usb_tentacle.usb_constants import HwVersion, Switch
from ..usb_tentacle.usb_tentacle import UsbTentacle, UsbTentacles
from ..util_firmware_spec import FirmwareDownloadSpec
from ..util_pyudev import UdevPoller

logger = logging.getLogger(__name__)

DIRECTORY_OF_THIS_FILE = pathlib.Path(__file__).parent
FILENAME_LOGGING_JSON = DIRECTORY_OF_THIS_FILE / "commissioning_logging.json"
assert FILENAME_LOGGING_JSON.is_file()


def init_logging() -> None:
    logging.config.dictConfig(json.loads(FILENAME_LOGGING_JSON.read_text()))


def do_commissioning() -> None:
    """
    Listen for new tentacles (udev).
    Display connected tentacle.
    USB:
      * Toggle DUT Power
      * Toggle Error LED
      * Infra Boot: On
      * Infra Power: On
     Infra
      * Program Pico
      * Cycle Relays
      * Toggle DUT Boot
    """
    init_logging()

    firmware_spec = TentacleInfra.get_firmware_spec()
    firmware_spec.download()

    while True:
        c = Commissioning()
        try:
            with UdevPoller() as udev:
                c.do_flash_pico(udev=udev, firmware_spec=firmware_spec)
                while True:
                    c.do_commissioning()
        except Exception as e:
            logger.warning(e)
            time.sleep(1.0)


class MsgPeriod:
    def __init__(self) -> None:
        self._last_msg_s = 0.0

    @property
    def do_print(self) -> bool:
        duration_since_last_msg_s = time.monotonic() - self._last_msg_s
        if duration_since_last_msg_s > 10.0:
            self._last_msg_s = time.monotonic()
            return True
        return False


class Commissioning:
    def __init__(self) -> None:
        connected_tentacle = self._wait_for_connected_tentacle()
        self.tentacle_infra = TentacleInfra(
            "tentacle_to_commission",
            usb_tentacle=connected_tentacle,
        )
        logger.info(
            f"Tentacle detected at usb location: {connected_tentacle.tentacle_hub_location.short}"
        )
        time.sleep(1.0)

    def _wait_for_connected_tentacle(self) -> UsbTentacle:
        msg_period = MsgPeriod()

        while True:
            # actual_usb_topology = backend_query_lsusb.lsusb()
            usb_tentacles = UsbTentacles.query(poweron=False)

            if len(usb_tentacles) > 1:
                if msg_period.do_print:
                    logger.warning(
                        f"{len(usb_tentacles)} tentacles connected: Please connect exactly one tentacle!"
                    )
                time.sleep(0.5)
                continue
            if len(usb_tentacles) == 0:
                if msg_period.do_print:
                    logger.info(
                        f"{len(usb_tentacles)} tentacles connected: Please connect a tentacle!"
                    )
                time.sleep(0.5)
                continue
            return usb_tentacles[0]

    def do_flash_pico(
        self,
        udev: UdevPoller,
        firmware_spec: FirmwareDownloadSpec,
    ) -> None:
        assert isinstance(udev, UdevPoller)
        assert isinstance(firmware_spec, FirmwareDownloadSpec)

        self.tentacle_infra.flash(
            udev=udev,
            filename_firmware=firmware_spec.filename,
            directory_test=pathlib.Path("/tmp"),
            usb_location=self.tentacle_infra.usb_location_infra,
        )
        self.tentacle_infra.verify_micropython_version(firmware_spec=firmware_spec)

        self._flash_hub_eeprom()

        self._show_instructions()

    def _flash_hub_eeprom(self) -> None:
        if self.tentacle_infra.mcu_infra.hw_version < HwVersion.V10:
            return

        logger.info(f"Tentacle>={HwVersion.V10.value}: Flashing EEPROM...")
        wait_for_scl = lib_usb2514B.WaitForSCL(mp_remote=self.tentacle_infra.mp_remote)

        if wait_for_scl.is_pulled_down():
            logger.info("Connection between SCL and GND: Please remove NOW!")
            while wait_for_scl.is_pulled_down():
                time.sleep(0.5)
            logger.info("Connection between SCL and GND: Removed")

        self.tentacle_infra.write_eeprom()

    def _show_instructions(self) -> None:
        mcu_infra = self.tentacle_infra.mcu_infra
        unique_id = mcu_infra.unique_id
        logger.info(f"Flashed tentacle. Serial Number is '{unique_id}'.")
        logger.info(f"* Please write onto the tentacle: {unique_id[-4:]}")
        logger.info(
            "* Please verify that the LEDs flash: DUT Power, Error, Relay 1..n!"
        )
        logger.info("* Please check the relays impedance with a Ohm meter!")
        mcu_infra.exception_if_files_on_flash()

    def do_commissioning(self) -> None:
        relays_even = [2, 4, 6]
        relays_odd = [1, 3, 5, 7]
        relays_open, relays_close = relays_even, relays_odd

        switches = self.tentacle_infra.switches
        for on, switch in (
            # (True, Switch.PICO_INFRA),
            # (True, Switch.PICO_INFRA_BOOT),
            (True, Switch.LED_ERROR),
            (True, Switch.LED_ACTIVE),
            (True, Switch.DUT),
            (True, Switch.PICO_PROBE_RUN),
            (False, Switch.PICO_PROBE_BOOT),
        ):
            # Toggle relays
            switches.relays(relays_close=relays_close, relays_open=relays_open)
            relays_close, relays_open = relays_open, relays_close

            # circle LEDs
            _switch = switches[switch]
            _switch.set(on=on)
            time.sleep(2.0)
            _switch.set(on=not on)
