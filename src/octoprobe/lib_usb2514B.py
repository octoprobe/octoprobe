"""
USB2514B-AEZC-TR

Datasheet: https://ww1.microchip.com/downloads/aemDocuments/documents/UNG/ProductDocuments/DataSheets/USB251xB-xBi-Data-Sheet-DS00001692.pdf
  Paragraph: 5.1 Internal Register Set
Errata: https://ww1.microchip.com/downloads/aemDocuments/documents/UNG/ProductDocuments/Errata/USB251xB-xBi-Errata-DS80000627D.pdf
Linux Reference: https://github.com/torvalds/linux/blob/master/drivers/usb/misc/usb251xb.c

"""

from __future__ import annotations

import ctypes
import dataclasses
import logging
import typing

if typing.TYPE_CHECKING:
    from .lib_mpremote import MpRemote

logger = logging.getLogger(__name__)

REGISTER_SIZE = 0x100
"""The register set (and the I2C EEPROM) spans 256 bytes: 0x00..0xFF"""

STRING_BUFSIZE = 62
"""Size of manufacturer/product/serial string: 31 UTF-16LE characters"""
STRING_MAX_CHARS = STRING_BUFSIZE // 2

# Valid bits per register. Bits outside the mask are 'rsvd' and must be 0.
_MASK_PORTS = 0b0001_1110
"""Bit 4..1: port 4..1. Bits 7..5 and 0 are rsvd"""
_MASK_PORT_SWAP = 0b0001_1111
"""Bit 4..1: port 4..1. Bit 0: upstream port"""
_MASK_CONFIG_DATA_1 = 0b1011_1111
"""Bit 6 is rsvd"""
_MASK_CONFIG_DATA_2 = 0b1011_1000
"""Bit 6 and 2:0 are rsvd"""
_MASK_CONFIG_DATA_3 = 0b0000_1011
"""
Bit 7:4 and 2 are rsvd.
Bit 1 is documented as rsvd too, but the ROM default (0x02) sets it.
In the Linux driver, bit 1 is LED_MODE (USB2517 only).
"""
_MASK_BOOST_UP = 0b0000_0011
_MASK_STATUS_COMMAND = 0b0000_0111

STATUS_COMMAND_INTF_PW_DN = 0x04
STATUS_COMMAND_RESET = 0x02
STATUS_COMMAND_USB_ATTACH = 0x01


