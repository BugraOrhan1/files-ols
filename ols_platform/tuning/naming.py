"""The ECU type of an original whose project does not name it.

16 % of the examples come from projects without an ECU type (17 Dec 2026). Their software nearly always stands
in the library a second time, in a project that does name it: another revision or another car of the same ECU.
The type is taken over only from originals that are nearly the same file (same size, at least LIKENESS of the
sampled words equal) and only when those agree. Nothing is read from a project or file name.
"""

from __future__ import annotations

import base64
import re
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable

from . import fast_search
from .fileio import read_json, write_json
from .package import FP_SAMPLES, is_named_label, normalize_family_label

LIKENESS = 0.95
AGREE = 0.80      # share of the nearest originals that must carry the same type
NEAREST = 15
FILE = "ecu_namen.json"
VERSION = 1
PRE = 64          # words compared first; the few originals that pass are compared in full

# A real type name. 'BOSCH 351761', 'SH7058' (a processor) or '3000' in a project says nothing about the ECU.
_TYPE = re.compile(
    r"^(EDC1[567]|MEDG?\d|MEVD?\d|ME\d|M[DG]1C[A-Z]\d|SID\d|SIMOS\d|DCM\d|DCU\d|CRD\d|PCR\d|PPD\d|MSD\d|MSV\d|MSS\d|MS4\d|"
    r"EMS\d|SDI\d|DDE\d|IAW ?\d|MJD ?\d|DQ\d|DL\d|\dHP\d)")


def is_type_name(label: str) -> bool:
    return bool(_TYPE.match(normalize_family_label(label)))


_GEARBOX_MARK = re.compile(rb"EV_TCM(DQ|DL|AL|VL)(X\d{2}|\d{3})")


_ZF_MARK = re.compile(rb"ZFADINFO\*[ -~]{1,40}?\*[A-Z]{2,12}\*([0-9A-Z]{3,10})\*")


def marked_zf(data: bytes) -> str | None:
    """The type a ZF gearbox file names itself: 'ZFADINFO*ZCVA48RB_8HP3G_BMW_CV48A*BMW*8HP3G*' is a ZF 8HP3G
    (8HP, third generation). Measured 19 Dec 2026: 'ZFADINFO' stands in ZF gearbox originals only; of 1,500
    originals of other families the 4 that carry it are ZF gearboxes from projects without a type. A BMW 5
    series 8HP3G of 4 MB was taken for an EDC17C50 engine and offered engine tunings: no example of that gearbox
    is in the library, and an engine project of the same size was the nearest."""

    found = _ZF_MARK.search(data)
    return f"TCU ZF {found.group(1).decode()}" if found else None


def marked_gearbox(data: bytes) -> str | None:
    """The gearbox type a Volkswagen group file names itself: 'EV_TCMALX52011' is an AL552, 'EV_TCMDQ38106' a
    DQ381. Measured 17 Dec 2026: in 840 of 1,813 gearbox originals and in 2 of 2,500 others (both without a
    clear type name). One engine file does carry it (Golf GTI SIMOS18.10, 6 MB: engine and gearbox read into one
    file), so it only counts where the file has no clear engine type."""

    found = _GEARBOX_MARK.search(data)
    if found is None:
        return None
    kind, number = found.group(1).decode(), found.group(2).decode()
    if number.startswith("X"):  # the whole range, e.g. ALx52: written as 5
        number = "5" + number[1:]
    return kind + number if len(number) == 3 else None


def agreed(labels: list[str]) -> str | None:
    """The type AGREE of ``labels`` (nearest first) name. 'EDC15' next to 'EDC15C2' is no contradiction: the
    short name counts for the longer one that is named most, and is the answer when none is named enough."""

    if not labels:
        return None
    votes = Counter(labels)
    need = AGREE * len(labels)
    best = None
    for label, own in votes.items():
        short = sum(n for other, n in votes.items() if other != label and label.startswith(other))
        if own + short >= need and own >= short:
            if best is None or (own, label) > best:
                best = (own, label)
    if best is not None:
        return best[1]
    for label, own in sorted(votes.items(), key=lambda x: (-len(x[0]), x[0])):  # the common beginning, when named itself
        if sum(n for other, n in votes.items() if other.startswith(label)) >= need:
            return label
    return None


