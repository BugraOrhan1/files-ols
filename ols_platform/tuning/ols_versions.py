"""Version names and binary version payloads of WinOLS projects.

Two independent facts are combined:

* The project's *RevisionTag* string (length-prefixed, near the start of the
  file) lists the version names in slot order together with WinOLS' checksum
  note per version, e.g. ``1 (Original,\\t Stage 1:\\t NOCS)``.
* The parser adapter enumerates fixed-stride binary slots.

Slot order versus tag order was confirmed on four sample projects by matching
SHA-256 hashes of independent WinOLS exports to the slot payloads (see
``TUNING_STATUS.md``). The parser's own per-slot names are *not* used: they
were observed to be shifted.
"""

from __future__ import annotations

import hashlib
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Version names may contain commas ("Stage 1, Vmax") and be long; only ",\t "
# separates versions.
_TAG_PATTERN = re.compile(rb"(\d{1,3}) \(((?:[^\x00-\x08,\t]|,(?!\t)){1,250})(?:,\t |\))")
_HEADER_SCAN_BYTES = 1024 * 1024


@dataclass(frozen=True)
class VersionTag:
    index: int
    name: str
    checksum_note: str


@dataclass(frozen=True)
class RevisionTag:
    declared_count: int
    versions: tuple[VersionTag, ...]
    raw: str


def read_revision_tag(path: Path) -> RevisionTag | None:
    with path.open("rb") as handle:
        head = handle.read(_HEADER_SCAN_BYTES)
    return parse_revision_tag(head)


def parse_revision_tag(head: bytes) -> RevisionTag | None:
    for match in _TAG_PATTERN.finditer(head):
        start = match.start()
        if start < 4:
            continue
        (length,) = struct.unpack_from("<I", head, start - 4)
        if length <= 0 or start + length > len(head) or length > 64 * 1024:
            continue
        raw = head[start:start + length].decode("latin-1")
        if not raw.endswith(")"):
            continue
        declared = int(match.group(1).decode())
        inner = raw[raw.index("(") + 1:-1]
        items = inner.split(",\t ")
        versions: list[VersionTag] = []
        for index, item in enumerate(items):
            if ":\t " in item:
                name, note = item.split(":\t ", 1)
            else:
                name, note = item, ""
            versions.append(VersionTag(index, name.strip(), note.strip()))
        if not versions or len(versions) != declared + 1:
            continue
        return RevisionTag(declared, tuple(versions), raw)
    return _parse_old_revision_tag(head)


_OLD_TAG_START = re.compile(rb"\d{1,3} \(")
_OLD_TAG_AREA = 0x4000


def _parse_old_revision_tag(head: bytes) -> RevisionTag | None:
    """Older projects (format 356-397) separate the names with ", " and no tab.

    A name may itself hold ", ", so a tag only counts when the number of names
    is exactly the declared one. Slot order and image offset of this format
    were confirmed on 249 originals and 266 tuned versions that are byte
    identical to images of newer projects."""

    for match in _OLD_TAG_START.finditer(head[:_OLD_TAG_AREA]):
        start = match.start()
        if start < 4:
            continue
        (length,) = struct.unpack_from("<I", head, start - 4)
        if not 4 < length <= 4096 or start + length > len(head):
            continue
        raw = head[start:start + length].decode("latin-1")
        if not raw.endswith(")") or any(ord(ch) < 32 and ch != "	" for ch in raw):
            continue
        declared = int(raw.split(" ", 1)[0])
        inner = raw[raw.index("(") + 1:-1]
        for separator in (",	 ", ", "):
            items = inner.split(separator)
            if len(items) != declared + 1 or not all(item.strip() for item in items):
                continue
            versions = []
            for index, item in enumerate(items):
                name, _sep, note = item.partition(":	 ")
                versions.append(VersionTag(index, name.strip(), note.strip()))
            if all(v.name for v in versions):
                return RevisionTag(declared, tuple(versions), raw)
    return None


