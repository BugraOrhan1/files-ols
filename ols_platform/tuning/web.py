"""OLS Tuner in the browser of another PC, served by the app on this PC.

All work happens here: the library, recognition, tuning and the checksum
rules of this PC are used; the other PC only uploads an original and downloads
the tuned BIN. Nothing of the library leaves this PC.

The server listens only on this PC itself (127.0.0.1) and on its Tailscale
address (100.64.0.0/10, the private VPN between the user's own devices). It
never listens on the local network or the internet, and refuses any other
client address as well. The page has the same functions as the app's main
screen: recognise, tune (with versions and pop strength), record the checksum
rule of an ECU (with the same confirmation as in the app), check the checksum
of a BIN, explain the references, a map proposal and the report.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import secrets
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from .on_top import ON_TOP_TRIED, TUNE_SEEN
from .result_cache import index_stamp
from .choices import SAME_AS, label_of, match_info, match_text, part_failed, same_as, tuned_note, short_reason, try_choice
from .ols_versions import profile_label

PORT = 8765
MAX_UPLOAD = 32 * 1024 * 1024
SESSION_SECONDS = 4 * 3600
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
LOCAL = ipaddress.ip_network("127.0.0.0/8")


def tailscale_addresses() -> list[str]:
    """This PC's Tailscale IPv4 addresses (none when Tailscale is not running)."""

    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    try:  # the Tailscale command line, when installed: also finds the address when the host name does not
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        found.update(line.strip() for line in out.stdout.splitlines() if line.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    out = []
    for text in sorted(found):
        try:
            if ipaddress.ip_address(text) in TAILSCALE:
                out.append(text)
        except ValueError:
            continue
    return out


def allowed_client(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip in LOCAL or ip in TAILSCALE


def checksum_question(family_key: str, mode: str | None) -> str:
    """The same question as the app's 'Checksum vastleggen…' asks."""

    ecu = family_key.rsplit("|", 1)[0]
    backup = ("\n\nDit is een " + mode + "-uitlezing. AutoTuner zegt zelf dat je bij gewijzigde gegevens uit een "
              "bench/boot-backup de checksum eerst moet corrigeren. Bevestig hier alleen als u dat doet (WinOLS-"
              "checksummodule) of zeker weet dat AutoTuner het voor deze ECU doet.") if mode in ("bench", "boot") else ""
    return (f"Wordt de checksum voor ECU {ecu} gecorrigeerd voordat het bestand in de ECU komt (door AutoTuner "
            "bij het schrijven, of door u in WinOLS)?\n\n"
            "De app past zelf geen checksum aan. Bevestig alleen als u dit voor deze ECU zeker weet; een BIN met "
            "een onjuiste checksum kan de ECU laten weigeren te starten. Met 'Checksum controleren…' kunt u het "
            "bestand voor het schrijven nakijken (ME7 en MED17/EDC17)." + backup)


class LibraryLoading(LookupError):
    """The library is still being loaded (about two minutes after the app starts): the page waits and asks again."""


WRONG_UNIT = {
    "tcu": "Dit bestand is van een versnellingsbak (TCU), niet van een motor. Druk op de knop TCU om verder te gaan.",
    "ecu": "Dit bestand is van een motor (ECU), niet van een versnellingsbak. Druk op de knop ECU om verder te gaan.",
}


class WrongUnit(LookupError):
    """The file is of the other kind of control unit than the one chosen on the page (ECU or TCU)."""

    def __init__(self, unit: str) -> None:
        super().__init__(WRONG_UNIT[unit])
        self.unit = unit


class TuneService:
    """What the web page can do; the app hands in its own library and settings."""

    def __init__(self, store, package: Callable[[], Any], options: Callable[[str], dict],
                 output_dir: Callable[[], Path], log=None, stats: Callable[[], dict] = dict,
                 damos: Callable[[], list] = list, ready_made: bool = False, pool=None) -> None:
        from .ready_made import ReadyMade

        self.pool = pool  # worker processes that make choices on other cores (None: all in this process)

        self.store = store
        self.package = package
        self.options = options
        self.output_dir = output_dir
        self.log = log
        self.stats = stats
        self.damos = damos
        self.sessions: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()  # one tune at a time: the library is large
        self.uploads = Path(store.root) / "web_uploads"
        self.used_at = 0.0  # last request of a person (page or app): Kant-en-klaar waits for them
        self.ready_made = ReadyMade(store, package, options, self.lock, lambda: self.used_at, log, pool=pool)
        if ready_made:
            self.ready_made.start()

    def touch(self) -> None:
        self.used_at = time.time()

    # ----- sessions -------------------------------------------------------
    def _session(self, token: str) -> dict[str, Any]:
        now = time.time()
        self.used_at = now
        for key in [k for k, s in self.sessions.items() if now - s["at"] > SESSION_SECONDS]:
            self.sessions.pop(key, None)
        session = self.sessions.get(token)
        if session is None:
            raise LookupError("Deze sessie is verlopen. Open het bestand opnieuw.")
        session["at"] = now
        stamp = index_stamp(self.store.root)
        if session["index_stamp"] != stamp:
            session.update(index_stamp=stamp, checked={}, versions={})
            for key in ("result", "last", "failed", "reasons", "tune_seen", "tuned"):
                session.pop(key, None)
        return session

    def recognise(self, name: str, data: bytes, kind: str = "") -> dict[str, Any]:
        """``kind``: 'ecu' or 'tcu' as chosen on the page; a file of the other kind is refused before any
        tuning work starts (``WrongUnit``). Empty: no choice made, every file is taken."""

        from .app import test_choices, unknown_file_choices
        from .choices import candidates, is_gearbox
        from .generate import GenerationRejected
        from .exact import known_versions
        from .generate import GenerationRejected, available_profiles

        self.touch()
        package = self.package()
        if package is None:
            raise LibraryLoading("De bibliotheek is op de server-pc nog niet geladen.")
        safe = "".join(ch if ch.isalnum() or ch in " ._-()" else "_" for ch in Path(name).name)[:120] or "origineel.bin"
        sha = hashlib.sha256(data).hexdigest()
        self.uploads.mkdir(parents=True, exist_ok=True)
        path = self.uploads / f"{sha[:16]}_{safe}"
        if not path.exists():
            path.write_bytes(data)
        if path.read_bytes() != data:
            raise LookupError("Het opgeslagen origineel wijkt af van de upload. Controleer de opslag.")
        opts = self.options(safe)
        notice = None
        with self.lock:
            try:
                family, variant, profiles = available_profiles(data, package, opts["hint"], opts["min_similarity"],
                                                               opts["family_floor"])
                versions = known_versions(data, package)
            except GenerationRejected as exc:
                if not unknown_file_choices(exc):
                    raise LookupError(exc.message) from exc
                # nothing of this car in the library: TEST choices only (the widest search, or why not)
                family, profiles, versions, notice = None, [], [], exc.message
        family_text = " ".join(str((family or {}).get(k) or "") for k in ("family_key", "ecu_type"))
        unit = "tcu" if is_gearbox(family_text) else "ecu"
        if family is not None and kind in ("ecu", "tcu") and kind != unit:
            raise WrongUnit(unit)
        # only candidates: the page asks /api/check for each and shows a tuning only once it was made
        found = candidates(profiles, versions, test_choices(profiles) if family is not None else
                           unknown_file_choices(GenerationRejected("no_family", "")),
                           family_text)
        if self.log:
            self.log.info("Web: origineel %s (%d bytes), familie %s, pakket %s; kandidaten: %s%s", safe, len(data),
                          (family or {}).get("family_key", "onbekend"), package["package_id"],
                          ", ".join(p for p, _ in found[:100]) or "geen", " …" if len(found) > 100 else "")
            if not any(p.partition("@")[0] == "opf_off" for p, _ in found):
                self.log.info("Web: losse OPF/GPF OFF is niet als kandidaat gevonden voor %s; "
                              "dat bewijst niet dat de bibliotheek geen OPF-voorbeelden bevat", safe)
        token = secrets.token_urlsafe(18)
        self.sessions[token] = {"path": path, "name": safe, "at": time.time(), "versions": {},
                                "candidates": dict(found), "checked": {}, "index_stamp": index_stamp(self.store.root)}
        self._ahead(self.sessions[token], tuned=False, data=data)
        try:  # what the library knows of this file's hardware and software numbers, with a strict status
            from .identdb import recognise as look_up

            known = look_up(self.store.root, data, self.damos())
        except Exception as exc:  # the recognition is extra: it never blocks tuning
            known = {"status": "UNVERIFIED", "why": f"Herkenning niet beschikbaar: {exc}", "tunings": [], "numbers": {}}
        return {"token": token, "name": safe, "size": len(data), "known": known,
                "candidates": [{"profile": p, "label": label} for p, label in found],
                "ecu": (family or {}).get("ecu_type") or (family or {}).get("family_key") or "onbekend",
                "notice": notice, "unit": unit}

    def _ahead(self, session: dict[str, Any], tuned: bool, skip=(), data: bytes | None = None) -> None:
        """Start every choice of the file now, on the other cores; /api/check then finds each one made."""

        package = self.package()
        if self.pool is None or package is None or not self.pool.ready(package["package_id"]):
            return
        from . import result_cache

        try:
            data = session["path"].read_bytes() if data is None else data
        except OSError:
            return
        contracts, options = self.store.contracts(), self.options(session["name"])
        plain = dict(options, on_top=True, tuned=tuned)
        for profile in session["candidates"]:
            if profile in skip or profile in session["checked"] or profile in session.get("failed", ()):
                continue
            name = result_cache.key(data, profile, package["package_id"], contracts, plain, root=self.store.root)
            if result_cache.load(self.store.root, name, data) is None:
                self.pool.ahead(data, profile, package["package_id"], contracts,
                                dict(plain, avoid=None, strength=None, test=True))

    def check(self, token: str, profile: str) -> dict[str, Any]:
        """Make one candidate tuning; the page offers it only when this works. The
        made tune is kept, so choosing it afterwards is instant."""

        session = self._session(token)
        label = session["candidates"].get(profile)
        if label is None:
            raise LookupError("Deze tuning hoort niet bij dit bestand.")
        result, why = None, part_failed(profile, label, session.setdefault("failed", set()))
        if why is None:
            result, why = try_choice(lambda p: self._prepare(session, p, 0)[0], profile)
        # the file is tuned when a tuning was added to its tune, or when that was tried (generate tries it only
        # for a file it found tuned): from then on no TEST is offered for it
        if (result is not None and result.identity.get("on_top_of")) or (why and ON_TOP_TRIED in why):
            session["tuned"] = True
        if (result is not None and result.identity.get("on_top_of")) or (why and any(t in why for t in TUNE_SEEN)):
            if not session.get("tune_seen"):
                self._ahead(session, tuned=True, skip={profile})  # the other choices start again, as additions
            session["tune_seen"] = True  # proven: the next choices are made as additions to the tune
        if result is not None and result.evidence_level == "TEST" and session.get("tuned"):
            result, why = None, "Een TEST wordt niet op een al getuned bestand gezet."
        twin = SAME_AS.get(profile)
        if result is not None and twin in session["candidates"]:
            if twin not in session["checked"]:
                made, _why = try_choice(lambda p: self._prepare(session, p, 0)[0], twin)
                if made is not None:
                    session["checked"][twin] = made
            why = same_as(profile, result, session["checked"])
            if why:
                result = None
        if result is None:
            session.setdefault("failed", set()).add(profile)
            session.setdefault("reasons", []).append(why)
            if self.log and len(session["reasons"]) <= 50:
                self.log.info("Web: tuning niet beschikbaar voor %s: %s – %s", session["name"], profile, why)
            edited = why.startswith("EDITED:")  # the file is tuned: the page says so when nothing can be added
            if edited:
                session["tuned"] = True
            why = why.removeprefix("EDITED:")
            return {"ok": False, "profile": profile, "label": label, "reason": short_reason(why), "text": why,
                    "edited": edited, "tuned_note": tuned_note(session.get("reasons", []), session.get("tune_seen"))}
        session["checked"][profile] = result
        percent, proof = match_info(result)
        on_top = bool(result.identity.get("on_top_of"))
        return {"ok": True, "profile": profile, "label": label_of(label, result) + (" (erbij)" if on_top else ""),
                "evidence": result.evidence_level, "match": percent, "match_text": match_text(result), "proof": proof,
                "on_top": on_top,
                "tuned_note": tuned_note(session.get("reasons", []), on_top or bool(session.get("tune_seen")))}

    def _prepare(self, session: dict[str, Any], profile: str, level: int, avoid=None, retard: float | None = None):
        from .generate import generate
        from .ols_versions import split_strength
        from .strength import pop_factor

        package = self.package()
        if package is None:
            raise LibraryLoading("De bibliotheek is op de server-pc nog niet geladen.")
        pops = split_strength(profile.partition("@")[0])[0] == "pop_bang"
        factor = pop_factor(level) if pops else 1.0
        from . import result_cache
        from .generate import GenerationRejected

        data = session["path"].read_bytes()
        contracts, options = self.store.contracts(), self.options(session["name"])
        tuned = bool(session.get("tune_seen"))
        name = None
        more = {} if retard is None else {"retard": retard}  # 'ignition no later than' (pops with a damos)
        if avoid is None and factor == 1 and retard is None:  # the plain choice of a file: the same answer when opened again
            name = result_cache.key(data, profile, package["package_id"], contracts,
                                    dict(options, on_top=True, tuned=tuned), root=self.store.root)
            hit = result_cache.load(self.store.root, name, data)
            if isinstance(hit, GenerationRejected):
                raise hit
            if hit is not None:
                return hit, pops, factor, data
        def here():
            with self.lock:
                return generate(data, profile, package, contracts, avoid=avoid, on_top=True, tuned=tuned,
                                strength=None if factor == 1 else factor, test=not avoid, **more, **options)

        try:
            if self.pool is not None and avoid is None:
                result = self.pool.make(data, profile, package["package_id"], contracts,
                                        dict(options, on_top=True, tuned=tuned, avoid=None,
                                             strength=None if factor == 1 else factor, test=True, **more), here)
            else:
                result = here()
        except GenerationRejected as exc:
            if name is not None:
                result_cache.save(self.store.root, name, data, exc)
            raise
        if name is not None:
            result_cache.save(self.store.root, name, data, result)
        return result, pops, factor, data

    def _answer(self, session: dict[str, Any], result, pops: bool, factor: float, data: bytes,
                version: int) -> dict[str, Any]:
        from .app import result_lines
        from .strength import strength_label

        from .app import read_mode

        session["result"], session["version"] = result, version
        session.pop("last", None)
        ready = result.integrity["ready_for_use"]
        label = f"Versie {version} – " if version > 1 else ""
        title = label + ("TEST – eerst op de auto testen" if result.evidence_level == "TEST" else
                         "Klaar om te maken" if ready else "Checksum nog niet vastgelegd")
        lines = result_lines(result, data, session["path"], self.stats(), self.damos())
        question = None
        if not ready:
            if "checksum_correction" in result.integrity:
                lines.append("De app heeft de ME7-checksums zelf gecorrigeerd en gecontroleerd. Klik op 'Checksum "
                             "vastleggen…' als u dat zo wilt schrijven (AutoTuner controleert bij het schrijven); "
                             "daarna kunt u de BIN maken.")
            else:
                lines.append("De app past geen checksum aan. Klik op 'Checksum vastleggen…' als AutoTuner de "
                             "checksum voor deze ECU bij het schrijven corrigeert; daarna kunt u de BIN maken.")
            question = checksum_question(result.family_key, read_mode(session["path"]))
        return {"ok": True, "ready": ready, "title": title, "text": "\n".join(lines), "pops": pops,
                "strength": strength_label(factor), "evidence": result.evidence_level,
                "areas": len(result.changes), "version": version, "checksum_question": question}

    def tune(self, token: str, profile: str, level: int, retard: float | None = None) -> dict[str, Any]:
        from .app import versions_avoid
        from .generate import GenerationRejected, refresh_integrity
        from .ols_versions import split_strength
        from .strength import pop_factor, strength_label

        session = self._session(token)
        try:
            made = session.get("checked", {}).get(profile) if level == 0 and retard is None else None
            package = self.package()
            if made is not None and package is not None and made.package_id == package["package_id"]:
                pops = split_strength(profile.partition("@")[0])[0] == "pop_bang"
                result = refresh_integrity(made, self.store.contracts())
                factor, data = 1.0, session["path"].read_bytes()
            else:
                result, pops, factor, data = self._prepare(session, profile, level, retard=retard)
        except GenerationRejected as exc:
            session.pop("result", None)
            session.pop("last", None)
            pops = split_strength(profile.partition("@")[0])[0] == "pop_bang"
            title = ("Deze sterkte lukt niet voor dit bestand" if level else
                     "Deze ontstekingsgrens lukt niet voor dit bestand" if retard is not None else
                     "Deze tuning lukt niet voor dit bestand")
            return {"ok": False, "title": title, "text": exc.message,
                    "pops": pops, "strength": strength_label(pop_factor(level) if pops else 1.0)}
        session["versions"][(profile, factor, retard)] = {"avoid": versions_avoid(result), "count": 1}
        session["profile"], session["level"] = profile, level
        return self._answer(session, result, pops, factor, data, 1)

    def new_version(self, token: str, profile: str, level: int, retard: float | None = None) -> dict[str, Any]:
        """Another real tune from the library (another example) when version 1 does not work on the car."""

        from .app import new_version_note, versions_avoid
        from .generate import GenerationRejected
        from .ols_versions import split_strength
        from .strength import pop_factor

        session = self._session(token)
        if session.get("result") is None:
            raise LookupError("Kies eerst een tuning.")
        pops = split_strength(profile.partition("@")[0])[0] == "pop_bang"
        factor = pop_factor(level) if pops else 1.0
        record = session["versions"].setdefault((profile, factor, retard), {
            "avoid": versions_avoid(session["result"]), "count": 1})
        number = record["count"] + 1
        try:
            result, pops, factor, data = self._prepare(session, profile, level, frozenset(record["avoid"]), retard)
        except GenerationRejected as exc:
            if exc.code == "no_other_version":
                return {"ok": False, "keep": True, "title": f"Geen versie {number}",
                        "text": f"{exc.message}\nVersie {record['count']} blijft gekozen."}
            raise LookupError(exc.message) from exc
        record["avoid"] |= versions_avoid(result)
        record["count"] = number
        result.notes.insert(1, new_version_note(number))
        return self._answer(session, result, pops, factor, data, number)

    def confirm_checksum(self, token: str) -> dict[str, Any]:
        """Only change the approval metadata, keeping the chosen version and its bytes."""
        from .generate import refresh_integrity
        from .ols_versions import split_strength
        from .strength import pop_factor

        session = self._session(token)
        result = session.get("result")
        if result is None:
            raise LookupError("Kies eerst een tuning.")
        family = result.family_key
        data = session["path"].read_bytes()
        package = self.package()
        if (hashlib.sha256(data).hexdigest() != result.input_sha256 or package is None
                or package["package_id"] != result.package_id):
            raise LookupError("Origineel of bibliotheek is gewijzigd. Open het bestand opnieuw.")
        ecu = family.rsplit("|", 1)[0]
        self.store.set_contract(family, "FLASH_TOOL_CORRECTS_ON_WRITE",
                                f"Bevestigd door gebruiker via de webpagina voor ECU {ecu}")
        if self.log:
            self.log.info("Web: checksumcontract vastgelegd voor %s", family)
        result = refresh_integrity(result, self.store.contracts())
        pops = split_strength(session["profile"].partition("@")[0])[0] == "pop_bang"
        factor = pop_factor(session["level"]) if pops else 1.0
        return self._answer(session, result, pops, factor, data, session["version"])

    def verify(self, name: str, data: bytes) -> dict[str, Any]:
        """'Checksum controleren…' for any BIN (e.g. after WinOLS corrected it)."""

        from .checksums import verify_text

        kind, text = verify_text(data)
        name = Path(name).name[:120]
        titles = {"ok": f"Checksum klopt – {name}", "warn": f"Checksum niet te controleren – {name}",
                  "error": f"Checksum klopt NIET – {name}"}
        if self.log:
            self.log.info("Web: checksumcontrole %s: %s", name, kind)
        return {"kind": kind, "title": titles.get(kind, name), "text": text}

    def analyze_dtc(self, data: bytes) -> dict[str, Any]:
        """Read-only diagnostic search; works even when no tuning is known."""
        from .dtc_analysis import analyze, format_report

        report = analyze(data, self.damos())
        return {"title": "DTC-analyse (alleen lezen)", "text": format_report(report), "analysis": report}

    def explain(self, token: str) -> dict[str, Any]:
        """'Uitleg: welke referentie past?'"""

        from .evidence import EvidenceGraph
        from .explain import explain, format_report

        session = self._session(token)
        package = self.package()
        if package is None:
            raise LibraryLoading("De bibliotheek is op de server-pc nog niet geladen.")
        data = session["path"].read_bytes()
        graph = EvidenceGraph(self.store.root)
        try:
            with self.lock:
                report = explain(data, package, store_root=self.store.root,
                                 hint=self.options(session["name"])["hint"], top=8, graph=graph)
        finally:
            graph.close()
        return {"title": "Uitleg: welke referentie past?", "text": format_report(report)}

    def proposal(self, token: str, profile: str) -> tuple[str, bytes, dict[str, Any]]:
        """'Kaartvoorstel…': review list (CSV) for WinOLS; never a flash file."""

        from .consensus import write_proposal

        session = self._session(token)
        profile = (profile or "stage1").partition("@")[0]
        target_dir = self.output_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{session['name']}_{profile}_kaartvoorstel.x"
        with self.lock:
            report = write_proposal(session["path"].read_bytes(), self.store.root, profile, target,
                                    source_name=session["name"])
        csv_path = Path(report["csv"])
        return csv_path.name, csv_path.read_bytes(), report

    def report(self, token: str) -> tuple[str, bytes]:
        """'Open rapport': the report of the BIN made last in this session."""

        session = self._session(token)
        last = session.get("last")
        if last is None:
            raise LookupError("Maak eerst de getunde BIN; het rapport hoort daarbij.")
        path = last.with_name(last.name + ".rapport.json")
        if not path.exists():
            raise LookupError("Het rapport van deze BIN is niet gevonden in de uitvoermap.")
        from .export import validate_export, verified_download

        _, report = verified_download(session["result"], session["path"], last)
        validate_export(session["result"], self.package(), self.store)
        return path.name, report

    def make_bin(self, token: str) -> tuple[str, bytes]:
        from .export import export_result, validate_export, verified_download

        session = self._session(token)
        result = session.get("result")
        if result is None:
            raise LookupError("Kies eerst een tuning.")
        if not result.integrity["ready_for_use"]:
            raise LookupError("De checksumregel voor deze ECU is nog niet vastgelegd. Klik eerst op "
                              "'Checksum vastleggen…'.")
        from .app import bin_name

        package = self.package()
        validate_export(result, package, self.store)
        name = bin_name(Path(session["name"]).stem, result, session.get("version", 1))
        target = self.output_dir()
        target.mkdir(parents=True, exist_ok=True)
        final = target / name
        if not final.exists():
            final, _report = export_result(result, session["path"], target, name, package, store=self.store)
        data, _ = verified_download(result, session["path"], final)
        validate_export(result, self.package(), self.store)
        session["last"] = final
        if self.log:
            self.log.info("Web: gemaakt %s", final.name)
        return final.name, data


class _Handler(BaseHTTPRequestHandler):
    service: TuneService
    server_version = "OLSTuner"

    def log_message(self, fmt, *args):  # quiet; the app log gets the important lines
        pass

    def _allowed(self) -> bool:
        if allowed_client(self.client_address[0]):
            return True
        self.send_error(403)
        return False

    def _json(self, value: dict, status: int = 200) -> None:
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._allowed():
            return
        url = urlparse(self.path)
        if url.path == "/":
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if url.path == "/api/kantenklaar":
            self._json(self.service.ready_made.state())
            return
        if url.path in ("/api/bin", "/api/report", "/api/proposal"):
            query = parse_qs(url.query)
            token = query.get("token", [""])[0]
            try:
                if url.path == "/api/bin":
                    name, data = self.service.make_bin(token)
                elif url.path == "/api/report":
                    name, data = self.service.report(token)
                else:
                    name, data, _report = self.service.proposal(token, query.get("profile", [""])[0])
            except LibraryLoading as exc:
                self._json({"error": str(exc), "loading": True}, 503)
                return
            except LookupError as exc:
                self._json({"error": str(exc)}, 400)
                return
            except Exception as exc:  # export checks refused
                self._json({"error": getattr(exc, "message", None) or str(exc)}, 400)
                return
            name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Disposition", f"attachment; filename=\"{name}\"")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_error(404)

    def do_POST(self):
        if not self._allowed():
            return
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD:
            self._json({"error": "Bestand te groot."}, 413)
            return
        body = self.rfile.read(length)
        try:
            if url.path == "/api/open":
                from urllib.parse import unquote

                name = unquote(self.headers.get("X-File-Name") or "origineel.bin")
                self._json(self.service.recognise(name, body, (self.headers.get("X-Unit-Kind") or "").lower()))
            elif url.path == "/api/dtc-analyze":
                self._json(self.service.analyze_dtc(body))
            elif url.path == "/api/verify":
                from urllib.parse import unquote

                self._json(self.service.verify(unquote(self.headers.get("X-File-Name") or "bestand.bin"), body))
            elif url.path in ("/api/checksum", "/api/explain"):
                ask = json.loads(body or b"{}")
                act = self.service.confirm_checksum if url.path == "/api/checksum" else self.service.explain
                self._json(act(str(ask.get("token", ""))))
            elif url.path == "/api/kantenklaar":
                if not ipaddress.ip_address(self.client_address[0]) in LOCAL:
                    self.send_error(403)
                    return
                ask = json.loads(body or b"{}")
                if ask.get("action") == "stop":
                    self.service.ready_made.stop()
                else:
                    self.service.ready_made.start()
                self._json(self.service.ready_made.state())
            elif url.path == "/api/check":
                ask = json.loads(body or b"{}")
                self._json(self.service.check(str(ask.get("token", "")), str(ask.get("profile", ""))))
            elif url.path in ("/api/tune", "/api/newversion"):
                ask = json.loads(body or b"{}")
                act = self.service.tune if url.path == "/api/tune" else self.service.new_version
                retard = ask.get("retard")
                self._json(act(str(ask.get("token", "")), str(ask.get("profile", "")), int(ask.get("level", 0)),
                               None if retard in (None, "") else float(retard)))
            else:
                self.send_error(404)
        except LibraryLoading as exc:  # the page waits and asks again by itself
            self._json({"error": str(exc), "loading": True}, 503)
        except WrongUnit as exc:  # the page asks to press the other button (ECU / TCU)
            self._json({"error": str(exc), "wrong_unit": exc.unit}, 409)
        except LookupError as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:  # shown on the page; the app keeps running
            self._json({"error": getattr(exc, "message", None) or str(exc)}, 400)


class WebServer:
    """Start/stop from the app. Listens on 127.0.0.1 and the Tailscale address."""

    def __init__(self, service: TuneService, port: int = PORT) -> None:
        self.service = service
        self.port = port
        self.servers: list[ThreadingHTTPServer] = []
        self.addresses: list[str] = []

    @property
    def running(self) -> bool:
        return bool(self.servers)

    def start(self, hosts: list[str] | None = None) -> list[str]:
        if self.running:
            return self.addresses
        handler = type("Handler", (_Handler,), {"service": self.service})
        hosts = hosts if hosts is not None else ["127.0.0.1", *tailscale_addresses()]
        for host in hosts:
            if not allowed_client(host):
                continue  # never on the local network or the internet
            try:
                server = ThreadingHTTPServer((host, self.port), handler)
            except OSError:
                continue
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.servers.append(server)
            self.addresses.append(f"http://{host}:{server.server_address[1]}")
        if not self.servers:
            raise OSError(f"Poort {self.port} is bezet; de server kon niet starten.")
        return self.addresses

    def stop(self) -> None:
        for server in self.servers:
            server.shutdown()
            server.server_close()
        self.servers, self.addresses = [], []


PAGE = """<!doctype html>
<html lang="nl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>OLS Tuner</title>
<style>
:root{--bg:#0d1526;--card:#16233f;--text:#e8f1ff;--muted:#9fb3d1;--accent:#3ee6ff;--ok:#00d49a;--warn:#ff9a3c;--err:#ff3b6b}
*{box-sizing:border-box}[hidden]{display:none!important}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 "Segoe UI",system-ui,sans-serif}
main{max-width:760px;margin:0 auto;padding:20px 16px 40px}h1{margin:0 0 4px;font-size:24px}
.sub{color:var(--muted);margin-bottom:18px}.card{background:var(--card);border-radius:10px;padding:16px;margin-bottom:12px}
.card h2{margin:0 0 10px;font-size:16px}.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
button,select,input[type=file]{font:inherit}button{background:#24365e;color:var(--text);border:1px solid #33507f;border-radius:8px;padding:8px 14px;cursor:pointer}
button.primary{background:var(--accent);color:#061020;border-color:var(--accent);font-weight:600}button:disabled{opacity:.45;cursor:default}
select{background:#0f1a30;color:var(--text);border:1px solid #33507f;border-radius:8px;padding:8px;min-width:260px;max-width:100%}
#msg{white-space:pre-wrap;border-left:4px solid var(--accent);padding:10px 12px;background:#101c33;border-radius:6px;display:none}
#msg.ok{border-color:var(--ok)}#msg.warn{border-color:var(--warn)}#msg.error{border-color:var(--err)}
#msg b{display:block;margin-bottom:4px}.muted{color:var(--muted)}#strength{min-width:110px;text-align:center}
</style></head><body><main>
<h1>OLS Tuner</h1><div class="sub">Op afstand: alles gebeurt op de server-pc met zijn eigen bibliotheek.</div>
<div class="card"><h2>1 · Origineel</h2><div class="row"><button id="kind_ecu" class="primary" title="Motorregeleenheid">ECU (motor)</button><button id="kind_tcu" title="Versnellingsbak-regeleenheid">TCU (versnellingsbak)</button></div>
<div class="row"><input type="file" id="file" accept=".bin,.ori,.BIN,.ORI">
<span id="fileinfo" class="muted"></span></div></div>
<div class="card"><h2>2 · Tuning</h2><div class="row"><select id="profile" disabled></select>
<span id="pops" class="row" hidden><button id="soft" title="55% van de echte tune">Soft</button><button id="normal" title="de echte tune">Normal</button><button id="hard" title="145%: harder dan de echte tune, eerst testen">Hard</button>
<button id="softer">Zachter</button><span id="strength">sterkte 100%</span><button id="harder">Harder</button></span>
<span id="retardbox" class="row" hidden><label for="retard" class="muted">Ontsteking niet later dan</label><select id="retard" style="min-width:150px">
<option value="">zoals de tune</option><option value="-8">-8°</option><option value="-10">-10°</option><option value="-12">-12°</option><option value="-15">-15°</option><option value="-18">-18°</option><option value="-20">-20°</option><option value="-25">-25°</option></select></span></div>
<div id="checking" class="muted" style="margin-top:6px"></div>
<div id="known" style="display:none;margin-top:8px;padding:8px 10px;border:1px solid #cbd5e1;border-radius:6px;background:#f8fafc;font-size:14px"></div>
<div id="tuned" style="display:none;margin-top:8px;padding:8px 10px;border:2px solid #b45309;border-radius:6px;background:#fff7ed;color:#7c2d12;font-weight:600"></div>
<div class="muted" style="margin-top:6px">Alleen tunings die voor dit bestand echt gemaakt zijn, staan in de lijst. Met (TEST) erachter: niet bewezen voor dit bestand, eerst op de auto testen.</div></div>
<div class="card"><h2>3 · Getunde BIN</h2><div class="row"><button id="make" class="primary" disabled>Maak getunde BIN</button>
<button id="checksum" hidden>Checksum vastleggen…</button>
<button id="newversion" disabled title="Werkt de tune niet op de auto: een andere echte tune uit de bibliotheek">Nieuwe versie</button>
<button id="report" disabled>Rapport</button></div></div>
<div class="card"><h2>Extra</h2><div class="row">
<label><button id="verifybtn" type="button">Checksum controleren…</button><input type="file" id="verifyfile" hidden accept=".bin,.ori,.BIN,.ORI"></label>
<button id="explain" disabled>Uitleg: welke referentie past?</button>
<button id="proposal" disabled title="Lijst om in WinOLS te controleren; geen flashbestand">Kaartvoorstel…</button></div></div>
<div id="msg"></div>
<div class="card"><h2>DTC-analyse · apart van tuning</h2>
<div class="muted">Alleen lezen. Kies een BIN; de A2L-map wordt ingesteld op de server-pc in Bibliotheek → Instellingen.</div>
<div class="row"><label><button id="dtcbtn" type="button">Kies BIN voor DTC-analyse…</button><input type="file" id="dtcfile" hidden accept=".bin,.ori,.BIN,.ORI"></label></div>
<pre id="dtc_result" style="white-space:pre-wrap;overflow-wrap:anywhere" hidden></pre>
<table id="dtc_table" hidden><thead><tr><th>Bestandspositie</th><th>Naam / code</th><th>Bron en status</th></tr></thead><tbody></tbody></table></div>
</main><script>
let token=null, level=0, busy=false, openRun=0, damos=false;
const $=id=>document.getElementById(id);
function show(kind,title,text){const m=$("msg");m.className=kind;m.style.display="block";m.innerHTML="";
 const b=document.createElement("b");b.textContent=title;m.appendChild(b);m.appendChild(document.createTextNode(text||""));}
const pause=ms=>new Promise(r=>setTimeout(r,ms));
async function ask(url,opts){for(let n=0;;n++){const r=await fetch(url,opts);if(r.status!==503||n>=240)return r;
 let j={};try{j=await r.clone().json();}catch(e){}if(!j.loading)return r;
 show("info","De bibliotheek wordt nog geladen… "," Even geduld, dit gaat vanzelf verder (meestal binnen 2 minuten).");await pause(4000);}}
async function call(url,opts){const r=await ask(url,opts);const j=await r.json();if(!r.ok){const e=new Error(j.error||r.statusText);e.data=j;throw e;}return j;}
function setBusy(b){busy=b;$("profile").disabled=b||!token||!$("profile").options.length;$("softer").disabled=b;$("harder").disabled=b;
 for(const n of ["soft","normal","hard","retard"])$(n).disabled=b;
 $("explain").disabled=b||!token;$("proposal").disabled=b||!token;$("verifybtn").disabled=b;$("dtcbtn").disabled=b;$("checksum").disabled=b;
 if(b){$("make").disabled=true;$("newversion").disabled=true;}}
let ready=false, question=null;
async function download(url,okTitle,okText){const r=await ask(url);
 if(!r.ok){let m=r.statusText;try{m=(await r.json()).error;}catch(e){}throw new Error(m);}
 const name=(r.headers.get("Content-Disposition")||"").split('"')[1]||"bestand";
 const u=URL.createObjectURL(await r.blob());const a=document.createElement("a");a.href=u;a.download=name;a.click();
 setTimeout(()=>URL.revokeObjectURL(u),5000);show("ok",okTitle+name,okText);return name;}
let kind="ecu";
function setKind(k){kind=k;$("kind_ecu").className=k==="ecu"?"primary":"";$("kind_tcu").className=k==="tcu"?"primary":"";}
$("kind_ecu").onclick=()=>{setKind("ecu");openFile();};$("kind_tcu").onclick=()=>{setKind("tcu");openFile();};
$("file").onchange=()=>openFile();
async function openFile(){const f=$("file").files[0];if(!f||busy)return;setBusy(true);show("info","Bestand wordt herkend…","");
 try{const j=await call("/api/open",{method:"POST",headers:{"X-File-Name":encodeURIComponent(f.name),"X-Unit-Kind":kind},body:await f.arrayBuffer()});
  token=j.token;level=0;damos=!!(j.known&&j.known.damos);$("retard").value="";$("retardbox").hidden=true;$("report").disabled=true;$("fileinfo").textContent=`${j.name} · ${j.size.toLocaleString("nl-NL")} bytes · ${j.unit==="tcu"?"TCU":"ECU"} ${j.ecu}`;
  const s=$("profile");s.innerHTML="";setBusy(false);s.disabled=true;showKnown(j.known);
  await checkAll(j);}
 catch(e){token=null;setBusy(false);const w=e.data&&e.data.wrong_unit;
  if(w){$("profile").innerHTML="";$("fileinfo").textContent=f.name;showKnown(null);show("warn",w==="tcu"?"Dit is een TCU (versnellingsbak)":"Dit is een ECU (motor)",e.message);}
  else show("error","Niet gelukt",e.message);}}
function showKnown(k){const box=$("known");if(!k){box.style.display="none";return;}
 const color={"VERIFIED 100%":"#166534","PARTIAL":"#b45309","UNVERIFIED":"#991b1b","INCOMPATIBLE":"#7f1d1d"}[k.status]||"#334155";
 const rows=[["Merk",k.brand],["Model",[k.vehicle,k.model].filter(Boolean).filter((v,i,a)=>a.indexOf(v)===i).join(" · ")],
  ["Bouwjaar",k.year],["Motor",[k.engine,k.power,k.fuel].filter(Boolean).join(" · ")],["Versnellingsbak",k.gearbox],
  ["ECU",[k.ecu_manufacturer,k.ecu_type].filter(Boolean).join(" ")],["Hardwarenummer",[k.hw_number,k.hw_code].filter(Boolean).join(" / ")],
  ["Softwarenummer",k.sw_number],["Damos/A2L",k.damos?`${k.damos.label} (EPK ${k.damos.epk}, ${k.damos.maps} kaarten)`:k.damos_file?`${k.damos_file} (EPK in dit origineel gevonden)`:"geen passende damos"],
  ["Tunings van deze software",(k.tunings||[]).length?`${k.tunings.length} soorten voorbeelden`:(k.related_tunings||[]).length?"alleen van verwante software":"geen"]];
 box.textContent="";const head=document.createElement("div");head.style.cssText="font-weight:700;color:"+color;
 head.textContent="Herkenning: "+k.status;box.appendChild(head);
 const why=document.createElement("div");why.style.cssText="margin:2px 0 6px;color:#475569";why.textContent=k.why||"";box.appendChild(why);
 for(const [name,value] of rows){if(!value)continue;const d=document.createElement("div");
  const b=document.createElement("b");b.textContent=name+": ";d.appendChild(b);d.appendChild(document.createTextNode(value));box.appendChild(d);}
 box.style.display="block";}
async function checkAll(j){const run=++openRun,s=$("profile"),n=j.candidates.length;let first=true,edited=null;
 $("tuned").style.display="none";
 show("info","Beschikbare tunings worden gezocht…","Alleen tunings die voor dit bestand echt gemaakt kunnen worden, komen in de lijst.");
 for(let i=0;i<n;i++){const c=j.candidates[i];if(run!==openRun)return;
  $("checking").textContent=`Bezig met zoeken: ${i+1} van ${n}…`;
  let a;try{a=await call("/api/check",{method:"POST",body:JSON.stringify({token,profile:c.profile})});}
  catch(e){a={ok:false};}
  if(!a.ok&&a.edited&&!edited)edited=a.text;
  if(a.tuned_note){$("tuned").textContent="LET OP: dit bestand is al getuned. "+a.tuned_note;$("tuned").style.display="block";}
  if(run!==openRun)return;
  if(a.ok){const o=document.createElement("option");o.value=a.profile;o.textContent=a.label+(a.match_text?` – ${a.match_text}`:"");o.title=a.proof||"";s.appendChild(o);
   if(first){first=false;s.value=a.profile;s.disabled=busy;await tune();}else if(!busy)s.disabled=false;}}
 $("checking").textContent=first?"":`${s.options.length} tuning(s) beschikbaar voor dit bestand.`;
 if(first){s.disabled=true;$("make").disabled=true;$("newversion").disabled=true;
  $("pops").hidden=true;
  if(edited)show("warn","Dit bestand is al getuned",edited);
  else show("warn","Geen tunings beschikbaar","Voor dit bestand heeft de bibliotheek geen tuning die zeker gemaakt kan worden.");}}
$("profile").onchange=()=>{level=0;$("retard").value="";tune();};
$("soft").onclick=()=>{level=-3;tune();};$("normal").onclick=()=>{level=0;tune();};$("hard").onclick=()=>{level=3;tune();};
$("retard").onchange=()=>tune();
function retardShown(){const p=$("profile").value.split("@")[0];$("retardbox").hidden=!(damos&&(p==="pop_bang"||p==="burble"));}
$("softer").onclick=()=>{level--;tune();};$("harder").onclick=()=>{level++;tune();};
$("newversion").onclick=()=>tune("/api/newversion");
async function tune(url){if(!token)return;const again=url==="/api/newversion";setBusy(true);
 show("info",again?"Andere versie wordt gezocht…":"Tuning wordt voorbereid…","");
 try{const j=await call(url||"/api/tune",{method:"POST",body:JSON.stringify({token,profile:$("profile").value,level,retard:$("retardbox").hidden?"":$("retard").value})});
  if(j.keep){setBusy(false);show("warn",j.title,j.text);$("make").disabled=!ready;$("newversion").disabled=true;
   $("softer").disabled=$("strength").textContent==="sterkte 25%";$("harder").disabled=$("strength").textContent==="sterkte 200%";return;}
  $("pops").hidden=!j.pops;$("strength").textContent=j.strength;retardShown();
  if(j.pops){const p=parseInt(j.strength.replace(/\\D/g,""));if(p<=25)level=Math.max(level,-5);if(p>=200)level=Math.min(level,7);}
  setBusy(false);$("softer").disabled=j.strength==="sterkte 25%";$("harder").disabled=j.strength==="sterkte 200%";
  $("report").disabled=true;
  if(!j.ok){ready=false;question=null;$("checksum").hidden=true;show("error",j.title,j.text);return;}
  ready=j.ready;question=j.checksum_question;$("checksum").hidden=j.ready||!question;
  show(j.evidence==="TEST"||!j.ready?"warn":"ok",j.title,j.text);$("make").disabled=!j.ready;$("newversion").disabled=false;}
 catch(e){setBusy(false);show("error","Niet gelukt",e.message);}}
$("make").onclick=async()=>{setBusy(true);
 try{await download("/api/bin?token="+encodeURIComponent(token),"Gedownload: ","Ook bewaard in de uitvoermap op de server-pc, met rapport.");
  $("report").disabled=false;}
 catch(e){show("error","Niet opgeslagen",e.message);}
 setBusy(false);$("make").disabled=false;$("newversion").disabled=false;};
$("report").onclick=async()=>{try{await download("/api/report?token="+encodeURIComponent(token),"Rapport gedownload: ","");}
 catch(e){show("error","Geen rapport",e.message);}};
$("checksum").onclick=async()=>{if(!token||!question)return;if(!confirm(question))return;setBusy(true);
 show("info","Checksum wordt vastgelegd…","");
 try{const j=await call("/api/checksum",{method:"POST",body:JSON.stringify({token})});setBusy(false);
  $("pops").hidden=!j.pops;$("strength").textContent=j.strength;
  if(!j.ok){show("error",j.title,j.text);return;}
  ready=j.ready;question=j.checksum_question;$("checksum").hidden=j.ready||!question;
  show(j.evidence==="TEST"||!j.ready?"warn":"ok",j.title,j.text);$("make").disabled=!j.ready;$("newversion").disabled=false;}
 catch(e){setBusy(false);show("error","Niet vastgelegd",e.message);}};
$("verifybtn").onclick=()=>$("verifyfile").click();
$("verifyfile").onchange=async()=>{const f=$("verifyfile").files[0];if(!f)return;setBusy(true);show("info","Checksum wordt gecontroleerd…","");
 try{const j=await call("/api/verify",{method:"POST",headers:{"X-File-Name":encodeURIComponent(f.name)},body:await f.arrayBuffer()});
  show(j.kind,j.title,j.text);}catch(e){show("error","Checksum niet gecontroleerd",e.message);}
 $("verifyfile").value="";setBusy(false);$("make").disabled=!ready;$("newversion").disabled=!token;};
$("dtcbtn").onclick=()=>$("dtcfile").click();
$("dtcfile").onchange=async()=>{const f=$("dtcfile").files[0];if(!f)return;setBusy(true);
 const result=$("dtc_result"),table=$("dtc_table"),body=table.querySelector("tbody");body.replaceChildren();table.hidden=true;
 result.hidden=false;result.textContent="DTC-analyse loopt…";
 try{const j=await call("/api/dtc-analyze",{method:"POST",body:await f.arrayBuffer()});result.textContent=j.title+"\\n"+j.text;
  const rows=[...j.analysis.maps.map(m=>[m.offset,m.name,"A2L-kandidaat: "+m.description]),
              ...j.analysis.strings.map(m=>[m.offset,m.code,"Tekst, onbevestigd"])];
  for(const row of rows){const tr=document.createElement("tr");for(const value of ["0x"+row[0].toString(16).toUpperCase(),row[1],row[2]]){
   const td=document.createElement("td");td.textContent=value;tr.appendChild(td);}body.appendChild(tr);}table.hidden=rows.length===0;}
 catch(e){result.textContent="DTC-analyse mislukt: "+e.message;}finally{$("dtcfile").value="";setBusy(false);$("make").disabled=!ready;$("newversion").disabled=!token;}};
$("explain").onclick=async()=>{setBusy(true);show("info","Bezig met vergelijken…","");
 try{const j=await call("/api/explain",{method:"POST",body:JSON.stringify({token})});show("info",j.title,j.text);}
 catch(e){show("error","Geen uitleg",e.message);}setBusy(false);$("make").disabled=!ready;$("newversion").disabled=!token;};
$("proposal").onclick=async()=>{setBusy(true);show("info","Kaartvoorstel wordt gemaakt…","");
 try{await download("/api/proposal?token="+encodeURIComponent(token)+"&profile="+encodeURIComponent($("profile").value),
  "Kaartvoorstel gedownload: ","Lijst om in WinOLS te controleren; dit is geen complete tune en geen flashbestand.");}
 catch(e){show("warn","Geen kaartvoorstel",e.message);}setBusy(false);$("make").disabled=!ready;$("newversion").disabled=!token;};
</script></body></html>
"""
