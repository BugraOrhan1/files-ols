"""OLS Tuner desktop app (Dutch).

Main window: three clear steps – choose original, choose tuning, make tuned
BIN – with an immediate recognition check as soon as a file is opened.
The "Bibliotheek" window holds library management on tabs: source folders
(add with a folder picker), overview, packages and checksum contracts.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from .fileio import read_json, write_json
from . import SOFTWARE_VERSION
from .export import ExportBlocked, export_result
from .background import read_status, request_stop, start_background
from .diagnostics import app_logger, close_logger, create_bundle, flush_logger
from .offthread import OffThread, stall_text
from .practice import family_line, read_stats, stats_for_package, summary_line
from .generate import GenerationRejected, GenerationResult, available_profiles, generate
from .ols_versions import profile_label
from .strength import POP_MAX, POP_MIN, pop_factor, strength_label
from .package import PackageStore, contract_for, write_package
from .library import source_line, source_totals

DEFAULT_SOURCES = [
    "Database 1=\\\\Dell\\d\\Database 1",
    "Database 2=\\\\Dell\\d\\Database 2",
    "Database 3=\\\\Dell\\d\\Database 3",
    "Database 4=\\\\Dell\\d\\Database 4",
    "Default=\\\\Dell\\d\\Default",
]

COLORS = {  # background, text, strip
    "info": ("#16233f", "#a8e4ff", "#3ee6ff"),
    "ok": ("#0f2e2a", "#8af5cc", "#00d49a"),
    "warn": ("#382414", "#ffd08f", "#ff9a3c"),
    "error": ("#3b1324", "#ffa3bf", "#ff3b6b"),
}

EVIDENCE_LABELS = {
    "KNOWN_PAIR": "Bekend origineel – exact de tuning uit uw database",
    "MULTI_PROJECT": "Geleerde tuning (meerdere projecten van deze software)",
    "REPRODUCTION_ONLY": "Geleerde tuning (slechts één project van deze software – extra controle aanbevolen)",
    "COMBINED": "Samengesteld uit losse tunes – controleer het resultaat",
    "DONOR_TRANSFER": "Overgezet van het meest gelijkende bestand uit uw database – controleer het resultaat",
    "TEST": "TEST – niet bewezen voor dit bestand: eerst op de auto testen en loggen",
}

TEST_SUFFIX = " (TEST)"


def test_choices(profiles: list[str]) -> list[str]:
    """Tunings that are not proven for this file but can be tried as a TEST:
    Stage 1, Stage 2 and the extras the app knows, also for a file the
    library knows nothing of (never emission tunes)."""

    from .compose import COMBINABLE

    stages = [p for p in ("stage1", "stage2") if p not in profiles]
    return stages + [p for p in COMBINABLE if p not in profiles]


def unknown_file_choices(error) -> list[str]:
    """TEST choices when the file was not recognised at all; none for input that
    is no readable ECU image (encrypted, empty, a project file, ...)."""

    code = getattr(error, "code", "")
    return test_choices([]) if code and not code.startswith("input_") else []


def split_source(entry: str) -> tuple[str, str]:
    if "=" in entry:
        name, path = entry.split("=", 1)
        return name.strip(), path.strip()
    return Path(entry).name or entry, entry


class Settings:
    def __init__(self, store: PackageStore) -> None:
        self.path = store.root / "settings.json"
        self.data = {
            "output_dir": str(Path.home() / "Documents" / "OLS Tuner uitvoer"),
            "sources": list(DEFAULT_SOURCES),
            "py_ols": "",
            "exports": "",
            "source_stats": {},
            "min_similarity": 70,
            "min_coverage": 100,
        }
        stored = read_json(self.path, {})
        if isinstance(stored, dict):
            self.data.update(stored)

    def save(self) -> None:
        try:
            write_json(self.path, self.data, indent=2)
        except OSError:
            pass  # settings are retried on the next save


def open_path(path: Path) -> None:
    if path.is_dir():
        path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


PALETTE = {  # "Neon Nacht": dark night-purple, hot-pink accent, sunset stripe under the header
    "bg": "#140f24", "card": "#1e1735", "border": "#3a2d5c", "text": "#f4eefe", "muted": "#a99cc8",
    "accent": "#f0177a", "accent_hover": "#ff3d93", "accent_press": "#c40f62", "accent_soft": "#40204f",
    "header": "#0b0816", "header_text": "#ffffff", "header_muted": "#c4a8e8", "header_button": "#2a1f47",
    "header_button_hover": "#3d2d66", "disabled": "#4a3f66", "hover": "#2b2148", "button": "#261d40",
    "note": "#3ee6ff", "on_accent": "#ffffff",
}
SUNSET = ("#6a1bd1", "#b5179e", "#f0177a", "#ff5a3c", "#ff9a3c", "#ffd23c")  # stripe colours, left to right
FONT = "Segoe UI"
DISPLAY_FONT = "Segoe UI Black"


def _style(root) -> None:
    """A flat, dark neon theme: night-purple background, darker cards, one hot-pink accent."""

    from tkinter import ttk

    p = PALETTE
    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")  # the only built-in theme that takes colours everywhere
    root.configure(bg=p["bg"])
    # the drop-down list of a combobox is a plain Tk listbox: colour it through the option database
    root.option_add("*TCombobox*Listbox.background", p["card"])
    root.option_add("*TCombobox*Listbox.foreground", p["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", p["accent"])
    root.option_add("*TCombobox*Listbox.selectForeground", p["on_accent"])
    style.configure(".", font=(FONT, 10), background=p["bg"], foreground=p["text"], bordercolor=p["border"],
                    lightcolor=p["border"], darkcolor=p["border"], troughcolor=p["hover"], focuscolor=p["accent"],
                    selectbackground=p["accent"], selectforeground=p["on_accent"], insertcolor=p["text"],
                    fieldbackground=p["card"], arrowcolor=p["text"], indicatorbackground=p["card"],
                    indicatorforeground=p["accent"])
    style.configure("TFrame", background=p["bg"])
    style.configure("TLabel", background=p["bg"], foreground=p["text"])
    style.configure("Title.TLabel", font=(FONT, 18, "bold"))
    style.configure("Sub.TLabel", foreground=p["muted"])
    style.configure("Muted.TLabel", foreground=p["muted"], font=(FONT, 9))
    style.configure("Big.TLabel", font=(FONT, 11, "bold"))
    # header bar
    style.configure("Header.TFrame", background=p["header"])
    style.configure("HeaderTitle.TLabel", background=p["header"], foreground=p["header_text"], font=(DISPLAY_FONT, 20))
    style.configure("HeaderSub.TLabel", background=p["header"], foreground=p["header_muted"], font=(FONT, 9))
    style.configure("HeaderNote.TLabel", background=p["header"], foreground=p["note"], font=(FONT, 9))
    style.configure("Header.TButton", background=p["header_button"], foreground=p["header_text"], borderwidth=0,
                    padding=(14, 7), font=(FONT, 10))
    style.map("Header.TButton", background=[("pressed", p["header"]), ("active", p["header_button_hover"])])
    # cards
    style.configure("Card.TFrame", background=p["card"], borderwidth=1, relief="solid")
    style.configure("CardInner.TFrame", background=p["card"])
    style.configure("Card.TLabel", background=p["card"])
    style.configure("CardTitle.TLabel", background=p["card"], font=(FONT, 12, "bold"))
    style.configure("CardBig.TLabel", background=p["card"], font=(FONT, 11, "bold"))
    style.configure("CardMuted.TLabel", background=p["card"], foreground=p["muted"], font=(FONT, 9))
    # buttons
    style.configure("TButton", background=p["button"], foreground=p["text"], borderwidth=1, relief="flat",
                    bordercolor=p["border"], lightcolor=p["button"], darkcolor=p["button"], padding=(14, 7),
                    focusthickness=0)
    style.map("TButton", background=[("disabled", p["bg"]), ("pressed", p["accent_soft"]), ("active", p["hover"])],
              lightcolor=[("active", p["hover"])], darkcolor=[("active", p["hover"])],
              foreground=[("disabled", p["disabled"])], bordercolor=[("active", p["accent"])])
    style.configure("Primary.TButton", background=p["accent"], foreground=p["on_accent"], borderwidth=0,
                    font=(FONT, 11, "bold"), padding=(22, 10))
    style.map("Primary.TButton",
              background=[("disabled", p["disabled"]), ("pressed", p["accent_press"]), ("active", p["accent_hover"])],
              foreground=[("disabled", p["muted"])])
    style.configure("Link.TButton", background=p["bg"], foreground=p["accent"], borderwidth=0, padding=(8, 4))
    style.map("Link.TButton", background=[("active", p["hover"])], foreground=[("active", p["accent_hover"])])
    # inputs, lists, tabs
    style.configure("TCombobox", fieldbackground=p["card"], background=p["button"], foreground=p["text"],
                    padding=(8, 6), arrowsize=14)
    style.map("TCombobox", fieldbackground=[("readonly", p["card"]), ("disabled", p["bg"])],
              selectbackground=[("readonly", p["card"])], selectforeground=[("readonly", p["text"])],
              bordercolor=[("focus", p["accent"])])
    style.configure("TEntry", fieldbackground=p["card"], foreground=p["text"], padding=(6, 5))
    style.map("TEntry", bordercolor=[("focus", p["accent"])])
    style.configure("TSpinbox", fieldbackground=p["card"], foreground=p["text"], background=p["button"])
    style.configure("TNotebook", background=p["bg"], borderwidth=0, tabmargins=(0, 4, 0, 0),
                    bordercolor=p["border"], lightcolor=p["border"], darkcolor=p["border"])
    style.configure("TNotebook.Tab", background=p["bg"], foreground=p["muted"], padding=(16, 8), borderwidth=0,
                    bordercolor=p["border"], lightcolor=p["border"], darkcolor=p["border"])
    style.map("TNotebook.Tab", background=[("selected", p["card"]), ("active", p["hover"])],
              lightcolor=[("selected", p["accent"]), ("", p["border"])],
              foreground=[("selected", p["accent"])])
    style.configure("Treeview", rowheight=28, background=p["card"], fieldbackground=p["card"], foreground=p["text"],
                    borderwidth=0)
    style.map("Treeview", background=[("selected", p["accent_soft"])], foreground=[("selected", p["text"])])
    style.configure("Treeview.Heading", background=p["bg"], foreground=p["muted"], font=(FONT, 9, "bold"),
                    relief="flat", padding=(6, 6))
    style.configure("TLabelframe", background=p["bg"], bordercolor=p["border"])
    style.configure("TLabelframe.Label", background=p["bg"], font=(FONT, 10, "bold"))
    style.configure("Step.TLabelframe.Label", font=(FONT, 11, "bold"))
    style.configure("Horizontal.TProgressbar", background=p["accent"], troughcolor=p["hover"], thickness=8,
                    borderwidth=0)
    style.configure("TCheckbutton", background=p["bg"], foreground=p["text"])
    style.map("TCheckbutton", background=[("active", p["bg"])])
    style.configure("TRadiobutton", background=p["bg"], foreground=p["text"])
    style.map("TRadiobutton", background=[("active", p["bg"])])
    style.configure("TScrollbar", background=p["button"], troughcolor=p["bg"], borderwidth=0, arrowsize=12,
                    arrowcolor=p["muted"])
    style.map("TScrollbar", background=[("active", p["hover"])])


def _sunset_stripe(parent, height: int = 4):
    """A thin left-to-right sunset gradient, redrawn when the window is resized."""

    import tkinter as tk

    canvas = tk.Canvas(parent, height=height, highlightthickness=0, bd=0, bg=PALETTE["header"])

    def mix(a: str, b: str, t: float) -> str:
        ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
        cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
        return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb))

    def draw(event=None) -> None:
        width = max(1, canvas.winfo_width())
        canvas.delete("all")
        stops = len(SUNSET) - 1
        step = 4
        for x in range(0, width, step):
            pos = x / max(1, width - 1) * stops
            i = min(int(pos), stops - 1)
            canvas.create_rectangle(x, 0, x + step, height, width=0, fill=mix(SUNSET[i], SUNSET[i + 1], pos - i))

    canvas.bind("<Configure>", draw)
    return canvas


def versions_avoid(result) -> set[str]:
    """What a next version must not reuse: this version's source and tune, and its size as a limit."""

    identity = result.identity
    return {identity["source"], f"tune:{identity['tune_sha256']}", f"bytes:{identity['changed_bytes']}"}


def read_mode(path: Path | None) -> str | None:
    """'bench', 'boot' or 'obd' from an AutoTuner file name (e.g. ..._Bench_NR.bin, ..._OBD_VR.bin)."""

    import re

    name = path.name.lower() if path is not None else ""
    if re.search(r"(^|[^a-z])(boot|bootmode|bsl|bdm)([^a-z]|$)", name):
        return "boot"
    if re.search(r"(^|[^a-z])bench([^a-z]|$)", name):
        return "bench"
    if re.search(r"(^|[^a-z])obd([^a-z]|$)", name):
        return "obd"
    return None


