"""Transfer a known tune to a similar original ("95% match -> 100%").

When an original does not exactly match a software variant in the library,
the most similar training originals are found (same-offset sample
comparison, like WinOLS' match percentage; file-name hints such as vehicle
and ECU break ties). Every change of the donor's tune is then placed in the
new file:

1. same place, same original bytes            -> copy the donor's bytes
2. same original bytes found elsewhere        -> copy at the moved position
   (searched with the surrounding bytes as anchor)
3. same place/anchor, but different values    -> recalculate per cell with
                                                 the donor's ratio (16-bit)
4. not found                                   -> reported

Nothing is invented: every written byte is either a donor byte placed on
identical original bytes or a donor ratio applied to this file's value.
"""

from __future__ import annotations

import math
import base64
import gc
import hashlib
import re
import threading
import struct
from array import array
from collections import Counter
from pathlib import Path
from typing import Any

from . import fast_search
from .learn import _roughness, _words
from .maps import load_records, locate, store_root_of, uses_map_knowledge
from .package import ANCHOR_SIZE, FP_SAMPLES, fingerprint
from .ols_versions import pop_strength, profile_label, split_strength

DEFAULT_MIN_SIMILARITY = 0.70
CANDIDATE_FLOOR = 0.10      # below this same-offset score a donor is not even checked for shifts
MAX_SHIFT_CHECKS = 24
PRESCREEN_ANCHORS = 16      # of every donor, spread over it, looked up in the file before any full comparison
PRESCREEN_SHARE = 0.4       # share of those that must be found for a full comparison
PRESCREEN_CHECKS = 60       # donors of the same size compared in full because of it
CROSS_SIZE_CHECKS = 200     # donors of another file size (full read vs calibration-only) checked by anchors
CROSS_SIZE_PENALTY = 0.02   # in the ranking
CROSS_SIZE_RATIO = 4.0      # ... only when the sizes differ at most this factor
CROSS_SIZE_ALIGN = 0x10000  # ... and both are whole 64 KB sectors (a cut-off read is never "another form")
READ_FORM_COUNT = 5         # a size this many training originals have is a read form, whatever its alignment
CROSS_SIZE_HEADER = 0x400   # ... apart from a small tool header/trailer (e.g. 0x840010 = 8.25 MB + 16 bytes)
_RANK_CACHE: dict[tuple, list[dict[str, Any]]] = {}
DEFAULT_MIN_COVERAGE = 1.0
MAX_DONORS_TRIED = 8
BUDGET_SIZE = 0x200000     # file size the edit budget is meant for
EDIT_BUDGET = 36000        # donor changes placed per transfer at most (a large file with no good donor stays quick)
MAX_DONORS_FALLBACK = 24   # ... when none of the first ones places the whole tune
MAX_PROFILE_DONORS = 256   # discover different profiles beyond the nearest 16 donors
# Donors at least this similar count as the same software for 'already partly tuned' proof.
NEARLY_IDENTICAL = 0.95     # ranked before donors that only share their numbers
SAME_SOFTWARE_SIMILARITY = 0.999
VALUE_TOLERANCE = 0.6
ALREADY_TUNED = b"__already_tuned__"  # a recalculated cell must lie within ±60 % of the donor's original


def _words32(fp: bytes) -> array:
    values = array("I")
    values.frombytes(fp[:FP_SAMPLES * 4])
    return values


def similarity(input_fp: array, donor_fp: array) -> float:
    match = informative = 0
    for a, b in zip(input_fp, donor_fp):
        if b in (0, 0xFFFFFFFF) or b == (b & 0xFF) * 0x01010101:
            continue  # padding / uniform bytes say nothing about similarity
        informative += 1
        if a == b:
            match += 1
    return match / informative if informative else 0.0


def _uninformative(values: array) -> tuple[int, ...]:
    """Positions :func:`similarity` skips for this donor (padding / uniform bytes)."""

    return tuple(i for i, b in enumerate(values) if b in (0, 0xFFFFFFFF) or b == (b & 0xFF) * 0x01010101)


_REPEATS: dict[tuple[int, int], int] = {}


def _repeat(words: int, word: int) -> int:
    key = (words, word)
    if key not in _REPEATS:
        _REPEATS[key] = int.from_bytes(array("I", [word] * words).tobytes(), "little")
    return _REPEATS[key]


class Fingerprint:
    """A donor fingerprint prepared for :func:`fast_similarity` (exactly the
    same score as :func:`similarity`, many times faster: the words are XORed
    as one big number, skipped words are forced non-zero by a mask, and the
    equal (zero) words are counted in C)."""

    __slots__ = ("value", "words", "skip_mask", "skipped")

    def __init__(self, values: array) -> None:
        self.words = n = len(values)
        self.value = v = int.from_bytes(values.tobytes(), "little")
        # A word is skipped when its four bytes are equal (0, 0xFFFFFFFF and
        # every other uniform word): XOR with itself shifted one byte, keep
        # the three in-word byte differences and fold them onto bit 0.
        ones, low24 = _repeat(n, 1), _repeat(n, 0x00FFFFFF)
        u = (v ^ (v >> 8)) & low24
        for shift in (12, 6, 3, 2, 1):
            u |= u >> shift
        informative = u & ones
        self.skip_mask = ones ^ informative
        self.skipped = n - informative.bit_count()


def fast_similarity(input_value: int, input_words: int, donor: "Fingerprint") -> float:
    words = min(input_words, donor.words)
    diff = input_value ^ donor.value
    skip_mask, skipped = donor.skip_mask, donor.skipped
    if words < max(input_words, donor.words):  # only the words both have
        mask = (1 << (32 * words)) - 1
        diff &= mask
        if words < donor.words:
            skip_mask &= mask
            marks = array("I")
            marks.frombytes(skip_mask.to_bytes(4 * words, "little"))
            skipped = words - marks.count(0)
    counted = array("I")
    counted.frombytes((diff | skip_mask).to_bytes(4 * words, "little"))
    informative = words - skipped
    return counted.count(0) / informative if informative else 0.0


_HINT_SPLIT = re.compile(r"[^0-9A-Za-z]+")


def hint_tokens(text: str) -> set[str]:
    return {t.lower() for t in _HINT_SPLIT.split(text or "")
            if (len(t) >= 3 and not t.isdigit()) or (t.isdigit() and len(t) == 4)}


def _read_forms(package) -> set[int]:
    """Sizes that occur often enough in the package to be a read form; a
    cut-off read has a size of its own."""

    forms = getattr(package, "_read_forms", None)
    if forms is None:
        counts = Counter(e["size"] for e in package.fingerprints())
        forms = {size for size, n in counts.items() if n >= READ_FORM_COUNT}
        try:
            package._read_forms = forms
        except AttributeError:
            pass
    return forms


def sizes_compatible(a: int, b: int, forms: set[int] | frozenset[int] = frozenset()) -> bool:
    """Two reads of the same ECU in another form: at most CROSS_SIZE_RATIO
    apart and both whole 64 KB sectors (plus at most a small header) or a
    known read form. A cut-off read (e.g. 1 KB short) is never another one."""

    if a == b:
        return True
    if not a or not b or not 1 / CROSS_SIZE_RATIO <= a / b <= CROSS_SIZE_RATIO:
        return False
    return all(n % CROSS_SIZE_ALIGN <= CROSS_SIZE_HEADER or n in forms for n in (a, b))


_SEEN = threading.local()


def _found_cache(data: bytes) -> dict[bytes, bool]:
    """Per thread: snippet -> found in ``data``. Every choice of a file ranks the donors again and many
    donors share snippets; searching 8 MB once per snippet instead of per donor and per choice."""

    return _file_memo(data)["found"]


_FILE_MEMO: dict[bytes, dict[str, Any]] = {}
_FILE_MEMO_SIZE = 8


def _file_memo(data: bytes) -> dict[str, Any]:
    """What was worked out about ``data`` before: {'found', 'prescreen', 'scores'}.

    Kept per content for the last few files of the whole process, not per thread and not for one file only:
    the web server answers every choice in a thread of its own, and a file that already holds a tune is
    tried next to its factory file, turn by turn (measured 5 Dec 2026: 11 full rankings for one file)."""

    if getattr(_SEEN, "data", None) is data:
        return _SEEN.memo
    key = hashlib.sha256(data).digest()
    memo = _FILE_MEMO.get(key)
    if memo is None:
        while len(_FILE_MEMO) >= _FILE_MEMO_SIZE:
            _FILE_MEMO.pop(next(iter(_FILE_MEMO)), None)
        memo = _FILE_MEMO[key] = {"found": {}, "prescreen": None, "scores": None}
    _SEEN.data, _SEEN.memo = data, memo
    return memo