# Tuning components recognised in WinOLS version names. Order = display order.
COMPONENTS: list[tuple[str, str, re.Pattern]] = [
    (key, label, re.compile(pattern, re.IGNORECASE)) for key, label, pattern in (
        ("egr_off", "EGR OFF", r"\b(egr|agr)\b|\b(egr|agr)[ _-]?off|\bno ?(egr|agr)\b"),
        ("dpf_off", "DPF OFF", r"\b(dpf|fap)\b|\b(dpf|fap)[ _-]?off|\bno ?(dpf|fap)\b|partikel"),
        ("opf_off", "OPF/GPF OFF", r"\b(opf|gpf)\b|\b(opf|gpf)[ _-]?off|\bno ?(opf|gpf)\b"),
        ("adblue_off", "AdBlue OFF", r"adblue|\bscr\b|\bnox\b"),
        ("cat_off", "Lambda/KAT OFF", r"lambda|\blamda[ -]?(off|remove|delete)\b|\bo2\b|\bcat\b|\bkat\b|decat|catalyst|katalysator|kat ?off|cat ?off"),
        ("dtc_off", "DTC OFF", r"\bdtc"),
        ("pop_bang", "Pop & Bang", r"pop|bang|burble|crackle|\bp ?& ?b\b|\bpnb\b"),
        # Not 'limiter' alone: rev, torque, smoke and boost limiters were learned as Vmax (389 library tunes,
        # 3 Dec 2026: 'stage 1 + RPM Limiter', 'Torque Limiter', 'Soft Limiter Off').
        ("vmax", "Vmax", r"v ?-?max|speed ?limit|\bspeed ?(off|uit|aus)\b|top ?speed"),
        ("launch_control", "Launch control", r"launch|\blc\b"),
        ("hardcut", "Hardcut", r"hard ?cut"),
        ("nmax", "Nmax (toerenbegrenzer)", r"\bn[ -]?max\b|\bmax[ -]?rpm\b|\brpm[ -]?max\b"),
        ("immo_off", "IMMO OFF", r"immo"),
        ("swirl_off", "Swirl/flaps OFF", r"swirl|\bflaps?\b|drall"),
        ("start_stop_off", "Start/Stop OFF", r"start ?(/|&|\+|en|and|und)? ?stop|\bs ?[/&] ?s\b"),
        ("maf_off", "MAF OFF", r"\bmaf\b|\blmm\b"),
        ("torque_monitor_off", "Torque monitoring OFF", r"torq(ue)? ?monitor"),
        ("evap_off", "EVAP OFF", r"evap"),
        ("tva_off", "TVA OFF", r"\btva\b"),
        ("e85", "E85/Flex", r"\be85\b|flex ?fuel"),
        ("eco", "Eco tuning", r"\beco[ -]?(tune|tuning|remap|map|mode)\b|\b(tune|tuning|remap)[ -]?eco\b"),
        ("anti_lag", "Anti-lag", r"\banti[ -]?lag\b"),
        ("no_lift_shift", "No-lift shift", r"\bno[ -]?lift[ -]?shift\b|\bflat[ -]?shift\b"),
        ("map_switching", "Map switching", r"\bmap[ -]?switch(ing)?\b|\bswitchable[ -]?maps?\b"),
        # a gearbox control unit's tune as tuners name it when they say no stage ('TCU Tuning', 'DSG-Remap',
        # 'gearbox_mod'): about 130 library versions on DQ250/DQ500/DQ200 were not learned (4 Dec 2026)
        ("gearbox", "Versnellingsbak-tune", r"\btcu ?-?(tun|remap|mod)|\bdsg ?-?(tun|remap|mod)|"
                                             r"gearbox ?-?(tun|remap|mod)|getriebe ?-?(tun|opt|soft)"),
    )
]
COMPONENT_LABELS = {key: label for key, label, _ in COMPONENTS}
COMPONENT_LABELS["burble"] = "Burble"  # made by the app from the pops (pops_damos), never learned on its own
_STAGE = re.compile(r"\b(stage|stag|stufe|stg|st|step|etappe|level|lvl)[ ._-]?([1-4])(?!\d)", re.IGNORECASE)
# Versions their own author marked as faulty.
_BAD = re.compile(r"\bbad ?files?\b|\blimp\b|limp ?mode|notlauf|(gives|has|with|copy) errors|\ball problems|"
                  r"not good|blue ?screen|(does ?n.?t|not) (start|run|work)|nicht gut|l[aä]uft nicht|"
                  r"\b(test|testing|testfile|testdatei|not tested)\d*\b|"
                  r"niet volledig|niet af|nicht fertig|unvollst|unfinished|not (finished|complete)|incomplete|geht nicht|defekt|\bfehlerhaft|\bkaputt")
