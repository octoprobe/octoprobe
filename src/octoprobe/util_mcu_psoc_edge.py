"""
This file implements logic for the Infineon PSOC Edge boards (port 'psoc-edge').

See: https://github.com/micropython/micropython/tree/master/ports/psoc-edge
See: https://github.com/micropython/micropython/pull/18910

The board (for example KIT_PSE84_AI) has an onboard KitProg3 debugger.
The DUT USB of the tentacle is connected to the KitProg3 USB-C connector:

* Flashing: Upstream openocd via KitProg3 (SWD).
  Upstream openocd does not support PSOC Edge: See 'openocd/pse84.tcl' how this is solved.
* REPL: KitProg3 USB-UART bridge (P6_5/P6_7, 115200 baud).
  The tty is provided by KitProg3 and does NOT depend on the firmware running on the target.

The firmware artifact is 'firmware.zip' as created by 'make BOARD=KIT_PSE84_AI':
  firmware.hex       secure boot + non secure application, signed and merged
  PSE84_SMIF.FLM     QSPI flash loader
  qspi_config.cfg    SMIF bank layout for the Infineon openocd (not used)
"""

from __future__ import annotations

import dataclasses
import logging
import os
import pathlib
import shutil
import struct
import tempfile
import typing
import zipfile

import pyudev

from .lib_tentacle import TentacleBase
from .util_baseclasses import BootApplicationUsbID, UsbID
from .util_constants import DIRECTORY_OCTOPROBE_DOWNLOADS_OPENOCD
from .util_dut_programmer_abc import DutProgrammerABC
from .util_firmware_spec import FirmwareSpecBase
from .util_mcu import FILENAME_FLASHING
from .util_pyudev import UdevEventBase, UdevFilter, UdevPoller
from .util_subprocess import subprocess_run

logger = logging.getLogger(__name__)

# KitProg3 in 'CMSIS-DAP Bulk' mode (default mode).
#   KitProg3 CMSIS-DAP Bulk: 04b4:f155
#   KitProg3 CMSIS-DAP HID:  04b4:f154 (not supported: press the 'mode' button on the board)
KITPROG3_USB_ID = BootApplicationUsbID(
    boot=UsbID(0x04B4, 0xF155),
    application=UsbID(0x04B4, 0xF155),
)

ENV_OPENOCD = "OCTOPROBE_OPENOCD"
"""
Optional: Path to the 'openocd' binary.
Default: The binary installed by 'op install'. If missing: 'openocd' from PATH.
"""

DIRECTORY_OPENOCD_SCRIPTS = pathlib.Path(__file__).parent / "openocd"

OPENOCD_BOARD_CFG = {
    "KIT_PSE84_AI": "pse84.tcl",
}
"""
Key: board name
Value: The openocd script in 'DIRECTORY_OPENOCD_SCRIPTS'.
"""

OPENOCD_TIMEOUT_S = 120.0

ADDRESS_SECURE_ALIAS = 0x1000_0000
"""
This bit selects the secure alias of an address: 0x70100000 and 0x60100000 are the same flash cell.
"""


def find_openocd() -> pathlib.Path:
    openocd = os.environ.get(ENV_OPENOCD, None)
    if openocd is not None:
        filename = pathlib.Path(openocd).expanduser()
        if not filename.is_file():
            raise FileNotFoundError(f"{ENV_OPENOCD}: File does not exist: {filename}")
        return filename

    filename = DIRECTORY_OCTOPROBE_DOWNLOADS_OPENOCD / "bin" / "openocd"
    if filename.is_file():
        return filename

    which = shutil.which("openocd")
    if which is not None:
        return pathlib.Path(which)

    raise FileNotFoundError(
        f"openocd not found. Run 'op install' or set '{ENV_OPENOCD}'."
    )


@dataclasses.dataclass(frozen=True)
class FlashAlgorithm:
    """
    A CMSIS flash algorithm (*.FLM), ready to be loaded into RAM.
    See: https://open-cmsis-pack.github.io/Open-CMSIS-Pack-Spec/main/html/flashAlgorithm.html
    """

    image: bytes
    offset_data: int
    """
    Offset of the data section: Used for the static base register r9.
    """
    page_size: int
    sector_size: int
    functions: dict[str, int]
    """
    Function name -> offset in 'image'
    """

    FUNCTIONS: typing.ClassVar = ("Init", "UnInit", "EraseSector", "ProgramPage")

    @classmethod
    def parse(cls, elf: bytes) -> FlashAlgorithm:
        """
        Parse the FLM file, which is a 32 bit little endian elf.
        """
        if elf[:6] != b"\x7fELF\x01\x01":
            raise ValueError("FLM: Expected a 32 bit little endian elf file")

        def text(offset: int) -> str:
            return elf[offset : elf.index(b"\0", offset)].decode("ascii")

        # Section header: name, type, flags, addr, offset, size, ...
        (e_shoff,) = struct.unpack_from("<I", elf, 32)
        e_shnum, e_shstrndx = struct.unpack_from("<HH", elf, 48)
        headers = [
            struct.unpack_from("<10I", elf, e_shoff + 40 * i) for i in range(e_shnum)
        ]
        sections = {text(headers[e_shstrndx][4] + h[0]): h for h in headers}

        _, _, _, data_addr, _, data_size, *_ = sections["PrgData"]
        image = bytearray(data_addr + data_size)
        for section in ("PrgCode", "PrgData"):
            _, _, _, addr, offset, size, *_ = sections[section]
            image[addr : addr + size] = elf[offset : offset + size]
        image += bytes(-len(image) % 4)

        functions: dict[str, int] = {}
        _, _, _, _, symtab_offset, symtab_size, *_ = sections[".symtab"]
        strtab_offset = sections[".strtab"][4]
        for offset in range(symtab_offset, symtab_offset + symtab_size, 16):
            st_name, st_value = struct.unpack_from("<II", elf, offset)
            name = text(strtab_offset + st_name)
            if name in cls.FUNCTIONS:
                # Clear the thumb bit
                functions[name] = st_value & ~1
        missing = set(cls.FUNCTIONS) - set(functions)
        if missing:
            raise ValueError(f"FLM: Missing functions: {sorted(missing)}")

        # struct FlashDevice: 'szPage' at offset 140, 'sectors[0].szSector' at offset 160
        offset_device = sections["DevDscr"][4]
        (page_size,) = struct.unpack_from("<I", elf, offset_device + 140)
        (sector_size,) = struct.unpack_from("<I", elf, offset_device + 160)

        return cls(
            image=bytes(image),
            offset_data=data_addr,
            page_size=page_size,
            sector_size=sector_size,
            functions=functions,
        )


