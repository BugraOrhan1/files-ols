"""Practice: the library tests itself and learns where transfer is reliable.

For each confirmed example (original + real tuned version) the example's own
project, its duplicates and descendants are hidden. The original is then
tuned from the rest of the library through the similarity transfer (other
software/hardware numbers included) and the result is compared byte for byte
with the real tuned version. Results are stored per example; aggregated per
ECU family they give

* a success rate and average match shown to the user, and
* a learned minimum similarity per family: the lowest similarity from which
  transfers reproduced the real tune (>= 99 %) in at least 95 % of the tests.
  Generation uses it automatically, so unreliable transfers are refused.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from .fileio import read_json, write_json

PRACTICE_VERSION = 3  # 2: placement/direction measured; 3: maps located by their axes
STATS_FILE = "practice_stats.json"
GOOD_SCORE = 0.99
TEST_MIN_SIMILARITY = 0.30  # practise over a wide range so the safe floor can be learned
MIN_TESTS_FOR_FLOOR = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS practice (
    pair_id TEXT PRIMARY KEY,
    package_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    family_key TEXT NOT NULL,
    variant_key TEXT,
    profile TEXT NOT NULL,
    status TEXT NOT NULL,
    code TEXT,
    donor_project TEXT,
    donor_variant_key TEXT,
    same_variant INTEGER,
    similarity REAL,
    coverage REAL,
    real_changed INTEGER,
    reproduced INTEGER,
    unexpected INTEGER,
    score REAL,
    seconds REAL,
    tested_at TEXT NOT NULL
);
"""
# ``practice`` holds the latest result per example (stats and floors use it). A new library
# version re-tests every example and replaced the previous version's result, so whether the
# new version tunes the same hidden examples better or worse was lost. ``practice_history``
# keeps one result per example per library version.
HISTORY_COLUMNS = ("pair_id", "package_id", "version", "family_key", "profile", "status", "code",
                   "same_variant", "similarity", "score", "direction_agreement", "tested_at")
HISTORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS practice_history (
    pair_id TEXT NOT NULL,
    package_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    family_key TEXT NOT NULL,
    profile TEXT NOT NULL,
    status TEXT NOT NULL,
    code TEXT,
    same_variant INTEGER,
    similarity REAL,
    score REAL,
    direction_agreement REAL,
    tested_at TEXT NOT NULL,
    PRIMARY KEY (pair_id, package_id, version)
);
CREATE INDEX IF NOT EXISTS practice_history_package ON practice_history(package_id, version);
"""
# Added in practice version 2; older databases get them through ALTER TABLE.
PLACEMENT_COLUMNS = ("placement_precision", "placement_recall", "direction_agreement")


def _ensure_columns(db: sqlite3.Connection) -> None:
    have = {r[1] for r in db.execute("PRAGMA table_info(practice)")}
    for column in PLACEMENT_COLUMNS:
        if column not in have:
            db.execute(f"ALTER TABLE practice ADD COLUMN {column} REAL")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='practice_history'").fetchone():
        db.executescript(HISTORY_SCHEMA)
        # results tested before the history existed are kept as the first entries
        columns = ",".join(HISTORY_COLUMNS)
        db.execute(f"INSERT OR IGNORE INTO practice_history({columns}) SELECT {columns} FROM practice")
    db.commit()


def compare_versions(db: sqlite3.Connection, new_package: str, version: int = PRACTICE_VERSION) -> dict[str, Any] | None:
    """The same hidden examples tuned by the previous library version and by ``new_package``:
    the previous version is the one with the most examples in common."""

    row = db.execute(
        "SELECT o.package_id, COUNT(*) AS n FROM practice_history o JOIN practice_history n "
        "ON n.pair_id=o.pair_id AND n.version=o.version WHERE n.package_id=? AND o.package_id<>? "
        "AND n.version=? GROUP BY o.package_id ORDER BY n DESC LIMIT 1",
        (new_package, new_package, version)).fetchone()
    if row is None:
        return None
    old_package = row[0]
    result = {"previous": old_package, "tests": 0, "good_before": 0, "good_after": 0,
              "made_before": 0, "made_after": 0, "better": 0, "worse": 0}
    for s0, sc0, s1, sc1 in db.execute(
            "SELECT o.status, o.score, n.status, n.score FROM practice_history o JOIN practice_history n "
            "ON n.pair_id=o.pair_id AND n.version=o.version WHERE n.package_id=? AND o.package_id=? AND n.version=?",
            (new_package, old_package, version)):
        before, after = (sc0 or 0.0) if s0 == "ok" else 0.0, (sc1 or 0.0) if s1 == "ok" else 0.0
        result["tests"] += 1
        result["good_before"] += before >= GOOD_SCORE
        result["good_after"] += after >= GOOD_SCORE
        result["made_before"] += s0 == "ok"
        result["made_after"] += s1 == "ok"
        result["better"] += after > before + 0.01
        result["worse"] += after < before - 0.01
    return result


def comparison_line(result: dict[str, Any] | None) -> str | None:
    if not result or not result["tests"]:
        return None
    return (f"Vergeleken met de vorige bibliotheekversie, op dezelfde {result['tests']} verborgen tunes: "
            f"≥99% gelijk {result['good_before']} → {result['good_after']}, "
            f"gemaakt {result['made_before']} → {result['made_after']}; "
            f"{result['better']} beter, {result['worse']} slechter.")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def linked_originals(rows: list[dict[str, Any]]) -> dict[str, set[str]]:
    """pair_id -> original hashes to hide when practising on that pair: the
    whole group linked by shared project, original or tuned hashes."""

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        parent[find(a)] = find(b)

    for r in rows:
        keys = [f"p:{r['project_sha256']}", f"o:{r['original_sha256']}", f"t:{r['tuned_sha256']}"]
        for k in keys[1:]:
            union(keys[0], k)
    groups: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        groups[find(f"p:{r['project_sha256']}")].add(r["original_sha256"])
    return {r["pair_id"]: groups[find(f"p:{r['project_sha256']}")] for r in rows}


def cell_score(original: bytes, ours: bytes, real: bytes) -> tuple[int, int, int]:
    """(cells the real tune changes, of those reproduced, cells we changed that
    the real tune did not). A 16-bit cell counts as reproduced when it equals
    the real value or lies within 0.5 % (rounding of recalculated maps)."""

    import struct

    from .learn import diff_regions

    real_cells = {i - i % 2 for s, e in diff_regions(original, real, 0) for i in range(s, e)}
    our_cells = {i - i % 2 for s, e in diff_regions(original, ours, 0) for i in range(s, e)}
    reproduced = 0
    for cell in real_cells:
        if ours[cell:cell + 2] == real[cell:cell + 2]:
            reproduced += 1
            continue
        if cell + 2 > len(real):
            continue
        for fmt in ("<H", ">H"):
            a = struct.unpack_from(fmt, ours, cell)[0]
            b = struct.unpack_from(fmt, real, cell)[0]
            if abs(a - b) <= max(1, 0.005 * b):
                reproduced += 1
                break
    return len(real_cells), reproduced, len(our_cells - real_cells)


def placement_score(original: bytes, ours: bytes, real: bytes) -> dict[str, float | int]:
    """Did the transfer change the right *places*, independent of the tuner's values?

    Two Stage 1 files from different tuners rarely share exact values, so the
    byte score above mostly measures "same tuner". A wrongly placed map is what
    makes a transfer dangerous; this measures that separately:

    - ``placement_precision``: share of our changed 16-bit cells that the real
      tune also changes (low = we wrote where nobody tunes).
    - ``placement_recall``: share of the real tune's cells we also changed.
    - ``direction_agreement``: in the shared cells, share moved in the same
      direction (up/down) as the real tune, judged in the byte order that
      agrees more often (maps are stored in one order per ECU).
    """

    import struct

    from .learn import diff_regions

    real_cells = {i - i % 2 for s, e in diff_regions(original, real, 0) for i in range(s, e)}
    our_cells = {i - i % 2 for s, e in diff_regions(original, ours, 0) for i in range(s, e)}
    shared = sorted(c for c in our_cells & real_cells if c + 2 <= len(original))
    best_agree = 0
    for fmt in ("<H", ">H"):
        agree = 0
        for cell in shared:
            o = struct.unpack_from(fmt, original, cell)[0]
            a = struct.unpack_from(fmt, ours, cell)[0]
            b = struct.unpack_from(fmt, real, cell)[0]
            if (a > o) == (b > o) and (a < o) == (b < o):
                agree += 1
        best_agree = max(best_agree, agree)
    return {
        "our_changed": len(our_cells),
        "shared": len(shared),
        "placement_precision": round(len(shared) / len(our_cells), 4) if our_cells else 1.0,
        "placement_recall": round(len(shared) / len(real_cells), 4) if real_cells else 1.0,
        "direction_agreement": round(best_agree / len(shared), 4) if shared else 0.0,
    }


SAFE_PLACEMENT = 0.90  # precision and direction agreement for a "safely placed" transfer


_WORKER: dict[str, Any] = {}


def _init_worker(store_root: str, package_path: str) -> None:
    from .naming import known_names
    from .package import read_package

    _WORKER["root"] = Path(store_root)
    _WORKER["package"] = read_package(Path(package_path))
    _WORKER["names"] = known_names(Path(store_root))
    _WORKER["key"] = (str(store_root), str(package_path))


def practice_pair(task: dict[str, Any]) -> dict[str, Any]:
    """Tune one hidden example from the rest of the library and score it."""

    from .evaluate import compare_to_reference
    from .library import load_pair
    from .naming import named_family
    from .transfer import transfer

    if _WORKER.get("key") != (str(task["store_root"]), str(task["package_path"])):  # never another library's
        _init_worker(task["store_root"], task["package_path"])
    started = time.monotonic()
    pair = load_pair(_WORKER["root"], task["pair_id"])
    pair.family_key = named_family(pair.family_key, pair.record["original_sha256"], _WORKER["names"])
    result: dict[str, Any] = {"pair_id": pair.pair_id, "family_key": pair.family_key,
                              "variant_key": pair.variant_key, "profile": task["profile"]}
    try:
        outcome = transfer(pair.original, task["profile"], _WORKER["package"], exclude=set(task["exclude"]),
                           min_similarity=TEST_MIN_SIMILARITY, min_coverage=0.0)
    except Exception as exc:  # recorded, practice continues
        outcome = {"status": "failed", "code": "error", "reason": str(exc)}
    if outcome["status"] != "ok":
        result.update(status="failed", code=outcome.get("code"), score=0.0, similarity=None, coverage=None)
    else:
        cmp = compare_to_reference(pair.original, outcome["output"], pair.tuned)
        changed, reproduced, unexpected = cell_score(pair.original, outcome["output"], pair.tuned)
        result["byte_exact"] = round(cmp["reproduction_ratio"], 4)
        result.update(placement_score(pair.original, outcome["output"], pair.tuned))
        donor = outcome["donor"]
        result.update(
            status="ok", code=None, donor_project=donor.get("project"),
            donor_variant_key=next((v["variant_key"] for _f, v in _WORKER["package"].variants()
                                    if v["variant_id"] == donor["variant_id"]), None),
            similarity=donor["similarity"], coverage=round(outcome["coverage"], 4),
            real_changed=changed, reproduced=reproduced, unexpected=unexpected,
            score=round(reproduced / (changed + unexpected), 4) if changed + unexpected else 1.0,
        )
        result["same_variant"] = int(result["donor_variant_key"] == pair.variant_key)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


WORKER_GB = 10.0   # one practice worker holds the whole library (~10 GB measured on 3 Dec 2026)
KEEP_FREE_GB = 16.0  # the app/server (~8 GB) and Windows must keep working while practising


def total_memory_gb(available: bool = False) -> float | None:
    """The PC's memory in GB; with ``available`` what is free right now (Windows only)."""

    if sys.platform != "win32":
        if available:
            return None
        try:
            return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
        except (ValueError, OSError, AttributeError):
            return None
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    status = Status()
    status.dwLength = ctypes.sizeof(Status)
    try:
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
    except Exception:
        return None
    if available:
        return status.ullAvailPhys / 2**30
    return status.ullTotalPhys / 2**30