# Emission systems or fault codes in spellings the components do not cover
# ('Lamda' without a clear action, 'P0420'). Such a version is no plain stage, and it is
# not added to the emission profiles either: it is simply not learned.
_HIDDEN_OF = (("egr_off", r"\b(no ?)?(egr|agr)(?!ee)"), ("dpf_off", r"dpf|\b(no ?)?(fap|rpf)(?=off|\d)|particul"),
              ("opf_off", r"\b(no ?)?(opf|gpf)(?=off|\d)"),
              ("cat_off", r"lamda|\bcats\b|\bkats\b|vorkat|racecat|catal[sy]"),
              ("dtc_off", r"dtcoff|\bp[0-3][0-9a-f]{3}(?![0-9a-f])"),
              # a changed rev limiter ('stage 1 + RPM Limiter', 'Soft Limiter Off', 'Stage 1 inc Popcorn Limiter')
              # is no plain stage either; only a version named hardcut is learned as such
              ("hardcut", r"(rev|rpm|drehzahl|toeren) ?-?(limit|begrenz)|(soft|neutral|popcorn) ?-?(soft ?-?)?limiter|"
                          r"limiter ?-?(erh|rais|higher|increas|up\b)"))
_HIDDEN_OF = tuple((key, re.compile(pattern)) for key, pattern in _HIDDEN_OF)
# Vmax named but not changed: 'ohne Vmax', 'stage 2 no vmax', 'Vmax Serie', 'VMAX_unchanged' (128 library tunes,
# 3 Dec 2026). 'no speed limit' stays a Vmax tune: there the limit is gone.
_NO_VMAX = re.compile(r"\b(no|without|w/o|ohne|zonder|sans|kein|keine|geen|not)\b ?-?v ?-?max|"
                      r"v ?-?max ?[=:-]? ?(serie|series|original|orig|ori|stock|unchanged|unveraendert|unverändert|"
                      r"ongewijzigd|origineel|standard|std|not changed|nicht (ge|ver)(ä|ae)ndert)\b")
# A mentioned Nmax that was explicitly left stock is not an Nmax tune.
_NMAX_UNCHANGED = re.compile(
    r"\b(no|without|w/o|ohne|zonder|sans|kein|keine|geen|not)\b ?-?(n ?-?max|max ?-?rpm|rpm ?-?max)\b|"
    r"\b(n ?-?max|max ?-?rpm|rpm ?-?max) ?[=:-]? ?(serie|series|original|orig|ori|stock|unchanged|ongewijzigd|origineel|standard|std)\b")
# Explicitly retained emission equipment must never be mislabeled as OFF.
_EMISSION_COMPONENT = r"(?:egr|agr|dpf|fap|opf|gpf|adblue|scr|cat|kat|catalyst|katalysator|lambda|lamda)"
_EMISSION_UNCHANGED = re.compile(
    rf"\b(?:no|without|ohne|zonder|geen|not)\s+{_EMISSION_COMPONENT}\s*[- ]?off\b|"
    rf"\b{_EMISSION_COMPONENT}\s*[-=:]?\s*(?:on|aan|aktiv|active|enabled|stock|original|origineel|unchanged|ongewijzigd)\b")
