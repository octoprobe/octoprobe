import pytest

from octoprobe.util_mcu_psoc_edge import FlashAlgorithm, parse_intel_hex


def _record(*, offset: int, record_type: int, data: bytes) -> str:
    record = (
        bytes([len(data)]) + offset.to_bytes(2, "big") + bytes([record_type]) + data
    )
    return ":" + (record + bytes([-sum(record) & 0xFF])).hex()


def test_parse_intel_hex() -> None:
    text = "\n".join(
        [
            _record(offset=0, record_type=4, data=b"\x60\x34"),
            # Crosses a page boundary
            _record(offset=0x040E, record_type=0, data=b"\x01\x02\x03\x04"),
            # Secure alias, has to be mapped to 0x60100000
            _record(offset=0, record_type=4, data=b"\x70\x10"),
            _record(offset=0, record_type=0, data=b"\x05"),
            _record(offset=0, record_type=1, data=b""),
        ]
    )
    assert parse_intel_hex(text=text, page_size=16) == [
        (0x60100000, b"\x05" + b"\xff" * 15),
        (0x60340400, b"\xff" * 14 + b"\x01\x02\x03\x04" + b"\xff" * 14),
    ]


def test_parse_intel_hex_checksum() -> None:
    with pytest.raises(ValueError, match="checksum"):
        parse_intel_hex(text=":0100000005FF", page_size=16)


def test_flash_algorithm_no_elf() -> None:
    with pytest.raises(ValueError, match="elf"):
        FlashAlgorithm.parse(b"not an elf file")
