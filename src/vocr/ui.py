"""Terminal polish: logo, phase pipeline, boxes, tables, spinner, celebrate.

Pure local rendering, zero model tokens. Every element degrades to plain text
when stdout is not an interactive terminal (plugin/MCP, pipes, CI, tests) or
when NO_COLOR / VOCR_PLAIN is set, falls back to ASCII when stdout cannot
encode Unicode (cp1252 consoles), and never raises on encoding errors.
VOCR_NO_ANIM keeps colors but skips the tiny reveal animations.
"""

from __future__ import annotations

import functools
import itertools
import os
import shutil
import sys
import threading
import time
from contextlib import contextmanager
from typing import Iterator

import typer

LOGO = """\
██╗   ██╗ ██████╗  ██████╗██████╗
██║   ██║██╔═══██╗██╔════╝██╔══██╗
██║   ██║██║   ██║██║     ██████╔╝
╚██╗ ██╔╝██║   ██║██║     ██╔══██╗
 ╚████╔╝ ╚██████╔╝╚██████╗██║  ██║
  ╚═══╝   ╚═════╝  ╚═════╝╚═╝  ╚═╝"""
LOGO_ASCII = r"""
__     __ ___    ____  ____
\ \   / // _ \  / ___||  _ \
 \ \ / /| | | || |    | |_) |
  \ V / | |_| || |___ |  _ <
   \_/   \___/  \____||_| \_\
""".strip("\n")
LOGO_COLORS = ["bright_cyan", "bright_cyan", "cyan", "cyan", "blue", "blue"]

PHASES = [
    ("Vision", "Ziel klaeren"),
    ("Organize", "Tasks planen"),
    ("Code", "Worker programmieren"),
    ("Review", "Pruefen & promoten"),
]

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SPINNER_ASCII = "|/-\\"

# status -> (unicode, ascii, color)
SYMBOLS = {
    "planned": ("○", "o", "bright_black"),
    "running": ("▶", ">", "cyan"),
    "accepted": ("✔", "+", "green"),
    "needs_changes": ("✎", "~", "yellow"),
    "blocked": ("✖", "x", "red"),
    "abgebrochen": ("⚠", "!", "yellow"),
    "promoted": ("◆", "*", "bright_green"),
    "aborted": ("–", "-", "bright_black"),
}


# --------------------------------------------------------------- capabilities
@functools.lru_cache(maxsize=1)
def _enable_windows_vt() -> bool:
    """Turn on ANSI escape processing for legacy Windows consoles."""
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return bool(os.getenv("WT_SESSION") or os.getenv("TERM"))  # mintty/WT
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004) or mode.value & 0x0004)
    except Exception:
        return False


def fancy() -> bool:
    """True when colors/animations are allowed (interactive TTY, not disabled)."""
    if os.getenv("NO_COLOR") or os.getenv("VOCR_PLAIN"):
        return False
    try:
        if not sys.stdout.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    return _enable_windows_vt()


def unicode_ok() -> bool:
    encoding = (getattr(sys.stdout, "encoding", "") or "").lower().replace("-", "")
    return encoding.startswith("utf")


def _uni() -> bool:
    return fancy() and unicode_ok()


def _animate() -> bool:
    return fancy() and not os.getenv("VOCR_NO_ANIM")


def width() -> int:
    try:
        return max(20, min(shutil.get_terminal_size((80, 24)).columns, 120))
    except (OSError, ValueError):
        return 80


def _c(text: str, fg: str | None = None, *, bold: bool = False, dim: bool = False) -> str:
    if not fancy() or not (fg or bold or dim):
        return text
    return typer.style(text, fg=fg, bold=bold, dim=dim)


def _write(text: str) -> None:
    """Write without ever raising on encoding errors or closed streams."""
    stream = sys.stdout
    try:
        try:
            stream.write(text)
        except UnicodeEncodeError:
            enc = getattr(stream, "encoding", None) or "ascii"
            stream.write(text.encode(enc, "replace").decode(enc, "replace"))
        stream.flush()
    except (ValueError, OSError, AttributeError):
        pass


