"""The recognition database: every hardware and software number the library has seen in a real file.

Built from what was read from real files only (5 Dec 2026: the user wants every ECU recognised, nothing
invented): the stored examples (an original with a tune), the projects that hold only an original, and the
damos/A2L index. A number counts as *verified* only when it occurs literally in the image it was read with
(:func:`.identity.learn_identity` kept those tokens); a number that is only project text stays 'unverified'.

``herkenning.sqlite3`` in the library:
  originals  one row per original image: brand, vehicle, ECU, hardware/software numbers, tunings, source
  tokens     the verified tokens of each original (field, token) for the lookup of an unknown file
  seen       pair ids / project paths already read, so a next run reads only what is new
"""

from __future__ import annotations

import gzip
import json
import re
import sqlite3
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterable

DB_FILE = "herkenning.sqlite3"
BATCH = 2000
VERIFIED, PARTIAL, UNVERIFIED, INCOMPATIBLE = "VERIFIED 100%", "PARTIAL", "UNVERIFIED", "INCOMPATIBLE"
BRANDS = {
    "vw": "Volkswagen", "volkswagen": "Volkswagen", "audi": "Audi", "seat": "Seat", "skoda": "Skoda", "cupra": "Cupra",
    "bmw": "BMW", "mini": "Mini", "mercedes": "Mercedes-Benz", "mercedes-benz": "Mercedes-Benz", "mb": "Mercedes-Benz",
    "porsche": "Porsche", "opel": "Opel", "vauxhall": "Opel", "ford": "Ford", "renault": "Renault", "dacia": "Dacia",
    "peugeot": "Peugeot", "citroen": "Citroën", "citroën": "Citroën", "ds": "DS", "fiat": "Fiat", "alfa": "Alfa Romeo",
    "lancia": "Lancia", "jeep": "Jeep", "toyota": "Toyota", "lexus": "Lexus", "honda": "Honda", "nissan": "Nissan",
    "mazda": "Mazda", "mitsubishi": "Mitsubishi", "subaru": "Subaru", "suzuki": "Suzuki", "hyundai": "Hyundai",
    "kia": "Kia", "volvo": "Volvo", "saab": "Saab", "land": "Land Rover", "landrover": "Land Rover", "range": "Land Rover",
    "jaguar": "Jaguar", "chevrolet": "Chevrolet", "chrysler": "Chrysler", "dodge": "Dodge", "smart": "Smart",
    "iveco": "Iveco", "man": "MAN", "scania": "Scania", "daf": "DAF", "isuzu": "Isuzu", "ssangyong": "SsangYong",
    "bentley": "Bentley", "lamborghini": "Lamborghini", "ferrari": "Ferrari", "maserati": "Maserati", "tesla": "Tesla",
    "infiniti": "Infiniti", "abarth": "Abarth", "mg": "MG", "rover": "Rover", "lada": "Lada", "john": "John Deere",
    "case": "Case", "new": "New Holland", "claas": "Claas", "fendt": "Fendt", "massey": "Massey Ferguson",
    "deutz": "Deutz", "ktm": "KTM", "ducati": "Ducati", "yamaha": "Yamaha", "kawasaki": "Kawasaki", "aston": "Aston Martin",
    "cadillac": "Cadillac", "gmc": "GMC", "hummer": "Hummer", "lotus": "Lotus", "mclaren": "McLaren", "genesis": "Genesis",
    # names the library's own project texts use (measured 5 Dec 2026 on the rows without a brand)
    "vag": "VAG (groep)", "ssang": "SsangYong", "valtra": "Valtra", "alpina": "Alpina", "sea-doo": "Sea-Doo",
    "seadoo": "Sea-Doo", "infinity": "Infiniti", "citro": "Citroën", "gwm": "Great Wall", "great": "Great Wall",
    "jcb": "JCB", "polaris": "Polaris", "can-am": "Can-Am", "piaggio": "Piaggio", "kubota": "Kubota", "buick": "Buick",
    "caterpillar": "Caterpillar", "holden": "Holden", "mercury": "Mercury", "mack": "Mack", "hino": "Hino",
    "manitou": "Manitou", "mahindra": "Mahindra", "harley": "Harley-Davidson", "hitachi": "Hitachi",
    "land-rover": "Land Rover", "doosan": "Doosan", "jac": "JAC", "geely": "Geely", "vespa": "Vespa",
    "rolls": "Rolls-Royce", "cfmoto": "CFMoto", "maxus": "Maxus", "lincoln": "Lincoln", "alpine": "Alpine",
    "changan": "Changan", "kenworth": "Kenworth", "steyr": "Steyr", "jmc": "JMC", "ldv": "LDV", "yanmar": "Yanmar",
    "aprilia": "Aprilia",
}
_WORD = re.compile(r"[A-Za-zëËöÖ-]+")