class _Registers2514BRaw(ctypes.LittleEndianStructure):
    """
    Byte image of the register set: one field per register at its address.
    'rsvd' areas are padding and are written as 0.
    """

    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [
        ("vendor_id", ctypes.c_uint16),  # 0x00 (LSB), 0x01 (MSB)
        ("product_id", ctypes.c_uint16),  # 0x02 (LSB), 0x03 (MSB)
        ("device_id", ctypes.c_uint16),  # 0x04 (LSB), 0x05 (MSB)
        ("config_data_1", ctypes.c_uint8),  # 0x06
        ("config_data_2", ctypes.c_uint8),  # 0x07
        ("config_data_3", ctypes.c_uint8),  # 0x08
        ("non_removable_devices", ctypes.c_uint8),  # 0x09
        ("port_disable_self", ctypes.c_uint8),  # 0x0A
        ("port_disable_bus", ctypes.c_uint8),  # 0x0B
        ("max_power_self", ctypes.c_uint8),  # 0x0C
        ("max_power_bus", ctypes.c_uint8),  # 0x0D
        ("max_current_self", ctypes.c_uint8),  # 0x0E
        ("max_current_bus", ctypes.c_uint8),  # 0x0F
        ("power_on_time", ctypes.c_uint8),  # 0x10
        # Attention: Language ID is big endian: HIGH at 0x11, LOW at 0x12
        ("language_id_high", ctypes.c_uint8),  # 0x11
        ("language_id_low", ctypes.c_uint8),  # 0x12
        ("manufacturer_string_len", ctypes.c_uint8),  # 0x13
        ("product_string_len", ctypes.c_uint8),  # 0x14
        ("serial_string_len", ctypes.c_uint8),  # 0x15
        ("manufacturer_string", ctypes.c_uint8 * STRING_BUFSIZE),  # 0x16-0x53
        ("product_string", ctypes.c_uint8 * STRING_BUFSIZE),  # 0x54-0x91
        ("serial_string", ctypes.c_uint8 * STRING_BUFSIZE),  # 0x92-0xCF
        ("battery_charging_enable", ctypes.c_uint8),  # 0xD0
        ("_rsvd_d1", ctypes.c_uint8 * (0xF6 - 0xD1)),  # 0xD1-0xF5
        ("boost_up", ctypes.c_uint8),  # 0xF6
        ("_rsvd_f7", ctypes.c_uint8),  # 0xF7 (USB2517: BOOST_7:5)
        ("boost_4_1", ctypes.c_uint8),  # 0xF8
        ("_rsvd_f9", ctypes.c_uint8),  # 0xF9
        ("port_swap", ctypes.c_uint8),  # 0xFA
        ("port_map_12", ctypes.c_uint8),  # 0xFB
        ("port_map_34", ctypes.c_uint8),  # 0xFC
        ("_rsvd_fd", ctypes.c_uint8 * 2),  # 0xFD-0xFE (USB2517: PORT_MAP_56/7)
        ("status_command", ctypes.c_uint8),  # 0xFF
    ]


assert ctypes.sizeof(_Registers2514BRaw) == REGISTER_SIZE
assert _Registers2514BRaw.manufacturer_string.offset == 0x16
assert _Registers2514BRaw.product_string.offset == 0x54
assert _Registers2514BRaw.serial_string.offset == 0x92
assert _Registers2514BRaw.battery_charging_enable.offset == 0xD0
assert _Registers2514BRaw.boost_up.offset == 0xF6
assert _Registers2514BRaw.boost_4_1.offset == 0xF8
assert _Registers2514BRaw.port_swap.offset == 0xFA
assert _Registers2514BRaw.port_map_34.offset == 0xFC
assert _Registers2514BRaw.status_command.offset == 0xFF


def _check_u8(
    *, name: str, value: int, mask: int = 0xFF, max_value: int = 0xFF
) -> None:
    if not 0 <= value <= max_value:
        raise ValueError(f"{name}=0x{value:02X}: expected 0x00..0x{max_value:02X}")
    if value & ~mask:
        raise ValueError(
            f"{name}=0x{value:02X}: reserved bits set (valid bits: 0b{mask:08b})"
        )


def _check_u16(*, name: str, value: int) -> None:
    if not 0 <= value <= 0xFFFF:
        raise ValueError(f"{name}=0x{value:X}: expected 0x0000..0xFFFF")


def _check_port_map(*, name: str, value: int) -> None:
    _check_u8(name=name, value=value)
    for nibble in (value & 0x0F, value >> 4):
        # 0: port disabled, 1..4: logical port. 5..15: rsvd.
        if nibble > 4:
            raise ValueError(
                f"{name}=0x{value:02X}: each nibble must be 0..4 (logical port)"
            )


def _check_string(*, name: str, value: str) -> None:
    if len(value) > STRING_MAX_CHARS:
        raise ValueError(
            f"{name}={value!r}: max {STRING_MAX_CHARS} characters, got {len(value)}"
        )
    encoded = value.encode("utf-16-le")
    if len(encoded) != 2 * len(value):
        # Characters outside the BMP would require surrogate pairs.
        raise ValueError(f"{name}={value!r}: only UCS-2 characters are supported")


def _encode_string(*, value: str) -> tuple[int, bytes]:
    """
    Returns (length in characters, 62 bytes UTF-16LE zero padded)
    """
    encoded = value.encode("utf-16-le")
    return len(value), encoded.ljust(STRING_BUFSIZE, b"\x00")


