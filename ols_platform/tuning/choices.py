"""Which tunings really work for this file: every candidate is tried before it is offered.

Before (3 Dec 2026) the list showed everything the library or the TEST fallback
might do, and most choices then answered 'kan niet getuned worden'. Now a
choice is only shown after the app made it for this file; the made result is
kept, so clicking it is instant."""

from __future__ import annotations

import re

from typing import Any, Callable

from .ols_versions import profile_label, split_strength
import re

TEST_SUFFIX = " (TEST)"
BURBLE_LABEL = "Burble (pops tot -15°)"


def offered(profile: str) -> bool:
    """Vmax on its own stays hidden: names of standalone Vmax examples can
    describe complete tunes. Combinations are tried and only shown when they
    can actually be made; never discard a named combination just because it
    includes both pops and Vmax."""

    parts = set(profile.partition("@")[0].split("+"))
    return parts != {"vmax"}


def pops_on_diesel(profile: str, family_key: str) -> bool:
    """Pop & Bang or Burble asked for a diesel ECU. Tuners' 'Popcorn' versions of a diesel are a changed rev
    limit, not pops (4 Dec 2026: such versions were offered as Pop & Bang for EDC16/EDC17 files); Kant-en-klaar
    already left them out."""

    from .ready_made import is_diesel

    parts = set(split_strength(profile.partition("@")[0])[0].split("+"))
    return bool(parts & {"pop_bang", "burble"}) and is_diesel(family_key)


GEARBOX = re.compile(r"(?i)\bdq ?\d{3}|\bdl ?\d{3}|\bdsg\b|[5-9]hp ?\d*|\btcu|\begs ?\d*\b|\bvgs|\bal ?\d{3}\b|"
                     r"\bvl ?\d{3}\b|getriebe|gearbox|\bdkg\b|\btemic\b|\bmm9gfh")
GEARBOX_PREFIX = "Versnellingsbak: "
ENGINE_ONLY = {"pop_bang", "burble", "vmax", "e85", "start_stop_off"}


def is_gearbox(family_key: str) -> bool:
    """The file is of a gearbox control unit (DSG DQ250/DQ500/DQ200, ZF 8HP, ...), not of an engine."""

    return bool(GEARBOX.search(family_key or ""))


def candidates(profiles: list[str], versions: list[dict], tests: list[str],
               family_key: str = "") -> list[tuple[str, str]]:
    """(profile, label) in the order they are tried: Stage 1 first, then the
    proven tunings, every separate version, and last the TEST-only ones."""

    from .app import version_choices

    proven = sorted(profiles, key=lambda p: (p != "stage1", p != "stage2"))
    out = [(p, profile_label(p)) for p in proven]
    # Stage + Vmax is tried wherever the stage is (the user, 3 Dec 2026: Stage 1 + Vmax for every
    # ECU); it stays out of the list when it cannot be made
    for stage in ("stage1", "stage2"):
        if stage in profiles and f"{stage}+vmax" not in profiles:
            out.append((f"{stage}+vmax", profile_label(f"{stage}+vmax") + TEST_SUFFIX))
    out += [(p, label) for label, p in version_choices(versions).items()]
    out += [(p, profile_label(p) + TEST_SUFFIX) for p in tests if p not in profiles]
    if is_gearbox(family_key) and "stage3" not in profiles:
        out.append(("stage3", profile_label("stage3") + TEST_SUFFIX))
    # Stage + Pop & Bang wherever the stage is (the user, 4 Dec 2026: the combinations stay next to the separate
    # tunings). After its parts, so a part that cannot be made settles the combination at once (part_failed).
    have = {p for p, _label in out}
    for stage in ("stage1", "stage2"):
        for extra in LATE_COMBINATIONS:
            name = f"{stage}+{extra}"
            if stage in profiles and name not in have:
                out.append((name, profile_label(name) + TEST_SUFFIX))
    if any(p == "pop_bang" for p, _label in out):  # Burble: the pops at -15°, right after them
        at = next(i for i, (p, _label) in enumerate(out) if p == "pop_bang") + 1
        out.insert(at, ("burble", BURBLE_LABEL))
    out = [(p, label) for p, label in out if offered(p) and not pops_on_diesel(p, family_key)]
    if is_gearbox(family_key):  # a gearbox has no pops, Vmax or E85 of its own; its choices say what they tune
        out = [(p, label if label.startswith("Versnellingsbak") else GEARBOX_PREFIX + label) for p, label in out
               if not set(split_strength(p.partition("@")[0])[0].split("+")) & ENGINE_ONLY]
    return out


