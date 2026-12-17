"""Input classification and ECU identification for raw read files.

Only facts derived from the bytes themselves (and identification tokens that
were learned from training originals) are used. File names are never trusted.
"""

from __future__ import annotations

import functools

import collections
import math
import re
from dataclasses import dataclass, field

# Identification fields from the WinOLS project metadata whose tokens are
# searched for in the binary. Their order is the order of the reasons shown.
IDENTITY_FIELDS = ("ecu_type", "hw_number", "hw_code", "sw_number", "sw_version")
_TOKEN_SPLIT = re.compile(r"[\s#()\[\],;/]+|(?<=[0-9A-Z])x(?=[A-Z0-9])")
_MIN_TOKEN = 6


@dataclass
class InputClassification:
    kind: str  # raw_image | ols_project | archive | encrypted | empty | text
    message: str
    entropy: float = 0.0
    details: dict = field(default_factory=dict)


def shannon_entropy(data: bytes) -> float:
    if not data:
        return 0.0
    total = len(data)
    try:
        import numpy

        counts = [c for c in numpy.bincount(numpy.frombuffer(data, dtype=numpy.uint8), minlength=256).tolist() if c]
    except ImportError:  # pragma: no cover - the app always has numpy
        counts = list(collections.Counter(data).values())
    return -sum(c / total * math.log2(c / total) for c in counts)


def classify_input(data: bytes) -> InputClassification:
    if not data:
        return InputClassification("empty", "Het bestand is leeg.")
    if data[:16] == b"\x0b\x00\x00\x00WinOLS File\x00":
        return InputClassification(
            "ols_project",
            "Dit is een WinOLS-project (.ols), geen uitlezing. Open het "
            "originele uitleesbestand uit AutoTuner.",
        )
    if data[:4] in (b"PK\x03\x04", b"PK\x05\x06") or data[:6] == b"7z\xbc\xaf\x27\x1c" \
            or data[:4] == b"Rar!":
        return InputClassification(
            "archive",
            "Dit is een gecomprimeerde container (ZIP/7z/RAR), mogelijk "
            "hernoemd naar .bin. Pak eerst het uitleesbestand uit.",
        )
    sample = data if len(data) <= 8 * 1024 * 1024 else data[: 8 * 1024 * 1024]
    entropy = shannon_entropy(sample)
    if len(data) >= 4096 and entropy > 7.985:
        return InputClassification(
            "encrypted",
            "De inhoud is vrijwel volledig willekeurig (entropie "
            f"{entropy:.3f} bit/byte): waarschijnlijk een versleuteld "
            "AutoTuner Slave-bestand. Laat het via de gekoppelde Master "
            "ontsleutelen en open daarna het onversleutelde origineel.",
            entropy,
        )
    printable = sum(1 for b in sample[:65536] if 32 <= b < 127 or b in (9, 10, 13))
    if printable / max(1, min(len(sample), 65536)) > 0.97 and len(data) < 16 * 1024 * 1024:
        return InputClassification(
            "text", "Dit is een tekstbestand (bijv. CSV/HEX-export), geen binaire uitlezing.",
            entropy,
        )
    return InputClassification("raw_image", "Binaire uitlezing.", entropy)


_GENERIC = {"MEDC17", "EDC17C", "EDC16C", "SIMOS1", "DELPHI", "BOSCH", "SIEMENS", "CONTINENTAL",
            "MARELLI", "DENSO", "VISTEON", "ORIGINAL", "UNKNOWN", "EPROM", "FLASH",
            "12A650"}  # Ford's base part number of every engine ECU (e.g. GK21-12A650-xx)
_DIGITS = "01234567890123456789"


def _counting(token: str) -> bool:
    """0123456789, 12345678, 9876543210: a placeholder, not a number."""

    return token.isdigit() and (token in _DIGITS or token in _DIGITS[::-1])


@functools.lru_cache(maxsize=1 << 20)  # asked half a million times per recognition
def _useful(token: str) -> bool:
    """Identification tokens must look like part/software numbers: enough
    letters/digits, at least one digit, not one repeated character and not a
    generic family name that occurs in many unrelated files."""

    alnum = sum(ch.isalnum() for ch in token)
    return (alnum >= _MIN_TOKEN and alnum / len(token) >= 0.7 and any(ch.isdigit() for ch in token)
            and len(set(token)) >= 3 and token.upper() not in _GENERIC and not _counting(token))