BACKUP_CHECKSUM_NOTE = (
    "LET OP – {mode}-uitlezing: AutoTuner zegt zelf dat je bij gewijzigde gegevens uit een bench/boot-backup de "
    "checksum eerst moet corrigeren voor het schrijven. Corrigeer de getunede BIN in WinOLS (checksummodule) en "
    "controleer hem daarna met 'Checksum controleren…' voordat je schrijft. Zo voorkom je een ECU die niet meer "
    "start.")


def result_lines(result, original: bytes | None, path: Path | None, stats: dict, damos: list) -> list[str]:
    """Everything the user reads about a prepared tune (app window and web page alike).
    Damos map names are also added to the result's notes, so they end up in the report."""

    lines = [EVIDENCE_LABELS.get(result.evidence_level, result.evidence_level)]
    lines.extend(result.notes)
    if original is not None:
        from .export import overview_note

        overview = overview_note(original, result.output)
        if overview:
            lines.append(overview)
    lines.append(f"Tuning: {profile_label(result.profile)}  ·  ECU: {result.identity['family']}  ·  "
                 f"{len(result.changes)} gebieden worden aangepast.")
    practice = family_line(stats_for_package(stats, result.package_id), result.family_key, result.profile)
    if practice:
        lines.append(practice)
    mode = read_mode(path)
    if mode in ("bench", "boot"):
        lines.insert(0, BACKUP_CHECKSUM_NOTE.format(mode=mode.capitalize()))
    if damos and original is not None:
        from .damos import note as damos_note

        named = damos_note(original, [(c["start"], c["end"]) for c in result.changes], damos)
        if named and named not in result.notes:
            result.notes.append(named)  # also in the report
            lines.append(named)
    return lines


def bin_name(stem: str, result, version: int = 1) -> str:
    """File name of a tuned BIN: tuning, strength, TEST, version and the first bytes of its hash."""

    tag = "".join(ch if ch.isalnum() else "-" for ch in profile_label(result.profile)).strip("-")
    strength = result.identity.get("strength")
    if strength:
        tag += f"_sterkte{round(strength * 100)}"
    if result.evidence_level == "TEST":
        tag += "_TEST"
    suffix = f"_v{version}" if version > 1 else ""
    return f"{stem}_{tag}{suffix}_{result.output_sha256[:8]}.bin".replace("--", "-")


def version_choices(versions: list[dict]) -> dict[str, str]:
    """Label -> profile@pair for every separate version of this exact original
    (e.g. two kinds of pop & bang), shown under the tuning they belong to."""

    several = [v for v in versions if sum(w["profile"] == v["profile"] for w in versions) > 1]
    out: dict[str, str] = {}
    for v in several:
        label = f"   {profile_label(v['profile'])} – versie: {v['name'][:70]}"
        number = 2
        while label in out:  # two versions with the same name stay two choices
            label = f"   {profile_label(v['profile'])} – versie: {v['name'][:70]} ({number})"
            number += 1
        out[label] = f"{v['profile']}@{v['pair_id']}"
    return out


def new_version_note(number: int) -> str:
    return (f"VERSIE {number}: een andere echte tune uit de bibliotheek dan versie 1"
            f"{'' if number == 2 else f' t/m {number - 1}'} (ander voorbeeld, andere bytes). Niet verzonnen; "
            "controleer hem zoals altijd voor het flashen.")


def _card(parent, number: int, title: str, hint: str = ""):
    """A white card with a numbered badge; returns the frame for its content."""

    import tkinter as tk
    from tkinter import ttk

    card = ttk.Frame(parent, style="Card.TFrame", padding=(16, 14))
    head = ttk.Frame(card, style="CardInner.TFrame")
    head.pack(fill="x")
    tk.Label(head, text=str(number), bg=PALETTE["accent"], fg=PALETTE["on_accent"], font=(FONT, 10, "bold"),
             width=2, padx=2, pady=1).pack(side="left")
    ttk.Label(head, text=title, style="CardTitle.TLabel").pack(side="left", padx=(10, 0))
    if hint:
        ttk.Label(head, text=hint, style="CardMuted.TLabel").pack(side="right")
    body = ttk.Frame(card, style="CardInner.TFrame")
    body.pack(fill="x", pady=(12, 0))
    return card, body


class MessagePanel:
    """Status message: soft background, coloured strip on the left, and a
    moving bar while something is being worked on."""

    def __init__(self, parent) -> None:
        import tkinter as tk
        from tkinter import ttk

        bg = PALETTE["bg"]  # blends in until the first message is shown
        self.frame = tk.Frame(parent, bd=0, highlightthickness=0, bg=bg)
        self.strip = tk.Frame(self.frame, width=5, bd=0, highlightthickness=0, bg=bg)
        self.strip.pack(side="left", fill="y")
        inner = tk.Frame(self.frame, bd=0, highlightthickness=0, bg=bg)
        inner.pack(side="left", fill="both", expand=True)
        self.inner = inner
        self.title = tk.Label(inner, anchor="w", justify="left", font=(FONT, 11, "bold"), bg=bg)
        self.body = tk.Label(inner, anchor="w", justify="left", font=(FONT, 10), wraplength=700, bg=bg)
        self.title.pack(fill="x", padx=14, pady=(10, 0))
        self.body.pack(fill="x", padx=14, pady=(2, 10))
        self.progress = ttk.Progressbar(inner, mode="indeterminate", style="Horizontal.TProgressbar")
        self.busy = False
        self.text = ""
        self.frame.bind("<Configure>", lambda e: self.body.configure(wraplength=max(300, e.width - 40)), add="+")

    def show(self, kind: str, title: str, body: str = "") -> None:
        bg, fg, strip = COLORS[kind]
        for widget in (self.frame, self.inner):
            widget.configure(bg=bg)
        self.strip.configure(bg=strip)
        self.title.configure(text=title, bg=bg, fg=fg)
        self.body.configure(text=body, bg=bg, fg=fg)
        self.text = f"{title}\n{body}"

    def set_busy(self, busy: bool) -> None:
        if busy and not self.busy:
            self.progress.pack(fill="x", padx=14, pady=(0, 12))
            self.progress.start(12)
        elif not busy and self.busy:
            self.progress.stop()
            self.progress.pack_forget()
        self.busy = busy


