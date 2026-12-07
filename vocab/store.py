"""Two SQLite databases:

data/apple.db     The full New Oxford American Dictionary + Oxford American
                  Writer's Thesaurus, straight from the bundles on this Mac,
                  plus a `forms` index (headwords, variants, derivatives,
                  phrases). Rebuildable; regenerated automatically when a
                  macOS update ships a new dictionary version. Not in git.

data/personal.db  Your words. Small, worth committing. References the Apple
                  data by headword title, which is stable across versions.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import apple_dict
from .entry import entry_forms

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
APPLE_DB = DATA / "apple.db"
PERSONAL_DB = DATA / "personal.db"

SOURCES = {"noad": apple_dict.DICTIONARY_NAME, "thes": apple_dict.THESAURUS_NAME}
KIND_RANK = {"headword": 0, "variant": 1, "phrase": 2, "derivative": 3}
SCHEMA_VERSION = "2"  # bump when apple.db's layout changes → automatic rebuild


def fold(s: str) -> str:
    """Lookup key: lowercase, no diacritics, ligatures split, hyphens = spaces."""
    s = unicodedata.normalize("NFKD", s.replace("œ", "oe").replace("Œ", "oe").replace("æ", "ae"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().replace("’", "'").replace("‘", "'").replace("-", " ")
    return " ".join(s.split())


# ------------------------------------------------------------------ apple.db


def apple_versions() -> dict[str, str]:
    return {src: apple_dict.find_bundle(name).version for src, name in SOURCES.items()}


def apple_connect() -> sqlite3.Connection:
    con = sqlite3.connect(APPLE_DB)
    con.row_factory = sqlite3.Row
    # Memory-map the file: card building does hundreds of random XML reads.
    con.execute("PRAGMA mmap_size = 1073741824")
    con.execute("PRAGMA cache_size = -65536")
    return con


def apple_is_current() -> bool:
    if not APPLE_DB.exists():
        return False
    with apple_connect() as con:
        try:
            stored = dict(con.execute("SELECT key, value FROM meta").fetchall())
        except sqlite3.OperationalError:
            return False
    if stored.get("schema") != SCHEMA_VERSION:
        return False
    return all(stored.get(f"{s}_version") == v for s, v in apple_versions().items())


def build_apple_db(force: bool = False, log=print) -> None:
    if not force and apple_is_current():
        log(f"{APPLE_DB.name} is up to date.")
        return
    DATA.mkdir(exist_ok=True)
    tmp = APPLE_DB.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    con.executescript(
        """
        PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE entries (
            source   TEXT NOT NULL,          -- noad | thes
            apple_id TEXT NOT NULL,
            title    TEXT NOT NULL,          -- d:title (headword)
            xml      TEXT NOT NULL,          -- entry exactly as Apple ships it
            PRIMARY KEY (source, apple_id)
        );
        CREATE TABLE forms (
            form    TEXT NOT NULL,           -- as printed
            key     TEXT NOT NULL,           -- fold(form)
            title   TEXT NOT NULL,           -- NOAD headword it belongs to
            kind    TEXT NOT NULL,           -- headword | variant | phrase | derivative
            sub_id  TEXT NOT NULL DEFAULT '' -- sub-entry id for phrases/derivatives
        );
        CREATE TABLE thes_syns (
            key      TEXT NOT NULL,          -- fold(synonym)
            title    TEXT NOT NULL,          -- thesaurus headword that lists it
            apple_id TEXT NOT NULL
        );
        """
    )
    used = {}
    for src, name in SOURCES.items():
        candidates = apple_dict.bundles(name)
        if not candidates:
            apple_dict.find_bundle(name)  # raises the "could not find" error
        for bundle in candidates:
            try:
                n = _load_source(con, src, name, bundle, log)
                break
            except Exception as e:  # damaged file: undo its rows, try the next copy
                log(f"\n  WARNING: could not read {bundle.path} ({type(e).__name__}: {e})")
                con.execute("DELETE FROM entries WHERE source = ?", (src,))
                con.execute("DELETE FROM thes_syns" if src == "thes" else "DELETE FROM forms")
        else:
            con.close()
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"No readable copy of {name}; {APPLE_DB.name} was left as it was.")
        if apple_dict.is_backup(bundle):
            log(f"  NOTE: using the saved copy of {name} at {bundle.path}")
        used[src] = (bundle, n)
    con.execute("INSERT INTO meta VALUES ('built_at', ?)", (_now(),))
    con.execute("INSERT INTO meta VALUES ('schema', ?)", (SCHEMA_VERSION,))
    con.executescript(
        """
        CREATE INDEX entries_title ON entries(source, title);
        CREATE INDEX forms_key ON forms(key);
        CREATE INDEX forms_form ON forms(form);
        CREATE INDEX thes_syns_key ON thes_syns(key);
        """
    )
    con.commit()
    con.close()
    tmp.replace(APPLE_DB)
    log(f"Wrote {APPLE_DB.name} ({APPLE_DB.stat().st_size / 1e6:.0f} MB)")

    # Every entry read cleanly, so these copies are good: make them the backup.
    for bundle, n in used.values():
        try:
            if done := apple_dict.save_backup(bundle, n):
                log(f"  Backup of {bundle.name}: {done}")
        except Exception as e:
            log(f"  WARNING: backup of {bundle.name} not updated, the old one is kept ({e})")


def _load_source(con, src: str, name: str, bundle, log) -> int:
    """Read one dictionary into the new database; returns its entry count."""
    t0 = time.time()
    n = 0
    batch, forms, syns = [], [], set()
    for e in apple_dict.iter_entries(bundle.body):
        batch.append((src, e.apple_id, e.title, e.xml))
        if src == "noad":
            forms += [(f, fold(f), e.title, k, sid) for f, k, sid in entry_forms(e.xml)]
        else:
            # Reverse index: words that have no thesaurus entry of their
            # own still appear as synonyms of other headwords.
            syns.update((fold(w), e.title, e.apple_id) for w in _SYN_RE.findall(e.xml))
        n += 1
        if len(batch) >= 5000:
            con.executemany("INSERT INTO entries VALUES (?,?,?,?)", batch)
            con.executemany("INSERT INTO forms VALUES (?,?,?,?,?)", forms)
            batch, forms = [], []
            log(f"\r  {name}: {n:,} entries", end="", flush=True)
    if not n:
        raise ValueError("no entries")
    con.executemany("INSERT INTO entries VALUES (?,?,?,?)", batch)
    con.executemany("INSERT INTO forms VALUES (?,?,?,?,?)", forms)
    con.executemany("INSERT INTO thes_syns VALUES (?,?,?)", sorted(syns))
    log(f"\r  {name}: {n:,} entries ({time.time() - t0:.0f}s) — v{bundle.version}")
    con.executemany(
        "INSERT INTO meta VALUES (?,?)",
        [(f"{src}_version", bundle.version), (f"{src}_path", str(bundle.path)), (f"{src}_count", str(n))],
    )
    return n


# Synonym text inside <span class="syn ...">word<...>; text up to the first tag.
_SYN_RE = re.compile(r'class="syn(?: [^"]*)?">([^<]+)')
# NOAD biography entries: "Brooks, Cleanth", "Lincoln, Abraham".
_PERSON_RE = re.compile(r"^[A-Z][\w'’-]+, [A-Z]")
_SUFFIXES = [("ies", "y"), ("ied", "y"), ("ier", "y"), ("iest", "y"), ("s", ""), ("es", ""),
             ("ed", ""), ("ed", "e"), ("d", ""), ("ing", ""), ("ing", "e"), ("ly", ""),
             ("ily", "y"), ("ness", "")]

# --------------------------------------------------------------- resolution


@dataclass
class Resolution:
    title: str  # NOAD headword ('' if unresolved)
    sub_id: str  # phrase / derivative sub-entry, if the word is one
    how: str  # exact | variant | phrase | derivative | inflection | unresolved


_SPLIT_NOTE = re.compile(r"\s+(?:_-_|-|–|—|:)\s+")


def split_note(raw: str) -> tuple[str, str]:
    """'foregone conclusion _-_ something inevitable' → (term, note)."""
    raw = raw.strip().strip("*_").strip()
    parts = _SPLIT_NOTE.split(raw, maxsplit=1)
    term = parts[0].strip().strip(".,;")
    note = parts[1].strip() if len(parts) > 1 else ""
    return term, note


class Resolver:
    def __init__(self, con: sqlite3.Connection):
        self.con = con
        self._dcs = None

    def _forms(self, key: str):
        rows = self.con.execute("SELECT form, title, kind, sub_id FROM forms WHERE key = ?", (key,)).fetchall()
        return sorted(rows, key=lambda r: KIND_RANK.get(r["kind"], 9))

    def _best(self, term: str):
        rows = self._forms(fold(term))
        if not rows:
            return None
        # Prefer a row whose printed form matches case exactly ("Polish" vs "polish").
        exact = [r for r in rows if r["form"] == term]
        return (exact or rows)[0]

    def resolve(self, term: str) -> Resolution:
        cands = [term, term.lower()]
        # British -ise/-isation spellings (tribalised → tribalized).
        brit = re.sub(r"is(e|ed|es|ing|ation|ations|er|ers)$", r"iz\1", term.lower())
        if brit != term.lower():
            cands.append(brit)
        for c in cands:
            r = self._best(c)
            if r:
                how = "exact" if r["kind"] == "headword" else r["kind"]
                return Resolution(r["title"], "" if r["kind"] == "headword" else r["sub_id"], how)
        # Inflections (eluded → elude, screeds → screed, apercu → aperçu):
        # ask macOS Dictionary Services, then match its headword to ours.
        for c in dict.fromkeys(cands + [term.replace("-", " ")]):
            hw = self._dcs_headword(c)
            if hw:
                r = self._best(hw)
                # "brooks" → Dictionary Services may answer "Brooks, Cleanth".
                if r and not (c.islower() and _PERSON_RE.match(r["title"])):
                    sub = "" if r["kind"] in ("headword", "variant") else r["sub_id"]
                    return Resolution(r["title"], sub, "inflection")
        # Plain suffix stripping, accepted only if the stem is a headword.
        low = term.lower()
        for suf, rep in _SUFFIXES:
            if low.endswith(suf) and len(low) - len(suf) >= 3:
                stem = low[: -len(suf)] + rep
                if len(stem) > 2 and stem[-1] == stem[-2] and suf in ("ed", "ing"):
                    stems = [stem, stem[:-1]]  # "stopped" → "stop"
                else:
                    stems = [stem]
                for st in stems:
                    r = self._best(st)
                    if r and r["kind"] == "headword":
                        return Resolution(r["title"], "", "inflection")
        return Resolution("", "", "unresolved")

    def _dcs_headword(self, word: str) -> str:
        if self._dcs is None:
            try:
                from CoreServices import DCSCopyTextDefinition

                self._dcs = DCSCopyTextDefinition
            except ImportError:
                self._dcs = False
        if not self._dcs:
            return ""
        txt = self._dcs(None, word, (0, len(word))) or ""
        head = txt.split(" | ", 1)[0].split("\n", 1)[0]
        tokens = head.split()
        # "elude e·lude" / "founder 3 found·er" → longest prefix we know.
        for n in range(len(tokens), 0, -1):
            cand = " ".join(tokens[:n])
            if self._forms(fold(cand)):
                return cand
        return ""


# --------------------------------------------------------------- personal.db

PERSONAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS words (
    id        INTEGER PRIMARY KEY,
    key       TEXT NOT NULL UNIQUE,     -- what makes two items "the same word"
    term      TEXT NOT NULL,            -- first spelling you saved
    forms     TEXT NOT NULL DEFAULT '[]',  -- every spelling you've saved (JSON)
    title     TEXT NOT NULL DEFAULT '', -- NOAD headword
    sub_id    TEXT NOT NULL DEFAULT '', -- phrase/derivative sub-entry id
    how       TEXT NOT NULL,            -- how it was matched
    note      TEXT NOT NULL DEFAULT '', -- your own gloss
    source    TEXT NOT NULL,            -- markdown | notes | cli
    added_at  TEXT NOT NULL,
    suspended INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, source TEXT NOT NULL, raw TEXT NOT NULL
);
"""