def brand_of(vehicle: str) -> str:
    """The make a vehicle text starts with ('BMW 3 Serie - Sedan' -> 'BMW'); '' when it names none.
    'VAG 2.0TSI' names the group only: 'VAG (groep)', never one of its makes."""

    words = _WORD.findall(vehicle or "")[:2]
    for word in words:
        brand = BRANDS.get(word.lower().strip("-"))
        if brand:
            return brand
    if (vehicle or "").strip().lower().startswith("v.a.g"):
        return BRANDS["vag"]
    return ""


def rebrand(root: Path | str) -> int:
    """Name the make of rows that have none, after the list of names grew. Returns how many got one."""

    db = connect(root)
    rows = [(brand_of(vehicle), sha) for sha, vehicle in
            db.execute("SELECT original_sha256, vehicle FROM originals WHERE brand = '' OR brand IS NULL")]
    rows = [row for row in rows if row[0]]
    db.executemany("UPDATE originals SET brand = ? WHERE original_sha256 = ?", rows)
    db.commit()
    db.close()
    return len(rows)


def connect(root: Path | str) -> sqlite3.Connection:
    db = sqlite3.connect(Path(root) / DB_FILE, timeout=120)
    db.executescript("""
        PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
        CREATE TABLE IF NOT EXISTS originals(
            original_sha256 TEXT PRIMARY KEY, size INTEGER, brand TEXT, vehicle TEXT, ecu_manufacturer TEXT,
            ecu_type TEXT, hw_number TEXT, hw_code TEXT, sw_number TEXT, family_key TEXT, variant_key TEXT,
            profiles TEXT NOT NULL DEFAULT '', projects INTEGER NOT NULL DEFAULT 0, source TEXT, project_name TEXT,
            extra TEXT);
        CREATE TABLE IF NOT EXISTS tokens(token TEXT NOT NULL, field TEXT NOT NULL, original_sha256 TEXT NOT NULL,
            PRIMARY KEY(token, field, original_sha256)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS originals_ecu ON originals(ecu_type);
        CREATE INDEX IF NOT EXISTS originals_brand ON originals(brand);
        CREATE INDEX IF NOT EXISTS tokens_sha ON tokens(original_sha256);
    """)
    have = {row[1] for row in db.execute("PRAGMA table_info(originals)")}
    for column in ("model", "engine", "year", "power", "fuel", "gearbox", "damos"):
        if column not in have:
            db.execute(f"ALTER TABLE originals ADD COLUMN {column} TEXT")
    db.commit()
    return db


def _clean(value: Any) -> str:
    """A number as the project gave it, without WinOLS filler ('8K0907115_____#0010' -> '8K0907115 0010')."""

    return re.sub(r"[_#\s]+", " ", str(value or "")).strip()