class TunerApp:
    def __init__(self, root, store: PackageStore | None = None, synchronous: bool = False) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk, self.root = tk, ttk, root
        self.store = store or PackageStore()
        self.settings = Settings(self.store)
        # the log file is on the library disk: write it from a thread, never from the window
        self.log = app_logger(self.store.root, background=not synchronous)
        self.log.info("App gestart (versie %s)", SOFTWARE_VERSION)
        root.report_callback_exception = self._on_error
        self.package = None
        self.original: Path | None = None
        self.result: GenerationResult | None = None
        self.last_output: Path | None = None
        self.library_window: LibraryWindow | None = None
        self.synchronous = synchronous  # tests: run recognition inline
        self._results: queue.Queue = queue.Queue()
        self._token = None
        self._closed = False
        self._loading = False
        self._after_ids: dict[str, str] = {}
        # every read of the library disk after start goes through here, off the window thread
        self._disk = OffThread(lambda done, result, error: self._results.put((None, done, result, error)),
                               inline=synchronous)
        self._stats: dict = {}
        self._stats_at = float("-inf")
        self._damos: list = []  # map names from A2L damos, indexed in the background
        self._damos_index_lock = threading.Lock()
        if synchronous:
            self._stats = read_stats(self.store.root)

        root.title("OLS Tuner")
        root.geometry("860x760")
        root.minsize(720, 660)
        _style(root)

        # header bar
        header = ttk.Frame(root, style="Header.TFrame", padding=(24, 16))
        header.pack(fill="x")
        _sunset_stripe(root).pack(fill="x")
        left = ttk.Frame(header, style="Header.TFrame")
        left.pack(side="left", fill="x", expand=True)
        ttk.Label(left, text="OLS Tuner", style="HeaderTitle.TLabel").pack(anchor="w")
        self.package_var = tk.StringVar()
        ttk.Label(left, textvariable=self.package_var, style="HeaderSub.TLabel", wraplength=600).pack(anchor="w")
        self.bg_var = tk.StringVar()
        ttk.Label(left, textvariable=self.bg_var, style="HeaderNote.TLabel", wraplength=600).pack(anchor="w")
        ttk.Button(header, text="Bibliotheek…", style="Header.TButton", command=self.open_library).pack(
            side="right", anchor="n")

        outer = ttk.Frame(root, padding=(24, 18))
        outer.pack(fill="both", expand=True)

        # Step 1
        step1, body = _card(outer, 1, "Origineel", "AutoTuner-uitlezing (.bin / .ori)")
        step1.pack(fill="x")
        self.open_button = ttk.Button(body, text="Open origineel…", command=self.choose_original)
        self.open_button.pack(side="left")
        info = ttk.Frame(body, style="CardInner.TFrame")
        info.pack(side="left", fill="x", expand=True, padx=14)
        self.file_var = tk.StringVar(value="Nog geen bestand gekozen")
        self.file_detail_var = tk.StringVar(value="Kies de onversleutelde uitlezing uit AutoTuner (.bin / .ori).")
        ttk.Label(info, textvariable=self.file_var, style="CardBig.TLabel").pack(anchor="w")
        ttk.Label(info, textvariable=self.file_detail_var, style="CardMuted.TLabel", wraplength=520).pack(anchor="w")

        # Step 2
        step2, body = _card(outer, 2, "Tuning")
        step2.pack(fill="x", pady=(12, 0))
        self.profile_var = tk.StringVar(value="")
        self.profile_map: dict[str, str] = {}
        self.profile_box = ttk.Combobox(body, textvariable=self.profile_var, state="readonly",
                                        values=[], width=40, font=(FONT, 10))
        self.profile_box.pack(side="left")
        self.profile_box.bind("<<ComboboxSelected>>", lambda _e: self._profile_chosen())
        # pop & bang: elke klik op Harder/Zachter een stapje harder of zachter dan de echte tune
        # (alleen de kaarten; schakelaars en losse waarden blijven gelijk)
        self.pop_level = 0
        self.strength_box = ttk.Frame(body, style="CardInner.TFrame")
        self.softer_button = ttk.Button(self.strength_box, text="Zachter", width=8,
                                        command=lambda: self.change_strength(-1))
        self.softer_button.pack(side="left")
        self.strength_var = tk.StringVar(value=strength_label(1.0))
        ttk.Label(self.strength_box, textvariable=self.strength_var, style="CardMuted.TLabel").pack(
            side="left", padx=6)
        self.harder_button = ttk.Button(self.strength_box, text="Harder", width=8,
                                        command=lambda: self.change_strength(1))
        self.harder_button.pack(side="left")
        ttk.Label(body, text="Tunings uit uw database; met (TEST) erachter: niet bewezen, eerst testen.",
                  style="CardMuted.TLabel", wraplength=300).pack(side="right", padx=14)

        # Step 3
        step3, body = _card(outer, 3, "Getunde BIN")
        step3.pack(fill="x", pady=(12, 0))
        self.make_button = ttk.Button(body, text="Maak getunde BIN", style="Primary.TButton",
                                      command=self.make_bin, state="disabled")
        self.make_button.pack(side="left")
        ttk.Button(body, text="Open uitvoermap", command=self.open_output).pack(side="left", padx=(12, 0))
        self.report_button = ttk.Button(body, text="Open rapport", command=self.open_report, state="disabled")
        self.report_button.pack(side="left", padx=(8, 0))
        # werkt de tune niet op de auto: een andere echte tune uit de bibliotheek (versie 2, 3, ...)
        self.new_version_button = ttk.Button(body, text="Nieuwe versie", command=self.new_version,
                                             state="disabled")
        self.new_version_button.pack(side="left", padx=(8, 0))
        self.version = 1
        self._made: dict[tuple[str, str], GenerationResult] = {}  # (bestand, tuning) -> al gemaakt bij het zoeken
        self._versions: dict[tuple[str, str], dict] = {}  # (bestand, tuning) -> wat eerdere versies gebruikten
        ttk.Button(body, text="Checksum controleren…", command=self.verify_checksum_file).pack(
            side="right")
        self.checksum_button = ttk.Button(body, text="Checksum vastleggen…", command=self.confirm_checksum)
        self.current_family: str | None = None

        footer = ttk.Frame(outer)
        footer.pack(side="bottom", fill="x", pady=(12, 0))
        ttk.Label(footer, text=f"Versie {SOFTWARE_VERSION}  ·  gegevens: {self.store.root}",
                  style="Muted.TLabel").pack(side="left")
        ttk.Button(footer, text="Diagnose opslaan…", style="Link.TButton", command=self.save_diagnostics).pack(
            side="right")
        self.explain_button = ttk.Button(footer, text="Uitleg: welke referentie past?", style="Link.TButton",
                                         command=self.show_explanation)
        self.explain_button.pack(side="right", padx=4)
        self.proposal_button = ttk.Button(footer, text="Kaartvoorstel…", style="Link.TButton",
                                          command=self.make_proposal)
        self.proposal_button.pack(side="right")

        # Server: de app ook vanaf een andere pc gebruiken, in de browser (via Tailscale)
        server_row = ttk.Frame(outer)
        server_row.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(server_row, text="DTC-analyse…", command=self.analyze_dtc_file).pack(side="right")
        self.server_button = ttk.Button(server_row, text="Server", command=self.toggle_server)
        self.server_button.pack(side="left")
        self.server_var = tk.StringVar(value="Server: uit")
        ttk.Label(server_row, textvariable=self.server_var, style="Muted.TLabel", wraplength=640).pack(
            side="left", padx=10)
        self.web = None

        self.message = MessagePanel(outer)
        self.message.frame.pack(fill="x", anchor="n", pady=(16, 0))

        self.active_id = None
        self._tune_seen: dict[str, dict[str, bool]] = {}  # per opened file: a tune was proven in it
        self._known: dict[str, list[str]] = {}  # per opened file: what the recognition database says
        from .workers import ChoicePool, sensible_workers

        wanted = self.settings.data.get("rekenhulpen")  # worker processes; unset: what the PC's memory allows
        self.pool = ChoicePool(self.store.root, 0 if self.synchronous else
                               sensible_workers() if wanted is None else int(wanted), self.log)
        self.reload_package()
        self._after_ids["poll"] = self.root.after(1500, self.poll_background)
        self._after_ids["drain"] = self.root.after(120, self._drain)
        if self.settings.data.get("server") and not synchronous:
            self._after_ids["server"] = self.root.after(800, self.toggle_server)  # stond aan bij afsluiten

    # ----- state ------------------------------------------------------------
    @property
    def status_text(self) -> str:
        return self.message.text

    def reload_package(self) -> None:
        """Load the active library version off the GUI thread (it can be large)."""

        if self.synchronous:
            try:
                self._apply_package(self.store.load_active(), None)
            except (OSError, ValueError) as exc:
                self._apply_package(None, exc)
            return
        if self._loading:
            return
        self._loading = True
        self.package_var.set("Bibliotheek wordt geladen…")
        store = self.store

        def work() -> None:
            try:
                try:
                    store.prune()  # old versions from earlier runs can take GBs and slow everything down
                except OSError:
                    pass
                package = store.load_active()
                try:
                    from .damos import cached_index

                    self._damos = cached_index(store.root)  # as last saved; new damos are read after the library
                except Exception:  # damos are optional: never stop the library from loading
                    self._damos = []
                if package is not None:
                    self._results.put((None, self._preparing, None, None))
                    from .transfer import prepare

                    prepare(package)  # once per version: the first file is then as quick as the next
                self._results.put((None, self._package_loaded, package, None))
            except Exception as exc:
                self._results.put((None, self._package_loaded, None, exc))
                return
            self._index_damos()  # a large archive never keeps the library waiting

        threading.Thread(target=work, daemon=True).start()

    def damos_folders(self) -> list[Path]:
        """Existing A2L sources plus the extra folder chosen in settings."""
        chosen = self.settings.data.get("damos_dirs")
        own = Path(self.store.root.anchor) / "bnu_damos"
        folders = ([Path(x) for x in chosen] if chosen else
                   [self.store.root / "damos", own if own.is_dir() else Path("D:/bnu_damos")])
        extra = str(self.settings.data.get("damos_extra_dir") or "").strip()
        if extra and Path(extra) not in folders:
            folders.append(Path(extra))
        return folders

    def _index_damos(self) -> None:
        """Serialize indexing and take a fresh folder snapshot after acquiring the lock."""
        from .damos import build_index

        try:
            with self._damos_index_lock:
                previous = self._damos
                self._damos = build_index(self.damos_folders(), self.store.root)
                if self._damos != previous and getattr(self, "original", None) is not None:
                    if self.synchronous:
                        self._definitions_changed(None, None)
                    else:
                        self._results.put((None, self._definitions_changed, None, None))
            self.log.info("A2L-index bijgewerkt: %d bruikbare definities", len(self._damos))
        except Exception:
            self.log.exception("A2L-index kon niet worden bijgewerkt")

    def _definitions_changed(self, _result, _error) -> None:
        if self._closed:
            return
        self._made.clear()
        self._versions.clear()
        self._tune_seen.clear()
        self.update_profiles()

    def reindex_damos(self) -> None:
        if self.synchronous:
            self._index_damos()
        else:
            threading.Thread(target=self._index_damos, daemon=True).start()

    def _preparing(self, _result, _error) -> None:
        self.package_var.set("Bibliotheek wordt voorbereid (eenmalig per versie)…")

    def _package_loaded(self, package, error) -> None:
        self._loading = False
        self._apply_package(package, error)
        if package is not None and error is None:
            self.pool.start(package["package_id"])  # the workers load this version too, in the background
            if not self.synchronous:
                from .background import resume_if_asked

                try:
                    if resume_if_asked(self.store.root):
                        self.log.info("Blijven oefenen hervat (was gestopt voor de werkdag)")
                except OSError:
                    pass

    def _apply_package(self, package, exc) -> None:
        if exc is not None:
            self.package = None
            if "verouderd" in str(exc):
                self.message.show("warn", "Bibliotheek omzetten naar de nieuwe versie",
                                  "Deze versie van de app gebruikt een verbeterd bibliotheekformaat. Open "
                                  "'Bibliotheek…' en klik op 'Bibliotheek bijwerken'. Al gescande bestanden worden "
                                  "niet opnieuw gelezen; het omzetten gaat daardoor snel.")
            else:
                self.message.show("error", "Bibliotheek kon niet worden geladen", str(exc))
            self.package_var.set("Bibliotheek moet worden bijgewerkt")
            return
        self.package = package
        if self.package is None:
            self.active_id = None
            self._made.clear()
            self.result = None
            self.package_var.set("Nog geen bibliotheek opgebouwd")
            self.message.show(
                "warn", "Welkom – eerst de bibliotheek opbouwen",
                "Klik rechtsboven op 'Bibliotheek…'. Voeg onder 'Bronmappen' uw mappen met WinOLS-projecten "
                "toe (de vijf Dell-mappen staan er al) en klik op 'Bibliotheek bijwerken'. Het bijwerken loopt "
                "op de achtergrond; zodra de eerste voorbeelden verwerkt zijn, kunt u al beginnen.")
            self.make_button.configure(state="disabled")
            return
        self.active_id = self.package.package_id
        families = len(self.package["families"])
        variants = sum(1 for _ in self.package.variants())
        pairs = len(self.package["training_selection"])
        profiles = len({p for _f, v in self.package.variants() for p in v["profiles"]})
        self.package_var.set(
            f"Bibliotheek: {pairs} voorbeelden · {profiles} {'soort' if profiles == 1 else 'soorten'} tuning · "
            f"{variants} softwarevarianten · "
            f"{families} ECU-families  (bijgewerkt {self.package['created_at'][:16].replace('T', ' ')} UTC)")
        if self.original is None:
            self.message.show("info", "Klaar voor gebruik", "Open een origineel bestand om te beginnen.")
        else:
            self.update_profiles()

    def _profile_key(self) -> str:
        return self.profile_map.get(self.profile_var.get(), "")

    def _strength(self, profile: str) -> float | None:
        """Zachter/harder only for pop & bang on its own; the buttons are shown only then."""

        from .ols_versions import split_strength

        if split_strength(profile.partition("@")[0])[0] != "pop_bang":
            self.strength_box.pack_forget()
            return None
        if not self.strength_box.winfo_ismapped():
            self.strength_box.pack(side="left", padx=(8, 0))
        factor = pop_factor(self.pop_level)
        self.strength_var.set(strength_label(factor))
        self.softer_button.configure(state="disabled" if factor <= POP_MIN else "normal")
        self.harder_button.configure(state="disabled" if factor >= POP_MAX else "normal")
        return None if factor == 1 else factor

    def _profile_chosen(self) -> None:
        self.pop_level = 0  # another tuning starts at the real tune again
        self.check_original()

    def change_strength(self, step: int) -> None:
        """One press: a step harder (+1) or softer (-1) than now, until the customer likes it."""

        factor = pop_factor(self.pop_level + step)
        if factor == pop_factor(self.pop_level):
            return  # at the limit
        self.pop_level += step
        self.check_original()

    def _transfer_options(self) -> dict:
        def pct(key, default):
            try:
                return max(1, min(100, float(self.settings.data.get(key, default)))) / 100
            except (TypeError, ValueError):
                return default / 100

        return {"hint": self.original.name if self.original else "",
                "min_similarity": pct("min_similarity", 70), "min_coverage": pct("min_coverage", 100),
                # minimum similarity per ECU family learned from practice
                "family_floor": stats_for_package(self._stats, self.package["package_id"] if self.package else None)
                                .get("floors", {})}

    def poll_background(self) -> None:
        """Show background library progress and load new versions automatically.

        The files are read off the window thread: a stalled library disk then
        shows a message instead of freezing the app."""

        store, with_stats = self.store, time.monotonic() - self._stats_at > 60

        def read():
            return read_status(store.root), store.active_id(), read_stats(store.root) if with_stats else None

        if self._disk.submit(read, self._background_read):
            if with_stats:
                self._stats_at = time.monotonic()
        else:
            stall = stall_text(self._disk.waiting())
            if stall:
                self.bg_var.set(stall)
        if not self._closed and self.root.winfo_exists():
            self._after_ids["poll"] = self.root.after(2000, self.poll_background)

    def _background_read(self, result, error) -> None:
        if error is not None or self._closed:
            return
        status, active, stats = result
        if stats is not None:
            self._stats = stats
        try:
            if status["running"]:
                cur = status.get("current") or {}
                where = f" – {cur['source']}: {cur['done']} van {cur['found']} projecten" if cur else ""
                phase = " (nieuwe versie wordt gemaakt)" if status.get("phase") == "leren" else ""
                self.bg_var.set(f"Bibliotheek wordt op de achtergrond bijgewerkt{where}{phase}. U kunt gewoon doorwerken.")
            else:
                self.bg_var.set("")
            if active != self.active_id:
                self.reload_package()
                if self.package is not None and status["running"]:
                    self.bg_var.set(self.bg_var.get() + "  Nieuwe bibliotheekversie geladen.")
        except Exception:
            pass

    # ----- actions ----------------------------------------------------------
    def choose_original(self) -> None:
        from tkinter import TclError, filedialog

        # start in a local folder: Windows' open window can hang on an unreachable network share
        start = self.original.parent if self.original is not None else Path.home() / "Downloads"
        try:
            with quiet_native_faults():
                path = filedialog.askopenfilename(
                    title="Open origineel (AutoTuner-uitlezing)", parent=self.root,
                    initialdir=str(start) if start.is_dir() else str(Path.home()),
                    filetypes=[("Uitleesbestanden", "*.bin *.ori *.BIN *.ORI"), ("Alle bestanden", "*.*")],
                )
        except TclError as exc:
            self.log.error("Openvenster mislukt: %s", exc)
            self.message.show("error", "Het Windows-openvenster werkte niet",
                              f"{exc}\nProbeer het opnieuw, of start de app opnieuw.")
            return
        if path:
            self.set_original(Path(path))

    def set_original(self, path: Path) -> None:
        self.original = path
        self.pop_level = 0
        size = path.stat().st_size
        self.file_var.set(path.name)
        self.file_detail_var.set(f"{size:,} bytes  ·  {path.parent}".replace(",", "."))
        self.log.info("Origineel geopend: %s (%d bytes)", path.name, size)
        self.update_profiles()

    # ----- background work (keeps the window responsive) --------------------
    def _run(self, label: str, func, done) -> None:
        """Run ``func`` off the GUI thread; ``done(result, error)`` runs on the
        GUI thread. Only the newest request's result is applied."""

        token = object()
        self._token = token
        if self.web is not None:  # someone uses the app: Kant-en-klaar waits
            self.web.service.touch()
        if self.synchronous:
            try:
                result, error = func(), None
            except Exception as exc:  # handed to done()
                result, error = None, exc
            done(result, error)
            return
        self._set_busy(label)

        def work() -> None:
            try:
                self._results.put((token, done, func(), None))
            except Exception as exc:
                self._results.put((token, done, None, exc))

        threading.Thread(target=work, daemon=True).start()

    def _drain(self) -> None:
        try:
            while True:
                token, done, result, error = self._results.get_nowait()
                if token is None or token is self._token:
                    if token is not None:
                        self._set_busy(None)
                    try:
                        done(result, error)
                    except Exception:
                        self.log.exception("Fout bij verwerken van resultaat")
                        self.message.show("error", "Onverwachte fout",
                                          "De details staan in het logboek (Diagnose opslaan…).")
        except queue.Empty:
            pass
        if not self._closed and self.root.winfo_exists():
            self._after_ids["drain"] = self.root.after(120, self._drain)

    def _set_busy(self, label: str | None) -> None:
        state = "disabled" if label else "normal"
        self.open_button.configure(state=state)
        self.profile_box.configure(state="disabled" if label else "readonly")
        factor = pop_factor(self.pop_level)
        self.softer_button.configure(state="disabled" if label or factor <= POP_MIN else "normal")
        self.harder_button.configure(state="disabled" if label or factor >= POP_MAX else "normal")
        self.message.set_busy(bool(label))
        if label:
            self.make_button.configure(state="disabled")
            self.message.show("info", label, "Even geduld; u kunt de app gewoon blijven gebruiken.")
            self.root.configure(cursor="watch")
        else:
            self.root.configure(cursor="")

    def show_explanation(self) -> None:
        """Explain candidates for the open original (read-only, off the GUI thread)."""

        if self.original is None or self.package is None:
            self.message.show("info", "Uitleg", "Open eerst een origineel en laad de bibliotheek.")
            return
        ExplainWindow(self, self.original, self.package)

    def _show_error(self, error: Exception, what: str) -> None:
        if isinstance(error, GenerationRejected):
            self.log.warning("%s geweigerd [%s]: %s", what, error.code, error.message)
            self.message.show("error", "Dit bestand kan niet getuned worden", error.message)
        elif isinstance(error, OSError):
            self.log.error("Lezen mislukt: %s", error)
            self.message.show("error", "Bestand kon niet gelezen worden", str(error))
        else:
            self.log.error("Onverwachte fout bij %s: %r", what, error, exc_info=error)
            self.message.show("error", "Onverwachte fout",
                              f"{error}\nDe details staan in het logboek. Gebruik 'Diagnose opslaan…'.")

    def update_profiles(self) -> None:
        """Fill the tuning list with the profiles this file's software supports."""

        self.result = None
        self.make_button.configure(state="disabled")
        self.new_version_button.configure(state="disabled")
        self.checksum_button.pack_forget()
        if self.original is None:
            return
        if self.package is None:
            if self._loading:
                self.message.show("info", "Bibliotheek wordt geladen…", "Het bestand wordt herkend zodra dat klaar is.")
            else:
                self.message.show("warn", "Nog geen bibliotheek", "Bouw eerst de bibliotheek op via 'Bibliotheek…'.")
            return
        path, package, options, store = self.original, self.package, self._transfer_options(), self.store

        def work():
            from .choices import candidates, check_all
            from .exact import known_versions

            data = path.read_bytes()
            try:  # what the library knows about this file; never in the way of tuning
                from . import identdb

                self._known[str(path)] = identdb.lines(identdb.recognise(store.root, data, self._damos))
            except Exception:  # noqa: BLE001
                self.log.exception("Herkenningsdatabase kon niet gelezen worden")
            try:
                family, variant, profiles = available_profiles(data, package, options["hint"],
                                                               options["min_similarity"], options["family_floor"])
                versions, tests = known_versions(data, package), test_choices(profiles)
            except GenerationRejected as exc:
                tests = unknown_file_choices(exc)
                if not tests:
                    raise
                family = variant = None
                profiles, versions = [], []
            found = candidates(profiles, versions, tests,
                               " ".join(str((family or {}).get(k) or "") for k in ("family_key", "ecu_type")))
            # every tuning is made once; only what works is offered
            from .choices import tune_aware

            seen = self._tune_seen.setdefault(str(path), {})
            contracts, pool = store.contracts(), self.pool

            def make(p, tuned):
                if tuned and not seen.get("ahead"):  # a tune was proven: the other choices start again, as additions
                    seen["ahead"] = True
                    for other, _label in found:
                        if other != p:
                            pool.ahead(data, other, package["package_id"], contracts,
                                       dict(options, avoid=None, strength=None, test=True, on_top=True, tuned=True))
                wanted = dict(options, avoid=None, strength=None, test=True, on_top=True, tuned=tuned)
                return pool.make(data, p, package["package_id"], contracts, wanted,
                                 lambda: generate(data, p, package, contracts, test=True, on_top=True, tuned=tuned,
                                                  **options))

            if not seen.get("tuned"):  # every choice starts now on the other cores
                for p, _label in found:
                    pool.ahead(data, p, package["package_id"], contracts,
                               dict(options, avoid=None, strength=None, test=True, on_top=True, tuned=False))
            checked = check_all(tune_aware(make, seen), found)
            return family, variant, profiles, checked

        def done(result, error) -> None:
            if error is not None:
                self.profile_map = {}
                self.profile_box.configure(values=[])
                self.profile_var.set("")
                self._show_error(error, "Herkenning")
                return
            family, variant, profiles, checked = result
            previous = self._profile_key()
            self.log.info("Herkend: familie %s, variant %s; te maken: %s; niet te maken: %d",
                          family["family_key"] if family else "-",
                          variant["variant_key"] if variant else "geen exacte variant (overzetten)",
                          ", ".join(p for p, _label, _r in checked["ok"]) or "niets", len(checked["no"]))
            from .choices import shown_label

            for label, why in checked["no"][:50]:
                self.log.info("Tuning niet beschikbaar: %s – %s", label.strip(), (why or "geen reden")[:2000])
            self.profile_map = {shown_label(label, r): p for p, label, r in checked["ok"]}
            self._made = {(str(path), p): r for p, _label, r in checked["ok"]}
            from .choices import tuned_note

            self._tuned_note = tuned_note([why for _label, why in checked["no"]],
                                          any(r.identity.get("on_top_of") for _p, _l, r in checked["ok"]))
            if self._tuned_note:
                self.log.warning("Al getuned: %s", self._tuned_note)
            self.profile_box.configure(values=list(self.profile_map))
            if not self.profile_map:
                from .choices import edited_note, refusal_summary

                self.profile_var.set("")
                note = edited_note(checked["no"])
                if note:
                    self.log.warning("Al getuned: %s", note)
                    self.message.show("warn", "Dit bestand is al getuned", note)
                else:
                    self.message.show("warn", "Geen tunings beschikbaar", refusal_summary(checked["no"]))
                return
            labels = {p: label for label, p in self.profile_map.items()}
            self.profile_var.set(labels.get(previous) or next(iter(self.profile_map)))
            self.check_original()

        self._run("Bestand wordt herkend en elke tuning wordt geprobeerd…", work, done)

    def check_original(self) -> None:
        """Recognise and prepare the tune so the user knows before clicking."""

        self.result = None
        self.make_button.configure(state="disabled")
        self.new_version_button.configure(state="disabled")
        self.checksum_button.pack_forget()
        if self.original is None:
            return
        if self.package is None:
            self.message.show("warn", "Nog geen bibliotheek", "Bouw eerst de bibliotheek op via 'Bibliotheek…'.")
            return
        profile = self._profile_key()
        if not profile:
            return
        path, package, options, store = self.original, self.package, self._transfer_options(), self.store
        strength = self._strength(profile)
        made = self._made.get((str(path), profile)) if strength is None else None
        if made is not None:  # made while finding the available tunings
            self._versions[(made.input_sha256, profile, strength)] = {"avoid": versions_avoid(made), "count": 1}
            self.version = 1
            self._show_result(made)
            return

        def work():
            return generate(path.read_bytes(), profile, package, store.contracts(), strength=strength, test=True,
                            on_top=True, tuned=self._tune_seen.get(str(path), {}).get("tuned", False), **options)

        def done(result, error) -> None:
            if error is not None:
                self._show_error(error, f"Tuning {profile}")
                return
            self._versions[(result.input_sha256, profile, strength)] = {
                "avoid": versions_avoid(result), "count": 1}
            self.version = 1
            self._show_result(result)

        self._run(f"{profile_label(profile)} wordt voorbereid…", work, done)

    def new_version(self) -> None:
        """Another real tune for the same file and tuning, from an example no
        earlier version used (when version 1 does not work on the car)."""

        if self.result is None or self.original is None or self.package is None:
            return
        profile = self._profile_key()
        strength = self._strength(profile)
        key = (self.result.input_sha256, profile, strength)
        record = self._versions.setdefault(key, {
            "avoid": versions_avoid(self.result), "count": 1})
        avoid = frozenset(record["avoid"])
        previous = self.result
        path, package, options, store = self.original, self.package, self._transfer_options(), self.store
        number = record["count"] + 1
        self.new_version_button.configure(state="disabled")

        def work():
            return generate(path.read_bytes(), profile, package, store.contracts(), avoid=avoid, strength=strength,
                            on_top=True, tuned=self._tune_seen.get(str(path), {}).get("tuned", False), **options)

        def done(result, error) -> None:
            if error is not None:
                if isinstance(error, GenerationRejected) and error.code == "no_other_version":
                    self.log.info("Geen versie %d voor %s: %s", number, profile, error.message)
                    self._show_result(previous)
                    self.message.show("warn", f"Geen versie {number}",
                                      f"{error.message}\nVersie {record['count']} blijft gekozen.")
                    return
                self._show_error(error, f"Tuning {profile} versie {number}")
                return
            record["avoid"] |= versions_avoid(result)
            record["count"] = number
            self.version = number
            result.notes.insert(1, new_version_note(number))
            self._show_result(result)

        self._run(f"Versie {number} van {profile_label(profile)} wordt gezocht…", work, done)

    def _show_result(self, result) -> None:
        self.result = result
        self.current_family = result.family_key
        self.log.info("Klaar om te maken: %s, %s, %d gebieden, bewijs %s, checksumcontract %s",
                      result.profile, result.family_key, len(result.changes), result.evidence_level,
                      result.integrity["contract"])
        lines = result_lines(result, self.original.read_bytes() if self.original is not None else None,
                             self.original, self._stats, self._damos)
        lines += getattr(self, "_known", {}).get(str(self.original), [])
        if not result.integrity["ready_for_use"]:
            if "checksum_correction" in result.integrity:
                lines.append("De app heeft de ME7-checksums zelf gecorrigeerd en gecontroleerd. Klik op 'Checksum "
                             "vastleggen…' als u dat zo wilt schrijven (AutoTuner controleert bij het schrijven); "
                             "daarna kunt u de BIN maken.")
            else:
                lines.append("De app past geen checksum aan. Klik op 'Checksum vastleggen…' als AutoTuner de "
                             "checksum voor deze ECU bij het schrijven corrigeert; daarna kunt u de BIN maken.")
            self.message.show("warn", "Herkend – checksum nog niet vastgelegd", "\n".join(lines))
            self.checksum_button.pack(side="left", padx=(8, 0))
            self.new_version_button.configure(state="normal")
            return
        self.checksum_button.pack_forget()
        self.make_button.configure(state="normal")
        self.new_version_button.configure(state="normal")
        label = f"Versie {self.version} – " if self.version > 1 else ""
        if result.evidence_level == "TEST":
            self.message.show("warn", f"{label}TEST – klaar om te maken, eerst op de auto testen", "\n".join(lines))
        elif result.evidence_level == "DONOR_TRANSFER":
            self.message.show("ok", f"{label}Overgezet – klaar om te maken", "\n".join(lines))
        else:
            self.message.show("ok", f"{label}Herkend – klaar om te maken", "\n".join(lines))
        if getattr(self, "_tuned_note", None):  # said with every choice, not only when nothing can be made
            self.message.show("warn", "LET OP: dit bestand is al getuned",
                              self._tuned_note + "\n\n" + "\n".join(lines))

    def make_proposal(self) -> None:
        """Review list for software without an example (never a flash file)."""

        if self.original is None:
            self.message.show("warn", "Kaartvoorstel", "Open eerst een origineel bestand.")
            return
        from .consensus import write_proposal

        path, root = self.original, self.store.root
        profile = self._profile_key() or "stage1"
        target = Path(self.settings.data["output_dir"]) / f"{path.name}_{profile}_kaartvoorstel.x"

        def work():
            return write_proposal(path.read_bytes(), root, profile, target, source_name=path.name)

        def done(report, error) -> None:
            if error is not None:
                self.message.show("warn", "Geen kaartvoorstel", str(error))
                return
            self.message.show(
                "warn", f"Kaartvoorstel: {len(report['kaarten'])} kaarten ({report['ecu']})",
                "Lijst om in WinOLS te controleren; dit is geen complete tune en geen flashbestand.\n"
                f"Gebaseerd op {report['voorbeelden_gevonden']} voorbeelden. Opgeslagen: {report['csv']}")

        self._run("Kaartvoorstel wordt gemaakt…", work, done)

    def make_bin(self, ask_path: bool = True) -> Path | None:
        if self.result is None or self.original is None:
            return None
        result = self.result
        output_dir = Path(self.settings.data["output_dir"])
        name = bin_name(self.original.stem, result, self.version)
        if ask_path:
            from tkinter import filedialog

            chosen = filedialog.asksaveasfilename(
                title="Getunde BIN opslaan", initialdir=str(output_dir), initialfile=name,
                defaultextension=".bin", confirmoverwrite=False,
                filetypes=[("BIN-bestand", "*.bin"), ("Alle bestanden", "*.*")],
            )
            if not chosen:
                return None
            output_dir, name = Path(chosen).parent, Path(chosen).name
            self.settings.data["output_dir"] = str(output_dir)
            self.settings.save()
        try:
            final, report = export_result(result, self.original, output_dir, name, self.package, store=self.store)
        except ExportBlocked as exc:
            self.log.warning("Export geblokkeerd [%s]: %s", exc.code, exc.message)
            self.message.show("error", "Niet opgeslagen", exc.message)
            return None
        self.log.info("Opgeslagen: %s (sha256 %s)", final, result.output_sha256[:16])
        self.last_output = final
        self.report_button.configure(state="normal")
        from .checksums import verify_text

        mode = read_mode(self.original)
        kind, checked = verify_text(result.output)
        steps = [f"Map: {final.parent}",
                 "Gecontroleerd: opnieuw ingelezen, 0 wijzigingen buiten de toegestane gebieden.",
                 f"Checksum van dit bestand: {checked}",
                 f"Resterende stap: {result.integrity['remaining_step']}"]
        if mode in ("bench", "boot"):
            steps.insert(0, BACKUP_CHECKSUM_NOTE.format(mode=mode.capitalize()))
        steps.append(f"Rapport: {report.name}")
        self.message.show("warn" if kind == "error" or mode in ("bench", "boot") else "ok",
                          f"Opgeslagen: {final.name}", "\n".join(steps))
        return final

    def analyze_dtc_file(self, path: Path | None = None) -> None:
        """Analyze any selected file, including one without a recognized tuning."""
        if path is None:
            from tkinter import filedialog

            chosen = filedialog.askopenfilename(title="Kies een bestand voor DTC-analyse", parent=self.root,
                                                filetypes=[("BIN-bestanden", "*.bin *.ori *.BIN *.ORI"),
                                                           ("Alle bestanden", "*.*")])
            if not chosen:
                return
            path = Path(chosen)

        def work():
            from .dtc_analysis import analyze, format_report

            return format_report(analyze(path.read_bytes(), self._damos))

        def done(text, error):
            if error is not None:
                self.message.show("error", "DTC-analyse mislukt", str(error))
            else:
                from tkinter import scrolledtext

                win = self.tk.Toplevel(self.root)
                win.title("DTC-analyse (alleen lezen)")
                win.geometry("800x600")
                view = scrolledtext.ScrolledText(win, wrap="word")
                view.pack(fill="both", expand=True, padx=10, pady=10)
                view.insert("1.0", text)
                view.configure(state="disabled")

        self._run("DTC-analyse loopt…", work, done)

    def verify_checksum_file(self, path: Path | None = None) -> None:
        """Check the checksums of any BIN (e.g. after WinOLS corrected it) before it is written."""

        if path is None:
            from tkinter import TclError, filedialog

            start = self.last_output.parent if self.last_output is not None else Path.home() / "Downloads"
            try:
                with quiet_native_faults():
                    chosen = filedialog.askopenfilename(
                        title="Welke BIN wilt u controleren voor het schrijven?", parent=self.root,
                        initialdir=str(start) if start.is_dir() else str(Path.home()),
                        filetypes=[("BIN-bestanden", "*.bin *.ori *.BIN *.ORI"), ("Alle bestanden", "*.*")])
            except TclError:
                return
            if not chosen:
                return
            path = Path(chosen)

        def work():
            from .checksums import verify_text

            return verify_text(path.read_bytes())

        def done(result, error) -> None:
            if error is not None:
                self.message.show("error", "Checksum niet gecontroleerd", str(error))
                return
            kind, text = result
            self.log.info("Checksumcontrole %s: %s", path.name, kind)
            titles = {"ok": f"Checksum klopt – {path.name}", "warn": f"Checksum niet te controleren – {path.name}",
                      "error": f"Checksum klopt NIET – {path.name}"}
            self.message.show(kind, titles[kind], text)

        self._run("Checksum wordt gecontroleerd…", work, done)

    def toggle_server(self) -> None:
        """Start or stop the browser access for other PCs (only this PC and Tailscale)."""

        from .web import TuneService, WebServer

        if self.web is not None and self.web.running:
            self.web.service.ready_made.stop()
            self.web.stop()
            self.web = None
            self.server_var.set("Server: uit")
            self.settings.data["server"] = False
            self.settings.save()
            self.log.info("Server gestopt")
            return

        def options(hint: str) -> dict:
            return dict(self._transfer_options(), hint=hint)

        service = TuneService(self.store, lambda: self.package, options,
                              lambda: Path(self.settings.data["output_dir"]), self.log,
                              stats=lambda: stats_for_package(self._stats, self.package["package_id"]
                                                               if self.package else None), damos=lambda: self._damos,
                              ready_made=bool(self.settings.data.get("kant_en_klaar", True)), pool=self.pool)
        web = WebServer(service, port=int(self.settings.data.get("server_port", 8765)))
        try:
            addresses = web.start()
        except OSError as exc:
            self.server_var.set(f"Server: uit – {exc}")
            self.log.error("Server kon niet starten: %s", exc)
            return
        self.web = web
        remote = [a for a in addresses if "127.0.0.1" not in a]
        if remote:
            self.server_var.set("Server: actief – op een andere pc in de browser: " + "  ·  ".join(remote)
                                + "  (via Tailscale)")
        else:
            self.server_var.set(f"Server: actief, alleen op deze pc ({addresses[0]}). Start Tailscale en klik "
                                "twee keer op Server om andere pc's toe te laten.")
        self.settings.data["server"] = True
        self.settings.save()
        self.log.info("Server gestart: %s", ", ".join(addresses))

    def close(self) -> None:
        self.pool.stop()
        if self.web is not None:
            self.web.service.ready_made.stop()
            self.web.stop()
            self.web = None
        self._closed = True
        for after_id in self._after_ids.values():
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass
        close_logger(self.log)

    def confirm_checksum(self) -> None:
        from tkinter import messagebox

        if not self.current_family:
            return
        ecu = self.current_family.rsplit("|", 1)[0]
        mode = read_mode(self.original)
        backup = ("\n\nDit is een " + mode + "-uitlezing. AutoTuner zegt zelf dat je bij gewijzigde gegevens uit een "
                  "bench/boot-backup de checksum eerst moet corrigeren. Bevestig hier alleen als u dat doet (WinOLS-"
                  "checksummodule) of zeker weet dat AutoTuner het voor deze ECU doet.") \
            if mode in ("bench", "boot") else ""
        if not messagebox.askyesno(
                "Checksum vastleggen",
                f"Wordt de checksum voor ECU {ecu} gecorrigeerd voordat het bestand in de ECU komt (door AutoTuner "
                "bij het schrijven, of door u in WinOLS)?\n\n"
                "De app past zelf geen checksum aan. Bevestig alleen als u dit voor deze ECU zeker weet; "
                "een BIN met een onjuiste checksum kan de ECU laten weigeren te starten. Met 'Checksum "
                "controleren…' kunt u het bestand voor het schrijven nakijken (ME7 en MED17/EDC17)." + backup,
                parent=self.root):
            return
        self.store.set_contract(self.current_family, "FLASH_TOOL_CORRECTS_ON_WRITE",
                                f"Bevestigd door gebruiker via het hoofdscherm voor ECU {ecu}")
        self.log.info("Checksumcontract vastgelegd voor %s", self.current_family)
        self.checksum_button.pack_forget()
        self._made.clear()  # made before the rule was known
        if self.result is not None:
            from .generate import refresh_integrity

            self._show_result(refresh_integrity(self.result, self.store.contracts()))
        else:
            self.check_original()

    def save_diagnostics(self) -> Path | None:
        from datetime import datetime
        from tkinter import filedialog, messagebox

        name = f"OLSTuner-diagnose-{datetime.now().strftime('%Y%m%d-%H%M')}.zip"
        path = filedialog.asksaveasfilename(title="Diagnose opslaan", initialfile=name, defaultextension=".zip",
                                            initialdir=str(Path.home() / "Desktop"),
                                            filetypes=[("ZIP-bestand", "*.zip")])
        if not path:
            return None
        flush_logger(self.log)
        bundle = create_bundle(self.store, Path(path))
        self.log.info("Diagnose opgeslagen: %s", bundle)
        messagebox.showinfo("Diagnose opgeslagen",
                            f"Opgeslagen als:\n{bundle}\n\nDit bestand bevat alleen logboeken en tellingen, "
                            "geen klantbestanden. U kunt het naar de ontwikkelaar sturen.", parent=self.root)
        return bundle

    def _on_error(self, exc_type, exc, tb) -> None:
        import traceback

        self.log.error("Onverwachte fout: %s", "".join(traceback.format_exception(exc_type, exc, tb)))
        self.message.show("error", "Onverwachte fout",
                          f"{exc}\nDe details staan in het logboek. Gebruik 'Diagnose opslaan…' om ze te versturen.")

    def open_output(self) -> None:
        open_path(Path(self.settings.data["output_dir"]))

    def open_report(self) -> None:
        if self.last_output is not None:
            open_path(self.last_output.with_name(self.last_output.name + ".rapport.json"))

    def open_library(self, tab: str | None = None) -> "LibraryWindow":
        if self.library_window is not None and self.library_window.win.winfo_exists():
            self.library_window.win.lift()
        else:
            self.library_window = LibraryWindow(self)
        if tab:
            self.library_window.select(tab)
        return self.library_window


