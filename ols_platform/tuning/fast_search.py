"""The same comparisons as :mod:`.transfer` and :mod:`.identity`, for the whole library at once.

Opening a file compared it with every original (310,000) in a Python loop: 10-23 s per file (17 Dec 2026).
Here the comparisons are done on numpy arrays and looked-up sets; every score is the same number. Only the
originals that can still matter are handed back to the careful code. Without numpy the old way is used.
"""

from __future__ import annotations

import base64
from typing import Any, Iterable

try:
    import numpy as np
except ImportError:  # pragma: no cover - the app always has numpy
    np = None

from .package import ANCHOR_SIZE, FP_SAMPLES

ROWS = 4096           # originals compared per step (16 MB of fingerprints)
USUAL_SIZE = 1000     # originals of one file size from which its array is made when the library is loaded
TABLE_BITS = 24       # of the table that rules out nearly every word of a file before the exact look-up
_MUL = 0x9E3779B97F4A7C15
GRAM = 6              # every identification token has at least this many characters
TEXT_MIN = 64 * 1024  # below this size identity.token_in searches the bytes themselves


class _Originals:
    """The fingerprints of one library version as arrays (per file size, made on first use)."""

    def __init__(self, entries: list[dict[str, Any]]) -> None:
        self.entries = entries
        self.sizes = np.array([e["size"] for e in entries], dtype=np.int64)
        self.has_anchors = np.array([bool(e.get("anchors")) for e in entries], dtype=bool)
        self._per_size: dict[int, tuple] = {}

    def of_size(self, size: int) -> tuple | None:
        """(numbers of the originals, their words, how many words say something) or None: use the old way."""

        if size not in self._per_size:
            numbers = np.flatnonzero(self.sizes == size)
            blobs = [base64.b64decode(self.entries[i]["fp"]) for i in numbers.tolist()]
            if any(len(b) != FP_SAMPLES * 4 for b in blobs):
                self._per_size[size] = None
            else:
                words = np.frombuffer(b"".join(blobs), dtype="<u4").reshape(len(blobs), FP_SAMPLES)
                useful = np.empty(len(blobs), dtype=np.int64)
                for at in range(0, len(blobs), ROWS):
                    useful[at:at + ROWS] = np.count_nonzero(_informative(words[at:at + ROWS]), axis=1)
                self._per_size[size] = (numbers, words, useful)
        return self._per_size[size]


def _informative(words):
    """False for a word of four equal bytes (padding, uniform fill)."""

    return words != (words & 0xFF) * np.uint32(0x01010101)


def originals(package) -> _Originals | None:
    if np is None:
        return None
    found = getattr(package, "_fast_originals", None)
    if found is None:
        found = _Originals(package.fingerprints())
        try:
            package._fast_originals = found
        except AttributeError:
            pass
    return found


def same_offset_scores(package, size: int, input_fp: bytes):
    """Per original of the library :func:`transfer.similarity` with this file; -1 for another size.
    None: not possible this way."""

    prints = originals(package)
    if prints is None or len(input_fp) != FP_SAMPLES * 4:
        return None
    group = prints.of_size(size)
    if group is None:
        return None
    numbers, words, useful = group
    own = np.frombuffer(input_fp, dtype="<u4")
    counts = _informative(own)  # an equal word says as much in the one as in the other
    out = np.full(len(prints.sizes), -1.0)
    equal = np.empty(len(numbers), dtype=np.int64)
    for at in range(0, len(numbers), ROWS):
        equal[at:at + ROWS] = np.count_nonzero((words[at:at + ROWS] == own) & counts, axis=1)
    out[numbers] = np.divide(equal, useful, out=np.zeros(len(numbers)), where=useful > 0)
    return out


class _Keys:
    """The anchor words of every original, sorted once, with a table that says 'certainly not one of them'."""

    def __init__(self, keys, starts) -> None:
        keys = np.frombuffer(keys, dtype=np.uint64) if len(keys) else np.empty(0, dtype=np.uint64)
        starts = np.array(starts, dtype=np.int64)
        self.unique, self.inverse = np.unique(keys, return_inverse=True)
        self.starts, self.counts = starts[:-1], np.diff(starts)
        self.table = np.zeros(1 << TABLE_BITS, dtype=bool)
        self.table[_slot(self.unique)] = True


def _slot(words):
    return (words * np.uint64(_MUL)) >> np.uint64(64 - TABLE_BITS)