# Words Apple's dictionary doesn't have get a definition of their own.
_CUSTOM_COLUMNS = {
    "custom_pos": "TEXT NOT NULL DEFAULT ''",
    "custom_def": "TEXT NOT NULL DEFAULT ''",     # one sense per line
    "custom_example": "TEXT NOT NULL DEFAULT ''",
    "related": "TEXT NOT NULL DEFAULT '[]'",      # JSON [[title, sub_id], …] in NOAD
}


def personal_connect() -> sqlite3.Connection:
    DATA.mkdir(exist_ok=True)
    con = sqlite3.connect(PERSONAL_DB)
    con.row_factory = sqlite3.Row
    con.executescript(PERSONAL_SCHEMA)
    have = {r["name"] for r in con.execute("PRAGMA table_info(words)")}
    for col, decl in _CUSTOM_COLUMNS.items():
        if col not in have:
            con.execute(f"ALTER TABLE words ADD COLUMN {col} {decl}")
    return con


def define_word(pcon, resolver: "Resolver", term: str, definition: str, pos: str = "",
                example: str = "", related: list[str] = ()) -> str:
    """Give a word Apple lacks a definition of its own. `related` are NOAD
    headwords or phrases whose full entries are shown on the card too."""
    row = pcon.execute("SELECT id FROM words WHERE term = ? OR key = ?", (term, f"?{fold(term)}")).fetchone()
    if row is None:
        add_words(pcon, resolver, [term], "cli")
        row = pcon.execute("SELECT id FROM words WHERE key = ?", (f"?{fold(term)}",)).fetchone()
        if row is None:
            return f"'{term}' is in Apple's dictionary; no custom definition needed."
    rel = []
    for r in related:
        res = resolver.resolve(r)
        if res.title:
            rel.append([res.title, res.sub_id])
    pcon.execute(
        "UPDATE words SET custom_pos=?, custom_def=?, custom_example=?, related=?, how='custom' WHERE id=?",
        (pos, definition.strip(), example.strip(), json.dumps(rel, ensure_ascii=False), row["id"]),
    )
    pcon.commit()
    return f"Defined '{term}'" + (f" (related: {', '.join(t for t, _ in rel)})" if rel else "")


