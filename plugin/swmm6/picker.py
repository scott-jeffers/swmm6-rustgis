"""The system's Open dialog, for commands.

RustGIS gives tools a Browse button, but not commands, and only a command can add layers to
an empty map. A process plugin is an ordinary program on the user's desktop, though, so it
can show the system's own Open dialog itself:

- macOS: AppleScript's ``choose file`` (the Finder dialog);
- Windows: Tk's file dialog, which is the Windows one (IFileDialog);
- Linux: zenity or kdialog when there is one, else Tk.

The dialog runs in a program of its own, so it can be closed before RustGIS's limit for a
command (2 minutes on the desktop) and nothing it prints reaches the plugin protocol.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


class NoDialogError(RuntimeError):
    """No Open dialog can be shown here (no desktop, as in a script or on a server)."""


#: Seconds the dialog stays open: a command must answer RustGIS within 120.
WAIT = 100


def choose_file(title: str, extensions: list[str], folder: str | None = None, wait: float = WAIT) -> Path | None:
    """The file the user picks, or None when they cancel.

    Raises:
        NoDialogError: There's no way to show a dialog here.
        TimeoutError: Nothing was picked in ``wait`` seconds.
    """
    if os.environ.get("CI") or os.environ.get("SWMM6_NO_DIALOG"):
        raise NoDialogError("not on a desktop (CI)")
    start = folder if folder and Path(folder).is_dir() else str(Path.home())
    args = json.dumps({"title": title, "extensions": extensions, "start": start})
    flags = 0x08000000 if sys.platform.startswith("win") else 0  # CREATE_NO_WINDOW: no console flashes up
    try:
        r = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), args],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=wait,
            creationflags=flags,
        )
    except subprocess.TimeoutExpired as e:
        raise TimeoutError(f"The Open dialog closed after {int(wait)} seconds") from e
    try:
        answer = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as e:
        raise NoDialogError(f"the dialog failed: {(r.stderr or r.stdout).strip()[-300:]}") from e
    if "error" in answer:
        raise NoDialogError(answer["error"])
    return Path(answer["path"]) if answer.get("path") else None


def _pick(title: str, extensions: list[str], start: str) -> str | None:
    errors: list[str] = []
    for way in _ways():
        try:
            return way(title, extensions, start)
        except NoDialogError as e:
            errors.append(str(e))
    raise NoDialogError("; ".join(errors) or "no file dialog here")


def _ways():
    if sys.platform == "darwin":
        return [_mac, _tk]
    if sys.platform.startswith("win"):
        return [_tk]
    return [_zenity, _kdialog, _tk]


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=3600)


def _mac(title: str, extensions: list[str], start: str) -> str | None:
    def q(s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

    types = "{" + ", ".join(q(e) for e in extensions) + "}"
    script = (
        "activate\n"  # in front of RustGIS
        f"set f to choose file with prompt {q(title)} of type {types} default location (POSIX file {q(start)})\n"
        "POSIX path of f"
    )
    r = _run(["osascript", "-e", script])
    if r.returncode == 0:
        return r.stdout.strip() or None
    if "-128" in r.stderr:  # User canceled.
        return None
    raise NoDialogError(f"osascript: {r.stderr.strip()[:200]}")


def _zenity(title: str, extensions: list[str], start: str) -> str | None:
    exe = shutil.which("zenity")
    if not exe or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise NoDialogError("no zenity")
    pattern = " ".join(f"*.{e} *.{e.upper()}" for e in extensions)
    r = _run(
        [
            exe,
            "--file-selection",
            f"--title={title}",
            f"--filename={start.rstrip('/')}/",
            f"--file-filter=SWMM models | {pattern}",
            "--file-filter=All files | *",
        ]
    )
    if r.returncode == 0:
        return r.stdout.strip() or None
    if r.returncode == 1:
        return None
    raise NoDialogError(f"zenity: {r.stderr.strip()[:200]}")


def _kdialog(title: str, extensions: list[str], start: str) -> str | None:
    exe = shutil.which("kdialog")
    if not exe or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise NoDialogError("no kdialog")
    pattern = " ".join(f"*.{e}" for e in extensions)
    r = _run([exe, "--title", title, "--getopenfilename", start, f"SWMM models ({pattern})"])
    if r.returncode == 0:
        return r.stdout.strip() or None
    if r.returncode == 1:
        return None
    raise NoDialogError(f"kdialog: {r.stderr.strip()[:200]}")


def _tk(title: str, extensions: list[str], start: str) -> str | None:
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise NoDialogError("no display")
    try:
        import tkinter
        from tkinter import filedialog
    except ImportError as e:
        raise NoDialogError(f"no Tk: {e}") from e
    try:
        root = tkinter.Tk()
    except tkinter.TclError as e:
        raise NoDialogError(f"Tk: {e}") from e
    try:
        root.withdraw()
        # In front of RustGIS, which started this program.
        root.attributes("-topmost", True)
        root.update()
        picked = filedialog.askopenfilename(
            parent=root,
            title=title,
            initialdir=start,
            filetypes=[("SWMM models", " ".join(f"*.{e}" for e in extensions)), ("All files", "*.*")],
        )
    finally:
        root.destroy()
    return picked or None


if __name__ == "__main__":  # the dialog's own program: choose_file runs it
    a = json.loads(sys.argv[1])
    try:
        out = {"path": _pick(a["title"], a["extensions"], a["start"])}
    except NoDialogError as e:
        out = {"error": str(e)}
    print(json.dumps(out))