def _read_pairs(job: tuple[str, list[str]]) -> list[dict[str, Any]]:
    root, pair_ids = job
    out = []
    for pair_id in pair_ids:
        try:
            payload = json.loads(gzip.decompress((Path(root) / "pairs" / f"{pair_id}.json.gz").read_bytes()))
        except (OSError, ValueError, EOFError):
            continue
        record = payload.get("record", {})
        family = payload.get("family_key") or ""
        out.append({
            "pair_id": pair_id, "sha": record.get("original_sha256"), "profile": payload.get("profile") or "",
            "family_key": family, "variant_key": payload.get("variant_key") or "",
            "size": int(family.rsplit("|", 1)[1]) if family.rsplit("|", 1)[-1].isdigit() else None,
            "vehicle": (record.get("vehicle") or "").strip(), "ecu_manufacturer": (record.get("ecu_manufacturer") or "").strip(),
            "ecu_type": (record.get("ecu_type") or "").strip(), "hw_number": _clean(record.get("hw_number")),
            "hw_code": _clean(record.get("hw_code")), "sw_number": _clean(record.get("sw_number")),
            "project_name": record.get("project_name") or "", "identity": payload.get("identity") or {}})
    return out


def _store(db: sqlite3.Connection, row: dict[str, Any], source: str, key: str) -> bool:
    """Merge one read file into its original's row; True when the original is new."""

    sha = row.get("sha")
    if not sha:
        return False
    old = db.execute("SELECT profiles, projects, vehicle, hw_number, sw_number, ecu_type, ecu_manufacturer, hw_code "
                     "FROM originals WHERE original_sha256=?", (sha,)).fetchone()
    profile = row.get("profile") or ""
    if old is None:
        db.execute("INSERT INTO originals(original_sha256,size,brand,vehicle,ecu_manufacturer,ecu_type,hw_number,hw_code,"
                   "sw_number,family_key,variant_key,profiles,projects,source,project_name,model,engine,year,power,fuel,"
                   "gearbox) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (sha, row.get("size"), row.get("brand") or brand_of(row["vehicle"]), row["vehicle"],
                    row["ecu_manufacturer"], row["ecu_type"],
                    row["hw_number"], row["hw_code"], row["sw_number"], row["family_key"], row["variant_key"], profile, 1,
                    source, row["project_name"], row.get("model"), row.get("engine"), row.get("year"), row.get("power"),
                    row.get("fuel"), row.get("gearbox")))
    else:
        profiles = sorted(set(filter(None, old[0].split(","))) | ({profile} if profile else set()))
        fill = {name: row[name] for name, have in zip(("vehicle", "hw_number", "sw_number", "ecu_type", "ecu_manufacturer",
                                                        "hw_code"), old[2:]) if not have and row.get(name)}
        sets = "".join(f", {name}=?" for name in fill) + (", brand=?" if "vehicle" in fill else "")
        args = list(fill.values()) + ([brand_of(fill["vehicle"])] if "vehicle" in fill else [])
        db.execute(f"UPDATE originals SET profiles=?, projects=projects+1{sets} WHERE original_sha256=?",
                   (",".join(profiles), *args, sha))
    for field, tokens in (row.get("identity") or {}).items():
        db.executemany("INSERT OR IGNORE INTO tokens(token, field, original_sha256) VALUES(?,?,?)",
                       [(str(t), field, sha) for t in tokens])
    db.execute("INSERT OR IGNORE INTO seen(key) VALUES(?)", (key,))
    return old is None


def _sync_retired(library: sqlite3.Connection, db: sqlite3.Connection, seen: set[str]) -> None:
    """Remove only evidence previously imported from a now-retired training pair."""
    if not library.execute("SELECT 1 FROM sqlite_master WHERE name='retired_examples'").fetchone():
        return
    retired = library.execute(
        "SELECT pair_id,metadata FROM retired_examples WHERE pair_id NOT IN (SELECT pair_id FROM pairs)")
    with db:
        for pair_id, metadata in retired:
            if pair_id not in seen:
                continue
            row = json.loads(metadata)
            sha = row["original_sha256"]
            current = db.execute("SELECT projects,profiles FROM originals WHERE original_sha256=?", (sha,)).fetchone()
            if current and current[0] <= 1:
                db.execute("DELETE FROM tokens WHERE original_sha256=?", (sha,))
                db.execute("DELETE FROM originals WHERE original_sha256=?", (sha,))
            elif current:
                profiles = set(filter(None, current[1].split(",")))
                if not library.execute("SELECT 1 FROM pairs WHERE original_sha256=? AND profile=? LIMIT 1",
                                       (sha, row["profile"])).fetchone():
                    profiles.discard(row["profile"])
                db.execute("UPDATE originals SET projects=projects-1,profiles=? WHERE original_sha256=?",
                           (",".join(sorted(profiles)), sha))
            db.execute("DELETE FROM seen WHERE key=?", ("pair:" + pair_id,))
            seen.remove(pair_id)


