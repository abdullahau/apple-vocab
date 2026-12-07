"""Read new words from the Apple Notes note called "Dictionary" and, once they
are safely in personal.db, remove them from the note.

Talks to Notes.app through JavaScript for Automation (osascript). The first
run makes macOS ask whether your terminal may control Notes; allow it.
"""

from __future__ import annotations

import html
import json
import subprocess
from datetime import datetime
from pathlib import Path

import lxml.html

from .store import DATA

NOTE_TITLE = "Dictionary"
BACKUP_DIR = DATA / "notes_backup"

_FIND = """
function run(argv) {
  const title = argv[0].trim().toLowerCase();
  const Notes = Application('Notes');
  // One Apple Event for all names/ids, instead of one per note.
  const names = Notes.notes.name(), ids = Notes.notes.id();
  const hits = [];
  names.forEach((nm, i) => {
    if (nm.trim().toLowerCase() === title) {
      const n = Notes.notes.byId(ids[i]);
      hits.push({id: ids[i], name: nm, body: n.body(), modified: n.modificationDate().toISOString()});
    }
  });
  return JSON.stringify(hits);
}
"""

_SET = """
function run(argv) {
  const Notes = Application('Notes');
  const n = Notes.notes.byId(argv[0]);
  n.body = argv[1];
  return 'ok';
}
"""


def _jxa(script: str, *args: str) -> str:
    r = subprocess.run(["osascript", "-l", "JavaScript", "-e", script, *args], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"Notes.app automation failed: {r.stderr.strip()}\n"
                           "Allow your terminal under System Settings → Privacy & Security → Automation → Notes.")
    return r.stdout.strip()


def find_note(title: str = NOTE_TITLE) -> dict:
    hits = json.loads(_jxa(_FIND, title) or "[]")
    if not hits:
        raise LookupError(f'No note titled "{title}" in Apple Notes.')
    if len(hits) > 1:
        raise LookupError(f'{len(hits)} notes are titled "{title}"; rename the extras so there is exactly one.')
    return hits[0]


def note_lines(body_html: str) -> tuple[str, list[str]]:
    """Return (title, word lines) from a note's HTML body."""
    root = lxml.html.fragment_fromstring(body_html, create_parent="div")
    for br in root.iter("br"):
        br.tail = "\n" + (br.tail or "")
    lines = [ln.strip() for ln in root.text_content().split("\n")]
    lines = [ln.strip("•-*  \t") for ln in lines]
    lines = [ln for ln in lines if ln]
    if not lines:
        return "", []
    return lines[0], lines[1:]


KEEP_BACKUPS = 3


def backup(note: dict) -> Path:
    """Save the note before clearing it; only the last few are kept."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    p = BACKUP_DIR / f"{datetime.now():%Y-%m-%d_%H%M%S}.html"
    p.write_text(note["body"], encoding="utf-8")
    for old in sorted(BACKUP_DIR.glob("*.html"))[:-KEEP_BACKUPS]:
        old.unlink()
    return p


def rewrite_note(note: dict, title: str, keep: list[str]) -> None:
    """Replace the note's body with its title plus the lines in `keep`."""
    current = find_note(title.strip() or NOTE_TITLE)
    if current["id"] != note["id"] or current["body"] != note["body"]:
        raise RuntimeError("The note changed while syncing (edited on another device?). Nothing was removed; run sync again.")
    body = f"<div><h1>{html.escape(title)}</h1></div>" + "".join(f"<div>{html.escape(k)}</div>" for k in keep)
    if not keep:
        body += "<div><br></div>"
    _jxa(_SET, note["id"], body)
