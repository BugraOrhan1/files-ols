"""OFF operations reproduce an exact library version, never transfer patches.

The source author supplies the functional label. Reproduction proves bytes,
not vehicle behaviour or preservation of protections in the supplied reference.
"""

import hashlib
import re

OFF_PROFILES = {
    "adblue_off": "Diesel: AdBlue/SCR OFF",
    "dpf_off": "Diesel: DPF OFF",
    "egr_off": "Diesel: EGR OFF",
    "egr_off+dpf_off": "Diesel: DPF + EGR OFF",
    "cat_off": "Benzine: KAT OFF",
    "gpf_off": "Benzine: OPF/GPF OFF",
    "lambda_off": "Lambda OFF",
}


def unsupported_reason(profile: str) -> str | None:
    parts = {p.partition("#")[0] for p in profile.partition("@")[0].split("+")}
    if parts.intersection(OFF_PROFILES):
        return ("Niet ondersteund voor dit bestand: geen bruikbare afzonderlijke OFF-versie van exact "
                "dezelfde ingelezen bytes. Werk de bibliotheek bij. Andere software, vergelijkbare "
                "bestanden, TEST en samengestelde bytepatches worden hiervoor niet gebruikt.")
    return None


REFERENCE_PROFILES = frozenset(OFF_PROFILES) - {"lambda_off"}

_SYSTEM = r"(?:egr|agr|dpf|fap|adblue|scr|cat|kat|opf|gpf)"
_CONFLICTING_LABEL = re.compile(r"\b" + _SYSTEM + r"\s*[-:=]?\s*(?:on|aan|ein|stock|original|serie|enabled)\b|"
                                r"\b(?:no|not|geen)\s+" + _SYSTEM + r"\s*off\b", re.I)


def availability(profile, result=None, reason=None):
    """File-specific evidence, never inferred equipment or universal car support."""
    base = profile.partition("@")[0]
    if base not in OFF_PROFILES:
        return None
    found = result is not None and result.evidence_level == "EXACT_OFF_REFERENCE"
    ready = found and bool(result.integrity.get("ready_for_use"))
    return {"profile": base, "label": OFF_PROFILES[base],
            "status": "REFERENCE_AVAILABLE" if ready else "EXPORT_BLOCKED" if found else "UNSUPPORTED",
            "reference_available": found, "export_ready": ready,
            "equipment": "NOT_VERIFIED", "functional_validation": "NOT_VERIFIED",
            "reason": ("Exacte bibliotheekreferentie beschikbaar; werking en voertuiguitrusting niet gevalideerd."
                       if ready else "Exacte bibliotheekreferentie gevonden; export geblokkeerd door ECU-integriteitscontrole."
                       if found else reason or unsupported_reason(base))}


def reference_candidates(data, profile, package):
    from .exact import _index
    from .ols_versions import classify_profile

    base, _, pair_id = profile.partition("@")
    if base not in REFERENCE_PROFILES or package is None:
        return []
    sha = hashlib.sha256(data).hexdigest()
    found = {}
    for entry in _index(package).get(sha, []):
        for pair in package.load_variant(entry["variant_id"]).get("known_pairs", {}).get(base, []):
            if pair.get("original_sha256") != sha or (pair_id and pair.get("pair_id") != pair_id):
                continue
            # Old packages merged KAT/Lambda and DPF/GPF. Recheck the actual source name.
            if classify_profile(pair.get("tuned_version_name", "")) != base:
                continue
            if _CONFLICTING_LABEL.search(pair.get("tuned_version_name", "").replace("_", " ")):
                continue
            found.setdefault(pair["pair_id"], {"pair": pair, "variant_id": entry["variant_id"]})
    return sorted(found.values(), key=lambda item: item["pair"]["pair_id"])


def reference_output(data, candidate):
    """Strictly reconstruct one complete reference, checking both full hashes."""
    from .generate import GenerationRejected

    pair = candidate["pair"]
    if hashlib.sha256(data).hexdigest() != pair.get("original_sha256"):
        raise GenerationRejected("off_reference_invalid", "Het volledige origineel wijkt af van de OFF-referentie.")
    if pair.get("reference", {}).get("checksum_state") == "CHECKSUM_INVALID_IN_REFERENCE":
        raise GenerationRejected("off_reference_invalid", "De OFF-referentie is als checksum-ongeldig vastgelegd (CS-).")
    if "reference" not in pair:
        raise GenerationRejected("off_reference_metadata_missing", "Werk de bibliotheek bij: checksum- en brongegevens ontbreken in dit oude pakket.")
    fuel = str(pair["reference"].get("fuel_type", "")).casefold()
    from .ols_versions import classify_profile
    named_profile = classify_profile(pair.get("tuned_version_name", ""))
    if ((named_profile in ("cat_off", "gpf_off") and "diesel" in fuel)
            or (named_profile in ("egr_off", "dpf_off", "adblue_off", "egr_off+dpf_off")
                and any(word in fuel for word in ("benzin", "petrol", "gasoline")))):
        raise GenerationRejected("off_reference_invalid", "Brandstofsoort in het project conflicteert met de gekozen OFF-functie.")
    output = bytearray(data)
    end = 0
    try:
        edits = pair["edits"]
        if not edits:
            raise ValueError("geen wijzigingen")
        for edit in sorted(edits):
            start, old_hex, new_hex = edit[:3]
            old, new = bytes.fromhex(old_hex), bytes.fromhex(new_hex)
            if (not isinstance(start, int) or start < end or not old or len(old) != len(new)
                    or start + len(old) > len(data) or data[start:start + len(old)] != old):
                raise ValueError("ongeldige wijzigingsregio")
            output[start:start + len(new)] = new
            end = start + len(new)
    except (ValueError, TypeError, KeyError) as exc:
        raise GenerationRejected("off_reference_invalid", f"OFF-referentie beschadigd: {exc}") from exc
    if output == data or hashlib.sha256(output).hexdigest() != pair.get("tuned_sha256"):
        raise GenerationRejected("off_reference_invalid", "De gemaakte bytes zijn niet identiek aan de volledige OFF-referentie.")
    return bytes(output)


