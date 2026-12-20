"""Stronger or softer versions of a real tune, and TEST tunes.

A tune changes cells of tables (maps and curves). Scaling a tune moves every
such changed cell further from (factor > 1) or back toward (factor < 1) its
stock value by the same share of the tuner's own change:

    new = stock + factor * (tuned - stock)

Only cells inside smooth tables are scaled. Single values, switches, code
patches and anything that does not look like a table stay exactly as in the
real tune, so limiters (rev limit, Vmax) and on/off switches never move.

A TEST tune is made when the library cannot prove the asked tune for this
file: a wider search for an example (lower similarity, at least
``TEST_MIN_COVERAGE`` of its changes placed). It is always labelled TEST and
must be tried on the car first. When even that finds no example, the
damos TEST (``damos_test``) may still make one by map name, from tunes of
other software of the same ECU type.

Stage 2 is never made by raising Stage 1 further: in 22,800 maps that both
Stage 1 and Stage 2 of the same project change, Stage 2 goes further than
Stage 1 in only 29 %; in 34 % it changes less (e.g. ignition with more boost).

Emission-related tunes, code/switch features and Nmax never get a TEST.
"""

from __future__ import annotations

import hashlib
import struct
from typing import Any

from .learn import _roughness, _words
from .maps import NO_MAP_KNOWLEDGE_PARTS
from .ols_versions import profile_label, split_strength

# Pop & Bang: every press of Harder/Zachter is one step of 15 % of the real tune's change,
# from 25 % (still pops, very mild) up to at most twice the real tune.
POP_STEP = 0.15
POP_MIN = 0.25
POP_MAX = 2.0


def pop_factor(level: int) -> float:
    """Factor after ``level`` presses (negative: softer)."""

    return round(min(POP_MAX, max(POP_MIN, 1 + POP_STEP * level)), 3)


def strength_label(factor: float) -> str:
    """'sterkte 130%' - how strong compared with the real tune."""

    return f"sterkte {round(factor * 100)}%"


# Wider search for a TEST tune (normal: 0.70), down to the floor practice also tests. On hidden real tunes
# (practice, library af8d28f8) transfers from 30-50 % similar examples moved 84-85 % of shared cells the same way
# as the real tune, as from 50-70 % (82-83 %); above 70 % it is 99 %. Changes are still only placed on the
# example's own original bytes or map axes: nothing is invented.
TEST_MIN_SIMILARITY = 0.3
TEST_MIN_COVERAGE = 0.9    # ... but at least this share of the example's changes placed
MIN_CELLS = 4              # a changed run shorter than this is a single value or switch: never scaled
TABLE_ROUGHNESS = 0.25     # the same smoothness test as for recalculated maps (transfer._is_table)
WINDOW = 16                # bytes of stock data on each side used to judge a table
RUN_GAP = 4                # changed bytes closer than this belong to one table
SENTINELS = frozenset({0x0000, 0x7FFF, 0x8000, 0xFFFF})
MAX_STEP = 0x4000          # a larger change is a sign flip or wrap: never scaled


def _runs(original: bytes, tuned: bytes) -> list[tuple[int, int]]:
    runs: list[list[int]] = []
    size = min(len(original), len(tuned))
    for block in range(0, size, 4096):  # equal blocks hold no change: skipped whole
        end = min(block + 4096, size)
        if original[block:end] == tuned[block:end]:
            continue
        for i in range(block, end):
            if original[i] == tuned[i]:
                continue
            if runs and i - runs[-1][1] < RUN_GAP:
                runs[-1][1] = i + 1
            else:
                runs.append([i, i + 1])
    return [(s, e) for s, e in runs]


