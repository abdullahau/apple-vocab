# apple-vocab

Personal word list → Anki flashcards, using the Oxford dictionary and
thesaurus that ship with macOS. Python 3.13, managed with `uv`; run everything
as `uv run vocab …` (see `vocab/__main__.py` for the full command list).

## Layout

- `vocab/apple_dict.py`: finds Apple's `.dictionary` bundles and reads `Body.data`;
  keeps the private backup in `data/dictionaries/`.
- `vocab/entry.py`: Oxford XML → data (senses, sub-entries, thesaurus) and → card HTML.
- `vocab/store.py`: `data/apple.db` (built cache) and `data/personal.db` (the user's
  words); word resolution.
- `vocab/cards.py`: Anki note type, card fields, `.apkg` export, HTML preview.
- `vocab/anki_connect.py`: push to running Anki via AnkiConnect, then AnkiWeb sync.
- `vocab/notes.py`: read and clear the Apple Notes "Dictionary" inbox (JXA via `osascript`).
- `vocab/daily.py`: the launchd job (`com.vocab.daily`, 07:00) and `vocab schedule …`.

## Never publish

`data/`, `export/` and any word list are git-ignored on purpose: the
dictionary content is Oxford's licensed material and the word list is personal.
Never commit them, never paste dictionary entries into tracked files, and check
`git status` before committing.

## Rules that are easy to break

- **Backup:** `data/dictionaries/` holds exactly one copy of each dictionary.
  A new version replaces the old one only after `apple.db` was built from it
  without errors and the copy matched byte for byte with the same entry count
  (`save_backup`). Never delete or overwrite the backup any other way.
- **Cache:** `apple.db` is disposable and rebuilt from the bundles (~15 s).
  Bump `SCHEMA_VERSION` in `store.py` whenever its tables or what goes into
  them change, so existing installs rebuild.
- **Anki history:** notes are matched by the `Key` field, and the deck/model ids
  in `cards.py` are fixed. Changing a word's key, the ids or the field order
  creates new notes and loses review history; re-key existing notes in Anki instead.
- **Apple Notes:** only clear the note through `_save_and_clear_note` in
  `__main__.py`: it backs the note up (`notes.backup`) before `notes.rewrite_note`,
  which aborts if the note changed meanwhile. Words that did not resolve (and
  have no custom definition) must stay in the note.
- **Card CSS:** cards include Apple's `DefaultStyle.css`; prefix our own classes
  with `v-` so they don't collide with Oxford's class names.
- **launchd:** don't add `ProcessType = Background` to the plist; macOS throttles
  the job until it barely runs.
- **Performance:** keep `ORDER BY apple_id` out of the hot queries (SQLite then
  scans the whole table); sort in Python.

## Testing

There is no test suite. Check changes by hand:

```bash
uv run python -m compileall -q vocab
uv run vocab show sanguine        # one card in the terminal
uv run vocab preview              # all cards → export/preview.html
uv run vocab sync-notes           # dry run, changes nothing
```

For anything that writes `apple.db` or the backup, test against copies in a
temporary folder: point `store.APPLE_DB`, `apple_dict.BACKUP_ROOT` and
`apple_dict.ASSET_ROOTS` there; never against the real `data/`. `vocab push`,
`vocab daily` and `sync-notes --clear` change the user's Anki collection and
Notes, so run them only when asked.
