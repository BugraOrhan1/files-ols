"""Kant-en-klaar: Stage 1 + Vmax, Pop & Bang and Burble made ahead for every ECU software in the library.

The user (3 Dec 2026): build for every ECU software a Stage 1 + Vmax, pops and
Burble (pops at -15°), carried over to every ECU that matches; then the rest
that is possible. Only tunes the app can really make are kept: proven ones
(the library's own tune or a carried-over real tune), never a TEST, never an
emission/diagnostic/limiter tune, never on top of an already tuned file.

It runs inside the app (the library is loaded once) between the user's own
requests: it pauses while the web page or the app was used in the last minutes.
Progress is kept in ``overzicht.csv`` so a restart continues where it stopped.
"""

from __future__ import annotations

import csv
import gzip
import json
import re
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .choices import EDITED, SAME_AS, match_info

FOLDER = "kant-en-klaar"
OVERVIEW = "overzicht.csv"
FIRST = ("stage1+vmax", "pop_bang", "burble")
REST = ("stage1", "stage2", "stage2+vmax", "e85", "start_stop_off")
PROVEN = ("KNOWN_PAIR", "DONOR_TRANSFER", "EXACT")
WORKERS_WAIT = 900        # seconds it waits at most for the worker processes to load the library
IDLE_SECONDS = 180        # pause while the page or app was used this recently
MIN_FREE_GB = 300         # stop before the disk gets full
# An 'original' in a project can itself be tuned: then the next one of that software. 3 Dec 2026: for 89 software
# versions the first 3 originals all held another tune, and 84 of them have 6 or more originals in the library.
ORIGINALS = 6
INPUT_TUNED = ("already_tuned", "partially_tuned", "possibly_tuned", "other_modification_present")
# pops make no sense on a diesel (there 'popcorn' is only a lower rev limit)
DIESEL = re.compile(r"(?i)(edc|md1|mdg1|\bsid|^sid|dcm|crd|ppd|dcu|dde|dcr|cr2|cr3|mjd|jtd|tdi|hdi|crdi|diesel|"
                    r"denso.*(d4|ad|cd)|ems3155|ems3150)")
OLD_TEST_REASON = "alleen een TEST mogelijk"
PENDING_CONTRACT = "Wacht op bevestiging van de checksumregel."


def safe(text: str, limit: int = 60) -> str:
    out = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in (text or "onbekend"))
    return out.strip("._")[:limit] or "onbekend"


def is_diesel(family_key: str) -> bool:
    return bool(DIESEL.search(family_key or ""))


def jobs(root: Path) -> list[dict[str, Any]]:
    """Per ECU software (variant) up to ``ORIGINALS`` of its originals, the most used software first."""

    db = sqlite3.connect(f"file:{root / 'library.sqlite3'}?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT variant_key, family_key, GROUP_CONCAT(DISTINCT original_sha256), COUNT(*) AS n FROM pairs "
            "WHERE variant_key IS NOT NULL AND variant_key != 'ecu_only' AND profile NOT IN ('original') "
            "GROUP BY family_key, variant_key ORDER BY n DESC").fetchall()
    finally:
        db.close()
    return [{"variant": v, "family": f or "onbekend", "shas": (s or "").split(",")[:ORIGINALS], "pairs": n}
            for v, f, s, n in rows]


# Refusals a newer program may solve (3 Dec 2026: Burble from real burble versions, factory values of related
# software proven by other originals, maps found that moved within their block). Tried again once per
# program version; any other outcome stays.
RETRY = (OLD_TEST_REASON, "Overzetten: Geen voorbeeld van deze",
         "Overzetten: Geen betrouwbaar voorbeeld", "konden niet veilig worden geplaatst",
         "Geen voorbeeld van deze software", "Geen betrouwbaar voorbeeld",
         # rows of before REASON_KEPT: the transfer's own reason was cut off behind this one
         "voor deze softwarevariant niet getraind",
         # every original tried was itself tuned: a newer program tries more of them (ORIGINALS)
         "Open het ongewijzigde origineel", "Open het originele bestand", "lijkt al door een tuner bewerkt",
         "lijkt mogelijk al bewerkt", "Een half bewerkt bestand")
REASON_KEPT = 600  # characters of a refusal kept in the overview (the reason to try again is often at the end)


def _last_rows(overview: Path) -> dict[tuple[str, str, str], dict[str, str]]:
    """The newest row of every (ecu, software, tuning): a retried tuning is appended, not rewritten."""

    out: dict[tuple[str, str, str], dict[str, str]] = {}
    with overview.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle, delimiter=";"):
            out[(row["ecu"], row["software"], row["tuning"])] = row
    return out


