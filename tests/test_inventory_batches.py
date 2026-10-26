import copy
import json
import os
import shlex
import subprocess
from hashlib import sha256
from subprocess import CompletedProcess, TimeoutExpired

import pytest
from test_guided_cleanup import machine
from test_inventory_performance import META, ROOTS, InventoryTransport
from typer.testing import CliRunner

from homeops.adb import (
    _HASH,
    _INVENTORY,
    _STAT_BATCH,
    METADATA_BATCH_BYTES,
    METADATA_BATCH_FILES,
    Adb,
    AdbError,
)
from homeops.cleanup import CleanupError, create_plan
from homeops.cli import app
from homeops.config import Profile
from homeops.verification import verify_media


def test_batches_bound_file_count_and_utf8_argv_bytes():
    paths = ["/sdcard/DCIM/" + "é" * 200 + str(index) for index in range(2000)]
    batches = list(Adb._batches(paths))
    assert [path for batch in batches for path in batch] == paths
    assert all(len(batch) <= METADATA_BATCH_FILES for batch in batches)
    assert all(
        sum(len(path.encode()) + 1 for path in batch) <= METADATA_BATCH_BYTES for batch in batches
    )
    with pytest.raises(AdbError, match="unsafe"):
        list(Adb._batches(["/sdcard/DCIM/unsafe\nname"]))


@pytest.mark.parametrize(
    "code,output,stderr",
    [
        (1, "METADATA\n" + META + "\n", "stat: Permission denied"),
        (0, "METADATA\n", ""),
        (0, "METADATA\n" + META + "\n" + META + "\n", ""),
        (0, "METADATA\n" + META, ""),
        (0, "METADATA\ninvalid\n", ""),
        (0, "METADATA\n" + META.replace("81a4", "a1ff") + "\n", ""),
        (0, "METADATA\n" + META + "\n", "stat: incomplete"),
    ],
)
def test_partial_or_malformed_batch_never_has_complete_coverage(code, output, stderr):
    transport = InventoryTransport(per_root=1)

    def runner(args, **kwargs):
        if args[-1] == shlex.quote(_STAT_BATCH):
            return CompletedProcess(args, code, output, stderr)
        return transport(args, **kwargs)

    inventory = Adb(runner=runner).inventory_with_coverage("fixture", ["DCIM"])
    assert inventory.coverage[0]["status"] == "error-incomplete"
    assert not inventory.files


@pytest.mark.parametrize("operation", ["devices", "inventory", "metadata", "hash"])
def test_timeouts_are_explicit_and_partial_output_is_never_accepted(operation):
    transport = InventoryTransport(per_root=1)
    observed = []

    def runner(args, **kwargs):
        observed.append(kwargs["timeout"])
        if (
            operation == "devices"
            or operation == "hash"
            or operation == "inventory"
            and args[-1] == shlex.quote(_INVENTORY)
            or operation == "metadata"
            and args[-1] == shlex.quote(_STAT_BATCH)
        ):
            raise TimeoutExpired(args, kwargs["timeout"], output="partial output must be discarded")
        return transport(args, **kwargs)

    adb = Adb(runner=runner, command_timeout=7, hash_timeout=19, discovery_timeout=3)
    if operation == "devices":
        with pytest.raises(AdbError, match="device discovery timed out after 3s"):
            adb.devices()
        assert observed == [3]
    elif operation == "hash":
        with pytest.raises(AdbError, match="SHA-256 verification timed out after 19s"):
            adb.hash_file("fixture", "/sdcard/DCIM/video")
        assert observed == [19]
    else:
        inventory = adb.inventory_with_coverage("fixture", ["DCIM"])
        assert inventory.coverage[0]["status"] == "error-incomplete"
        assert "timed out after 7s" in inventory.coverage[0]["error"]
        assert not inventory.files


@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan")])
def test_unbounded_or_invalid_timeouts_are_rejected(value):
    with pytest.raises(ValueError, match="finite positive"):
        Adb(command_timeout=value)


def test_large_verification_keeps_renamed_duplicates_and_hashes_only_size_candidates(tmp_path):
    for index in range(118):
        (tmp_path / f"arrived-{index}.mp4").write_bytes(bytes([index]) * (index + 1))
    transport = InventoryTransport(per_root=5000)
    # Non-video extensions cannot be discarded: these include a renamed duplicate.
    for index in range(118):
        transport.paths["DCIM"][index] = f"/sdcard/DCIM/original-{index}.data"
    duplicate = transport.paths["Movies"][0]
    sizes = {path: index + 1 for index, path in enumerate(transport.paths["DCIM"][:118])}
    sizes[duplicate] = 1
    hashed = []

    def runner(args, **kwargs):
        if args == ["adb", "devices"]:
            return CompletedProcess(args, 0, "List of devices attached\nfixture device\n", "")
        if args[-1] == shlex.quote(_STAT_BATCH):
            paths = kwargs["input"].splitlines()[1:]
            records = [META.replace(":37:", f":{sizes.get(path, 99999)}:") for path in paths]
            return CompletedProcess(args, 0, "METADATA\n" + "\n".join(records) + "\n", "")
        return transport(args, **kwargs)

    class ReadOnlyAdb(Adb):
        def hash_file(self, serial, path):
            hashed.append(path)
            number = sizes[path] - 1
            return sha256(bytes([number]) * (number + 1)).hexdigest()

        def file_size(self, serial, path):
            return sizes[path]

        def delete_file(self, *args, **kwargs):
            pytest.fail("verification must never delete")

    events = []
    checkpoints = []
    profile = Profile("pixel", tmp_path, roots=ROOTS)
    report = verify_media(
        profile,
        ReadOnlyAdb(runner=runner),
        on_progress=events.append,
        checkpoint=lambda value: checkpoints.append(copy.deepcopy(value)),
    )
    assert len(hashed) == 119 and set(hashed) == set(sizes)
    assert report["coverage_complete"] and report["complete"]
    assert report["files"][0]["status"] == "ambiguous"
    plan = create_plan(report, destination_root=tmp_path, profile=profile)
    assert len(plan["files"]) == 117
    assert all(not entry["complete"] for entry in checkpoints[:-1])
    assert any(entry["coverage"] and not entry["complete"] for entry in checkpoints)
    stages = {event["stage"] for event in events}
    assert {
        "Android inventory",
        "Android metadata",
        "Android SHA-256",
        "Mac SHA-256",
        "Verification complete",
    } <= stages
    assert any(
        event["stage"] == "Android SHA-256" and event["completed"] == 119 for event in events
    )


