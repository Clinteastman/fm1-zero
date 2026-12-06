"""What fm1-zero keeps on the CardputerZero: packages, backups, favourites, history.

    ~/.local/share/fm1zero/        (or $FM1ZERO_HOME)
        catalogue.json             the Hub's list, as last read
        packages/NAME.fwsc         downloaded, or copied here by hand
        packages/NAME.fwsc.json    what the catalogue said of it (downloads only)
        backups/NAME.bin           whole 1 MiB flashes
        backups/NAME.bin.json      when, which chip, what it was running
        state.json                 favourites, history, the last operation
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import pkg as pkgmod
from .catalogue import CatalogueError, _write_atomic
from .rom import FLASH_SIZE


def home() -> Path:
    env = os.environ.get("FM1ZERO_HOME")
    return Path(env) if env else Path.home() / ".local" / "share" / "fm1zero"


# pictures: kept only at the size the apps show them (the Brick's biggest card picture is 436 x 236, the Zero's
# smaller), never the maker's full-size file
PICTURE_SIZE = (480, 360)
MAX_PIXELS = 40_000_000  # a picture says it is bigger than this: not opened at all
PICTURE_FORMATS = ("PNG", "JPEG", "WEBP", "GIF")
RETRY_FIRST, RETRY_MOST = 10 * 60, 24 * 60 * 60  # a picture that couldn't be had: asked again after 10 min, 20, 40...
_MISSES = threading.Lock()  # pictures are fetched by several threads at once; one writes the misses file at a time


def small_picture(raw: bytes, size=PICTURE_SIZE) -> bytes:
    """raw checked as a real picture (PNG, JPEG, WebP or GIF, not absurdly big), shrunk to fit size, on black where
    it was see-through, as PNG. Raises CatalogueError if it isn't a picture."""
    from PIL import Image

    try:
        img = Image.open(io.BytesIO(raw))
        w, h = img.size
        if img.format not in PICTURE_FORMATS or w < 1 or h < 1 or w * h > MAX_PIXELS:
            raise ValueError(img.format)
        if img.format == "JPEG":
            img.draft("RGB", (size[0] * 2, size[1] * 2))  # decoded at a smaller size straight away
        img = img.convert("RGBA")
        img.thumbnail(size, Image.LANCZOS)
        out = Image.new("RGB", img.size, (0, 0, 0))
        out.paste(img, mask=img.getchannel("A"))
        buf = io.BytesIO()
        out.save(buf, "PNG", optimize=True)
        return buf.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise CatalogueError("That isn't a picture this can show.") from e


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "file"


@dataclass
class Saved:
    path: Path
    meta: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.path.name


