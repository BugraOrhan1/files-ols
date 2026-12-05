"""A tuning added to a file that is already tuned (the user, 3 Dec 2026: a car read on the bench with
Stage 1 in it must be able to get pops as well, 'op de goeie manier').

The way a tuner does it: take the factory file of this software, make the wanted tuning on that, and
put only those changes into the tuned file. That is safe exactly where the tune already in the file
left the maps of the new tuning alone; where it did not, the two tunes would be laid over each other
(the double raise the app refuses everywhere else), and nothing is made. The same rule as for joined
separate tunes holds for a few cells both set: up to PREVAIL_CELLS take the Pop & Bang value.

The factory file is a library original of the same size that differs from the file in at most
BASE_DIFFERENCE of its bytes (a tune changes kilobytes of megabytes). The new tuning must be a proven
one for that original: never a TEST on top of a tune.
"""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
from pathlib import Path
from typing import Any

from .compose import PREVAIL_CELLS, PREVAILS, changed_cells
from .maps import EMISSION_PARTS, store_root_of
from .ols_versions import profile_label, split_strength

BASE_CANDIDATES = 12      # most similar library originals compared byte for byte
BASE_SIMILARITY = 0.90    # ... of at least this fingerprint similarity
BASE_DIFFERENCE = 0.03    # share of bytes a tuned file differs from its factory file at most
PROVEN = ("KNOWN_PAIR", "DONOR_TRANSFER", "EXACT", "MULTI_PROJECT")
ADDABLE = ("pop_bang", "burble", "vmax", "launch_control", "start_stop_off", "stage1", "stage2", "e85")
ON_TOP_TRIED = "Erbij zetten op de bestaande tune kan ook niet"
# phrases of add_on_top that prove a tune is in the file: its factory file was found and the tune touched
# (or already holds) the maps of a tuning
TUNE_SEEN = ("de tune die al in het bestand zit heeft", "zit al in dit bestand (")
_BLOCK = 4096


def differing_bytes(a: bytes, b: bytes, stop_above: int) -> int:
    count = 0
    for block in range(0, len(a), _BLOCK):
        if a[block:block + _BLOCK] != b[block:block + _BLOCK]:
            count += sum(1 for x, y in zip(a[block:block + _BLOCK], b[block:block + _BLOCK]) if x != y)
            if count > stop_above:
                break
    return count


def find_base(data: bytes, package) -> dict[str, Any] | None:
    """The library original this tuned file was made from: {'data', 'sha', 'project', 'vehicle', 'differs'}."""

    from .transfer import rank_donors

    root = store_root_of(package)
    if root is None:
        return None
    limit = int(len(data) * BASE_DIFFERENCE)
    best: dict[str, Any] | None = None
    seen: set[str] = set()
    for donor in rank_donors(package, data, "", None, BASE_SIMILARITY):
        sha = donor["original_sha256"]
        if sha in seen or donor.get("size") != len(data) or donor.get("cross_size"):
            continue
        seen.add(sha)
        if len(seen) > BASE_CANDIDATES:
            break
        try:
            original = gzip.decompress((Path(root) / "originals" / f"{sha}.bin.gz").read_bytes())
        except OSError:
            continue
        if len(original) != len(data):
            continue
        differs = differing_bytes(data, original, best["differs"] if best else limit)
        if differs and differs <= limit and (best is None or differs < best["differs"]):
            best = {"data": original, "sha": sha, "differs": differs,
                    "project": donor.get("project") or sha[:12], "vehicle": donor.get("vehicle") or ""}
    return best


def addable(profile_name: str) -> bool:
    base = split_strength(profile_name.partition("@")[0])[0]
    return "+" not in base and base in ADDABLE and base not in EMISSION_PARTS