def build_from_pairs(root: Path | str, *, workers: int = 12, progress: Callable[[str], None] | None = None) -> dict[str, int]:
    """Read every stored example not read before; {'read': n, 'new_originals': n}."""

    root = Path(root)
    say = progress or (lambda message: None)
    db = connect(root)
    seen = {k[5:] for (k,) in db.execute("SELECT key FROM seen WHERE key LIKE 'pair:%'")}
    library = sqlite3.connect(f"file:{(root / 'library.sqlite3').as_posix()}?mode=ro", uri=True)
    try:
        _sync_retired(library, db, seen)
        sources = dict(library.execute("SELECT pair_id, source FROM pairs"))
    finally:
        library.close()
    todo = [p for p in sources if p not in seen]
    jobs = [(str(root), todo[i:i + BATCH]) for i in range(0, len(todo), BATCH)]
    stats = {"read": 0, "new_originals": 0}
    if not jobs:
        db.close()
        return stats
    with ProcessPoolExecutor(max(1, workers)) as pool:
        for rows in pool.map(_read_pairs, jobs):
            for row in rows:
                stats["new_originals"] += _store(db, row, sources.get(row["pair_id"], ""), "pair:" + row["pair_id"])
            stats["read"] += len(rows)
            db.commit()
            if stats["read"] % (BATCH * 25) == 0:
                say(f"Herkenning: {stats['read']} van {len(todo)} voorbeelden gelezen.")
    db.close()
    say(f"Herkenning: {stats['read']} voorbeelden gelezen, {stats['new_originals']} nieuwe originelen.")
    return stats


def _read_projects(paths: list[str]) -> list[dict[str, Any]]:
    """One row per project that holds only an original: what its file says and which numbers really are in it."""

    import hashlib

    from .identity import learn_identity
    from .ols_native import NativeOlsReader
    from .ols_versions import inspect_project, read_slot
    from .package import normalize_family_label

    reader = NativeOlsReader()
    out = []
    for path in paths:
        row: dict[str, Any] = {"path": path, "sha": None}
        try:
            versions = inspect_project(Path(path), reader, project_sha256="-")
            slots = sorted(versions.slots, key=lambda s: s["slot_index"])
            if slots and not versions.issues:
                image = read_slot(Path(path), slots[0])
                meta = versions.metadata
                identity = learn_identity(meta, image)
                label = identity["ecu_type"][0] if "ecu_type" in identity else (meta.get("ecu_type") or " ".join(
                    x for x in (meta.get("ecu_manufacturer", ""), meta.get("hw_code") or meta.get("hw_number", "")) if x)
                    or "onbekend")
                vehicle = " ".join(str(meta.get(k) or "").strip() for k in ("make", "model") if meta.get(k)).strip()                     or str(meta.get("vehicle") or "").strip()
                row.update(
                    sha=hashlib.sha256(image).hexdigest(), size=len(image), profile="", identity=identity,
                    family_key=f"{normalize_family_label(label)}|{len(image)}",
                    variant_key="|".join(f"{k}={'+'.join(v)}" for k, v in sorted(identity.items()) if k != "ecu_type"),
                    vehicle=vehicle, brand=brand_of(str(meta.get("make") or "")) or brand_of(vehicle),
                    ecu_manufacturer=str(meta.get("ecu_manufacturer") or "").strip(),
                    ecu_type=str(meta.get("ecu_type") or "").strip(), hw_number=_clean(meta.get("hw_number")),
                    hw_code=_clean(meta.get("hw_code")), sw_number=_clean(meta.get("sw_number")),
                    project_name=Path(path).name, model=str(meta.get("model") or "").strip(),
                    engine=str(meta.get("engine") or "").strip(), year=str(meta.get("year") or "").strip(),
                    power=str(meta.get("power") or "").strip(), fuel=str(meta.get("fuel_type") or "").strip(),
                    gearbox=str(meta.get("gearbox") or "").strip())
        except Exception:  # an unreadable project is skipped and remembered, like in the learner
            pass
        out.append(row)
    return out


