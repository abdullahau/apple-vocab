"""Build flashcards from personal.db + apple.db and write an Anki package.

Notes keep a stable GUID (derived from the word's key), so re-importing an
updated .apkg into Anki updates cards in place and keeps your review history.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from pathlib import Path

import genanki

from . import apple_dict
from .entry import DictEntry, Sense, ThesSense, apple_html, parse_dict_entry, parse_thes_entry
from .store import ROOT, apple_connect, fold, personal_connect

EXPORT_DIR = ROOT / "export"
DECK_NAME = "Vocabulary"
# Fixed random IDs: never change them, or Anki will treat this as a new deck/model.
DECK_ID = 1733580391
MODEL_ID = 1733580392

MAX_SENSES = 6
MAX_SYN_SENSES = 6

CSS = """
.nightMode, .night_mode { color-scheme: dark; }
.v-apple { font-size: 17px; margin-top: 8px; }
.v-custom { border-left: 3px solid #af52de; padding-left: 10px; margin: 8px 0 14px; }
.v-apple .entry { margin: 0; padding: 0; }
.card { font-family: -apple-system, "SF Pro Text", Helvetica, sans-serif; font-size: 18px;
        line-height: 1.45; color: #1c1c1e; background: #fff; text-align: left; padding: 4px 2px; }
.nightMode .card, .night_mode .card, .card.nightMode { color: #f2f2f7; background: #1c1c1e; }
.v-word { font-family: "New York", Georgia, serif; font-size: 34px; font-weight: 600; text-align: center; margin-top: 18px; }
.v-pron { text-align: center; color: #8e8e93; font-size: 16px; margin-top: 2px; }
.v-hint { text-align: center; color: #8e8e93; font-size: 14px; margin-top: 6px; }
.v-prompt { font-size: 13px; letter-spacing: .06em; text-transform: uppercase; color: #8e8e93; text-align: center; margin: 14px 0 6px; }
hr#answer { border: none; border-top: 1px solid #d1d1d6; margin: 16px 0; }
.nightMode hr#answer { border-color: #3a3a3c; }
.v-pos { font-style: italic; color: #af52de; margin: 12px 0 4px; font-size: 15px; }
.v-via { color: #8e8e93; font-size: 14px; margin: 6px 0; }
ol.v-senses { margin: 0; padding-left: 22px; }
ol.v-senses li { margin: 4px 0; }
li.v-sub { list-style: none; margin-left: -4px; }
li.v-sub::before { content: "• "; color: #8e8e93; }
.v-lbl { font-size: 12px; color: #8e8e93; font-variant: small-caps; margin-right: 4px; }
.v-ex { display: block; color: #636366; font-style: italic; font-size: 16px; }
.nightMode .v-ex { color: #aeaeb2; }
.v-sec { font-size: 12px; letter-spacing: .08em; text-transform: uppercase; color: #8e8e93; margin: 16px 0 4px; }
.v-ts { margin: 6px 0 10px; }
.v-tex { display: block; color: #636366; font-style: italic; font-size: 15px; }
.nightMode .v-tex { color: #aeaeb2; }
.v-syn { font-size: 16px; margin: 2px 0; }
.v-tant { font-size: 15px; color: #ff453a; margin-top: 2px; }
.v-syn b { font-weight: 600; }
.v-ant { font-size: 16px; color: #ff453a; }
.v-mine { display: inline-block; background: #e5f0ff; color: #0a60d0; border-radius: 6px; padding: 1px 7px; margin: 2px 3px 2px 0; font-size: 15px; }
.nightMode .v-mine { background: #0a3266; color: #9cc8ff; }
.v-origin, .v-saved { font-size: 14px; color: #636366; }
.nightMode .v-origin, .nightMode .v-saved { color: #aeaeb2; }
.v-clue ol.v-senses { padding-left: 20px; }
"""

def full_css() -> str:
    """Our card CSS plus Apple's own dictionary stylesheet (read from the
    bundle on this Mac, or the local backup copy), so entries look exactly
    as they do in Dictionary.app."""
    try:
        apple = apple_dict.find_bundle(apple_dict.DICTIONARY_NAME).css.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        apple = ""
    apple = apple.replace("@charset \"UTF-8\";", "")
    return apple + "\n/* ---- apple-vocab ---- */\n" + CSS


FRONT = """<div class="v-word">{{Word}}</div>
<div class="v-pron">{{Pronunciation}}</div>"""

BACK = """{{tts en_US:Word}}
{{Meaning}}
{{#Synonyms}}<div class="v-sec">Synonyms</div>{{Synonyms}}{{/Synonyms}}
{{#InYourList}}<div class="v-sec">Also in your list</div>{{InYourList}}{{/InYourList}}
{{#YouSaved}}<div class="v-sec">You saved</div><div class="v-saved">{{YouSaved}}</div>{{/YouSaved}}"""

REV_FRONT = """{{#Reverse}}<div class="v-prompt">Which word?</div>
<div class="v-clue">{{Clue}}</div>
<div class="v-hint">{{Hint}}</div>{{/Reverse}}"""

REV_BACK = """{{FrontSide}}
<hr id="answer">
<div class="v-word">{{Word}}</div>
<div class="v-pron">{{Pronunciation}}</div>
{{tts en_US:Word}}
{{#Synonyms}}<div class="v-sec">Synonyms</div>{{Synonyms}}{{/Synonyms}}"""

FIELDS = ["Key", "Word", "Pronunciation", "Meaning", "Clue", "Hint", "Synonyms", "Antonyms",
          "InYourList", "Origin", "YouSaved", "Reverse"]

MODEL = genanki.Model(
    MODEL_ID,
    "Apple Vocabulary",
    fields=[{"name": f} for f in FIELDS],
    templates=[
        {"name": "Word → Meaning", "qfmt": FRONT, "afmt": BACK},
        {"name": "Meaning → Word", "qfmt": REV_FRONT, "afmt": REV_BACK},
    ],
    css=CSS,  # replaced with full_css() at export time
    sort_field_index=1,
)


class VocabNote(genanki.Note):
    @property
    def guid(self):
        return genanki.guid_for(self.fields[0])  # Key


@dataclass
class Card:
    key: str
    word: str
    ipa: str
    meaning: str
    clue: str
    hint: str
    synonyms: str
    antonyms: str
    in_your_list: str
    origin: str
    you_saved: str
    tags: list[str]
    lemma_keys: set[str]  # fold()ed words this card "owns", for cross-linking
    syn_words: list[str]  # raw synonyms+antonyms, for cross-linking


e = html.escape


def _senses_html(senses: list[Sense], with_examples=True, limit=MAX_SENSES) -> str:
    items, main = [], 0
    for s in senses:
        if not s.sub:
            main += 1
            if main > limit:
                break
        elif not with_examples:
            continue
        lbl = "".join(f'<span class="v-lbl">{e(l)}</span>' for l in s.labels)
        ex = f'<span class="v-ex">{e(s.examples[0])}</span>' if with_examples and s.examples else ""
        cls = ' class="v-sub"' if s.sub else ""
        items.append(f"<li{cls}>{lbl}{e(s.definition)}{ex}</li>")
    return f'<ol class="v-senses">{"".join(items)}</ol>' if items else ""


def _mask(text: str, words: set[str]) -> str:
    for w in sorted(words, key=len, reverse=True):
        stem = re.escape(w[: max(4, len(w) - 3)])
        text = re.sub(rf"\b{stem}\w*", "～", text, flags=re.IGNORECASE)
    return text


def _hint(word: str) -> str:
    """'modus vivendi' → 'm____ v______ (5, 7)'; 'perfidious' → 'p_________ (10)'."""
    parts = [w for w in re.split(r"[\s]+", word) if w]
    if not parts:
        return ""
    pattern = " ".join(re.sub(r"(?<=.)[^\W_]", "_", w) for w in parts)
    counts = ", ".join(str(sum(ch.isalpha() for ch in w)) for w in parts)
    return f"{e(pattern)} ({counts})"


def _syn_line(groups, own: set[str], core: str = "", lead: str = "") -> tuple[str, list[str]]:
    """One thesaurus sense: '<b>core</b>, a, b; [informal] c, d' — groups and
    register labels exactly as Oxford prints them."""
    chunks, words_out = [], []
    for g in groups:
        ws = [w for w in g.words if fold(w) not in own]
        if not ws:
            continue
        words_out += ws
        lbl = "".join(f'<span class="v-lbl">{e(l)}</span>' for l in g.labels)
        chunks.append(lbl + ", ".join(f"<b>{e(w)}</b>" if w == core else e(w) for w in ws))
    if lead:
        chunks.insert(0, f"<b>{e(lead)}</b>")
    return "; ".join(chunks), words_out


def _thesaurus_html(thes: list[tuple[ThesSense, str]], own: set[str]) -> tuple[str, list[str]]:
    rows, all_words = [], []
    multi_pos = len({t.pos for t, _ in thes}) > 1
    for t, under in thes[:MAX_SYN_SENSES]:
        if under:  # word has no entry of its own; Oxford lists it under `under`
            line, ws = _syn_line(t.groups, own | {fold(under)}, lead=under)
            all_words += [under] + ws
            head = f'<div class="v-via">listed under <b>{e(under)}</b>{" (" + e(t.pos) + ")" if t.pos else ""}</div>'
        else:
            core = t.core if t.core and fold(t.core) not in own else ""
            line, ws = _syn_line(t.groups, own, core=core)
            all_words += ws
            pos = f'<span class="v-lbl">{e(t.pos)}</span>' if multi_pos and t.pos else ""
            ex = f'<span class="v-tex">{e(t.example)}</span>' if t.example else ""
            head = pos + ex
        all_words += t.antonyms
        if not line:
            continue
        ant = f'<div class="v-tant"><span class="v-lbl">antonyms</span>{e(", ".join(t.antonyms))}</div>' if t.antonyms else ""
        rows.append(f'<div class="v-ts">{head}<div class="v-syn">{line}</div>{ant}</div>')
    return "".join(rows), all_words


def build_card(word_row, d: DictEntry, thes: list[tuple[ThesSense, str]]) -> Card:
    sub = next((s for s in d.subentries if s.sub_id == word_row["sub_id"]), None) if word_row["sub_id"] else None

    blocks: list[tuple[str, list[Sense]]] = []
    via = ""
    if sub and sub.senses:  # phrase or derivative with its own definition
        word, ipa = sub.headword, ""
        blocks.append((sub.pos, sub.senses))
        via = f'<div class="v-via"><b>{e(sub.headword)}</b> — {"phrase under" if sub.kind != "derivative" else "from"} <b>{e(d.headword)}</b></div>'
    elif sub:  # derivative without its own definition → show the root's
        word, ipa = sub.headword, ""
        via = f'<div class="v-via"><b>{e(sub.headword)}</b>{" · " + e(sub.pos) if sub.pos else ""} — derived from <b>{e(d.headword)}</b></div>'
        blocks = [(b.pos, b.senses) for b in d.pos_blocks]
    else:
        word, ipa = d.headword, d.ipa
        blocks = [(b.pos, b.senses) for b in d.pos_blocks]

    # The full entry exactly as Dictionary.app renders it. Phrases show just
    # their own sub-entry; derivatives show the whole root entry.
    only = word_row["sub_id"] if sub and sub.kind != "derivative" else ""
    meaning = via + f'<div class="v-apple">{apple_html(d.xmls, only)}</div>'
    own = {fold(word), fold(d.title)} | {fold(f) for f in json.loads(word_row["forms"])}
    clue_blocks = "".join(
        (f'<div class="v-pos">{e(pos)}</div>' if pos else "") + _senses_html(senses, with_examples=False, limit=3)
        for pos, senses in blocks
    )
    clue = _mask(clue_blocks, {word, d.title})
    hint = _hint(word)

    synonyms, syn_words = _thesaurus_html(thes, own)

    forms = json.loads(word_row["forms"])
    saved = ", ".join(forms) if [f for f in forms if fold(f) != fold(word)] else ""
    if word_row["note"]:
        saved = (saved + " — " if saved else "") + word_row["note"]

    pos_tags = sorted({re.sub(r"\W+", "_", p.strip()) for p, _ in blocks if p.strip()})
    return Card(
        key=word_row["key"],
        word=word,
        ipa=ipa,
        meaning=meaning,
        clue=clue,
        hint=hint,
        synonyms=synonyms,
        antonyms="",  # shown per sense inside Synonyms, as the thesaurus does
        in_your_list="",
        origin="",  # part of Apple's entry HTML
        you_saved=e(saved),
        tags=pos_tags + [word_row["source"]],
        lemma_keys=own,
        syn_words=syn_words,
    )


def build_custom_card(acon, row) -> Card:
    """A word Apple's dictionary lacks: our own definition, then the full
    Apple entries of related headwords (and their synonyms)."""
    word = row["term"]
    senses = [Sense(d.strip()) for d in row["custom_def"].splitlines() if d.strip()]
    if senses and row["custom_example"]:
        senses[0].examples = [row["custom_example"]]
    own_def = (f'<div class="v-pos">{e(row["custom_pos"])}</div>' if row["custom_pos"] else "") + _senses_html(senses)
    related = json.loads(row["related"] or "[]")
    blocks = []
    thes: list[tuple[ThesSense, str]] = []
    for title, sub_id in related:
        d = merged_entry(acon, title)
        if d is None:
            continue
        only = sub_id if sub_id and not any(s.sub_id == sub_id and s.kind == "derivative" for s in d.subentries) else ""
        blocks.append(f'<div class="v-sec">Related, from Apple\'s dictionary</div><div class="v-apple">{apple_html(d.xmls, only)}</div>')
        if not thes:
            thes = lookup_thesaurus(acon, d, sub_id)
    meaning = (f'<div class="v-custom"><div class="v-via"><b>{e(word)}</b> — not in Apple\'s dictionary; '
               f'definition added by apple-vocab</div>{own_def}</div>' + "".join(blocks))
    own = {fold(word)} | {fold(f) for f in json.loads(row["forms"])}
    synonyms, syn_words = _thesaurus_html(thes, own)
    if synonyms and related:
        synonyms = f'<div class="v-via">synonyms of the related word <b>{e(related[0][0])}</b></div>' + synonyms
    note = row["note"]
    return Card(
        key=row["key"], word=word, ipa="", meaning=meaning,
        clue=_mask((f'<div class="v-pos">{e(row["custom_pos"])}</div>' if row["custom_pos"] else "")
                   + _senses_html(senses, with_examples=False), {word} | set(word.split())),
        hint=_hint(word),
        synonyms=synonyms, antonyms="", in_your_list="", origin="",
        you_saved=e(note) if note else "",
        tags=["custom", row["source"]], lemma_keys=own, syn_words=syn_words,
    )


def lookup_thesaurus(acon, d: DictEntry, sub_id: str) -> list[tuple[ThesSense, str]]:
    """Thesaurus senses for the card's word, as (sense, under) pairs.

    1. The word's own entry (a phrase never borrows its parent's: "in clover"
       ≠ "clover"; a derivative may fall back to its root's).
    2. Otherwise, the senses of other headwords that list the word as a
       synonym (jeremiad → under "tirade"), with `under` = that headword.
    """
    sub = next((s for s in d.subentries if s.sub_id == sub_id), None) if sub_id else None
    word = sub.headword if sub else d.title
    titles = [d.title] if not sub else [sub.headword] + ([d.title] if sub.kind == "derivative" else [])
    for t in titles:
        thes = [(s, "") for (x,) in acon.execute("SELECT xml FROM entries WHERE source='thes' AND title=?", (t,))
                for s in parse_thes_entry(x)]
        if thes:
            return thes
    key = fold(word)
    out = []
    rows = acon.execute(
        "SELECT DISTINCT e.title, e.xml FROM thes_syns s JOIN entries e ON e.source='thes' AND e.apple_id=s.apple_id "
        "WHERE s.key = ? LIMIT 6", (key,)).fetchall()
    for r in rows:
        for sense in parse_thes_entry(r["xml"]):
            if any(fold(w) == key for g in sense.groups for w in g.words):
                out.append((sense, r["title"]))
    return out[:MAX_SYN_SENSES]


def merged_entry(acon, title: str) -> DictEntry | None:
    """All NOAD homographs with this title (founder¹, founder²…) as one entry."""
    # Sort in Python: ORDER BY apple_id makes SQLite walk the primary key
    # (a full scan) instead of using the title index.
    rows = acon.execute("SELECT apple_id, xml FROM entries WHERE source='noad' AND title=?", (title,)).fetchall()
    xmls = [r["xml"] for r in sorted(rows, key=lambda r: r["apple_id"])]
    if not xmls:
        return None
    d = parse_dict_entry(xmls[0])
    for x in xmls[1:]:
        o = parse_dict_entry(x)
        d.pos_blocks += o.pos_blocks
        d.subentries += o.subentries
        d.variants += o.variants
        d.xmls += o.xmls
    return d


def build_cards(log=print) -> tuple[list[Card], list[str]]:
    acon, pcon = apple_connect(), personal_connect()
    cards, missing = [], []
    for row in pcon.execute("SELECT * FROM words WHERE suspended = 0 ORDER BY id"):
        if not row["title"]:
            if row["custom_def"]:
                cards.append(build_custom_card(acon, row))
            else:
                missing.append(row["term"])
            continue
        d = merged_entry(acon, row["title"])
        if d is None:
            missing.append(row["term"])
            continue
        thes = lookup_thesaurus(acon, d, row["sub_id"])
        cards.append(build_card(row, d, thes))


    # Cross-link: synonyms/antonyms that are also words you're learning.
    owner = {}
    for c in cards:
        for k in c.lemma_keys:
            owner.setdefault(k, c)
    links: dict[str, dict[str, None]] = {c.key: {} for c in cards}
    for c in cards:
        for w in c.syn_words:
            o = owner.get(fold(w))
            if o and o is not c:
                links[c.key][o.word] = None
                links[o.key][c.word] = None
    for c in cards:
        c.in_your_list = "".join(f'<span class="v-mine">{e(w)}</span>' for w in links[c.key])
    return cards, missing


def card_fields(c: Card, reverse: bool) -> list[str]:
    """Field values in FIELDS order (shared by the .apkg export and AnkiConnect)."""
    return [c.key, e(c.word), e(c.ipa), c.meaning, c.clue, c.hint, c.synonyms, c.antonyms,
            c.in_your_list, c.origin, c.you_saved, "y" if reverse else ""]


def export_apkg(path: Path | None = None, reverse: bool = False, log=print) -> Path:
    cards, missing = build_cards(log)
    MODEL.css = full_css()
    deck = genanki.Deck(DECK_ID, DECK_NAME)
    for c in cards:
        deck.add_note(VocabNote(model=MODEL, fields=card_fields(c, reverse), tags=c.tags))
    EXPORT_DIR.mkdir(exist_ok=True)
    path = path or EXPORT_DIR / "Vocabulary.apkg"
    genanki.Package(deck).write_to_file(path)
    log(f"Wrote {path.relative_to(ROOT)}: {len(cards)} notes" + (" (×2 cards with reverse)" if reverse else ""))
    if missing:
        log(f"Skipped {len(missing)} words with no dictionary entry (`vocab list --unresolved`): {'; '.join(missing)}")
    return path


def preview_html(path: Path | None = None, limit: int | None = None) -> Path:
    """Render cards to a single HTML page for checking layout in a browser."""
    cards, _ = build_cards(lambda *a, **k: None)
    body = []
    for c in cards[:limit]:
        body.append(
            f'<section class="card"><div class="v-word">{e(c.word)}</div><div class="v-pron">{e(c.ipa)}</div>'
            f'<hr id="answer">{c.meaning}'
            + (f'<div class="v-sec">Synonyms</div>{c.synonyms}' if c.synonyms else "")
            + (f'<div class="v-sec">Antonyms</div><div class="v-ant">{c.antonyms}</div>' if c.antonyms else "")
            + (f'<div class="v-sec">Also in your list</div>{c.in_your_list}' if c.in_your_list else "")
            + (f'<div class="v-sec">Origin</div><div class="v-origin">{c.origin}</div>' if c.origin else "")
            + (f'<div class="v-sec">You saved</div><div class="v-saved">{c.you_saved}</div>' if c.you_saved else "")
            + f'<div class="v-sec">Reverse card clue</div><div class="v-clue">{c.clue}</div><div class="v-hint">{c.hint}</div></section>'
        )
    page = (
        '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f"<title>Vocabulary preview</title><style>{full_css()} body{{max-width:430px;margin:auto;background:#f2f2f7}}"
        "section.card{border-radius:14px;margin:16px 8px;padding:12px 16px;box-shadow:0 1px 3px #0002}</style>"
        + "".join(body)
    )
    EXPORT_DIR.mkdir(exist_ok=True)
    path = path or EXPORT_DIR / "preview.html"
    path.write_text(page, encoding="utf-8")
    return path