@pytest.mark.parametrize("interrupted", [False, True])
def test_inventory_failure_or_interrupt_cannot_authorize_or_replace_prior_plan(
    tmp_path, monkeypatch, interrupted
):
    _, config = machine(tmp_path)
    previous = config.parent / "cleanup-plan.json"
    previous.write_text('{"previous": "review only"}')
    before = previous.read_bytes()
    transport = InventoryTransport(per_root=600)
    batches = 0

    def runner(args, **kwargs):
        nonlocal batches
        if args == ["adb", "devices"]:
            return CompletedProcess(args, 0, "List of devices attached\nfixture device\n", "")
        if args[-1] == shlex.quote(_STAT_BATCH):
            batches += 1
            if batches == 2:
                if interrupted:
                    raise KeyboardInterrupt
                raise TimeoutExpired(args, kwargs["timeout"], output="partial")
        assert args[-1] != shlex.quote(_HASH), "irrelevant sizes must not be hashed"
        response = transport(args, **kwargs)
        if args[-1] == shlex.quote(_STAT_BATCH):
            # Known partial evidence could match a Mac video, but must not be hashed.
            response.stdout = response.stdout.replace(":37:", ":5:")
        return response

    monkeypatch.setattr("homeops.cli.Adb", lambda: Adb(runner=runner))
    result = CliRunner().invoke(app, ["android", "cleanup", "--config", str(config), "--dry-run"])
    assert result.exit_code != 0
    checkpoint = json.loads((config.parent / "verification-checkpoint.json").read_text())
    assert checkpoint["coverage"]
    if interrupted:
        assert not checkpoint["complete"]
        assert checkpoint["progress"]["stage"] == "Android metadata"
        assert checkpoint["progress"]["completed"] == 512
        assert previous.read_bytes() == before
        with pytest.raises(CleanupError, match="incomplete"):
            create_plan(checkpoint, destination_root=tmp_path, profile=Profile("pixel", tmp_path))
    else:
        assert not checkpoint["coverage_complete"]
        assert all(not item["eligible"] for item in checkpoint["files"])
        assert not json.loads(previous.read_text())["files"]
        assert "timed out" in result.output


@pytest.mark.parametrize("escape,symlink", [(False, False), (True, False), (False, True)])
def test_static_batch_shell_preserves_literal_paths_and_rejects_aliases(escape, symlink):
    path = "/sdcard/DCIM/ ' $(printf expanded); & video.mp4"
    other = "/sdcard/DCIM/second literal video.mkv"
    prefix = r"""
cd() { [ "$1" = /sdcard ]; }
pwd() { printf '/storage/emulated/0\n'; }
realpath() {
    if [ "$2" = /sdcard/DCIM ]; then
        printf '/storage/emulated/0/DCIM\n'
    elif [ "$ESCAPE" = 1 ]; then
        printf '/data/private\n'
    else
        printf '/storage/emulated/0/%s\n' "${2#/sdcard/}"
    fi
}
test() {
    case "$1" in -f) return 0 ;; -L) [ "$SYMLINK" = 1 ] ;; *) return 1 ;; esac
}
stat() {
    [ "$#" = 5 ] && [ "$4" = "$EXPECTED_PATH" ] && [ "$5" = "$OTHER_PATH" ] || return 77
    printf '%s\n%s\n' "$EXPECTED_META" "$EXPECTED_META"
}
"""
    result = subprocess.run(
        ["/bin/sh", "-c", prefix + _STAT_BATCH],
        input="/sdcard/DCIM\n" + path + "\n" + other + "\n",
        text=True,
        capture_output=True,
        check=False,
        env=dict(
            os.environ,
            ESCAPE=str(int(escape)),
            SYMLINK=str(int(symlink)),
            EXPECTED_PATH=path,
            OTHER_PATH=other,
            EXPECTED_META=META,
        ),
    )
    if escape or symlink:
        assert result.returncode == (83 if escape else 86)
        assert not result.stdout
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout == "METADATA\n" + (META + "\n") * 2


def test_batch_size_mapping_and_root_containment_are_validated():
    calls = []

    def runner(args, **kwargs):
        calls.append(kwargs["input"])
        return CompletedProcess(
            args, 0, "METADATA\n" + META + "\n" + META.replace(":37:", ":99:") + "\n", ""
        )

    adb = Adb(runner=runner)
    result = adb._metadata_batch(
        "fixture", "/sdcard/DCIM", ["/sdcard/DCIM/first", "/sdcard/DCIM/second"]
    )
    assert [(item.path, item.size) for item in result] == [
        ("/sdcard/DCIM/first", 37),
        ("/sdcard/DCIM/second", 99),
    ]
    with pytest.raises(AdbError, match="escapes inventory root"):
        adb._metadata_batch("fixture", "/sdcard/DCIM", ["/sdcard/Movies/elsewhere"])
    assert len(calls) == 1