def label_of(label: str, result) -> str:
    """The shown label says TEST exactly when the made tune is one."""

    test = getattr(result, "evidence_level", None) == "TEST"
    if test and not label.endswith(TEST_SUFFIX):
        return label + TEST_SUFFIX
    if not test and label.endswith(TEST_SUFFIX):  # tried as a TEST, made from a real tune after all
        return label[:-len(TEST_SUFFIX)]
    return label


LATE_COMBINATIONS = ("pop_bang",)


def part_failed(profile: str, label: str, failed) -> str | None:
    """Why a combination tried only because its stage exists cannot be made: one of its parts just failed."""

    if not label.endswith(TEST_SUFFIX) or "+" not in profile:
        return None
    for part in profile.split("+"):
        if part in failed:
            return f"{profile_label(part)} kan voor dit bestand niet gemaakt worden, de combinatie dus ook niet."
    return None


def match_text(result) -> str:
    """What stands behind a made choice: the match, or how it was found when no percentage exists."""

    from .generate import PARTIAL, UNVERIFIED, verification_of

    percent, _proof = match_info(result)
    status = verification_of(result)
    identity = getattr(result, "identity", None) or {}
    if str(identity.get("variant", "")).startswith("damos:"):
        return "NIET GEVERIFIEERD – op kaartnaam (damos)"
    if status == UNVERIFIED:
        return "NIET GEVERIFIEERD (TEST)"
    if identity.get("car_proven_exact"):  # the user, 5 Dec 2026: the tune that drove perfectly must not show less
        return "100% OP DE AUTO BEWEZEN" + (f" (voorbeeld {percent}% gelijk)" if percent is not None else "")
    if percent is None:
        return ""
    if status == PARTIAL:
        if identity.get("trusted"):
            return (f"GEDEELTELIJK {percent}% – tune van {identity['trusted']}, "
                    + ("zelfde softwarenummer" if identity.get("same_number") else "andere software"))
        return f"GEDEELTELIJK {percent}% – andere software"
    return f"match {percent}%"


def shown_label(label: str, result) -> str:
    """The choice as the desktop app lists it: like the web page, with ' (erbij)' for an addition to a tune and
    the match behind it (the user, 4 Dec 2026: 'Stage 1 – match 100%' must be visible when the file fits)."""

    identity = getattr(result, "identity", None) or {}
    text = match_text(result)
    return label + (" (erbij)" if identity.get("on_top_of") else "") + (f" – {text}" if text else "")


_IN_FILE = re.compile("([^.:]+ zit al in dit bestand [(][^)]*[)])")


def tuned_note(reasons, added: bool = False) -> str | None:
    """What to tell the user when the opened file already holds a tune (a VW Up bench read with Stage 1 in it,
    4 Dec 2026: E85 could be added, so nothing said the file was tuned). ``reasons``: why choices were refused;
    ``added``: a choice was made as an addition to the tune."""

    from .on_top import ON_TOP_TRIED, TUNE_SEEN

    reasons = [r for r in reasons if r]
    what = next((m.group(1).strip() for r in reasons for m in [_IN_FILE.search(r)] if m), None)
    if what is None and not added and not any(t in r for r in reasons for t in (TUNE_SEEN[0], ON_TOP_TRIED, "EDITED:")):
        return None
    head = f"{what}." if what else "Er zit al een tune van een tuner in dit bestand."
    return (f"{head} Dit is dus niet het fabrieksbestand. Alleen wat veilig bovenop die tune kan, staat in de "
            "lijst (met 'erbij'); voor een schone tune is het fabrieksbestand nodig.")