class ExplainWindow:
    """Candidates with matched / missing / conflicting fields and the next check."""

    FILTERS = {"Alle": None, "Exacte identiteit": "exact", "Andere revisie": "alternative_revision",
               "Onvoldoende bewijs": "insufficient", "Tegenstrijdig": "conflict"}

    def __init__(self, app: "TunerApp", path: Path, package) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.app, self.path, self.package, self.report = app, path, package, None
        self.win = tk.Toplevel(app.root)
        self.win.configure(bg=PALETTE["bg"])
        self.win.title(f"Uitleg – {path.name}")
        self.win.geometry("980x620")
        bar = ttk.Frame(self.win, padding=8)
        bar.pack(fill="x")
        self.filter_var = tk.StringVar(value="Alle")
        ttk.Label(bar, text="Filter:").pack(side="left")
        box = ttk.Combobox(bar, textvariable=self.filter_var, values=list(self.FILTERS), state="readonly", width=22)
        box.pack(side="left", padx=6)
        box.bind("<<ComboboxSelected>>", lambda _e: self.render())
        self.check_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Overzetcontrole uitvoeren (alleen in geheugen)", variable=self.check_var,
                        command=self.compute).pack(side="left", padx=12)
        ttk.Label(self.win, padding=(8, 0), style="Muted.TLabel", wraplength=940, text=(
            "Overeenkomst is een meting, geen kans. Identiteit, compatibiliteit en referentie zijn aparte "
            "bewijsstatussen; een hoge overeenkomst verhoogt ze nooit.")).pack(fill="x")
        self.text = tk.Text(self.win, wrap="word", font=("Consolas", 9), relief="flat", background=PALETTE["card"],
                            foreground=PALETTE["text"], insertbackground=PALETTE["text"],
                            selectbackground=PALETTE["accent"], selectforeground=PALETTE["on_accent"],
                            highlightthickness=1, highlightbackground=PALETTE["border"], padx=10, pady=8)
        self.text.pack(fill="both", expand=True, padx=8, pady=8)
        self.compute()

    def compute(self) -> None:
        from .explain import explain

        self.text.delete("1.0", "end")
        self.text.insert("end", "Bezig met vergelijken…\n")
        options = self.app._transfer_options()
        path, package, check, root = self.path, self.package, self.check_var.get(), self.app.store.root

        def work() -> None:
            try:
                from .evidence import EvidenceGraph

                graph = EvidenceGraph(root)
                try:
                    result = explain(path.read_bytes(), package, store_root=root, hint=options["hint"], top=8,
                                     check=check, graph=graph)
                finally:
                    graph.close()
                self.app._results.put((None, self._done, result, None))
            except Exception as exc:
                self.app._results.put((None, self._done, None, exc))

        if self.app.synchronous:  # tests
            work()
            _token, done, result, error = self.app._results.get_nowait()
            done(result, error)
            return
        threading.Thread(target=work, daemon=True).start()

    def _done(self, report, error) -> None:
        if not self.win.winfo_exists():
            return
        if error is not None:
            self.app.log.error("Uitleg mislukt: %r", error, exc_info=error)
            self.text.delete("1.0", "end")
            self.text.insert("end", f"Uitleg mislukt: {error}")
            return
        self.report = report
        self.app.log.info("Uitleg: %s, %d kandidaten", report["verdict"]["status"], len(report["candidates"]))
        self.render()

    def render(self) -> None:
        from .explain import format_report

        if self.report is None:
            return
        wanted = self.FILTERS[self.filter_var.get()]
        shown = dict(self.report, candidates=[c for c in self.report["candidates"]
                                              if wanted is None or c["category"] == wanted])
        self.text.delete("1.0", "end")
        self.text.insert("end", format_report(shown) + "\n")


