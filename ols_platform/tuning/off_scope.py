"""Veto OFF references that known DAMOS maps tie to other protections.

This is a negative check, not certification of every unflagged byte. Names
are used only to refuse a change, never to invent an OFF modification.
"""
from __future__ import annotations

import hashlib
import json
import gzip
import re
from pathlib import Path, PureWindowsPath

_PROTECTED = re.compile(r"(?i)(brk|brake|brem|pesp|(?:^|[_.])esp|engprt|engprot|motor.?schutz|"
                        r"immo|wegfahr|(?:^|[_.])wfs|nmax|vmax|overspeed|over.?rev)")


def protected_maps(maps):
    return sorted({m["name"] for m in maps
                   if _PROTECTED.search(m["name"]) or _PROTECTED.search(m.get("desc", ""))})


def _source_path(source: str, root: Path) -> str:
    """Resolve a drive path on the same explicit Windows drive share."""
    first, separator, member = source.partition("::")
    drive = PureWindowsPath(first).drive
    share = PureWindowsPath(root).drive
    if (share.startswith("\\\\") and len(drive) == 2 and drive[1] == ":"
            and share.rsplit("\\", 1)[-1].rstrip("$").casefold() == drive[0].casefold()):
        first = str(Path(share + "\\") / str(PureWindowsPath(first).relative_to(drive + "\\")))
    return first + (separator + member if separator else "")


def audit_reference(original: bytes, output: bytes, package) -> dict:
    from . import damos as D, damos_maps as M
    from .generate import GenerationRejected

    path = getattr(package, "path", None)
    if path is None:
        return {"status": "NOT_ASSESSED", "reason": "Geen gekoppelde DAMOS-opslag."}
    root = Path(path).parent.parent
    hits_path = root / D.LIBRARY_FILE
    if not hits_path.exists():
        return {"status": "NOT_ASSESSED", "reason": "Geen DAMOS-koppelingen beschikbaar."}
    try:
        with gzip.open(hits_path, "rt", encoding="utf-8") as handle:
            hits = json.load(handle).get("hits", {})
        hit = hits.get(hashlib.sha256(original).hexdigest())
        if hit is None:
            return {"status": "NOT_ASSESSED", "reason": "Geen DAMOS gekoppeld aan deze exacte invoer."}
        with gzip.open(root / D.INDEX_FILE, "rt", encoding="utf-8") as handle:
            items = json.load(handle).get("items", [])
        item = next((i for i in items if i.get("path") == hit["path"] and not i.get("skip")), None)
        if item is None:
            raise ValueError("Gekoppelde DAMOS ontbreekt in de index.")
        source = _source_path(item["path"], root)
        if D.source_stamp(source) != (item["mtime"], item["size"]):
            raise ValueError("DAMOS is gewijzigd sinds indexering; werk de bibliotheek bij.")
        match = D.match(original, [item])
        if match is None or match[1] != hit["shift"]:
            raise ValueError("Softwarestempel of adresvertaling van de DAMOS komt niet overeen.")
        # Read-only: do not update a shared production cache from this check.
        definitions = M.details(source, None)
        maps = M.changed_characteristics(original, output, definitions, hit["shift"])
        blocked = protected_maps(maps)
        if blocked:
            raise GenerationRejected("off_protected_maps", "OFF-referentie wijzigt ook kaarten van andere "
                                     "diagnoses/beveiligingen: " + ", ".join(blocked[:8]),
                                     {"maps": blocked, "damos": item["path"]})
        return {"status": "NO_KNOWN_PROTECTED_MAP_HIT", "damos": item["path"],
                "changed_maps": len(maps), "functional_validation": False}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise GenerationRejected("off_scope_unknown", f"DAMOS-controle van de OFF-referentie mislukt: {exc}") from exc