@dataclass
class AddResult:
    term: str
    status: str  # added | duplicate | unresolved
    res: Resolution


def add_words(pcon, resolver: Resolver, raw_items: list[str], source: str) -> list[AddResult]:
    out = []
    for raw in raw_items:
        term, note = split_note(raw)
        if not term:
            continue
        pcon.execute("INSERT INTO imports (at, source, raw) VALUES (?,?,?)", (_now(), source, raw))
        res = resolver.resolve(term)
        key = f"{res.title}#{res.sub_id}" if res.title else f"?{fold(term)}"
        row = pcon.execute("SELECT id, forms, note FROM words WHERE key = ?", (key,)).fetchone()
        if row:
            forms = json.loads(row["forms"])
            if term not in forms:
                forms.append(term)
            new_note = row["note"] or note
            pcon.execute("UPDATE words SET forms = ?, note = ? WHERE id = ?", (json.dumps(forms, ensure_ascii=False), new_note, row["id"]))
            out.append(AddResult(term, "duplicate", res))
            continue
        pcon.execute(
            "INSERT INTO words (key, term, forms, title, sub_id, how, note, source, added_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (key, term, json.dumps([term], ensure_ascii=False), res.title, res.sub_id, res.how, note, source, _now()),
        )
        out.append(AddResult(term, "added" if res.title else "unresolved", res))
    pcon.commit()
    return out


def re_resolve(pcon, resolver: Resolver) -> int:
    """Retry unresolved words (e.g. after a dictionary update). Returns # fixed."""
    fixed = 0
    for row in pcon.execute("SELECT * FROM words WHERE title = ''").fetchall():
        res = resolver.resolve(row["term"])
        if not res.title:
            continue
        key = f"{res.title}#{res.sub_id}"
        if pcon.execute("SELECT 1 FROM words WHERE key = ?", (key,)).fetchone():
            pcon.execute("DELETE FROM words WHERE id = ?", (row["id"],))
        else:
            pcon.execute("UPDATE words SET key=?, title=?, sub_id=?, how=? WHERE id=?", (key, res.title, res.sub_id, res.how, row["id"]))
        fixed += 1
    pcon.commit()
    return fixed


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