def checksum_choices(package, contracts: dict) -> list[tuple[str, int, bool]]:
    """(ECU type, examples, confirmed) of the library, most examples first.
    Types without a name cannot be confirmed: that would cover anything."""

    counts: dict[str, int] = {}
    for family in (package["families"] if package is not None else []):
        label = family["family_key"].rpartition("|")[0]
        if label.upper() in ("", "ONBEKEND", "UNKNOWN", "UNDEFINED", "NODATA"):
            continue
        counts[label] = counts.get(label, 0) + sum(len(v["pairs"]) for v in family["variants"])
    return [(label, count, contracts.get(f"{label}|*", {}).get("contract") == "FLASH_TOOL_CORRECTS_ON_WRITE")
            for label, count in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]


class LibraryWindow:
    TABS = ("Bronmappen", "Overzicht", "Versies", "Checksum", "Instellingen")

    def __init__(self, app: TunerApp) -> None:
        tk, ttk = app.tk, app.ttk
        self.app, self.tk, self.ttk = app, tk, ttk
        self.win = tk.Toplevel(app.root)
        self.win.configure(bg=PALETTE["bg"])
        self.win.title("OLS Tuner – Bibliotheek")
        self.win.geometry("980x640")
        self.win.minsize(820, 560)
        self.last_log: list[str] = []
        self.last_state = None
        self._ui_queue: queue.Queue = queue.Queue()
        self._disk = OffThread(lambda done, result, error: app._results.put((None, done, result, error)),
                               inline=app.synchronous)
        self._variant_rows: dict[str, list] = {}
        self.notebook = ttk.Notebook(self.win)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=12)
        self.tabs = {}
        for name in self.TABS:
            frame = ttk.Frame(self.notebook, padding=12)
            self.notebook.add(frame, text=f"  {name}  ")
            self.tabs[name] = frame
        self._build_sources(self.tabs["Bronmappen"])
        self._build_overview(self.tabs["Overzicht"])
        self._build_packages(self.tabs["Versies"])
        self._build_checksum(self.tabs["Checksum"])
        self._build_settings(self.tabs["Instellingen"])
        self.refresh()
        self._poll_id = self.win.after(200, self.poll)
        self._fill_id = self.win.after(100, self._drain_ui)
        self.win.bind("<Destroy>", self._on_destroy, add="+")

    def _drain_ui(self) -> None:
        try:
            while True:
                self._fill(self._ui_queue.get_nowait())
        except queue.Empty:
            pass
        except Exception as exc:
            self.summary_var.set(f"Overzicht kon niet worden getoond: {exc}")
        if self.win.winfo_exists():
            self._fill_id = self.win.after(150, self._drain_ui)

    def _on_destroy(self, event) -> None:
        if event.widget is self.win and getattr(self, "_fill_id", None):
            try:
                self.win.after_cancel(self._fill_id)
            except Exception:
                pass
        if event.widget is self.win and getattr(self, "_poll_id", None):
            try:
                self.win.after_cancel(self._poll_id)
            except Exception:
                pass
            self._poll_id = None

    def select(self, name: str) -> None:
        self.notebook.select(self.tabs[name])

    # ----- Bronmappen -------------------------------------------------------
    def _build_sources(self, tab) -> None:
        ttk, tk = self.ttk, self.tk
        ttk.Label(tab, text="Mappen met WinOLS-projecten (.ols). Ze worden alleen gelezen; "
                  "submappen worden meegenomen.", style="Sub.TLabel").pack(anchor="w")
        buttons = ttk.Frame(tab)
        buttons.pack(fill="x", pady=(8, 6))
        ttk.Button(buttons, text="+  Map toevoegen…", command=self.add_folder).pack(side="left")
        ttk.Button(buttons, text="+  Netwerkpad toevoegen…", command=self.add_network_path).pack(side="left", padx=6)
        ttk.Button(buttons, text="Verwijderen", command=self.remove_folder).pack(side="left")
        ttk.Button(buttons, text="Dell-mappen herstellen", command=self.restore_defaults).pack(side="right")
        self.source_tree = ttk.Treeview(tab, columns=("name", "path", "status"), show="headings", height=6)
        for col, label, width in (("name", "Naam", 140), ("path", "Map", 400), ("status", "Laatste resultaat", 280)):
            self.source_tree.heading(col, text=label, anchor="w")
            self.source_tree.column(col, width=width, anchor="w")
        self.source_tree.pack(fill="x")

        run = ttk.LabelFrame(tab, text="  Bibliotheek bijwerken  ", style="Step.TLabelframe", padding=10)
        run.pack(fill="both", expand=True, pady=(12, 0))
        controls = ttk.Frame(run)
        controls.pack(fill="x")
        self.run_button = ttk.Button(controls, text="Bibliotheek bijwerken", style="Primary.TButton",
                                     command=self.update_library)
        self.run_button.pack(side="left")
        self.practice_button = ttk.Button(controls, text="Oefenen", command=self.practise)
        self.practice_button.pack(side="left", padx=(8, 0))
        self.continuous_button = ttk.Button(controls, text="Blijven oefenen", command=self.keep_practising)
        self.continuous_button.pack(side="left", padx=(8, 0))
        self.stop_button = ttk.Button(controls, text="Stoppen", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=8)
        ttk.Label(controls, text="Loopt op de achtergrond door, ook als u de app sluit. Na het bijwerken "
                  "oefent hij vanzelf: elk voorbeeld verbergen, opnieuw tunen en vergelijken.",
                  style="Muted.TLabel", wraplength=400).pack(side="left", padx=8)
        self.progress_var = tk.StringVar(value="")
        self.progress = ttk.Progressbar(run, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(10, 2))
        ttk.Label(run, textvariable=self.progress_var, style="Muted.TLabel").pack(anchor="w")
        log_frame = ttk.Frame(run)
        log_frame.pack(fill="both", expand=True, pady=(6, 0))
        self.log = tk.Text(log_frame, height=10, wrap="word", font=("Consolas", 9), relief="flat",
                           background=PALETTE["card"], foreground=PALETTE["text"],
                           insertbackground=PALETTE["text"], selectbackground=PALETTE["accent"],
                           selectforeground=PALETTE["on_accent"], highlightthickness=1,
                           highlightbackground=PALETTE["border"], padx=8, pady=6)
        scroll = ttk.Scrollbar(log_frame, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")


    def _browse_into(self, var) -> None:
        from tkinter import filedialog

        path = filedialog.askdirectory(title="Kies map")
        if path:
            var.set(path)

    def _sources(self) -> list[str]:
        return list(self.app.settings.data.get("sources", []))

    def _save_sources(self, sources: list[str]) -> None:
        self.app.settings.data["sources"] = sources
        self.app.settings.save()
        self.refresh_sources()

    def _add_source(self, path: str) -> None:
        path = path.strip().rstrip("\\/") or path.strip()
        if not path:
            return
        sources = self._sources()
        if any(split_source(s)[1].lower() == path.lower() for s in sources):
            self.write(f"Map staat al in de lijst: {path}")
            return
        name = Path(path).name or path
        names = {split_source(s)[0] for s in sources}
        base, n = name, 2
        while name in names:
            name, n = f"{base} ({n})", n + 1
        sources.append(f"{name}={path}")
        self._save_sources(sources)
        self.write(f"Map toegevoegd: {path}")

    def add_folder(self) -> None:
        from tkinter import filedialog

        path = filedialog.askdirectory(title="Map met WinOLS-projecten toevoegen", mustexist=True)
        if path:
            self._add_source(str(Path(path)))

    def add_network_path(self) -> None:
        from tkinter import simpledialog

        path = simpledialog.askstring("Netwerkpad toevoegen", "Netwerkpad, bijvoorbeeld \\\\Dell\\d\\Database 1:",
                                      parent=self.win)
        if path:
            self._add_source(path)

    def remove_folder(self) -> None:
        selected = set(self.source_tree.selection())
        if not selected:
            self.write("Selecteer eerst een map om te verwijderen.")
            return
        self._save_sources([s for i, s in enumerate(self._sources()) if f"src{i}" not in selected])

    def restore_defaults(self) -> None:
        sources = self._sources()
        for entry in DEFAULT_SOURCES:
            if entry not in sources:
                sources.append(entry)
        self._save_sources(sources)

    def refresh_sources(self) -> None:
        self.source_tree.delete(*self.source_tree.get_children())
        stats = self.app.settings.data.get("source_stats", {})
        for i, entry in enumerate(self._sources()):
            name, path = split_source(entry)
            self.source_tree.insert("", "end", iid=f"src{i}", values=(name, path, stats.get(name, "nog niet gelezen")))

    def write(self, text: str) -> None:
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.last_log = []  # force the next status poll to redraw

    def update_library(self) -> None:
        if not self._sources():
            self.write("Voeg eerst minstens één map toe.")
            return
        self.app.settings.save()
        if start_background(self.app.store.root):
            self.write("Bijwerken gestart op de achtergrond.")
        else:
            self.write("Het bijwerken loopt al.")
        self.poll(once=True)

    def practise(self) -> None:
        if self.app.package is None:
            self.write("Werk eerst de bibliotheek bij.")
            return
        if start_background(self.app.store.root, "practice"):
            self.write("Oefenen gestart op de achtergrond: elk voorbeeld wordt verborgen, opnieuw getuned uit de "
                       "rest van de database en vergeleken met de echte tune.")
        else:
            self.write("Er loopt al een achtergrondtaak.")
        self.poll(once=True)

    def keep_practising(self) -> None:
        self.app.settings.save()
        if start_background(self.app.store.root, "continuous"):
            self.write("Blijven oefenen gestart: nieuwe projecten scannen, leren, elk voorbeeld verbergen en "
                       "opnieuw tunen, en elke 30 minuten opnieuw. Loopt door tot u op Stoppen drukt.")
        else:
            self.write("Er loopt al een achtergrondtaak.")
        self.poll(once=True)

    def stop(self) -> None:
        request_stop(self.app.store.root)
        self.progress_var.set("Stoppen… lopende projecten worden afgemaakt, daarna wordt geleerd van wat al gescand is.")

    def poll(self, once: bool = False) -> None:
        """Read the progress off the window thread (the disk can stall), then show it."""

        root = self.app.store.root
        if not self._disk.submit(lambda: read_status(root), self._show_status):
            stall = stall_text(self._disk.waiting())
            if stall:
                self.progress_var.set(stall)
        if not once and self.win.winfo_exists():
            self._poll_id = self.win.after(1000, self.poll)

    def _show_status(self, status, error) -> None:
        if not self.win.winfo_exists():
            return
        try:
            if error is not None:
                raise error
            running = status["running"]
            self.run_button.configure(state="disabled" if running else "normal")
            self.practice_button.configure(state="disabled" if running else "normal")
            self.continuous_button.configure(state="disabled" if running else "normal")
            self.stop_button.configure(state="normal" if running else "disabled")
            cur = status.get("current") or {}
            if running:
                if cur.get("found"):
                    self.progress.configure(value=cur["done"] / cur["found"] * 100)
                text = (f"{cur.get('source', '')}: {cur.get('done', 0)} van {cur.get('found', 0)} projecten gelezen"
                        if cur else "Bezig…")
                if status.get("phase") == "leren":
                    text += " – nieuwe bibliotheekversie wordt gemaakt"
                if status.get("phase") == "oefenen":
                    text = f"Oefenen: {cur.get('done', 0)} van {cur.get('found', 0)} voorbeelden getest"
                if not self.progress_var.get().startswith("Stoppen"):
                    self.progress_var.set(text)
            elif status.get("state") in ("finished", "stopped", "failed", "interrupted"):
                labels = {"finished": "Klaar.", "stopped": "Gestopt – wat al gescand is, is bruikbaar.",
                          "failed": f"Mislukt: {status.get('message', '')}",
                          "interrupted": "Onderbroken (bijv. pc uitgezet). Klik op 'Bibliotheek bijwerken' om verder te gaan."}
                self.progress.configure(value=100 if status["state"] == "finished" else self.progress["value"])
                self.progress_var.set(labels[status["state"]])
            log = status.get("log") or []
            if log != self.last_log:
                self.log.delete("1.0", "end")
                self.log.insert("end", "\n".join(log) + "\n")
                self.log.see("end")
                self.last_log = log
            if status.get("state") != self.last_state:
                self.last_state = status.get("state")
                if status.get("sources"):
                    stats = self.app.settings.data.setdefault("source_stats", {})
                    for key, st in status["sources"].items():
                        total = st.get("total_pairs", st["confirmed_pairs"])
                        stats[key] = "niet bereikbaar" if st["status"].startswith("unavailable") else source_line(
                            st["found"], total, st.get("own_pairs", total), st["retry_pending"])
                    self.app.settings.save()
                if not running:
                    self.refresh()
        except Exception as exc:
            self.progress_var.set(f"Status kon niet worden gelezen: {exc}")

    # ----- Overzicht --------------------------------------------------------
    def _build_overview(self, tab) -> None:
        ttk, tk = self.ttk, self.tk
        self.summary_var = tk.StringVar()
        ttk.Label(tab, textvariable=self.summary_var, style="Big.TLabel").pack(anchor="w")
        self.scan_var = tk.StringVar()
        ttk.Label(tab, textvariable=self.scan_var, style="Sub.TLabel", wraplength=840, justify="left").pack(anchor="w", pady=(2, 8))
        top = ttk.Frame(tab)
        top.pack(fill="x")
        ttk.Button(top, text="Vernieuwen", command=self.refresh_overview).pack(side="right")
        frame = ttk.Frame(tab)
        frame.pack(fill="both", expand=True, pady=(6, 0))
        cols = (("tunings", "Soorten tuning", 180), ("projects", "Projecten", 80), ("pairs", "Voorbeelden", 95),
                ("practice", "Oefentests", 150), ("checksum", "Checksum", 120))
        self.overview = ttk.Treeview(frame, columns=[c[0] for c in cols], show="tree headings")
        self.overview.heading("#0", text="ECU-familie / softwarevariant")
        self.overview.column("#0", width=260)
        for col, label, width in cols:
            self.overview.heading(col, text=label, anchor="w")
            self.overview.column(col, width=width, anchor="w")
        scroll = ttk.Scrollbar(frame, command=self.overview.yview)
        self.overview.configure(yscrollcommand=scroll.set)
        self.overview.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.overview.bind("<<TreeviewOpen>>", self._open_family)

    def _scan_text(self) -> str:
        db = self.app.store.root / "library.sqlite3"
        if not db.exists():
            return "Nog niets gescand."
        import sqlite3

        try:
            connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            try:
                files = dict(connection.execute("SELECT source, COUNT(*) FROM files GROUP BY source").fetchall())
            finally:
                connection.close()
        except sqlite3.Error as exc:
            return f"Scanstatus niet leesbaar: {exc}"
        self._files = files
        return self._scan_line({src: (n, None, None) for src, n in files.items()})

    def _scan_line(self, counts: dict) -> str:
        """'Gescand per map – Database 3: 87529 gescand, 55878 voorbeelden (...)'; examples once counted."""

        parts = [f"{src}: {n} gescand" + ("" if total is None else f", {total} voorbeelden"
                                          + (f" ({total - own} ook in een andere map)" if total > own else ""))
                 for src, (n, total, own) in sorted(counts.items())]
        prefix = "Scan loopt nog. " if read_status(self.app.store.root)["running"] else ""
        return prefix + ("Gescand per map – " + "  ·  ".join(parts) if parts else "Nog niets gescand.")

    def _count_examples(self) -> dict:
        """Examples per folder; slow on a busy library disk (a minute or more), so it runs after the overview."""

        import sqlite3

        db = self.app.store.root / "library.sqlite3"
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
        try:
            totals = source_totals(connection)
        finally:
            connection.close()
        files = getattr(self, "_files", {})
        return {src: (files.get(src, 0), *totals.get(src, (0, 0))) for src in set(files) | set(totals)}

    def _fill_totals(self, counts: dict) -> None:
        stats = self.app.settings.data.setdefault("source_stats", {})
        changed = False
        for src, (found, total, own) in counts.items():
            if src in stats and stats[src] != "niet bereikbaar" and found:
                line = source_line(found, total, own)
                changed |= stats[src] != line
                stats[src] = line
        if changed:
            self.refresh_sources()
        lines = self.scan_var.get().split("\n", 1)
        self.scan_var.set(self._scan_line(counts) + ("\n" + lines[1] if len(lines) > 1 else ""))

    def refresh_overview(self) -> None:
        self.refresh()

    def _fill(self, data: dict) -> None:
        if "error" in data:
            self.summary_var.set(f"Overzicht kon niet worden geladen: {data['error']}")
            return
        if "totals" in data:
            self._fill_totals(data["totals"])
            return
        self._fill_overview(data)
        self._fill_packages(data)

    def _fill_overview(self, data: dict) -> None:
        self.overview.delete(*self.overview.get_children())
        self._variant_rows = {}
        package = self.app.package
        stats = stats_for_package(data["stats"], package["package_id"] if package else None)
        self.scan_var.set(data["scan"] + "\n" + summary_line(stats))
        if package is None:
            self.summary_var.set("Nog geen bibliotheekversie. Start 'Bibliotheek bijwerken'; tussentijds verschijnen "
                                 "hier de resultaten.")
            return
        contracts = data["contracts"]
        variants = sum(len(f["variants"]) for f in package["families"])
        self.summary_var.set(f"{len(package['training_selection'])} voorbeelden · {variants} softwarevarianten · "
                             f"{len(package['families'])} ECU-families")
        for family in package["families"]:
            contract = contract_for(contracts, family["family_key"]).get("contract", "UNKNOWN")
            check = "vastgelegd" if contract == "FLASH_TOOL_CORRECTS_ON_WRITE" else "niet vastgelegd"
            projects = len({p for v in family["variants"] for p in v["projects"]})
            pairs = sum(len(v["pairs"]) for v in family["variants"])
            fam_profiles = {p for v in family["variants"] for p in v["profiles"]}
            fam_id = self.overview.insert(
                "", "end", text=f"{family['ecu_type'] or family['family_key']}  ({family['size']:,} B)".replace(",", "."),
                values=(f"{len(fam_profiles)} {'soort' if len(fam_profiles) == 1 else 'soorten'}", projects, pairs,
                        self._practice_text(stats, family["family_key"]), check),
                open=False)
            if family["variants"]:
                self.overview.insert(fam_id, "end", text="…")  # filled when opened
                self._variant_rows[fam_id] = family["variants"]

    def _open_family(self, _event=None) -> None:
        item = self.overview.focus()
        variants = self._variant_rows.pop(item, None)
        if variants is None:
            return
        self.overview.delete(*self.overview.get_children(item))
        for variant in variants[:500]:
            label = variant["variant_key"].replace("|", "  ·  ")
            tunings = ", ".join(profile_label(p) for p in sorted(variant["profiles"]))
            self.overview.insert(item, "end", text=label[:120], values=(
                tunings, len(variant["projects"]), len(variant["pairs"]), "", ""))
        if len(variants) > 500:
            self.overview.insert(item, "end", text=f"… en nog {len(variants) - 500} varianten")

    @staticmethod
    def _practice_text(stats: dict, family_key: str) -> str:
        f = stats.get("families", {}).get(family_key)
        if not f or not f["tests"]:
            return "nog niet"
        return f"{f['good']}/{f['tests']} goed ({f['average_score']:.0%})"

    # ----- Versies ---------------------------------------------------------
    def _build_packages(self, tab) -> None:
        ttk = self.ttk
        ttk.Label(tab, text="U hoeft hier normaal niets te doen. Elke keer dat de bibliotheek wordt bijgewerkt, "
                  "maakt de app automatisch een nieuwe versie van wat hij geleerd heeft en gebruikt die meteen. "
                  "Oudere versies blijven bewaard, zodat u terug kunt.", style="Sub.TLabel", wraplength=840,
                  justify="left").pack(anchor="w", pady=(0, 8))
        frame = ttk.Frame(tab)
        frame.pack(fill="both", expand=True)
        cols = (("active", "", 70), ("date", "Gemaakt", 170), ("pairs", "Voorbeelden", 100),
                ("variants", "Softwarevarianten", 130), ("id", "Kenmerk", 150))
        self.package_tree = ttk.Treeview(frame, columns=[c[0] for c in cols], show="headings", height=10)
        for col, label, width in cols:
            self.package_tree.heading(col, text=label, anchor="w")
            self.package_tree.column(col, width=width, anchor="w")
        self.package_tree.pack(side="left", fill="both", expand=True)
        buttons = ttk.Frame(frame)
        buttons.pack(side="left", fill="y", padx=(10, 0))
        ttk.Button(buttons, text="Terug naar vorige versie", command=self.rollback).pack(fill="x")
        ttk.Button(buttons, text="Back-up maken…", command=self.export_package).pack(fill="x", pady=(16, 4))
        ttk.Button(buttons, text="Back-up terugzetten…", command=self.attach).pack(fill="x")
        ttk.Label(tab, text="Een back-up (.olstune) bevat gegevens uit klantbestanden: alleen lokaal bewaren. "
                  "Handig om de bibliotheek naar een andere pc te verhuizen.", style="Muted.TLabel").pack(anchor="w", pady=(8, 0))

    def refresh_packages(self) -> None:
        self.refresh()

    def _fill_packages(self, data: dict) -> None:
        self.package_tree.delete(*self.package_tree.get_children())
        for item in sorted(data["packages"], key=lambda i: i.get("created_at", ""), reverse=True):
            if "error" in item:
                continue
            self.package_tree.insert("", "end", values=(
                "in gebruik" if item["package_id"] == data["active"] else "", item["created_at"].replace("T", " ")[:16],
                item["pairs"], item["variants"], item["package_id"]))

    def attach(self) -> None:
        from tkinter import filedialog, messagebox

        path = filedialog.askopenfilename(title="Back-up terugzetten",
                                          filetypes=[("Bibliotheek-back-up", "*.olstune"), ("Alle bestanden", "*.*")])
        if not path:
            return
        try:
            self.app.store.install_file(Path(path))
        except (OSError, ValueError) as exc:
            messagebox.showerror("Terugzetten mislukt", str(exc), parent=self.win)
            return
        self.app.reload_package()
        self.refresh()
        messagebox.showinfo("Teruggezet", "De back-up is teruggezet en in gebruik.", parent=self.win)

    def rollback(self) -> None:
        from tkinter import messagebox

        try:
            self.app.store.rollback()
        except ValueError as exc:
            messagebox.showinfo("Geen vorige versie", str(exc), parent=self.win)
            return
        self.app.reload_package()
        self.refresh()
        messagebox.showinfo("Teruggezet", "De vorige versie is weer in gebruik.", parent=self.win)

    def export_package(self) -> None:
        from tkinter import filedialog, messagebox

        if not self.app.package:
            messagebox.showinfo("Geen versie", "Er is nog geen bibliotheekversie.", parent=self.win)
            return
        path = filedialog.asksaveasfilename(defaultextension=".olstune",
                                            initialfile=f"bibliotheek-{self.app.package['created_at'][:10]}.olstune",
                                            filetypes=[("Bibliotheek-back-up", "*.olstune")])
        if path:
            write_package(self.app.package, Path(path))
            messagebox.showinfo("Back-up gemaakt", f"Opgeslagen als {path}", parent=self.win)

    # ----- Checksum ---------------------------------------------------------
    def _build_checksum(self, tab) -> None:
        ttk, tk = self.ttk, self.tk
        ttk.Label(tab, text="De app wijzigt geen checksums. Leg per ECU-familie vast hoe de checksum wordt "
                  "gecorrigeerd; zonder dit maakt de app voor die familie geen bruikbare BIN.",
                  style="Sub.TLabel", wraplength=820).pack(anchor="w")
        form = ttk.Frame(tab)
        form.pack(fill="x", pady=10)
        ttk.Label(form, text="ECU-familie:").grid(row=0, column=0, sticky="w")
        self.family_var = tk.StringVar()
        self.family_box = ttk.Combobox(form, textvariable=self.family_var, state="readonly", width=42)
        self.family_box.grid(row=0, column=1, sticky="w", padx=6)
        self.corrects_var = tk.BooleanVar()
        ttk.Checkbutton(form, text="AutoTuner corrigeert de checksum bij het schrijven (door mij gecontroleerd)",
                        variable=self.corrects_var).grid(row=1, column=1, sticky="w", padx=6, pady=6)
        ttk.Label(form, text="Onderbouwing:").grid(row=2, column=0, sticky="w")
        self.evidence_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.evidence_var, width=70).grid(row=2, column=1, sticky="we", padx=6)
        ttk.Button(form, text="Vastleggen", command=self.save_contract).grid(row=3, column=1, sticky="w", padx=6, pady=8)
        self.contract_tree = ttk.Treeview(tab, columns=("family", "contract", "evidence", "date"),
                                          show="headings", height=8)
        for col, label, width in (("family", "ECU-familie", 220), ("contract", "Status", 200),
                                  ("evidence", "Onderbouwing", 280), ("date", "Vastgelegd", 150)):
            self.contract_tree.heading(col, text=label)
            self.contract_tree.column(col, width=width, anchor="w")
        self.contract_tree.pack(fill="both", expand=True)
        self._build_checksum_choice(tab)

    def _build_checksum_choice(self, tab) -> None:
        """One line per ECU type with the number of examples: tick once what
        the flash tool corrects, for every read size of that type."""

        ttk, tk = self.ttk, self.tk
        box = ttk.LabelFrame(tab, text="  Keuzelijst per ECU-type  ", padding=8)
        box.pack(fill="both", expand=True, pady=(10, 0))
        bar = ttk.Frame(box)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="Zoeken:").pack(side="left")
        self.choice_filter = tk.StringVar()
        entry = ttk.Entry(bar, textvariable=self.choice_filter, width=22)
        entry.pack(side="left", padx=6)
        entry.bind("<KeyRelease>", lambda _e: self.fill_checksum_choice())
        ttk.Button(bar, text="AutoTuner corrigeert deze", command=lambda: self.set_checksum_choice(True)).pack(side="left")
        ttk.Button(bar, text="Niet (meer) zeker", command=lambda: self.set_checksum_choice(False)).pack(side="left", padx=6)
        self.choice_summary = tk.StringVar()
        ttk.Label(bar, textvariable=self.choice_summary, style="Muted.TLabel").pack(side="left", padx=6)
        frame = ttk.Frame(box)
        frame.pack(fill="both", expand=True)
        self.choice_tree = ttk.Treeview(frame, columns=("ecu", "count", "status"), show="headings", height=9,
                                        selectmode="extended")
        for col, label, width in (("ecu", "ECU-type", 240), ("count", "Voorbeelden", 110),
                                  ("status", "Checksum", 260)):
            self.choice_tree.heading(col, text=label, anchor="w")
            self.choice_tree.column(col, width=width, anchor="w")
        scroll = ttk.Scrollbar(frame, command=self.choice_tree.yview)
        self.choice_tree.configure(yscrollcommand=scroll.set)
        self.choice_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")

    def fill_checksum_choice(self) -> None:
        rows = checksum_choices(self.app.package, self.app.store.contracts())
        wanted = self.choice_filter.get().strip().upper()
        self.choice_tree.delete(*self.choice_tree.get_children())
        for label, count, confirmed in [x for x in rows if wanted in x[0]][:400]:
            self.choice_tree.insert("", "end", iid=label, values=(
                label, count, "AutoTuner corrigeert (door u bevestigd)" if confirmed else "niet bevestigd"))
        total = sum(count for _l, count, _c in rows)
        done = sum(count for _l, count, confirmed in rows if confirmed)
        self.choice_summary.set(f"Bevestigd: {done / total:.0%} van de voorbeelden" if total else "")

    def set_checksum_choice(self, confirmed: bool) -> None:
        from tkinter import messagebox

        labels = list(self.choice_tree.selection())
        if not labels:
            messagebox.showinfo("Kies ECU-typen", "Selecteer eerst een of meer regels.", parent=self.win)
            return
        shown = ", ".join(labels[:8]) + (f" en nog {len(labels) - 8}" if len(labels) > 8 else "")
        question = (f"Weet u zeker dat AutoTuner bij deze ECU's de checksum corrigeert bij het schrijven?\n\n{shown}\n\n"
                    "Klopt dit niet, dan kan een ECU na het schrijven niet meer starten."
                    if confirmed else f"De bevestiging intrekken voor:\n\n{shown}?")
        if not messagebox.askyesno("Checksum", question, parent=self.win):
            return
        for label in labels:
            self.app.store.set_contract(
                f"{label}|*", "FLASH_TOOL_CORRECTS_ON_WRITE" if confirmed else "UNKNOWN",
                "Door gebruiker bevestigd in de keuzelijst: AutoTuner corrigeert bij schrijven")
        self.refresh()
        self.refresh_checksum()
        self.app._made.clear()  # made before the rule was known
        self.app.check_original()

    def refresh_checksum(self) -> None:
        self.fill_checksum_choice()
        families = [f["family_key"] for f in (self.app.package["families"] if self.app.package else [])]
        self.family_box.configure(values=families)
        self.contract_tree.delete(*self.contract_tree.get_children())
        for key, item in sorted(self.app.store.contracts().items()):
            status = "AutoTuner corrigeert" if item["contract"] == "FLASH_TOOL_CORRECTS_ON_WRITE" else "onbekend"
            self.contract_tree.insert("", "end", values=(key, status, item["evidence"], item["recorded_at"][:19]))

    def save_contract(self) -> None:
        from tkinter import messagebox

        if not self.family_var.get():
            messagebox.showinfo("Kies een familie", "Kies eerst een ECU-familie.", parent=self.win)
            return
        try:
            self.app.store.set_contract(
                self.family_var.get(),
                "FLASH_TOOL_CORRECTS_ON_WRITE" if self.corrects_var.get() else "UNKNOWN",
                self.evidence_var.get(),
            )
        except ValueError as exc:
            messagebox.showerror("Niet vastgelegd", str(exc), parent=self.win)
            return
        self.refresh()
        self.app._made.clear()  # made before the rule was known
        self.app.check_original()

    # ----- Instellingen -----------------------------------------------------
    def _build_settings(self, tab) -> None:
        ttk, tk = self.ttk, self.tk
        out = ttk.LabelFrame(tab, text="  Uitvoer  ", padding=8)
        out.pack(fill="x")
        self.output_var = tk.StringVar(value=self.app.settings.data["output_dir"])
        ttk.Label(out, text="Standaardmap voor getunde BIN's:").grid(row=0, column=0, sticky="w")
        ttk.Entry(out, textvariable=self.output_var, width=60).grid(row=0, column=1, sticky="we", padx=6)
        ttk.Button(out, text="Kies…", command=lambda: self._browse_into(self.output_var)).grid(row=0, column=2)
        out.columnconfigure(1, weight=1)
        match = ttk.LabelFrame(tab, text="  Overzetten van een vergelijkbaar bestand  ", padding=8)
        match.pack(fill="x", pady=(12, 0))
        self.sim_var = tk.StringVar(value=str(self.app.settings.data.get("min_similarity", 70)))
        self.cov_var = tk.StringVar(value=str(self.app.settings.data.get("min_coverage", 100)))
        ttk.Label(match, text="Minimale gelijkenis met een bestand uit de database (%):").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(match, from_=30, to=100, textvariable=self.sim_var, width=6).grid(row=0, column=1, sticky="w", padx=6)
        ttk.Label(match, text="Minimaal deel van de wijzigingen dat geplaatst moet worden (%):").grid(row=1, column=0, sticky="w")
        ttk.Spinbox(match, from_=50, to=100, textvariable=self.cov_var, width=6).grid(row=1, column=1, sticky="w", padx=6)
        ttk.Label(match, text="Standaard 70% en 100%. Lager zetten maakt meer mogelijk, maar controleer het resultaat dan zelf "
                  "in WinOLS.", style="Muted.TLabel", wraplength=780).grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        adv = ttk.LabelFrame(tab, text="  Geavanceerd (optioneel)  ", padding=8)
        adv.pack(fill="x", pady=(12, 0))
        self.exports_var = tk.StringVar(value=self.app.settings.data.get("exports", ""))
        self.py_ols_var = tk.StringVar(value=self.app.settings.data.get("py_ols", ""))
        for row, (label, var) in enumerate((("Map met WinOLS-exports (extra bewijs):", self.exports_var),
                                            ("py-ols i.p.v. ingebouwde lezer:", self.py_ols_var))):
            ttk.Label(adv, text=label).grid(row=row, column=0, sticky="w")
            ttk.Entry(adv, textvariable=var, width=60).grid(row=row, column=1, sticky="we", padx=6, pady=2)
            ttk.Button(adv, text="Kies…", command=lambda v=var: self._browse_into(v)).grid(row=row, column=2)
        adv.columnconfigure(1, weight=1)
        self.damos_dir_var = tk.StringVar(value=self.app.settings.data.get("damos_extra_dir", ""))
        ttk.Label(adv, text="Extra map met A2L/DAMOS:").grid(row=2, column=0, sticky="w")
        ttk.Entry(adv, textvariable=self.damos_dir_var, width=60).grid(row=2, column=1, sticky="we", padx=6, pady=2)
        ttk.Button(adv, text="Kies…", command=lambda: self._browse_into(self.damos_dir_var)).grid(row=2, column=2)
        ttk.Label(adv, text="A2L-bestanden (ook in ZIP) worden na Opslaan op de achtergrond ingelezen; "
                  "gesloten .dam- en .kp-bestanden worden niet ondersteund. Ook de server gebruikt deze map.",
                  style="Muted.TLabel", wraplength=750).grid(row=3, column=0, columnspan=3, sticky="w")

        ttk.Button(tab, text="Opslaan", command=self.save_settings).pack(anchor="w", pady=12)
        ttk.Label(tab, text=f"Lokale gegevens (bibliotheek, pakketten): {self.app.store.root}",
                  style="Muted.TLabel").pack(anchor="w")
        ttk.Button(tab, text="Open gegevensmap", command=lambda: open_path(self.app.store.root)).pack(anchor="w", pady=4)
        ttk.Button(tab, text="Diagnose opslaan…", command=self.app.save_diagnostics).pack(anchor="w", pady=4)
        ttk.Label(tab, text="Logboeken: app.log (tunen), library_worker.log en library_status.json (bijwerken) "
                  "in de gegevensmap. 'Diagnose opslaan' bundelt ze zonder klantbestanden.",
                  style="Muted.TLabel", wraplength=820).pack(anchor="w")

    def save_settings(self) -> None:
        extra = self.damos_dir_var.get().strip()
        changed = extra != self.app.settings.data.get("damos_extra_dir", "")
        self.app.settings.data.update({"output_dir": self.output_var.get(), "exports": self.exports_var.get(),
                                       "py_ols": self.py_ols_var.get(), "min_similarity": self.sim_var.get(),
                                       "min_coverage": self.cov_var.get(), "damos_extra_dir": extra})
        self.app.settings.save()
        if changed:
            self.app.reindex_damos()
        self.write("Instellingen opgeslagen." + (" A2L-map wordt op de achtergrond ingelezen." if changed else ""))

    def refresh(self) -> None:
        """Gather overview data off the GUI thread, then fill the tabs."""

        self.refresh_sources()
        self.refresh_checksum()
        self.summary_var.set("Gegevens worden geladen…")
        store = self.app.store

        def work() -> None:
            try:
                data = {"scan": self._scan_text(), "packages": store.list_packages(), "active": store.active_id(),
                        "contracts": store.contracts(), "stats": read_stats(store.root)}
                self._ui_queue.put(data)
            except Exception as exc:
                self._ui_queue.put({"error": str(exc)})
                return
            try:
                self._ui_queue.put({"totals": self._count_examples()})
            except Exception:  # the counts per folder are extra; the overview is already shown
                pass

        threading.Thread(target=work, daemon=True).start()


