"""Atomic, verified export of a generated image plus a local report."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .consensus import change_overview
from . import SOFTWARE_VERSION
from .generate import GenerationResult, refresh_integrity
from .ols_versions import profile_label


class ExportBlocked(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _publish(source: Path, target: Path) -> None:
    """Move ``source`` to ``target`` without ever overwriting an existing file.

    Hard links are atomic and fail if the target exists. File systems without
    hard links (FAT32/exFAT USB sticks, some network shares) fall back to an
    exclusive create followed by a replace of that just-created placeholder.
    """

    try:
        os.link(source, target)
        source.unlink()
        return
    except FileExistsError:
        raise
    except (AttributeError, NotImplementedError, OSError):
        pass
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY)  # raises FileExistsError
    os.close(fd)
    try:
        os.replace(source, target)
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def verify_output_file(original_path: Path, output_path: Path, allowed: list[tuple[int, int]],
                       expected_sha256: str) -> dict[str, Any]:
    """Independent read route: re-read both files from disk and diff them.

    It does not reuse the generator's in-memory buffers or region logic; it
    only knows the allowed byte ranges declared in the package profile.
    """

    original = original_path.read_bytes()
    written = output_path.read_bytes()
    checks: dict[str, Any] = {}
    checks["length_equal"] = len(original) == len(written)
    checks["sha256_matches_generation"] = hashlib.sha256(written).hexdigest() == expected_sha256
    outside = 0
    changed = 0
    allowed_sorted = sorted(allowed)
    pointer = 0
    if checks["length_equal"]:
        block = 65536
        for base in range(0, len(original), block):
            a = original[base:base + block]
            b = written[base:base + block]
            if a == b:
                continue
            for i in range(len(a)):
                if a[i] != b[i]:
                    position = base + i
                    changed += 1
                    while pointer < len(allowed_sorted) and allowed_sorted[pointer][1] <= position:
                        pointer += 1
                    if not (pointer < len(allowed_sorted) and allowed_sorted[pointer][0] <= position):
                        outside += 1
    checks["changed_bytes"] = changed
    checks["changes_outside_allowed_regions"] = outside
    checks["passed"] = (
        checks["length_equal"] and checks["sha256_matches_generation"] and outside == 0 and changed > 0
    )
    return checks


def overview_note(original: bytes, output: bytes) -> str | None:
    """One line about the recognised tables, to look at first in WinOLS."""

    rows = change_overview(original, output)
    if not rows:
        return None
    shown = ", ".join(f"0x{x['start']:X} ({x['columns']}x{x['rows']}) {x['median_change']:+.0%}" for x in rows[:4])
    return f"{len(rows)} gewijzigde kaarten herkend; grootste veranderingen: {shown}. Alle kaarten staan in het rapport."


def _report(result: GenerationResult, original_path: Path, output_path: Path,
            checks: dict[str, Any], package: dict[str, Any]) -> dict[str, Any]:
    return {
        "report_type": "ols-tuner-export",
        "software_version": SOFTWARE_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "input": {"file": original_path.name, "sha256": result.input_sha256},
        "output": {"file": output_path.name, "sha256": result.output_sha256},
        "profile": profile_label(result.profile),
        "notes": result.notes,
        "package": {
            "package_id": result.package_id,
            "data_version": package.get("data_version"),
            "created_at": package.get("created_at"),
        },
        "ecu_identity": result.identity,
        "evidence_level": result.evidence_level,
        "changed_regions": [
            {k: v for k, v in change.items() if k != "map"} | (
                {"map_definition": change["map"]} if change.get("map") else {}
            )
            for change in result.changes
        ],
        "integrity": result.integrity,
        "recognised_tables": change_overview(original_path.read_bytes(), result.output),
        "verification": checks,
    }


def validate_export(result: GenerationResult, package, store) -> None:
    """The preview is not a permanent approval. Re-read the current rules at publication."""
    path = getattr(package, "path", None)
    if (package is None or package["package_id"] != result.package_id or
            (path is not None and Path(path).parent == store.packages_dir and store.active_id() != result.package_id)):
        raise ExportBlocked("package_changed", "De bibliotheek is gewijzigd. Open het bestand opnieuw.")
    if not result.integrity.get("ready_for_use") or not refresh_integrity(result, store.contracts()).integrity["ready_for_use"]:
        raise ExportBlocked("integrity_unknown", "De checksumregel ontbreekt of is ingetrokken. Controleer de instellingen.")


def verified_download(result: GenerationResult, original: Path, final: Path) -> tuple[bytes, bytes]:
    """Check the very buffers we return, including for previously exported files."""
    try:
        source = original.read_bytes()
        data = final.read_bytes()
        raw = final.with_name(final.name + ".rapport.json").read_bytes()
        report = json.loads(raw)
        valid = (len(source) == len(data) == len(result.output)
                 and hashlib.sha256(source).hexdigest() == result.input_sha256 == report["input"]["sha256"]
                 and hashlib.sha256(data).hexdigest() == result.output_sha256 == report["output"]["sha256"]
                 and data == result.output and report["output"]["file"] == final.name
                 and report["package"]["package_id"] == result.package_id
                 and report["verification"]["passed"] is True)
    except (OSError, ValueError, KeyError, TypeError):
        valid = False
    if not valid:
        raise ExportBlocked("invalid_download", "Download geblokkeerd. BIN, origineel of rapport ontbreekt of wijkt af.")
    return data, raw


def export_result(result: GenerationResult, original_path: Path, output_dir: Path,
                  output_name: str, package: dict[str, Any], *, store=None) -> tuple[Path, Path]:
    """Write ``output_name`` atomically; never overwrite; leave no partial file."""

    if store is not None:
        validate_export(result, package, store)
    if not result.integrity.get("ready_for_use"):
        raise ExportBlocked(
            "integrity_unknown",
            "Export geblokkeerd: de integriteitsmethode (checksum/handtekening) voor "
            f"familie {result.identity.get('family')} is niet bevestigd. Leg in "
            "'Bibliotheek en diagnose' vast of AutoTuner de checksum bij schrijven corrigeert.",
        )
    if hashlib.sha256(original_path.read_bytes()).hexdigest() != result.input_sha256:
        raise ExportBlocked("input_changed", "Het originele bestand is gewijzigd sinds het genereren.")
    output_dir.mkdir(parents=True, exist_ok=True)
    final = output_dir / output_name
    report_path = output_dir / (output_name + ".rapport.json")
    resolved_original = original_path.resolve()
    if final.resolve() == resolved_original:
        raise ExportBlocked("would_overwrite_original", "De uitvoer zou het origineel overschrijven.")
    if final.exists() or report_path.exists():
        raise ExportBlocked("exists", f"{final.name} bestaat al; eerdere exports worden niet overschreven.")
    fd, tmp_name = tempfile.mkstemp(dir=output_dir, prefix=".tune-", suffix=".part")
    tmp = Path(tmp_name)
    try:
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(result.output)
            handle.flush()
            os.fsync(handle.fileno())
        checks = verify_output_file(original_path, tmp, result.allowed_ranges, result.output_sha256)
        if not checks["passed"]:
            raise ExportBlocked(
                "verification_failed",
                f"Controle van het geschreven bestand mislukt: {json.dumps(checks)}",
            )
        report = _report(result, original_path, final, checks, package)
        report_tmp = output_dir / (".tune-" + os.urandom(6).hex() + ".json.part")
        report_tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            if store is not None:
                validate_export(result, package, store)
            _publish(tmp, final)
            try:
                _publish(report_tmp, report_path)
            except BaseException:
                # Never leave a BIN without its report.
                final.unlink(missing_ok=True)
                raise
        except FileExistsError as exc:
            raise ExportBlocked("exists", f"{final.name} bestaat al (gelijktijdige export).") from exc
        finally:
            if report_tmp.exists():
                report_tmp.unlink()
    except OSError as exc:
        if isinstance(exc, FileExistsError):
            raise
        raise ExportBlocked("write_failed", f"Schrijven mislukt: {exc}") from exc
    finally:
        if tmp.exists():
            tmp.unlink()
    return final, report_path
