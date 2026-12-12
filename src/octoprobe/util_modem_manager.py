"""
ModemManager blocks serial ports (EBUSY)

Problem
-------

ModemManager is installed and running by default on many Linux distributions.
Every time a USB serial device (for example /dev/ttyACM17) appears, ModemManager
opens the port for about 20 seconds to probe whether it is a cellular modem.
A test which opens the port within this window fails with:

    could not open port /dev/ttyACM17: [Errno 16] Device or resource busy

As the DUTs are powercycled and reflashed all the time, this happens frequently
and leads to random, hard to reproduce test failures.

Solution
--------

The testbed does not use any cellular modem, so ModemManager has to be disabled.
`assert_not_running()` detects a running ModemManager at startup and terminates
the application early with a clear message instead of failing randomly later.

No root privileges are required for this check.

Bash
----

Is ModemManager running?

    systemctl is-active ModemManager
    pgrep -a ModemManager

Watch ModemManager probing the serial ports:

    journalctl -u ModemManager -f

Who is using a serial port? (`sudo` is required to see root processes!)

    sudo fuser -v /dev/ttyACM17

Stop and disable ModemManager:

    sudo systemctl disable --now ModemManager

If ModemManager is still started by D-Bus activation, mask it:

    sudo systemctl mask --now ModemManager
"""

from __future__ import annotations

import pathlib
import subprocess

from .util_baseclasses import OctoprobeAppExitException

MODEM_MANAGER = "ModemManager"


def _is_running_proc() -> bool:
    """
    Scan '/proc/<pid>/comm'. This finds ModemManager however it was started.

    Caveat: If '/proc' is mounted with 'hidepid=1|2', root processes
    are not visible and this check returns False.
    """
    for comm in pathlib.Path("/proc").glob("[0-9]*/comm"):
        try:
            if comm.read_text().strip() == MODEM_MANAGER:
                return True
        except OSError:
            # The process ended while we were scanning
            continue
    return False


def _is_running_systemd() -> bool:
    """
    'systemctl is-active': Works even if '/proc' is mounted with 'hidepid'.
    """
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", "--quiet", MODEM_MANAGER],
            check=False,
            capture_output=True,
        )
    except FileNotFoundError:
        # No systemd, for example in a container
        return False
    return proc.returncode == 0


def is_running() -> bool:
    return _is_running_proc() or _is_running_systemd()


def assert_not_running() -> None:
    """
    Throw a OctoprobeAppExitException if ModemManager is running
    as it might interfere with serial lines.
    """
    if is_running():
        raise OctoprobeAppExitException(
            "ModemManager is running and will block serial ports (EBUSY) "
            "after every USB reconnect!\n"
            "Fix: 'sudo systemctl disable --now ModemManager'"
        )
