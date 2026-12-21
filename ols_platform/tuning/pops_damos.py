"""Pops checked with the damos, and Burble (pops with the ignition no later than -15°).

Real pop & bang tunes in the library often do more than pops (measured 3 Dec
2026 with the damos): a higher rev limiter (6550 -> 7200 1/min), Vmax opened,
the catalyst diagnosis switched off (NKTDMN 1000 -> 10200 1/min). With a damos
of the file's own software those maps are known by name and left at stock, so
a pops file is pops only (the user: pops never with Vmax).

Burble: the same pops, but no ignition angle later than -15° where the pops
tune put it later (stock values that already were later stay as they are). It
needs the damos for the angle in degrees; without one there is no Burble.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

BURBLE_DEGREES = -15.0
BURBLE = "burble"

_IGNITION_NAME = re.compile(r"(?i)^(kf_?d?zw|kl_?d?zw|zw_|ign)")
_IGNITION_TEXT = re.compile(r"(?i)(z(ü|ue|u|\W)ndwinkel|zuendwinkel|ignition|spark advance)")
_DEGREES = re.compile(r"(?i)(grad|deg|°|�|\xb0)")


def damos_of(data: bytes, package) -> tuple[dict[str, Any], int, str] | None:
    """(damos details, shift, label) of this file's own software, or None."""

    from . import damos as D
    from . import damos_maps as M
    from .damos_test import _index_items, _loaded
    from .maps import store_root_of

    root = store_root_of(package, require_maps=False)  # A2L indexing can finish before map learning.
    if root is None:
        return None
    items = _loaded(Path(root) / D.INDEX_FILE, _index_items)
    if not items:
        return None
    # every pops choice of a file asks again (pops, burble, each strength): searched once per file
    key = (str(root), id(items), hashlib.sha256(data).digest())
    if key not in _FOUND:
        if len(_FOUND) >= 16:
            _FOUND.clear()
        _FOUND[key] = D.find(data, items)
    found = _FOUND[key]
    if found is None:
        return None
    target, shift = found
    return M.details(target["path"], root), shift, D.label(target)


_FOUND: dict[tuple, Any] = {}


def is_ignition(name: str, item: dict[str, Any], d: dict[str, Any]) -> bool:
    unit = (d["conversions"].get(item.get("conv")) or {}).get("unit") or ""
    named = bool(_IGNITION_NAME.search(name) or _IGNITION_TEXT.search(item.get("desc") or ""))
    return named and bool(_DEGREES.search(unit))


def _set(result, data: bytes, output: bytes, note: str):
    result.output = output
    result.output_sha256 = hashlib.sha256(output).hexdigest()
    result.notes.append(note)
    return result


def clean_pops(data: bytes, result, package, found=None):
    """The pops tune without changes to limiters, Vmax, diagnostics and emission maps (by damos name)."""

    from .damos_test import blocked
    from .damos_maps import changed_characteristics
    from .generate import GenerationRejected

    found = found if found is not None else damos_of(data, package)
    if found is None:
        result.notes.append("Pops niet nagekeken met een damos (geen damos van deze software): begrenzers en "
                            "diagnose kon de app niet op naam controleren.")
        return result
    d, shift, label = found
    out = bytearray(result.output)
    removed = []
    for where in changed_characteristics(data, result.output, d, shift):
        item = d["characteristics"][where["name"]]
        if blocked(where["name"], item.get("desc", "")):
            out[where["offset"]:where["offset"] + where["size"]] = data[where["offset"]:where["offset"] + where["size"]]
            removed.append(where["name"])
    if not removed:
        result.notes.append(f"Pops nagekeken met damos {label}: alleen pops-kaarten, geen begrenzers of diagnose.")
        return result
    if bytes(out) == data:
        raise GenerationRejected("pops_only_limiters", "Deze pops-tune verandert alleen begrenzers of diagnose "
                                 f"({', '.join(sorted(removed)[:6])}); dat maakt de app niet.")
    shown = ", ".join(sorted(removed)[:12]) + (f" en {len(removed) - 12} meer" if len(removed) > 12 else "")
    return _set(result, data, bytes(out),
                f"Pops nagekeken met damos {label}: {len(removed)} kaart(en) die geen pops zijn op origineel gelaten "
                f"(toeren-/snelheidsbegrenzer, diagnose, katalysator of emissie): {shown}.")


RETARD_MIN, RETARD_MAX = -30.0, -5.0   # the choice 'ignition no later than': only ever less retard than the real tune


def burble(data: bytes, result, package, degrees: float = BURBLE_DEGREES, found=None, as_burble: bool = True):
    """The (cleaned) pops tune with no ignition angle later than ``degrees`` where the pops made it later.

    ``as_burble`` False: Pop & Bang with the user's own limit; the tune keeps its name."""

    from .damos_maps import changed_characteristics
    from .damos_test import _phys, _to_raw, _write
    from .generate import GenerationRejected

    found = found if found is not None else damos_of(data, package)
    if found is None:
        raise GenerationRejected("burble_no_damos", "Burble kan alleen met een damos van deze software: zonder damos "
                                 "weet de app niet welke kaarten de ontsteking in graden zijn.")
    d, shift, label = found
    out = bytearray(result.output)
    maps, cells = [], 0
    for where in changed_characteristics(data, result.output, d, shift):
        item = d["characteristics"][where["name"]]
        if not is_ignition(where["name"], item, d):
            continue
        stock, tuned = _phys(data, where), _phys(result.output, where)
        if stock is None or tuned is None:
            continue
        new = [t if t >= min(s, degrees) else min(s, degrees) for s, t in zip(stock, tuned)]
        changed = sum(abs(a - b) > 1e-9 for a, b in zip(new, tuned))
        if not changed:
            continue
        _write(out, where, [_to_raw(v, where) for v in new])
        maps.append(f"{where['name']} {min(tuned):.1f}° -> {min(new):.1f}°")
        cells += changed
    if not maps:
        raise GenerationRejected("burble_same_as_pops", f"De pops van dit bestand gaan niet later dan {degrees:.0f}°; "
                                 "Burble zou hetzelfde zijn als Pop & Bang.")
    shown = "; ".join(maps[:10]) + (f" en {len(maps) - 10} meer" if len(maps) > 10 else "")
    if not as_burble:
        result.identity = dict(result.identity, retard=degrees)
        return _set(result, data, bytes(out),
                    f"Ontsteking begrensd: niet later dan {degrees:.0f}° (damos {label}): {cells} waarden in "
                    f"{len(maps)} ontstekingskaarten minder laat dan in de echte tune: {shown}. Eerst op de auto testen.")
    result.profile = BURBLE
    result.identity = dict(result.identity, burble=degrees)
    return _set(result, data, bytes(out),
                f"Burble: de pops met de ontsteking niet later dan {degrees:.0f}° (damos {label}): {cells} waarden in "
                f"{len(maps)} ontstekingskaarten: {shown}. Eerst op de auto testen.")
