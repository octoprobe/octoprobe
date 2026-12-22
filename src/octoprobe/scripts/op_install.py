import logging
import logging.config
import pathlib
import shutil
import tarfile
from urllib.request import urlretrieve

from .. import udev_placeholder
from ..util_constants import (
    DIRECTORY_OCTOPROBE_DOWNLOADS,
    DIRECTORY_OCTOPROBE_DOWNLOADS_BINARIES,
    DIRECTORY_OCTOPROBE_DOWNLOADS_MACHINE_BIN,
)

logger = logging.getLogger(__name__)


URL_RELEASE_DEFAULT = (
    "https://github.com/octoprobe/build_binaries/releases/latest/download/binaries.tgz"
)


def do_install(url: str) -> None:
    logger.info(f"Binaries download from: {url}")

    tmp_filename, _headers = urlretrieve(url=url)

    shutil.rmtree(DIRECTORY_OCTOPROBE_DOWNLOADS_BINARIES, ignore_errors=True)
    DIRECTORY_OCTOPROBE_DOWNLOADS_BINARIES.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tmp_filename, mode="r") as f:
        f.extractall(DIRECTORY_OCTOPROBE_DOWNLOADS)

    _download_bossac()
    _download_openocd_infineon()

    try:
        d = DIRECTORY_OCTOPROBE_DOWNLOADS_MACHINE_BIN.relative_to(pathlib.Path.home())
        dir_binaries_text = f"~/{d}"
        dir_binaries_home = f"$HOME/{d}"
    except ValueError:
        dir_binaries_text = str(DIRECTORY_OCTOPROBE_DOWNLOADS_MACHINE_BIN)
        dir_binaries_home = str(DIRECTORY_OCTOPROBE_DOWNLOADS_MACHINE_BIN)

    udev_path = pathlib.Path(udev_placeholder.__file__).parent.absolute() / "udev"
    cmd_echo = "echo 'PATH=" + dir_binaries_home + ":$PATH' >> ~/.profile"
    lines = [
        f"Binaries extracted to: {dir_binaries_text}",
        "Please apply the following commands:",
        f"  {cmd_echo}",
        f"  sudo cp {udev_path}/*.rules /etc/udev/rules.d",
        "  sudo sudo udevadm control --reload-rules",
        "  sudo sudo udevadm trigger",
    ]
    logger.info("\n".join(lines))


def _download_bossac() -> None:
    """
    See links here: https://github.com/arduino/BOSSA/releases/tag/1.9.1-arduino2
    """
    for url_sub, directory_sub in (
        ("linux64", "x86_64"),
        ("linuxaarch64", "aarch64"),
    ):
        url = (
            f"http://downloads.arduino.cc/tools/bossac-1.9.1-arduino2-{url_sub}.tar.gz"
        )

        # logger.info(f"Binaries download from: {url}")

        tmp_filename, _headers = urlretrieve(url=url)
        with tarfile.open(tmp_filename, mode="r") as f:
            fin = f.extractfile(member="bin/bossac")
            filename = (
                DIRECTORY_OCTOPROBE_DOWNLOADS / "binaries" / directory_sub / "bossac"
            )
            assert fin is not None
            filename.write_bytes(fin.read())
            filename.chmod(0o755)


def _download_openocd_infineon() -> None:
    """
    Infineon openocd is required for the PSOC Edge boards (programmer=openocd-kitprog3).
    Upstream openocd does NOT support KitProg3/PSOC Edge.

    Only linux x86_64 is available.
    See: https://github.com/Infineon/openocd/releases
    """
    # pylint: disable=import-outside-toplevel
    import os

    from ..util_mcu_psoc_edge import (
        DIRECTORY_OPENOCD_INFINEON_DEFAULT,
        URL_OPENOCD_INFINEON,
    )

    if os.uname().machine != "x86_64":
        logger.warning(
            f"Infineon openocd: No binaries for {os.uname().machine}: PSOC Edge flashing is not supported."
        )
        return

    logger.info(f"Infineon openocd download from: {URL_OPENOCD_INFINEON}")
    tmp_filename, _headers = urlretrieve(url=URL_OPENOCD_INFINEON)
    shutil.rmtree(DIRECTORY_OPENOCD_INFINEON_DEFAULT, ignore_errors=True)
    DIRECTORY_OPENOCD_INFINEON_DEFAULT.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tmp_filename, mode="r") as f:
        # The archive contains a top level directory 'openocd/': strip it.
        for member in f.getmembers():
            parts = pathlib.PurePosixPath(member.name).parts
            if len(parts) <= 1:
                continue
            member.name = str(pathlib.PurePosixPath(*parts[1:]))
            f.extract(member, DIRECTORY_OPENOCD_INFINEON_DEFAULT, filter="data")