def parse_intel_hex(*, text: str, page_size: int) -> list[tuple[int, bytes]]:
    """
    Return a list of (address, data).
    'address' is the non secure alias and page aligned. 'data' is padded with 0xFF to full pages.
    """
    pages: dict[int, bytearray] = {}
    base = 0
    for line in text.split():
        if not line.startswith(":"):
            raise ValueError(f"Not an intel hex line: '{line}'")
        record = bytes.fromhex(line[1:])
        if sum(record) & 0xFF != 0:
            raise ValueError(f"Wrong checksum: '{line}'")
        offset = int.from_bytes(record[1:3], "big")
        record_type = record[3]
        data = record[4:-1]
        if record_type == 0:
            address = (base + offset) & ~ADDRESS_SECURE_ALIAS
            for i, value in enumerate(data, start=address):
                page = pages.setdefault(i // page_size, bytearray(b"\xff" * page_size))
                page[i % page_size] = value
        elif record_type == 2:
            base = int.from_bytes(data, "big") << 4
        elif record_type == 4:
            base = int.from_bytes(data, "big") << 16

    segments: list[tuple[int, bytearray]] = []
    for page_number in sorted(pages):
        address = page_number * page_size
        if segments and segments[-1][0] + len(segments[-1][1]) == address:
            segments[-1][1].extend(pages[page_number])
        else:
            segments.append((address, bytearray(pages[page_number])))
    return [(address, bytes(data)) for address, data in segments]


def write_openocd_files(
    *, filename_firmware: pathlib.Path, directory: pathlib.Path
) -> None:
    """
    Extract 'firmware.zip' into the files required by 'pse84.tcl'
    """
    with zipfile.ZipFile(filename_firmware) as z:
        algorithm = FlashAlgorithm.parse(z.read("PSE84_SMIF.FLM"))
        segments = parse_intel_hex(
            text=z.read("firmware.hex").decode("ascii"),
            page_size=algorithm.page_size,
        )

    (directory / "flm.bin").write_bytes(algorithm.image)
    lines = [
        f"set FLM(data) {algorithm.offset_data}",
        f"set FLM(page_size) {algorithm.page_size}",
        f"set FLM(sector_size) {algorithm.sector_size}",
        *[f"set FLM({name}) {o}" for name, o in algorithm.functions.items()],
        "set SEGMENTS {}",
    ]
    for address, data in segments:
        filename = f"segment_{address:08x}.bin"
        (directory / filename).write_bytes(data)
        lines.append(f"lappend SEGMENTS [list 0x{address:08x} {len(data)} {filename}]")
    (directory / "params.tcl").write_text("\n".join(lines) + "\n")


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
    *,
    filename_openocd: pathlib.Path,
    filename_cfg: pathlib.Path,
    kitprog3_serial: str,
) -> list[str]:
    args = [str(filename_openocd), "-f", str(filename_cfg)]
    if kitprog3_serial != "":
        args += ["-c", f"adapter serial {kitprog3_serial}"]
    args += ["-c", "flash_pse84", "-c", "shutdown"]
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
            filename_cfg = DIRECTORY_OPENOCD_SCRIPTS / OPENOCD_BOARD_CFG[board]
        except KeyError as e:
            raise ValueError(
                f"Board '{board}': Missing in 'OPENOCD_BOARD_CFG'. Valid boards: {sorted(OPENOCD_BOARD_CFG)}"
            ) from e

        filename_openocd = find_openocd()

        event = self.enter_boot_mode(tentacle=tentacle, udev=udev)
        assert isinstance(event, KitProg3UdevEvent)

        filename_firmware = firmware_spec.filename
        assert filename_firmware.suffix == ".zip", (
            f"Expected 'firmware.zip' but got: {filename_firmware}"
        )

        with tempfile.TemporaryDirectory(prefix="psoc_edge_tmp_") as _temp_dir:
            temp_dir = pathlib.Path(_temp_dir)
            write_openocd_files(filename_firmware=filename_firmware, directory=temp_dir)

            args = openocd_flash_args(
                filename_openocd=filename_openocd,
                filename_cfg=filename_cfg,
                kitprog3_serial=event.serial,
            )
            subprocess_run(
                args=args,
                cwd=temp_dir,
                logfile=directory_logs / FILENAME_FLASHING,
                timeout_s=OPENOCD_TIMEOUT_S,
            )
