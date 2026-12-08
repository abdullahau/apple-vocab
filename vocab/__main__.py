"""vocab: your personal dictionary, backed by Apple's own dictionary & thesaurus.

    uv run vocab build              # (re)build data/apple.db from this Mac's dictionaries
    uv run vocab import-md FILE     # one-off: import a markdown/plain list of words
    uv run vocab sync-notes         # pull new words from the "Dictionary" note (dry run)
    uv run vocab sync-notes --clear # ...and remove imported words from the note
    uv run vocab add WORD [WORD…]   # add words directly
    uv run vocab show WORD          # print what a card for WORD will contain
    uv run vocab list [--unresolved]
    uv run vocab define TERM "definition" [--pos noun] [--example …] [--related WORD…]
    uv run vocab export [--reverse] # write export/Vocabulary.apkg for Anki
    uv run vocab preview            # write export/preview.html to eyeball the cards
    uv run vocab push               # send cards straight into Anki (AnkiConnect) + sync
    uv run vocab daily              # Notes → DB → Anki → AnkiWeb, what the schedule runs
    uv run vocab schedule install|uninstall|run|status [--at 07:00]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import store


def _ensure_apple_db():
    if not store.apple_is_current():
        print("Dictionary data missing or out of date (macOS update?) — rebuilding…")
        store.build_apple_db(force=True)


def _report(results, verbose=True):
    added = [r for r in results if r.status == "added"]
    dup = [r for r in results if r.status == "duplicate"]
    bad = [r for r in results if r.status == "unresolved"]
    print(f"{len(added)} new · {len(dup)} already in your dictionary · {len(bad)} not found in Apple's dictionary")
    if verbose:
        for r in added:
            extra = f" → {r.res.title} ({r.res.how})" if r.res.how != "exact" else ""
            print(f"  + {r.term}{extra}")
    for r in bad:
        print(f"  ? {r.term}")


def cmd_build(a):
    store.build_apple_db(force=a.force)
    with store.personal_connect() as p:
        fixed = store.re_resolve(p, store.Resolver(store.apple_connect()))
        if fixed:
            print(f"{fixed} previously-unresolved words now resolve.")


def _read_list(path: Path) -> list[str]:
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith(("- ", "* ", "+ ")):
            line = line[2:]
        line = line.strip()
        # Skip headings and outliner block properties ("id:: 6907b274-…").
        if line and not line.startswith("#") and not re.match(r"^[\w-]+::", line):
            items.append(line)
    return items


def cmd_import_md(a):
    _ensure_apple_db()
    items = _read_list(Path(a.file))
    with store.personal_connect() as p:
        _report(store.add_words(p, store.Resolver(store.apple_connect()), items, "markdown"), verbose=a.verbose)


def cmd_add(a):
    _ensure_apple_db()
    with store.personal_connect() as p:
        _report(store.add_words(p, store.Resolver(store.apple_connect()), [" ".join(a.words)] if a.phrase else a.words, "cli"))


def cmd_sync_notes(a):
    from . import notes

    _ensure_apple_db()
    note = notes.find_note(a.note)
    title, lines = notes.note_lines(note["body"])
    if not lines:
        print(f'"{title}" has no new words.')
        return
    print(f'Found {len(lines)} lines in "{title}".')
    resolver = store.Resolver(store.apple_connect())
    if not a.clear:
        # Dry run: show what would happen without writing anything.
        for ln in lines:
            term, note_txt = store.split_note(ln)
            r = resolver.resolve(term)
            print(f"  {'✓' if r.title else '?'} {term}" + (f" → {r.title} ({r.how})" if r.title and r.how != "exact" else ""))
        print("\nDry run. Re-run with --clear to save these and remove them from the note "
              "(words that can't be found stay in the note so you can fix them).")
        return
    _report(_save_and_clear_note(note, title, lines, resolver))


def _save_and_clear_note(note, title, lines, resolver):
    """Save note lines to personal.db, then remove the saved ones from the note.
    Lines that don't resolve stay in the note (even if seen before)."""
    from . import notes

    with store.personal_connect() as p:
        results = store.add_words(p, resolver, lines, "notes")
    with store.personal_connect() as p:
        # Compare folded (case, accents, hyphens ignored), like word resolution,
        # so "Didact" or "arriere garde" count as the defined "didact", "arrière-garde".
        defined = set()
        for r in p.execute("SELECT term, forms FROM words WHERE custom_def <> ''"):
            defined |= {store.fold(f) for f in [r["term"], *json.loads(r["forms"])]}
    unresolved = {r.term for r in results if not r.res.title and store.fold(r.term) not in defined}
    keep = [ln for ln in lines if store.split_note(ln)[0] in unresolved]
    if len(keep) == len(lines):
        print(f"Nothing to clear; {len(keep)} unresolved lines stay in the note.")
        return results
    bk = notes.backup(note)
    notes.rewrite_note(note, title, keep)
    print(f"Cleared {len(lines) - len(keep)} lines from the note (backup: {bk.relative_to(store.ROOT)}).")
    if keep:
        print(f"Left {len(keep)} unresolved lines in the note.")
    return results