def edited_note(no: list[tuple[str, str]]) -> str | None:
    """When the file is already tuned: what was done to it (open the original)."""

    for _label, why in no:
        if why and why.startswith("EDITED:"):
            return why[len("EDITED:"):]
    return None


def short_reason(message: str) -> str:
    """The first sentence of a refusal, for the 'niet mogelijk' list."""

    from .on_top import ON_TOP_TRIED

    text = " ".join((message or "").removeprefix("EDITED:").split())
    if ON_TOP_TRIED + ": " in text:  # a tuned file: why the addition failed says more than the first refusal
        text = text.split(ON_TOP_TRIED + ": ", 1)[1]
        head = "Er zit al een tune in, erbij zetten kan niet: "
    else:
        head = ""
    for stop in (". ", "; ", " (bijv"):
        if stop in text:
            text = text.split(stop, 1)[0]
    return (head + text)[:200]


def refusal_summary(reasons: list[tuple[str, str]], limit: int = 3) -> str:
    """A concise explanation when none of the choices could be made."""

    visible = [(label.strip(), short_reason(why)) for label, why in reasons if why]
    if not visible:
        return "Voor dit bestand heeft de bibliotheek geen tuning die zeker gemaakt kan worden."
    lines = ["Geen tuning gemaakt. Voorbeelden van de redenen:"]
    lines.extend(f"• {label}: {why}" for label, why in visible[:limit])
    if len(visible) > limit:
        lines.append("Meer redenen staan in het diagnoselog.")
    return "\n".join(lines)


# the file itself is a tuned file (normal or bench read alike): the whole tune of a library project is in
# it. Then say so and offer nothing: a tune on top of a tune doubles it. Weaker signs ('partially_tuned',
# e.g. 1 of 40 maps; 'other_modification_present', one 8-byte piece of another tune; 'possibly_tuned')
# refuse only that tuning: often just other standard values (an Ibiza 'VR' read with such a piece still
# made good pops, 2 Dec 2026).
EDITED = ("already_tuned",)


def try_choice(make: Callable[[str], Any], profile: str) -> tuple[Any, str | None]:
    """(result, None) when the tune can be made, else (None, why not)."""

    from .generate import GenerationRejected

    try:
        return make(profile), None
    except GenerationRejected as exc:
        if exc.code in EDITED:  # the file itself is already tuned: worth saying when nothing can be made
            return None, "EDITED:" + exc.message
        return None, exc.message
    except MemoryError:
        return None, "Te weinig geheugen op de server-pc om dit nu te proberen."
    except Exception as exc:  # a bug in one tuning must not hide the others
        return None, f"Fout bij het maken: {exc}"


def tune_aware(generate: Callable[..., Any], seen: dict[str, bool]) -> Callable[[str], Any]:
    """``generate(profile, tuned=...)`` made aware of a tune in the file: once a tuning proved one (its factory
    file was found and the tune touched that tuning's maps), ``seen['tuned']`` is set, the next tunings are
    made as additions to the tune, and a TEST is refused."""

    from .generate import GenerationRejected
    from .on_top import TUNE_SEEN

    def make(profile: str):
        try:
            result = generate(profile, tuned=seen.get("tuned", False))
        except GenerationRejected as exc:
            if any(text in exc.message for text in TUNE_SEEN):
                seen["tuned"] = True
            raise
        if result.identity.get("on_top_of"):
            seen["tuned"] = True
        if seen.get("tuned") and result.evidence_level == "TEST":
            raise GenerationRejected("test_on_tuned", "Een TEST wordt niet op een al getuned bestand gezet.")
        return result

    return make


