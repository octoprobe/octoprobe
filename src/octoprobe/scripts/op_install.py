import hashlib
import logging
import logging.config
import os
import pathlib
import shutil
import tarfile
from urllib.request import urlretrieve

from .. import udev_placeholder
from ..util_constants import (
    DIRECTORY_OCTOPROBE_DOWNLOADS,
    DIRECTORY_OCTOPROBE_DOWNLOADS_BINARIES,
    DIRECTORY_OCTOPROBE_DOWNLOADS_MACHINE_BIN,
    DIRECTORY_OCTOPROBE_DOWNLOADS_OPENOCD,
)

logger = logging.getLogger(__name__)


URL_RELEASE_DEFAULT = (
    "https://github.com/octoprobe/build_binaries/releases/latest/download/binaries.tgz"
)

OPENOCD_VERSION = "0.12.0-7"
OPENOCD_ARCHIVES = {
    # uname().machine: (xpack platform, sha256)
    "x86_64": (
        "linux-x64",
        "94b3790983beaf8ed57e646c0620dd66d705fddae03d290823a6ed3b439468d6",
    ),
    "aarch64": (
        "linux-arm64",
        "db73a3ab91c556ecec2405a7e02d404b11139df6aba1031cad94a7e6766d06cc",
    ),
}


def do_install(url: str) -> None:
    logger.info(f"Binaries download from: {url}")

    tmp_filename, _headers = urlretrieve(url=url)

    shutil.rmtree(DIRECTORY_OCTOPROBE_DOWNLOADS_BINARIES, ignore_errors=True)
    DIRECTORY_OCTOPROBE_DOWNLOADS_BINARIES.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tmp_filename, mode="r") as f:
        f.extractall(DIRECTORY_OCTOPROBE_DOWNLOADS)

    _download_bossac()
    _download_openocd()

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


def _download_openocd() -> None:
    """
    Upstream openocd, binaries built by the xPack project.
    See: https://github.com/xpack-dev-tools/openocd-xpack/releases

    The directory contains 'bin/openocd', the required libraries and the scripts.
    """
    machine = os.uname().machine
    try:
        platform, sha256_expected = OPENOCD_ARCHIVES[machine]
    except KeyError:
        logger.warning(f"openocd: No binaries for '{machine}': Skipped.")
        return

    url = f"https://github.com/xpack-dev-tools/openocd-xpack/releases/download/v{OPENOCD_VERSION}/xpack-openocd-{OPENOCD_VERSION}-{platform}.tar.gz"
    logger.info(f"openocd download from: {url}")
    tmp_filename, _headers = urlretrieve(url=url)

    sha256 = hashlib.sha256(pathlib.Path(tmp_filename).read_bytes()).hexdigest()
    if sha256 != sha256_expected:
        raise ValueError(f"{url}: Expected sha256 {sha256_expected} but got {sha256}")

    shutil.rmtree(DIRECTORY_OCTOPROBE_DOWNLOADS_OPENOCD, ignore_errors=True)
    DIRECTORY_OCTOPROBE_DOWNLOADS_OPENOCD.mkdir(parents=True)
    with tarfile.open(tmp_filename, mode="r") as f:
        # Strip the top level directory 'xpack-openocd-<version>/'
        for member in f.getmembers():
            parts = pathlib.PurePosixPath(member.name).parts
            if len(parts) <= 1:
                continue
            member.name = str(pathlib.PurePosixPath(*parts[1:]))
            f.extract(member, DIRECTORY_OCTOPROBE_DOWNLOADS_OPENOCD, filter="data")