def _decode_string(*, name: str, length: int, buf: bytes) -> str:
    if length > STRING_MAX_CHARS:
        raise ValueError(f"{name}: length {length} > {STRING_MAX_CHARS}")
    return buf[: 2 * length].decode("utf-16-le")


@dataclasses.dataclass(frozen=True, repr=True, kw_only=True)
class ConfigData1:
    """
    0x06 CONFIG_BYTE_1 (datasheet 5.1.7).

    The defaults reproduce the ROM default 0x9B.
    """

    SELF_BUS_PWR: bool = True
    """Bit 7: False: bus-powered, True: self-powered"""
    HS_ENABLE: bool = True
    """Bit 5 (inverted HS_DISABLE): False: full-speed only, True: hi-/full-speed"""
    MTT_ENABLE: bool = True
    """Bit 4: False: single TT, True: one TT per port"""
    EOP_DISABLE: bool = True
    """Bit 3: False: EOP generation normal, True: EOP generation disabled"""
    CURRENT_SNS: int = 0b01
    """Bit 2:1: 0b00: ganged, 0b01: individual, 0b1x: not supported"""
    PORT_PWR: bool = True
    """Bit 0: False: ganged switching, True: individual switching"""

    def __post_init__(self) -> None:
        if not 0 <= self.CURRENT_SNS <= 0b11:
            raise ValueError(f"CURRENT_SNS: {self.CURRENT_SNS} not in 0..3")

    def value(self) -> int:
        return (
            (int(self.SELF_BUS_PWR) << 7)
            | (int(not self.HS_ENABLE) << 5)
            | (int(self.MTT_ENABLE) << 4)
            | (int(self.EOP_DISABLE) << 3)
            | (self.CURRENT_SNS << 1)
            | int(self.PORT_PWR)
        )