# Pops named but absent: 'stage 2 ohne pops', 'zonder pops', and pops versions that do not pop ('pop and bang - no
# pops', 'does not pop', 'still no pops according to customer'): 40 library tunes, 3 Dec 2026. Said alone, the pops
# are left out; said next to pops, the version is not learned.
_NO_POPS = re.compile(r"\b(no|without|w/o|ohne|zonder|sans|kein|keine|geen|not)\b ?-?(pops?|pop ?(and|&|n|en|und) ?"
                      r"bangs?|p ?& ?b|pnb|crackles?|burbles?)\b|\bdo(es)? ?n.?t pop")
# A speed in the name of a Vmax tune is a limit set to that speed ('vmax 30km/h special request', 'vmax limited to
# specific speed (130 km-h)', 'Vmax verringert auf 120KM/H'): 83 library tunes below 200 km/h, 3 Dec 2026. Such a
# tune is no Vmax off and is not learned. '0-100 km/h' is an acceleration time.
_SPEED = re.compile(r"(?<![\d.])(?<!0-)(?<!0 - )(\d{2,3}) ?(km ?/ ?h|km ?- ?h|kmh|kph|km h\b|km\b|mph)")
VMAX_SET_BELOW = 200
_ORIGINAL = {"original", "orginal", "ori", "org", "stock", "serie", "standard", "origineel"}


def suspect_original(name: str) -> bool:
    """An ignored or unrecognised version can still clearly describe a modification."""
    label = re.sub(r"\s+", " ", name.replace("_", " ").strip().lower())
    return bool(_STAGE.search(label) or _BAD.search(label)
                or re.search(r"\b(?:mod|modded|modified|tuned?|tuning|remap|limiter|bewerkt|getuned|aangepast|patched)\b",
                             label)
                or any(pattern.search(label) for _, pattern in _HIDDEN_OF)
                or any(pattern.search(label) for _, _, pattern in COMPONENTS))


def classify_profile(name: str) -> str:
    """Canonical tuning profile of a WinOLS version name.

    Returns ``original``, a profile key such as ``stage1``, ``egr_off`` or
    ``stage1+egr_off+pop_bang`` (stage first, then components in a fixed
    order), or ``other`` when nothing recognisable is named.
    """

    # '_' is a regex word character, so 'dpf_off' or 'catalyst_off' would slip past \b patterns.
    if name.startswith("afgeleid:"):  # a separate tuning derived from a combination (see .derive)
        return name[len("afgeleid:"):].split(":", 1)[0].strip() or "other"
    normalized = re.sub(r"\s+", " ", name.replace("_", " ").strip().lower())
    if normalized in _ORIGINAL:
        return "original"
    if _BAD.search(normalized) or _NMAX_UNCHANGED.search(normalized) or _EMISSION_UNCHANGED.search(normalized):
        return "other"
    core = re.sub(r"\b\d{2,4} ?(ps|hp|pk|cv|kw|nm|bhp)\b", " ", normalized)
    # Common joined EGR+DPF spellings describe two separate components.
    core = re.sub(r"\b(egr|agr)(dpf|fap)\b", r"\1 \2", core)
    parts = []
    stage = _STAGE.search(core)
    if stage:
        parts.append(f"stage{stage.group(2)}")
        core = core[:stage.start()] + " " + core[stage.end():]
    core = _NO_VMAX.sub(" ", core)
    no_pops = bool(_NO_POPS.search(core))
    core = _NO_POPS.sub(" ", core)
    for key, _label, pattern in COMPONENTS:
        if pattern.search(core):
            parts.append(key)
    if any(key not in parts and pattern.search(normalized) for key, pattern in _HIDDEN_OF):
        return "other"
    # the gearbox tune counts only named on its own: 'Stage 1 met TCU tuning' on an engine ECU stays a Stage 1
    # (4 Dec 2026: 110 engine examples would have left their stage)
    if "gearbox" in parts and len(parts) > 1:
        parts.remove("gearbox")
    if no_pops and "pop_bang" in parts:
        return "other"
    if "vmax" in parts and any(int(number) * (1.609 if unit == "mph" else 1) < VMAX_SET_BELOW
                               for number, unit in _SPEED.findall(core)):
        return "other"
    return "+".join(parts) if parts else "other"


