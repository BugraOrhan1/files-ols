"""A separate tuning derived from a combination a tuner made (4 Dec 2026: the user wants every car).

Many originals have Vmax, pops or start/stop only inside a combination ('Stage 1 + Vmax') while the same
original also has the version without it ('Stage 1'). When the combination holds that base version unchanged,
the cells it sets on top are the separate tuning: a real tuner's values, isolated without guessing. Measured on
the library: about 400 more originals get a Vmax example and about 585 a Pop & Bang example.

Nothing is derived when the base is not inside the combination (the tuner then made two different stages), when
the rest is larger than that kind of tuning ever is (it then holds more than the name says), for emission parts,
or for pops on a diesel. A derived example is stored as a pair of its own whose version name starts with
``MARK`` and says what it came from; :func:`.ols_versions.classify_profile` reads its tuning from that name.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any, Callable

from .learn import TrainingPair, diff_regions

MARK = "afgeleid:"
# the separate tunings that are derived, with the most bytes such a tuning changes on its own
MAX_EXTRA = {"vmax": 64, "start_stop_off": 64, "launch_control": 2048, "pop_bang": 4096, "e85": 8192}
MAX_DISAGREE = 16     # bytes both versions set differently (their own checksum fields)
BASES_TRIED = 6
COMBINATIONS_TRIED = 4
TRIED = "afgeleid_bekeken.txt"   # combinations that gave nothing, so a next round does not load them again


def derived_name(part: str, combination: str, base: str) -> str:
    return f"{MARK}{part}: '{combination}' zonder '{base}'"


def part_of_name(name: str) -> str | None:
    """The tuning of a derived version name, else None."""

    if not (name or "").startswith(MARK):
        return None
    return name[len(MARK):].split(":", 1)[0].strip() or None


def _cells(original: bytes, tuned: bytes) -> set[int]:
    """Even offsets of the 16-bit cells ``tuned`` changed."""

    out: set[int] = set()
    for start, end in diff_regions(original, tuned, 0):
        out.update(range(start - start % 2, end, 2))
    return out


def separate(original: bytes, base: bytes, combination: bytes, part: str) -> tuple[bytes | None, str]:
    """``original`` with only what ``combination`` sets on top of ``base``; (None, why) when that is not clean."""

    if not (len(original) == len(base) == len(combination)):
        return None, "andere lengte"
    base_cells, all_cells = _cells(original, base), _cells(original, combination)
    disagree = sum(2 for at in base_cells if combination[at:at + 2] != base[at:at + 2])
    if disagree > MAX_DISAGREE:
        return None, f"de combinatie bevat de basisversie niet ({disagree} bytes anders)"
    extra = sorted(all_cells - base_cells)
    if not extra:
        return None, "de combinatie zet niets extra"
    if 2 * len(extra) > MAX_EXTRA[part]:
        return None, f"de rest is te groot voor {part} ({2 * len(extra)} bytes)"
    out = bytearray(original)
    for at in extra:
        out[at:at + 2] = combination[at:at + 2]
    return bytes(out), f"{2 * len(extra)} bytes; {disagree} bytes van de basis anders"


def plain(parts: list[str]) -> bool:
    """Only stages and the tunings derived here: a combination that also switches something off (emission
    parts, fault codes, a changed rev limit) is never taken apart, its values were made for that car."""

    return all(p in MAX_EXTRA or (p.startswith("stage") and p[5:].isdigit()) for p in parts)


def candidates(rows: list[dict[str, Any]], is_diesel: Callable[[str], bool]) -> list[tuple[str, dict, list[dict]]]:
    """(part, combination row, base rows) for one original's library rows: every part it has only in combination."""

    have = {row["profile"] for row in rows}
    out = []
    for part in MAX_EXTRA:
        if part in have or (part == "pop_bang" and any(is_diesel(r["family_key"]) for r in rows)):
            continue
        found = 0
        for row in rows:
            parts = row["profile"].split("+")
            if part not in parts or len(parts) < 2 or part_of_name(row["name"]) or not plain(parts):
                continue
            wanted = "+".join(p for p in parts if p != part)
            bases = sorted((b for b in rows if b["profile"] == wanted and not part_of_name(b["name"])),
                           key=lambda b: b["project"] != row["project"])[:BASES_TRIED]
            if bases:
                out.append((part, row, bases))
                found += 1
                if found >= COMBINATIONS_TRIED:
                    break
    return out