def retry(row: dict[str, str], stamp: str) -> bool:
    # a Burble that cannot be made is left alone (the user, 3 Dec 2026): a newer program does not try it again
    if row.get("reden") == PENDING_CONTRACT:
        return True
    if row.get("code") == stamp or row.get("tuning") == "burble":
        return False
    # a TEST is measured again by a newer program: a real example may have come (derived ones, 4 Dec 2026)
    return row.get("uitkomst") == "TEST" or (
        row.get("uitkomst") == "kan niet" and any(part in (row.get("reden") or "") for part in RETRY))


def done_keys(overview: Path, stamp: str | None = None) -> set[tuple[str, str, str]]:
    """What was tried; refusals a newer program may solve are tried again once (see ``RETRY``)."""

    from .result_cache import code_stamp

    if not overview.exists():
        return set()
    stamp = code_stamp() if stamp is None else stamp
    return {key for key, row in _last_rows(overview).items() if not retry(row, stamp)}


# A made tuning whose example no longer counts as that tuning is made again from the newer library, and the old
# file moves here (nothing is deleted). 3 Dec 2026: versions such as 'stage 1 + RPM Limiter', 'Stage1 = Vmax Serie'
# and 'Stage1 + tq mon off (torque limiters max 30%)' had been learned as Stage 1 + Vmax (ols_versions).
REPLACED = "_vervangen"
# the example as the report names it (generate): "... de versie 'X' daarvan wordt gebruikt.",
# "... de versie 'X' uit dat project wordt gebruikt." or "...; versie 'X'."
_EXAMPLE = re.compile(r"versie '(.+)'(?: daarvan wordt gebruikt| uit dat project wordt gebruikt)?\.$")


def example_of(report: dict[str, Any]) -> str | None:
    for note in report.get("notes") or ():
        found = _EXAMPLE.search(note)
        if found:
            return found.group(1)
    return None


def package_id_of(package) -> str | None:
    try:
        return package["package_id"]
    except (TypeError, KeyError, IndexError):
        return None


def stale(folder: Path, row: dict[str, str], package_id: str | None) -> bool:
    """A made tuning whose example the current version-name rules do not count as that tuning, made with an
    older library (the same library would choose the same example again)."""

    from .ols_versions import classify_profile, split_strength

    if package_id is None or row.get("uitkomst") != "gemaakt" or not row.get("bestand"):
        return False
    try:
        report = json.loads((folder / f"{row['bestand']}.rapport.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    name = example_of(report)
    if name is None or (report.get("package") or {}).get("package_id") == package_id:
        return False
    wanted = "pop_bang" if row["tuning"] == "burble" else row["tuning"]  # Burble is made from the pops
    return split_strength(classify_profile(name))[0] != wanted


def upgrade(overview: Path, fields: tuple[str, ...]) -> None:
    """An overview of an earlier version gets the new columns (rows kept)."""

    if not overview.exists():
        return
    with overview.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter=";")
        if tuple(reader.fieldnames or ()) == fields:
            return
        rows = list(reader)
    tmp = overview.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, delimiter=";")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fields})
    tmp.replace(overview)


def coverage(overview: Path, reasons: int = 5) -> dict[str, Any]:
    """Per tuning: how many ECU softwares are made (proven), TEST, or not possible, and the main reasons."""

    from collections import Counter, defaultdict

    out: dict[str, Any] = defaultdict(lambda: {"gemaakt": 0, "TEST": 0, "kan niet": 0, "redenen": Counter()})
    if not overview.exists():
        return {}
    try:
        for row in _last_rows(overview).values():
            if row.get("reden") == OLD_TEST_REASON:
                continue
            item = out[row["tuning"]]
            result = row.get("uitkomst", "")
            if result in item:
                item[result] += 1
            if result == "kan niet":
                item["redenen"][(row.get("reden") or "").split(". ")[0][:90]] += 1
    except (OSError, csv.Error, KeyError):
        return {}
    return {tuning: dict(item, redenen=item["redenen"].most_common(reasons)) for tuning, item in out.items()}


