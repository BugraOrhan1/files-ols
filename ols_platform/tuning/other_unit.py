"""Files that are no engine ECU.

Weekend measurement, 5 Dec 2026: of 17 originals whose ECU was 'not recognised', most were another control
unit of the car (airbag, radio, parking aid, tyre pressure) or an empty read. A gearbox is not named here:
the library holds real tunes of ZF and DSG units (measured: a 6HP original with Stage 1). The app told the
user to add projects of 'this ECU'; it now says what the file is. Only asked after the ECU was not recognised,
and only on text the unit itself carries.
"""

from __future__ import annotations

EMPTY_SHARE = 0.98  # this much 0xFF/0x00: an empty or failed read
_MARKS = (
    ("een radio of navigatie", (b"Lautst", b"Volume")),  # first: its menu texts name other units too
    ("een airbag-regeleenheid", (b"Airbag",)),
    ("een airbag-regeleenheid", (b"SideSensor_D", b"FrontSenso")),
    ("een parkeerhulp-regeleenheid", (b"PARKHILFE",)),
    ("een bandenspanning-/instrumentenregeleenheid", (b"Reifen-Satz",)),
)


def kind_of(data: bytes) -> str | None:
    """What the file is when it is no engine ECU, in Dutch; None when nothing says so."""

    if not data:
        return "een leeg bestand"
    if (data.count(b"\xff") + data.count(b"\x00")) >= EMPTY_SHARE * len(data):
        return "een leeg bestand (bijna alleen FF/00: de uitlezing is mislukt of bevat geen software)"
    for kind, marks in _MARKS:
        if all(mark in data for mark in marks):
            return kind
    return None
