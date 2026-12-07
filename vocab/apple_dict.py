"""Read Apple's built-in dictionaries (Dictionary.app) straight from disk.

Each `.dictionary` bundle keeps its entries in `Contents/Resources/Body.data`.
The format (reverse-engineered, stable across macOS 10.15 → 26):

    0x00..0x3F  zero padding
    0x40        u32  length of the payload that follows (from 0x44)
    ...         header fields we do not need
    0x60        first compressed block

    block  := u32 block_len                (bytes after this field)
              u32 compressed_len + 4
              u32 decompressed_len
              zlib stream                  (block_len - 8 bytes)

    decompressed block := repeated ( u32 entry_len, entry_len bytes of UTF-8 XML )

Every entry is a `<d:entry ... d:title="headword">` XML element. Reading
the length prefixes (instead of byte-scanning for zlib headers and splitting
on newlines, as the 2020 approach did) parses the full NOAD in about a second
with no cache.
"""

from __future__ import annotations

import filecmp
import glob
import plistlib
import re
import shutil
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

ASSET_ROOTS = [
    "/System/Library/AssetsV2/com_apple_MobileAsset_DictionaryServices_dictionary3macOS",
    "/System/Library/AssetsV2/com_apple_MobileAsset_DictionaryServices_dictionaryOSX",
    "/System/Library/Assets/com_apple_MobileAsset_DictionaryServices_dictionaryOSX",
    str(Path.home() / "Library/Dictionaries"),
    "/Library/Dictionaries",
]

# Private, git-ignored copy of each bundle, used if a future macOS hides,
# removes or damages it: data/dictionaries/<version>/<name>.dictionary.
# Only the newest version that read cleanly is kept (see save_backup).
BACKUP_ROOT = Path(__file__).resolve().parent.parent / "data" / "dictionaries"

DICTIONARY_NAME = "New Oxford American Dictionary"
THESAURUS_NAME = "Oxford American Writer's Thesaurus"

_FIRST_BLOCK = 0x60
_TITLE_RE = re.compile(r'd:title="([^"]*)"')
_ID_RE = re.compile(r'\bid="([^"]*)"')


@dataclass(frozen=True)
class DictionaryBundle:
    name: str
    path: Path  # the .dictionary bundle

    @property
    def body(self) -> Path:
        return self.path / "Contents/Resources/Body.data"

    @property
    def css(self) -> Path:
        return self.path / "Contents/Resources/DefaultStyle.css"

    @property
    def version(self) -> str:
        try:
            info = plistlib.loads((self.path / "Contents/Info.plist").read_bytes())
        except (OSError, plistlib.InvalidFileException):
            return "unknown"
        return str(info.get("CFBundleVersion") or info.get("CFBundleShortVersionString") or "unknown")


def _system_bundles(name: str) -> list[Path]:
    hits = []
    for root in ASSET_ROOTS:
        hits += glob.glob(f"{glob.escape(root)}/**/{glob.escape(name)}.dictionary", recursive=True)
    return [Path(h) for h in hits if (Path(h) / "Contents/Resources/Body.data").is_file()]


def _backup_bundles(name: str) -> list[Path]:
    hits = glob.glob(f"{glob.escape(str(BACKUP_ROOT))}/*/{glob.escape(name)}.dictionary")
    return [Path(h) for h in hits if (Path(h) / "Contents/Resources/Body.data").is_file()]


def bundles(name: str) -> list[DictionaryBundle]:
    """Every readable copy of a dictionary, best first: this Mac's own
    (newest first; asset hashes change with OS updates, so we glob instead of
    hard-coding the path), then the private backup in data/dictionaries/."""
    system = sorted(_system_bundles(name), key=lambda p: p.stat().st_mtime, reverse=True)
    return [DictionaryBundle(name, p) for p in system + _backup_bundles(name)]


def find_bundle(name: str) -> DictionaryBundle:
    hits = bundles(name)
    if not hits:
        raise FileNotFoundError(
            f"Could not find '{name}.dictionary' on this Mac or in {BACKUP_ROOT}. "
            "Open Dictionary.app once (Settings → enable it) so macOS downloads it."
        )
    return hits[0]


def is_backup(bundle: DictionaryBundle) -> bool:
    return BACKUP_ROOT in bundle.path.parents


def save_backup(bundle: DictionaryBundle, entries: int) -> str:
    """Keep exactly one backup of this dictionary: `bundle`, which the caller
    has just read in full (`entries` entries) without an error.

    The new copy must match the original byte for byte and yield the same
    number of entries before the old backup is deleted; if anything fails, the
    old backup stays and the error is raised. Returns what happened."""
    if is_backup(bundle):
        return ""
    dest = BACKUP_ROOT / bundle.version / bundle.path.name
    others = [p for p in _backup_bundles(bundle.name) if p != dest]
    current = (dest / "Contents/Resources/Body.data").is_file() and filecmp.cmp(
        bundle.body, dest / "Contents/Resources/Body.data", shallow=False)
    if current and not others:
        return ""

    if not current:
        tmp = dest.with_name(dest.name + ".partial")
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            # Contents only: system assets carry flags/ACLs we may not copy (EPERM).
            for src in bundle.path.rglob("*"):
                target = tmp / src.relative_to(bundle.path)
                if src.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                elif src.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, target)
            copy = DictionaryBundle(bundle.name, tmp)
            if not filecmp.cmp(bundle.body, copy.body, shallow=False):
                raise RuntimeError("the copied Body.data differs from the original")
            if bundle.css.is_file() and not copy.css.is_file():
                raise RuntimeError("the stylesheet was not copied")
            got = sum(1 for _ in iter_entries(copy.body))
            if got != entries:
                raise RuntimeError(f"the copy has {got:,} entries, expected {entries:,}")
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        shutil.rmtree(dest, ignore_errors=True)
        tmp.rename(dest)

    for old in others:  # only now that the new copy is in place
        shutil.rmtree(old, ignore_errors=True)
        try:
            old.parent.rmdir()  # the version folder, if now empty
        except OSError:
            pass
    replaced = ", ".join(f"v{p.parent.name}" for p in others)
    return f"v{bundle.version} saved" + (f", replacing {replaced}" if replaced else "")


@dataclass(frozen=True)
class RawEntry:
    apple_id: str
    title: str
    xml: str


def iter_entries(body_path: Path | str) -> Iterator[RawEntry]:
    """Yield every entry in a Body.data file, in file order."""
    data = Path(body_path).read_bytes()
    off = _FIRST_BLOCK
    while off + 12 <= len(data):
        block_len, _clen, dlen = struct.unpack_from("<III", data, off)
        if block_len == 0:
            break
        d = zlib.decompressobj()
        block = d.decompress(data[off + 12 : off + 4 + block_len])
        if not d.eof or len(block) != dlen:
            raise ValueError(f"Corrupt block at offset {off:#x} in {body_path}")
        i = 0
        while i + 4 <= len(block):
            (n,) = struct.unpack_from("<I", block, i)
            xml = block[i + 4 : i + 4 + n].decode("utf-8")
            i += 4 + n
            head = xml[:600]
            t, e = _TITLE_RE.search(head), _ID_RE.search(head)
            # Skip front/back matter (usage guides, advisory board pages...).
            if not t or not t.group(1) or not e or e.group(1).startswith(("ref_", "fbm_")):
                continue
            yield RawEntry(e.group(1), _unescape(t.group(1)), xml)
        off += 4 + block_len


def _unescape(s: str) -> str:
    return s.replace("&quot;", '"').replace("&apos;", "'").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