def _line(text: str = "") -> None:
    _write(text + "\n")


def _fit(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + ("…" if _uni() else "~")


def _sleep(seconds: float) -> None:
    if _animate():
        time.sleep(seconds)


# ------------------------------------------------------------------- elements
def symbol(status: str) -> tuple[str, str | None]:
    uni, ascii_char, color = SYMBOLS.get(status, ("•", "-", None))
    return (uni if _uni() else ascii_char), color


def banner(compact: bool = False) -> None:
    """Big logo (init/vision) or a one-line header; silent in plain mode."""
    if not fancy():
        return
    try:
        from vocr import __version__ as version
    except Exception:  # pragma: no cover - defensive
        version = ""
    uni = unicode_ok()
    dot = " · " if uni else " - "
    initials = dot.join(_c(name[0], "bright_cyan", bold=True) + _c(name[1:], dim=True) for name, _ in PHASES)
    if compact:
        mark = "◆" if uni else "*"
        _line(f"{_c(mark, 'cyan')} {_c('VOCR', 'bright_cyan', bold=True)} {_c(version, dim=True)}  {initials}")
        return
    logo = (LOGO if uni else LOGO_ASCII).splitlines()
    if max(map(len, logo)) + 2 > width():
        return banner(compact=True)
    _line()
    for row, color in zip(logo, itertools.cycle(LOGO_COLORS)):
        _line("  " + _c(row, color, bold=True))
        _sleep(0.04)
    _line(f"  {initials}   {_c('v' + version if version else '', dim=True)}")
    _line()


def rule(title: str = "") -> None:
    if not fancy():
        if title:
            _line(f"== {title} ==")
        return
    char = "─" if unicode_ok() else "-"
    span = min(72, width() - 2)
    head = f"{char * 2} {title} " if title else ""
    _line(_c(head, "cyan") + _c(char * max(0, span - len(head)), "bright_black"))


def phase(name: str) -> None:
    """Step header with a mini pipeline, e.g. [V]━[O]━[C]━[R] (current lit)."""
    names = [p[0].lower() for p in PHASES]
    key = name.strip().lower()
    if key not in names:
        rule(name)
        return
    index = names.index(key)
    title, subtitle = PHASES[index]
    if not fancy():
        _line(f"== [{index + 1}/4] {title}: {subtitle} ==")
        return
    uni = unicode_ok()
    link = "━" if uni else "-"
    parts = []
    for i, (label, _) in enumerate(PHASES):
        cell = f"[{label[0]}]"
        if i < index:
            parts.append(_c(cell, "green"))
        elif i == index:
            parts.append(typer.style(f" {label[0]} ", fg="black", bg="cyan", bold=True))
        else:
            parts.append(_c(cell, "bright_black"))
        if i < len(PHASES) - 1:
            parts.append(_c(link, "green" if i < index else "bright_black"))
    sep = "·" if uni else "-"
    extra = f"{sep} {subtitle}  ({index + 1}/4)" if width() >= 56 else ""
    _line()
    _line(f"  {''.join(parts)}   {_c(title, 'bright_cyan', bold=True)} {_c(extra, dim=True)}")


def box(title: str, lines: list[str]) -> None:
    """Framed block for Vision summary / plan; plain mode prints title + indented lines."""
    if not fancy():
        _line(f"== {title} ==")
        for text in lines:
            _line(f"  {text}")
        return
    tl, tr, bl, br, h, v = ("╭", "╮", "╰", "╯", "─", "│") if unicode_ok() else ("+", "+", "+", "+", "-", "|")
    inner = min(width() - 4, max([len(title) + 4, *(len(t) + 2 for t in lines), 30]))
    head = f"{h} {_fit(title, inner - 4)} "
    _line(_c(tl + h, "cyan") + _c(head[1:], "bright_cyan", bold=True) + _c(h * (inner - len(head)) + tr, "cyan"))
    for text in lines or [""]:
        body = _fit(text, inner - 2)
        _line(f"{_c(v, 'cyan')} {body}{' ' * (inner - 2 - len(body))} {_c(v, 'cyan')}")
    _line(_c(bl + h * inner + br, "cyan"))


def task_table(rows: list[tuple[str, str, str]]) -> None:
    """Aligned (id, status, title) rows with status symbols, truncated to width."""
    if not rows:
        return
    id_w = max(len(r[0]) for r in rows)
    st_w = max(len(r[1]) for r in rows)
    for task_id, status, title in rows:
        mark, color = symbol(status)
        room = width() - (id_w + st_w + 9)
        _line(
            f"  {_c(mark, color)} {_c(task_id.ljust(id_w), bold=True)}  "
            f"{_c(status.ljust(st_w), color)}  {_fit(title, room)}"
        )


def celebrate(message: str) -> None:
    """Short sparkle sweep, then a green success line (plain: '+ message')."""
    if not fancy():
        _line(f"+ {message}")
        return
    uni = unicode_ok()
    if _animate():
        span = min(32, width() - 4)
        sparks = "✦✧⋆·" if uni else "*+."
        bar = "━" if uni else "="
        for step in range(1, span + 1, 2):
            trail = "".join(sparks[(step + k) % len(sparks)] for k in range(3))
            _write("\r  " + _c(bar * step, "green") + _c(trail, "bright_yellow") + "\033[K")
            time.sleep(0.3 / (span / 2))
        _write("\r\033[K")
    star = "✦" if uni else "*"
    _line(f"  {_c(star, 'bright_yellow')} {_c(message, 'bright_green', bold=True)} {_c(star, 'bright_yellow')}")


# -------------------------------------------------------------------- spinner
def _elapsed(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds}s" if seconds < 60 else f"{seconds // 60}:{seconds % 60:02d}"


class Spinner:
    """Animated status line; thread-safe `print` keeps log lines above it."""

    def __init__(self, text: str, persist: bool = True) -> None:
        self.text = text
        self.persist = persist
        self.enabled = fancy()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._started = time.monotonic()
        self._frame = "|"

    def _render(self) -> None:  # caller holds the lock
        elapsed = _elapsed(time.monotonic() - self._started)
        text = _fit(self.text, width() - len(elapsed) - 6)
        _write(f"\r{_c(self._frame, 'cyan')} {text} {_c(elapsed, 'bright_black')}\033[K")

    def _loop(self) -> None:
        for frame in itertools.cycle(SPINNER if unicode_ok() else SPINNER_ASCII):
            with self._lock:
                self._frame = frame
                self._render()
            if self._stop.wait(0.08):
                break

    def print(self, message: str, color: str | None = None) -> None:
        with self._lock:
            if self.enabled:
                _write("\r\033[K")
            _line(_c(message, color))
            if self.enabled and self._thread and not self._stop.is_set():
                self._render()

    def update(self, text: str) -> None:
        with self._lock:
            self.text = text

    def __enter__(self) -> "Spinner":
        if self.enabled:
            self._thread = threading.Thread(target=self._loop, name="vocr-spinner", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, exc_type: object, *_: object) -> None:
        self._stop.set()
        if not self._thread:
            return
        self._thread.join(timeout=1)
        with self._lock:
            _write("\r\033[K")
            if self.persist:
                mark, color = symbol("blocked" if exc_type else "accepted")
                elapsed = _elapsed(time.monotonic() - self._started)
                _line(f"{_c(mark, color)} {self.text} {_c(elapsed, 'bright_black')}")


@contextmanager
def spinner(text: str, persist: bool = True) -> Iterator[Spinner]:
    """Spinner context; `persist` leaves a final ✔/✖ line (fancy mode only)."""
    with Spinner(text, persist=persist) as spin:
        yield spin