def _layout(original: bytes, start: int, end: int) -> tuple[int, str] | None:
    """(cell width, byte order) of the table around a changed run, or None
    when it does not look like a table."""

    lo, hi = max(0, start - WINDOW) & ~1, min(len(original), end + WINDOW + 1) & ~1
    window = original[lo:hi]
    if len(window) < 12:
        return None
    rough16 = {e: _roughness(_words(window, e)) for e in ("little", "big")}
    endian = min(rough16, key=lambda e: (rough16[e], e))
    rough8 = _roughness(list(window))
    if rough16[endian] <= TABLE_ROUGHNESS and rough16[endian] <= rough8:
        return 2, endian
    if rough8 <= TABLE_ROUGHNESS:
        return 1, "big"
    return None


def scale(original: bytes, tuned: bytes, factor: float) -> tuple[bytes, dict[str, Any]]:
    """The tune with every changed table cell scaled by ``factor``."""

    out = bytearray(tuned)
    stats = {"tables": 0, "cells": 0, "kept_runs": 0, "kept_cells": 0, "ranges": []}
    for start, end in _runs(original, tuned):
        layout = _layout(original, start, end)
        if layout is None:
            stats["kept_runs"] += 1
            continue
        width, endian = layout
        lo = start - (start % width)
        hi = end + (-end % width)
        cells = (hi - lo) // width
        if cells < MIN_CELLS:
            stats["kept_runs"] += 1
            continue
        fmt = ("<" if endian == "little" else ">") + ("H" if width == 2 else "B") * cells
        stock = struct.unpack(fmt, original[lo:hi])
        tune = struct.unpack(fmt, tuned[lo:hi])
        top = 0xFFFF if width == 2 else 0xFF
        half = 0x7FFF if width == 2 else 0x7F
        new = list(tune)
        scaled = 0
        for i, (o, t) in enumerate(zip(stock, tune)):
            if o == t:
                continue
            if abs(t - o) > (MAX_STEP if width == 2 else 0x40) or (width == 2 and (o in SENTINELS or t in SENTINELS)) \
                    or (width == 1 and (o in (0, top) or t in (0, top))):
                stats["kept_cells"] += 1
                continue
            value = round(o + factor * (t - o))
            if max(o, t) <= half:
                value = min(value, half)  # never across the sign boundary of a signed table
            value = max(0, min(top, value))
            if value != t:
                new[i] = value
                scaled += 1
        if scaled:
            out[lo:hi] = struct.pack(fmt, *new)
            stats["tables"] += 1
            stats["cells"] += scaled
            stats["ranges"].append((lo, hi))
    return bytes(out), stats


def strength_note(factor: float, stats: dict[str, Any], what: str) -> str:
    share = f"{abs(factor - 1):.0%}"
    way = "meer" if factor > 1 else "minder"
    kept = f"; {stats['kept_runs']} losse waarden/schakelaars ongewijzigd gelaten" if stats["kept_runs"] else ""
    text = (f"{what}: {stats['cells']} waarden in {stats['tables']} kaarten {share} {way} veranderd dan in de echte "
            f"tune{kept}.")
    if factor > 1:
        text += " Harder dan een echte tune is niet bewezen: eerst op de auto testen."
    return text


def scale_result(data: bytes, result, factor: float, what: str):
    """``result`` with its table changes scaled (before checksum correction)."""

    output, stats = scale(data, result.output, factor)
    if not stats["cells"]:
        from .generate import GenerationRejected

        raise GenerationRejected("nothing_to_scale", f"{what}: deze tune heeft geen kaarten die zachter of harder "
                                 "gemaakt kunnen worden (alleen losse waarden of schakelaars).")
    result.output = output
    result.output_sha256 = hashlib.sha256(output).hexdigest()
    result.allowed_ranges = sorted({tuple(r) for r in result.allowed_ranges} | set(stats["ranges"]))
    result.identity = dict(result.identity, strength=factor)
    result.notes.append(strength_note(factor, stats, what))
    return result


def test_allowed(profile: str) -> bool:
    base, _strength = split_strength(profile.partition("@")[0])
    return not NO_MAP_KNOWLEDGE_PARTS.intersection(base.split("+"))