def cmd_define(a):
    with store.personal_connect() as p:
        print(store.define_word(p, store.Resolver(store.apple_connect()), a.term, a.definition,
                                pos=a.pos, example=a.example, related=a.related))


def cmd_list(a):
    with store.personal_connect() as p:
        q = "SELECT * FROM words" + (" WHERE title = '' AND custom_def = ''" if a.unresolved else "") + " ORDER BY id"
        rows = p.execute(q).fetchall()
    for r in rows:
        target = r["title"] or "—"
        print(f"{r['id']:5}  {r['term']:<30} {target:<24} {r['how']:<11} {r['source']}")
    print(f"{len(rows)} words")


def cmd_show(a):
    import html
    import re

    from .cards import build_card, lookup_thesaurus, merged_entry

    _ensure_apple_db()
    acon = store.apple_connect()
    term = " ".join(a.word)
    res = store.Resolver(acon).resolve(term)
    if not res.title:
        print(f"'{term}' not found.")
        return
    d = merged_entry(acon, res.title)
    row = {"key": "", "sub_id": res.sub_id, "forms": f'["{term}"]', "note": "", "source": "cli"}
    c = build_card(row, d, lookup_thesaurus(acon, d, res.sub_id))

    def plain(h):
        # Apple's entry markup → readable lines.
        h = re.sub(r'<span[^>]*class="se1\b[^"]*"[^>]*>', "\n", h)
        h = re.sub(r'<span[^>]*class="(?:se2|msDict)\b[^"]*"[^>]*>', "\n  ", h)
        h = re.sub(r'<span[^>]*class="(?:subEntryBlock|etym)\b[^"]*"[^>]*>', "\n\n", h)
        h = re.sub(r'<span[^>]*class="subEntry\b[^"]*"[^>]*>', "\n  ", h)
        h = re.sub(r'<div class="v-ts">', "\n", h)
        h = re.sub(r'<span class="v-tex">(.*?)</span>', r"  “\1”\n  ", h)
        h = re.sub(r'<div class="v-tant">', "\n  ≠ ", h)
        h = re.sub(r'<span class="v-lbl">(.*?)</span>', r"[\1] ", h)
        h = html.unescape(re.sub(r"<[^>]+>", "", h))
        return "\n".join(re.sub(r"[ \t]+", " ", ln).rstrip() for ln in h.splitlines() if ln.strip())

    print(f"{c.word}  {c.ipa}   [{res.how} → {res.title}]")
    print(plain(c.meaning))
    if c.synonyms:
        print("\nSynonyms:" + plain(c.synonyms).replace("\n", "\n  ").join(["\n  ", ""]))
    print("Reverse-card hint:", html.unescape(c.hint))
    if c.origin:
        print("Origin: " + html.unescape(c.origin))


