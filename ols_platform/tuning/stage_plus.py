"""'Stage 1+' for a gearbox: higher torque limits and faster shifts together.

The user, 17 Dec 2026: the DSG tune of MAIK (a DQ381: torque limits up, shifts 10 % faster, launch rpm) is very
good; make a Stage 1+ of it for the other gearboxes, leave the DQ381 alone and call it Stage 1+. His maps are not
in them: of his 11 larger maps none is found in DQ250 or DQ200 files and at most two in a DQ500. So his values are
not copied. A Stage 1+ is a real tune for that gearbox whose name says it does the same two things.

Every change stands on the same factory bytes, and unique code or data on both sides of it says that it is the
same place; all changes in the order of the example, or nothing is made. Measured on 1,699 gearbox originals with
their own example hidden: made for 516 (DQ250 431, DQ200 35, DQ500 33, DL501 17); of 715 comparisons with a real
tune of the same file 673 went the same way for at least 90 % of the shared changes, 2 for less than half.
"""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from pathlib import Path
from typing import Any

PROFILE = "stage1#plus"
GRAM = 12                 # bytes that name a place
NEAR = 400                # ... looked for at most this far from a change
STEP = 4
MIN_ALIKE = 0.8           # of the bytes in and around the changes (measured: all that fit are above this)
MIN_CELLS = 16            # fewer changed values is a limiter, not a Stage 1+
_TORQUE = re.compile(r"(?i)\btq|int[ +-]*t(or)?q|torq|drehmoment")
_SHIFT = re.compile(r"(?i)shift ?(speed|tim|ing)|faster shift|timing|schaltzeit")
_LAUNCH = re.compile(r"(?i)\blc ?rpm|launch ?control ?rpm")
# other things in the same tune: a higher stage, rev limits, clutch pressure, switched off systems
_MORE = re.compile(r"(?i)stage ?[23]|\bst ?[23]|rpm|\brev|n-?max|vmax|[do]pf|egr|decat|\boff\b|kickdown|left ?foot|pressure|"
                   r"clutch|\dbar|\d bar|pattern|driveab|special|megaspeed")


def is_plus(version_name: str | None) -> bool:
    name = _LAUNCH.sub("LC", (version_name or "").replace("_", " "))
    return bool(_TORQUE.search(name) and _SHIFT.search(name)) and not _MORE.search(name)


def is_dq381(family_key: str) -> bool:
    return bool(re.match(r"(?i)dq ?38", family_key or ""))


def examples(package) -> list[dict[str, Any]]:
    """Every Stage 1+ example of the library: {entry, pair}; read once per package."""

    from .audit import rejected
    from .choices import is_gearbox
    from .library import load_pair
    from .naming import known_names, marked_gearbox, named_family
    from .package import known_pair_edits
    from .transfer import changed_cells, store_root_of

    found = getattr(package, "_plus_cache", None)
    if found is not None:
        return found
    out: list[dict[str, Any]] = []
    root = store_root_of(package)
    db = Path(root) / "library.sqlite3" if root else None
    if db is not None and db.exists():
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
        try:
            rows = connection.execute(
                "SELECT pair_id, original_sha256, tuned_sha256, family_key, tuned_version_name FROM pairs WHERE "
                "tuned_version_name LIKE '%tq%' OR tuned_version_name LIKE '%torq%' OR "
                "tuned_version_name LIKE '%drehmoment%' ORDER BY pair_id").fetchall()
        finally:
            connection.close()
        names, refused, seen = known_names(Path(root)), rejected(root), set()
        rows = [r for r in rows if is_plus(r[4]) and r[0] not in refused]
        wanted = {r[1] for r in rows}
        entries = {e["original_sha256"]: e for e in package.fingerprints() if e["original_sha256"] in wanted}
        for pair_id, sha, tuned_sha, family, name in rows:
            entry, family = entries.get(sha), named_family(family, sha, names)
            if entry is None or (sha, tuned_sha) in seen or is_dq381(family):
                continue
            seen.add((sha, tuned_sha))
            try:
                known = load_pair(Path(root), pair_id)
            except (OSError, ValueError, KeyError):
                continue
            mark = marked_gearbox(known.original)
            if not (mark or is_gearbox(family)) or is_dq381(mark or ""):
                continue
            edits = known_pair_edits(known)
            if edits and changed_cells(edits) >= MIN_CELLS:
                out.append({"entry": entry, "pair": {
                    "pair_id": pair_id, "project_name": known.record.get("project_name", ""),
                    "original_sha256": sha, "tuned_sha256": tuned_sha, "tuned_version_name": name, "edits": edits}})
    try:
        package._plus_cache = out
    except AttributeError:
        pass
    return out