def _nearby(data: bytes, profile_name: str, package, contracts, refused, options: dict[str, Any]):
    """A TEST from an example that is the same only in and around its maps (``nearby``), or a combination of which
    the stage is made as usual and the extra that way. None when there is none or the file may be tuned already."""

    from . import nearby
    from .compose import parts_of
    from .generate import FINAL_CODES, GenerationRejected, _by_transfer, _compose, _generate_single, _library_original
    from .maps import store_root_of

    base, at, _pair = profile_name.partition("@")
    parts = parts_of(base)
    extras = [p for p in parts if p in nearby.ENGINE] or [base]
    if at or nearby.load(store_root_of(package)) is None \
            or not any(nearby.kind_of(p, g) for p in extras for g in (False, True)):
        return None
    single = {k: options.get(k) for k in ("hint", "min_similarity", "min_coverage", "family_floor")}
    try:  # a tuned file never gets a TEST; the plain Stage 1 knows best whether it is one
        _generate_single(data, "stage1", package, contracts, **single)
    except GenerationRejected as exc:
        if exc.code.startswith("input_") or exc.code in FINAL_CODES and not _library_original(data, package):
            return None
    made = []

    def one(name: str, earlier):
        # engine or gearbox needs no guess: places proven on both sides only exist in a file of the same kind
        chosen = next((c for g in (False, True) if nearby.kind_of(name, g)
                       for c in [nearby.make(data, name, package, g)] if c is not None), None)
        if chosen is None:
            raise earlier
        result = _by_transfer(data, name, package, contracts, "", None, None, None, chosen=chosen)
        result.notes.insert(0, nearby.note(chosen))
        made.append(name)
        return result

    try:
        result = _compose(data, base, parts, package, contracts, refused, single, otherwise=one) if parts \
            else one(base, refused)
    except GenerationRejected:
        return None
    if not made:  # nothing of it came this way: the ordinary refusal stands
        return None
    result.notes.insert(0, f"TEST: {profile_label(base)} is voor dit bestand niet bewezen ({refused.message})")
    result.evidence_level = "TEST"
    return result


def make_test(data: bytes, profile_name: str, package, contracts, refused, options: dict[str, Any]):
    """A TEST tune for a profile the library cannot prove for this file."""

    from .generate import GenerationRejected, _generate

    wider = dict(options, min_similarity=min(TEST_MIN_SIMILARITY, options.get("min_similarity") or 1.0), family_floor=None,
                 min_coverage=min(TEST_MIN_COVERAGE, options.get("min_coverage") or 1.0))
    try:
        result = _generate(data, profile_name, package, contracts, **wider)
        warning = next((n for n in result.notes if n.startswith("WAARSCHUWING")), None)
        if warning:  # other examples contradict it, or the file may be tuned: not even as a TEST
            raise GenerationRejected("test_contradicted", warning)
        result.notes.insert(0, f"TEST: {profile_label(profile_name)} is voor dit bestand niet bewezen ({refused.message}) "
                               "Deze tune is ruimer gezocht: van een minder gelijkend voorbeeld overgezet. Eerst op de "
                               "auto testen.")
        result.evidence_level = "TEST"
        return result
    except GenerationRejected as exc:
        if exc.code in ("already_tuned", "partially_tuned", "possibly_tuned", "other_modification_present") \
                or exc.code.startswith("input_"):
            raise
        wide_refusal = exc
    near = _nearby(data, profile_name, package, contracts, refused, options)
    if near is not None:
        return near
    try:  # last try: by map name through the damos (other software of the same ECU type)
        from .damos_test import as_result

        by_name = as_result(data, profile_name, package, contracts, refused)
    except Exception:  # damos are optional: never worse than the plain refusal
        by_name = None
    if by_name is not None:
        return by_name
    why = wide_refusal.message.rpartition("Overzetten: ")[2]
    raise GenerationRejected(refused.code, f"{refused.message} Ook een TEST kan niet: ruimer gezocht (vanaf "
                             f"{wider['min_similarity']:.0%} gelijk) is er geen bruikbaar voorbeeld. {why}".rstrip(),
                             refused.details)