_CRASH_FILE = None
CLEAN_EXIT = "--- netjes afgesloten"


class quiet_native_faults:
    """While Windows' own open window runs, its shell extensions raise and
    handle COM errors (0x80040155, 0x800706ba). faulthandler wrote those to
    crash.log as "Windows fatal exception" although nothing crashed and the
    app went on. A real crash is still seen: that session has no
    "netjes afgesloten" line."""

    def __enter__(self):
        import faulthandler

        self.was = faulthandler.is_enabled() and _CRASH_FILE is not None
        if self.was:
            faulthandler.disable()
        return self

    def __exit__(self, *exc):
        import faulthandler

        if self.was:
            faulthandler.enable(file=_CRASH_FILE, all_threads=True)
        return False


def previous_session_ended_cleanly(text: str) -> bool:
    """True when the last session in crash.log closed normally. Logs from
    before this check (no clean-exit lines at all) are not judged."""

    if CLEAN_EXIT not in text:
        return True
    return CLEAN_EXIT in text[text.rfind("--- start"):]


def _mark_clean_exit() -> None:
    if _CRASH_FILE is not None:
        from datetime import datetime

        try:
            _CRASH_FILE.write(f"{CLEAN_EXIT} {datetime.now():%Y-%m-%d %H:%M:%S} ---\n")
            _CRASH_FILE.flush()
        except (OSError, ValueError):
            pass