def add_on_top(data: bytes, profile_name: str, package, contracts: dict | None, refused,
               options: dict[str, Any]):
    """``profile_name`` added to the tuned file ``data``; ``refused`` is why the plain way said no."""

    from .generate import GenerationRejected, generate

    label = profile_label(split_strength(profile_name.partition("@")[0])[0])

    def no(why: str) -> GenerationRejected:
        return GenerationRejected(refused.code, f"{refused.message} {ON_TOP_TRIED}: {why}", refused.details)

    if not addable(profile_name):
        raise no(f"{label} is een combinatie of een tuning die niet los op een getuned bestand wordt gezet.")
    base = find_base(data, package)
    if base is None:
        raise no("het fabrieksbestand van deze software staat niet in de bibliotheek (geen origineel van dezelfde "
                 "grootte dat op de tune na gelijk is).")
    original = base["data"]
    try:
        extra = generate(original, profile_name, package, contracts, **dict(options, test=False))
    except GenerationRejected as exc:
        raise no(f"{label} kan voor het fabrieksbestand ({base['project']}) niet bewezen gemaakt worden: "
                 f"{exc.message}") from exc
    if extra.evidence_level not in PROVEN or len(extra.output) != len(data):
        raise no(f"{label} is voor het fabrieksbestand ({base['project']}) niet bewezen.")
    fields = [tuple(f) for f in (extra.integrity.get("checksum_correction") or {}).get("fields", [])]
    cells = {at: value for at, value in changed_cells(original, extra.output).items()
             if not any(start <= at < end for start, end in fields)}
    output = bytearray(data)
    added: list[int] = []
    present: list[int] = []
    conflicts: list[int] = []
    for at, value in cells.items():
        mine = data[at:at + len(value)]
        if mine == value:
            present.append(at)
        elif mine == original[at:at + len(value)]:
            output[at:at + len(value)] = value
            added.append(at)
        else:
            conflicts.append(at)
    wanted = extra.profile.partition("@")[0]
    settled: list[int] = []
    if conflicts and len(conflicts) <= PREVAIL_CELLS and (wanted in PREVAILS or wanted == "burble"):
        for at in conflicts:
            output[at:at + len(cells[at])] = cells[at]
        settled, conflicts = sorted(conflicts), []
    if conflicts:
        raise no(f"de tune die al in het bestand zit heeft {len(conflicts)} waarden veranderd die {label} ook zet "
                 f"(bijv. bij 0x{min(conflicts):X}). Dan zouden twee tunes over elkaar heen komen; {label} is niet "
                 "toegevoegd.")
    if not added and not settled:
        raise no(f"{label} zit al in dit bestand ({len(present)} van {len(cells)} waarden staan er al zo).")
    changed = set(added) | set(settled)
    changes = []
    for change in extra.changes:
        if any(at in changed for at in range(change["start"] - change["start"] % 2, change["end"], 2)):
            changes.append(change)
    notes = [
        f"TOEGEVOEGD AAN EEN GETUNED BESTAND: {label} is gemaakt op het fabrieksbestand van deze software "
        f"({base['vehicle'] + ', ' if base['vehicle'] else ''}project {base['project']}; uw bestand wijkt daar "
        f"{base['differs']} bytes van af: de tune die er al in zit) en alleen die wijzigingen zijn in uw bestand gezet. "
        "De bestaande tune is niet aangeraakt.",
        f"{len(added) + len(settled)} van {len(cells)} waarden van {label} toegevoegd"
        + (f"; {len(present)} stonden er al zo" if present else "")
        + f". De bestaande tune heeft de kaarten van {label} "
        + ("niet veranderd." if not settled else f"op {len(settled)} cel(len) veranderd (o.a. "
           f"{', '.join(f'0x{c:X}' for c in settled[:4])}): daar staat nu de {label}-waarde, zoals tuners meestal doen "
           "bij zo weinig cellen. Controleer die plekken in WinOLS."),
        "De samenwerking van de twee tunes is niet op een auto bewezen: eerst testen en loggen.",
    ]
    notes += [f"{label}: {note}" for note in extra.notes
              if not note.startswith(("Checksumcontrole", "EXACTE MATCH", "OVERGEZET", "GELEERD", "SAMENGESTELD"))]
    final = bytes(output)
    ranges: list[tuple[int, int]] = []  # the added cells, joined to runs
    for at in sorted(changed):
        if ranges and ranges[-1][1] >= at:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], at + len(cells[at])))
        else:
            ranges.append((at, at + len(cells[at])))
    from .generate import verification_of

    return dataclasses.replace(
        extra, output=final, input_sha256=hashlib.sha256(data).hexdigest(),
        output_sha256=hashlib.sha256(final).hexdigest(), changes=changes, allowed_ranges=ranges,
        evidence_level="COMBINED", notes=notes,
        identity=dict(extra.identity, verification=verification_of(extra), on_top_of=base["sha"], base_differs=base["differs"],
                      added_cells=len(added) + len(settled), present_cells=len(present),
                      settled_cells=len(settled),
                      part_evidence=extra.evidence_level,
                      tune_sha256=hashlib.sha256(final).hexdigest()),
        integrity={k: v for k, v in extra.integrity.items() if k != "checksum_correction"})
