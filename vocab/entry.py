"""Turn Apple dictionary/thesaurus entry XML into plain data.

Class names come from Oxford's markup inside Apple's bundles:
  hw headword · ph.t_IPA pronunciation · se1 part-of-speech block · pos
  msDict sense (t_subsense = sub-sense) · df definition · ex example
  lg/reg/ge register & region labels · subEntryBlock t_phrases / t_phrasalVerbs /
  t_derivatives · subEntry · l sub-entry headword · v variant spelling · etym origin
  Thesaurus: msThes sense · synGroup · syn · antList · ant
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lxml import etree

D_NS = "http://www.apple.com/DTDs/DictionaryService-1.0.rng"


def parse_xml(xml: str) -> etree._Element:
    return etree.fromstring(xml.encode("utf-8"))


def has_class(el, name: str) -> bool:
    return name in (el.get("class") or "").split()


def find_all(el, cls: str):
    return el.xpath(f".//*[contains(concat(' ', normalize-space(@class), ' '), ' {cls} ')]")


def find(el, cls: str):
    r = find_all(el, cls)
    return r[0] if r else None


def text(el) -> str:
    """Visible text of an element, dropping Apple's punctuation glue spans
    (class "gp ...") but keeping text that follows them."""
    if el is None:
        return ""
    parts: list[str] = []

    def walk(e, skip=False):
        # tg_pos spans are styled as punctuation but hold the part of speech.
        is_gp = (has_class(e, "gp") and not has_class(e, "tg_pos")) or has_class(e, "hsb")
        if not (skip or is_gp) and e.text:
            parts.append(e.text)
        for c in e:
            if isinstance(c.tag, str):
                walk(c, skip or is_gp)
            if c.tail and not skip:
                parts.append(c.tail)

    walk(el)
    return " ".join("".join(parts).split())


def _labels(el) -> list[str]:
    out = []
    for lg in el.xpath("./*[contains(@class,'lg')] | ./*/*[contains(@class,'lg')]"):
        t = text(lg)
        if t:
            out.append(t)
    return out


# ---------------------------------------------------------------- dictionary


@dataclass
class Sense:
    definition: str
    examples: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    sub: bool = False


@dataclass
class PosBlock:
    pos: str
    senses: list[Sense] = field(default_factory=list)


@dataclass
class SubEntry:
    kind: str  # phrase | phrasal_verb | derivative
    headword: str
    pos: str
    senses: list[Sense]
    sub_id: str


@dataclass
class DictEntry:
    title: str
    headword: str
    syllables: str
    ipa: str
    pos_blocks: list[PosBlock]
    subentries: list[SubEntry]
    variants: list[str]
    origin: str
    xmls: list[str] = field(default_factory=list)  # Apple's markup, for apple_html()


def _senses(scope) -> list[Sense]:
    out = []
    for ms in find_all(scope, "msDict"):
        df = find(ms, "df")
        if df is None:
            # cross-reference-only senses ("short for X", "another term for Y")
            xr = find(ms, "xrg")
            d = text(xr) if xr is not None else ""
        else:
            d = text(df)
        d = d.rstrip(" .:;")
        if not d:
            continue
        exs = [text(x).strip(" .") for x in find_all(ms, "ex")]
        out.append(Sense(d, [e for e in exs if e][:3], _labels(ms), has_class(ms, "t_subsense")))
    return out


def parse_dict_entry(xml: str) -> DictEntry:
    root = parse_xml(xml)
    title = root.get(f"{{{D_NS}}}title", "")
    hg = find(root, "hg")
    hw = text(find(hg, "hw")) if hg is not None else title
    syl = find(hg, "syl_txt") if hg is not None else None
    ipa = find(hg, "t_IPA") if hg is not None else None

    blocks = []
    sg = find(root, "sg")
    if sg is not None:
        for se1 in find_all(sg, "se1"):
            pos = find(se1, "pos")
            blocks.append(PosBlock(text(pos), _senses(se1)))

    subs = []
    for blk in find_all(root, "subEntryBlock"):
        cls = blk.get("class", "")
        kind = (
            "phrase" if "t_phrases" in cls
            else "phrasal_verb" if "t_phrasalVerbs" in cls
            else "derivative" if "t_derivatives" in cls
            else "other"
        )
        for se in find_all(blk, "subEntry"):
            l = find(se, "l")
            if l is None:
                continue
            pos = find(se, "pos")
            subs.append(SubEntry(kind, text(l), text(pos), _senses(se), se.get("id", "")))

    etym = find(root, "etym")
    origin = ""
    if etym is not None:
        origin = text(etym)
        origin = origin.removeprefix("ORIGIN").strip()

    return DictEntry(
        title=title,
        headword=hw or title,
        syllables=text(syl),
        ipa=text(ipa),
        pos_blocks=[b for b in blocks if b.senses],
        subentries=subs,
        variants=[text(v) for v in find_all(root, "v") if text(v)],
        origin=origin,
        xmls=[xml],
    )


def entry_forms(xml: str) -> list[tuple[str, str, str]]:
    """Every lookup form an entry answers to: (form, kind, sub_id)."""
    root = parse_xml(xml)
    title = root.get(f"{{{D_NS}}}title", "")
    out = [(title, "headword", "")]
    for v in find_all(root, "v"):
        t = text(v)
        if t:
            out.append((t, "variant", ""))
    for blk in find_all(root, "subEntryBlock"):
        cls = blk.get("class", "")
        kind = "derivative" if "t_derivatives" in cls else "phrase"
        for se in find_all(blk, "subEntry"):
            l = find(se, "l")
            if l is None:
                continue
            # "foo, bar" or "foo (or bar)" list alternates in one sub-entry.
            for f in text(l).replace(" or ", ",").replace("(", ",").replace(")", ",").split(","):
                f = f.strip()
                if f:
                    out.append((f, kind, se.get("id", "")))
    return out


# ----------------------------------------------------------------- thesaurus


@dataclass
class SynGroup:
    labels: list[str]
    words: list[str]


@dataclass
class ThesSense:
    pos: str
    example: str
    core: str  # the headline synonym Oxford picks for this sense
    groups: list[SynGroup]
    antonyms: list[str]


def parse_thes_entry(xml: str) -> list[ThesSense]:
    root = parse_xml(xml)
    out = []
    for se1 in find_all(root, "se1"):
        pos = text(find(se1, "pos"))
        for ms in find_all(se1, "msThes"):
            ex = find(ms, "ex")
            groups, core = [], ""
            syn_list = find(ms, "synList")
            if syn_list is not None:
                for g in find_all(syn_list, "synGroup"):
                    words = [text(s) for s in find_all(g, "syn")]
                    for s in find_all(g, "syn"):
                        if has_class(s, "t_core") and not core:
                            core = text(s)
                    groups.append(SynGroup(_labels(g), [w for w in words if w]))
            ants = [text(a) for a in find_all(ms, "ant")]
            out.append(ThesSense(pos, text(ex), core, groups, [a for a in ants if a]))
    return out


# ------------------------------------------------------------- Apple's HTML


def apple_html(xmls: list[str], sub_id: str = "") -> str:
    """The entry exactly as Dictionary.app shows it: Apple's own markup, made
    HTML-safe, to be styled with the bundle's DefaultStyle.css. Nothing is
    picked or dropped: every sense, grammar note, usage note, phrase, phrasal
    verb, derivative and origin comes through.

    With `sub_id` (a phrase such as "in clover"), only the parent's headword
    line and that one sub-entry are kept.
    """
    out = []
    for xml in xmls:
        root = parse_xml(xml)
        if sub_id:
            target = root.xpath(f".//*[@id='{sub_id}']")
            if not target:
                continue
            target = target[0]
            block = next((a for a in target.iterancestors() if has_class(a, "subEntryBlock")), None)
            for child in list(root):
                if child is not block and not has_class(child, "hg"):
                    root.remove(child)
            if block is not None:
                for se in list(block):
                    if se is not target and has_class(se, "subEntry"):
                        block.remove(se)
        out.append(_to_html(root))
    return "".join(out)


def _to_html(root) -> str:
    # Every pronunciation comes twice (US respelling + IPA); Dictionary.app
    # shows one according to a user setting. Keep IPA, like the card front.
    for el in find_all(root, "t_respell"):
        _drop_keep_tail(el)
    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        if el.tag.startswith(f"{{{D_NS}}}"):
            local = el.tag.split("}", 1)[1]
            if local == "entry":
                el.tag = "div"
            else:  # <d:def/>, <d:pos/>, <d:prn/>, <d:syl/>: empty markers
                parent = el.getparent()
                if parent is not None and len(el) == 0 and not el.text:
                    _drop_keep_tail(el)
                    continue
                el.tag = "span"
        for k in list(el.attrib):
            if k.startswith("{") or k in ("soundFile", "media", "prlexid"):
                del el.attrib[k]
    html = etree.tostring(root, method="html", encoding="unicode")
    return html.replace(f' xmlns:d="{D_NS}"', "")


def _drop_keep_tail(el):
    parent = el.getparent()
    if el.tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + el.tail
        else:
            parent.text = (parent.text or "") + el.tail
    parent.remove(el)