def build_from_projects(root: Path | str, *, workers: int = 6, limit: int | None = None,
                        progress: Callable[[str], None] | None = None,
                        stop: Callable[[], bool] | None = None) -> dict[str, int]:
    """Read the projects that hold only an original (no tune) and were not read before."""

    root = Path(root)
    say = progress or (lambda message: None)
    db = connect(root)
    seen = {k[5:] for (k,) in db.execute("SELECT key FROM seen WHERE key LIKE 'file:%'")}
    library = sqlite3.connect(f"file:{(root / 'library.sqlite3').as_posix()}?mode=ro", uri=True)
    files = [(p, s) for p, s in library.execute("SELECT path, source FROM files WHERE status='parsed_no_pairs' "
                                               "ORDER BY path") if p not in seen]
    library.close()
    if limit:
        files = files[:limit]
    source_of = dict(files)
    paths = [p for p, _s in files]
    jobs = [paths[i:i + 40] for i in range(0, len(paths), 40)]
    stats = {"read": 0, "new_originals": 0, "unreadable": 0}
    if not jobs:
        db.close()
        return stats
    with ProcessPoolExecutor(max(1, workers)) as pool:
        for rows in pool.map(_read_projects, jobs):
            for row in rows:
                if row.get("sha"):
                    stats["new_originals"] += _store(db, row, source_of.get(row["path"], ""), "file:" + row["path"])
                else:
                    stats["unreadable"] += 1
                    db.execute("INSERT OR IGNORE INTO seen(key) VALUES(?)", ("file:" + row["path"],))
            stats["read"] += len(rows)
            db.commit()
            if stats["read"] % 2000 == 0:
                say(f"Herkenning: {stats['read']} van {len(paths)} originelen zonder tune gelezen, "
                    f"{stats['new_originals']} nieuw.")
            if stop and stop():
                break
    db.close()
    say(f"Herkenning: {stats['read']} originelen zonder tune gelezen, {stats['new_originals']} nieuw, "
        f"{stats['unreadable']} onleesbaar.")
    return stats


def link_damos(root: Path | str) -> int:
    """Write to each original the damos whose EPK was found in it at the address the damos gives
    (the scan of damos.py); a damos that only has a similar name is never linked. Returns the number linked."""

    import gzip

    from .damos import LIBRARY_FILE

    root = Path(root)
    path = root / LIBRARY_FILE
    if not path.is_file():
        return 0
    try:
        hits = json.loads(gzip.decompress(path.read_bytes())).get("hits", {})
    except (OSError, ValueError, EOFError):
        return 0
    db = connect(root)
    db.execute("UPDATE originals SET damos = NULL WHERE damos IS NOT NULL")
    db.executemany("UPDATE originals SET damos = ? WHERE original_sha256 = ?",
                   [(Path(str(hit.get("path", "")).replace(chr(92), "/")).name, sha) for sha, hit in hits.items()])
    db.commit()
    linked = db.execute("SELECT count(*) FROM originals WHERE damos IS NOT NULL").fetchone()[0]
    db.close()
    return linked