def _install_crash_logging(root: Path) -> None:
    """Record every crash: Python errors anywhere (also in threads) go to
    app.log, hard crashes (e.g. a native fault) to crash.log."""

    import faulthandler
    import traceback

    global _CRASH_FILE
    from datetime import datetime

    log = app_logger(root, background=True)
    try:
        root.mkdir(parents=True, exist_ok=True)
        path = root / "crash.log"
        try:
            earlier = path.read_bytes()[-200_000:].decode("utf-8", "replace")
        except OSError:
            earlier = ""
        if not previous_session_ended_cleanly(earlier):
            log.warning("De vorige sessie is niet netjes afgesloten (vastgelopen, gecrasht of pc uitgezet); "
                        "zie crash.log.")
        crash_file = open(path, "a", encoding="utf-8")
        crash_file.write(f"\n--- start {SOFTWARE_VERSION} {datetime.now():%Y-%m-%d %H:%M:%S} ---\n")
        crash_file.flush()
        faulthandler.enable(file=crash_file, all_threads=True)
        _CRASH_FILE = crash_file
    except OSError:
        pass

    def excepthook(exc_type, exc, tb):
        log.error("Onverwachte fout: %s", "".join(traceback.format_exception(exc_type, exc, tb)))

    def thread_hook(args):
        log.error("Onverwachte fout in achtergrondtaak: %s",
                  "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))

    sys.excepthook = excepthook
    threading.excepthook = thread_hook


def main(argv: list[str] | None = None) -> int:
    import multiprocessing

    multiprocessing.freeze_support()  # worker processes of the frozen EXE
    argv = list(sys.argv[1:] if argv is None else argv)
    if sys.stdout is None or sys.stderr is None:
        # Windowed EXE has no console: send text output to OLS_TUNER_LOG.
        target = os.environ.get("OLS_TUNER_LOG") or os.devnull
        stream = open(target, "a", encoding="utf-8")
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream
    if argv and argv[0] == "--selftest":
        from .selftest import run

        result = run()
        print(json.dumps(result, indent=2))
        return 0 if result["passed"] else 1
    if argv and argv[0] != "--gui-smoke":  # argparse owns the command list, including --help
        from .__main__ import main as cli_main

        return cli_main(argv)
    _install_crash_logging(PackageStore().root)
    import tkinter as tk

    root = tk.Tk()
    app = TunerApp(root)
    root.protocol("WM_DELETE_WINDOW", lambda: (app.close(), root.destroy()))
    if argv and argv[0] == "--gui-smoke":
        # Build every screen, then close: used in CI.
        window = app.open_library()
        for name in LibraryWindow.TABS:
            window.select(name)
            root.update()
        root.after(1500, root.destroy)
    root.mainloop()
    _mark_clean_exit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