def generate_reference(data, profile, package, contracts=None, *, avoid=None, strength=None):
    from .generate import GenerationRejected, GenerationResult, _family_of, _integrity, _check_zones
    from .identity import classify_input

    if package is not None:
        classification = classify_input(data)
        if classification.kind != "raw_image":
            raise GenerationRejected(f"input_{classification.kind}", classification.message)
    if strength not in (None, 1, 1.0):
        raise GenerationRejected("unsupported_function", "Een OFF-referentie heeft geen instelbare sterkte.")
    candidates = reference_candidates(data, profile, package)
    avoid = avoid or set()
    reasons = []
    for candidate in candidates:
        pair = candidate["pair"]
        if f"tune:{pair['tuned_sha256']}" in avoid or f"pair:{pair['pair_id']}" in avoid:
            continue
        try:
            output = reference_output(data, candidate)
            from .off_scope import audit_reference
            scope = audit_reference(data, output, package)
        except GenerationRejected as exc:
            reasons.append(exc.message)
            continue
        family, variant = _family_of(package, candidate["variant_id"])
        base = profile.partition("@")[0]
        _check_zones(package.load_variant(candidate["variant_id"]), data, base, variant["variant_key"])
        changes = [{"start": e[0], "end": e[0] + len(e[1]) // 2, "kind": "known_pair",
                    "method": "exacte OFF-referentie", "label": pair["tuned_version_name"]} for e in pair["edits"]]
        return GenerationResult(
            output=output, family_key=family["family_key"], variant_key=variant["variant_key"],
            profile=base, package_id=package["package_id"], input_sha256=pair["original_sha256"],
            output_sha256=pair["tuned_sha256"], changes=changes,
            allowed_ranges=[(c["start"], c["end"]) for c in changes],
            identity={"family": family["ecu_type"], "variant": variant["variant_key"],
                      "known_pair": pair["pair_id"], "source": f"pair:{pair['pair_id']}",
                      "tune_sha256": pair["tuned_sha256"], "original_sha256_equal": True,
                      "changed_bytes": sum(a != b for a, b in zip(data, output)),
                      "off_reference": pair["reference"], "version_name": pair["tuned_version_name"],
                      "scope_audit": scope,
                      "functional_validation": "SOURCE_LABEL_NOT_INDEPENDENTLY_VALIDATED"},
            evidence_level="EXACT_OFF_REFERENCE", integrity=_integrity(family, contracts),
            notes=[f"Exacte bibliotheekversie '{pair['tuned_version_name']}' uit {pair.get('project_name', '')}.",
                   "Volledige SHA-256 van in- en uitvoer gelijk aan het bronpaar; geen patches overgezet of toegevoegd.",
                   "Alle wijzigingen komen uit de bronversie. OFF-werking, fysieke uitrusting en de toestand "
                   "van overige beveiligingen zijn niet onafhankelijk door deze software gevalideerd."])
    raise GenerationRejected("unsupported_function", "; ".join(reasons[:3]) or unsupported_reason(profile)
                             or "Geen exacte OFF-referentie.")


def verify_reference_export(result, data, package):
    """Do not trust a cached result or its self-declared evidence level."""
    from .generate import GenerationRejected

    pair_id = result.identity.get("known_pair")
    if result.evidence_level != "EXACT_OFF_REFERENCE" or not pair_id:
        raise GenerationRejected("unsupported_function", "OFF-export vereist een opnieuw gecontroleerde exacte bibliotheekreferentie.")
    candidates = reference_candidates(data, f"{result.profile}@{pair_id}", package)
    if len(candidates) != 1 or reference_output(data, candidates[0]) != result.output:
        raise GenerationRejected("unsupported_function", "De OFF-uitvoer komt niet overeen met de geselecteerde bibliotheekreferentie.")
    from .off_scope import audit_reference
    audit_reference(data, result.output, package)