def update(root: Path | str, *, workers: int = 6, progress: Callable[[str], None] | None = None,
           stop: Callable[[], bool] | None = None) -> dict[str, int]:
    """Bring the recognition database up to date: only examples and projects not read before are read."""

    pairs = build_from_pairs(root, workers=workers, progress=progress)
    projects = {} if stop and stop() else build_from_projects(root, workers=workers, progress=progress, stop=stop)
    return {"examples_read": pairs["read"], "projects_read": projects.get("read", 0),
            "new_originals": pairs["new_originals"] + projects.get("new_originals", 0),
            "damos_linked": link_damos(root), "rebranded": rebrand(root)}


# ----- lookup of an unknown file -----------------------------------------------------------------------------
_RUN = re.compile(rb"[A-Za-z0-9._\-+]{6,}")
_NUMBER_FIELDS = ("sw_number", "sw_version", "hw_number", "hw_code")
_PREFIX = 6
_INDEX: dict[str, tuple[float, dict[str, list[tuple[str, str]]]]] = {}
SHOWN = ("brand", "vehicle", "model", "engine", "year", "power", "fuel", "gearbox", "ecu_manufacturer", "ecu_type",
         "hw_number", "hw_code", "sw_number")


MAX_ECU_TYPES = 4      # a real number belongs to one ECU type (a few spellings of it); more is filler


def specific(token: str) -> bool:
    """A token that can identify a file: long enough, mixed enough, and no counting row or character table
    ('0123456789', '002004', 'AFJOSV48' and '13124434JLLLNMMP' all stood in project fields)."""

    if len(token) < 7 or len(set(token)) < 5:
        return False
    if token.isdigit() and len(token) < 8:
        return False
    rising = sum(a <= b for a, b in zip(token, token[1:]))
    return rising < 0.8 * (len(token) - 1)


def _token_index(root: Path) -> dict[str, list[tuple[str, str]]]:
    """{first six characters: [(token, field)]} of every verified hardware/software token; once per database."""

    path = root / DB_FILE
    stamp = path.stat().st_mtime
    cached = _INDEX.get(str(path))
    if cached is None or cached[0] != stamp:
        index: dict[str, list[tuple[str, str]]] = {}
        db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        marks = ",".join("?" * len(_NUMBER_FIELDS))
        # a number that occurs with many different ECU types is filler ('0123456789'), not an identification
        for token, field, _types in db.execute(
                f"SELECT t.token, t.field, count(DISTINCT o.ecu_type) FROM tokens t JOIN originals o USING(original_sha256) "
                f"WHERE t.field IN ({marks}) GROUP BY t.token, t.field HAVING count(DISTINCT o.ecu_type) <= ?",
                (*_NUMBER_FIELDS, MAX_ECU_TYPES)):
            if specific(token):
                index.setdefault(token[:_PREFIX], []).append((token, field))
        db.close()
        cached = _INDEX[str(path)] = (stamp, index)
    return cached[1]


def tokens_in(root: Path | str, data: bytes) -> dict[str, set[str]]:
    """{field: tokens} of the known hardware/software numbers that occur literally in ``data``."""

    index = _token_index(Path(root))
    found: dict[str, set[str]] = {}
    for run in _RUN.finditer(data):
        text = run.group().decode("ascii")
        for at in range(len(text) - _PREFIX + 1):
            for token, field in index.get(text[at:at + _PREFIX], ()):
                if text.startswith(token, at):
                    found.setdefault(field, set()).add(token)
    return found


