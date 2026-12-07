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

import glob
import plistlib
import shutil
import re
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

# Private, git-ignored copies of the bundles, one folder per version, used if
# a future macOS hides or removes them: data/dictionaries/<version>/<name>.dictionary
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


def find_bundle(name: str) -> DictionaryBundle:
    """Locate a dictionary by display name. Asset hashes change with OS updates,
    so we glob instead of hard-coding the path. Falls back to the private copy
    in data/dictionaries/ if macOS no longer exposes the bundle."""
    hits = _system_bundles(name) or _backup_bundles(name)
    if not hits:
        raise FileNotFoundError(
            f"Could not find '{name}.dictionary' on this Mac or in {BACKUP_ROOT}. "
            "Open Dictionary.app once (Settings → enable it) so macOS downloads it."
        )
    # Prefer the most recently modified copy if several versions exist.
    hits.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return DictionaryBundle(name, hits[0])


def is_backup(bundle: DictionaryBundle) -> bool:
    return BACKUP_ROOT in bundle.path.parents


def snapshot(bundle: DictionaryBundle) -> Path | None:
    """Copy a system bundle into data/dictionaries/<version>/ unless that
    version is already saved. Returns the new copy's path, or None."""
    if is_backup(bundle):
        return None
    dest = BACKUP_ROOT / bundle.version / bundle.path.name
    if (dest / "Contents/Resources/Body.data").is_file():
        return None
    tmp = dest.with_name(dest.name + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    # Contents only: system assets carry flags/ACLs we may not copy (EPERM).
    for src in bundle.path.rglob("*"):
        target = tmp / src.relative_to(bundle.path)
        if src.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif src.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
    tmp.rename(dest)
    return dest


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