# Pop & bang strength as tuners name it. Only 'hard' is offered as its own
# choice: 143 of 10,849 pop & bang examples (without cat/EGR/DPF off) say so.
_POP_HARD = re.compile(r"\b(hard(?!\s*-?\s*cut)|harder|loud|louder|aggressive|agressive|extreme|brutal|heavy|violent)\b")
_POP_SOFT = re.compile(r"\b(soft|mild|light|gentle|subtle|daily|street|normal|quiet)\b")
STRENGTH_LABELS = {"hard": "hard", "burble": "burble"}
# Burble (pops with the ignition no later than -15°) as tuners name it: 'burble', or pops of 15 degrees.
_POP_BURBLE = re.compile(r"burble|(?<![\d.])-?\s?15\s?(?:deg|degree|degrees|grad|graden|°)")
_POP_WORD = re.compile(r"pop|bang|burble|crackle|\bp ?& ?b\b|\bpnb\b")
_POP_NEAR = 22


# power words in a pops version name: the version then holds more than pops (3 Dec 2026: 'mod2_27psi dyno_v2
# less burble_25psi v3' was a whole boost tune)
_POWER_WORD = re.compile(r"\d ?(psi|bar|hp|bhp|pk|ps|cv|kw|nm)\b|dyno|boost|\bmod ?\d|turbo|\bst ?\d\b|e85|ethanol")


def pops_only_name(name: str) -> bool:
    """The version name names the pops and nothing else that changes the engine."""

    normalized = re.sub(r"\s+", " ", (name or "").replace("_", " ").strip().lower())
    return classify_profile(name or "") == "pop_bang" and not _POWER_WORD.search(normalized)


def pop_strength(name: str) -> str | None:
    """'burble', 'hard', 'zacht' or None (not said, or both said) from a version name."""

    text = (name or "").replace("_", " ").lower()
    # only words near the pops themselves: in 'stage 2 hard + pops' hard is the stage
    near = " ".join(text[max(0, m.start() - _POP_NEAR):m.end() + _POP_NEAR] for m in _POP_WORD.finditer(text))
    if _POP_BURBLE.search(near):
        return "burble"
    hard, soft = bool(_POP_HARD.search(near)), bool(_POP_SOFT.search(near))
    return "hard" if hard and not soft else "zacht" if soft and not hard else None


def split_strength(profile: str) -> tuple[str, str | None]:
    """``pop_bang#hard`` -> (``pop_bang``, ``hard``)."""

    base, _sep, strength = profile.partition("#")
    return base, strength or None


def profile_label(profile: str) -> str:
    profile, strength = split_strength(profile)
    if strength == "plus":
        return f"{profile_label(profile)}+"
    if strength:
        return f"{profile_label(profile)} ({STRENGTH_LABELS.get(strength, strength)})"
    if profile in ("original", "other"):
        return {"original": "Origineel", "other": "Overig"}[profile]
    labels = []
    for part in profile.split("+"):
        if part.startswith("stage"):
            labels.append(f"Stage {part[5:]}")
        else:
            labels.append(COMPONENT_LABELS.get(part, part))
    return " + ".join(labels)


def profile_sort_key(profile: str) -> tuple:
    parts = profile.split("+")
    stage = parts[0][5:] if parts[0].startswith("stage") else "9"
    return (len(parts), stage, profile)


def checksum_state(note: str) -> str:
    note = note.upper()
    if note.startswith("NOCS"):
        return "NOT_CORRECTED_IN_REFERENCE"
    if note.startswith("CS+"):
        return "CORRECTED_BY_WINOLS_MODULE"
    if note.startswith("CS-"):
        return "CHECKSUM_INVALID_IN_REFERENCE"
    return "UNKNOWN"


