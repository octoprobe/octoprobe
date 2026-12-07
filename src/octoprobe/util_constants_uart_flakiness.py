"""
UART flakyness

See ticket https://github.com/octoprobe/testbed_micropython/issues/67.

Several optimizations are done on guessing.

These constants allow to switch this optimizations on/off and if not required anymore: Remove them.
"""

SUBPROCESS_TENTACLE_DUT_TIMEOUT = True
"""
Switch the power of the DUT of before the subprocess gets killed.
"""

DUT_POWER_OFF_TIME_MIN_S: float | None = 2.0
"""
If a DUT is powered off, it should remain unpowered for some time.
"""

TIMEOUT_AFTER_DUT_OFF_S: float | None = None  # 2.0

SUBPROCESS_TERMINATE_PAUSE_S: float = 2.0

PICO_INFRA_CONNECT_DURING_TEST = False
"""
If True, mpremote remains conneced (and CDC does produce many interrupt pulses on USB).
if True, mpremote will be disconnected when ever possible to relase USB resources.
"""