@dataclasses.dataclass(frozen=True, repr=True)
class Registers2514B:
    """
    USB2514B-AEZC-TR

    The default values are the 'Default ROM Values' for USB2514B/14Bi of
    datasheet table 5.1: These are used when no EEPROM is populated.

    16 bit values (vendor_id, product_id, device_id, language_id) are
    combined from their LSB/MSB registers.

    The strings are python strings. The string length registers
    (0x13, 0x14, 0x15) are derived from the strings.
    """

    vendor_id: int = 0x0424
    """0x00 VID_LSB, 0x01 VID_MSB"""
    product_id: int = 0x2514
    """0x02 PID_LSB, 0x03 PID_MSB"""
    device_id: int = 0x0BB3
    """
    0x04 DID_LSB, 0x05 DID_MSB: bcdDevice.
    Errata Module 1: The default 0x0BB3 is not valid BCD.
    """
    config_data_1: int = 0x9B
    """
    0x06 CONFIG_BYTE_1
    7: SELF_BUS_PWR, 5: HS_DISABLE, 4: MTT_ENABLE, 3: EOP_DISABLE,
    2:1: CURRENT_SNS, 0: PORT_PWR
    """
    config_data_2: int = 0x20
    """0x07 CONFIG_BYTE_2: 7: DYNAMIC, 5:4: OC_TIMER, 3: COMPOUND"""
    config_data_3: int = 0x02
    """0x08 CONFIG_BYTE_3: 3: PRTMAP_EN, 0: STRING_EN"""
    non_removable_devices: int = 0x00
    """0x09 NR_DEVICE: bit 4..1: port 4..1"""
    port_disable_self: int = 0x00
    """0x0A PORT_DIS_SP: bit 4..1: port 4..1"""
    port_disable_bus: int = 0x00
    """0x0B PORT_DIS_BP: bit 4..1: port 4..1"""
    max_power_self: int = 0x01
    """0x0C MAX_PWR_SP: 2 mA units. USB 2.0: max 100 mA"""
    max_power_bus: int = 0x32
    """0x0D MAX_PWR_BP: 2 mA units"""
    max_current_self: int = 0x01
    """0x0E HC_MAX_C_SP: 2 mA units. USB 2.0: max 100 mA"""
    max_current_bus: int = 0x32
    """0x0F HC_MAX_C_BP: 2 mA units"""
    power_on_time: int = 0x32
    """0x10 POWER_ON_TIME: 2 ms units"""
    language_id: int = 0x0000
    """0x11 LANG_ID_H, 0x12 LANG_ID_L"""
    manufacturer_string: str = ""
    """0x13 MFR_STR_LEN, 0x16-0x53 MFR_STR"""
    product_string: str = ""
    """0x14 PRD_STR_LEN, 0x54-0x91 PRD_STR"""
    serial_string: str = ""
    """0x15 SER_STR_LEN, 0x92-0xCF SER_STR"""
    battery_charging_enable: int = 0x00
    """0xD0 BC_EN: bit 4..1: port 4..1"""
    boost_up: int = 0x00
    """0xF6 BOOST_IOUT (upstream)"""
    boost_4_1: int = 0x00
    """0xF8 BOOST_IOUT_4..1: 2 bits per port"""
    port_swap: int = 0x00
    """0xFA PRTSP: bit 4..1: port 4..1, bit 0: upstream"""
    port_map_12: int = 0x00
    """0xFB PRTR12: bits 7:4 physical port 2, bits 3:0 physical port 1"""
    port_map_34: int = 0x00
    """0xFC PRTR34: bits 7:4 physical port 4, bits 3:0 physical port 3"""
    status_command: int = 0x00
    """0xFF STATUS/COMMAND (SMBus only): 2: INTF_PW_DN, 1: RESET, 0: USB_ATTACH"""

    def __post_init__(self) -> None:
        _check_u16(name="vendor_id", value=self.vendor_id)
        _check_u16(name="product_id", value=self.product_id)
        _check_u16(name="device_id", value=self.device_id)
        _check_u16(name="language_id", value=self.language_id)
        _check_u8(
            name="config_data_1", value=self.config_data_1, mask=_MASK_CONFIG_DATA_1
        )
        _check_u8(
            name="config_data_2", value=self.config_data_2, mask=_MASK_CONFIG_DATA_2
        )
        _check_u8(
            name="config_data_3", value=self.config_data_3, mask=_MASK_CONFIG_DATA_3
        )
        for name in (
            "non_removable_devices",
            "port_disable_self",
            "port_disable_bus",
            "battery_charging_enable",
        ):
            _check_u8(name=name, value=getattr(self, name), mask=_MASK_PORTS)
        # USB 2.0 Specification: self powered max 100 mA = 50 * 2 mA
        _check_u8(name="max_power_self", value=self.max_power_self, max_value=50)
        _check_u8(name="max_current_self", value=self.max_current_self, max_value=50)
        _check_u8(name="max_power_bus", value=self.max_power_bus)
        _check_u8(name="max_current_bus", value=self.max_current_bus)
        _check_u8(name="power_on_time", value=self.power_on_time)
        _check_string(name="manufacturer_string", value=self.manufacturer_string)
        _check_string(name="product_string", value=self.product_string)
        _check_string(name="serial_string", value=self.serial_string)
        _check_u8(name="boost_up", value=self.boost_up, mask=_MASK_BOOST_UP)
        _check_u8(name="boost_4_1", value=self.boost_4_1)
        _check_u8(name="port_swap", value=self.port_swap, mask=_MASK_PORT_SWAP)
        _check_port_map(name="port_map_12", value=self.port_map_12)
        _check_port_map(name="port_map_34", value=self.port_map_34)
        _check_u8(
            name="status_command",
            value=self.status_command,
            mask=_MASK_STATUS_COMMAND,
        )

    def to_bin(self) -> bytes:
        """
        Returns the 256 byte register image (address 0x00..0xFF).
        """
        # pylint: disable=attribute-defined-outside-init
        # False positive: pylint does not understand that the attributes
        # of the ctypes structure are defined by '_fields_'.
        raw = _Registers2514BRaw()
        raw.vendor_id = self.vendor_id
        raw.product_id = self.product_id
        raw.device_id = self.device_id
        raw.config_data_1 = self.config_data_1
        raw.config_data_2 = self.config_data_2
        raw.config_data_3 = self.config_data_3
        raw.non_removable_devices = self.non_removable_devices
        raw.port_disable_self = self.port_disable_self
        raw.port_disable_bus = self.port_disable_bus
        raw.max_power_self = self.max_power_self
        raw.max_power_bus = self.max_power_bus
        raw.max_current_self = self.max_current_self
        raw.max_current_bus = self.max_current_bus
        raw.power_on_time = self.power_on_time
        raw.language_id_high = (self.language_id >> 8) & 0xFF
        raw.language_id_low = self.language_id & 0xFF
        raw.manufacturer_string_len, buf = _encode_string(
            value=self.manufacturer_string
        )
        ctypes.memmove(raw.manufacturer_string, buf, STRING_BUFSIZE)
        raw.product_string_len, buf = _encode_string(value=self.product_string)
        ctypes.memmove(raw.product_string, buf, STRING_BUFSIZE)
        raw.serial_string_len, buf = _encode_string(value=self.serial_string)
        ctypes.memmove(raw.serial_string, buf, STRING_BUFSIZE)
        raw.battery_charging_enable = self.battery_charging_enable
        raw.boost_up = self.boost_up
        raw.boost_4_1 = self.boost_4_1
        raw.port_swap = self.port_swap
        raw.port_map_12 = self.port_map_12
        raw.port_map_34 = self.port_map_34
        raw.status_command = self.status_command
        return bytes(raw)

    @staticmethod
    def factory(*, i2c_data: bytes) -> Registers2514B:
        """
        Creates the registers from a 256 byte register image (address 0x00..0xFF).
        Raises ValueError if a value is out of range.
        """
        if len(i2c_data) != REGISTER_SIZE:
            raise ValueError(
                f"i2c_data: expected {REGISTER_SIZE} bytes, got {len(i2c_data)}"
            )
        raw = _Registers2514BRaw.from_buffer_copy(i2c_data)
        return Registers2514B(
            vendor_id=raw.vendor_id,
            product_id=raw.product_id,
            device_id=raw.device_id,
            config_data_1=raw.config_data_1,
            config_data_2=raw.config_data_2,
            config_data_3=raw.config_data_3,
            non_removable_devices=raw.non_removable_devices,
            port_disable_self=raw.port_disable_self,
            port_disable_bus=raw.port_disable_bus,
            max_power_self=raw.max_power_self,
            max_power_bus=raw.max_power_bus,
            max_current_self=raw.max_current_self,
            max_current_bus=raw.max_current_bus,
            power_on_time=raw.power_on_time,
            language_id=(raw.language_id_high << 8) | raw.language_id_low,
            manufacturer_string=_decode_string(
                name="manufacturer_string",
                length=raw.manufacturer_string_len,
                buf=bytes(raw.manufacturer_string),
            ),
            product_string=_decode_string(
                name="product_string",
                length=raw.product_string_len,
                buf=bytes(raw.product_string),
            ),
            serial_string=_decode_string(
                name="serial_string",
                length=raw.serial_string_len,
                buf=bytes(raw.serial_string),
            ),
            battery_charging_enable=raw.battery_charging_enable,
            boost_up=raw.boost_up,
            boost_4_1=raw.boost_4_1,
            port_swap=raw.port_swap,
            port_map_12=raw.port_map_12,
            port_map_34=raw.port_map_34,
            status_command=raw.status_command,
        )