class ReadyMade:
    """The background builder; ``state()`` is what the page/app shows."""

    FIELDS = ("tijd", "ecu", "software", "tuning", "uitkomst", "bewijs", "match", "bestand", "reden", "origineel",
              "code")

    def __init__(self, store, package: Callable[[], Any], options: Callable[[str], dict], lock: threading.Lock,
                 last_use: Callable[[], float], log=None, profiles: tuple[str, ...] = FIRST + REST, pool=None) -> None:
        self.pool = pool  # worker processes (``workers.ChoicePool``): an upload then never waits for this work
        self.store, self.package, self.options, self.lock = store, package, options, lock
        self.last_use, self.log, self.profiles = last_use, log, profiles
        self.root = Path(store.root)
        self.folder = self.root / FOLDER
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.counts = {"gemaakt": 0, "TEST": 0, "kan niet": 0, "overgeslagen": 0}
        self.current = ""
        self.started = None

    # ----- control -------------------------------------------------------------
    def start(self) -> bool:
        if self.thread is not None and self.thread.is_alive():
            return False
        self.stop_event.clear()
        self.started = time.time()
        self.thread = threading.Thread(target=self._run, name="kant-en-klaar", daemon=True)
        self.thread.start()
        return True

    def stop(self) -> None:
        self.stop_event.set()

    def state(self) -> dict[str, Any]:
        return {"running": bool(self.thread and self.thread.is_alive()), "current": self.current,
                "counts": dict(self.counts), "folder": str(self.folder),
                "dekking": coverage(self.folder / OVERVIEW)}

    # ----- work --------------------------------------------------------------
    def _say(self, text: str) -> None:
        if self.log:
            self.log.info("Kant-en-klaar: %s", text)

    def _wait_idle(self) -> bool:
        while not self.stop_event.is_set():
            if time.time() - self.last_use() >= IDLE_SECONDS:
                return True
            self.current = "gepauzeerd: de server/app wordt gebruikt"
            self.stop_event.wait(15)
        return False

    def _row(self, writer, handle, **row) -> None:
        from .result_cache import code_stamp

        row.setdefault("tijd", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        row.setdefault("code", code_stamp())
        writer.writerow({k: row.get(k, "") for k in self.FIELDS})
        handle.flush()

    def _run(self) -> None:
        try:
            self._loop()
        except Exception:  # never take the app down
            if self.log:
                self.log.exception("Kant-en-klaar gestopt door een fout")
        finally:
            self.current = "gestopt"

    def _loop(self) -> None:
        from .export import export_result
        from .generate import GenerationRejected, generate
        from .ols_versions import profile_label

        self.folder.mkdir(parents=True, exist_ok=True)
        overview = self.folder / OVERVIEW
        upgrade(overview, self.FIELDS)
        package = self._package()
        if package is None:
            return
        last = _last_rows(overview) if overview.exists() else {}
        replace = {key: row for key, row in last.items() if stale(self.folder, row, package_id_of(package))}
        done = done_keys(overview) - set(replace)
        fresh = not overview.exists()
        work = jobs(self.root)
        self._say(f"{len(work)} ECU-softwareversies; {len(done)} tunings al eerder bekeken"
                  + (f"; {len(replace)} opnieuw: hun voorbeeld telt niet meer als die tuning." if replace else "."))
        with overview.open("a", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=self.FIELDS, delimiter=";")
            if fresh:
                writer.writeheader()
            # what is made again comes first: in the order below it would wait behind every software version
            # (4 Dec 2026: the same 4 files were announced at every start and never reached)
            again = [(job, tuple(p for p in self.profiles if (job["family"], job["variant"], p) in replace))
                     for job in work] if replace else []
            rounds = [[(job, profiles) for job, profiles in again if profiles]]
            for profiles in (FIRST, REST):  # first the three asked for everywhere, then the rest
                profiles = tuple(p for p in profiles if p in self.profiles)
                rounds.append([(job, profiles) for job in work])
            for round_ in rounds:
                for job, profiles in round_:
                    if self.stop_event.is_set():
                        return
                    todo = [p for p in profiles if (job["family"], job["variant"], p) not in done
                            and not (is_diesel(job["family"]) and p in ("pop_bang", "burble"))]
                    if not todo:
                        continue
                    if shutil.disk_usage(self.folder).free < MIN_FREE_GB * 2**30:
                        self._say("gestopt: minder dan 300 GB vrij op de schijf")
                        return
                    family = safe(job["family"].rpartition("|")[0] or job["family"], 40)
                    folder = self.folder / family / safe(job["variant"], 70)
                    for profile in todo:
                        if not self._wait_idle():
                            return
                        package = self._package()
                        if package is None:
                            return
                        self.current = f"{job['family']} {job['variant'][:40]}: {profile_label(profile)}"
                        key = (job["family"], job["variant"], profile)
                        row = self._one(job, profile, package, folder, generate, export_result, GenerationRejected,
                                        refresh=key in replace)
                        self._row(writer, handle, **row)
                        done.add(key)
                        if key in replace and row.get("reden") != PENDING_CONTRACT:
                            self._retire(replace.pop(key), row)
        self._say("klaar met alle softwareversies")

    def _package(self):
        """The active library; waits while it is still loading (None when stopped meanwhile)."""

        package = self.package()
        while package is None:
            self.current = "wacht op de bibliotheek"
            if self.stop_event.wait(30):
                return None
            package = self.package()
        return package

    def _retire(self, old: dict[str, str], new: dict[str, Any]) -> None:
        """The file made from an example that no longer counts as its tuning moves to REPLACED."""

        if new.get("bestand") == old["bestand"]:
            return
        for suffix in ("", ".rapport.json"):
            source = self.folder / f"{old['bestand']}{suffix}"
            if source.exists():
                target = self.folder / REPLACED / f"{old['bestand']}{suffix}"
                target.parent.mkdir(parents=True, exist_ok=True)
                source.replace(target)
        self._say(f"vervangen: {old['bestand']} (het voorbeeld telt niet meer als {old['tuning']})")

    def _one(self, job, profile, package, folder, generate, export_result, GenerationRejected,
             refresh: bool = False) -> dict[str, Any]:
        """One tuning for one software: its originals in turn until one is not already tuned."""

        from .ols_versions import profile_label

        row = {"ecu": job["family"], "software": job["variant"], "tuning": profile}
        for sha in job["shas"]:
            row["origineel"] = sha
            try:
                data = gzip.decompress((self.root / "originals" / f"{sha}.bin.gz").read_bytes())
            except OSError:
                row.update(uitkomst="overgeslagen", reden="origineel niet gevonden")
                continue
            try:
                result = self._make(data, profile, package, generate)
                percent, proof = match_info(result)
                row["match"] = "" if percent is None else f"{percent}%"
                if result.evidence_level not in PROVEN:  # measured, not put in the ready-made folder
                    self.counts["TEST"] += 1
                    return dict(row, uitkomst="TEST", bewijs=result.evidence_level, reden=proof[:200])
                if not result.integrity["ready_for_use"]:
                    self.counts["kan niet"] += 1
                    return dict(row, uitkomst="kan niet", bewijs=result.evidence_level, reden=PENDING_CONTRACT)
                twin = SAME_AS.get(profile)
                if twin and (folder / f"{safe(profile_label(twin), 40)}_{result.output_sha256[:8]}.bin").exists():
                    self.counts["kan niet"] += 1
                    return dict(row, uitkomst="kan niet", bewijs=result.evidence_level,
                                reden=f"zelfde bestand als {profile_label(twin)} (dat voorbeeld is al -15°)")
                original_path = folder / f"origineel_{sha[:8]}.bin"
                if not original_path.exists():
                    folder.mkdir(parents=True, exist_ok=True)
                    original_path.write_bytes(data)
                name = f"{safe(profile_label(profile), 40)}_{result.output_sha256[:8]}.bin"
                if refresh or not (folder / name).exists():  # a redo writes the report of the newer library
                    export_result(result, original_path, folder, name, package, store=self.store)
                else:
                    from .export import validate_export, verified_download

                    validate_export(result, package, self.store)
                    verified_download(result, original_path, folder / name)
                self.counts["gemaakt"] += 1
                return dict(row, uitkomst="gemaakt", bewijs=result.evidence_level, reden="",
                            bestand=str((folder / name).relative_to(self.folder)))
            except GenerationRejected as exc:
                row.update(uitkomst="kan niet", reden=" ".join(exc.message.split())[:REASON_KEPT])
                # about the software, not this one file: the next will not help; but a combination whose part
                # finds this original tuned (part_code, generate._compose) may work on the next original
                if exc.code not in INPUT_TUNED and (exc.details or {}).get("part_code") not in INPUT_TUNED:
                    break
            except Exception as exc:  # one file must not stop the rest
                row.update(uitkomst="kan niet", reden=f"fout: {exc}"[:200])
                break
        self.counts["kan niet" if row.get("uitkomst") == "kan niet" else "overgeslagen"] += 1
        return row

    def _make(self, data: bytes, profile: str, package, generate):
        """The background builder can read approvals but must never grant them."""
        return self._generate(data, profile, package, self.options("kant-en-klaar.bin"), generate)

    def _generate(self, data: bytes, profile: str, package, options: dict, generate):
        """In a worker process. In this process it needs the lock an upload needs too: opening a file waited
        27 seconds for one ready-made tune (17 Dec 2026; the user wants 1 to 3 seconds, always)."""

        contracts = self.store.contracts()

        def here():
            with self.lock:
                return generate(data, profile, package, contracts, test=True, **options)

        package_id = package_id_of(package)
        if self.pool is None or package_id is None:
            return here()
        until = time.time() + WORKERS_WAIT
        while self.pool.coming(package_id) and time.time() < until:
            self.current = "wacht op de rekenhulpen"
            if self.stop_event.wait(5):
                break
        return self.pool.make(data, profile, package_id, contracts, dict(options, test=True), here, keep=False)
