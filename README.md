# apple-vocab

Turn your personal word list into Anki flashcards using the Oxford dictionary
and thesaurus built into macOS: the **New Oxford American Dictionary** and the
**Oxford American Writer's Thesaurus** that ship with every Mac. Review daily on
your iPhone with spaced repetition.

```
Apple Notes "Dictionary" ─┐
word list (.md / .txt)   ─┼─▶ data/personal.db ─┐
vocab add …              ─┘                     ├─▶ export/Vocabulary.apkg ─▶ Anki (iPhone)
macOS dictionaries ──▶ data/apple.db ───────────┘
```

## Capture → review, hands-free

1. **Capture**: an Apple Shortcut called "Dictionary" (receives Text → *Append
   to Note* "Dictionary"). On iPhone, select text → Share → Dictionary. On the
   Mac, copy a word and press a hotkey that runs
   `pbpaste | shortcuts run "Dictionary"` (e.g. a Raycast script command), or
   right-click → Services → Dictionary.
2. **Every day at 07:00** (or at next wake) launchd runs `vocab daily`:
   Notes inbox → `personal.db` (inbox cleared, backup in `data/notes_backup/`;
   unknown words stay in the note) → `export/Vocabulary.apkg` → Anki desktop via
   AnkiConnect (started in the background, quit afterwards) → AnkiWeb sync.
3. **Review** on the iPhone in AnkiMobile (or ankiweb.net). You get a macOS
   notification listing new words, or if something needs attention.

One-time setup: in Anki, *Tools → Add-ons → Get Add-ons…* code **2055492159**
(AnkiConnect), restart Anki, and log in to AnkiWeb once via *Sync*.

```bash
uv run vocab schedule status            # when it runs, last result, log tail
uv run vocab schedule run               # run it now
uv run vocab schedule install --at 21:30
uv run vocab schedule uninstall
```
Log: `~/Library/Logs/vocab.log`.

## Manual use

```bash
uv run vocab sync-notes          # dry run: what's in the note, what resolves
uv run vocab sync-notes --clear  # save them, remove them from the note (backup kept)
uv run vocab push                # add/update cards in Anki directly + sync
uv run vocab export --reverse    # or: export/Vocabulary.apkg to import by hand
```

Notes have stable IDs, so pushing or re-importing updates existing cards and
**keeps your review history**; only new words appear as new cards.

### Adding words by hand

Type words straight in. Each argument is one word; `-p` joins all of them
into a single phrase. Add a note after ` - ` and it shows on the card under
"You saved".

```bash
uv run vocab add sanguine laconic obdurate
uv run vocab add -p "modus vivendi"
uv run vocab add "verisimilitude - from the Le Carré novel"
```

### Importing a word list

Any text or Markdown file with one word or phrase per line. Bullets (`- `,
`* `, `+ `), indentation, `#` headings and `key:: value` property lines are
ignored, so an outline exported from a notes app works as is. Words already in
your list are merged, not duplicated, so re-importing the same file is safe.

```bash
uv run vocab import-md ~/Documents/words.md      # -v also lists each new word and what it matched
```

Both commands only save to `data/personal.db` and print what matched Apple's
dictionary and what didn't. The cards reach Anki on the next daily run, or right
away with `uv run vocab push`. Words Apple doesn't know show up in
`uv run vocab list --unresolved`; give them your own definition with
`uv run vocab define TERM "definition" [--pos noun] [--example "…"]`.

Other commands: `vocab show WORD` (a card in the terminal), `vocab list`,
`vocab preview` (renders every card to `export/preview.html`).

## How words are matched

1. Exact headword, then variant spellings (gaol → jail), phrases (in clover → *clover*)
   and derivatives (aphoristic → *aphorism*) indexed from every entry.
2. Inflections via macOS Dictionary Services (screeds → screed, anaesthetising → anesthetize).
3. British -ise spellings. Anything else is kept as *unresolved* (and left in the
   Notes note) so you can fix the spelling.

Write `word - your own gloss` to attach a note; it shows on the card.
Different spellings of one word (eschew / eschews) merge into one card.

## Cards

*Word → Meaning*. The back is the **full dictionary entry exactly as
Dictionary.app shows it**: Apple's own markup, styled with the bundle's own
stylesheet. Every sense and sub-sense, grammar (*[with object]*, *[in singular]*),
inflections, register labels, usage notes, phrases, phrasal verbs, derivatives
and origin. Phrases (*in clover*) show their own sub-entry; derivatives
(*aphoristic*) show the root entry they live in.

Below it come synonyms and antonyms laid out the way the thesaurus prints them:
each sense with its example, register-labelled groups, and antonyms. Words with
no thesaurus entry of their own (*jeremiad*) show the entries that list them
(*under "lament"*). **Also in your list** links to other words you're learning
that are synonyms or antonyms.

With `--reverse` (the default for `push`/`daily`), also *Meaning → Word*: the
definition with the word masked, and a hint such as `m____ v______ (5, 7)`.

## The dictionary data

`data/apple.db` holds every entry exactly as Apple ships it (`entries.xml`), a
`forms` lookup index, and a reverse synonym index. `vocab` checks the dictionary
versions on every run and rebuilds (~15 s) after a macOS update.

`apple.db` is a disposable cache: delete it and the next run rebuilds it.

**Private backup.** `data/dictionaries/<version>/` (45 MB) keeps one copy of
each dictionary: the newest version that read cleanly. After a rebuild, the
new version is copied there and checked (identical bytes, same entry count)
before the older backup is deleted; if the check fails, the old backup stays.
If a future macOS hides, removes or damages the bundles, `vocab` reads the
backup instead. These files are Oxford's licensed content: they are
git-ignored, so keep it that way.

`vocab/apple_dict.py` documents the `Body.data` format: length-prefixed zlib
blocks of length-prefixed XML entries, read exactly with no byte-scanning.

## Credits

Inspired by Fabian Mentzer's post
[*Parsing Apple's dictionary*](https://fmentzer.github.io/posts/2020/dictionary/)
and his repo [fab-jul/parse_dictionaries](https://github.com/fab-jul/parse_dictionaries),
which first showed how to pull entries out of `Body.data`.