_VAG_PART = re.compile(r"\d[A-Z0-9]{2}9\d{5}[A-Z]{0,3}")
_ALNUM = frozenset(b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")


_TEXT_RUNS = re.compile(rb"[ -~]{4,}")
_TEXT_MIN_IMAGE = 64 * 1024
_DIGIT_RUNS = re.compile(rb"[0-9]+")
_ALNUM_RUNS = re.compile(rb"[0-9A-Za-z]+")
_IMAGES_KEPT = 4


class _Image:
    """What is looked up in one file: its text, whole numbers and words, and every answer so far.

    Opening a file checks tens of thousands of library tokens, once for every
    candidate tuning; the answers stay the same for the same bytes."""

    def __init__(self, image: bytes):
        self.image = image
        self.answers: dict[str, bool] = {}
        self.kept: dict[tuple, tuple[bool, object]] = {}
        self._text: bytes | None = None
        self._digits: frozenset[bytes] | None = None
        self._words: frozenset[bytes] | None = None

    @property
    def text(self) -> bytes:
        if self._text is None:
            self._text = b"\0".join(_TEXT_RUNS.findall(self.image))
        return self._text

    @property
    def digits(self) -> frozenset[bytes]:
        if self._digits is None:
            self._digits = frozenset(_DIGIT_RUNS.findall(self.text))
        return self._digits

    @property
    def words(self) -> frozenset[bytes]:
        if self._words is None:
            self._words = frozenset(_ALNUM_RUNS.findall(self.text))
        return self._words


_images: list[_Image] = []


def _image_of(image: bytes) -> _Image:
    for entry in _images:
        if entry.image is image:
            return entry
    image = bytes(image) if not isinstance(image, bytes) else image
    for entry in _images:
        if len(entry.image) == len(image) and entry.image == image:
            entry.image = image
            return entry
    entry = _Image(image)
    _images.insert(0, entry)
    del _images[_IMAGES_KEPT:]
    return entry


def library_key(package) -> tuple:
    """Names one loaded library version (for :func:`remembered`)."""

    name = getattr(package, "package_id", None)
    if name is None and isinstance(package, dict):
        name = package.get("package_id")
    return name, id(package)


def remembered(image: bytes, key: tuple, make):
    """``make()`` once per file and ``key`` (which names the library version):
    the same answer, or the same refusal, for every later question about it."""

    kept = _image_of(image).kept
    if key not in kept:
        try:
            kept[key] = (True, make())
        except Exception as exc:  # a refusal is an answer too
            kept[key] = (False, exc)
    ok, value = kept[key]
    if not ok:
        raise value.with_traceback(None)
    return value


def _in_text(raw: bytes, image: bytes) -> bool:
    """True when ``raw`` can only occur in the image's printable text."""

    return len(image) >= _TEXT_MIN_IMAGE and len(raw) >= 4 and all(32 <= b < 127 for b in raw)


def _searchable(image: bytes, raw: bytes) -> bytes:
    """The image's printable text when ``raw`` can only occur there.

    Runs are separated by a zero byte, so a match and the characters around it
    are the same as in the image itself; thousands of numbers are looked up in
    every file, and the text is a small part of it."""

    if not _in_text(raw, image):
        return image
    return _image_of(image).text


def token_in(token: str, image: bytes) -> bool:
    """True when ``token`` literally occurs in ``image``.

    VAG part numbers must occur as a whole number: '8V0906259' is NOT found in
    '8V0906259R' (another revision index, other software). Plain substring
    search made such prefixes match and selected unrelated variants."""

    entry = _image_of(image)
    answer = entry.answers.get(token)
    if answer is None:
        answer = entry.answers[token] = _token_in(token, entry)
    return answer


def _token_in(token: str, entry: _Image) -> bool:
    raw = token.encode("latin-1", "ignore")
    if not raw:
        return False
    image = entry.image
    in_text = _in_text(raw, image)
    if in_text and raw.isdigit():
        # a whole number in the text: not part of a longer number
        return raw in entry.digits
    vag = _VAG_PART.fullmatch(token.upper())
    if in_text and vag and raw.isalnum():
        return raw in entry.words
    image = entry.text if in_text else image
    if token.isdigit():
        # Software numbers such as 031471 must not be part of a longer number.
        pos = image.find(raw)
        while pos >= 0:
            before = image[pos - 1] if pos > 0 else None
            after = image[pos + len(raw)] if pos + len(raw) < len(image) else None
            if not (before is not None and 48 <= before <= 57) and not (after is not None and 48 <= after <= 57):
                return True
            pos = image.find(raw, pos + 1)
        return False
    if not vag:
        return raw in image
    pos = image.find(raw)
    while pos >= 0:
        before = image[pos - 1] if pos > 0 else None
        after = image[pos + len(raw)] if pos + len(raw) < len(image) else None
        if before not in _ALNUM and after not in _ALNUM:
            return True
        pos = image.find(raw, pos + 1)
    return False


def tokens_for(value: str) -> list[str]:
    tokens = []
    for token in _TOKEN_SPLIT.split(value):
        token = token.strip("-_.!?*")
        if _useful(token) and token not in tokens:
            tokens.append(token)
    return tokens


def learn_identity(metadata: dict[str, str], image: bytes) -> dict[str, list[str]]:
    """Return per identity field the tokens that literally occur in ``image``."""

    found: dict[str, list[str]] = {}
    for field_name in IDENTITY_FIELDS:
        value = metadata.get(field_name, "")
        present = [t for t in tokens_for(value) if token_in(t, image)]
        if present:
            found[field_name] = present
    return found


def match_identity(identity: dict[str, list[str]], image: bytes) -> dict[str, dict[str, list[str]]]:
    result: dict[str, dict[str, list[str]]] = {}
    for field_name, tokens in identity.items():
        hit = [t for t in tokens if token_in(t, image)]
        miss = [t for t in tokens if t not in hit]
        result[field_name] = {"found": hit, "missing": miss}
    return result