def check_all(make: Callable[[str], Any], found: list[tuple[str, str]],
              progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
    """Try every candidate. Returns {'ok': [(profile, label, result)], 'no': [(label, why)]}."""

    ok, no = [], []
    failed: set[str] = set()
    for number, (profile, label) in enumerate(found, 1):
        if progress:
            progress(number, len(found))
        why = part_failed(profile, label, failed)
        result = None
        if why is None:
            result, why = try_choice(make, profile)
        if result is not None:
            why = same_as(profile, result, {p: r for p, _l, r in ok})
            if why:
                result = None
        if result is None:
            failed.add(profile)
            no.append((label, why))
        else:
            ok.append((profile, label_of(label, result), result))
    return {"ok": ok, "no": no}


SAME_AS = {"burble": "pop_bang"}  # a choice not shown when it gives exactly the file of this other choice


def same_as(profile: str, result, made: dict[str, Any]) -> str | None:
    """Why ``result`` is not offered: the same file as another choice (Burble when the only pops example
    already is a -15° version), else None."""

    other = SAME_AS.get(profile)
    twin = made.get(other) if other else None
    if twin is None or getattr(twin, "output", None) != getattr(result, "output", b""):
        return None
    from .ols_versions import profile_label

    return (f"{profile_label(profile)} geeft precies hetzelfde bestand als {profile_label(other)}: het pops-"
            "voorbeeld is zelf al een -15°-versie. Kies Pop & Bang.")


_PLACED = re.compile(r"(\d+) van (\d+) wijzigingen geplaatst")


def match_info(result) -> tuple[int | None, str]:
    """(match %, proof) of a made tune, shown with the choice (the user, 3 Dec 2026: at least 90%,
    preferably 95-100%, and proof that the maps really are in this file)."""

    from .generate import VERIFIED, verification_of

    level = getattr(result, "evidence_level", "")
    identity = getattr(result, "identity", None) or {}
    notes = getattr(result, "notes", None) or []
    if level not in ("EXACT", "KNOWN_PAIR", "MULTI_PROJECT") and verification_of(result) != VERIFIED             and not str(identity.get("variant", "")).startswith("damos:"):
        # another software: never 100, and never more than the file is alike (the user, 5 Dec 2026)
        percent, proof = _match_info(result)
        alike = identity.get("similarity")
        cap = min(99, int(100 * alike)) if isinstance(alike, (int, float)) else 99
        other = "is een andere uitlezing van dit softwarenummer" if identity.get("same_number") else "heeft andere software"
        return (None if percent is None else min(percent, cap)), (
            f"{_trusted(identity)}{proof}; het voorbeeld {other}" if proof else proof)
    percent, proof = _match_info(result)
    return percent, _trusted(identity) + proof


def _trusted(identity: dict) -> str:
    return f"vertrouwde tuner {identity['trusted']}: " if identity.get("trusted") else ""


def _match_info(result) -> tuple[int | None, str]:
    level = getattr(result, "evidence_level", "")
    identity = getattr(result, "identity", None) or {}
    notes = getattr(result, "notes", None) or []
    if level in ("EXACT", "KNOWN_PAIR"):
        return 100, "exact deze software: een echte tune van dit origineel"
    if level == "MULTI_PROJECT":
        return 100, "deze software: geleerd uit meerdere echte tunes van precies deze software"
    if str(identity.get("variant", "")).startswith("damos:"):
        maps = len(getattr(result, "changes", None) or [])
        return None, f"op kaartnaam via de damos van deze software: {maps} kaarten gevonden en aangepast"
    if identity.get("on_top_of"):
        return 100, (f"{identity.get('added_cells')} waarden toegevoegd op plekken die de bestaande tune niet (of op "
                     "hooguit enkele cellen) veranderd had; gemaakt op het fabrieksbestand van deze software")
    placed = [(int(a), int(b)) for a, b in (m.groups() for n in notes for m in [_PLACED.search(n)] if m) if int(b)]
    if placed:
        done, total = min(placed, key=lambda x: x[0] / x[1])
        percent = int(100 * done / total)
        where = "kaartwijzigingen op identieke originele bytes / bewezen plek gevonden"
        parts = " (per onderdeel het zwakste)" if len(placed) > 1 else ""
        return percent, f"{done} van {total} {where}{parts}"
    coverage = identity.get("coverage")
    if isinstance(coverage, (int, float)):
        return int(100 * coverage), "aandeel van de voorbeeldwijzigingen dat in dit bestand gevonden is"
    return None, ""