def cmd_export(a):
    from .cards import export_apkg

    _ensure_apple_db()
    export_apkg(Path(a.out) if a.out else None, reverse=a.reverse)


def cmd_preview(a):
    from .cards import preview_html

    _ensure_apple_db()
    p = preview_html(limit=a.limit)
    print(f"Wrote {p.relative_to(store.ROOT)}")


def cmd_push(a):
    from . import anki_connect

    _ensure_apple_db()
    launched = anki_connect.ensure_running()
    anki_connect.push(reverse=not a.no_reverse)
    if not a.no_sync:
        anki_connect.sync()
    if launched and a.quit:
        anki_connect.quit_anki()


def cmd_daily(a):
    from .daily import run_daily

    sys.exit(run_daily(reverse=not a.no_reverse))


def cmd_schedule(a):
    from . import daily

    if a.action == "install":
        h, m = (int(x) for x in a.at.split(":"))
        daily.install(h, m)
    elif a.action == "uninstall":
        daily.uninstall()
    elif a.action == "run":
        daily.kick()
    else:
        daily.status()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vocab", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(required=True)

    s = sub.add_parser("build", help="(re)build data/apple.db from this Mac's dictionaries")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_build)

    s = sub.add_parser("import-md", help="import a list of words (one per line, '- ' bullets ok)")
    s.add_argument("file")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_import_md)

    s = sub.add_parser("sync-notes", help='import words from the Apple Notes "Dictionary" note')
    s.add_argument("--clear", action="store_true", help="save words and remove them from the note")
    s.add_argument("--note", default="Dictionary")
    s.set_defaults(fn=cmd_sync_notes)

    s = sub.add_parser("add", help="add words")
    s.add_argument("words", nargs="+")
    s.add_argument("-p", "--phrase", action="store_true", help="treat all arguments as one phrase")
    s.set_defaults(fn=cmd_add)

    s = sub.add_parser("show", help="preview a word's card in the terminal")
    s.add_argument("word", nargs="+")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("define", help="define a word Apple's dictionary doesn't have")
    s.add_argument("term")
    s.add_argument("definition", help="one sense per line")
    s.add_argument("--pos", default="")
    s.add_argument("--example", default="")
    s.add_argument("--related", nargs="*", default=[], help="related Apple headwords to show on the card")
    s.set_defaults(fn=cmd_define)

    s = sub.add_parser("list", help="list your words")
    s.add_argument("--unresolved", action="store_true")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("export", help="write an Anki .apkg")
    s.add_argument("--reverse", action="store_true", help="also make Meaning → Word cards")
    s.add_argument("--out")
    s.set_defaults(fn=cmd_export)

    s = sub.add_parser("preview", help="write export/preview.html")
    s.add_argument("--limit", type=int)
    s.set_defaults(fn=cmd_preview)

    s = sub.add_parser("push", help="add/update cards in Anki via AnkiConnect, then sync")
    s.add_argument("--no-reverse", action="store_true", help="only Word → Meaning cards")
    s.add_argument("--no-sync", action="store_true")
    s.add_argument("--quit", action="store_true", help="quit Anki afterwards if we started it")
    s.set_defaults(fn=cmd_push)

    s = sub.add_parser("daily", help="the scheduled job: sync Notes, export, push to Anki")
    s.add_argument("--no-reverse", action="store_true")
    s.set_defaults(fn=cmd_daily)

    s = sub.add_parser("schedule", help="manage the daily launchd job")
    s.add_argument("action", choices=["install", "uninstall", "run", "status"])
    s.add_argument("--at", default="07:00", help="HH:MM, local time (default 07:00)")
    s.set_defaults(fn=cmd_schedule)

    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except (LookupError, RuntimeError, FileNotFoundError) as ex:
        sys.exit(f"error: {ex}")


if __name__ == "__main__":
    main()
