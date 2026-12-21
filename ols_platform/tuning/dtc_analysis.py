"""Read-only, evidence-labelled search for diagnostic references in an ECU image.

A text string is not evidence that a DTC table or switch exists. A matched
A2L names diagnostic characteristics, but does not establish their semantics.
No bytes are decoded as binary DTCs, changed, or exported as a flash file.
"""
from __future__ import annotations

import re
from typing import Any

from . import damos

# Match whole ASCII SAE-style tokens only; binary layouts are ECU-specific.
_CODE = re.compile(rb"(?<![A-Za-z0-9])[PBCU][0-3][0-9A-F]{3}(?![A-Za-z0-9])", re.I)
_DIAGNOSTIC = re.compile(r"(?i)(?:\bdtc\b|dtc|diagnos|fehlercode|fault.?code|trouble.?code|\bdfc[_a-z0-9]*|\bdfes[_a-z0-9]*)")
MAX_RESULTS = 80


def analyze(data: bytes, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if not data:
        raise ValueError("Het bestand is leeg.")
    strings = []
    total = 0
    for match in _CODE.finditer(data):
        total += 1
        if len(strings) < MAX_RESULTS:
            strings.append({"offset": match.start(), "code": match.group().decode("ascii").upper()})
    maps = []
    found = damos.match(data, items or [])
    source = None
    if found:
        item, shift = found
        source = damos.label(item)
        for address, name, description, kind in damos.maps_of(item):
            offset = address + shift
            if 0 <= offset < len(data) and _DIAGNOSTIC.search(f"{name} {description}"):
                maps.append({"offset": offset, "name": name, "description": description, "type": kind})
    return {"damos": source, "maps": maps[:MAX_RESULTS], "maps_total": len(maps),
            "strings": strings, "strings_total": total}


def format_report(report: dict[str, Any]) -> str:
    lines = ["Alleen lezen: er is niets aan het bestand veranderd. Dit is geen DTC OFF en geen flashbestand.",
             "Een tekstcode is geen bewijs van een foutcodetabel of van een actuele storing."]
    if report["damos"]:
        lines.append(f"\nPassende A2L op basis van softwarestempel: {report['damos']}.")
        lines.append(f"Mogelijk diagnosegerelateerde A2L-kenmerken: {report['maps_total']} (naam en locatie controleren).")
        for row in report["maps"]:
            lines.append(f"  0x{row['offset']:X}  {row['name']} – {row['description']}")
    else:
        lines.append("\nGeen passende A2L gevonden: locaties van binaire DTC-tabellen zijn niet vastgesteld.")
    lines.append(f"\nTekst die op DTC-codes lijkt: {report['strings_total']} vermeldingen.")
    for row in report["strings"]:
        lines.append(f"  0x{row['offset']:X}  {row['code']} (tekst, onbevestigd)")
    if not report["strings_total"] and not report["maps_total"]:
        lines.append("Geen kandidaten gevonden. Dit betekent niet dat het bestand geen DTC-tabel heeft.")
    if report["strings_total"] > len(report["strings"]) or report["maps_total"] > len(report["maps"]):
        lines.append(f"Per categorie worden maximaal {MAX_RESULTS} resultaten getoond.")
    lines.append("Voor binaire tabellen zijn passende ECU-specifieke definities en onafhankelijke verificatie nodig.")
    return "\n".join(lines)