class Store:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else home()
        self.packages_dir = self.root / "packages"
        self.backups_dir = self.root / "backups"
        self.cards_dir = self.root / "cards"
        self.catalogue_path = self.root / "catalogue.json"
        self.state_path = self.root / "state.json"
        for d in (self.packages_dir, self.backups_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.state = {"favourites": [], "history": [], "last": "", "identity": "", "bootloader": "",
                      "bootloader_text": "", "flash": "", "installed": {}}
        try:
            self.state.update(json.loads(self.state_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass

    # ---- state
    def save(self) -> None:
        _write_atomic(self.state_path, json.dumps(self.state, indent=1).encode("utf-8"))

    @property
    def favourites(self) -> set:
        return set(self.state["favourites"])

    def toggle_favourite(self, ident: str) -> bool:
        favourites = self.favourites
        favourites.symmetric_difference_update({ident})
        self.state["favourites"] = sorted(favourites)
        self.save()
        return ident in favourites

    def note(self, text: str, history: bool = False) -> None:
        """The last operation's result; with history, also kept in the list of what was done."""
        stamp = time.strftime("%Y-%m-%d %H:%M")
        self.state["last"] = "%s  %s" % (stamp, text)
        if history:
            self.state["history"] = ([{"when": stamp, "what": text}] + self.state["history"])[:50]
        self.save()

    def free_bytes(self) -> int:
        return shutil.disk_usage(self.root).free

    # ---- packages
    def packages(self) -> list[Saved]:
        out = []
        for path in sorted(self.packages_dir.glob("*.fwsc"), key=lambda p: p.name.lower()):
            out.append(Saved(path, _read_json(path.with_name(path.name + ".json"))))
        return out

    def package_for(self, entry: dict) -> Saved | None:
        for saved in self.packages():
            if saved.meta.get("id") == entry["id"] and saved.meta.get("sha256") == entry.get("sha256"):
                return saved
        return None

    def add_package(self, entry: dict, raw: bytes) -> Saved:
        package = pkgmod.parse(raw)  # refused here if it isn't a whole package
        want = entry.get("product") or ""
        if want and not pkgmod.same_hardware(want, package.product):
            raise pkgmod.PackageError("The package is for %s, but the catalogue says %s. Not kept."
                                      % (package.product, want))
        path = self.packages_dir / ("%s-%s.fwsc" % (_safe(entry["id"]), _safe(entry.get("version") or "x")))
        _write_atomic(path, raw)
        meta = {k: entry.get(k) for k in ("id", "name", "author", "version", "chip", "sha256", "repo", "licence")}
        meta["product"] = package.product
        _write_atomic(path.with_name(path.name + ".json"), json.dumps(meta, indent=1).encode("utf-8"))
        return Saved(path, meta)

    # ---- pictures
    def card_path(self, entry: dict) -> Path:
        """Where the firmware's picture is kept, small (small_picture): one file per firmware and picture. The name
        ends in a digest of the picture's whole address, so a new picture (a new ?v= on mutant.cloud, or another
        repository or ref with the same file name) is a new file and is fetched."""
        source = entry.get("card") or entry.get("image") or "x"
        name = urllib.parse.urlsplit(source).path.rsplit("/", 1)[-1] or "x"
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]
        return self.cards_dir / ("%s-%s.small.png" % (_safe("%s-%s" % (entry["id"], name))[:140], digest))

    def _from_old_card(self, entry: dict, path: Path) -> bytes | None:
        """A Hub card kept full size under the old name (before pictures were kept small): made small, kept under the
        new name and the old file removed, so an upgrade neither fetches it again nor loses it offline."""
        if not entry.get("card"):
            return None
        old = self.cards_dir / _safe("%s-%s" % (entry["id"], entry["card"].rsplit("/", 1)[-1]))
        try:
            raw = old.read_bytes()
        except OSError:
            return None
        try:
            small = small_picture(raw)
        except CatalogueError:
            small = None  # not a picture after all: fetched afresh
        else:
            _write_atomic(path, small)
        try:
            old.unlink()
        except OSError:
            pass
        return small

    @property
    def misses_path(self) -> Path:
        return self.cards_dir / "misses.json"

    def _misses(self) -> dict:
        data = _read_json(self.misses_path)
        return data if isinstance(data, dict) else {}

    def card(self, entry: dict, fetch, now=time.time) -> bytes:
        """The firmware's picture, small, as PNG: kept once fetched, so it is asked for once. One that couldn't be had
        is not asked for again until later (10 minutes, then twice as long each time, a day at most), so a missing
        picture is never fetched over and over. Raises CatalogueError."""
        path = self.card_path(entry)
        try:
            return path.read_bytes()
        except OSError:
            pass
        small = self._from_old_card(entry, path)
        if small is not None:
            return small
        key = path.name
        misses = self._misses()
        miss = misses.get(key)
        if isinstance(miss, list) and len(miss) == 2 and now() < miss[1]:
            raise CatalogueError("The picture couldn't be had; it will be asked for again later.")
        try:
            small = small_picture(fetch(entry))
        except CatalogueError:
            fails = (miss[0] if isinstance(miss, list) and len(miss) == 2 and isinstance(miss[0], int) else 0) + 1
            with _MISSES:
                misses = self._misses()  # another thread may have added one meanwhile
                misses[key] = [fails, now() + min(RETRY_MOST, RETRY_FIRST * 2 ** (fails - 1))]
                _write_atomic(self.misses_path, json.dumps(misses).encode("utf-8"))
            raise
        _write_atomic(path, small)
        if key in misses:
            with _MISSES:
                misses = self._misses()
                misses.pop(key, None)
                _write_atomic(self.misses_path, json.dumps(misses).encode("utf-8"))
        return small

    # ---- backups
    def backups(self) -> list[Saved]:
        out = []
        for path in sorted(self.backups_dir.glob("*.bin"), key=lambda p: p.name, reverse=True):
            if path.stat().st_size == FLASH_SIZE:
                out.append(Saved(path, _read_json(path.with_name(path.name + ".json"))))
        return out

    def add_backup(self, data: bytes, meta: dict, label: str = "") -> Saved:
        if len(data) != FLASH_SIZE:
            raise ValueError("A backup is 1 MiB.")
        if self.free_bytes() < 2 * FLASH_SIZE:
            raise OSError("Not enough room to save a backup.")
        # named by what it was running: fm1-felucca-1.8.2-20261116-165332.bin
        what = _safe(label.split(" (")[0]).lower()[:32] + "-" if label else ""
        stem = "fm1-" + what + time.strftime("%Y%m%d-%H%M%S")
        path = self.backups_dir / (stem + ".bin")
        _write_atomic(path, data)
        if path.read_bytes() != data:
            path.unlink(missing_ok=True)
            raise OSError("The backup read back differently from the card. Not kept.")
        meta = dict(meta, when=time.strftime("%Y-%m-%d %H:%M"))
        _write_atomic(path.with_name(path.name + ".json"), json.dumps(meta, indent=1).encode("utf-8"))
        return Saved(path, meta)

    def delete(self, saved: Saved) -> None:
        saved.path.unlink(missing_ok=True)
        saved.path.with_name(saved.path.name + ".json").unlink(missing_ok=True)


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}
