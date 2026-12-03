"""A combination (e.g. Stage 1 + Vmax) from its separate tunes.

Used only when the library holds no example of the combination itself. Every
part is made on its own from the same input; the changes are joined when they
do not contradict each other. An example of part of the combination (Stage 1 +
Vmax for Stage 1 + Pop & Bang + Vmax) is used as one piece before the separate
parts are tried. Two parts that want a different value for the
same 16-bit cell cannot be joined, and nothing is averaged or guessed.
"""

from __future__ import annotations

from typing import Iterable

# Extras that are independent functions next to a stage.
COMBINABLE = ("pop_bang", "vmax", "launch_control", "hardcut", "start_stop_off")


def parts_of(profile: str) -> list[str]:
    """The separate tunes of a combination that may be joined; else []."""

    parts = profile.split("+")
    if len(parts) < 2 or len(set(parts)) != len(parts):
        return []
    if any(part not in COMBINABLE and not part.startswith("stage") for part in parts):
        return []
    return parts if sum(part.startswith("stage") for part in parts) <= 1 else []


def groupings(parts: list[str]) -> list[list[str]]:
    """Ways to make a combination from smaller tunes, fewest pieces first.

    A piece is itself a tune name (``stage1+vmax``) in the order of the
    combination, so an example of part of the combination is used as one
    piece. The last grouping is always the separate parts; the combination
    itself is never one of them."""

    def split(items: list[str]) -> list[list[list[str]]]:
        if not items:
            return [[]]
        first, rest = items[0], items[1:]
        out = []
        for tail in split(rest):
            out.append([[first]] + tail)
            for i in range(len(tail)):
                out.append(tail[:i] + [[first] + tail[i]] + tail[i + 1:])
        return out

    order = {p: i for i, p in enumerate(parts)}
    ways = [sorted(("+".join(sorted(g, key=order.get)) for g in way), key=lambda n: order[n.split("+")[0]])
            for way in split(list(parts)) if len(way) > 1]
    return sorted(ways, key=len)


_BLOCK = 4096  # even: equal blocks are skipped whole (a tune changes kilobytes of megabytes)


def changed_cells(original: bytes, output: bytes) -> dict[int, bytes]:
    cells: dict[int, bytes] = {}
    for block in range(0, len(original), _BLOCK):
        end = min(block + _BLOCK, len(original))
        if original[block:end] == output[block:end]:
            continue
        for i in range(block, end, 2):
            if original[i:i + 2] != output[i:i + 2]:
                cells[i] = output[i:i + 2]
    return cells


def join(original: bytes, outputs: Iterable[bytes]) -> tuple[bytes, list[int]]:
    """(joined image, cells that two parts set differently)."""

    result = bytearray(original)
    seen: dict[int, bytes] = {}
    conflicts: list[int] = []
    for output in outputs:
        if len(output) != len(original):
            raise ValueError("Delen met verschillende lengte.")
        for at, value in changed_cells(original, output).items():
            if seen.setdefault(at, value) != value:
                conflicts.append(at)
                continue
            result[at:at + len(value)] = value
    return bytes(result), conflicts


def offered(profiles: list[str]) -> list[str]:
    """Combinations of a stage with one or two extras that can be tried
    because their parts are available and no example exists yet."""

    stages = [p for p in profiles if p.startswith("stage") and "+" not in p]
    extras = [p for p in COMBINABLE if p in profiles]
    out = []
    for stage in stages:
        for i, first in enumerate(extras):
            out.append(f"{stage}+{first}")
            out.extend(f"{stage}+{first}+{second}" for second in extras[i + 1:])
    return [p for p in out if p not in profiles]