class EepromUsb2514B:
    """
    I2C EEPROM 24LC02B (256x8) which configures the USB2514B.

    The EEPROM is written by the PICO_INFRA (micropython) using I2C.
    See datasheet 5.2 I2C EEPROM:
    * 7-bit slave address 1010000b (0x50)
    * 5.2.4 In-Circuit EEPROM programming: RESET_N of the hub should be low
      while programming. However, the hub only reads the EEPROM after reset,
      so the bus is idle afterwards.
    """

    I2C_ADDRESS = 0x50
    PAGE_SIZE = 8
    """24LC02B: 8 byte page write buffer"""
    WRITE_CYCLE_MS = 10
    """24LC02B: max 5ms write cycle time"""

    def __init__(
        self,
        *,
        mp_remote: MpRemote,
        i2c_id: int = 0,
        gpio_sda: int = 8,
        gpio_scl: int = 9,
        freq: int = 100_000,
    ) -> None:
        self._mp_remote = mp_remote
        self._mp_remote.exec_raw(
            cmd=f"""
from machine import I2C, Pin
import time
_eeprom_i2c = I2C({i2c_id}, sda=Pin({gpio_sda}), scl=Pin({gpio_scl}), freq={freq})

def _eeprom_write(data):
    for offset in range(0, len(data), {self.PAGE_SIZE}):
        _eeprom_i2c.writeto_mem({self.I2C_ADDRESS}, offset, data[offset:offset+{self.PAGE_SIZE}])
        time.sleep_ms({self.WRITE_CYCLE_MS})
"""
        )

    def assert_present(self) -> None:
        addresses = self._mp_remote.read_list("_eeprom_i2c.scan()")
        if self.I2C_ADDRESS not in addresses:
            raise ValueError(
                f"EEPROM not found at i2c address 0x{self.I2C_ADDRESS:02X}. Found: {[f'0x{a:02X}' for a in addresses]}"
            )

    def read(self) -> bytes:
        data = self._mp_remote.read_bytes(
            f"_eeprom_i2c.readfrom_mem({self.I2C_ADDRESS}, 0, {REGISTER_SIZE})"
        )
        assert len(data) == REGISTER_SIZE, len(data)
        return data

    def write(self, *, data: bytes) -> None:
        assert len(data) == REGISTER_SIZE, len(data)
        self._mp_remote.exec_raw(
            cmd=f"_eeprom_write({data!r})",
            timeout=5,
        )

    def program(self, *, registers: Registers2514B) -> bool:
        """
        Writes the registers into the EEPROM and verifies it.
        Returns False if the EEPROM already contained the registers.
        """
        self.assert_present()
        data = registers.to_bin()
        if self.read() == data:
            logger.info("EEPROM already up to date.")
            return False
        self.write(data=data)
        data_readback = self.read()
        if data_readback != data:
            raise ValueError(
                f"EEPROM verify failed:\n  written: {data.hex()}\n  read:    {data_readback.hex()}"
            )
        logger.info("EEPROM programmed and verified.")
        return True