class Likeness:
    """Finds the nearly equal originals with a type name."""

    def __init__(self, entries: Iterable[dict[str, Any]], label_of: Callable[[dict[str, Any]], str]) -> None:
        np = fast_search.np
        groups: dict[int, dict[str, tuple[str, bytes]]] = {}
        for entry in entries:
            label = normalize_family_label(label_of(entry))
            if is_type_name(label):
                groups.setdefault(entry["size"], {}).setdefault(entry["original_sha256"],
                                                                (label, base64.b64decode(entry["fp"])))
        self.groups = {}
        for size, found in groups.items():
            rows = [(sha, label, fp) for sha, (label, fp) in found.items() if len(fp) == FP_SAMPLES * 4]
            if rows:
                words = np.frombuffer(b"".join(r[2] for r in rows), dtype="<u4").reshape(len(rows), FP_SAMPLES)
                self.groups[size] = ([r[0] for r in rows], [r[1] for r in rows], words, {})

    def _column(self, group: tuple, number: int):
        """One sampled word of every original next to each other: compared without walking through all others."""

        columns = group[3]
        if number not in columns:
            columns[number] = group[2][:, number].copy()
        return columns[number]

    def name(self, size: int, fp: bytes, sha: str = "") -> str | None:
        np = fast_search.np
        group = self.groups.get(size)
        if group is None or len(fp) != FP_SAMPLES * 4:
            return None
        shas, labels, words, _columns = group
        own = np.frombuffer(fp, dtype="<u4")
        telling = np.flatnonzero(fast_search._informative(own))
        if len(telling) < FP_SAMPLES // 8:  # nearly empty: says nothing
            return None
        first = telling[np.linspace(0, len(telling) - 1, PRE).astype(int)]
        equal = np.zeros(len(shas), dtype=np.int16)
        for number in first.tolist():
            equal += self._column(group, number) == own[number]
        near = np.flatnonzero(equal >= PRE * (LIKENESS - 0.15))
        if not len(near):
            return None
        there = words[near]
        useful = np.count_nonzero(fast_search._informative(there), axis=1)
        share = np.count_nonzero((there == own) & fast_search._informative(own), axis=1) / np.maximum(1, useful)
        picked = []
        for at in np.argsort(-share, kind="stable").tolist():
            if share[at] < LIKENESS or len(picked) == NEAREST:
                break
            if shas[near[at]] != sha:
                picked.append(labels[near[at]])
        return agreed(picked)


def known_names(root: Path) -> dict[str, str]:
    """original_sha256 -> ECU type, as found before."""

    data = read_json(Path(root) / FILE, None)
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return {}
    return data.get("names", {})


def named_family(family_key: str, original_sha256: str, names: dict[str, str]) -> str:
    """The family key with the found ECU type, for a project that names none."""

    label, _sep, size = family_key.rpartition("|")
    name = names.get(original_sha256)
    return f"{name}|{size}" if name and not is_named_label(label) else family_key


def learn_names(root: Path, package: Any, say: Callable[[str], None] = lambda text: None) -> dict[str, str]:
    """Name every original of ``package`` whose project has no ECU type and that was not looked at before."""

    root = Path(root)
    data = read_json(root / FILE, None)
    if not isinstance(data, dict) or data.get("version") != VERSION:
        data = {"version": VERSION, "names": {}, "open": []}
    names = data["names"]
    if fast_search.np is None or package is None:
        return names

    def label_of(entry: dict[str, Any]) -> str:
        return entry["family_key"].rpartition("|")[0]

    entries = package.fingerprints()
    seen = set(names) | set(data["open"])
    todo = {e["original_sha256"]: e for e in entries
            if not is_named_label(label_of(e)) and e["original_sha256"] not in seen}
    if not todo:
        return names
    say(f"ECU-type zoeken voor {len(todo)} originelen zonder naam.")
    # a name that was found this way is no proof for the next one
    likeness = Likeness((e for e in entries if e["original_sha256"] not in names), label_of)
    for sha, entry in todo.items():
        name = likeness.name(entry["size"], base64.b64decode(entry["fp"]), sha)
        if name:
            names[sha] = name
        else:
            data["open"].append(sha)
    write_json(root / FILE, data)
    say(f"ECU-type gevonden voor {sum(sha in names for sha in todo)} van {len(todo)} originelen.")
    return names
