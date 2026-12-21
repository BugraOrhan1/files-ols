"""Generate a tuned image from a new original and a frozen package.

The generator never invents bytes: every write comes from a learned region
rule. Anything it cannot justify for this specific input becomes a rejection
with a concrete reason.
"""

from __future__ import annotations

from collections import Counter

import copy
import dataclasses
import json
import hashlib
import re
import struct
from dataclasses import dataclass, field
from typing import Any

from .identity import _useful, classify_input, library_key, remembered, token_in
from .compose import PREVAILS, groupings, offered, parts_of, settle
from .exact import known_versions
from .ols_versions import pop_strength, profile_label, split_strength
from .fast_search import touched_variants
from .package import contract_for, is_named_label


class GenerationRejected(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass
class GenerationResult:
    output: bytes
    family_key: str
    variant_key: str
    profile: str
    package_id: str
    input_sha256: str
    output_sha256: str
    changes: list[dict[str, Any]]
    allowed_ranges: list[tuple[int, int]]
    identity: dict[str, Any]
    evidence_level: str
    integrity: dict[str, Any]
    notes: list[str] = field(default_factory=list)


def _context_matches(data: bytes, start: int, hex_ctx: str, mask: str) -> bool:
    expected = bytes.fromhex(hex_ctx)
    actual = data[start:start + len(expected)]
    if len(actual) != len(expected):
        return False
    return all(m == "0" or a == e for a, e, m in zip(actual, expected, mask))


def _pack(value: int, endian: str) -> bytes:
    return struct.pack("<H" if endian == "little" else ">H", value)


def _unpack(data: bytes, endian: str) -> int:
    return struct.unpack("<H" if endian == "little" else ">H", data)[0]


def _select_variant(package, data: bytes) -> tuple[dict, dict, dict]:
    """Pick the software variant by size and identity tokens found in the bytes.

    Every candidate tuning asks this again for the same file: it is worked out
    once per file and library version."""

    family, variant, result = remembered(
        data, ("select_variant", *library_key(package)), lambda: _select_variant_now(package, data))
    return family, variant, copy.deepcopy(result)


def _select_variant_now(package, data: bytes) -> tuple[dict, dict, dict]:
    cache: dict[str, bool] = {}

    def has(token: str) -> bool:
        if token not in cache:
            cache[token] = token_in(token, data)
        return cache[token]

    def check(identity: dict[str, list[str]]) -> dict[str, dict[str, list[str]]]:
        result = {}
        for name, tokens in identity.items():
            tokens = [t for t in tokens if _useful(t)]  # drop junk such as '!!!!!!' from older libraries
            if tokens:
                result[name] = {"found": [t for t in tokens if has(t)], "missing": [t for t in tokens if not has(t)]}
        return result

    full = []
    recognized: dict[str, tuple[tuple[int, int], dict]] = {}
    partial = []
    for family, variant in touched_variants(package, data):  # no token in the file: nothing to recognise
        ecu_tokens = [t for t in family["family_identity"].get("ecu_type", []) if _useful(t)]
        ecu_found = bool(ecu_tokens) and all(has(t) for t in ecu_tokens)
        result = check(variant["identity"])
        missing = [t for v in result.values() for t in v["missing"]]
        found = sum(len(v["found"]) for v in result.values())
        if ecu_found or found:
            key = family["family_key"]
            score = (int(ecu_found), found)
            if key not in recognized or score > recognized[key][0]:
                recognized[key] = (score, family)
        if variant["size"] != len(data):
            continue
        if not result:
            continue  # no usable identification: only reachable through similarity transfer
        if not missing:
            full.append((-found, variant["variant_id"], family, variant, result))
        elif ecu_found or found:
            partial.append((variant["variant_id"], family, variant, result))
    if full:
        full.sort(key=lambda item: (item[0], item[1]))
        _, _, family, variant, result = full[0]
        return family, variant, result
    if not recognized:
        from .other_unit import kind_of

        kind = kind_of(data)
        if kind:  # another control unit of the car, or an empty read: no projects of 'this ECU' will help
            raise GenerationRejected(
                "ecu_not_recognized",
                f"Dit bestand is geen motor-ECU maar {kind}. Daar maakt de app geen tuning voor.")
        known = len({f["ecu_type"] or f["family_key"] for f in package["families"]})
        raise GenerationRejected(
            "ecu_not_recognized",
            f"De ECU van dit bestand is niet herkend ({known} ECU-typen in de bibliotheek). "
            "Voeg WinOLS-projecten van deze ECU met getunede versies toe "
            "en werk de bibliotheek bij.",
        )
    if not partial:
        # Name the best-matching family (ECU type found, most identity tokens), not the alphabetically first.
        top_score = max(score for score, _f in recognized.values())
        best = sorted((f for score, f in recognized.values() if score == top_score), key=lambda f: f["family_key"])
        family = best[0]
        sizes = ", ".join(sorted({str(v["size"]) for f in best for v in f["variants"]}))
        raise GenerationRejected(
            "unknown_segment_layout",
            f"De ECU-familie {family['ecu_type'] or family['family_key']} is herkend, maar de "
            f"bestandsgrootte ({len(data)} bytes) past bij geen bewezen leesvorm/segmentindeling "
            f"({sizes} bytes). Mogelijk is dit een andere uitleesvorm (bijv. alleen kalibratie of "
            "volledige flash) die nog niet gevalideerd is.",
        )
    partial.sort(key=lambda item: (
        -sum(len(v["found"]) for v in item[3].values()), item[0]))
    _, family, variant, result = partial[0]
    hw_missing, sw_missing = missing_numbers(result)
    if hw_missing and not sw_missing:
        raise GenerationRejected(
            "other_hardware",
            "De ECU-familie is herkend, maar het hardwarenummer wijkt af "
            f"(niet gevonden: {', '.join(hw_missing)}). Voor deze hardware is het profiel niet bewezen.",
        )
    raise GenerationRejected(
        "software_variant_not_validated",
        "De ECU-familie en bestandsindeling zijn herkend, maar deze softwarevariant staat niet "
        f"in het pakket (niet gevonden: {', '.join(sw_missing or hw_missing)}). De kaartindeling "
        "voor deze variant is nog niet gevalideerd; werk de bibliotheek bij met projecten van "
        "deze software.",
    )


# Bosch software numbers that tuners typed into a project's hardware field (578 library software versions,
# 3 Dec 2026, e.g. hw_number=10SW039229): when such a number is not in the file, the software differs.
_SOFTWARE_NUMBER = re.compile(r"(?i)10SW\d{6}|103[79]\d{6}")


def missing_numbers(result: dict[str, dict[str, list[str]]]) -> tuple[list[str], list[str]]:
    """(hardware, software) numbers of a partly matching software variant that are not in the file."""

    hw = [t for f in ("hw_number", "hw_code") for t in result.get(f, {}).get("missing", [])]
    sw = [t for f in ("sw_number", "sw_version") for t in result.get(f, {}).get("missing", [])]
    return ([t for t in hw if not _SOFTWARE_NUMBER.fullmatch(t)],
            sw + [t for t in hw if _SOFTWARE_NUMBER.fullmatch(t)])


def _integrity_like(zone: dict[str, Any]) -> bool:
    """A checksum/signature field (random bytes ending at a block boundary,
    e.g. the last 32 bytes of a file): it differs per software and per file,
    so matching another project's value proves no modification."""

    original, tuned = bytes.fromhex(zone["original"]), bytes.fromhex(zone["tuned"])
    size = len(tuned)
    if not size or -zone["end"] % 0x100 > 4:
        return False
    if sum(a != b for a, b in zip(original, tuned)) < 0.8 * size:
        return False
    return min(len(set(original)), len(set(tuned))) >= 0.5 * min(size, 256)


def tune_evidence(hits: int, stock: int, total: int) -> bool:
    """Do ``hits`` pieces at a tune's values prove that tune is in the file?

    A tuned file holds most pieces of its tune. A few pieces among many at their
    stock value are another software's stock values that equal a tuned value."""

    return hits > 0 and (hits >= 0.5 * total or (hits >= 3 and hits >= 0.25 * (hits + stock)))


_FACTORY_VALUES: dict[tuple[bytes, str, int], bool] = {}  # asked again for every choice of the same file


def _factory_values(package, data: bytes, zones: list[dict[str, Any]], label: str) -> bool:
    """The pieces of tune ``label`` this file holds are the factory values of its software: most of the nearest
    library originals hold them too (a Golf 7 R factory read, 8 Dec 2026: one part number, many software
    versions, and a 'Stage 1, Pop Sport' of another version holds this version's factory values)."""

    from .transfer import stock_at_places

    places = {(zone["start"], zone["end"]): bytes.fromhex(zone["original"]) for zone in zones
              if zone["label"] == label and data[zone["start"]:zone["end"]].hex() == zone["tuned"]}
    key = (hashlib.sha256(data).digest(), label, len(places))
    known = _FACTORY_VALUES.get(key)
    if known is None:
        if len(_FACTORY_VALUES) > 512:
            _FACTORY_VALUES.clear()
        known = _FACTORY_VALUES[key] = stock_at_places(
            package, data, [(start, end, other) for (start, end), other in sorted(places.items())])[0]
    return known


def _check_zones(blob: dict[str, Any], data: bytes, profile_name: str, variant_key: str | None = None,
                 package=None) -> None:
    if variant_key == "ecu_only":
        # grouped on ECU type only: different software side by side, whose
        # stock bytes can equal another one's tuned bytes (seen: a BMW M40i
        # MG1CS201 refused for a 'Stage 3 G-Power' end-of-file signature)
        return
    usable = [zone for zone in blob.get("modification_zones", [])
              if zone.get("profile") != profile_name
              and len(zone["tuned"]) >= 16  # >= 8 bytes: shorter zones match by coincidence
              and len(set(bytes.fromhex(zone["tuned"]))) >= 3
              and zone["tuned"] != zone["original"]
              and not _integrity_like(zone)]
    total, found, stock = Counter(z["label"] for z in usable), Counter(), Counter()
    for zone in usable:
        current = data[zone["start"]:zone["end"]].hex()
        if current == zone["tuned"]:
            found[zone["label"]] += 1
        elif current == zone["original"]:
            stock[zone["label"]] += 1
    # a tuned file holds most pieces of its tune; a few pieces among many stock ones are
    # another software's stock values (seen: an Ibiza 'VR' read, stock in 71 of 165 Stage 1
    # pieces, refused for the 4 others)
    zone_hits = sorted(label for label, n in found.items() if tune_evidence(n, stock[label], total[label]))
    if zone_hits and package is not None:
        zone_hits = [label for label in zone_hits if not _factory_values(package, data, usable, label)]
    if zone_hits:
        raise GenerationRejected(
            "other_modification_present",
            "Het bestand bevat al een andere bewerking (" + ", ".join(zone_hits[:5])
            + "). Open het ongewijzigde origineel.",
        )


def _edits_match(data: bytes, edits: list, column: int) -> bool:
    for edit in edits:
        start, expected = edit[0], edit[column]
        if data[start:start + len(expected) // 2].hex() != expected:
            return False
    return True


def _known_pair(known: list[dict[str, Any]], data: bytes, input_sha: str,
                profile_name: str = "stage1") -> dict[str, Any] | None:
    """Return the training pair whose original matches this input in every
    byte that pair's Stage 1 changes (identical original -> identical tune)."""

    for pair in known:
        if pair["edits"] and _edits_match(data, pair["edits"], 2) and not _edits_match(data, pair["edits"], 1):
            raise GenerationRejected(
                "already_tuned",
                f"Dit bestand is al bewerkt: het bevat precies de {profile_label(profile_name)}-wijzigingen "
                f"van project {pair.get('project_name') or pair['pair_id']}. Open het originele bestand.",
            )
    matches = [p for p in known if p["edits"] and _edits_match(data, p["edits"], 1)]
    if not matches:
        return None
    exact = [p for p in matches if p.get("original_sha256") == input_sha]
    pool = exact or matches
    counts: dict[str, int] = {}
    for p in pool:
        counts[p["tuned_sha256"]] = counts.get(p["tuned_sha256"], 0) + 1
    pool.sort(key=lambda p: (-counts[p["tuned_sha256"]], -len(p["edits"]), p["pair_id"]))
    choice = dict(pool[0])
    choice["alternatives"] = len({p["tuned_sha256"] for p in pool}) - 1
    return choice


def _region_looks_tuned(region: dict[str, Any], data: bytes) -> bool:
    """Value-level check for inputs that are not byte-identical to training.

    A cell votes "tuned" when its value lies inside the learned tuned range
    but outside the learned original range (both ranges must be disjoint).
    """

    if region["kind"] != "calibration":
        return False
    votes = decisive = 0
    for index, rule in enumerate(region["cells"]):
        if rule is None:
            continue
        if rule["tuned_min"] <= rule["orig_max"] and rule["orig_min"] <= rule["tuned_max"]:
            continue  # overlapping ranges are not decisive
        decisive += 1
        value = _unpack(data[region["start"] + index * 2:region["start"] + index * 2 + 2], region["endian"])
        in_tuned = rule["tuned_min"] <= value <= rule["tuned_max"]
        in_orig = rule["orig_min"] <= value <= rule["orig_max"]
        if in_tuned and not in_orig:
            votes += 1
    return decisive >= 3 and votes / decisive > 0.5


def _layout_confirmed(region: dict[str, Any], data: bytes) -> bool:
    start, end = region["start"], region["end"]
    return (_context_matches(data, max(0, start - len(region["context_before"]) // 2),
                             region["context_before"], region["context_before_mask"])
            and _context_matches(data, end, region["context_after"], region["context_after_mask"]))


def _check_mixed_input(blob: dict[str, Any], profile: dict[str, Any], data: bytes, profile_name: str,
                       variant_key: str | None = None, package=None) -> None:
    label = profile_label(profile_name)
    tuned_hits = 0     # regions holding exactly a known tuned value: kept as they are when tuning
    value_hits = 0     # regions whose values only look raised: tuning them again would raise twice
    original_hits = 0
    for region in profile["regions"]:
        current = data[region["start"]:region["end"]].hex()
        tuned_values = {t for o, t in region["exact"]}
        orig_values = {o for o, t in region["exact"]}
        if current in tuned_values and current not in orig_values:
            raw = bytes.fromhex(current)
            # repeated fill patterns (e.g. 0080 0080 ...) occur everywhere and prove nothing
            if len(set(raw)) >= 4 and (_layout_confirmed(region, data) or len(raw) >= 16):
                tuned_hits += 1
        elif current in orig_values:
            original_hits += 1
        elif _layout_confirmed(region, data) and _region_looks_tuned(region, data):
            # value-level judgement only where the map is at its proven place
            value_hits += 1
    total = len(profile["regions"]) or 1
    if not tune_evidence(tuned_hits + value_hits, original_hits, total):
        # one exact tuned value among many stock maps is another software's stock value
        # (seen: an Ibiza 'VR' read, 39 of 40 Stage 1 maps stock); it is kept, not raised again
        tuned_hits = 0
    tuned_hits += value_hits
    if tuned_hits and tuned_hits / total >= 0.5:
        raise GenerationRejected(
            "already_tuned",
            f"Dit bestand is al bewerkt: {tuned_hits} van {total} geleerde gebieden van {label} "
            "bevatten al de gewijzigde waarden. Open het originele bestand.",
        )
    _check_zones(blob, data, profile_name, variant_key, package)
    if tuned_hits:
        raise GenerationRejected(
            "partially_tuned",
            f"{tuned_hits} van {total} gebieden van {label} zijn al gewijzigd en de rest niet. "
            "Gemengde of half bewerkte invoer wordt niet verwerkt.",
        )


def _apply_region(region: dict[str, Any], data: bytes, settings: dict[str, Any]) -> tuple[bytes, str, list[str]]:
    start, end = region["start"], region["end"]
    current = data[start:end]
    for orig_hex, tuned_hex in region["exact"]:
        if current.hex() == orig_hex:
            return bytes.fromhex(tuned_hex), "exact", []
    if any(current.hex() == tuned_hex for _orig, tuned_hex in region["exact"]):
        return current, "exact", []  # already the tuned value: kept, never raised a second time
    if region["kind"] != "calibration":
        raise GenerationRejected(
            "patch_region_mismatch",
            f"Gebied 0x{start:X}-0x{end:X} is geen herkenbare kalibratietabel en de "
            "bytes in dit bestand wijken af van alle trainingsoriginelen. Een wijziging "
            "die niet als kaart verklaard is, wordt niet op afwijkende inhoud toegepast.",
            {"start": start, "end": end},
        )
    tolerance = settings["applicability_tolerance"]
    margin = settings["limit_margin"]
    out = bytearray(current)
    issues: list[str] = []
    methods = set()
    for index, rule in enumerate(region["cells"]):
        if rule is None:
            continue
        offset = index * 2
        value = _unpack(current[offset:offset + 2], region["endian"])
        lo = rule["orig_min"] * (1 - tolerance)
        hi = rule["orig_max"] * (1 + tolerance)
        if not (lo <= value <= hi or value == rule["orig_min"]):
            issues.append(f"cel {index}: {value} buiten geleerd bereik {rule['orig_min']}..{rule['orig_max']}")
            continue
        if rule["method"] == "ratio" and rule["ratio"] is not None:
            new = round(value * rule["ratio"])
        else:
            new = round(value + rule["delta"])
        t_lo = rule["tuned_min"] * (1 - margin)
        t_hi = rule["tuned_max"] * (1 + margin)
        new = int(min(max(new, t_lo), t_hi, 0xFFFF))
        new = max(new, 0)
        out[offset:offset + 2] = _pack(new, region["endian"])
        methods.add(rule["method"])
    if issues:
        raise GenerationRejected(
            "cell_out_of_range",
            f"Kaart 0x{start:X}-0x{end:X}: de waarden in dit bestand vallen buiten het "
            f"geleerde toepassingsbereik ({len(issues)} cellen, bijv. {issues[0]}).",
            {"start": start, "end": end, "issues": issues[:20]},
        )
    return bytes(out), "+".join(sorted(methods)) or "exact", []


UNKNOWN_GEARBOX = ("Dit is een versnellingsbak ({type}) waarvan nog geen voorbeeld in de bibliotheek staat. Er is "
                   "geen tuning voor te maken: het dichtstbijzijnde bestand in de bibliotheek is van een motor. Voeg "
                   "eerst een origineel met getunede versie van deze bak toe.")


def available_profiles(data: bytes, package, hint: str = "", min_similarity: float | None = None,
                       family_floor: dict[str, float] | None = None) -> tuple[dict | None, dict | None, list[str]]:
    """Profiles for this file: those of its exact software variant plus those
    of similar originals in the library (best first)."""

    from .ols_versions import profile_sort_key
    from .transfer import DEFAULT_MIN_SIMILARITY, transfer_profiles

    classification = classify_input(data)
    if classification.kind != "raw_image":
        raise GenerationRejected(f"input_{classification.kind}", classification.message)
    family = variant = None
    profiles: list[str] = []
    error = None
    try:
        family, variant, _identity = _select_variant(package, data)
        profiles = list(variant["profiles"])
    except GenerationRejected as exc:
        error = exc
    same = known_versions(data, package)
    profiles = list(dict.fromkeys([v["profile"] for v in same] + profiles))
    similar, donors = transfer_profiles(package, data, hint, min_similarity or DEFAULT_MIN_SIMILARITY, family_floor)
    for profile in similar:
        if profile not in profiles:
            profiles.append(profile)
    if not profiles:
        if error is not None:
            raise GenerationRejected(error.code, error.message + " Er is ook geen vergelijkbaar origineel "
                                     "(voldoende gelijk, ook niet bij andere bestandsgrootte) in de bibliotheek.")
        raise GenerationRejected("profile_not_available", "Geen tunings beschikbaar voor dit bestand.")
    if family is None and donors:
        family = next((f for f in package["families"] for v in f["variants"]
                       if v["variant_id"] == donors[0]["variant_id"]), None)
    profiles.extend(offered(profiles))
    profiles.extend(_strength_choices(package, profiles, same, donors))
    if family is not None:
        from .choices import is_gearbox
        from .naming import marked_zf

        zf = marked_zf(data)
        if zf and not is_gearbox(family["family_key"]) and is_named_label(family["family_key"].rpartition("|")[0]):
            # the file says it is a ZF gearbox, the nearest library file is an engine: nothing of it may be used
            raise GenerationRejected("input_unknown_gearbox", UNKNOWN_GEARBOX.format(type=zf[4:]))
        named = _named_family(data, package, family)
        if is_gearbox(named["family_key"]):
            from .stage_plus import PROFILE, is_dq381

            family = named
            if not is_dq381(named["family_key"]):  # the user, 17 Dec 2026: not for the DQ381
                profiles.append(PROFILE)
    return family, variant, sorted(profiles, key=profile_sort_key)


def _strength_choices(package, profiles: list[str], same: list[dict], donors: list[dict]) -> list[str]:
    """'Pop & Bang (hard)' next to 'Pop & Bang' when this original, or one of
    its similar originals, has a version a tuner named hard."""

    from .transfer import strength_originals

    out = []
    for profile in profiles:
        if "pop_bang" not in profile.split("+") or "#" in profile:
            continue
        if any(v["profile"] == profile and pop_strength(v["name"]) == "hard" for v in same):
            out.append(f"{profile}#hard")
            continue
        allowed = strength_originals(package, profile, "hard")
        if allowed and any(d["original_sha256"] in allowed for d in donors):
            out.append(f"{profile}#hard")
    return out


def _integrity(family: dict[str, Any], contracts: dict | None) -> dict[str, Any]:
    return _contract_state(family["family_key"], family["integrity"]["reference_checksum_states"], contracts)


def _contract_state(key: str, states, contracts: dict | None) -> dict[str, Any]:
    contract = contract_for(contracts, key)
    ready = contract.get("contract") == "FLASH_TOOL_CORRECTS_ON_WRITE"
    return {
        "reference_checksum_states": states,
        "contract": contract.get("contract", "UNKNOWN"),
        "contract_evidence": contract.get("evidence", ""),
        "ready_for_use": ready,
        "remaining_step": (
            "Checksumcorrectie bij het schrijven door het flashprogramma (AutoTuner), "
            "zoals door de gebruiker vastgelegd."
            if ready else "Integriteitsmethode onbekend: export geblokkeerd."
        ),
    }


def refresh_integrity(result: GenerationResult, contracts: dict | None) -> GenerationResult:
    """Re-evaluate approval without reselecting a version or changing the preview bytes."""
    from dataclasses import replace

    states = result.integrity.get("reference_checksum_states", [])
    updated = _contract_state(result.family_key, states, contracts)
    for key in result.integrity.get("required_families", []):
        state = _contract_state(key, states, contracts)
        if not state["ready_for_use"]:
            updated = state
            break
    return replace(result, integrity={**result.integrity, **updated})


def _named_family(data: bytes, package, family: dict[str, Any]) -> dict[str, Any]:
    """The ECU family to apply the checksum rule of.

    A project without an ECU type says nothing about the ECU. The file does:
    when all numbers of a named software variant occur in it (the same proof
    as for exact recognition), that variant's family is used. A gearbox file
    that names its own type comes first: the RS4 ALx52 of 15 Dec 2026 was taken
    for an engine because its examples carry no type."""

    from .choices import is_gearbox
    from .naming import is_type_name, marked_gearbox, marked_zf

    label = family["family_key"].rpartition("|")[0]
    if not is_gearbox(family["family_key"]) and not is_type_name(label):  # an engine type stands: see marked_gearbox
        marked = marked_gearbox(data) or marked_zf(data)
        if marked:
            return dict(family, family_key=f"{marked}|{len(data)}", ecu_type=marked)
    if is_named_label(family["family_key"].rpartition("|")[0]):
        return family
    named = {f["family_key"]: f for f in _matching_families(package, data)
             if is_named_label(f["family_key"].rpartition("|")[0])}
    return next(iter(named.values())) if len(named) == 1 else family  # contradicting names prove nothing


def _matching_families(package, data: bytes) -> list[dict[str, Any]]:
    """Families with a software variant of this size whose numbers all occur
    in the file (at least two of them)."""

    cache: dict[str, bool] = {}
    out = []
    for family, variant in touched_variants(package, data):
        if variant["size"] != len(data):
            continue
        tokens = {t for values in variant["identity"].values() for t in values if _useful(t)}
        if len(tokens) < 2:
            continue
        for token in tokens:
            if token not in cache:
                cache[token] = token_in(token, data)
        if all(cache[t] for t in tokens):
            out.append(family)
    return out


def _generate_known(data: bytes, profile_name: str, package, contracts: dict | None,
                    pair_id: str | None = None) -> GenerationResult | None:
    """The tune of this exact original; ``pair_id`` picks one of its versions."""

    versions = [v for v in known_versions(data, package) if v["profile"] == profile_name]
    if pair_id is not None:
        versions = [v for v in versions if v["pair_id"] == pair_id]
    if not versions:
        return None
    chosen = versions[0]
    family, variant = _family_of(package, chosen["variant_id"])
    family = _named_family(data, package, family)
    blob = package.load_variant(chosen["variant_id"])
    _check_zones(blob, data, profile_name, variant["variant_key"], package)
    output = bytearray(data)
    changes = []
    for edit in chosen["pair"]["edits"]:
        start, orig_hex, tuned_hex = edit[0], edit[1], edit[2]
        new = bytes.fromhex(tuned_hex)
        output[start:start + len(new)] = new
        changes.append({
            "start": start, "end": start + len(new), "kind": "known_pair", "method": "bekend paar",
            "changed_bytes": sum(1 for a, b in zip(new, bytes.fromhex(orig_hex)) if a != b),
            "changed_cells": None, "map": None, "label": f"Wijziging 0x{start:X}"})
    notes = [f"Exact hetzelfde origineel als in project {chosen['project']}; de versie '{chosen['name']}' daarvan "
             "wordt gebruikt."]
    if len(versions) > 1:
        notes.append(f"Er bestaan {len(versions) - 1} andere varianten van {profile_label(profile_name)} voor dit "
                     "origineel: " + "; ".join(
            f"'{v['name']}' ({v['project']})" for v in versions[1:6]) + ".")
    input_sha = hashlib.sha256(data).hexdigest()
    return GenerationResult(
        output=bytes(output), family_key=family["family_key"], variant_key=variant["variant_key"],
        profile=profile_name, package_id=package["package_id"], input_sha256=input_sha,
        output_sha256=hashlib.sha256(bytes(output)).hexdigest(), changes=changes,
        allowed_ranges=[(c["start"], c["end"]) for c in changes],
        identity={"family": family["ecu_type"], "variant": variant["variant_key"],
                  "known_pair": chosen["pair_id"], "original_sha256_equal": True,
                  "version_name": chosen["name"]},
        evidence_level="KNOWN_PAIR", integrity=_integrity(family, contracts), notes=notes)


def _generate_exact(data: bytes, profile_name: str, package, contracts: dict | None = None) -> GenerationResult:
    family, variant, identity = _select_variant(package, data)
    family = _named_family(data, package, family)
    blob = package.load_variant(variant["variant_id"])
    profile = blob["profiles"].get(profile_name)
    known = blob["known_pairs"].get(profile_name, [])
    if profile is None and not known:
        available = ", ".join(profile_label(p) for p in blob["profiles"]) or "geen"
        raise GenerationRejected(
            "profile_not_available",
            f"Profiel {profile_label(profile_name)} is voor deze softwarevariant "
            f"niet getraind (beschikbaar: {available}).",
        )
    input_sha = hashlib.sha256(data).hexdigest()
    pair = _known_pair(known, data, input_sha, profile_name)  # raises already_tuned first
    from .maps import NO_MAP_KNOWLEDGE_PARTS

    if (pair is not None and NO_MAP_KNOWLEDGE_PARTS.intersection(profile_name.split("+"))
            and pair.get("original_sha256") != input_sha):
        pair = None  # matching only the edited bytes does not prove the change belongs to this image
    _check_zones(blob, data, profile_name, variant["variant_key"], package)
    if pair is not None:
        output = bytearray(data)
        changes = []
        for edit in pair["edits"]:
            start, orig_hex, tuned_hex = edit[0], edit[1], edit[2]
            new = bytes.fromhex(tuned_hex)
            output[start:start + len(new)] = new
            changes.append({
                "start": start, "end": start + len(new), "kind": "known_pair", "method": "bekend paar",
                "changed_bytes": sum(1 for a, b in zip(new, bytes.fromhex(orig_hex)) if a != b),
                "changed_cells": None, "map": None, "label": f"Wijziging 0x{start:X}",
            })
        out_bytes = bytes(output)
        version = pair.get("tuned_version_name") or profile_label(profile_name)
        notes = [
            f"Komt overeen met project {pair.get('project_name') or pair['pair_id']} "
            f"(alle {len(pair['edits'])} gewijzigde gebieden gelijk); de versie '{version}' uit dat project wordt gebruikt."
        ]
        if pair["alternatives"]:
            notes.append(f"Er bestaan {pair['alternatives']} andere varianten van {profile_label(profile_name)} voor dit origineel; "
                         "de meest voorkomende is gekozen.")
        return GenerationResult(
            output=out_bytes, family_key=family["family_key"], variant_key=variant["variant_key"],
            profile=profile_name, package_id=package["package_id"], input_sha256=input_sha,
            output_sha256=hashlib.sha256(out_bytes).hexdigest(), changes=changes,
            allowed_ranges=[(c["start"], c["end"]) for c in changes],
            identity={"family": family["ecu_type"], "variant": variant["variant_key"], "match": identity,
                      "known_pair": pair["pair_id"], "original_sha256_equal": pair.get("original_sha256") == input_sha},
            evidence_level="KNOWN_PAIR", integrity=_integrity(family, contracts), notes=notes,
        )
    if NO_MAP_KNOWLEDGE_PARTS.intersection(profile_name.split("+")):
        # Do not statistically average OFF changes, code, switches or limits across examples.
        # The normal donor transfer may still place a complete real example.
        raise GenerationRejected("code_feature_requires_example", "Deze tuning kan programmacode, schakelaars of begrenzers "
                                 "bevatten; een volledig passend voorbeeld is nodig.")
    if profile is None or not profile["regions"]:
        raise GenerationRejected("empty_profile", "Het profiel bevat geen geleerde wijzigingen.")
    _check_mixed_input(blob, profile, data, profile_name, variant["variant_key"], package)
    settings = package["settings"]
    output = bytearray(data)
    changes = []
    failures = []
    for region in profile["regions"]:
        start, end = region["start"], region["end"]
        if not (
            _context_matches(data, max(0, start - len(region["context_before"]) // 2),
                             region["context_before"], region["context_before_mask"])
            and _context_matches(data, end, region["context_after"], region["context_after_mask"])
        ):
            failures.append(GenerationRejected(
                "layout_mismatch",
                f"Rond gebied 0x{start:X}-0x{end:X} wijkt de kaartindeling af van de "
                "trainingsdata; de doelkaart is in dit bestand niet op de bewezen plek gevonden.",
                {"start": start, "end": end},
            ))
            continue
        try:
            new_bytes, method, _ = _apply_region(region, data, settings)
        except GenerationRejected as exc:
            failures.append(exc)
            continue
        output[start:end] = new_bytes
        changed_cells = sum(
            1 for i in range(0, end - start, 2) if new_bytes[i:i + 2] != data[start + i:start + i + 2]
        )
        changes.append({
            "start": start,
            "end": end,
            "kind": region["kind"],
            "method": method,
            "changed_bytes": sum(1 for a, b in zip(new_bytes, data[start:end]) if a != b),
            "changed_cells": changed_cells,
            "map": region.get("map"),
            "label": (
                region["map"]["description"] if region.get("map") else
                f"{'Kaart' if region['kind'] == 'calibration' else 'Patch'} 0x{start:X}"
            ),
        })
    if failures:
        first = failures[0]
        raise GenerationRejected(
            first.code,
            first.message + (
                f" ({len(failures)} van {len(profile['regions'])} samenhangende gebieden niet "
                "toepasbaar; een tuning wordt alleen als geheel toegepast.)"
                if len(failures) > 1 else ""
            ),
            {"failures": [{"code": f.code, "message": f.message} for f in failures[:50]]},
        )
    integrity = _integrity(family, contracts)
    out_bytes = bytes(output)
    return GenerationResult(
        output=out_bytes,
        family_key=family["family_key"],
        variant_key=variant["variant_key"],
        profile=profile_name,
        package_id=package["package_id"],
        input_sha256=input_sha,
        output_sha256=hashlib.sha256(out_bytes).hexdigest(),
        changes=changes,
        allowed_ranges=[(r["start"], r["end"]) for r in profile["regions"]],
        identity={"family": family["ecu_type"], "variant": variant["variant_key"], "match": identity},
        evidence_level=variant.get("evidence_level", "REPRODUCTION_ONLY"),
        integrity=integrity,
    )


def _family_of(package, variant_id: str) -> tuple[dict, dict]:
    for family, variant in package.variants():
        if variant["variant_id"] == variant_id:
            return family, variant
    raise KeyError(variant_id)


def _by_transfer(data: bytes, profile_name: str, package, contracts: dict | None, hint: str,
                 min_similarity: float | None, min_coverage: float | None,
                 earlier: GenerationRejected | None, family_floor: dict[str, float] | None = None,
                 avoid: frozenset[str] = frozenset(), chosen: dict[str, Any] | None = None) -> GenerationResult:
    """``chosen``: the transfer to use (a trusted tuner's tune), already worked out."""

    from . import trusted
    from .transfer import DEFAULT_MIN_COVERAGE, DEFAULT_MIN_SIMILARITY, OUTLIER_CELLS, transfer, with_second_opinions

    # a new version never uses an example of an earlier version, nor this file's own project
    skip = {a.split(":", 1)[1] for a in avoid if a.startswith("orig:")}
    if avoid:
        skip.add(hashlib.sha256(data).hexdigest())
    outcome = chosen
    if outcome is None:
        outcome = transfer(data, profile_name, package, hint=hint, family_floor=family_floor,
                           min_similarity=min_similarity or DEFAULT_MIN_SIMILARITY,
                           min_coverage=DEFAULT_MIN_COVERAGE if min_coverage is None else min_coverage,
                           skip=skip or None)
        outcome = trusted.preferred(data, profile_name, package, outcome, skip)
    if outcome["status"] != "ok":
        if outcome["code"] == "possibly_tuned" and earlier is not None and earlier.code in (
                "cell_out_of_range", "layout_mismatch", "patch_region_mismatch"):
            raise earlier  # refused either way; the recognised variant's finding is more specific
        if outcome["code"] in ("already_tuned", "partially_tuned", "possibly_tuned"):
            raise GenerationRejected(outcome["code"], outcome["reason"])
        prefix = (earlier.message + " ") if earlier is not None else ""
        code = outcome["code"]
        if earlier is not None and earlier.code == "ecu_not_recognized" and "geen motor-ECU" not in earlier.message:
            # weekend measurement, 5 Dec 2026: Stage 1 was made from a similar file while Stage 2 of the same
            # file said 'ECU niet herkend'. Why no example could be used says more: that comes first.
            raise GenerationRejected(earlier.code if code == "no_similar_original" else code,
                                     outcome["reason"] + " " + earlier.message.split(". ")[0] + ".", outcome)
        if earlier is not None and (code == "no_similar_original" or earlier.code in (
                "cell_out_of_range", "layout_mismatch", "patch_region_mismatch")):
            code = earlier.code  # the recognised variant's own finding stays the headline
        raise GenerationRejected(code, prefix + "Overzetten: " + outcome["reason"], outcome)
    outcome, opinion = with_second_opinions(
        data, profile_name, package, outcome, hint=hint, family_floor=family_floor,
        min_similarity=min_similarity or DEFAULT_MIN_SIMILARITY, skip=skip)
    donor = outcome["donor"]
    family, variant = _family_of(package, donor["variant_id"])
    family = _named_family(data, package, family)
    blob = package.load_variant(donor["variant_id"])
    from .transfer import _other_software

    if not _other_software(donor):  # another software's tuned bytes can be this file's stock bytes
        _check_zones(blob, data, split_strength(profile_name)[0], variant["variant_key"], package)
    how_counts: dict[str, int] = {}
    for item in outcome["placed"]:
        how_counts[item["how"]] = how_counts.get(item["how"], 0) + 1
    pair = outcome["pair"]
    from .transfer import same_software

    status = VERIFIED if same_software(donor) and outcome["coverage"] >= 1.0 else PARTIAL
    notes = [
        f"Overgezet van {donor.get('vehicle') or 'project'} ({donor.get('project', '')}): "
        f"{donor['similarity']:.1%} gelijk aan uw bestand"
        + (f" (op dezelfde positie {donor['same_offset_similarity']:.0%}, rest verschoven)"
           if not donor.get("trusted") and not donor.get("around")
           and donor.get("same_offset_similarity", donor["similarity"]) + 0.01 < donor["similarity"] else "")
        + f"; versie '{pair.get('tuned_version_name') or profile_label(profile_name)}'.",
        f"{len(outcome['placed'])} van {len(pair['edits'])} wijzigingen geplaatst ("
        + ", ".join(f"{n} {how}" for how, n in sorted(how_counts.items())) + ").",
    ]
    if donor.get("trusted"):
        notes.insert(0, f"VERTROUWDE TUNER {donor['trusted']}: zijn eigen baktune, elke wijziging op dezelfde plek en "
                        "dezelfde fabriekswaarden als in zijn bestand."
                     + ("" if same_software(donor) else f" Gelijkenis gemeten over het afstelgebied "
                        f"({donor['similarity']:.1%}); de programmacode is versleuteld en niet te vergelijken."))
    notes.insert(0, "STATUS " + STATUS_TEXT[status])
    # byte for byte the file that drove on the car: the strongest proof there is, whatever the example's match
    car_exact = bool(donor.get("car_proven")) and donor.get("car_proven_output") == outcome["output_sha256"]
    if car_exact:
        notes.insert(0, "OP DE AUTO BEWEZEN, 100%: dit is byte voor byte het bestand dat op deze auto goed reed. "
                        + donor["car_proven"])
    elif donor.get("car_proven"):
        notes.insert(1, "OP DE AUTO BEWEZEN: " + donor["car_proven"])
    if outcome.get("attested") and outcome.get("attested_against_donor"):
        count, projects = outcome["attested"]
        notes.append(f"{count} plek(ken) van uw bestand staan al (bijna) zoals in de tune van het voorbeeld. Precies "
                     f"deze bytes staan ook in andere originelen van deze software ({len(projects)} projecten, o.a. "
                     f"{', '.join(projects[:3])}), minstens twee keer zo vaak als de waarden van het originele "
                     "voorbeeld: dat zijn de fabriekswaarden, het origineel van het voorbeeld wijkt daar af. Die "
                     "plekken zijn omgerekend of, waar ze al op het niveau van het voorbeeld staan, gelaten zoals ze zijn.")
    elif outcome.get("attested"):
        count, projects = outcome["attested"]
        notes.append(f"{count} waarde(n) van uw bestand liggen al richting deze tune, maar staan byte voor byte zo in "
                     f"{len(projects)} andere originelen ({', '.join(projects[:3])}): fabriekswaarden van verwante "
                     "software, geen tuning. Die plekken zijn omgerekend of al op het niveau van het voorbeeld.")
    if outcome.get("integrity_fields"):
        notes.append(f"{len(outcome['integrity_fields'])} checksum-/handtekeningveld(en) van het voorbeeld niet "
                     "overgenomen: die horen bij één bestand en moeten door het flashprogramma worden berekend.")
    if opinion.get("missing_cells"):
        places = ", ".join(f"0x{start:X}" for start, _end in opinion["missing_at"])
        notes.insert(0, f"LET OP: {opinion['missing_cells']} waarden die alle {opinion['compared'] - 1} andere "
                        f"voorbeelden van deze software wel aanpassen, blijven in deze tune ongewijzigd (o.a. bij "
                        f"{places}). Mogelijk ontbreekt hier een kaart; controleer die plekken voor het flashen.")
    if opinion.get("over_cells", 0) >= OUTLIER_CELLS:
        places = ", ".join(f"0x{start:X}" for start in opinion["over_at"])
        notes.insert(0, f"LET OP, STERKER DAN ANDERE TUNERS: {opinion['over_cells']} waarden gaan in deze tune meer dan "
                        f"1,5 keer zo ver als bij de sterkste van {opinion['compared'] - 1} andere tunes van deze "
                        f"software (o.a. bij {places}). Controleer die plekken voor het flashen.")
    if opinion["looks_tuned"]:
        notes.insert(0, "WAARSCHUWING: dit bestand kan al (deels) getuned zijn. Controleer voor het flashen of "
                        "het echt een origineel is.")
    if opinion["replaced_first"]:
        notes.append(f"Gekozen uit {opinion['compared']} ongeveer even gelijkende voorbeelden: deze tune komt het "
                     "meest overeen met de andere.")
    if opinion["contradicted"]:
        notes.insert(0, f"WAARSCHUWING: {opinion['opinions']} andere voorbeelden spreken deze tune deels tegen "
                        f"({opinion['agreement']:.0%} dezelfde richting). Controleer hem eerst in WinOLS.")
    elif opinion["opinions"] == 0:
        notes.append("Er is geen tweede voorbeeld om deze tune mee te vergelijken.")
    else:
        notes.append(f"Vergeleken met {opinion['opinions']} ander(e) voorbeeld(en): {opinion['agreement']:.0%} van de "
                     "gedeelde wijzigingen gaat dezelfde kant op.")
    if donor.get("identity_confirmed") == "full":
        notes.append("Zelfde software- en hardwarenummers als het voorbeeld (andere uitleesvorm); "
                     "alle wijzigingen op identieke originele bytes geplaatst.")
    elif donor.get("identity_confirmed") == "software":
        notes.append("Zelfde softwarenummer als het voorbeeld, ander hardwarenummer; "
                     "alle wijzigingen op identieke originele bytes geplaatst.")
    elif donor.get("exact_required"):
        notes.append(f"Grotere uitlezing als voorbeeld ({donor['size']} bytes); het gedeelte dat in uw "
                     "bestand kan staan komt overeen en alle wijzigingen staan op identieke originele bytes.")
    if outcome["missing"]:
        notes.append(f"Let op: {len(outcome['missing'])} wijzigingen niet geplaatst "
                     f"({outcome['coverage']:.1%} overgezet) – volgens uw ingestelde minimum toegestaan.")
    if how_counts.get("omgerekend"):
        notes.append("Omgerekende kaarten: waarden van uw bestand met dezelfde verhouding aangepast als in het voorbeeld.")
    if how_counts.get("kaart via assen"):
        notes.append(f"{how_counts['kaart via assen']} kaart(en) gevonden via hun assen (andere plek of andere "
                     "omgeving dan in het voorbeeld) en met dezelfde verhouding per cel aangepast.")
    changes = [{
        "start": item["start"], "end": item["end"], "kind": "transfer", "method": item["how"],
        "changed_bytes": item["changed_bytes"], "changed_cells": None, "map": item.get("map"),
        "label": f"Wijziging 0x{item['start']:X}" + (f" (voorbeeld 0x{item['donor_start']:X})"
                                                     if item["start"] != item["donor_start"] else ""),
    } for item in outcome["placed"]]
    output = outcome["output"]
    return GenerationResult(
        output=output, family_key=family["family_key"], variant_key=variant["variant_key"],
        profile=profile_name, package_id=package["package_id"],
        input_sha256=hashlib.sha256(data).hexdigest(), output_sha256=outcome["output_sha256"],
        changes=changes, allowed_ranges=[(c["start"], c["end"]) for c in changes],
        identity={"family": family["ecu_type"], "variant": variant["variant_key"],
                  "donor_project": donor.get("project"), "donor_vehicle": donor.get("vehicle"),
                  "donor_original": donor["original_sha256"],
                  "similarity": round(donor["similarity"], 4), "coverage": round(outcome["coverage"], 4),
                  "identity_confirmed": donor.get("identity_confirmed"),
                  "same_offset": round(donor.get("same_offset_similarity", donor["similarity"]), 4),
                  "verification": status, "car_proven": bool(donor.get("car_proven")),
                  "car_proven_exact": car_exact,
                  "trusted": donor.get("trusted"), "same_number": bool(donor.get("same_number")),
                  "version_name": pair.get("tuned_version_name") or ""},
        evidence_level="DONOR_TRANSFER", integrity=_integrity(family, contracts), notes=notes,
    )


VERIFIED, PARTIAL, UNVERIFIED = "VERIFIED 100%", "PARTIAL", "UNVERIFIED"
_STATUS_ORDER = (VERIFIED, PARTIAL, UNVERIFIED)
STATUS_TEXT = {
    VERIFIED: "VERIFIED 100%: exact deze software, alle wijzigingen op identieke originele bytes.",
    PARTIAL: "PARTIAL: het voorbeeld heeft andere software dan dit bestand. Alle kaarten zijn gevonden, maar dat "
             "is geen bewijs van volledige compatibiliteit; dit is geen 100% match.",
    UNVERIFIED: "UNVERIFIED: er is geen echte tune van deze software; dit is een TEST.",
}


def verification_of(result) -> str:
    """VERIFIED 100% only when the tune comes from this very software and landed on identical bytes (the user,
    5 Dec 2026: a 97% match is never shown as 100%, after a '100%' BMW tune from other software did not drive)."""

    identity = getattr(result, "identity", None) or {}
    level = getattr(result, "evidence_level", "")
    if identity.get("verification") in _STATUS_ORDER:
        return identity["verification"]
    if level == "TEST" or str(identity.get("variant", "")).startswith("damos:"):
        return UNVERIFIED
    if level in ("EXACT", "KNOWN_PAIR", "MULTI_PROJECT"):
        return VERIFIED
    return PARTIAL


def worst_status(statuses) -> str:
    return max(statuses, key=_STATUS_ORDER.index, default=PARTIAL)


def match_line(result: GenerationResult) -> str:
    """The first line of every result: how sure the tune is, in WinOLS terms."""

    if result.evidence_level == "KNOWN_PAIR":
        return ("EXACTE MATCH (zoals 100/100 in WinOLS): dit origineel staat precies zo in de bibliotheek; de tune "
                "van dat project is ongewijzigd overgenomen.")
    if result.evidence_level == "DONOR_TRANSFER":
        similarity = result.identity.get("similarity")
        how = f"{int(100 * similarity)}% gelijk" if isinstance(similarity, (int, float)) else "gelijkend"
        return (f"OVERGEZET, GEEN EXACTE MATCH: de tune van een voorbeeld ({how}) is kaart voor kaart op dit bestand "
                "gezet. Dat is minder zeker dan 100/100: controleer de kaarten voor het flashen.")
    if result.evidence_level == "TEST":
        return ("TEST, NIET BEWEZEN: de bibliotheek heeft deze tuning niet voor dit bestand; dit is een voorzichtige "
                "proefversie. Eerst op de auto testen en loggen.")
    if result.evidence_level == "COMBINED":
        if result.identity.get("on_top_of"):
            return ("TOEGEVOEGD AAN UW GETUNEDE BESTAND, GEEN EXACTE MATCH: de tuning is op het fabrieksbestand gemaakt "
                    "en bij de bestaande tune gezet; controleer het resultaat in WinOLS.")
        return "SAMENGESTELD, GEEN EXACTE MATCH: losse tunes samengevoegd; controleer het resultaat in WinOLS."
    return "GELEERD, GEEN EXACTE MATCH: tune uit geleerde regels voor deze software; controleer voor het flashen."


def burble_unproven(result: GenerationResult) -> str | None:
    """Why a Burble made without a damos (from a tuner's burble version) is not sure to work, or None.

    The user (3 Dec 2026): only files that work well; leave Burble where it cannot be made. Without a damos
    neither -15° nor 'pops only' is measured, so only a tuner's own burble version of this very software
    counts, and only when its name names nothing but the pops: of 21 such files one ('... mod2_27psi dyno_v2
    less burble_25psi v3') carried a whole boost tune, and 2 came from other software (75% and 82% similar)."""

    from .ols_versions import pops_only_name

    identity = result.identity
    name = identity.get("version_name") or ""
    if result.evidence_level != "KNOWN_PAIR" and not identity.get("identity_confirmed"):
        return "de burble-versie in de bibliotheek is van andere software"
    if not pops_only_name(name):
        return f"de naam van de burble-versie ('{name}') noemt meer dan alleen pops"
    return None


NEW_VERSION_TRIES = 8  # examples tried for a new version whose tune turns out byte-identical to an earlier one
# A new version may change at most this many times the bytes of the largest earlier version (plus a
# margin): on hidden pops tunes, larger "pops" examples carried a whole stage tune or something else
# (e.g. 'StageX+Crackles' with 4400 changed bytes against 1097 for version 1).
NEW_VERSION_GROWTH = 3
NEW_VERSION_MARGIN = 64
FINAL_CODES = ("already_tuned", "partially_tuned", "possibly_tuned", "other_modification_present")


def _changed_bytes(data: bytes, output: bytes) -> int:
    size = min(len(data), len(output))
    changed = 0
    for block in range(0, size, 4096):  # equal blocks skipped whole
        end = min(block + 4096, size)
        if data[block:end] != output[block:end]:
            changed += sum(1 for a, b in zip(data[block:end], output[block:end]) if a != b)
    return changed + abs(len(data) - len(output))


def source_of(result: GenerationResult) -> str:
    """What a tune was made from: one known version, one example original, or
    the learned tune of a software variant. A new version avoids these."""

    identity = result.identity
    if identity.get("known_pair"):
        return f"pair:{identity['known_pair']}"
    if identity.get("donor_original"):
        return f"orig:{identity['donor_original']}"
    return f"variant:{result.variant_key}|{result.profile}"


DERIVED_NOTE = ("AFGELEID VOORBEELD: deze tuning is het deel dat een tuner in zijn combinatie bovenop de basisversie "
                "zette (zie de versienaam); als losse tuning heeft de tuner hem niet zo opgeslagen. Controleer de "
                "kaarten in WinOLS.")


def _derived(result: GenerationResult) -> GenerationResult:
    """Says so when the example used is a derived one (see :mod:`.derive`)."""

    name = str(result.identity.get("version_name") or "")
    if name.startswith("afgeleid:") and DERIVED_NOTE not in result.notes:
        result.notes.append(DERIVED_NOTE)
    return result


def generate(data: bytes, profile_name: str, package, contracts: dict | None = None, *, on_top: bool = False,
             tuned: bool = False, **options) -> GenerationResult:
    """:func:`_generate_checked`; with ``on_top`` a file that is already tuned gets the tuning added to the
    tune it holds where that is safe (see :mod:`.on_top`)."""

    try:
        plain = _generate_checked(data, profile_name, package, contracts, **options)
    except GenerationRejected as exc:
        # ``tuned``: another tuning already proved a tune is in this file (a bench read of a tuned car). Its
        # software is then often recognised as one without this tuning ('niet getraind'), while the factory
        # file has it: the addition is tried for every refusal that is not about the input itself.
        if not on_top or exc.code.startswith("input_") or (exc.code not in FINAL_CODES and not tuned):
            raise
        from .on_top import add_on_top

        result = add_on_top(data, profile_name, package, contracts, exc, options)
    else:
        # Recalculated cells in a transfer: the file's values differ there from the example's original. When the
        # file is a tuned version of a library original, the clean way is the addition (a Golf 8 with Stage 1 in
        # it, 3 Dec 2026: the plain transfer recalculated the 2 ignition cells Stage 1 had changed).
        test_on_tuned = tuned and plain.evidence_level == "TEST"  # never a TEST on a tune: the addition or nothing
        if not on_top or not (test_on_tuned or (plain.evidence_level == "DONOR_TRANSFER"
                                                and any(c.get("method") == "omgerekend" for c in plain.changes))):
            return _derived(plain)
        from .on_top import add_on_top, addable

        if not addable(profile_name):
            return _derived(plain)
        try:
            result = add_on_top(data, profile_name, package, contracts,
                                GenerationRejected("possibly_tuned", ""), options)
        except GenerationRejected:
            return _derived(plain)
        # Only a tune that touched this tuning's maps makes the addition the better way. A file that merely
        # differs from the library original elsewhere (a Seat Leon read whose own bytes differ, 3 Dec 2026) is
        # not a tuned file and keeps the plain transfer.
        touched = result.identity.get("settled_cells") or result.identity.get("present_cells")
        if not test_on_tuned and not touched:
            return _derived(plain)
    result.notes.insert(0, match_line(result))
    return _checksums_done(data, _derived(result))


def _generate_checked(data: bytes, profile_name: str, package, contracts: dict | None = None, *,
             hint: str = "", min_similarity: float | None = None,
             min_coverage: float | None = None, family_floor: dict[str, float] | None = None,
             avoid: set[str] | frozenset[str] | None = None, strength: float | None = None,
             test: bool = False, retard: float | None = None) -> GenerationResult:
    """The tune itself when the library has it; a combination without an
    example is joined from its separate tunes. The first note always says
    whether it is an exact match.

    ``avoid`` asks for a new version: the sources (see :func:`source_of`) and
    tunes ('tune:<sha256>') of earlier versions are not used again, so the
    result is another real tune from the library, or a refusal. With
    'bytes:<n>' (changed bytes of an earlier version) a new version that
    changes far more than that is passed over as well.

    ``test`` makes a TEST tune when the library cannot prove the tune (see
    :mod:`.strength`); ``strength`` (e.g. 0.7 softer, 1.3 harder; see
    :func:`.strength.pop_factor`) scales the map changes of a pop & bang tune.

    ``retard`` (degrees, e.g. -12): the pops with no ignition angle later than that where the tune put it
    later. Only with this software's damos, and only ever less retard than the real tune."""

    from .strength import POP_MAX, POP_MIN, make_test, scale_result, strength_label, test_allowed

    wanted = split_strength(profile_name.partition("@")[0])[0]
    if retard is not None:
        from .pops_damos import RETARD_MAX, RETARD_MIN, damos_of as _damos_of

        if wanted not in ("pop_bang", "burble"):
            raise GenerationRejected("retard_not_available", "De ontstekingsgrens kan alleen bij Pop & Bang of Burble "
                                     "zonder andere tuning erbij.")
        if not RETARD_MIN - 1e-9 <= retard <= RETARD_MAX + 1e-9:
            raise ValueError(retard)
        if _damos_of(data, package) is None:
            raise GenerationRejected("retard_no_damos", "De ontstekingsgrens kan alleen met een damos van deze "
                                     "software: zonder damos weet de app niet welke kaarten de ontsteking in graden "
                                     "zijn.")
    if wanted == "burble":  # made from the pops, see pops_damos.burble
        if strength is not None and round(strength, 3) != 1:
            raise GenerationRejected("strength_not_available", "Burble heeft een vaste sterkte (-15°); kies Pop & "
                                     "Bang voor zachter of harder.")
        from .pops_damos import damos_of

        own_damos = damos_of(data, package)
        # With this software's damos: the pops, no later than -15° (pops_damos.burble). Without one: only
        # a tuner's real burble version ('burble', 'pops -15°') of this very software (see burble_unproven).
        burble_by_name = own_damos is None and "@" not in profile_name
        profile_name = profile_name.replace("burble", "pop_bang#burble" if burble_by_name else "pop_bang", 1)
    if strength is not None and round(strength, 3) == 1:
        strength = None
    if strength is not None:
        if not POP_MIN - 1e-9 <= strength <= POP_MAX + 1e-9:
            raise ValueError(strength)
        if split_strength(profile_name.partition("@")[0])[0] != "pop_bang":
            raise GenerationRejected("strength_not_available", "Zachter of harder kan alleen bij Pop & Bang zonder "
                                     "andere tuning erbij.")
    avoid = frozenset(avoid or ())
    sizes = [int(a.split(":", 1)[1]) for a in avoid if a.startswith("bytes:")]
    limit = NEW_VERSION_GROWTH * max(sizes) + NEW_VERSION_MARGIN if sizes else None
    options = {"hint": hint, "min_similarity": min_similarity, "min_coverage": min_coverage,
               "family_floor": family_floor}
    for _ in range(NEW_VERSION_TRIES):
        try:
            result = _generate(data, profile_name, package, contracts, avoid=avoid, **options)
        except GenerationRejected as exc:
            if avoid and exc.code not in FINAL_CODES and not exc.code.startswith("input_"):
                raise GenerationRejected(
                    "no_other_version",
                    f"Geen andere versie van {profile_label(profile_name)} voor dit bestand: elk bruikbaar voorbeeld "
                    "in de bibliotheek is al voor een eerdere versie gebruikt, geeft dezelfde tune of verandert "
                    "veel meer dan de eerdere versie (mogelijk met een stage-tune erin). "
                    "Meer projecten van deze software in de bibliotheek geven meer versies.", exc.details) from exc
            try:
                if not test or avoid or exc.code in FINAL_CODES or exc.code.startswith("input_") \
                        or not test_allowed(profile_name) or wanted == "burble":  # never a TEST Burble
                    raise
                result = make_test(data, profile_name, package, contracts, exc, options)
            except GenerationRejected as final:
                if wanted != "burble" or final.code in FINAL_CODES or final.code.startswith("input_"):
                    raise
                raise GenerationRejected(
                    "burble_no_damos", "Burble kan niet: er is geen damos van deze software (voor de ontsteking "
                    "in graden) en geen echte burble-versie (-15°) van deze software in de "
                    f"bibliotheek. {final.message}", final.details) from final
        tune = f"tune:{hashlib.sha256(result.output).hexdigest()}"
        changed = _changed_bytes(data, result.output)
        if not avoid or (tune not in avoid and (limit is None or changed <= limit)):
            break
        # the same tune, or far more changes, from another example: try the next one
        avoid = avoid | {source_of(result)}
    else:
        raise GenerationRejected(
            "no_other_version",
            f"Geen andere versie van {profile_label(profile_name)} voor dit bestand: de volgende voorbeelden geven "
            "precies dezelfde tune als een eerdere versie of veranderen veel meer (mogelijk met een stage-tune erin).")
    if strength is not None:
        result = scale_result(data, result, strength, f"Pop & Bang {strength_label(strength)}")
        changed = _changed_bytes(data, result.output)
    if wanted in ("pop_bang", "burble"):
        from .pops_damos import burble, clean_pops, damos_of

        found = own_damos if wanted == "burble" else damos_of(data, package)
        result = clean_pops(data, result, package, found)  # pops only: no limiters, Vmax or diagnostics
        if wanted == "burble" and found is not None:
            result = burble(data, result, package, found=found, **({} if retard is None else {"degrees": retard}))
        elif wanted == "pop_bang" and retard is not None:
            try:
                result = burble(data, result, package, degrees=retard, found=found, as_burble=False)
            except GenerationRejected as same:
                if same.code != "burble_same_as_pops":
                    raise
                result.notes.append(f"Ontstekingsgrens {retard:.0f}°: de pops van dit bestand gaan niet later dan "
                                    "dat; er is niets begrensd.")
        elif wanted == "burble":
            why = burble_unproven(result)
            if why:
                raise GenerationRejected("burble_no_damos", "Burble kan niet: er is geen damos van deze software "
                                         f"(voor de ontsteking in graden) en {why}. Alleen een Burble die zeker "
                                         "werkt wordt gemaakt.")
            result.profile = "burble"
            result.identity = dict(result.identity, burble="version")
            result.notes.append("Burble van een echte burble-versie van een tuner (naam met 'burble' of -15°); "
                                "zonder damos is de ontsteking niet in graden nagemeten.")
        changed = _changed_bytes(data, result.output)
    result.identity = dict(result.identity, source=source_of(result),
                           tune_sha256=hashlib.sha256(result.output).hexdigest(), changed_bytes=changed)
    result.notes.insert(0, match_line(result))
    return _checksums_done(data, result)


def _checksums_done(data: bytes, result: GenerationResult) -> GenerationResult:
    from . import checksums
    from .checksums import correct, correction_note, note as checksum_note

    fixed, report = correct(data, result.output) if checksums.CORRECTION_ENABLED else (result.output, {"fixed": 0})
    if report["fixed"]:
        # The rewritten checksum fields are allowed changes of their own; the
        # export check still refuses every other byte outside the tune.
        result.output = fixed
        result.output_sha256 = hashlib.sha256(fixed).hexdigest()
        result.allowed_ranges = sorted({tuple(r) for r in result.allowed_ranges} | set(report["fields"]))
        result.integrity = dict(result.integrity, checksum_correction={
            "by": "OLS Tuner", "kind": "ME7", "fields": [list(f) for f in report["fields"]],
            "names": sorted(set(report["names"])),
            "remaining": [[a["start"], a["end"]] for a in report["remaining"]]})
        result.notes.append(correction_note(report))
        return result
    if report.get("refused"):
        result.notes.append(correction_note(report))
    checked = checksum_note(data, result.output)
    if checked:
        result.notes.append(checked)
    return result


def _generate(data: bytes, profile_name: str, package, contracts: dict | None = None, *,
              hint: str = "", min_similarity: float | None = None,
              min_coverage: float | None = None, family_floor: dict[str, float] | None = None,
              avoid: frozenset[str] = frozenset()) -> GenerationResult:

    options = {"hint": hint, "min_similarity": min_similarity, "min_coverage": min_coverage,
               "family_floor": family_floor, "avoid": avoid}
    profile_name, _at, pair_id = profile_name.partition("@")
    if pair_id and f"pair:{pair_id}" in avoid:
        pair_id = ""  # a new version of a chosen version: look further like any other new version
    if pair_id:
        result = _generate_known(data, profile_name, package, contracts, pair_id)
        if result is None:
            raise GenerationRejected("version_not_found", "Deze versie hoort niet bij dit origineel.")
        return result
    try:
        return _generate_single(data, profile_name, package, contracts, **options)
    except GenerationRejected as exc:
        parts = parts_of(profile_name)
        if not parts or exc.code in ("already_tuned", "other_modification_present") or exc.code.startswith("input_"):
            raise
        if exc.code in ("partially_tuned", "possibly_tuned") and not _library_original(data, package):
            raise
        return _compose(data, profile_name, parts, package, contracts, exc, options)


def _library_original(data: bytes, package) -> bool:
    """This file is byte for byte the original of a library project with tunes of it.

    Then an example of a combination from another project that sees a few
    maps here as already changed (Leon 1.5 TSI, 3 Dec 2026: Stage 1 was made
    from this very original, Stage 1 + Vmax refused as half tuned) does not
    decide: the combination is joined from its parts, each of which passed
    its own checks. Fully tuned (half of a tune present) stays final."""

    try:
        return bool(known_versions(data, package))
    except Exception:  # a package without the index (tests): no proof
        return False


def _compose(data: bytes, profile_name: str, parts: list[str], package, contracts: dict | None,
             earlier: GenerationRejected, options: dict[str, Any], otherwise=None) -> GenerationResult:
    """``otherwise(name, refusal)``: another way to make a separate part that was refused (a TEST)."""

    made: dict[str, GenerationResult | GenerationRejected] = {}

    def piece(name: str) -> GenerationResult | GenerationRejected:
        if name not in made:
            try:
                made[name] = _generate_single(data, name, package, contracts, **options)
            except GenerationRejected as exc:
                made[name] = exc
                if otherwise is not None and "+" not in name and exc.code not in FINAL_CODES:
                    try:
                        made[name] = otherwise(name, exc)
                    except GenerationRejected:
                        pass
        return made[name]

    failure: GenerationRejected | None = None
    for way in groupings(parts):
        pieces = [piece(name) for name in way]
        refused = next(((n, p) for n, p in zip(way, pieces) if isinstance(p, GenerationRejected)), None)
        if refused:
            name, exc = refused
            if "+" not in name:  # a separate part cannot be made: no grouping without it helps
                failure = GenerationRejected(earlier.code, f"{earlier.message} Samenstellen uit losse delen kan "
                                             f"ook niet: {profile_label(name)}: {exc.message}",
                                             {"part_code": exc.code})
            continue
        output, conflicts, settled = settle(data, [p.output for p in pieces], way)
        if not conflicts:
            parts, results = way, pieces
            break
        if all("+" not in n for n in way):
            failure = GenerationRejected(
                "combination_conflict",
                f"Samenstellen uit losse delen kan niet: {len(conflicts)} waarden worden door twee delen verschillend "
                f"gezet (bijv. 0x{min(conflicts):X}). Er is geen voorbeeld van deze combinatie zelf.",
                {"cells": conflicts[:20]})
    else:
        raise failure or GenerationRejected(earlier.code, earlier.message)
    notes = [f"Samengesteld uit losse delen ({', '.join(profile_label(p) for p in parts)}): er is geen voorbeeld van "
             "deze combinatie. "
             + ("De delen spreken elkaar niet tegen; " if not settled else "")
             + "hun samenwerking is niet bewezen. Controleer het resultaat in WinOLS."]
    if settled:
        winner = profile_label(next(p for p in parts if p in PREVAILS))
        notes.append(f"{len(settled)} cel(len) zetten de delen verschillend (o.a. "
                     f"{', '.join(f'0x{c:X}' for c in settled[:4])}): daar staat de {winner}-waarde, zoals in het "
                     f"{winner}-voorbeeld. Gemeten op echte tunes: bij zo weinig botsingen houdt de tuner meestal de "
                     f"{winner}-waarde. Controleer die plekken in WinOLS.")
    if earlier.code in ("partially_tuned", "possibly_tuned"):
        notes.append("Een voorbeeld van deze combinatie uit een ander project zag hier al aangepaste waarden ("
                     f"{earlier.message.split('. ')[0]}). Dit bestand is byte voor byte een origineel uit de "
                     "bibliotheek dat een tuner zelf als origineel gebruikte; daarom is die melding niet beslissend "
                     "en is de combinatie uit de losse delen gemaakt.")
    for part, result in zip(parts, results):
        notes.extend(f"{profile_label(part)}: {note}" for note in result.notes)
    changes = [dict(c, label=f"{profile_label(part)}: {c.get('label') or ''}".strip())
               for part, result in zip(parts, results) for c in result.changes]
    base = next((r for p, r in zip(parts, results) if p.startswith("stage")), results[0])
    ready = all(r.integrity["ready_for_use"] for r in results)
    integrity = next((r.integrity for r in results if not r.integrity["ready_for_use"]), base.integrity) \
        if not ready else base.integrity
    integrity = dict(integrity, required_families=sorted({r.family_key for r in results}))
    return GenerationResult(
        output=output, family_key=base.family_key, variant_key=base.variant_key, profile=profile_name,
        package_id=base.package_id, input_sha256=base.input_sha256,
        output_sha256=hashlib.sha256(output).hexdigest(), changes=changes,
        allowed_ranges=sorted({tuple(x) for r in results for x in r.allowed_ranges}),
        identity=dict(base.identity, parts=parts, verification=worst_status(verification_of(r) for r in results)),
        evidence_level="COMBINED", integrity=integrity, notes=notes)


def _generate_single(data: bytes, profile_name: str, package, contracts: dict | None = None, **options
                     ) -> GenerationResult:
    """:func:`_generate_single_now`, once per file, library version, checksum rules and options.

    Opening a file checks every choice; a combination is then built from parts
    that were each checked a moment ago. The answer is kept as its changes."""

    from .result_cache import _apply, _diff

    key = ("single", profile_name, *library_key(package),
           json.dumps(sorted((contracts or {}).items()), default=str),
           json.dumps(sorted((k, sorted(v) if isinstance(v, (set, frozenset)) else v) for k, v in options.items()),
                      default=str))

    def make():
        result = _generate_single_now(data, profile_name, package, contracts, **options)
        if len(result.output) != len(data):
            return result, None
        return dataclasses.replace(result, output=b""), _diff(data, result.output)

    result, runs = remembered(data, key, make)
    result = copy.deepcopy(result)
    if runs is not None:
        result.output = _apply(data, runs)
    return result


def _stage_plus(data: bytes, package, contracts: dict | None, hint: str, min_similarity: float | None,
                min_coverage: float | None, family_floor: dict[str, float] | None,
                avoid: frozenset[str]) -> GenerationResult:
    """'Stage 1+' of a gearbox, see :mod:`.stage_plus`. A file the plain Stage 1 finds tuned stays refused."""

    from . import stage_plus

    try:
        _generate_single(data, "stage1", package, contracts, hint=hint, min_similarity=min_similarity,
                         min_coverage=min_coverage, family_floor=family_floor)
    except GenerationRejected as exc:
        if exc.code in FINAL_CODES or exc.code.startswith("input_"):
            raise
    chosen = stage_plus.make(data, package, {a.split(":", 1)[1] for a in avoid if a.startswith("orig:")})
    if chosen is None:
        raise GenerationRejected("no_stage_plus", "Stage 1+ kan niet: geen echte baktune met hogere koppelgrenzen en "
                                 "sneller schakelen past volledig op dit bestand.")
    result = _by_transfer(data, stage_plus.PROFILE, package, contracts, "", None, None, None, chosen=chosen)
    result.notes.append("Stage 1+: een echte tune van een tuner voor deze bak met hogere koppelgrenzen en sneller "
                        "schakelen. Elke wijziging staat op dezelfde fabriekswaarden en is van twee kanten bevestigd."
                        + (" De gelijkenis is gemeten in en rond de aangepaste plekken, niet over het hele bestand."
                           if chosen["donor"]["around"] else ""))
    return result


def _trusted_instead(data: bytes, profile_name: str, package, contracts: dict | None,
                     result: GenerationResult) -> GenerationResult:
    """``result``, or the tune of a trusted tuner for the same software number (other versions stay to be had as
    a new version). The file was found to be an original before this."""

    from . import trusted

    chosen = trusted.instead(data, profile_name, package, result.identity.get("version_name") or "")
    if chosen is None:
        return result
    return _by_transfer(data, profile_name, package, contracts, "", None, None, None, chosen=chosen)


def _generate_single_now(data: bytes, profile_name: str, package, contracts: dict | None = None, *,
                     hint: str = "", min_similarity: float | None = None,
                     min_coverage: float | None = None,
                     family_floor: dict[str, float] | None = None,
                     avoid: frozenset[str] = frozenset()) -> GenerationResult:
    """Exact software variant first; otherwise transfer from the most similar original.
    Sources in ``avoid`` (earlier versions) are passed over."""

    classification = classify_input(data)
    if classification.kind != "raw_image":
        raise GenerationRejected(f"input_{classification.kind}", classification.message)
    base, strength = split_strength(profile_name)
    if strength == "plus":
        return _stage_plus(data, package, contracts, hint, min_similarity, min_coverage, family_floor, avoid)
    if strength:
        # Only versions tuners named this way (e.g. 'pops hard'); the learned
        # tune of the software variant mixes all strengths, so it is skipped.
        own = [v for v in known_versions(data, package)
               if v["profile"] == base and pop_strength(v["name"]) == strength
               and f"pair:{v['pair_id']}" not in avoid]
        if own:
            result = _generate_known(data, base, package, contracts, own[0]["pair_id"])
            result.profile = profile_name
            return result
        return _by_transfer(data, profile_name, package, contracts, hint, min_similarity, min_coverage, None,
                            family_floor, avoid)
    if avoid:  # a new version: the next known version of this original, if any
        for version in known_versions(data, package):
            if version["profile"] == profile_name and f"pair:{version['pair_id']}" not in avoid:
                return _generate_known(data, profile_name, package, contracts, version["pair_id"])
    else:
        known = _generate_known(data, profile_name, package, contracts)
        if known is not None:
            return _trusted_instead(data, profile_name, package, contracts, known)
    try:
        result = _generate_exact(data, profile_name, package, contracts)
        if not avoid:
            return _trusted_instead(data, profile_name, package, contracts, result)
        if source_of(result) not in avoid:
            return result
        raise GenerationRejected("version_used", "Deze tune is al een eerdere versie.")
    except GenerationRejected as exc:
        # Byte-exact proof that the file is already tuned is final. Everything
        # else (other software, moved maps, value heuristics) gets a transfer try.
        # Byte-exact or value-range proof from the recognised software variant
        # that the file is (partly) tuned is final: never transfer onto it.
        if exc.code in ("already_tuned", "partially_tuned", "other_modification_present") \
                or exc.code.startswith("input_"):
            raise
        try:
            return _by_transfer(data, profile_name, package, contracts, hint, min_similarity, min_coverage,
                                None if exc.code == "version_used" else exc, family_floor, avoid)
        except GenerationRejected:
            if exc.code in ("partially_tuned", "other_modification_present"):
                raise exc  # the exact-variant finding is the more specific reason
            raise
