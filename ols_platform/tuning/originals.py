"""Immutable intake snapshots. Restore means the loaded bytes, never factory software.

Compatibility here means the exact intake context (SHA-256), not flash suitability.
Unknown ECU identity, software and read form remain explicitly unknown.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from .ecu_fingerprint import extract_identifiers


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _publish_bytes(path: Path, data: bytes) -> None:
    from .export import _publish

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".intake-")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if tmp.read_bytes() != data:
            raise ValueError("Archiefcontrole mislukt.")
        _publish(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def archive(root: Path, data: bytes) -> dict:
    ids = [asdict(item) for item in extract_identifiers(data)]
    record = {
        "schema": 1, "sha256": _sha(data), "size": len(data),
        "ecu_identity": [i for i in ids if i["field"] in ("ecu_type", "hw_number")] or "unknown",
        "software_version": [i for i in ids if i["field"] == "sw_number"] or "unknown",
        "read_form": "unknown", "identity_status": "pattern_unvalidated",
        "factory_software": "not_established", "payload": base64.b64encode(data).decode("ascii"),
    }
    encoded = json.dumps(record, sort_keys=True, ensure_ascii=True).encode("utf-8")
    digest = _sha(encoded)
    path = Path(root) / "originals" / (digest + ".json")
    try:
        _publish_bytes(path, encoded)
    except FileExistsError:
        if path.read_bytes() != encoded:
            raise ValueError("Bestaand archief is beschadigd; niet overschreven.")
    return {"path": str(path), "manifest_sha256": digest, "input_sha256": record["sha256"]}


def read_archive(receipt: dict, expected_input_sha256: str) -> bytes:
    encoded = Path(receipt["path"]).read_bytes()
    if _sha(encoded) != receipt["manifest_sha256"]:
        raise ValueError("Archiefintegriteit mislukt.")
    record = json.loads(encoded)
    data = base64.b64decode(record["payload"], validate=True)
    if (record["schema"] != 1 or len(data) != record["size"]
            or _sha(data) != record["sha256"] or record["sha256"] != receipt["input_sha256"]):
        raise ValueError("Archiefintegriteit mislukt.")
    if record["sha256"] != expected_input_sha256:
        raise ValueError("Archief hoort niet bij deze ingelezen toestand; herstel geblokkeerd.")
    return data


def restore(receipt: dict, expected_input_sha256: str, target: Path) -> Path:
    data = read_archive(receipt, expected_input_sha256)
    # Exclusive publication also refuses the original source and earlier exports.
    _publish_bytes(target, data)
    return target


def intake(root: Path, data: bytes, name: str) -> tuple[Path, dict]:
    receipt = archive(root, data)
    name = Path(name).name
    if not name or name in (".", ".."):
        raise ValueError("Ongeldige invoernaam.")
    path = Path(root) / "intake" / receipt["manifest_sha256"] / name
    try:
        _publish_bytes(path, data)
    except FileExistsError:
        if path.read_bytes() != read_archive(receipt, receipt["input_sha256"]):
            raise ValueError("Ingelezen kopie is gewijzigd; niet overschreven.")
    return path, receipt