def anchor_shares(package, data: bytes, index: tuple):
    """:func:`transfer.prescreen` for all originals at once (an array), or None."""

    if np is None:
        return None
    keys = getattr(package, "_fast_keys", None)
    if keys is None:
        keys = _Keys(index[0], index[1])
        try:
            package._fast_keys = keys
        except AttributeError:
            pass
    present = np.zeros(len(keys.unique) + 1, dtype=np.int64)
    if len(keys.unique):
        for shift in range(min(8, len(data))):
            words = np.frombuffer(data, dtype="<u8", offset=shift, count=(len(data) - shift) // 8)
            words = words[keys.table[_slot(words)]]
            at = np.searchsorted(keys.unique, words)
            at[at == len(keys.unique)] = 0
            present[at[keys.unique[at] == words]] = 1
    running = np.concatenate(([0], np.cumsum(present[keys.inverse]))) if len(keys.inverse) else np.zeros(1, dtype=np.int64)
    found = running[keys.starts + keys.counts] - running[keys.starts]
    return np.divide(found, keys.counts, out=np.zeros(len(found)), where=keys.counts > 0)


# ----- anchor snippets --------------------------------------------------------

PLACES = 64  # a word that stands in more places than this (fills, zeros) is not used to look a snippet up


class _Places:
    """Where every 8-byte word that starts at a multiple of 4 stands in one file, sorted by word."""

    def __init__(self, data: bytes) -> None:
        self.data, self.searched = data, {}
        count = (len(data) - 4) // 4
        words = np.empty(count, dtype=np.uint64)
        even = np.frombuffer(data, dtype="<u8", count=len(data) // 8)
        odd = np.frombuffer(data, dtype="<u8", offset=4, count=(len(data) - 4) // 8)
        words[0::2], words[1::2] = even, odd
        order = np.argsort(words, kind="stable")
        self.plain, self.words, self.at = words, words[order], order.astype(np.uint32)  # ``at`` counts in fours
        self.bytes = np.frombuffer(data, dtype=np.uint8)

    def found(self, snippets):
        """Per row of ``snippets`` (16 bytes each): does it stand anywhere in the file?

        An occurrence puts its windows that start at a multiple of 4 in the file among the words, for one of
        the four alignments. Per alignment the window with the fewest places is compared in full."""

        total = len(snippets)
        out, ask = np.zeros(total, dtype=bool), np.zeros(total, dtype=bool)
        windows = {j: snippets[:, j:j + 8].copy().view("<u8").reshape(total) for j in range(ANCHOR_SIZE - 7)}
        table = np.stack([windows[j] for j in range(ANCHOR_SIZE - 7)])
        spans = {j: (np.searchsorted(self.words, w, "left"), np.searchsorted(self.words, w, "right"))
                 for j, w in windows.items()}
        for first in range(4):
            begin, amount, offset = None, None, None
            for j in range(first, ANCHOR_SIZE - 7, 4):
                left, right = spans[j]
                many = right - left
                if begin is None:
                    begin, amount, offset = left.copy(), many.copy(), np.full(total, j)
                else:
                    better = many < amount
                    begin[better], amount[better], offset[better] = left[better], many[better], j
            ask |= amount > PLACES
            rows = np.flatnonzero((amount > 0) & (amount <= PLACES) & ~out)
            if not len(rows):
                continue
            n = amount[rows]
            owner = np.repeat(rows, n)
            step = np.arange(len(owner)) - np.repeat(np.cumsum(n) - n, n)
            place, window = self.at[np.repeat(begin[rows], n) + step].astype(np.int64), np.repeat(offset[rows], n)
            # the window next to it must stand next to it: that leaves few to compare in full
            beside = np.where(window + 4 < ANCHOR_SIZE - 7, 1, -1)
            near = place + beside
            fits = (near >= 0) & (near < len(self.plain))
            owner, place, window, beside, near = (x[fits] for x in (owner, place, window, beside, near))
            fits = self.plain[near] == table[window + 4 * beside, owner]
            owner, start = owner[fits], place[fits] * 4 - window[fits]
            inside = (start >= 0) & (start + ANCHOR_SIZE <= len(self.data))
            owner, start = owner[inside], start[inside]
            same = (self.bytes[start[:, None] + np.arange(ANCHOR_SIZE)] == snippets[owner]).all(axis=1)
            out[owner[same]] = True
        for row in np.flatnonzero(ask & ~out).tolist():  # only common words: search the file itself
            snippet = snippets[row].tobytes()  # many originals share these
            hit = self.searched.get(snippet)
            if hit is None:
                hit = self.searched[snippet] = snippet in self.data
            out[row] = hit
        return out


def shifted_share(memo: dict[str, Any], data: bytes, anchor_blob: bytes, give_up_below: float) -> float | None:
    """:func:`transfer.shifted_similarity`, all snippets at once; None: use the old way."""

    count = len(anchor_blob) // ANCHOR_SIZE
    if np is None or not count or len(anchor_blob) % ANCHOR_SIZE or len(data) < TEXT_MIN or len(data) % 8:
        return None
    places = memo.get("sorted_places")
    if places is None:
        places = memo["sorted_places"] = _Places(data)
    snippets = np.frombuffer(anchor_blob, dtype=np.uint8).reshape(count, ANCHOR_SIZE)
    snippets = snippets[np.concatenate([np.arange(phase, count, 4) for phase in range(4)])]
    quarter = max(1, count // 4)
    found = int(np.count_nonzero(places.found(snippets[:quarter])))
    if found / quarter < give_up_below or quarter == count:
        return found / count
    return (found + int(np.count_nonzero(places.found(snippets[quarter:])))) / count


# ----- identification numbers ------------------------------------------------

class _Tokens:
    """Which software variants name which identification token."""

    def __init__(self, package) -> None:
        from .identity import _VAG_PART, _useful

        self.variants = list(package.variants())
        self.where: dict[str, list[int]] = {}
        for number, (family, variant) in enumerate(self.variants):
            own = {t for values in (variant.get("identity") or {}).values() for t in values if _useful(t)}
            own.update(t for t in (family.get("family_identity") or {}).get("ecu_type", []) if _useful(t))
            for token in own:
                self.where.setdefault(token, []).append(number)
        self.whole: dict[bytes, list[str]] = {}  # must be a whole number or word of the file
        self.part: dict[bytes, list[str]] = {}   # may stand anywhere: by its first characters
        self.other: list[str] = []
        for token in self.where:
            raw = token.encode("latin-1", "ignore")
            if len(raw) < GRAM or not all(32 <= b < 127 for b in raw):
                self.other.append(token)
            elif raw.isdigit() or (_VAG_PART.fullmatch(token.upper()) and raw.isalnum()):
                self.whole.setdefault(raw, []).append(token)
            else:
                self.part.setdefault(raw[:GRAM], []).append(token)


def _tokens(package) -> _Tokens:
    found = getattr(package, "_fast_tokens", None)
    if found is None:
        found = _Tokens(package)
        try:
            package._fast_tokens = found
        except AttributeError:
            pass
    return found


def _candidates(index: _Tokens, data: bytes) -> Iterable[str]:
    """Every token that can occur in ``data`` (and a few that do not)."""

    from .identity import _image_of

    if len(data) < TEXT_MIN:
        return index.where
    image = _image_of(data)
    text = image.text
    out = list(index.other)
    for raw in index.whole.keys() & (image.digits | image.words):
        out.extend(index.whole[raw])
    for first in index.part.keys() & {text[i:i + GRAM] for i in range(len(text) - GRAM + 1)}:
        out.extend(index.part[first])
    return out


def touched_variants(package, data: bytes) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(family, variant) of every software variant with at least one identification token in ``data``, in the
    order of the library. The others say nothing about this file."""

    from .identity import library_key, remembered, token_in

    def make() -> list[tuple[dict[str, Any], dict[str, Any]]]:
        index = _tokens(package)
        numbers: set[int] = set()
        for token in _candidates(index, data):
            if token_in(token, data):
                numbers.update(index.where[token])
        return [index.variants[i] for i in sorted(numbers)]

    return remembered(data, ("touched_variants", *library_key(package)), make)


def prepare(package) -> None:
    """The token index and the fingerprint arrays of the usual file sizes, ahead (a rare size on first use)."""

    _tokens(package)
    prints = originals(package)
    if prints is not None:
        sizes, counts = np.unique(prints.sizes, return_counts=True)
        for size in sizes[counts >= USUAL_SIZE].tolist():
            prints.of_size(size)
    if hasattr(package, "open_directory"):
        package.open_directory()


__all__ = ["ANCHOR_SIZE", "anchor_shares", "originals", "prepare", "same_offset_scores", "touched_variants"]