class WaitForSCL:
    def __init__(
        self,
        *,
        mp_remote: MpRemote,
        gpio_scl: int = 9,
    ) -> None:
        """
        On pico: Initialize 'gpio_scl' as input, even if it later will be used as I2C-SCL.
        """
        self._mp_remote = mp_remote
        self._mp_remote.exec_raw(
            cmd=f"""
from machine import Pin
_scl_pin = Pin({gpio_scl}, Pin.IN)
"""
        )

    def is_pulled_down(self) -> bool:
        """
        Return True if pulled down.
        Return False if released (there is a I2C pull up resistor).
        """
        return self._mp_remote.read_bool("_scl_pin.value() == 0")


# SMBUS_I2C_ADDRESS = 0x2C
# """Datasheet 5.3.1: 7-bit SMBus slave address 0101100b"""
# SMBUS_BLOCK_SIZE = 16
# """Bytes per block write. Datasheet 5.3.2.1: max 32. Linux driver: 16."""

# _MICROPYTHON_MAIN_PY = '''\
# """
# USB2514B: Configure the hub via SMBus (CFG_SEL[1:0] = 01).

# Generated by octoprobe.lib_usb2514B.micropython_main_py(). Do not edit.
# {registers_repr}

# Datasheet 5.3 SMBus:
# * The hub waits indefinitely for the code load and only attaches to USB
#   after USB_ATTACH has been written to register 0xFF.
# * Block write: S addr Wr | register | byte count N | data 1..N | P
# """

