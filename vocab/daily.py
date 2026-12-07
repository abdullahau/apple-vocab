"""The daily job: Notes → personal.db → Anki → AnkiWeb (→ iPhone).

Every step is independent: if Notes or Anki is unavailable the rest still
runs, the problem is logged, and you get a macOS notification.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path

from . import store

LABEL = "com.vocab.daily"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
LOG = Path.home() / "Library/Logs/vocab.log"


def notify(title: str, msg: str) -> None:
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
    subprocess.run(["osascript", "-e", f'display notification "{esc(msg)}" with title "{esc(title)}"'], check=False)


def run_daily(reverse: bool = True, quit_after: bool = True) -> int:
    from . import anki_connect, notes
    from .__main__ import _save_and_clear_note
    from .cards import export_apkg

    print(f"\n=== vocab daily · {datetime.now():%Y-%m-%d %H:%M} ===")
    problems: list[str] = []
    new_words: list[str] = []

    # 1. Dictionary data (rebuilds itself after a macOS update).
    try:
        if not store.apple_is_current():
            print("Dictionary changed — rebuilding apple.db")
            store.build_apple_db(force=True)
            with store.personal_connect() as p:
                fixed = store.re_resolve(p, store.Resolver(store.apple_connect()))
            if fixed:
                print(f"{fixed} previously-unresolved words now resolve")
    except Exception as ex:  # noqa: BLE001 — keep going with the old data
        problems.append(f"dictionary rebuild: {ex}")
        traceback.print_exc()

    # 2. Apple Notes inbox.
    try:
        note = notes.find_note()
        title, lines = notes.note_lines(note["body"])
        if lines:
            results = _save_and_clear_note(note, title, lines, store.Resolver(store.apple_connect()))
            new_words = [r.term for r in results if r.status == "added"]
            # Only flag words that are new today; ones already waiting in the
            # note were reported when they first arrived.
            stuck = [r.term for r in results if r.status == "unresolved"]
            if stuck:
                problems.append(f"not found, left in note: {', '.join(stuck)}")
        else:
            print("Notes: nothing new")
    except Exception as ex:  # noqa: BLE001
        problems.append(f"Notes: {ex}")
        traceback.print_exc()

    # 3. .apkg snapshot (manual fallback / backup).
    try:
        export_apkg(reverse=reverse)
    except Exception as ex:  # noqa: BLE001
        problems.append(f"export: {ex}")
        traceback.print_exc()

    # 4. Anki desktop → AnkiWeb.
    try:
        anki_was_open = anki_connect.anki_process_running()
        launched = anki_connect.ensure_running(quit_on_failure=not anki_was_open and quit_after)
        anki_connect.push(reverse=reverse, report_missing=False)  # export already listed them
        anki_connect.sync()
        if launched and quit_after:
            anki_connect.quit_anki()
    except Exception as ex:  # noqa: BLE001
        problems.append(f"Anki: {ex}")
        traceback.print_exc()

    if new_words:
        shown = ", ".join(new_words[:6]) + ("…" if len(new_words) > 6 else "")
        notify("Vocabulary", f"{len(new_words)} new: {shown}")
    if problems:
        print("PROBLEMS:\n  " + "\n  ".join(problems))
        notify("Vocabulary — needs attention", problems[0][:180])
    print("done")
    return 1 if problems else 0


# ---------------------------------------------------------------- launchd


def install(hour: int, minute: int) -> None:
    uv = shutil.which("uv") or "/opt/homebrew/bin/uv"
    plist = {
        "Label": LABEL,
        "ProgramArguments": [uv, "run", "--project", str(store.ROOT), "--quiet", "vocab", "daily"],
        "WorkingDirectory": str(store.ROOT),
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
        "EnvironmentVariables": {"PATH": f"{Path(uv).parent}:/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONUNBUFFERED": "1"},
    }
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    PLIST.write_bytes(plistlib.dumps(plist))
    subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST)], check=True)
    print(f"Installed {PLIST} — runs daily at {hour:02d}:{minute:02d} (or at next wake if asleep).")
    print(f"Log: {LOG}")


def uninstall() -> None:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    PLIST.unlink(missing_ok=True)
    print("Daily job removed.")


def kick() -> None:
    subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{LABEL}"], check=True)
    print(f"Started. Follow along: tail -f {LOG}")


def status() -> None:
    if not PLIST.exists():
        print("Daily job not installed. `uv run vocab schedule install`")
        return
    p = plistlib.loads(PLIST.read_bytes())
    t = p["StartCalendarInterval"]
    print(f"Installed: daily at {t['Hour']:02d}:{t['Minute']:02d} ({PLIST})")
    r = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], capture_output=True, text=True)
    seen = set()
    for ln in r.stdout.splitlines():
        k = ln.split("=")[0].strip()
        # launchctl repeats "state" for sub-objects; the first is the job's.
        if k in ("state", "runs", "last exit code") and k not in seen:
            seen.add(k)
            print(" ", ln.strip())
    if LOG.exists():
        print(f"Last log lines ({LOG}):")
        print("".join(LOG.read_text().splitlines(keepends=True)[-12:]), end="")


if __name__ == "__main__":
    sys.exit(run_daily())