def attempt_key(part: str, combination: dict, bases: list[dict]) -> str:
    """Retry a failed comparison whenever the actual base examples change.

    Counting bases alone misses replacements and changes in their ordering.
    Version the key when the comparison rules change so old failures do not
    permanently hide newly discoverable examples.
    """

    identities = "\0".join(b["pair_id"] for b in bases)
    digest = hashlib.sha256(identities.encode("utf-8")).hexdigest()[:24]
    return f"v2:{combination['pair_id']}:{part}:{digest}"


def derive_all(root: Path, progress: Callable[[str], None] | None = None,
               stop: Callable[[], bool] | None = None, limit: int | None = None) -> dict[str, int]:
    """Store every clean derived pair of the library at ``root``; {'part': new pairs}. Runs again safely: an
    original that already has the separate tuning (also a derived one) is skipped."""

    from .library import _now, load_pair, save_pair
    from .ready_made import is_diesel

    say = progress or (lambda message: None)
    db = sqlite3.connect(root / "library.sqlite3", timeout=60)
    by: dict[str, list[dict[str, Any]]] = {}
    for row in db.execute("SELECT pair_id,project_sha256,original_sha256,profile,tuned_version_name,source,"
                          "family_key,variant_key,project_name FROM pairs"):
        by.setdefault(row[2], []).append({
            "pair_id": row[0], "project": row[1], "profile": row[3], "name": row[4] or "", "source": row[5],
            "family_key": row[6] or "", "variant_key": row[7], "project_name": row[8] or ""})
    made: dict[str, int] = {}
    looked = 0
    tried_file = root / TRIED
    try:
        tried = set(tried_file.read_text(encoding="utf-8").split())
    except OSError:
        tried = set()
    try:
        for sha, rows in by.items():
            todo = candidates(rows, is_diesel)
            if not todo:
                continue
            cache: dict[str, bytes] = {}
            done_parts: set[str] = set()
            for part, combo_row, bases in todo:
                # Retry when the actual examples or comparison rules change.
                mark = attempt_key(part, combo_row, bases)
                if part in done_parts or mark in tried:
                    continue
                if stop and stop():
                    return made
                looked += 1
                try:
                    combo = load_pair(root, combo_row["pair_id"], cache)
                except (OSError, ValueError, KeyError):
                    continue
                for base_row in bases:
                    try:
                        base = load_pair(root, base_row["pair_id"], cache)
                    except (OSError, ValueError, KeyError):
                        continue
                    tuned, how = separate(combo.original, base.tuned, combo.tuned, part)
                    if tuned is None:
                        continue
                    tuned_sha = hashlib.sha256(tuned).hexdigest()
                    name = derived_name(part, combo_row["name"], base_row["name"])
                    record = dict(combo.record, tuned_version_name=name, tuned_sha256=tuned_sha,
                                  derived_from={"combination": combo_row["pair_id"], "base": base_row["pair_id"]},
                                  evidence=list(combo.record.get("evidence", [])) + [f"derived_part={part} ({how})"])
                    pair = TrainingPair(
                        pair_id=hashlib.sha256(f"{sha}:{tuned_sha}".encode()).hexdigest()[:16],
                        family_key=combo.family_key, variant_key=combo.variant_key, identity=combo.identity,
                        original=combo.original, tuned=tuned, profile=part, maps=combo.maps, record=record)
                    save_pair(root, pair)
                    new = db.execute(
                        "INSERT OR IGNORE INTO pairs(pair_id,source,project_sha256,original_sha256,tuned_sha256,"
                        "profile,family_key,first_seen,variant_key,project_name,tuned_version_name) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (pair.pair_id, combo_row["source"], combo_row["project"], sha, tuned_sha, part,
                         combo_row["family_key"], _now(), combo_row["variant_key"], combo_row["project_name"],
                         name)).rowcount
                    db.commit()
                    made[part] = made.get(part, 0) + new
                    done_parts.add(part)
                    break
                else:
                    tried.add(mark)
                    with tried_file.open("a", encoding="utf-8") as handle:
                        print(mark, file=handle)
                if looked % 500 == 0:
                    say(f"Afleiden: {looked} combinaties bekeken, {sum(made.values())} losse tunings afgeleid.")
                if limit is not None and sum(made.values()) >= limit:
                    return made
    finally:
        db.close()
    say("Afgeleid uit combinaties: " + (", ".join(f"{n} × {p}" for p, n in sorted(made.items())) or "niets nieuws")
        + ".")
    return made
