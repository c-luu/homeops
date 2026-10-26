"""Synthetic inventory benchmark; never opens ADB or user media.

Run with ``python tests/test_inventory_performance.py`` in the developer environment.
The same transport fixture supports the original per-file and batched implementations.
"""

import shlex
from collections import Counter
from subprocess import CompletedProcess

import homeops.adb as protocol
from homeops.adb import Adb

ROOTS = ("DCIM", "Movies", "Pictures", "Download")
META = "1:2:37:100:100:81a4" + "|2026-01-01 00:00:00.000000001 +0000" * 2


class InventoryTransport:
    def __init__(self, per_root=5000):
        self.paths = {
            root: [f"/sdcard/{root}/archived-{index:05}.bin" for index in range(per_root)]
            for root in ROOTS
        }
        self.calls = Counter()

    def __call__(self, args, **kwargs):
        program = args[-1]
        lines = kwargs["input"].splitlines()
        if program == shlex.quote(protocol._LIST):
            self.calls["directory"] += 1
            output = "DIRECTORY\x00" + "".join(f"./{root}\x00" for root in ROOTS)
        elif program == shlex.quote(protocol._INVENTORY):
            self.calls["enumeration"] += 1
            root = lines[0].removeprefix("/sdcard/")
            output = "FILES\x00" + "".join(
                "./" + path.removeprefix(lines[0] + "/") + "\x00" for path in self.paths[root]
            )
        elif program == shlex.quote(protocol._STAT):
            self.calls["single_stat"] += 1
            output = META + "\n"
        elif program == shlex.quote(getattr(protocol, "_STAT_BATCH", "")):
            self.calls["metadata_batch"] += 1
            output = "METADATA\n" + (META + "\n") * (len(lines) - 1)
        else:
            raise AssertionError("benchmark permits only read-only directory and metadata calls")
        return CompletedProcess(args, 0, output, "")


def measure():
    transport = InventoryTransport()
    inventory = Adb(runner=transport).inventory_with_coverage("fixture", ROOTS)
    assert len(inventory.files) == 20000
    assert all(entry["status"] == "complete" for entry in inventory.coverage)
    assert all(item.size == 37 for item in inventory.files)
    return transport.calls


def test_large_inventory_uses_bounded_batches_not_per_file_adb_processes():
    measured = measure()
    assert measured == {"directory": 1, "enumeration": 4, "metadata_batch": 40}
    assert sum(measured.values()) == 45
    assert 20008 / sum(measured.values()) > 400


if __name__ == "__main__":
    measured = measure()
    print(f"20,000 synthetic Android files across four roots: {sum(measured.values())} ADB calls")
    print(dict(measured))