def _moved(example: bytes, data: bytes, places) -> int | None:
    """How far the first unique piece of ``example`` at ``places`` stands from there in ``data``."""

    for at in places:
        piece = example[at:at + GRAM]
        if at < 0 or len(piece) < GRAM or len(set(piece)) < 5:
            continue
        here = data.find(piece)
        if here >= 0 and data.find(piece, here + 1) < 0 and example.find(piece) == at \
                and example.find(piece, at + 1) < 0:
            return here - at
    return None


def place(example: bytes, data: bytes, edits: list[list[Any]]) -> list[int] | None:
    """Where every change stands in ``data``: confirmed on both sides, on the same bytes and in order."""

    out: list[int] = []
    for edit in edits:
        start, before = edit[0], bytes.fromhex(edit[1])
        end = start + len(before)
        moved = _moved(example, data, range(start - GRAM, start - NEAR, -STEP))
        if moved is None or start + moved < 0 or data[start + moved:end + moved] != before \
                or _moved(example, data, range(end, end + NEAR, STEP)) != moved:
            return None
        if out and start + moved <= out[-1]:
            return None
        out.append(start + moved)
    return out


def surroundings(example: bytes, data: bytes, edits: list[list[Any]], places: list[int]) -> float:
    """Share of equal bytes in and around the changes (NEAR on both sides), rounded down.

    The program code of many gearbox files is stored encrypted or read in another form: two files with the same
    maps then look 0-5 % alike as a whole."""

    same = total = 0
    for at, edit in zip(places, edits):
        before, after = min(NEAR, edit[0], at), len(edit[1]) // 2 + NEAR
        a, b = example[edit[0] - before:edit[0] + after], data[at - before:at + after]
        total += max(len(a), len(b))
        same += sum(x == y for x, y in zip(a, b))
    return math.floor(1000 * same / total) / 1000 if total else 0.0


def make(data: bytes, package, skip: set[str] | None = None) -> dict[str, Any] | None:
    """The Stage 1+ for this gearbox file as a transfer result; None when no example fits completely.

    ``skip``: originals whose example was used for an earlier version. Of several the one nearest to the middle
    of the others is used, else the most complete."""

    from .transfer import OUTLIER_CELLS, against_others, library_original, store_root_of

    root, sha = store_root_of(package), hashlib.sha256(data).hexdigest()
    made: list[tuple[dict[str, Any], list[int], bytes]] = []
    alike: dict[str, float] = {}
    for example in examples(package):
        entry, edits = example["entry"], example["pair"]["edits"]
        if entry["original_sha256"] in (skip or ()):
            continue
        if entry["original_sha256"] == sha:
            places = [e[0] for e in edits]
        else:
            largest = sorted(edits, key=lambda e: -len(e[1]))[:4]
            if any(bytes.fromhex(e[1]) not in data for e in largest):
                continue
            try:
                original = library_original(root, entry["original_sha256"])
            except OSError:
                continue
            places = place(original, data, edits)
            if places is not None:
                alike[example["pair"]["pair_id"]] = surroundings(original, data, edits, places)
                if alike[example["pair"]["pair_id"]] < MIN_ALIKE:
                    continue
        if places is None:
            continue
        output = bytearray(data)
        for at, edit in zip(places, edits):
            output[at:at + len(edit[2]) // 2] = bytes.fromhex(edit[2])
        if not any(bytes(output) == other for _, _, other in made) or entry["original_sha256"] == sha:
            made.append((example, places, bytes(output)))
    if not made:
        return None
    pool = [m for m in made if m[0]["entry"]["original_sha256"] == sha] or made  # his own tune of this very file
    compared = against_others(data, [m[2] for m in pool])
    if compared is not None:
        keep = [i for i, c in enumerate(compared) if c["over"] < OUTLIER_CELLS] or range(len(pool))
        best = pool[min(keep, key=lambda i: (round(compared[i]["distance"], 4), -len(pool[i][1]), i))]
    else:
        best = max(pool, key=lambda m: len(m[1]))
    example, places, output = best
    entry, edits = example["entry"], example["pair"]["edits"]
    own = entry["original_sha256"] == sha
    share = 1.0 if own else min(0.999, alike[example["pair"]["pair_id"]])
    return {
        "status": "ok", "pair": example["pair"], "output": output, "missing": [], "coverage": 1.0,
        "integrity_fields": [], "attested": None, "attested_against_donor": False,
        "output_sha256": hashlib.sha256(output).hexdigest(),
        "donor": dict(entry, similarity=share, around=not own, same_offset_similarity=1.0 if own else 0.0, plus=len(made),
                      cross_size=entry["size"] != len(data)),
        "placed": [{"start": at, "end": at + len(e[2]) // 2, "donor_start": e[0],
                    "how": "zelfde plek" if at == e[0] else "verschoven",
                    "changed_bytes": sum(a != b for a, b in zip(bytes.fromhex(e[1]), bytes.fromhex(e[2])))}
                   for at, e in zip(places, edits)]}