# import time

# from machine import I2C, Pin

# I2C_ID = {i2c_id}
# GPIO_SDA = {gpio_sda}
# GPIO_SCL = {gpio_scl}
# FREQ = {freq}
# ADDRESS = 0x{address:02X}
# BLOCK_SIZE = {block_size}
# REG_STATUS_COMMAND = 0xFF
# USB_ATTACH = 0x01
# POLL_MS = 200

# REGISTERS = {image!r}
# assert len(REGISTERS) == 256


# def block_write(i2c, reg, data):
#     i2c.writeto_mem(ADDRESS, reg, bytes([len(data)]) + data)


# def block_read(i2c, reg, n):
#     buf = i2c.readfrom_mem(ADDRESS, reg, n + 1)
#     # First byte is the byte count
#     return buf[1:]


# def configure(i2c):
#     # 0x00..0xFE: 0xFF (STATUS/COMMAND) is written last
#     for reg in range(0, 256, BLOCK_SIZE):
#         block_write(i2c, reg, REGISTERS[reg : min(reg + BLOCK_SIZE, 255)])
#     for reg in range(0, 256, BLOCK_SIZE):
#         expected = REGISTERS[reg : min(reg + BLOCK_SIZE, 255)]
#         readback = block_read(i2c, reg, len(expected))
#         if readback != expected:
#             print("usb2514b: verify failed at 0x%02X: %s != %s" % (reg, readback, expected))
#             return False
#     block_write(i2c, REG_STATUS_COMMAND, bytes([USB_ATTACH]))
#     return True


# def present(i2c):
#     try:
#         i2c.writeto(ADDRESS, b"")
#         return True
#     except OSError:
#         return False


# def main():
#     i2c = I2C(I2C_ID, sda=Pin(GPIO_SDA), scl=Pin(GPIO_SCL), freq=FREQ)
#     led = Pin("LED", Pin.OUT)
#     configured = False
#     while True:
#         if present(i2c):
#             if not configured:
#                 # Hub out of reset (again) and waiting for its configuration
#                 try:
#                     configured = configure(i2c)
#                     print("usb2514b: configured, USB_ATTACH sent" if configured else "usb2514b: retry")
#                 except OSError as e:
#                     print("usb2514b: i2c error", e)
#         else:
#             # Hub unpowered or in reset: configure it once it reappears.
#             configured = False
#         led.value(configured)
#         time.sleep_ms(POLL_MS)


# main()
# '''


# def micropython_main_py(
#     *,
#     registers: Registers2514B,
#     i2c_id: int = 0,
#     gpio_sda: int = 8,
#     gpio_scl: int = 9,
#     freq: int = 100_000,
# ) -> str:
#     """
#     Returns the source of a micropython 'main.py' which configures the hub
#     via SMBus every time the hub comes out of reset.
#     """
#     return _MICROPYTHON_MAIN_PY.format(
#         registers_repr=registers,
#         i2c_id=i2c_id,
#         gpio_sda=gpio_sda,
#         gpio_scl=gpio_scl,
#         freq=freq,
#         address=SMBUS_I2C_ADDRESS,
#         block_size=SMBUS_BLOCK_SIZE,
#         image=registers.to_bin(),
#     )
