from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .adb import Adb, AdbError
from .config import Profile
from .media import MediaFile, match_files, scan_local


def verify_media(
    profile: Profile,
    adb: Adb,
    *,
    within: str | None = None,
    checkpoint: Callable[[dict], None] | None = None,
    on_progress: Callable[[dict], None] | None = None,
) -> dict:
    """Read-only workflow shared by guided cleanup and advanced verification."""
    if on_progress:
        on_progress({"stage": "Mac inventory", "message": "scanning LocalSend candidates"})
    local = scan_local(profile.destination, within=within, recursive=profile.recursive)
    device = adb.find_single_authorized()
    report = {
        "schema": "homeops.verification.v2",
        "run_id": uuid4().hex,
        "created_at": datetime.now(UTC).isoformat(),
        "complete": False,
        "device": device.serial,
        "profile": profile.name,
        "delete_mode": profile.delete_mode,
        "destination_root": str(local.root),
        "source_roots": list(profile.roots),
        "scope": {"within": local.within, "path": str(local.scope), "recursive": local.recursive},
        "coverage": [],
        "coverage_complete": False,
        "files": [],
        "scanned_mac_files": local.scanned,
        "skipped": local.skipped,
        "inventory_errors": list(local.errors),
    }

    def emit(event: dict) -> None:
        if "coverage" in event:
            report["coverage"] = event["coverage"]
        report["progress"] = {key: value for key, value in event.items() if key != "coverage"} | {
            "updated_at": datetime.now(UTC).isoformat()
        }
        if checkpoint:
            checkpoint(report)
        if on_progress:
            on_progress(event)

    emit({"stage": "Mac inventory", "message": "scan complete", "completed": local.scanned})
    if local.files:
        emit({"stage": "Android inventory", "message": "starting directory enumeration"})
        remote = adb.inventory_with_coverage(device.serial, profile.roots, progress=emit)
        report["coverage"] = remote.coverage
        for root in remote.coverage:
            if root.get("status") not in {"complete", "absent-optional"}:
                report["inventory_errors"].append(root)
        sources = [
            MediaFile(
                item.path,
                Path(item.path).name,
                item.size,
                item.size is not None,
                "unknown remote size" if item.size is None else None,
            )
            for item in remote.files
        ]
        if any(item.size is None for item in remote.files):
            report["inventory_errors"].append({"error": "unknown remote sizes may hide originals"})
        inventory_failed = bool(report["inventory_errors"])

        def remote_hash(item: MediaFile) -> MediaFile:
            try:
                item.sha256 = adb.hash_file(device.serial, item.path)
                if adb.file_size(device.serial, item.path) != item.size:
                    raise AdbError("remote size changed since inventory")
            except AdbError as exc:
                item.accessible, item.sha256, item.error = False, None, str(exc)
                emit({"stage": "Android SHA-256", "message": str(exc), "error": str(exc)})
            return item

        def progress(entries: list[dict]) -> None:
            if inventory_failed:
                for entry in entries:
                    entry.update(
                        status="error",
                        eligible=False,
                        reason="incomplete inventory may hide matching or duplicate originals",
                    )
            report["files"] = entries
            emit(
                {
                    "stage": "Matching",
                    "message": "reviewing content groups",
                    "completed": len(entries),
                    "total": len(local.files),
                }
            )

        report["files"] = match_files(
            [] if inventory_failed else sources,
            local.files,
            source_hasher=remote_hash,
            on_progress=progress,
            on_hash_progress=lambda stage, completed, total: emit(
                {
                    "stage": stage,
                    "message": "skipped; incomplete inventory"
                    if inventory_failed
                    else "hashing size candidates",
                    "completed": completed,
                    "total": total,
                }
            ),
        )
    report["coverage_complete"] = not report["inventory_errors"]
    if not report["coverage_complete"]:
        for entry in report["files"]:
            entry["eligible"] = False
            entry["reason"] = "incomplete inventory may hide matching or duplicate originals"
    report["complete"] = True
    emit(
        {
            "stage": "Verification complete",
            "message": "complete inventory"
            if report["coverage_complete"]
            else "incomplete inventory; cleanup blocked",
            "completed": len(report["files"]),
            "total": len(local.files),
        }
    )
    return report