def shifted_similarity(data: bytes, anchor_blob: bytes, give_up_below: float = 0.3) -> float:
    """Fraction of the donor's anchor snippets found anywhere in ``data``.
    Stops after a quarter, spread over the whole donor, when that already
    shows the donor is unrelated (less than ``give_up_below`` found)."""

    share = fast_search.shifted_share(_file_memo(data), data, anchor_blob, give_up_below)
    if share is not None:
        return share
    snippets = [anchor_blob[i:i + ANCHOR_SIZE] for i in range(0, len(anchor_blob), ANCHOR_SIZE)]
    if not snippets:
        return 0.0
    snippets = [s for phase in range(4) for s in snippets[phase::4]]
    found = 0
    quarter = max(1, len(snippets) // 4)
    seen = _found_cache(data)
    for index, snippet in enumerate(snippets, 1):
        hit = seen.get(snippet)
        if hit is None:
            hit = seen[snippet] = not _absent(data, snippet) and snippet in data
        if hit:
            found += 1
        if index == quarter and found / quarter < give_up_below:
            return found / len(snippets)
    return found / len(snippets)


def _anchor_index(package) -> tuple[array, array, set[int]]:
    """(some 8-byte keys of every donor, where each donor's keys start, all
    different keys), built once per loaded package."""

    index = getattr(package, "_anchor_index", None)
    if index is None:
        keys, starts = array("Q"), array("L")
        for entry in package.fingerprints():
            starts.append(len(keys))
            blob = base64.b64decode(entry.get("anchors") or "")
            count = len(blob) // ANCHOR_SIZE
            chosen = {i * count // PRESCREEN_ANCHORS for i in range(PRESCREEN_ANCHORS)} if count else ()
            for i in sorted(chosen):
                keys.frombytes(blob[i * ANCHOR_SIZE + 4:i * ANCHOR_SIZE + 12])
        starts.append(len(keys))
        index = (keys, starts, set(keys))
        try:
            package._anchor_index = index
        except AttributeError:
            pass
    return index


def prescreen(package, data: bytes) -> list[float]:
    """For every fingerprint of the package: the share of its sampled anchors
    that occurs anywhere in ``data``. Looks at all donors (half a second for
    140,000), so the few that get a full comparison are the right ones and
    not the first ones of a long list."""

    held = _file_memo(data)
    memo = held["prescreen"]
    if memo is not None and memo[0] is package:
        return memo[1]
    index = _anchor_index(package)
    fast = fast_search.anchor_shares(package, data, index)
    if fast is not None:
        out = fast.tolist()
        held["prescreen"] = (package, out)
        return out
    keys, starts, wanted = index
    found: set[int] = set()
    for shift in range(8):
        words = array("Q")
        words.frombytes(data[shift:shift + (len(data) - shift) // 8 * 8])
        found |= wanted.intersection(words)
    out = []
    for i in range(len(starts) - 1):
        own = keys[starts[i]:starts[i + 1]]
        out.append(sum(k in found for k in own) / len(own) if own else 0.0)
    held["prescreen"] = (package, out)
    return out


def _print_cache(package) -> dict:
    cache = getattr(package, "_fp_cache", None)
    if cache is None:
        cache = {}
        try:
            package._fp_cache = cache  # decoded once per loaded package
        except AttributeError:
            pass
    return cache


def _donor_print(cache: dict, entry: dict[str, Any]) -> "Fingerprint":
    key = (entry["variant_id"], entry["original_sha256"])
    found = cache.get(key)
    if found is None:
        found = cache[key] = Fingerprint(_words32(base64.b64decode(entry["fp"])))
    return found


def prepare(package) -> None:
    """The indexes recognition needs once per loaded package, done ahead (the
    app runs this right after loading). The prepared fingerprints are made per
    file size on first use instead: all of them at once take gigabytes."""

    from .exact import _index

    gc.unfreeze()  # an earlier version can be cleaned up again
    package.fingerprints()
    _index(package)
    _anchor_index(package)
    _read_forms(package)
    fast_search.prepare(package)
    strength_originals(package, "pop_bang", "hard")  # pops strengths and burble versions
    from . import stage_plus, trusted

    stage_plus.examples(package)
    for profile in trusted.PROFILES:
        trusted.examples(package, profile)
    fast_search.anchor_shares(package, bytes(64), _anchor_index(package))  # makes the sorted anchor words
    # Python now and then walks through all its objects to find unused ones; with this library loaded that
    # stopped everything for 3 s, often in the middle of an upload (17 Dec 2026). The library stays: skip it.
    gc.freeze()


def rank_donors(package, data: bytes, hint: str = "", profile: str | None = None,
                min_similarity: float = DEFAULT_MIN_SIMILARITY, exclude: set[str] | None = None,
                family_floor: dict[str, float] | None = None) -> list[dict[str, Any]]:
    """Cached front for :func:`_rank_donors` (the app asks twice per file)."""

    key = (package.package_id, hashlib.sha256(data).digest(), hint, profile, min_similarity,
           frozenset(exclude or ()), tuple(sorted((family_floor or {}).items())))
    cached = _RANK_CACHE.get(key)
    if cached is None:
        cached = _rank_donors(package, data, hint, profile, min_similarity, exclude, family_floor)
        if len(_RANK_CACHE) > 16:
            _RANK_CACHE.clear()
        _RANK_CACHE[key] = cached
    return [dict(d) for d in cached]


_DONOR_TOKENS: dict[str, frozenset[str]] = {}


def _donor_tokens(entry: dict[str, Any]) -> frozenset[str]:
    """The words of a donor's vehicle, ECU and project name (asked for every donor with every choice)."""

    text = " ".join((entry.get("vehicle", ""), entry.get("ecu", ""), entry.get("project", "")))
    found = _DONOR_TOKENS.get(text)
    if found is None:
        if len(_DONOR_TOKENS) > 400000:
            _DONOR_TOKENS.clear()
        found = _DONOR_TOKENS[text] = frozenset(hint_tokens(text))
    return found


def _that_matter(prints, numbers, known, shares, size: int, forms: set[int], min_similarity: float,
                 entries: list[dict[str, Any]]) -> list[int]:
    """Of ``numbers``: the donors :func:`_rank_donors` can still list. It sorts them and looks at the best few
    of each kind only; a donor that cannot reach those places even with every hint word (worth 0.1) is left
    out here, so thousands of them are not handled one by one."""

    np = fast_search.np
    sizes, score, share, anchored = prints.sizes[numbers], known[numbers], shares[numbers], prints.has_anchors[numbers]
    same = sizes == size
    keep = same & (score >= min_similarity)
    # the best by shared anchors (the order of ``promising``; equal shares stay together, their order is settled later)
    sharing = same & (score < min_similarity) & (share >= PRESCREEN_SHARE)
    keep |= sharing & (share >= _nth_largest(share[sharing], PRESCREEN_CHECKS))
    # the first to be checked for shifts
    close = same & (score < min_similarity) & (score >= CANDIDATE_FLOOR)
    keep |= close & (score + 0.1 + 1e-9 >= _nth_largest(score[close & anchored], MAX_SHIFT_CHECKS))
    # other read forms
    expected = np.minimum(1.0, size / np.maximum(1, sizes))
    fits = np.isin(sizes, [s for s in np.unique(sizes).tolist() if s != size and sizes_compatible(s, size, forms)])
    other = ~same & anchored & fits & (share >= PRESCREEN_SHARE * expected)
    reach = np.minimum(1.0, share / expected)
    keep |= other & (reach + 0.1 + 1e-9 >= _nth_largest(reach[other], CROSS_SIZE_CHECKS))
    return numbers[keep].tolist()


def _nth_largest(values, n: int) -> float:
    if len(values) <= n:
        return -1.0
    return float(fast_search.np.partition(values, len(values) - n)[len(values) - n])


def _rank_donors(package, data: bytes, hint: str = "", profile: str | None = None,
                 min_similarity: float = DEFAULT_MIN_SIMILARITY, exclude: set[str] | None = None,
                 family_floor: dict[str, float] | None = None) -> list[dict[str, Any]]:
    """Training originals ordered by similarity to ``data``.

    Donors of the same size are compared at the same offsets first; donors of
    another size (other read form of the same ECU) by their anchor snippets.

    Score = max(same-offset sample match, share of anchor snippets found
    anywhere in the file); the second catches moved maps and inserted code."""

    input_fp = _words32(fingerprint(data))
    input_value, input_words = int.from_bytes(input_fp.tobytes(), "little"), len(input_fp)
    tokens = hint_tokens(hint)
    stage1 = []
    cache = _print_cache(package)
    exclude = exclude or set()
    cross_size = []
    promising = []
    forms = _read_forms(package)
    shares = prescreen(package, data)
    held = _file_memo(data)
    if held["scores"] is None or held["scores"][0] is not package:
        held["scores"] = (package, {}, fast_search.same_offset_scores(package, len(data), input_fp.tobytes()))
    scores, known = held["scores"][1:]  # same-offset score per donor: the same for every choice of this file
    entries = package.fingerprints()
    if known is None:
        numbers = range(len(entries))
    else:  # the donors that can end up in the list; all others are dropped below anyway
        needed = fast_search.np.asarray(shares) >= PRESCREEN_SHARE * fast_search.np.minimum(
            1.0, len(data) / fast_search.np.maximum(1, fast_search.originals(package).sizes))
        numbers = fast_search.np.flatnonzero(needed | (known >= min(CANDIDATE_FLOOR, min_similarity)))
        if exclude or profile:
            numbers = fast_search.np.array(
                [n for n in numbers.tolist() if entries[n]["original_sha256"] not in exclude
                 and (not profile or profile in entries[n].get("profiles", []))], dtype=fast_search.np.int64)
        numbers = _that_matter(fast_search.originals(package), numbers, known, fast_search.np.asarray(shares),
                               len(data), forms, min_similarity, entries)
    for number in numbers:
        entry, share = entries[number], shares[number]
        if entry["original_sha256"] in exclude:
            continue
        if profile and profile not in entry.get("profiles", []):
            continue
        if entry["size"] != len(data):
            # Same ECU read in another form (e.g. full flash vs calibration
            # only, or another dump size). Same-offset sampling says nothing
            # here; the donor's anchor snippets are searched anywhere instead.
            expected = min(1.0, len(data) / entry["size"]) if entry["size"] else 1.0
            if entry.get("anchors") and share >= PRESCREEN_SHARE * expected and sizes_compatible(entry["size"], len(data), forms):
                cross_size.append((min(1.0, share / expected), len(tokens & _donor_tokens(entry)) if tokens else 0,
                                   entry))
            continue
        score = scores.get(id(entry)) if known is None else float(known[number])
        if score is None:
            score = scores[id(entry)] = fast_similarity(input_value, input_words, _donor_print(cache, entry))
        stage1.append((score, len(tokens & _donor_tokens(entry)) if tokens else 0, entry))
        if score < min_similarity and share >= PRESCREEN_SHARE:
            promising.append((-share, -score, entry["original_sha256"], id(entry)))
    stage1.sort(key=lambda item: (-(item[0] + 0.02 * min(item[1], 5)), item[2]["original_sha256"]))
    ranked = []
    checks = 0
    promising = {item[3] for item in sorted(promising)[:PRESCREEN_CHECKS]}

    def required_similarity(entry):
        family = entry.get("family_key", "")
        learned = family_floor or {}
        profile_min = learned.get(f"{family}::{profile}", 0.0) if profile else 0.0
        return max(min_similarity, learned.get(family, 0.0), profile_min)

    for score, overlap, entry in stage1:
        best = score
        if score < min_similarity and score >= CANDIDATE_FLOOR and checks < MAX_SHIFT_CHECKS and entry.get("anchors"):
            checks += 1
            best = max(score, shifted_similarity(data, base64.b64decode(entry["anchors"])))
        elif id(entry) in promising:
            best = max(score, shifted_similarity(data, base64.b64decode(entry["anchors"])))
        floor = required_similarity(entry)
        if best >= floor:
            ranked.append(dict(entry, similarity=best, same_offset_similarity=score, hint_overlap=overlap))
    cross_size.sort(key=lambda item: (-item[0] - 0.02 * min(item[1], 5), abs(item[2]["size"] - len(data)),
                                      item[2]["original_sha256"]))
    for _share, overlap, entry in cross_size[:CROSS_SIZE_CHECKS]:
        larger = entry["size"] > len(data)
        anchors_blob = base64.b64decode(entry["anchors"])
        floor = required_similarity(entry)
        # a larger read can hold at most len(data)/size of its anchors here
        best = shifted_similarity(data, anchors_blob, 0.3 * len(data) / entry["size"] if larger else 0.3)
        if best >= floor:
            ranked.append(dict(entry, similarity=best, same_offset_similarity=0.0, hint_overlap=overlap,
                               cross_size=True))
        elif larger:
            # A larger read (e.g. 8 MB full flash vs a 6 MB read) can at most
            # hold len(data)/size of its anchors in this file. Measured on the
            # part that can be present, it may still be the same software;
            # such a donor is only used when every change lands on identical
            # original bytes (see transfer()).
            contained = min(1.0, best / (len(data) / entry["size"]))
            if contained >= floor:
                ranked.append(dict(entry, similarity=contained, same_offset_similarity=0.0,
                                   hint_overlap=overlap, cross_size=True, exact_required=True,
                                   raw_similarity=best))
    # Same software, other read form or other hardware number: the
    # reference's software number(s) occur literally in this file (and for
    # "full" also every hardware token). Whole-image similarity says little
    # here (a 4 MB OBD read vs a 5.5 MB bench read share few same-offset
    # bytes; 80A907559B and 8W0907559G carry the same software 031471), so
    # such a donor is tried regardless of its score; transfer() then only
    # accepts it when every change lands on identical original bytes.
    confirmed = _identity_confirmed_variants(package, data)
    if confirmed:
        listed = {e["original_sha256"]: e for e in ranked}
        for entry in package.fingerprints():
            if entry["variant_id"] not in confirmed or entry["original_sha256"] in exclude:
                continue
            if profile and profile not in entry.get("profiles", []):
                continue
            level = confirmed[entry["variant_id"]]
            if entry["original_sha256"] in listed:
                listed[entry["original_sha256"]]["identity_confirmed"] = level
                continue
            if not sizes_compatible(entry["size"], len(data), forms):
                continue  # a cut-off read is never "another read form"
            score = 0.0
            if entry.get("anchors"):
                score = shifted_similarity(data, base64.b64decode(entry["anchors"]))
            item = dict(entry, similarity=score, same_offset_similarity=0.0, hint_overlap=0,
                        identity_confirmed=level, exact_required=True, cross_size=entry["size"] != len(data))
            ranked.append(item)
            listed[entry["original_sha256"]] = item
    # A nearly identical image is better evidence than equal numbers in an
    # otherwise different one (measured on hidden tunes).
    # Same read form before another one; a part of a larger read comes last.
    # A nearly identical image of the same size decides first: only there is
    # 'already partly tuned' proof, not a suspicion (see transfer()).
    def order(e: dict[str, Any]) -> tuple:
        partial = bool(e.get("exact_required")) and not e.get("identity_confirmed")
        other_form = CROSS_SIZE_PENALTY if e.get("cross_size") else 0.0
        close = e["similarity"] >= NEARLY_IDENTICAL and not partial
        return (0 if close and not e.get("cross_size") else 1 if close else 2,
                _IDENTITY_ORDER.get(e.get("identity_confirmed"), 2), partial,
                other_form - (e["similarity"] + 0.004 * min(e["hint_overlap"], 5)), e["original_sha256"])

    ranked.sort(key=order)
    return ranked


IDENTITY_SW_FIELDS = ("sw_number", "sw_version")
_IDENTITY_ORDER = {"full": 0, "software": 1}


def _identity_confirmed_variants(package, data: bytes) -> dict[str, str]:
    """Variants whose software is present in ``data`` (found as whole numbers,
    see :func:`token_in`):

    ``full``      every identification token (>= 2, one a software number)
    ``software``  every software-number token, but another hardware number
                  (same software on other hardware, e.g. 80A907559B vs
                  8W0907559G both with software 031471)
    """

    from .identity import library_key, remembered

    return dict(remembered(data, ("confirmed_variants", *library_key(package)),
                           lambda: _identity_confirmed_now(package, data)))


def _identity_confirmed_now(package, data: bytes) -> dict[str, str]:
    from .identity import _useful, token_in

    out: dict[str, str] = {}
    cache: dict[str, bool] = {}

    def present(token: str) -> bool:
        if token not in cache:
            cache[token] = token_in(token, data)
        return cache[token]

    for _family, variant in fast_search.touched_variants(package, data):
        identity = {k: [t for t in v if _useful(t)] for k, v in (variant.get("identity") or {}).items()}
        sw_tokens = {t for f in IDENTITY_SW_FIELDS for t in identity.get(f, [])}
        if not sw_tokens or not all(present(t) for t in sw_tokens):
            continue
        tokens = {t for v in identity.values() for t in v}
        out[variant["variant_id"]] = "full" if len(tokens) >= 2 and all(present(t) for t in tokens) else "software"
    return out


def transfer_profiles(package, data: bytes, hint: str = "", min_similarity: float = DEFAULT_MIN_SIMILARITY,
                      family_floor: dict[str, float] | None = None) -> tuple[list[str], list[dict[str, Any]]]:
    # Many near-identical Stage 1 donors can occupy the first 16 places and
    # hide a different profile that belongs to another eligible donor. Looking
    # farther only nominates profiles: the profile-specific transfer still
    # ranks its own donors and applies all identity and placement checks.
    ranked = rank_donors(package, data, hint, None, min_similarity, None, family_floor)
    donors = ranked[:MAX_PROFILE_DONORS]
    profiles: list[str] = []
    seen: set[str] = set()
    for donor in donors:
        for profile in donor.get("profiles", []):
            if profile not in seen:
                seen.add(profile)
                profiles.append(profile)
    return profiles, donors




def _absent(data: bytes, pattern: bytes) -> bool:
    """True when ``pattern`` certainly does not occur in ``data``.

    Every occurrence of a pattern of 11+ bytes holds an 8-byte word that
    starts at a multiple of 4 in ``data``; when none of the four candidate
    words is in the file's word set, there is no occurrence. One set lookup
    instead of searching megabytes (thousands of searches per donor)."""

    if len(pattern) < 11 or len(data) < 0x10000:
        return False
    memo = _file_memo(data)  # per file content, for the last few files: a tuned file and its factory file alternate
    words = memo.get("words")
    if words is None:
        words = memo["words"] = _aligned_words(data)
    return _absent_in(words, pattern)


def _aligned_words(data: bytes) -> set[int]:
    """Every 8-byte word of ``data`` that starts at a multiple of 4."""

    words: set[int] = set()
    for start in (0, 4):
        run = array("Q")
        run.frombytes(data[start:start + (len(data) - start) // 8 * 8])
        words.update(run)
    return words


def _absent_in(words: set[int], pattern: bytes) -> bool:
    """True when ``pattern`` (11+ bytes) cannot stand in the file whose aligned words are ``words``.

    An occurrence at p puts every window of the pattern that starts at a multiple of 4 in the file in the
    set. So for each of the four alignments of p, all its windows must be there; one missing rules it out.
    (Looking at the first window only left 150,000 full searches of 4 MB for one TEST, 5 Dec 2026.)"""

    view, last = memoryview(pattern), len(pattern) - 8
    for first in range(4):
        j = first
        while j <= last:
            if int.from_bytes(view[j:j + 8], "little") not in words:
                break
            j += 4
        else:
            return False
    return True


WORD_HITS = 48  # a word that stands in more places than this (fills, zeros) is not used to look a pattern up


def _word_places(data: bytes) -> tuple[dict[int, int], dict[int, list[int]]]:
    """Where every 8-byte word that starts at a multiple of 4 stands: its first place, and the further places
    of a word that stands more than once (at most WORD_HITS + 1 of them). Made once per file."""

    memo = _file_memo(data)
    places = memo.get("places")
    if places is None:
        first: dict[int, int] = {}
        more: dict[int, list[int]] = {}
        for start in (0, 4):
            run = array("Q")
            run.frombytes(data[start:start + (len(data) - start) // 8 * 8])
            position = start
            for word in run:
                if word in first:
                    rest = more.get(word)
                    if rest is None:
                        more[word] = [position]
                    elif len(rest) <= WORD_HITS:
                        rest.append(position)
                else:
                    first[word] = position
                position += 8
        places = memo["places"] = (first, more)
    return places


def _occurrences(data: bytes, pattern: bytes) -> list[int] | None:
    """Every place ``pattern`` (11+ bytes) stands in ``data``, in order, without searching the file; None
    when that cannot be told this way (every word of the pattern is a common one: the caller searches).

    An occurrence at p holds, for the alignment of p, each window of the pattern at a multiple of 4 in the
    file. Per alignment the rarest such window gives the few places to compare."""

    first, more = _word_places(data)
    view, last, size = memoryview(pattern), len(pattern) - 8, len(pattern)
    hits: list[int] = []
    for lead in range(4):
        best: tuple[int, int, int] | None = None  # (count, offset in the pattern, word)
        j = lead
        while j <= last:
            word = int.from_bytes(view[j:j + 8], "little")
            if word not in first:
                best = (0, j, word)
                break
            count = 1 + len(more.get(word, ()))
            if best is None or count < best[0]:
                best = (count, j, word)
                if count == 1:
                    break
            j += 4
        if best is None or best[0] == 0:
            continue
        count, j, word = best
        if count > WORD_HITS:
            return None
        for position in (first[word], *more.get(word, ())):
            at = position - j
            if at >= 0 and at % 4 == (4 - lead) % 4 and data[at:at + size] == pattern:
                hits.append(at)
    hits.sort()
    return hits


def _unique(data: bytes, pattern: bytes, near: int | None = None) -> int | None:
    if len(pattern) < 8 or _absent(data, pattern):
        return None
    hits = _occurrences(data, pattern) if len(pattern) >= 11 and len(data) >= 0x10000 else None
    if hits is None:  # short pattern, small file or common words only: search the file
        first = data.find(pattern)
        if first < 0:
            return None
        if data.find(pattern, first + 1) < 0:
            return first
        if near is None:
            return None
        hits = []
        pos = first
        while pos >= 0 and len(hits) < 50:
            hits.append(pos)
            pos = data.find(pattern, pos + 1)
    if not hits:
        return None
    if len(hits) == 1:
        return hits[0]
    if near is None:
        return None
    # several hits: accept the one closest to the expected place if it is clearly closest
    hits = hits[:50]
    hits.sort(key=lambda p: abs(p - near))
    if abs(hits[0] - near) * 4 >= abs(hits[1] - near):
        return None
    return hits[0]


def _endian(orig: bytes) -> str:
    rough = {e: _roughness(_words(orig, e)) for e in ("little", "big")}
    return min(rough, key=lambda e: (rough[e], e))


def _recalculate(current: bytes, orig: bytes, tuned: bytes, width: int = 0) -> bytes | None:
    """Apply the donor's per-cell change to this file's own values.
    ``width`` 1 forces byte cells (known from a map definition)."""

    if len(current) != len(orig):
        return None
    if width == 1 or len(orig) % 2:
        cells = [(c, o, t) for c, o, t in zip(current, orig, tuned)]
        out = bytearray()
        for c, o, t in cells:
            if o == t:
                out.append(c)
                continue
            if abs(c - o) > max(VALUE_TOLERANCE * o, 8):
                return None
            out.append(max(0, min(255, round(c * t / o) if o else c + (t - o))))
        return bytes(out)
    endian = _endian(orig)
    fmt = "<" if endian == "little" else ">"
    count = len(orig) // 2
    cur_v = struct.unpack(f"{fmt}{count}H", current)
    org_v = struct.unpack(f"{fmt}{count}H", orig)
    tun_v = struct.unpack(f"{fmt}{count}H", tuned)
    # Already tuned? Cells that the tune changes clearly lie closer to the
    # donor's tuned values than to its originals -> never tune twice.
    decisive = tuned_like = 0
    for c, o, t in zip(cur_v, org_v, tun_v):
        if o != t and abs(t - o) >= 0.05 * max(o, 1):
            decisive += 1
            if abs(c - t) * 2 < abs(c - o):  # clearly closer to the tuned value
                tuned_like += 1
    if decisive >= 3 and tuned_like / decisive > 0.5:
        return ALREADY_TUNED
    out = []
    for c, o, t in zip(cur_v, org_v, tun_v):
        if o == t:
            out.append(c)
            continue
        if abs(c - o) > max(VALUE_TOLERANCE * o, 16):
            return None
        new = round(c * t / o) if o else c + (t - o)
        out.append(max(0, min(0xFFFF, new)))
    return struct.pack(f"{fmt}{count}H", *out)


FIXED_BYTE_STEP = 24       # a byte cell of the same kind of table lies this close to the donor's (signed)


def _fixed_value(current: bytes, orig: bytes, tuned: bytes) -> bytes | None:
    """The donor set every changed cell to one value (e.g. the ignition on overrun to -15° in a pops
    tune): that is a setting, not a ratio, so the same value here. Only when this file's cells are the
    same kind of table as the donor's original (each cell close to it); unchanged cells stay."""

    if len(current) != len(orig) or len(orig) != len(tuned) or len(orig) < 2 or orig == tuned:
        return None
    for width in (1, 2):
        if len(tuned) % width:
            continue
        changed = [tuned[i:i + width] for i in range(0, len(tuned), width) if orig[i:i + width] != tuned[i:i + width]]
        if len(changed) >= 2 and len(set(changed)) == 1:  # several changed cells, all set to one value
            break
    else:
        return None
    if width == 1:
        for c, o in zip(current, orig):
            if abs((c - o + 128) % 256 - 128) > FIXED_BYTE_STEP:
                return None
    else:
        fmt = "<" if _endian(orig) == "little" else ">"
        count = len(orig) // 2
        for c, o in zip(struct.unpack(f"{fmt}{count}H", current), struct.unpack(f"{fmt}{count}H", orig)):
            if abs(c - o) > max(VALUE_TOLERANCE * o, 16):
                return None
    out = bytearray(current)
    for i in range(0, len(orig), width):
        if orig[i:i + width] != tuned[i:i + width]:
            out[i:i + width] = tuned[i:i + width]
    return bytes(out)


def _context_ok(data: bytes, offset: int, expected: bytes) -> bool:
    if not expected or offset < 0:
        return False
    actual = data[offset:offset + len(expected)]
    if len(actual) != len(expected):
        return False
    return sum(1 for a, b in zip(actual, expected) if a == b) >= 0.75 * len(expected)


def _is_table(window: bytes) -> bool:
    """True when the bytes around an edit look like a smooth 16-bit table."""

    if len(window) < 12:
        return False
    return min(_roughness(_words(window, e)) for e in ("little", "big")) <= 0.25


VOTE_CHUNK, VOTE_STEP = 8, 4  # pieces of an edit's donor surroundings searched in this file
VOTE_WINDOW = 0x40000         # ... this far around where its placed neighbours put it
VOTE_HITS = 4                 # a piece found more often than this says nothing
VOTE_GAP = 0x400              # changes this close together belong to one map (one shift) ...
VOTE_WHOLE = 64               # ... but a change this long is a whole table (row) of its own
VOTE_MIN, VOTE_LEAD = 3, 2.0  # pieces agreeing on a shift, and how far ahead of the next shift
VOTE_BUDGET = 20000           # searches per transfer at most (a file with no good donor stays quick)


def _try_shift(data: bytes, group: list[dict[str, Any]], delta: int, taken: list[tuple[int, int]]):
    """[(item, offset, new bytes or None when already tuned, how)] for a group at ``delta``; "taken" when a
    change there overlaps one placed already (e.g. an earlier copy of the table); None when a change does
    not fit there (outside the file or failing the cell checks)."""

    out = []
    for item in group:
        start, size, orig, tuned = item["start"], item["length"], item["orig"], item["tuned"]
        offset = start + delta
        if offset < 0 or offset + size > len(data):
            return None
        if any(offset < e and s < offset + size for s, e in taken):
            return "taken"
        current = data[offset:offset + size]
        if current == tuned:
            out.append((item, offset, None, "aanwezig"))
            continue
        if current == orig:
            out.append((item, offset, tuned, "verschoven"))
            continue
        table = size >= 4 or _is_table(item["before"] + orig + item["after"])
        new = _recalculate(current, orig, tuned) if table and size >= 2 else None
        if new is ALREADY_TUNED:
            out.append((item, offset, None, "aanwezig"))
            continue
        if new is not None:
            out.append((item, offset, new, "omgerekend"))
            continue
        new = _fixed_value(current, orig, tuned)
        if new is None:
            return None
        out.append((item, offset, new, "vaste waarde"))
    return out


try:  # optional: with numpy the pieces are looked up in a sorted table of the file instead of searched
    import numpy as _np
except Exception:  # noqa: BLE001 - not installed, or it does not load on this PC: the search below still works
    _np = None

TABLE_COST = 1200      # a table of a file costs about as much as one search per this many bytes of it (measured)
TABLE_RUN = 4096       # a piece that stands more often than this in the file is searched in its window
TABLES_KEPT = 2        # about 12 bytes per byte of the file each
_TABLED: list[dict[str, Any]] = []


def _word_table(data: bytes):
    """Every 8-byte piece of ``data`` (at every place) sorted, and where each stands; equal pieces in order
    of place."""

    count = len(data) - 7
    words = _np.empty(count, dtype=_np.uint64)
    for lead in range(8):
        words[lead::8] = _np.frombuffer(data, dtype="<u8", offset=lead, count=(len(data) - lead) // 8)
    order = _np.argsort(words, kind="stable")
    return words[order], order.astype(_np.uint32)


def _window_places(data: bytes, chunk: bytes, lo: int, hi: int) -> list[int]:
    """The first places (at most VOTE_HITS + 1, in order) where the 8-byte ``chunk`` stands in data[lo:hi].
    The same answer as searching; a file that is asked often gets a table (measured 5 Dec 2026: 20,000
    pieces in a 4 MB file 6.0 s searched, 1.1 s with the table)."""

    memo = _file_memo(data)
    table = memo.get("table")
    if table is None and _np is not None and len(chunk) == 8 and len(data) >= 4096:
        memo["searches"] = asked = memo.get("searches", 0) + 1
        if asked * TABLE_COST >= len(data):
            table = memo["table"] = _word_table(data)
            _TABLED.append(memo)
            while len(_TABLED) > TABLES_KEPT:
                _TABLED.pop(0).pop("table", None)
    if table is not None:
        words, order = table
        key = _np.uint64(int.from_bytes(chunk, "little"))
        first, after = int(words.searchsorted(key, "left")), int(words.searchsorted(key, "right"))
        if after - first <= TABLE_RUN:
            return [at for at in order[first:after].tolist() if lo <= at <= hi - 8][:VOTE_HITS + 1]
    found, pos = [], data.find(chunk, lo, hi)
    while pos != -1 and len(found) <= VOTE_HITS:
        found.append(pos)
        pos = data.find(chunk, pos + 1, hi)
    return found


def _place_by_votes(data: bytes, output: bytearray, placed: list[dict[str, Any]], items: list[dict[str, Any]],
                    taken: list[tuple[int, int]], present: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Third pass: a map that moved within its block (other software puts other data in between). Every
    8-byte piece of the donor's bytes of a map and around its changes that occurs at most a few times near
    the placed neighbours votes for a shift; the changes of one map must agree on one clear winner. There
    every cell gets the same checks as elsewhere (identical, recalculated within tolerance, or a fixed
    setting of the same kind of table). Equal winners are taken only when every one of them passes those
    checks (copies of one table); then the free one with the most votes, the most bytes like the donor's
    original and the nearest. Returns the changes still not placed."""

    shifts = sorted((p["donor_start"], p["start"] - p["donor_start"]) for p in placed)
    if not shifts:
        return items
    groups: list[list[dict[str, Any]]] = []
    for item in sorted(items, key=lambda m: m["start"]):
        whole = item["length"] >= VOTE_WHOLE or (groups and groups[-1][-1]["length"] >= VOTE_WHOLE)
        if groups and not whole and item["start"] - (groups[-1][-1]["start"] + groups[-1][-1]["length"]) <= VOTE_GAP:
            groups[-1].append(item)
        else:
            groups.append([item])
    still: list[dict[str, Any]] = []
    budget = [VOTE_BUDGET]

    def vote(group: list[dict[str, Any]]) -> bool:
        """Place one group at its winning shift; False (nothing written) when there is no clear one."""

        if budget[0] <= 0:
            return False
        start0 = group[0]["start"]
        near = [d for s, d in shifts if s <= start0][-1:] or [shifts[0][1]]
        lo, hi = max(0, start0 + near[0] - VOTE_WINDOW), min(len(data), start0 + near[0] + VOTE_WINDOW)
        votes: Counter = Counter()
        for item in group:
            size = item["length"]
            for ctx, base in ((item["before"], -len(item["before"])), (item["orig"], 0), (item["after"], size)):
                for k in range(0, len(ctx) - VOTE_CHUNK + 1, VOTE_STEP):
                    chunk = ctx[k:k + VOTE_CHUNK]
                    if len(set(chunk)) <= 2:
                        continue  # zeros and fills are everywhere
                    budget[0] -= 1
                    found = _window_places(data, chunk, lo, hi)
                    if 0 < len(found) <= VOTE_HITS:
                        for at in found:
                            votes[at - base - k - item["start"]] += 1
        ranked = votes.most_common()
        if not ranked or ranked[0][1] < VOTE_MIN:
            return False
        rivals = [d for d, n in ranked if n * VOTE_LEAD > ranked[0][1]]  # the winner and every close one
        tries = [(d, _try_shift(data, group, d, taken)) for d in rivals]
        if any(found is None for _d, found in tries):
            return False  # no clear winner, or a close rival that is no copy of this table
        free = [(d, found) for d, found in tries if found != "taken"]
        if not free:
            # Every copy of this table here is taken: this file has fewer copies than the donor. When a
            # copy already holds exactly what this change would write, the change is done there.
            for d in rivals:
                again = _try_shift(data, group, d, [])
                if again not in (None, "taken") and all(
                        new is not None and bytes(output[off:off + len(new)]) == new for _i, off, new, _h in again):
                    for item, offset, new, _how in again:
                        placed.append({"start": offset, "end": offset + len(new), "donor_start": item["start"],
                                       "how": "kopie al gezet", "changed_bytes": 0})
                    return True
            return False

        def same_bytes(d: int) -> int:
            return sum(a == b for item in group
                       for a, b in zip(data[item["start"] + d:item["start"] + d + item["length"]], item["orig"]))

        # most votes, then the copy most like the donor's original, then the nearest
        _delta, found = min(free, key=lambda t: (-votes[t[0]], -same_bytes(t[0]), abs(t[0] - near[0])))
        for item, offset, new, _how in found:
            size = item["length"]
            if new is None:
                present.append({"start": offset, "length": size, "donor_start": item["start"]})
                continue
            current = data[offset:offset + size]
            output[offset:offset + size] = new
            taken.append((offset, offset + size))
            placed.append({"start": offset, "end": offset + size, "donor_start": item["start"], "how": _how,
                           "changed_bytes": sum(1 for a, b in zip(new, current) if a != b)})
        return True

    for group in groups:
        if vote(group):
            continue
        # changes that cannot agree on one shift (e.g. copies of a table, further apart here): each on its own
        for item in group:
            if len(group) == 1 or not vote([item]):
                still.append(item)
    return still


def place_edits(data: bytes, edits: list[list[Any]], exact_only: bool = False, wider: bool = True,
                ) -> tuple[bytearray, list[dict[str, Any]], list[dict[str, Any]]]:
    """Place every donor edit in ``data``. Returns output, placed, missing.

    ``wider`` (False for tunes that switch off emission systems: those are never made better) allows
    fixed settings and maps found by voting (see ``_fixed_value``, ``_place_by_votes``)."""

    output = bytearray(data)
    used = bytearray(len(data))  # bytes a change of the donor was placed on (or found present at)
    placed: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    present: list[dict[str, Any]] = []
    shift = 0
    for edit in edits:
        start, orig_hex, tuned_hex = edit[0], edit[1], edit[2]
        before = bytes.fromhex(edit[3]) if len(edit) > 3 else b""
        after = bytes.fromhex(edit[4]) if len(edit) > 4 else b""
        orig, tuned = bytes.fromhex(orig_hex), bytes.fromhex(tuned_hex)
        # Align multi-byte edits to whole 16-bit cells (the last cell's high
        # byte often stays unchanged, which makes the edit odd-sized).
        if len(orig) >= 3 and len(orig) % 2:
            if start % 2 and before:
                start, orig, tuned, before = start - 1, before[-1:] + orig, before[-1:] + tuned, before[:-1]
            elif after:
                orig, tuned, after = orig + after[:1], tuned + after[:1], after[1:]
        size = len(orig)
        result = None
        # 1. same shift as the previous edit (or same place) with identical bytes;
        #    short edits also need matching surroundings, a single equal byte proves nothing
        for offset in dict.fromkeys((start + shift, start)):
            if 0 <= offset and data[offset:offset + size] == orig:
                if size < 8 and not (_context_ok(data, offset - len(before), before)
                                     or _context_ok(data, offset + size, after)):
                    continue
                result = ("zelfde plek" if offset == start else "verschoven", offset, tuned)
                break
        # 2. identical bytes found elsewhere, anchored by context
        if result is None:
            patterns = ((before + orig + after, len(before)),) if exact_only else (
                (before + orig + after, len(before)), (before + orig, len(before)), (orig + after, 0), (orig, 0))
            if _absent(data, orig) if size >= 11 else (size >= 8 and orig not in data):
                patterns = ()  # every pattern contains these bytes: one search instead of four
            for pattern, lead in patterns:
                found = _unique(data, pattern, start + shift)
                if found is not None:
                    result = ("verschoven", found + lead, tuned)
                    break
        # 3. same layout, other values: recalculate
        if result is None and not exact_only:
            anchors = []
            for offset in dict.fromkeys((start + shift, start)):
                if (offset >= len(before) and data[offset - len(before):offset] == before
                        and data[offset + size:offset + size + len(after)] == after):
                    anchors.append(offset)
            if not anchors and len(before) >= 16:
                found = _unique(data, before, start + shift - len(before))
                if found is not None:
                    anchors.append(found + len(before))
            if not anchors and len(after) >= 16:
                found = _unique(data, after, start + shift + size)
                if found is not None:
                    anchors.append(found - size)
            table = size >= 4 or _is_table(before + orig + after)
            for offset in anchors:
                if data[offset:offset + size] == tuned and tuned != orig:
                    result = ("aanwezig", offset, tuned)
                    break
            for offset in (anchors if table and result is None else ()):  # switches/code are never scaled
                if 0 <= offset and offset + size <= len(data):
                    new = _recalculate(data[offset:offset + size], orig, tuned)
                    if new is ALREADY_TUNED:
                        result = ("aanwezig", offset, tuned)
                        break
                    if new is not None:
                        result = ("omgerekend", offset, new)
                        break
                    new = _fixed_value(data[offset:offset + size], orig, tuned) if wider else None
                    if new is not None:
                        result = ("vaste waarde", offset, new)
                        break
        if result is not None and any(used[result[1]:result[1] + size]):
            result = None  # another change of the donor is there already (copies of one table): look further
        if result is None:
            missing.append({"start": start, "length": size, "orig": orig, "tuned": tuned,
                            "before": before, "after": after})
            continue
        how, offset, new = result
        shift = offset - start
        used[offset:offset + size] = b"" * size
        if how == "aanwezig":
            present.append({"start": offset, "length": size, "donor_start": start})
        if how == "aanwezig":
            continue  # already tuned here: reported, never tuned twice
        output[offset:offset + size] = new
        placed.append({"start": offset, "end": offset + size, "donor_start": start, "how": how,
                       "changed_bytes": sum(1 for a, b in zip(new, data[offset:offset + size]) if a != b)})
    # Second pass: a map whose surroundings differ (other calibration around it)
    # sits at the same shift as its placed neighbours; recalculate it there,
    # guarded by the per-cell plausibility check.
    if missing and placed and not exact_only:
        anchors_by_start = sorted((p["donor_start"], p["start"] - p["donor_start"]) for p in placed)
        still = []
        taken = [(p["start"], p["end"]) for p in placed] + [(p["start"], p["start"] + p["length"]) for p in present]
        for item in missing:
            start, orig, tuned, size = item["start"], item["orig"], item["tuned"], item["length"]
            before = [d for s, d in anchors_by_start if s < start][-1:]
            after = [d for s, d in anchors_by_start if s > start][:1]
            shifts = list(dict.fromkeys(before + after))
            result = None
            for delta in shifts:
                offset = start + delta
                if offset < 0 or offset + size > len(data):
                    continue
                if any(offset < e and s < offset + size for s, e in taken):
                    continue
                if data[offset:offset + size] == tuned and tuned != orig:
                    present.append({"start": offset, "length": size, "donor_start": start})
                    result = ("present", None)
                    break
                table = size >= 4 or _is_table(item["before"] + orig + item["after"])
                new = _recalculate(data[offset:offset + size], orig, tuned) if table and size >= 2 else None
                if new is ALREADY_TUNED:
                    present.append({"start": offset, "length": size, "donor_start": start})
                    result = ("present", None)
                    break
                if new is not None:
                    result = (offset, new, "omgerekend")
                    break
                # a fixed setting needs its place proven: between placed changes at this same shift,
                # or with this file's own bytes on one side of it as in the donor
                new = _fixed_value(data[offset:offset + size], orig, tuned) if wider else None
                if new is not None and (before == after == [delta]
                                        or _context_ok(data, offset - len(item["before"]), item["before"])
                                        or _context_ok(data, offset + size, item["after"])):
                    result = (offset, new, "vaste waarde")
                    break
            if result is None:
                still.append(item)
                continue
            if result[0] == "present":
                continue
            offset, new, how = result
            output[offset:offset + size] = new
            taken.append((offset, offset + size))
            placed.append({"start": offset, "end": offset + size, "donor_start": start, "how": how,
                           "changed_bytes": sum(1 for a, b in zip(new, data[offset:offset + size]) if a != b)})
        if still and wider:
            still = _place_by_votes(data, output, placed, still, taken, present)
        missing = [{"start": m["start"], "length": m["length"]} for m in still]
    else:
        missing = [{"start": m["start"], "length": m["length"]} for m in missing]
    placed.sort(key=lambda p: p["start"])
    if present:
        missing = missing + [dict(p, present=True) for p in present]
    return output, placed, missing


def place_by_maps(data: bytes, output: bytearray, placed: list[dict[str, Any]], missing: list[dict[str, Any]],
                  records: list[dict[str, Any]]) -> tuple[bytearray, list[dict[str, Any]], list[dict[str, Any]]]:
    """Place donor changes that byte anchoring could not place, by finding
    the changed map through its axes (see ``maps``). Only maps covering a
    missing change are tried; present (already tuned) findings are kept."""

    open_items = [m for m in missing if not m.get("present")]
    kept = [m for m in missing if m.get("present")]
    if not open_items:
        return output, placed, missing
    shifts = sorted((p["donor_start"], p["start"] - p["donor_start"]) for p in placed)
    taken = [(p["start"], p["end"]) for p in placed]
    placed = list(placed)
    for record in records:
        size = len(record["orig"]) // 2
        r0, r1 = record["start"], record["start"] + size
        covered = [m for m in open_items if r0 <= m["start"] and m["start"] + m["length"] <= r1]
        if not covered:
            continue
        before = [d for s, d in shifts if s <= r0][-1:]
        near = r0 + (before[0] if before else 0)
        offset = locate(data, record, near)
        if offset is None or any(offset < e and s < offset + size for s, e in taken):
            continue
        current = data[offset:offset + size]
        orig, tuned = bytes.fromhex(record["orig"]), bytes.fromhex(record["tuned"])
        if current == tuned:
            kept.extend(dict(m, present=True) for m in covered)
            open_items = [m for m in open_items if m not in covered]
            continue
        new = _recalculate(current, orig, tuned, record["width"])
        if new is ALREADY_TUNED:
            kept.extend(dict(m, present=True) for m in covered)
            open_items = [m for m in open_items if m not in covered]
            continue
        if new is None:
            continue
        output[offset:offset + size] = new
        taken.append((offset, offset + size))
        placed.append({"start": offset, "end": offset + size, "donor_start": r0, "how": "kaart via assen",
                       "map": record.get("name", ""),
                       "changed_bytes": sum(1 for a, b in zip(new, current) if a != b)})
        open_items = [m for m in open_items if m not in covered]
    placed.sort(key=lambda p: p["start"])
    return output, placed, open_items + kept


PLACED_KEPT = 400  # placements kept per file (one choice asks for the same example several times)


def edits_key(donor: dict[str, Any], pair: dict[str, Any]) -> tuple | None:
    """What names the edits of a library example, or None when it has no name of its own."""

    edits = pair.get("edits") or []
    name = pair.get("pair_id") or pair.get("tuned_sha256")
    if not name or not edits:
        return None
    return (donor.get("variant_id"), donor.get("original_sha256"), name, len(edits), edits[0][0], edits[-1][0],
            edits[0][2][:32], edits[-1][2][:32])


def place_edits_once(data: bytes, edits: list[list[Any]], key: tuple | None, exact_only: bool = False,
                     wider: bool = True) -> tuple[bytearray, list[dict[str, Any]], list[dict[str, Any]]]:
    """:func:`place_edits`, worked out once per file and example (``key`` from :func:`edits_key`).

    Kept as the bytes written per placed change; a placement that cannot be rebuilt from those exactly is
    not kept. Every asker gets its own output and lists."""

    if key is None:
        return place_edits(data, edits, exact_only=exact_only, wider=wider)
    memo = _file_memo(data).setdefault("placed", {})
    held = memo.get((key, exact_only, wider))
    if held is None:
        output, placed, missing = place_edits(data, edits, exact_only=exact_only, wider=wider)
        writes = [(p["start"], bytes(output[p["start"]:p["end"]])) for p in placed]
        again = bytearray(data)
        for start, new in writes:
            again[start:start + len(new)] = new
        if again == output and len(memo) < PLACED_KEPT:
            memo[(key, exact_only, wider)] = (writes, [dict(p) for p in placed], [dict(m) for m in missing])
        return output, placed, missing
    writes, placed, missing = held
    output = bytearray(data)
    for start, new in writes:
        output[start:start + len(new)] = new
    return output, [dict(p) for p in placed], [dict(m) for m in missing]


def tuned_presence(data: bytes, edits: list[list[Any]], key: tuple | None = None) -> tuple[float, int]:
    """(fraction of donor edits already present, number of present edits of
    at least 8 bytes). Found with the same anchoring as placement."""

    if not edits:
        return 0.0, 0
    memo = _file_memo(data).setdefault("presence", {}) if key is not None else None
    if memo is not None and key in memo:
        return memo[key]
    swapped = [[e[0], e[2], e[1], *e[3:]] for e in edits if e[1] != e[2]]
    _out, placed, _missing = place_edits(data, swapped, exact_only=True)
    large = sum(1 for p in placed if p["end"] - p["start"] >= 8)
    if memo is not None and len(memo) < 4 * PLACED_KEPT:
        memo[key] = (len(placed) / len(edits), large)
    return len(placed) / len(edits), large


def already_tuned_by(data: bytes, edits: list[list[Any]]) -> float:
    return tuned_presence(data, edits)[0]


def value_distance(data: bytes, edits: list[list[Any]]) -> float:
    """Mean relative difference between this file's values and the donor's
    original values, measured where each donor change is actually found
    (same place, moved, or anchored). Unplaceable changes count as 100 %."""

    _output, placed, missing = place_edits(data, edits)
    by_start = {e[0]: e for e in edits}
    total = count = 0.0
    for item in placed:
        cells = max(1, (item["end"] - item["start"]) // 2)
        if item["how"] != "omgerekend":
            count += cells  # identical original bytes: distance 0
            continue
        edit = by_start.get(item["donor_start"])
        if edit is None:
            continue
        orig = bytes.fromhex(edit[1])
        size = min(len(orig), item["end"] - item["start"]) // 2 * 2
        if size < 2:
            continue
        current = data[item["start"]:item["start"] + size]
        fmt = "<" if _endian(orig[:size]) == "little" else ">"
        for a, b in zip(struct.unpack(f"{fmt}{size // 2}H", current), struct.unpack(f"{fmt}{size // 2}H", orig[:size])):
            total += abs(a - b) / max(b, 1)
            count += 1
    for item in missing:
        cells = max(1, item["length"] // 2)
        total += cells
        count += cells
    return total / count if count else 1.0


def strength_originals(package, profile: str, strength: str) -> set[str]:
    """Originals that have a ``profile`` version of this strength by name
    (read once per package from the library database next to it)."""

    cache = getattr(package, "_strength_cache", None)
    if cache is None:
        cache = {}
        try:
            package._strength_cache = cache
        except AttributeError:
            pass
    if (profile, None) not in cache:  # every strength of this profile in one pass
        import sqlite3

        by_strength: dict[str | None, set[str]] = {}
        root = Path(package.path).parent.parent if getattr(package, "path", None) else None
        db = root / "library.sqlite3" if root else None
        if db is not None and db.exists():
            connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
            try:
                for sha, name in connection.execute(
                        "SELECT original_sha256, tuned_version_name FROM pairs WHERE profile = ?", (profile,)):
                    by_strength.setdefault(pop_strength(name or ""), set()).add(sha)
            finally:
                connection.close()
        for found_strength, shas in by_strength.items():
            cache[(profile, found_strength)] = shas
        cache[(profile, None)] = by_strength.get(None, set())
    return cache.get((profile, strength), set())


def _prefer_closest_values(data: bytes, profile: str, package, donors: list[dict[str, Any]],
                           strength: str | None = None) -> list[dict[str, Any]]:
    """Among donors as similar as the best one (within 0.5 %), the donor whose
    map values are closest to this file comes first: it is the best example
    to transfer from and the fairest judge of 'already tuned'."""

    if len(donors) < 2:
        return donors
    top = donors[0]["similarity"]
    # only within the same group of the ranking (same read form first, see rank_donors)
    form = bool(donors[0].get("cross_size")), bool(donors[0].get("exact_required"))
    close = [d for d in donors[:MAX_DONORS_TRIED] if abs(d["similarity"] - top) <= 0.005
             and (bool(d.get("cross_size")), bool(d.get("exact_required"))) == form]
    if len(close) < 2:
        return donors
    scored = []
    for donor in close:
        pair = choose_known_pair(package.load_variant(donor["variant_id"]), profile, donor["original_sha256"], strength)
        distance = value_distance(data, pair["edits"]) if pair else 1.0
        scored.append((distance, -donor["similarity"], donor["original_sha256"], donor))
    scored.sort(key=lambda item: item[:3])
    chosen = [item[3] for item in scored]
    ids = {d["original_sha256"] for d in chosen}
    return chosen + [d for d in donors if d["original_sha256"] not in ids]


STAGE_MIN_CELLS = 16  # a version called 'Stage 1' that changes fewer 16-bit cells is a limiter or a label, not a stage


def changed_cells(edits: list[list[Any]]) -> int:
    """Number of 16-bit cells the example's changes really alter."""

    cells: set[int] = set()
    for edit in edits:
        if len(edit) < 3:
            return STAGE_MIN_CELLS + 1  # no values to count: not judged small
        before, after = bytes.fromhex(edit[1]), bytes.fromhex(edit[2])
        cells.update((edit[0] + i) // 2 for i, (a, b) in enumerate(zip(before, after)) if a != b)
    return len(cells)


def too_small_for_stage(profile: str, pair: dict[str, Any], family_key: str = "") -> bool:
    """A 'Stage' example of an engine ECU that changes hardly anything. Practising (13 Dec 2026): 356 examples
    named Stage 1 change at most 16 cells where a Stage 1 changes about 3,000; tuned from one of them a file
    was called Stage 1 and did next to nothing. A gearbox tune is small by nature and stays."""

    from .choices import is_gearbox

    parts = profile.partition("@")[0].partition("#")[0].split("+")
    if not any(part.startswith("stage") for part in parts) or is_gearbox(family_key):
        return False
    return len(pair["edits"]) <= 2 * STAGE_MIN_CELLS and changed_cells(pair["edits"]) <= STAGE_MIN_CELLS


def choose_known_pair(blob: dict[str, Any], profile: str, original_sha: str,
                      strength: str | None = None) -> dict[str, Any] | None:
    pairs = [p for p in blob["known_pairs"].get(profile, []) if p.get("original_sha256") == original_sha
             and (strength is None or pop_strength(p.get("tuned_version_name") or "") == strength)]
    if not pairs:
        return None
    counts: dict[str, int] = {}
    for p in pairs:
        counts[p["tuned_sha256"]] = counts.get(p["tuned_sha256"], 0) + 1
    # a real stage of this original comes before a version that only carries the name
    pairs.sort(key=lambda p: (too_small_for_stage(profile, p), -counts[p["tuned_sha256"]], p["pair_id"]))
    return pairs[0]


FIELD_BLOCK = 0x100        # signatures end at a block boundary ...
SUM_BLOCK = 0x2000         # ... and so do checksums
FIELD_SLACK = 4            # an unchanged byte or word may follow
SIGNATURE_BYTES = (96, 300)


def is_integrity_field(start: int, orig: bytes, tuned: bytes) -> bool:
    """A checksum or signature: random-looking bytes that end at a block
    boundary. They belong to one exact file and are recalculated by the flash
    tool, so they are neither transferred nor counted as a missing change."""

    size, end = len(orig), start + len(orig)

    def at_boundary(block: int) -> bool:
        return -end % block <= FIELD_SLACK

    if size <= 8:
        return at_boundary(SUM_BLOCK)
    if not SIGNATURE_BYTES[0] <= size <= SIGNATURE_BYTES[1] or not at_boundary(FIELD_BLOCK):
        return False
    if sum(a != b for a, b in zip(orig, tuned)) < 0.9 * size:
        return False  # a map changes its values, not practically every byte
    # 128 random bytes hold about 100 different values; a table far fewer.
    return min(len(set(orig)), len(set(tuned))) >= 0.55 * size and not (_is_table(orig) or _is_table(tuned))


def is_signature_block(orig: bytes, tuned: bytes) -> bool:
    """A signature (RSA) block wherever it lies: 96-300 bytes that are random
    before and after and changed practically everywhere. MED9 keeps them in
    the middle of a block, so the boundary test of ``is_integrity_field``
    misses them."""

    size = len(orig)
    if not SIGNATURE_BYTES[0] <= size <= SIGNATURE_BYTES[1] or len(tuned) != size:
        return False
    if sum(a != b for a, b in zip(orig, tuned)) < 0.9 * size:
        return False
    # n random bytes hold about 256 * (1 - e^(-n/256)) different values; a map far fewer
    random_values = 256 * (1 - math.exp(-size / 256))
    return (min(len(set(orig)), len(set(tuned))) >= 0.85 * random_values
            and not (_is_table(orig) or _is_table(tuned)))


TOOL_MARKS = (b"NOREAD",)


def is_foreign_field(start: int, orig: bytes, tuned: bytes) -> bool:
    """Not a map: a checksum, a signature, a signature written into empty space at the end of a block, or the mark
    a tuning tool leaves in empty space. 17 Dec 2026: pops of an Audi A3 1.4 TFSI (all maps placed) were refused
    for a Golf 1.4 TSI because such a block of 132 bytes was counted as a map that could not be placed."""

    if is_integrity_field(start, orig, tuned) or is_signature_block(orig, tuned):
        return True
    if len(set(orig)) != 1 or len(orig) != len(tuned):
        return False
    if any(mark in tuned for mark in TOOL_MARKS):
        return True
    size = len(orig)
    return (SIGNATURE_BYTES[0] <= size <= SIGNATURE_BYTES[1] and -(start + size) % FIELD_BLOCK <= FIELD_SLACK
            and len(set(tuned)) >= 0.85 * 256 * (1 - math.exp(-size / 256)) and not _is_table(tuned))


def drop_signatures(data: bytes, output: bytearray, placed: list[dict[str, Any]],
                    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(placed without signature blocks, those blocks as fields).

    A signature of the example belongs to the example's own file. Written
    into another file it stays there as a wrong signature when the flash
    tool only recalculates what it knows was changed (12 Dec 2026: an MED9.1
    did not start with the example's block at 0xBC2F6). The file keeps its
    own bytes there."""

    kept, fields = [], []
    for item in placed:
        start, end = item.get("start"), item.get("end")
        if start is not None and end is not None and (
                is_signature_block(bytes(data[start:end]), bytes(output[start:end]))
                or is_foreign_field(start, bytes(data[start:end]), bytes(output[start:end])) and end - start > 8):
            output[start:end] = data[start:end]
            fields.append({"start": item.get("donor_start", start), "length": end - start})
        else:
            kept.append(item)
    return kept, fields


def split_integrity(missing: list[dict[str, Any]], edits: list[list[Any]],
                    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(real missing changes, checksum/signature fields) of a placement."""

    real, fields = [], []
    for item in missing:
        edit = None if item.get("present") else next(
            (e for e in edits if e[0] - 1 <= item["start"] <= e[0] and len(e[1]) // 2 <= item["length"] + 1), None)
        found = edit is not None and is_foreign_field(edit[0], bytes.fromhex(edit[1]), bytes.fromhex(edit[2]))
        (fields if found else real).append(item)
    return real, fields


TOWARD_CELLS = 8          # recalculated cells that differ from the donor's original ...
TOWARD_SHARE = 0.85       # ... and lie on the tuned side of it: the file is probably tuned already
# The same against a donor of this software (same places): stock values of one software differ little, so
# a lower share is a tune already. Measured 3 Dec 2026: a real Stage 1 file at 0.80 was tuned twice
# (1275 cells raised further); stock originals against such donors stayed at or below 0.67.
TOWARD_SHARE_SAME = 0.75
TOWARD_PROGRESS = 0.25    # a tune moves values this far or further; stock variants differ less
ONE_MAP_CELLS, ONE_MAP_PROGRESS, ONE_MAP_SHARE = 12, 0.5, 0.95   # the same for a single map on its own
CLEAN_SHARE = 0.5         # below this share on the tuned side a donor saw no tune
ONE_MAP_GAP = 64          # recalculated rows at most this many bytes apart belong to the same map
HINT_CELLS, HINT_PROGRESS, HINT_SHARE = 30, 0.05, 0.9   # a whole map a little to the tuned side: a warning
LARGE_BLOCK = 400         # one change with more differing cells than this is other content, not another calibration
WARN_CELLS, WARN_SHARE = 16, 0.95   # the same for any other donor: only a warning


def moved_toward_tune(data: bytes, edits: list[list[Any]], placed: list[dict[str, Any]]) -> tuple[int, int]:
    """(cells of recalculated changes whose value differs from the donor's
    original, how many of them already lie well on the way to the tune).

    Stock software of another car differs both ways. A file another tuner
    worked on differs the way tunes do, and recalculating would raise it
    twice. Measured on deliberately half-tuned files."""

    best = (0, 0)
    for fmt in ("<H", ">H"):
        rows = _progress(data, edits, placed, fmt)
        cells = sum(map(len, rows))
        toward = sum(v >= TOWARD_PROGRESS for row in rows for v in row)
        if cells and (not best[0] or abs(toward / cells - 0.5) > abs(best[1] / best[0] - 0.5)):
            best = (cells, toward)
    return best


def one_map_moved(data: bytes, edits: list[list[Any]], placed: list[dict[str, Any]]) -> tuple[int, int]:
    """(cells, on the way) of the one recalculated map that already lies
    nearly completely at the tune; (0, 0) when there is none.

    A tuner who only raised one or two maps disappears in the total of
    ``moved_toward_tune``. A map is often a list of separate rows, so rows
    close together are judged as one too."""

    best = (0, 0)
    for fmt in ("<H", ">H"):
        rows = _progress(data, edits, placed, fmt)
        for row, enough in [(r, TOWARD_CELLS) for r in rows] + [(r, ONE_MAP_CELLS) for r in _by_map(placed, rows)]:
            toward = sum(v >= ONE_MAP_PROGRESS for v in row)
            if len(row) >= enough and toward >= ONE_MAP_SHARE * len(row) and toward > best[1]:
                best = (len(row), toward)
    return best


def hint_of_tune(data: bytes, edits: list[list[Any]], placed: list[dict[str, Any]]) -> bool:
    """A whole recalculated map lies on the tuned side of the donor's
    original. Stock software does that now and then, so it is only a reason
    to warn."""

    return any(len(row) >= HINT_CELLS and sum(v >= HINT_PROGRESS for v in row) >= HINT_SHARE * len(row)
               for fmt in ("<H", ">H") for row in _by_map(placed, _progress(data, edits, placed, fmt)))


def _by_map(placed: list[dict[str, Any]], rows: list[list[float]]) -> list[list[float]]:
    items = [item for item in placed if item["how"] == "omgerekend"]
    out: list[list[float]] = []
    end = None
    for item, row in sorted(zip(items, rows), key=lambda pair: pair[0]["start"]):
        if end is not None and item["start"] - end <= ONE_MAP_GAP:
            out[-1] = out[-1] + row
        else:
            out.append(row)
        end = max(end or 0, item["end"])
    return out


def _progress(data: bytes, edits: list[list[Any]], placed: list[dict[str, Any]], fmt: str) -> list[list[float]]:
    """Per recalculated change: how far (0 = the donor's original, 1 = its
    tune) every cell lies that differs from the donor's original."""

    by_start = {e[0]: e for e in edits}
    out = []
    for item in placed:
        if item["how"] != "omgerekend":
            continue
        edit = by_start.get(item["donor_start"]) or by_start.get(item["donor_start"] + 1)
        row: list[float] = []
        out.append(row)
        if edit is None:
            continue
        orig, tuned = bytes.fromhex(edit[1]), bytes.fromhex(edit[2])
        offset = item["start"] + edit[0] - item["donor_start"]
        for i in range(0, min(len(orig), len(data) - offset) - 1, 2):
            before, after = struct.unpack_from(fmt, orig, i)[0], struct.unpack_from(fmt, tuned, i)[0]
            value = struct.unpack_from(fmt, data, offset + i)[0]
            if before != after and value != before:
                row.append((value - before) / (after - before))
    return out


ATTEST_ORIGINALS = 2      # other library originals that hold the same bytes make them factory values ...
ATTEST_CHECKED = 40       # ... looked for in this many of the most similar originals (any tuning)
ATTEST_BYTES = 24         # bytes searched per place: the cells with this file's own bytes around them
ATTEST_FLOOR = 0.3


def toward_regions(data: bytes, edits: list[list[Any]], placed: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """The recalculated places whose values already lie on the way to the donor's tune."""

    items = [item for item in placed if item["how"] == "omgerekend"]
    out = set()
    for fmt in ("<H", ">H"):
        for item, row in zip(items, _progress(data, edits, placed, fmt)):
            if any(v >= TOWARD_PROGRESS for v in row):
                out.add((item["start"], item["end"]))
    return sorted(out)


_ORIGINALS: dict[tuple[str, str], bytes] = {}
ORIGINALS_KEPT = 48  # library originals kept unpacked (4-8 MB each): the same neighbours are asked for every
#                      example and every choice of a file


SIEVE_AFTER = 64          # searches in one original before it gets a sieve (building one costs about that many)
SIEVE_BITS = 24           # 16 MB per original: which 8-byte pieces stand somewhere in it (by a hash of them)
SIEVES_KEPT = 64
_SIEVE_MUL = 0x9E3779B97F4A7C15
_SIEVES: dict[tuple[str, str], bytes] = {}
_SIEVE_ASKED: dict[tuple[str, str], int] = {}


def _sieve(other: bytes) -> bytes:
    """One byte per hash value: 1 when an 8-byte piece of ``other`` (at any place) has that hash."""

    words = _np.empty(len(other) - 7, dtype=_np.uint64)
    for lead in range(8):
        words[lead::8] = _np.frombuffer(other, dtype="<u8", offset=lead, count=(len(other) - lead) // 8)
    words *= _np.uint64(_SIEVE_MUL)
    words >>= _np.uint64(64 - SIEVE_BITS)
    seen = _np.zeros(1 << SIEVE_BITS, dtype=_np.uint8)
    seen[words] = 1
    return seen.tobytes()


def in_original(root: Path | str, sha: str, other: bytes, window: bytes, at: int | None = None) -> bool:
    """``window in other`` for a library original: at the place given first (related software mostly has it
    there), then searched. An original that is asked often gets a sieve of its 8-byte pieces: a window with a
    piece that stands nowhere in it is not there, without searching (measured 5 Dec 2026 on the slowest car
    of the weekend run: 302,563 searches took 419 of its 547 s; the answer is the same)."""

    if at is not None and other[at:at + len(window)] == window:
        return True
    size = len(window)
    if _np is not None and size >= 8 and len(other) >= 4096:
        key = (str(root), sha)
        sieve = _SIEVES.get(key)
        if sieve is None:
            asked = _SIEVE_ASKED[key] = _SIEVE_ASKED.get(key, 0) + 1
            if asked >= SIEVE_AFTER:
                while len(_SIEVES) >= SIEVES_KEPT:
                    _SIEVES.pop(next(iter(_SIEVES)), None)
                sieve = _SIEVES[key] = _sieve(other)
                if len(_SIEVE_ASKED) > 4096:
                    _SIEVE_ASKED.clear()
        if sieve is not None:
            for lead in (0, size - 8, (size - 8) // 2):
                word = int.from_bytes(window[lead:lead + 8], "little")
                if not sieve[((word * _SIEVE_MUL) & 0xFFFFFFFFFFFFFFFF) >> (64 - SIEVE_BITS)]:
                    return False
    return window in other


def library_original(root: Path | str, sha: str) -> bytes:
    """A stored library original, unpacked; raises OSError when it is not there."""

    import gzip

    held = _ORIGINALS.get((str(root), sha))
    if held is None:
        held = gzip.decompress((Path(root) / "originals" / f"{sha}.bin.gz").read_bytes())
        while len(_ORIGINALS) >= ORIGINALS_KEPT:
            _ORIGINALS.pop(next(iter(_ORIGINALS)), None)
        _ORIGINALS[(str(root), sha)] = held
    return held


def stock_attested(package, data: bytes, regions: list[tuple[int, int]],
                   skip: set[str]) -> tuple[bool, list[str]]:
    """(True, projects) when the bytes of ``data`` at every region occur byte for byte in at least
    ATTEST_ORIGINALS other library originals of other projects: the factory values of related
    software, so values "on the way to a tune" there prove nothing about this file."""

    import gzip

    root = store_root_of(package)
    if root is None or not regions:
        return False, []
    windows, at = [], []
    for start, end in regions:
        pad = max(0, (ATTEST_BYTES - (end - start) + 1) // 2)
        windows.append(data[max(0, start - pad):end + pad])
        at.append(max(0, start - pad))
    counts = [0] * len(windows)
    projects: list[str] = []
    seen_projects: set[str] = set()
    for donor in rank_donors(package, data, "", None, ATTEST_FLOOR)[:ATTEST_CHECKED]:
        sha, project = donor["original_sha256"], donor.get("project") or donor["original_sha256"][:12]
        if sha in skip or project in seen_projects:
            continue
        try:
            other = library_original(root, sha)
        except (OSError, EOFError):
            continue
        if other == data:
            continue
        hit = False
        for i, window in enumerate(windows):
            # related software mostly has it at the same place: looked at first, then anywhere
            if counts[i] < ATTEST_ORIGINALS and in_original(root, sha, other, window, at[i]):
                counts[i] += 1
                hit = True
        if hit:
            seen_projects.add(project)
            projects.append(project)
        if all(c >= ATTEST_ORIGINALS for c in counts):
            return True, projects
    return False, projects


ATTEST_MAJORITY = 2  # same software: this file's bytes in at least this many times more originals than the donor's


def stock_against_donor(package, data: bytes, places: list[tuple[int, int, int]], donor_sha: str,
                        skip: set[str]) -> tuple[bool, list[str]]:
    """For a donor of the same software: (True, projects) when, at every place ``(start, end,
    donor_start)`` where this file already holds (or lies toward) the donor's tuned values, this
    file's bytes occur byte for byte in at least ATTEST_ORIGINALS of the most similar other library
    originals, and in at least ATTEST_MAJORITY times as many of them as the donor's original bytes
    there (in the donor's own surroundings or in this file's).

    The nearest originals then hold this file's values as the factory values of its software and
    the donor's original is the odd one out. Measured on 3 Dec 2026: library originals refused as
    "partially/possibly tuned" mostly look like that (e.g. 37 originals with this file's bytes
    against 11 with the donor's); really tuned files never do: their bytes were in no other
    original at all (0 against 19-37 in every tuned and half-tuned file measured)."""

    import gzip

    root = store_root_of(package)
    if root is None or not places:
        return False, []
    try:
        theirs = library_original(root, donor_sha)
    except (OSError, EOFError):
        return False, []
    at = []
    windows = []  # per place: this file's bytes, the donor's in its surroundings, the donor's in this file's
    for start, end, donor_start in places:
        size = end - start
        if donor_start < 0 or donor_start + size > len(theirs) or theirs[donor_start:donor_start + size] == data[start:end]:
            return False, []
        pad = max(0, (ATTEST_BYTES - size + 1) // 2)
        lo = max(0, start - pad)
        at.append(lo)
        windows.append((data[lo:end + pad], theirs[max(0, donor_start - pad):donor_start + size + pad],
                        data[lo:start] + theirs[donor_start:donor_start + size] + data[end:end + pad]))
    others = [d for d in rank_donors(package, data, "", None, ATTEST_FLOOR)[:ATTEST_CHECKED]
              if d["original_sha256"] not in skip and d["original_sha256"] != donor_sha]
    mine = [0] * len(windows)
    against = [0] * len(windows)
    projects: list[str] = []
    for done, other_donor in enumerate(others, 1):
        sha = other_donor["original_sha256"]
        try:
            other = library_original(root, sha)
        except (OSError, EOFError):
            continue
        if other == data:
            continue
        hit = False
        for i, (ours, own, overlay) in enumerate(windows):
            if in_original(root, sha, other, ours, at[i]):
                mine[i] += 1
                hit = True
            if in_original(root, sha, other, own) or in_original(root, sha, other, overlay, at[i]):
                against[i] += 1
        if hit:
            project = other_donor.get("project") or other_donor["original_sha256"][:12]
            if project not in projects:
                projects.append(project)
        left = len(others) - done
        if any(m + left < max(ATTEST_ORIGINALS, ATTEST_MAJORITY * a, a + 1) for m, a in zip(mine, against)):
            return False, projects  # can no longer win at every place
    if all(m >= max(ATTEST_ORIGINALS, ATTEST_MAJORITY * a, a + 1) for m, a in zip(mine, against)):
        return True, projects
    return False, projects


def stock_at_places(package, data: bytes, places: list[tuple[int, int, bytes]]) -> tuple[bool, list[str]]:
    """For places ``(start, end, other)`` where this file holds the tuned bytes of a tune of related software
    and ``other`` is that tune's original there: (True, projects) when at every place this file's bytes
    stand in at least ATTEST_ORIGINALS of the most similar other library originals, and in at least
    ATTEST_MAJORITY times as many of them as ``other``, at that same place (searched anywhere, a short
    piece of another version was found in 39 originals against 8 at its place).

    One part number covers many software versions (Simos 18 5G0906259S, 8 Dec 2026: a factory read was
    called tuned because a 'Stage 1, Pop Sport' of another version holds this version's factory values at 24
    places). The same majority as stock_against_donor: a tuned file's bytes stand in no other original."""

    root = store_root_of(package)
    if root is None or not places:
        return False, []
    at = []
    windows = []  # per place: this file's bytes, and the other original's bytes in this file's surroundings
    for start, end, other in places:
        size = end - start
        if len(other) != size or other == data[start:end]:
            return False, []
        pad = max(0, (ATTEST_BYTES - size + 1) // 2)
        lo = max(0, start - pad)
        at.append(lo)
        windows.append((data[lo:end + pad], data[lo:start] + other + data[end:end + pad]))
    shas: list[tuple[str, str]] = []
    for donor in rank_donors(package, data, "", None, ATTEST_FLOOR):
        sha = donor["original_sha256"]
        if all(sha != known for known, _project in shas):  # an original counts once, however many tunes it has
            shas.append((sha, donor.get("project") or sha[:12]))
        if len(shas) >= ATTEST_CHECKED:
            break
    mine = [0] * len(windows)
    against = [0] * len(windows)
    projects: list[str] = []
    for done, (sha, project) in enumerate(shas, 1):
        try:
            original = library_original(root, sha)
        except (OSError, EOFError):
            continue
        if original == data:
            continue
        hit = False
        for i, (ours, theirs) in enumerate(windows):
            there = original[at[i]:at[i] + len(ours)]  # a zone is a fixed place of this software: not searched
            if there == ours:
                mine[i] += 1
                hit = True
            elif there == theirs:
                against[i] += 1
        if hit and project not in projects:
            projects.append(project)
        left = len(shas) - done
        if any(m + left < max(ATTEST_ORIGINALS, ATTEST_MAJORITY * a, a + 1) for m, a in zip(mine, against)):
            return False, projects  # can no longer win at every place
    if all(m >= max(ATTEST_ORIGINALS, ATTEST_MAJORITY * a, a + 1) for m, a in zip(mine, against)):
        return True, projects
    return False, projects


SECOND_OPINIONS = 4       # other donors a transferred tune is compared with
OPINION_WINDOW = 0.05     # ... when at most this much less similar
OPINION_MINIMUM = 0.90    # below this agreement on up/down the tunes contradict each other


CELL_BLOCK = 4096  # even: equal blocks of a tune are skipped whole


def _changed_cells(original: bytes, tuned: bytes) -> set[int]:
    """Even offsets ``i`` where ``tuned[i:i + 2]`` differs from the original
    (the cells of the whole file; a tune changes a few kilobytes of megabytes)."""

    out: set[int] = set()
    last = len(original) - 1
    for block in range(0, max(last, 0), CELL_BLOCK):
        end = min(block + CELL_BLOCK, last)
        if tuned[block:end + 1] == original[block:end + 1]:
            continue
        out.update(i for i in range(block, end, 2) if tuned[i:i + 2] != original[i:i + 2])
    return out


def _direction_agreement(original: bytes, one: bytes, other: bytes) -> float | None:
    """Share of the cells both change that move the same way (byte order that
    agrees more often); None when they change nothing in common."""

    cells = sorted(_changed_cells(original, one) & _changed_cells(original, other))
    if not cells:
        return None
    best = 0
    for fmt in ("<H", ">H"):
        same = 0
        for i in cells:
            base, a, b = (struct.unpack_from(fmt, image, i)[0] for image in (original, one, other))
            same += (a > base) == (b > base)
        best = max(best, same)
    return best / len(cells)


def _overlap(original: bytes, one: bytes, other: bytes) -> float:
    """Shared share of the cells two tunes change."""

    a, b = _changed_cells(original, one), _changed_cells(original, other)
    return len(a & b) / len(a | b) if a | b else 0.0


SAME_TUNE = 0.98          # share of cells two transferred tunes must share, with equal bytes, to be one tune
SAME_TUNE_EXTRA = 4       # donors more that are asked when some turned out to hold the same tune


def same_tune(original: bytes, one: bytes, other: bytes) -> bool:
    """Two transferred tunes that are one and the same tune: the same project stored twice (two databases,
    a full read and a calibration-only read). It is no second opinion: on 5 Dec 2026 a BMW G20 tune that
    overwrote seven values in front of a map was 'confirmed' by its own copy, and the car did not drive."""

    if one == other:
        return True
    a, b = _changed_cells(original, one), _changed_cells(original, other)
    shared = a & b
    if not shared or len(shared) < SAME_TUNE * len(a | b):
        return False
    return sum(one[i:i + 2] == other[i:i + 2] for i in shared) >= SAME_TUNE * len(shared)


MISSING_OTHERS = 3        # at least this many other donors ...
MISSING_CELLS = 64        # ... all change this many cells the chosen tune leaves alone: probably a map left out
MISSING_SHOWN = 5         # places named in the warning


def untouched_by_chosen(original: bytes, outputs: list[bytes], chosen: int) -> list[tuple[int, int]]:
    """Regions (start, end) that every other tune changes and the chosen one
    leaves as they are; empty unless that is at least MISSING_CELLS cells.

    Measured on hidden tunes: 70 % of such cells were changed by the real
    tuner as well. Choosing another donor did not do better; the user is told."""

    others = [o for i, o in enumerate(outputs) if i != chosen]
    if len(others) < MISSING_OTHERS:
        return []
    common = set.intersection(*(_changed_cells(original, o) for o in others))
    cells = sorted(common - _changed_cells(original, outputs[chosen]))
    if len(cells) < MISSING_CELLS:
        return []
    regions: list[list[int]] = []
    for i in cells:
        if regions and i - regions[-1][1] <= 16:
            regions[-1][1] = i + 2
        else:
            regions.append([i, i + 2])
    return [(a, b) for a, b in regions]


OUTLIER_FACTOR = 1.5      # a value changed this many times as far as the strongest of the other tunes does ...
FAR = 3.0                 # a distance beyond this says nothing more (others that contradict each other: middle near 0)
OUTLIER_CELLS = 64        # ... on at least this many cells: the tune goes further than every other tuner


def against_others(original: bytes, outputs: list[bytes]) -> list[dict[str, Any]] | None:
    """Per tune (three or more of the same file): ``over``, the cells it changes OUTLIER_FACTOR times as far as any
    other, ``at``, the first of those places, and ``distance`` to the middle of the others (0: the same). Only
    cells that two others change as well count. None without numpy.

    Measured on 17 Dec 2026 on 368 hidden Stage 1 examples of eight ECU types: leaving outliers out and weighing
    the distance brought the chosen tune nearer to the real one in 87 cases and further off in 48; tunes more than
    1.5 times as strong as the real one went from 29 % to 23 %."""

    if _np is None or len(outputs) < 3 or any(len(o) != len(original) for o in outputs):
        return None
    count = len(original) // 2
    best = None
    for kind in ("<u2", ">u2"):  # the byte order in which the changes are smallest
        base = _np.frombuffer(original, dtype=kind, count=count).astype(_np.int32)
        moves = [_np.frombuffer(o, dtype=kind, count=count).astype(_np.int32) - base for o in outputs]
        changed = [m[m != 0] for m in moves]
        size = float(_np.abs(_np.concatenate(changed)).mean()) if any(len(c) for c in changed) else 0.0
        if best is None or size < best[0]:
            best = (size, moves)
    moves = _np.array(best[1])
    cells = _np.flatnonzero(_np.any(moves != 0, axis=0))
    moves = moves[:, cells]
    out = []
    for i, own in enumerate(moves):
        others = _np.delete(moves, i, axis=0)
        shared = (own != 0) & (_np.count_nonzero(others, axis=0) >= 2)
        most = _np.where(own > 0, others.max(axis=0), -others.min(axis=0))
        over = shared & (most > 0) & (_np.abs(own) > OUTLIER_FACTOR * most)
        middle = _np.median(others, axis=0)
        out.append({"over": int(over.sum()), "at": [int(c) * 2 for c in cells[over][:MISSING_SHOWN]],
                    "distance": float(_np.abs(own - middle)[shared].sum() / max(1.0, _np.abs(middle)[shared].sum()))})
    return out


def same_software(donor: dict[str, Any]) -> bool:
    """The example holds exactly this file's software: a tune placed in full is VERIFIED, any other is PARTIAL."""

    return donor.get("identity_confirmed") == "full" or (
        not donor.get("cross_size")
        and donor.get("same_offset_similarity", donor["similarity"]) >= SAME_SOFTWARE_SIMILARITY)


def with_second_opinions(data: bytes, profile: str, package, outcome: dict[str, Any], *, hint: str = "",
                         family_floor: dict[str, float] | None = None,
                         min_similarity: float = DEFAULT_MIN_SIMILARITY,
                         skip: set[str] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the transfer to use, how far the other donors agree with it).

    High similarity proves that a tune lands in the right place, not that the
    tune itself is sound. Of three or more donors that are about equally
    similar, the one the others agree with most is used; on hidden tunes that
    came closer to the real tune than the first one. ``contradicted`` needs at
    least two opinions.

    An example of exactly this software is only replaced by another one of
    exactly this software: on 369 hidden Stage 1 tunes (17 Dec 2026) the same
    as the real one 15 % instead of 11 %, mean error 0.920 instead of 0.936."""

    outcomes = [outcome]
    looks_tuned = bool(outcome.get("placed") and outcome.get("pair")
                       and hint_of_tune(data, outcome["pair"]["edits"], outcome["placed"]))
    floor = outcome["donor"]["similarity"] - OPINION_WINDOW
    copies: set[str] = set()  # donors that hold a tune already in ``outcomes``: the same tune, no opinion
    for _ in range(SECOND_OPINIONS + SAME_TUNE_EXTRA):
        if len(outcomes) > SECOND_OPINIONS:
            break
        other = transfer(data, profile, package, hint=hint, family_floor=family_floor, min_similarity=min_similarity,
                         min_coverage=1.0,
                         skip={o["donor"]["original_sha256"] for o in outcomes} | copies | set(skip or ()))
        looks_tuned |= other["status"] != "ok" and other.get("code") in ("possibly_tuned", "partially_tuned")
        if other["status"] != "ok" or other["donor"]["similarity"] < floor:
            break
        if other.get("placed") and other.get("pair"):
            cells, toward = moved_toward_tune(data, other["pair"]["edits"], other["placed"])
            looks_tuned |= cells >= WARN_CELLS and toward >= WARN_SHARE * cells
        if any(same_tune(data, other["output"], o["output"]) for o in outcomes):
            copies.add(other["donor"]["original_sha256"])
            continue
        outcomes.append(other)
    agree = [[None if a is b else _direction_agreement(data, a["output"], b["output"]) for b in outcomes]
             for a in outcomes]
    chosen = 0
    compared = None
    if len(outcomes) >= 3:
        def support(i: int) -> float:
            others = [k for k in range(len(outcomes)) if k != i]
            return sum((agree[i][k] or 0.0) * _overlap(data, outcomes[i]["output"], outcomes[k]["output"])
                       for k in others) / len(others)

        scores = [support(i) for i in range(len(outcomes))]
        order = range(len(outcomes))
        if profile.startswith("stage"):  # measured on stages only
            compared = against_others(data, [o["output"] for o in outcomes])
        if compared is not None:
            scores = [s / (1 + min(c["distance"], FAR)) for s, c in zip(scores, compared)]
            order = [i for i in order if compared[i]["over"] < OUTLIER_CELLS] or order
        if same_software(outcome["donor"]):  # never a tune of other software instead of one of exactly this software
            order = ([i for i in order if same_software(outcomes[i]["donor"])]
                     or [i for i in range(len(outcomes)) if same_software(outcomes[i]["donor"])])
        chosen = max(order, key=lambda i: (round(scores[i], 4), -i))
        if outcome["donor"].get("car_proven") or outcome["donor"].get("trusted"):
            chosen = 0  # it drove on this very car, or is of a tuner the user trusts: no comparison says more
    values = [v for v in agree[chosen] if v is not None]
    agreement = sum(values) / len(values) if values else None
    missing = untouched_by_chosen(data, [o["output"] for o in outcomes], chosen)
    return outcomes[chosen], {
        "missing_cells": sum(end - start for start, end in missing) // 2, "missing_at": missing[:MISSING_SHOWN],
        "opinions": len(values), "agreement": agreement, "compared": len(outcomes), "replaced_first": chosen != 0,
        "contradicted": len(values) >= 2 and agreement < OPINION_MINIMUM,
        "looks_tuned": looks_tuned, "copies": len(copies),
        "over_cells": compared[chosen]["over"] if compared else 0, "over_at": compared[chosen]["at"] if compared else []}


def _other_software(donor: dict[str, Any]) -> bool:
    """Not the same software in the same read form: similar by snippets or
    by numbers only. Its stock values may differ from this file's."""

    same_offset = donor.get("same_offset_similarity", donor["similarity"])
    return bool(donor.get("cross_size")) or same_offset < NEARLY_IDENTICAL


def _other_stock_values(donor: dict[str, Any], pair: dict[str, Any], profile: str, toward: int, cells: int,
                        size: int) -> dict[str, Any]:
    name = donor.get("vehicle") or donor.get("project") or "onbekend"
    if donor.get("cross_size"):
        why = (f"een andere uitleesvorm ({donor['size'] / 1048576:g} MB tegenover {size / 1048576:g} MB van dit "
               "bestand) en alleen op gedeelde code gelijk")
    else:
        why = f"andere software ({donor.get('same_offset_similarity', donor['similarity']):.0%} gelijk op dezelfde plekken)"
    return {"status": "failed", "code": "no_reliable_donor",
            "reason": f"Geen voorbeeld van deze software. Het meest gelijkende voorbeeld ({name}, project "
                      f"{pair.get('project_name') or donor.get('project', '')}) is {why}. In dit bestand liggen "
                      f"{toward} van {cells} waarden al aan de kant waar '{pair.get('tuned_version_name') or profile}' "
                      "ze heen brengt: dat zijn vrijwel zeker andere standaardwaarden, geen tuning. Overzetten zou die "
                      "waarden verkeerd zetten, daarom is niets gemaakt. Een WinOLS-project van deze software (met "
                      "deze tuning) in uw database lost dit op."}


def transfer(data: bytes, profile: str, package, *, hint: str = "", exclude: set[str] | None = None,
             skip: set[str] | None = None,
             family_floor: dict[str, float] | None = None,
             min_similarity: float = DEFAULT_MIN_SIMILARITY,
             min_coverage: float = DEFAULT_MIN_COVERAGE) -> dict[str, Any]:
    """Best transfer over the most similar donors. Returns a dict with
    ``status`` 'ok' (output, placed, donor, coverage) or 'failed' (reason)."""

    profile, strength = split_strength(profile)
    from .maps import NO_MAP_KNOWLEDGE_PARTS

    if NO_MAP_KNOWLEDGE_PARTS.intersection(profile.split("+")):
        min_coverage = 1.0  # never produce only part of an example-only feature
    donors = rank_donors(package, data, hint, profile, min_similarity, exclude, family_floor)
    if strength:  # only donors with a version of that strength, e.g. 'pops (hard)'
        allowed = strength_originals(package, profile, strength)
        donors = [d for d in donors if d["original_sha256"] in allowed]
        if not donors:
            return {"status": "failed", "code": "no_similar_original",
                    "reason": f"Geen vergelijkbaar origineel met een '{profile_label(f'{profile}#{strength}')}'-"
                              "versie in de bibliotheek."}
    if skip:  # applied after the (cached) ranking: asking for another donor costs no new search
        donors = [d for d in donors if d["original_sha256"] not in skip]
    if not donors:
        return {"status": "failed", "code": "no_similar_original",
                "reason": f"Geen vergelijkbaar origineel met '{profile}' in de bibliotheek "
                          f"(minimaal {min_similarity:.0%} gelijk)."}
    donors = (_prefer_closest_values(data, profile, package, donors, strength) if strength
              else _prefer_closest_values(data, profile, package, donors))
    maps_root = store_root_of(package)
    if maps_root is not None:  # the example that drove well on this very car comes first (see .audit)
        from .audit import proven_for

        known_good = proven_for(maps_root, hashlib.sha256(data).hexdigest(), profile)
        if known_good:
            first = [dict(d, car_proven=known_good.get("note", ""), car_proven_output=known_good.get("output_sha256"))
                     for d in donors
                     if d["original_sha256"] == known_good.get("donor_original")]
            donors = first + [d for d in donors if d["original_sha256"] != known_good.get("donor_original")]
    best = None
    suspect = None  # partial-presence finding from a donor with other software
    clean = False   # an earlier donor compared many recalculated cells and saw no tune in them
    # Donors sharing the numbers stay candidates behind the nearly identical ones.
    tried = donors[:MAX_DONORS_TRIED]
    tried += [d for d in donors[MAX_DONORS_TRIED:] if d.get("identity_confirmed")][:MAX_DONORS_TRIED // 2]
    listed = {d["original_sha256"] for d in tried}
    # Partial reads often fail on their size alone; they do not use up the places of other donors.
    tried += [d for d in donors if d["original_sha256"] not in listed
              and not d.get("exact_required")][:MAX_DONORS_FALLBACK - MAX_DONORS_TRIED]
    work = 0
    budget = EDIT_BUDGET * min(1.0, BUDGET_SIZE / max(1, len(data)))  # searching a larger file costs more per change
    for rank, donor in enumerate(tried):
        if work >= budget and rank >= 2 and donor["similarity"] < NEARLY_IDENTICAL:
            continue  # over budget only nearly identical images are still worth the search
        blob = package.load_variant(donor["variant_id"])
        pair = (choose_known_pair(blob, profile, donor["original_sha256"], strength) if strength
                else choose_known_pair(blob, profile, donor["original_sha256"]))
        if pair is None or not pair["edits"] or too_small_for_stage(profile, pair, donor.get("family_key", "")):
            continue
        work += len(pair["edits"])
        attested = None  # (places, projects): factory values of related software, proven by other originals
        against_donor = False  # ... of this software: its nearest originals hold this file's bytes, not the donor's
        named = edits_key(donor, pair)
        fraction, _large = tuned_presence(data, pair["edits"], named)
        decides = rank == 0 or best is None
        if decides and fraction >= 0.5:
            return {"status": "failed", "code": "already_tuned",
                    "reason": f"Dit bestand bevat al de wijzigingen van {pair.get('tuned_version_name') or profile} "
                              f"(zoals in project {pair.get('project_name', '')}). Open het originele bestand."}
        output, placed, missing = place_edits_once(data, pair["edits"], named, wider=uses_map_knowledge(profile))
        if missing and not donor.get("exact_required") and uses_map_knowledge(profile):
            records = load_records(maps_root, donor["original_sha256"], pair.get("tuned_sha256", ""))
            if records:
                output, placed, missing = place_by_maps(data, output, placed, missing, records)
        placed, fields = drop_signatures(data, output, placed)
        if uses_map_knowledge(profile):
            missing, more = split_integrity(missing, pair["edits"])
            fields += more
        if donor.get("exact_required"):
            # Accepted on identity or partial-read similarity alone: only
            # byte-identical placement of every change counts (no
            # recalculated maps, nothing missing).
            if missing or any(p["how"] == "omgerekend" for p in placed):
                continue
        present = [m for m in missing if m.get("present")]
        if not decides:
            missing = [m for m in missing if not m.get("present")] + [
                {"start": m["start"], "length": m["length"]} for m in present]
            present = []
        if (len(present) + fraction * len(pair["edits"])) / len(pair["edits"]) >= 0.5:
            return {"status": "failed", "code": "already_tuned",
                    "reason": f"Dit bestand is al getuned: de wijzigingen van "
                              f"{pair.get('tuned_version_name') or profile} zitten er al in. Open het originele bestand."}
        present_large = [m for m in present if m["length"] >= 8]
        edit_bytes = sum(len(e[1]) // 2 for e in pair["edits"])
        if present_large and uses_map_knowledge(profile) and (
                donor["similarity"] < SAME_SOFTWARE_SIMILARITY or donor.get("cross_size")):
            places = [(m["start"], m["start"] + m["length"]) for m in present_large]
            proven, by = stock_attested(package, data, places, {donor["original_sha256"]})
            if proven:  # the other software's tuned values are this file's factory values: left as they are
                attested = (len(places), by)
                present_large = []
        elif present_large and uses_map_knowledge(profile) and all("donor_start" in m for m in present_large):
            # Same software: only when the donor's original is the odd one out at every place.
            places = [(m["start"], m["start"] + m["length"], m["donor_start"]) for m in present_large]
            proven, by = stock_against_donor(package, data, places, donor["original_sha256"], set(exclude or ()))
            if proven:
                attested, against_donor = (len(places), by), True
                present_large = []
        if present_large:
            finding = {"status": "failed", "code": "partially_tuned",
                       "reason": f"{len(present_large)} kaart(en) in dit bestand zijn al aangepast zoals bij "
                                 f"{pair.get('tuned_version_name') or profile}; de rest niet. Een half bewerkt "
                                 "bestand wordt niet nog eens getuned (dat zou dubbel verhogen). Open het origineel."}
            if donor["similarity"] >= SAME_SOFTWARE_SIMILARITY and not donor.get("cross_size"):
                return finding
            # Other software or another read form (anchor similarity only):
            # its tuned values may simply be this file's stock values. Skip
            # this donor; reported as no_reliable_donor if no other donor works.
            suspect = suspect or {
                "status": "failed", "code": "no_reliable_donor",
                "reason": f"Geen betrouwbaar voorbeeld: het beste voorbeeld ({pair.get('tuned_version_name') or profile}, "
                          f"project {pair.get('project_name', '')}) is andere software of een andere uitleesvorm en "
                          f"heeft op {len(present_large)} kaart(en) al de waarden die dit bestand ook heeft. Of dit "
                          "bestand is deels getuned, of die software heeft andere standaardwaarden; daarom is "
                          "niets overgezet. Meer projecten van deze software in de bibliotheek lossen dit op."}
            continue
        missing = [m for m in missing if not m.get("present")]
        if suspect is not None and (missing or present or any(
                p["how"] in ("omgerekend", "kaart via assen") for p in placed)):
            continue  # after an alarm only changes on identical original bytes prove a stock file
        if max(map(len, _progress(data, pair["edits"], placed, "<H")), default=0) >= LARGE_BLOCK:
            suspect = suspect or {
                "status": "failed", "code": "no_reliable_donor",
                "reason": f"Geen betrouwbaar voorbeeld: een groot blok van het beste voorbeeld "
                          f"({pair.get('tuned_version_name') or profile}, project {pair.get('project_name', '')}) heeft in "
                          "dit bestand een heel andere inhoud. Dat wordt niet omgerekend."}
            continue
        cells, toward = moved_toward_tune(data, pair["edits"], placed)
        looked_clean = cells >= TOWARD_CELLS and toward < CLEAN_SHARE * cells
        share = TOWARD_SHARE if _other_software(donor) else TOWARD_SHARE_SAME
        if not (cells >= TOWARD_CELLS and toward >= share * cells):
            # (0, 0) unless one map or row on its own meets its thresholds
            cells, toward = one_map_moved(data, pair["edits"], placed)
        looked_clean = looked_clean and not cells
        if cells and uses_map_knowledge(profile) and (donor["similarity"] < NEARLY_IDENTICAL or _other_software(donor)):
            proven, by = stock_attested(package, data, toward_regions(data, pair["edits"], placed),
                                        {donor["original_sha256"]})
            if proven:  # factory values of related software, not a tune: no reason to refuse
                attested = (toward + (attested or (0, []))[0], by)
                cells = toward = 0
        elif cells and uses_map_knowledge(profile):
            starts = {(p["start"], p["end"]): p["donor_start"] for p in placed if p["how"] == "omgerekend"}
            places = [(s, e, starts[(s, e)]) for s, e in toward_regions(data, pair["edits"], placed)]
            proven, by = stock_against_donor(package, data, places, donor["original_sha256"], set(exclude or ()))
            if proven:  # same software, but the donor's original is the odd one out there: no tune in this file
                attested = (toward + (attested or (0, []))[0], sorted(set((attested or (0, []))[1]) | set(by)))
                against_donor = True
                cells = toward = 0
        if cells and _other_software(donor):
            # Measured against another read form or other software: stronger
            # stock values there prove nothing about this file (seen on a
            # 2 MB OBD read of a C 300 against 4 MB reads of a GLA 200).
            suspect = suspect or _other_stock_values(donor, pair, profile, toward, cells, len(data))
            continue
        if cells and clean:
            # A more similar donor saw no tune here: a suspicion, not a verdict.
            suspect = suspect or {
                "status": "failed", "code": "possibly_tuned",
                "reason": f"Dit bestand lijkt mogelijk al bewerkt: {toward} van de {cells} afwijkende waarden liggen "
                          f"al aan de kant waar '{pair.get('tuned_version_name') or profile}' ze heen brengt. Open "
                          "het origineel als je het hebt."}
            continue
        clean = clean or looked_clean
        if cells:
            finding = {"status": "failed", "code": "possibly_tuned",
                       "reason": f"Dit bestand lijkt al door een tuner bewerkt: {toward} van de {cells} afwijkende "
                                 f"waarden liggen al aan de kant waar '{pair.get('tuned_version_name') or profile}' ze "
                                 "heen brengt. Nog een keer tunen zou dubbel verhogen. Open het origineel."}
            if donor["similarity"] >= NEARLY_IDENTICAL and not donor.get("cross_size"):
                return finding
            # A stronger stock version of other software lies there as well:
            # only a donor on identical original bytes may still be used.
            suspect = suspect or finding
            continue
        total_bytes = edit_bytes - sum(m["length"] for m in fields)
        missing_bytes = sum(m["length"] for m in missing)
        coverage = 1 - missing_bytes / total_bytes if total_bytes else 0.0
        candidate = {"donor": donor, "pair": pair, "output": bytes(output), "placed": placed,
                     "missing": missing, "coverage": coverage, "integrity_fields": fields,
                     "attested": attested, "attested_against_donor": against_donor}
        if best is None or (coverage, donor["similarity"]) > (best["coverage"], best["donor"]["similarity"]):
            best = candidate
        if coverage >= 1.0:
            break
    if best is None:
        if suspect is not None:
            return suspect
        return {"status": "failed", "code": "no_similar_original",
                "reason": f"Vergelijkbare originelen gevonden, maar zonder '{profile}'-voorbeeld."}
    if best["coverage"] < min_coverage:
        if suspect is not None and suspect["code"] == "possibly_tuned":
            return suspect  # refused either way; the suspicion is what the user should check
        donor = best["donor"]
        alike = (f"{donor['size'] / 1048576:g} MB-uitlezing, alleen op gedeelde code gelijk" if donor.get("cross_size")
                 else f"{donor['similarity']:.1%} gelijk")
        return {"status": "failed", "code": "transfer_incomplete",
                "reason": f"Beste voorbeeld: {donor.get('vehicle') or donor.get('project')} "
                          f"({alike}). {len(best['missing'])} van "
                          f"{len(best['pair']['edits'])} wijzigingen konden niet veilig worden geplaatst "
                          f"({best['coverage']:.1%} overgezet; ingesteld minimum {min_coverage:.0%}).",
                "best": {k: best[k] for k in ("coverage",)} | {"missing": best["missing"][:20]}}
    best["status"] = "ok"
    best["output_sha256"] = hashlib.sha256(best["output"]).hexdigest()
    return best