def recognise(root: Path | str, data: bytes, damos_items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """What the library knows about this file, and how sure that is.

    VERIFIED 100%  this exact original is in the library, or every identification token of a known original of
                   the same size (at least two, one a software number) occurs literally in the file
    PARTIAL        a hardware or software number of the library occurs in the file, but not the full set
    UNVERIFIED     no known number occurs in the file
    A damos is named only when its EPK stands in the file at the address the damos gives."""

    import hashlib

    root = Path(root)
    out: dict[str, Any] = {"status": UNVERIFIED, "why": "Geen bekend hardware- of softwarenummer in dit bestand gevonden.",
                           "damos": None, "tunings": [], "numbers": {}}
    if not (root / DB_FILE).is_file():
        out["why"] = "De herkenningsdatabase is nog niet gebouwd."
        return out
    db = sqlite3.connect(f"file:{(root / DB_FILE).as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        sha = hashlib.sha256(data).hexdigest()
        row = db.execute("SELECT * FROM originals WHERE original_sha256=?", (sha,)).fetchone()
        if row is not None:
            out.update(status=VERIFIED, why="Dit exacte origineel staat in de bibliotheek.", same_file=True)
        else:
            found = tokens_in(root, data)
            out["numbers"] = {field: sorted(tokens)[:6] for field, tokens in found.items()}
            software = found.get("sw_number", set()) | found.get("sw_version", set())
            hardware = found.get("hw_number", set()) | found.get("hw_code", set())
            scores: dict[str, list[int]] = {}
            for field, tokens in found.items():
                for token in tokens:
                    for (other,) in db.execute("SELECT original_sha256 FROM tokens WHERE token=? AND field=? LIMIT 4000",
                                               (token, field)):
                        score = scores.setdefault(other, [0, 0])
                        score[0 if field.startswith("sw") else 1] += 1
            best = None
            for other, (sw_hits, hw_hits) in sorted(scores.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))[:200]:
                candidate = db.execute("SELECT * FROM originals WHERE original_sha256=?", (other,)).fetchone()
                if candidate is None:
                    continue
                own = db.execute("SELECT token, field FROM tokens WHERE original_sha256=? AND field != 'ecu_type'",
                                 (other,)).fetchall()
                missing = [t for t, f in own if t not in found.get(f, ())]
                full = (not missing and len(own) >= 2 and sw_hits >= 1 and candidate["size"] == len(data))
                key = (full, candidate["size"] == len(data), sw_hits, hw_hits, bool(candidate["profiles"]))
                if best is None or key > best[0]:
                    best = (key, candidate, missing)
            if best is not None:
                key, row, missing = best
                if not key[0]:
                    # not one software: say only what every equally good candidate agrees on
                    alike = [db.execute("SELECT * FROM originals WHERE original_sha256=?", (other,)).fetchone()
                             for other, (sw_hits, hw_hits) in scores.items() if (sw_hits, hw_hits) == (key[2], key[3])][:400]
                    alike = [c for c in alike if c is not None] or [row]
                    agreed = {name: alike[0][name] for name in SHOWN
                              if alike[0][name] and all(c[name] == alike[0][name] for c in alike)}
                    related = sorted({p for c in alike for p in (c["profiles"] or "").split(",") if p})
                    out.update(agreed, related_tunings=related, candidates=len(alike))
                    row = None
                if key[0]:
                    out.update(status=VERIFIED, why="Alle hardware- en softwarenummers van dit bekende origineel staan "
                                                    "letterlijk in het bestand, en de grootte is gelijk.")
                else:
                    what = " en ".join(x for x, have in (("softwarenummer", software), ("hardwarenummer", hardware)) if have)
                    out.update(status=PARTIAL, why=f"Een bekend {what} staat in het bestand, maar niet de volledige "
                                                   "identificatie van een bekend origineel"
                                                   + (f" (ontbreekt: {', '.join(missing[:3])})" if missing else "")
                                                   + ("" if key[1] else "; andere bestandsgrootte") + ".")
        if row is not None:
            out.update({name: row[name] for name in SHOWN if row[name]})
            out["tunings"] = [p for p in (row["profiles"] or "").split(",") if p]
            out["family_key"], out["projects"] = row["family_key"], row["projects"]
            if "damos" in row.keys() and row["damos"]:
                out["damos_file"] = row["damos"]  # EPK found in this original when the damos were learned
    finally:
        db.close()
    if not out["tunings"] and not out.get("related_tunings"):
        from .other_unit import kind_of

        kind = kind_of(data)
        if kind:  # another control unit or an empty read, and no tune of it anywhere in the library
            out.update(status=INCOMPATIBLE, why=f"Dit bestand is geen motor-ECU maar {kind}. "
                                                "Daar maakt de app geen tuning voor.")
    if damos_items:
        from . import damos as D

        hit = D.find(data, damos_items)
        if hit is not None:
            out["damos"] = {"label": D.label(hit[0]), "epk": hit[0]["epk"][:60], "maps": hit[0].get("n"),
                            "shift": hit[1]}
    return out


def lines(known: dict[str, Any] | None) -> list[str]:
    """The recognition as text lines (desktop app, command line); only what is known is said."""

    if not known:
        return []
    def join(*names: str, sep: str = " ") -> str:
        seen: list[str] = []
        for name in names:
            value = str(known.get(name) or "").strip()
            if value and value not in seen:
                seen.append(value)
        return sep.join(seen)

    damos = known.get("damos")
    tunings = known.get("tunings") or []
    rows = [("Merk", join("brand")), ("Model", join("vehicle", "model", sep=" · ")), ("Bouwjaar", join("year")),
            ("Motor", join("engine", "power", "fuel", sep=" · ")), ("Versnellingsbak", join("gearbox")),
            ("ECU", join("ecu_manufacturer", "ecu_type")), ("Hardwarenummer", join("hw_number", "hw_code", sep=" / ")),
            ("Softwarenummer", join("sw_number")),
            ("Damos/A2L", f"{damos['label']} (EPK {damos['epk']}, {damos['maps']} kaarten)" if damos
             else f"{known['damos_file']} (EPK in dit origineel gevonden)" if known.get("damos_file")
             else "geen passende damos"),
            ("Tunings van deze software", f"{len(tunings)} soorten voorbeelden" if tunings
             else "alleen van verwante software" if known.get("related_tunings") else "geen")]
    out = [f"HERKENNING: {known.get('status')} – {known.get('why') or ''}".rstrip(" –")]
    out += [f"  {name}: {value}" for name, value in rows if value]
    return out


def summary(root: Path | str) -> dict[str, Any]:
    """Counts of the recognition database, for the inventory and the report."""

    db = sqlite3.connect(f"file:{(Path(root) / DB_FILE).as_posix()}?mode=ro", uri=True)
    one = lambda sql: db.execute(sql).fetchone()[0]
    out = {
        "originals": one("SELECT count(*) FROM originals"),
        "with_tune": one("SELECT count(*) FROM originals WHERE profiles != ''"),
        "ecu_types": one("SELECT count(DISTINCT ecu_type) FROM originals WHERE ecu_type != ''"),
        "families": one("SELECT count(DISTINCT family_key) FROM originals"),
        "software_tokens": one("SELECT count(DISTINCT token) FROM tokens WHERE field IN ('sw_number','sw_version')"),
        "hardware_tokens": one("SELECT count(DISTINCT token) FROM tokens WHERE field IN ('hw_number','hw_code')"),
        "hw_sw_links": one("SELECT count(*) FROM (SELECT DISTINCT a.token, b.token FROM tokens a JOIN tokens b "
                           "ON a.original_sha256=b.original_sha256 WHERE a.field='hw_number' AND b.field='sw_number')"),
        "brands": dict(db.execute("SELECT brand, count(*) FROM originals WHERE brand != '' GROUP BY brand "
                                  "ORDER BY count(*) DESC").fetchall()),
        "no_brand": one("SELECT count(*) FROM originals WHERE brand = '' OR brand IS NULL"),
    }
    if "damos" in {row[1] for row in db.execute("PRAGMA table_info(originals)")}:
        out["damos_linked"] = one("SELECT count(*) FROM originals WHERE damos IS NOT NULL")
        out["damos_files"] = one("SELECT count(DISTINCT damos) FROM originals WHERE damos IS NOT NULL")
    db.close()
    return out