FREE_NOW_GB = 6.0  # of the memory that is free right now, this much stays free
ASKED_FREE_GB = 1.0  # ... when the user asked for a number of workers himself (13 Dec 2026: 8 on 96 GB)


def practice_workers(cpu_workers: int, memory_gb: float | None, free_gb: float | None = None,
                     asked: bool = False) -> int:
    """As many practice workers as fit in memory next to the app: four workers of
    ~10 GB on a 32 GB pc left nothing for the server, which then took minutes
    per file (3 Dec 2026). With ``free_gb`` (what is free now) also no more than fit in that: the app's own
    worker processes hold several GB each."""

    if memory_gb is None:
        return 1
    fit = int((memory_gb - KEEP_FREE_GB) // WORKER_GB)
    if asked and free_gb is not None:
        # the user asked for this number (the app is closed while practising): only what is free now limits it
        return max(1, min(cpu_workers, int((free_gb - ASKED_FREE_GB) // WORKER_GB)))
    if free_gb is not None:
        fit = min(fit, int((free_gb - FREE_NOW_GB) // WORKER_GB))
    return max(1, min(cpu_workers, fit))


def practice_cores() -> int:
    """Practice workers the processor allows: half its threads minus one, at least what scanning uses."""

    from .library import default_workers

    return max(default_workers(), (os.cpu_count() or 2) // 2 - 1)


def run_practice(library, *, max_tests: int | None = None, workers: int | None = None,
                 max_seconds: float | None = None, stop: threading.Event | None = None, progress: Callable[[str], None] | None = None,
                 on_test: Callable[[int, int], None] | None = None, unit: str | None = None) -> dict[str, Any]:
    """Practise on examples not yet tested with the current library version.

    ``unit``: 'tcu' for the gearbox examples only, 'ecu' for the engines only.

    ``max_seconds`` ends the session in time (the rest is tested next time:
    tested examples are remembered per library version)."""

    from .library import default_workers

    say = progress or (lambda message: None)
    db = library.db
    db.executescript(SCHEMA)
    _ensure_columns(db)
    package = library.store.load_active()
    if package is None:
        return {"tested": 0, "reason": "Nog geen bibliotheekversie."}
    package_path = library.store.packages_dir / f"{package.package_id}.olstune"
    rows = [
        {"pair_id": r[0], "project_sha256": r[1], "original_sha256": r[2], "tuned_sha256": r[3], "profile": r[4],
         "family_key": r[5]}
        for r in db.execute("SELECT pair_id,project_sha256,original_sha256,tuned_sha256,profile,family_key FROM pairs")
    ]
    hidden = linked_originals(rows)
    done = {r[0] for r in db.execute("SELECT pair_id FROM practice WHERE package_id=? AND version=?",
                                     (package.package_id, PRACTICE_VERSION))}
    todo = [r for r in rows if r["profile"] not in ("other", "original") and r["pair_id"] not in done]
    if unit:
        from .choices import is_gearbox
        from .naming import known_names, named_family

        names = known_names(library.root)
        todo = [r for r in todo
                if is_gearbox(named_family(r["family_key"], r["original_sha256"], names)) == (unit == "tcu")]
    todo.sort(key=lambda r: r["pair_id"])
    if max_tests is not None:
        todo = todo[:max_tests]
    total = len(todo)
    say(f"Oefenen: {total} voorbeelden te testen (elk verborgen en opnieuw getuned uit de rest).")
    # one worker chosen for memory still runs in its own process: the library (~10 GB) is freed after
    # practising instead of staying in the learner while it scans
    serial = workers is not None and workers <= 1
    workers = practice_workers(workers or practice_cores(), total_memory_gb(), total_memory_gb(available=True),
                               asked=workers is not None)
    say(f"Oefenen met {workers} processen tegelijk.")
    tasks = iter([{"pair_id": r["pair_id"], "profile": r["profile"], "exclude": sorted(hidden[r["pair_id"]]),
                   "store_root": str(library.root), "package_path": str(package_path)} for r in todo])
    tested = 0
    ends = time.monotonic() + max_seconds if max_seconds is not None else None
    stopped = lambda: (stop is not None and stop.is_set()) or (  # noqa: E731
        ends is not None and time.monotonic() >= ends)

    def record(res: dict[str, Any]) -> None:
        nonlocal tested
        db.execute(
            "INSERT OR REPLACE INTO practice(pair_id,package_id,version,family_key,variant_key,profile,status,code,"
            "donor_project,donor_variant_key,same_variant,similarity,coverage,real_changed,reproduced,unexpected,"
            "score,seconds,tested_at,placement_precision,placement_recall,direction_agreement) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (res["pair_id"], package.package_id, PRACTICE_VERSION, res["family_key"], res.get("variant_key"),
             res["profile"], res["status"], res.get("code"), res.get("donor_project"), res.get("donor_variant_key"),
             res.get("same_variant"), res.get("similarity"), res.get("coverage"), res.get("real_changed"),
             res.get("reproduced"), res.get("unexpected"), res.get("score"), res.get("seconds"), _now(),
             res.get("placement_precision"), res.get("placement_recall"), res.get("direction_agreement")))
        db.execute(
            f"INSERT OR REPLACE INTO practice_history({','.join(HISTORY_COLUMNS)}) VALUES({','.join('?' * len(HISTORY_COLUMNS))})",
            (res["pair_id"], package.package_id, PRACTICE_VERSION, res["family_key"], res["profile"], res["status"],
             res.get("code"), res.get("same_variant"), res.get("similarity"), res.get("score"),
             res.get("direction_agreement"), _now()))
        db.commit()
        tested += 1
        if on_test:
            on_test(tested, total)
        if tested % 25 == 0:
            write_stats(library.root, db, package.package_id)

    if serial:
        for task in tasks:
            if stopped():
                break
            record(practice_pair(task))
    else:
        with ProcessPoolExecutor(max_workers=workers, initializer=_init_worker,
                                 initargs=(str(library.root), str(package_path))) as pool:
            pending = set()
            exhausted = False
            while not (exhausted and not pending):
                while not exhausted and len(pending) < workers * 2 and not stopped():
                    task = next(tasks, None)
                    if task is None:
                        exhausted = True
                        break
                    pending.add(pool.submit(practice_pair, task))
                if stopped():
                    exhausted = True
                if pending:
                    finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                    for future in finished:
                        record(future.result())
    stats = write_stats(library.root, db, package.package_id)
    if tested < total:
        say(f"Oefenen: {tested} van {total} getest; de rest volgt in een volgende ronde.")
    say(f"Oefenen: {tested} getest. " + summary_line(stats))
    comparison = compare_versions(db, package.package_id)
    line = comparison_line(comparison)
    if line:
        say(line)
    return {"tested": tested, "remaining": total - tested, "stats": stats, "comparison": comparison}


def _floor(results: list[tuple[float, float]]) -> float | None:
    """Lowest similarity from which >= 95 % of transfers scored >= GOOD_SCORE.

    Only set when practice actually found poor transfers below it: without
    failures there is nothing to protect against and no limit is imposed."""

    tested = sorted((s, score) for s, score in results if s is not None)
    if not any(score < GOOD_SCORE for _s, score in tested):
        return None
    # A single pass over sorted observations. Remove ties as a group, and never
    # round down across an observed failure at a slightly lower similarity.
    remaining = len(tested)
    good = sum(score >= GOOD_SCORE for _, score in tested)
    for i, (sim, score) in enumerate(tested):
        if i == 0 or sim != tested[i - 1][0]:
            if remaining < MIN_TESTS_FOR_FLOOR:
                return None
            if good / remaining >= 0.95:
                return sim if i else None
        remaining -= 1
        good -= score >= GOOD_SCORE
    return None


def write_stats(root: Path, db: sqlite3.Connection, package_id: str | None = None) -> dict[str, Any]:
    families: dict[str, dict[str, Any]] = {}
    per_family: dict[str, list[tuple[float, float]]] = defaultdict(list)
    _ensure_columns(db)
    profiles: dict[str, dict[str, dict[str, Any]]] = {}
    by_original = defaultdict(dict)
    # Older standalone practice stores have no pairs table: keep their family statistics.
    joined = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pairs'").fetchone()
    query = ("SELECT p.family_key,p.profile,p.status,p.score,p.similarity,p.same_variant,p.direction_agreement,"
             "p.placement_precision,p.placement_recall,p.code,")
    query += ("r.original_sha256 FROM practice p JOIN pairs r ON r.pair_id=p.pair_id" if joined
              else "NULL FROM practice p")
    query += " WHERE p.version=?"
    params: tuple = (PRACTICE_VERSION,)
    if package_id is not None:
        query += " AND package_id=?"
        params += (package_id,)

    def empty() -> dict[str, Any]:
        return {"tests": 0, "ok": 0, "good": 0, "score_sum": 0.0, "other_software": 0,
                "other_software_good": 0, "placed": 0, "other_software_placed": 0, "no_reference": 0}

    for fk, profile, status, score, sim, same, direction, precision, recall, code, original in db.execute(query, params):
        f = families.setdefault(fk, empty())
        p = profiles.setdefault(fk, {}).setdefault(profile, empty())
        good = status == "ok" and (score or 0) >= GOOD_SCORE
        # Direction is only measured on shared cells. It cannot establish correct
        # placement when most cells were missed or additional cells were changed.
        placed = status == "ok" and (good or (direction is not None and direction >= SAFE_PLACEMENT
                  and precision is not None and precision >= SAFE_PLACEMENT
                  and recall is not None and recall >= SAFE_PLACEMENT))
        for item in (f, p):
            item["tests"] += 1
            if status == "failed" and code == "no_similar_original":
                item["no_reference"] += 1
            if status == "ok":
                item["ok"] += 1
                item["score_sum"] += score or 0.0
                item["good"] += good
                item["placed"] += placed
                if same == 0:
                    item["other_software"] += 1
                    item["other_software_good"] += good
                    item["other_software_placed"] += placed
        if status == "ok":
            per_family[fk].append((sim, 1.0 if placed else 0.0))
            if original and sim is not None:
                # Ten versions of one input are not ten independent validations.
                # Keep the worst placement, breaking ties conservatively.
                group = by_original[fk, profile]
                previous = group.get(original)
                if previous is None or (not placed and previous[1]) or (
                        placed == previous[1] and (sim < previous[0] if placed else sim > previous[0])):
                    group[original] = (sim, placed)
    for group in profiles.values():
        for item in group.values():
            item["average_score"] = round(item.pop("score_sum") / item["ok"], 4) if item["ok"] else 0.0
            item.pop("score_sum", None)
    floors = {}
    for fk, f in families.items():
        f["average_score"] = round(f["score_sum"] / f["ok"], 4) if f["ok"] else 0.0
        del f["score_sum"]
        floor = _floor(per_family[fk])
        f["learned_min_similarity"] = floor
        if floor is not None:
            floors[fk] = floor
    for (fk, profile), results in by_original.items():
        detail = profiles[fk][profile]
        detail["distinct_originals"] = len(results)
        learned = _floor(list(results.values()))
        detail["learned_min_similarity"] = learned
        # A profile can only tighten, never relax, the existing family threshold.
        if learned is not None and learned > floors.get(fk, 0.0):
            floors[f"{fk}::{profile}"] = learned
    stats = {"updated_at": _now(), "package_id": package_id, "families": families, "profiles": profiles, "floors": floors,
             "total_tests": sum(f["tests"] for f in families.values()),
             "total_no_reference": sum(f["no_reference"] for f in families.values()),
             "total_good": sum(f["good"] for f in families.values()),
             "total_placed": sum(f["placed"] for f in families.values())}
    try:
        write_json(root / STATS_FILE, stats, indent=1)
    except OSError:
        pass
    return stats


def read_stats(root: Path) -> dict[str, Any]:
    stats = read_json(root / STATS_FILE, None)
    if not isinstance(stats, dict):
        return {"families": {}, "floors": {}, "total_tests": 0, "total_good": 0}
    return stats


def stats_for_package(stats: dict[str, Any], package_id: str | None) -> dict[str, Any]:
    """Never use a previous package's practice as evidence or as a transfer floor."""

    if package_id and stats.get("package_id") == package_id:
        return stats
    return {"families": {}, "profiles": {}, "floors": {}, "total_tests": 0, "total_good": 0, "total_placed": 0}


def summary_line(stats: dict[str, Any]) -> str:
    total = stats.get("total_tests", 0)
    if not total:
        return "Nog geen oefenresultaten."
    missing = stats.get("total_no_reference", 0)
    if missing == total:
        return f"Geen score mogelijk. Bij alle {total} oefentests ontbrak een passend onafhankelijk origineel."
    good = stats.get("total_good", 0)
    text = (f"{good} van {total} oefentests ({good / total:.0%}) haalden minstens 99% overeenkomst "
            "met de echte tune op gewijzigde 16-bitwaarden")
    if "total_placed" in stats:
        placed = stats["total_placed"]
        text += f". Bij {placed} ({placed / total:.0%}) kwamen plaatsing en richting voldoende overeen"
    if missing:
        text += f". Bij {missing} tests ontbrak een passend onafhankelijk origineel"
    return text + "."


def family_line(stats: dict[str, Any], family_key: str, profile: str | None = None) -> str | None:
    if profile and "profiles" in stats:
        from .ols_versions import profile_label, split_strength

        base, _strength = split_strength(profile.partition("@")[0])
        f = stats["profiles"].get(family_key, {}).get(base)
        if not f or not f["tests"]:
            return f"Nog geen oefenresultaten voor {profile_label(base)} op deze ECU."
        subject = f"deze ECU en {profile_label(base)}"
    else:
        f = stats.get("families", {}).get(family_key)
        subject = "deze ECU (alle tunings samen)"
    if not f or not f["tests"]:
        return None
    if f.get("no_reference") == f["tests"]:
        return f"Geen score voor {subject}. Na het verbergen ontbrak een passend onafhankelijk origineel."
    text = (f"Voor {subject} haalden {f['good']} van {f['tests']} tests minstens 99% overeenkomst in gewijzigde "
            f"waarden, gemiddeld {f['average_score']:.1%}")
    if f.get("no_reference"):
        text += f". Bij {f['no_reference']} tests ontbrak een passend onafhankelijk origineel"
    if f.get("other_software"):
        text += f". Met andere software haalden {f['other_software_good']} van {f['other_software']} dit niveau"
    if "placed" in f:
        text += f". Bij {f['placed']} van {f['tests']} kwamen plaatsing en richting voldoende overeen"
        if f.get("other_software"):
            text += f" (andere software {f['other_software_placed']} van {f['other_software']})"
    return text + "."