@dataclass
class ProjectVersions:
    project_path: str
    project_sha256: str
    project_size: int
    metadata: dict[str, str]
    tag: RevisionTag | None
    slots: list[dict[str, Any]]
    issues: list[str] = field(default_factory=list)
    maps: list[dict[str, Any]] = field(default_factory=list)


def _sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def inspect_project(path: Path, reader: Any, project_sha256: str | None = None) -> ProjectVersions:
    """Combine revision tag, parser slots and parser maps for one project."""

    snapshot = reader.inspect(path)
    tag = read_revision_tag(path)
    issues: list[str] = []
    if tag is None:
        issues.append("Geen RevisionTag met versienamen gevonden.")
    slots = [
        {
            "slot_index": slot.slot_index,
            "blob_offset": slot.blob_offset,
            "blob_size": slot.blob_size,
            "sha256": slot.raw_sha256,
            "status": slot.binary_status,
        }
        for slot in snapshot.version_slots
    ]
    if not slots and tag is not None:
        slots = _area_slots(path, getattr(snapshot, "image_areas", []), tag.declared_count + 1)
    if tag is not None and slots and len(slots) != tag.declared_count + 1:
        issues.append(
            f"Aantal binaire slots ({len(slots)}) past niet bij RevisionTag "
            f"({tag.declared_count + 1} versies)."
        )
    if tag is not None and slots and len(tag.versions) != len(slots):
        issues.append(
            f"RevisionTag noemt {len(tag.versions)} versies, parser vond {len(slots)} slots."
        )
    maps = [
        {
            "description": item.description,
            "data_type": item.data_type,
            "columns": item.columns,
            "rows": item.rows,
            "data_offset": item.data_offset,
            "unit": item.unit,
            "factor": item.factor,
            "conversion_offset": item.conversion_offset,
            "axes": [
                {
                    "role": axis.role, "points": axis.points, "address": axis.address,
                    "data_type": axis.data_type, "unit": axis.unit, "factor": axis.factor,
                }
                for axis in item.axes
            ],
        }
        for item in snapshot.maps
    ]
    return ProjectVersions(
        project_path=str(path),
        project_sha256=project_sha256 or _sha256_file(path),
        project_size=path.stat().st_size,
        metadata={k: v for k, v in snapshot.metadata.items() if v},
        tag=tag,
        slots=slots,
        issues=issues,
        maps=maps,
    )


# The version image starts four bytes after py-ols' ``blob_offset`` and is
# ``blob_size`` bytes long. Verified against 14 independent WinOLS exports in
# four projects (SHA-256 identical); the parser's own "marker + payload"
# reading is offset by these four bytes.
IMAGE_SHIFT = 4


def _area_slots(path: Path, areas: list[int], count: int) -> list[dict[str, Any]]:
    """Slots of a newer project: ``count`` equal images after the area marker up to the end
    of the file (the marker takes the place of py-ols' four bytes before an image)."""

    from .ols_native import MIN_BLOB

    size = path.stat().st_size
    for marker in areas:
        total = size - marker - IMAGE_SHIFT
        if count < 1 or total <= 0 or total % count:
            continue
        blob = total // count
        if blob < MIN_BLOB:
            continue
        return [{"slot_index": i, "blob_offset": marker + i * blob, "blob_size": blob, "sha256": "",
                 "status": "present"} for i in range(count)]
    return []


def read_slot(path: Path, slot: dict[str, Any]) -> bytes:
    start = slot["blob_offset"] + IMAGE_SHIFT
    with path.open("rb") as handle:
        handle.seek(start)
        data = handle.read(slot["blob_size"])
    if len(data) != slot["blob_size"]:
        raise OSError(f"Slot {slot['slot_index']} kon niet volledig gelezen worden.")
    return data
