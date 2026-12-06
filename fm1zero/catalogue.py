"""The lists of FM-1 firmwares, and downloading a package from its maker.

Two lists, read together once a day and merged:

- mutant.cloud (https://mutant.cloud/catalog.json, konsumer): the most firmwares, one row per checked package,
  in the Hub's catalog.json shape. Its author pointed us at it to use. It carries no licence block.
- The Firmware Hub, which adds the makers' pictures and install counts to the firmwares both lists have.

Adapted from fm1-flip's tools/sync_catalogue.py (GPL-3.0). The Hub's terms
(https://thefirmwarehub.com/kb/#catalog), which this keeps to:

- catalog.json is read at most once a day, with a User-Agent that says who is asking
- packages come from the maker's own GitHub release, never from the Hub's mirror
- a package is only kept if its SHA-256 is the catalogue's
- the list is CC BY 4.0: "Firmware list: The Firmware Hub - https://thefirmwarehub.com"
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__

URL = "https://thefirmwarehub.com/catalog.json"
MUTANT_URL = "https://mutant.cloud/catalog.json"
ATTRIBUTION = ("Firmware lists: mutant.cloud - https://mutant.cloud, and The Firmware Hub - "
               "https://thefirmwarehub.com (CC BY 4.0)")
USER_AGENT = "fm1-zero/%s (CardputerZero FM-1 firmware manager; catalogue client)" % __version__
DAY = 24 * 60 * 60
MAX_CATALOGUE = 8 * 1024 * 1024
MAX_ENTRIES = 3000
MAX_API = 1024 * 1024
MAX_PACKAGE = 16 * 1024 * 1024
MAX_CARD = 2 * 1024 * 1024
MAX_IMAGE = 4 * 1024 * 1024  # a maker's own picture (mutant.cloud's "image"): often a big PNG
PICTURE_TIMEOUT = 8  # seconds: a picture is never worth a long wait
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
SHOT_PATH = re.compile(r"/shots/[A-Za-z0-9_.-]{1,180}\.(?:png|jpe?g|webp|gif)", re.IGNORECASE)
CARD_PATH = re.compile(r"fw/cards/[A-Za-z0-9_.-]{1,180}\.(?:webp|png|jpe?g)", re.IGNORECASE)
SCHEMA = 5  # 2: entries carry "card", the firmware's picture. 3: two lists, merged. 4: colour, tags, base, etc.
# 5: "image", the maker's own picture from mutant.cloud, for firmwares the Hub has no card for
COLOUR = re.compile(r"#[0-9A-Fa-f]{6}")
DAY_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}")
MAX_TAGS = 6
TAG_NAMES = {"groove": "groovebox", "dev": "for developers", "other": None}  # the Hub's kinds, as tags
# what every entry carries since SCHEMA 4, and its value when a list doesn't say
EXTRAS = {"colour": None, "tags": [], "base": [], "installs7": None, "added": "", "play": None, "editor": None,
          "hid": {"keyboard": False, "mouse": False}, "image": None}


class CatalogueError(ValueError):
    pass


def _text(value, limit=4096):
    return value if isinstance(value, str) and len(value) <= limit else None


def _https(value, limit=2048):
    """A web address on https, or None."""
    if not isinstance(value, str) or len(value) > limit or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        p = urllib.parse.urlsplit(value)
        p.port
    except ValueError:
        return None
    return value if p.scheme == "https" and p.hostname and not p.username and not p.password else None


def _tags(words) -> list[str]:
    """Short lowercase words, each once, at most MAX_TAGS."""
    out = []
    for w in words:
        w = w.strip().lower() if isinstance(w, str) and len(w) <= 32 else ""
        if w and w not in out:
            out.append(w)
    return out[:MAX_TAGS]


def with_extras(entry: dict) -> dict:
    """The entry with every field SCHEMA 4 added, at its default where it has none (an older cache's entry)."""
    for key, value in EXTRAS.items():
        if key not in entry:
            entry[key] = dict(value) if isinstance(value, dict) else list(value) if isinstance(value, list) else value
    return entry


def release_url_ok(url, repo, tag=None) -> bool:
    """A GitHub release page of exactly this repository (and tag)."""
    if not isinstance(url, str):
        return False
    p = urllib.parse.urlsplit(url)
    want = "/%s/releases/tag/" % repo
    if (p.scheme != "https" or p.hostname != "github.com" or p.port is not None or p.username or p.password
            or p.query or p.fragment or not p.path.startswith(want)):
        return False
    url_tag = urllib.parse.unquote(p.path[len(want):])
    return bool(url_tag) and "/" not in url_tag and (tag is None or url_tag == tag)


def maker_download_ok(url, repo, file) -> bool:
    """A file on a GitHub release of the maker's own account (mutant.cloud lists the package's own address;
    some makers release it from a second repository of theirs)."""
    if not isinstance(url, str) or not repo or not file:
        return False
    p = urllib.parse.urlsplit(url)
    parts = p.path.split("/")
    return (p.scheme == "https" and p.hostname == "github.com" and p.port is None and not p.username
            and not p.password and not p.query and not p.fragment and len(parts) == 7 and parts[0] == ""
            and parts[1].lower() == repo.split("/")[0].lower() and parts[3:5] == ["releases", "download"]
            and urllib.parse.unquote(parts[6]) == file and file.endswith(".fwsc"))


def image_url_ok(url, repo) -> bool:
    """A maker's picture that may be fetched: on https, with no query or login in it, a picture file, and either
    - from the maker's own GitHub account: raw.githubusercontent.com/<owner>/<repo>/<ref>/<path>, or
      github.com/<owner>/<repo>/raw/<ref>/<path>, where <owner> is the firmware's repository's owner (the firmware's
      own repository, or another of the same maker's, as with maker_download_ok), or
    - mutant.cloud's own screenshot of it (mutant.cloud/shots/<name>, "?v=<hex>" allowed): the host the list
      itself comes from."""
    if not isinstance(url, str) or len(url) > 2048 or not repo or any(c.isspace() or ord(c) < 32 for c in url):
        return False
    try:
        p = urllib.parse.urlsplit(url)
        port = p.port
    except ValueError:
        return False
    if p.scheme != "https" or port is not None or p.username or p.password or p.fragment:
        return False
    if p.hostname == "mutant.cloud":
        return bool(SHOT_PATH.fullmatch(p.path)) and (not p.query or bool(re.fullmatch(r"v=[0-9a-fA-F]{1,40}", p.query)))
    parts = p.path.split("/")
    if p.query or ".." in parts or not p.path.lower().endswith(IMAGE_TYPES):
        return False
    owner = repo.split("/")[0].lower()
    if p.hostname == "raw.githubusercontent.com":
        return len(parts) >= 5 and parts[0] == "" and parts[1].lower() == owner and all(parts[2:])
    if p.hostname == "github.com":
        return (len(parts) >= 6 and parts[0] == "" and parts[1].lower() == owner and parts[3] == "raw"
                and all(parts[2:]))
    return False


def has_picture(entry: dict) -> bool:
    """Whether the firmware has a picture to show: the Hub's card, or the maker's own (mutant.cloud's "image")."""
    return bool(entry.get("card") or entry.get("image"))


def device_of(product: str) -> str:
    """What a package is for: "fm1", or "keyboard" (SMK-37, MKE-P37 and the like)."""
    return "fm1" if (product or "").startswith("FM-1") or not product else "keyboard"


def normalise(document, source: str = "hub") -> list[dict]:
    """A list, checked, as the entries this tool uses. Raises CatalogueError.

    source "hub": The Firmware Hub's list, which must carry its CC BY licence. "mutant": mutant.cloud's."""
    if not isinstance(document, dict):
        raise CatalogueError("The catalogue isn't what was expected.")
    lic = document.get("license")
    if source == "hub" and (not isinstance(lic, dict) or lic.get("license") != "CC-BY-4.0"):
        raise CatalogueError("The catalogue's licence isn't the one expected.")
    entries = document.get("firmwares")
    if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
        raise CatalogueError("The catalogue's list isn't what was expected.")
    out, seen = [], set()
    for e in entries:
        if not isinstance(e, dict):
            continue
        ident, name = _text(e.get("id"), 128), _text(e.get("name"), 256)
        if not ident or not name or ident in seen:
            continue
        seen.add(ident)
        repo = _text(e.get("repo"), 256)
        if repo is not None and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            repo = None
        sha = e.get("sha256")
        sha = sha.lower() if isinstance(sha, str) and re.fullmatch(r"[0-9a-fA-F]{64}", sha) else None
        size = e.get("size")
        size = size if isinstance(size, int) and not isinstance(size, bool) and 0 < size <= MAX_PACKAGE else None
        tag = _text(e.get("tag"), 256)
        release = e.get("release") if repo and release_url_ok(e.get("release"), repo, tag) else None
        kind = e.get("tags") if source == "mutant" and isinstance(e.get("tags"), list) else e.get("kind")
        installs = e.get("installs")
        asset = _text(e.get("assetPkg"), 256)
        name_of_file = _text(e.get("file"), 256)
        if source == "mutant" and name_of_file and name_of_file.endswith(".fwsc"):
            asset = re.escape(name_of_file)  # the exact file: a release can hold several packages
        if source == "mutant":
            raw_tags = e.get("tags") if isinstance(e.get("tags"), list) else []
            tags = _tags([e.get("primaryTag")] + raw_tags)
        else:
            raw_kind = [kind] if isinstance(kind, str) else kind if isinstance(kind, list) else []
            tags = _tags([TAG_NAMES.get(k, k) for k in raw_kind if isinstance(k, str)]
                         + [w for w in ("vintage", "ambient", "generative") if e.get(w) is True])
        base = e.get("base")
        hid = e.get("hid") if isinstance(e.get("hid"), dict) else {}
        installs7 = e.get("installs7")
        added = _text(e.get("added"), 10)
        out.append({
            "id": ident,
            "name": name,
            "author": _text(e.get("author"), 256) or "",
            "what": _text(e.get("what")) or "",
            "kinds": [kind] if isinstance(kind, str) else [k for k in kind if isinstance(k, str)]
            if isinstance(kind, list) else [],
            "version": _text(e.get("version"), 128) or "",
            "licence": _text(e.get("lic"), 128) or "",
            "repo": repo,
            "release": release,
            "tag": tag,
            "asset": asset,
            "product": _text(e.get("product"), 128) or "",
            "device": device_of(_text(e.get("product"), 128) or ""),
            "date": _text(e.get("date") or e.get("updated"), 32) or "",
            "entry": _text(e.get("entry"), 128) or ident,
            "file": name_of_file or "",
            # mutant.cloud: the package's own address on the maker's GitHub, used as it is
            "pkg_url": e["pkg"] if source == "mutant" and maker_download_ok(e.get("pkg"), repo, name_of_file) else None,
            "size": size,
            "sha256": sha,
            "chip": e.get("chip") if e.get("chip") in ("old", "new") else None,
            "beta": bool(e.get("beta", False)),
            # the Hub's copy of the maker's own picture of the firmware. The maker's work, not CC BY: it is only
            # ever shown with the maker's name and repository beside it
            "card": e["card"] if isinstance(e.get("card"), str) and CARD_PATH.fullmatch(e["card"]) else None,
            # mutant.cloud: the maker's own picture, used when the Hub has no card. Also the maker's work, shown
            # with their name beside it; only from their own GitHub account or mutant.cloud's screenshot of it
            "image": e["image"] if source == "mutant" and image_url_ok(e.get("image"), repo) else None,
            "installs": installs if isinstance(installs, int) and not isinstance(installs, bool)
            and installs >= 0 else None,
            # for front ends: the firmware's own colour, short tags, what it builds on, installs this week,
            # when it was first listed, its browser demo and editor, and whether it takes a USB keyboard or mouse
            "colour": e["color"].upper() if isinstance(e.get("color"), str) and COLOUR.fullmatch(e["color"]) else None,
            "tags": tags,
            "base": [b for b in base if isinstance(b, str) and 0 < len(b) <= 128][:MAX_TAGS]
            if isinstance(base, list) else [],
            "installs7": installs7 if isinstance(installs7, int) and not isinstance(installs7, bool)
            and installs7 >= 0 else None,
            "added": added if added and DAY_TEXT.fullmatch(added) else "",
            "play": _https(e.get("play")),
            "editor": _https(e.get("editor")),
            "hid": {"keyboard": hid.get("keyboard") is True, "mouse": hid.get("mouse") is True},
            # only these can be downloaded here. The Hub's own "pkg" mirror is never used
            "downloadable": bool(e.get("pkg")) and bool(sha) and size is not None and (
                release is not None if source == "hub" else maker_download_ok(e.get("pkg"), repo, name_of_file)),
        })
    return out


def merge(mutant: list[dict], hub: list[dict]) -> list[dict]:
    """mutant.cloud's firmwares, with the Hub's picture and install count where it has the same one, then the
    Hub's own that mutant.cloud doesn't have. A firmware the Hub knows keeps the Hub's id, so favourites and
    saved packages still match."""
    by_sha = {h["sha256"]: h for h in hub if h["sha256"]}
    by_repo = {}
    for h in hub:
        if h["repo"]:
            by_repo.setdefault((h["repo"].lower(), h["product"]), h)
    hub_ids = {h["id"] for h in hub}
    claimed, out, ids = set(), [], set()
    rows = {}
    for m in mutant:
        rows[m["entry"]] = rows.get(m["entry"], 0) + 1
    # which Hub firmware each mutant.cloud row is: the same file from the same repository first, then the same
    # file (forks re-release others' files), then the same repository and device (another version)
    match = {}
    for rule in ("sha+repo", "sha", "repo"):
        for n, m in enumerate(mutant):
            if n in match:
                continue
            if rule == "repo":
                h = by_repo.get(((m["repo"] or "").lower(), m["product"]))
            else:
                h = by_sha.get(m["sha256"])
                if h is not None and rule == "sha+repo" and (h["repo"] or "").lower() != (m["repo"] or "").lower():
                    h = None
            if h is not None and h["id"] not in claimed:
                claimed.add(h["id"])
                match[n] = h
    for n, m in enumerate(mutant):
        e = dict(m)
        h = match.get(n)
        if h is not None:
            e.update(id=h["id"], card=h["card"], installs=h["installs"], chip=m["chip"] or h["chip"],
                     kinds=m["kinds"] or h["kinds"], colour=h.get("colour"), installs7=h.get("installs7"),
                     base=list(h.get("base") or []), tags=m.get("tags") or list(h.get("tags") or []))
        elif e["id"] in hub_ids or e["id"] in ids:
            e["id"] = "mc-" + e["id"]
        if rows[m["entry"]] > 1 and m["file"] and "(" not in m["name"]:  # one firmware, several packages: say which
            e["name"] = "%s (%s)" % (m["name"], m["file"][:-5] if m["file"].endswith(".fwsc") else m["file"])
        if e["id"] in ids:
            continue
        ids.add(e["id"])
        out.append(e)
    shas = {m["sha256"] for m in mutant if m["sha256"]}
    for h in hub:
        if h["id"] not in claimed and h["id"] not in ids and not (h["sha256"] and h["sha256"] in shas):
            ids.add(h["id"])
            out.append(h)
    return out


def read_cache(path: Path) -> dict | None:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("schema") not in (1, 2, 3, 4, SCHEMA):
            return None
        # an older cache's entries get the newer fields at their defaults, so every entry has them
        for entries in [value.get("entries")] + list((value.get("sources") or {}).values()):
            for entry in entries if isinstance(entries, list) else []:
                if isinstance(entry, dict):
                    with_extras(entry)
        return value
    except (OSError, ValueError):
        return None


def _write_atomic(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _fetch(url: str, host: str, etag, opener):
    """One list. None if it hasn't changed since etag. Raises on anything wrong."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    try:
        with opener(urllib.request.Request(url, headers=headers), timeout=30) as response:
            final = urllib.parse.urlsplit(response.geturl())
            if final.scheme != "https" or final.hostname != host:
                raise CatalogueError("The catalogue came from somewhere unexpected.")
            raw = response.read(MAX_CATALOGUE + 1)
            new_etag = response.headers.get("ETag")
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None, etag
        raise CatalogueError("It answered %d." % e.code) from e
    if len(raw) > MAX_CATALOGUE:
        raise CatalogueError("The catalogue is too big.")
    return json.loads(raw), new_etag


SOURCES = (("mutant", MUTANT_URL, "mutant.cloud", "mutant.cloud"),
           ("hub", URL, "thefirmwarehub.com", "The Firmware Hub"))


def refresh(path: Path, opener=urllib.request.urlopen, now=time.time) -> tuple[dict | None, str]:
    """Read both lists if a day has passed since the last try. Returns (cache, what happened).

    There is no way round the once-a-day rule: the last try's time is kept even when it failed. A list that
    can't be read this time keeps its last good copy.
    """
    cache = read_cache(path)
    # a cache from SCHEMA 3 on already holds both lists and when each was tried: those are kept, so neither list is
    # read twice in a day. An older schema's ETags are dropped, so each list's next read is in full and fills in the
    # newer fields
    current = bool(cache) and cache.get("schema") in (3, 4, SCHEMA)
    # when each list was last tried. An older cache held the Hub's list alone: its time is the Hub's
    tried = dict((cache or {}).get("tried") or {}) if current else {"hub": (cache or {}).get("triedAt", 0)} if cache else {}
    due = [s for s in SOURCES if s[0] not in tried or now() - tried[s[0]] >= DAY]
    if cache and not due:
        hours = int((DAY - (now() - max(tried.values()))) / 3600) + 1
        return cache, "The list was read less than a day ago. Next read in about %d h." % hours
    base = dict(cache or {"entries": [], "fetchedAt": 0})
    base["triedAt"] = now()
    sources = dict(base.get("sources") or {}) if current else {}
    if not current and cache and cache.get("entries"):
        sources["hub"] = cache["entries"]
    etags = dict(base.get("etags") or {}) if cache and cache.get("schema") == SCHEMA else {}
    read, failed = [], []
    for key, url, host, label in due:
        tried[key] = now()
        try:
            document, etags[key] = _fetch(url, host, etags.get(key), opener)
            if document is not None:
                sources[key] = normalise(document, key)
                if key == "hub":
                    base["updated"] = _text(document.get("updated"), 64) or ""
            read.append(label)
        except (OSError, ValueError) as e:
            failed.append("%s (%s)" % (label, e))
    if read:
        base.update(fetchedAt=now(), attribution=ATTRIBUTION)
    base.update(schema=SCHEMA, sources=sources, etags=etags, tried=tried,
                entries=merge(sources.get("mutant") or [], sources.get("hub") or []))
    if not read:
        message = "Couldn't read the lists: %s. Kept the old one." % "; ".join(failed)
    else:
        message = "%d firmwares, from %s." % (len(base["entries"]), " and ".join(read))
        if failed:
            message += " Couldn't read %s: kept its last copy." % "; ".join(failed)
    _write_atomic(path, json.dumps(base).encode("utf-8"))
    return base, message


def card(entry: dict, opener=urllib.request.urlopen, timeout: float = PICTURE_TIMEOUT) -> bytes:
    """The firmware's picture: the Hub's card (the Hub says its pictures come from each maker's repository), or
    else the maker's own picture that mutant.cloud names (image_url_ok). Raw bytes, not yet checked as a picture:
    store.card() checks and shrinks them."""
    path, image = entry.get("card"), entry.get("image")
    if path and CARD_PATH.fullmatch(path):
        url, most = "https://thefirmwarehub.com/" + path, MAX_CARD

        def came_ok(final: str) -> bool:
            f = urllib.parse.urlsplit(final)
            return f.scheme == "https" and f.hostname == "thefirmwarehub.com"
    elif image and image_url_ok(image, entry.get("repo")):
        url, most = image, MAX_IMAGE

        def came_ok(final: str) -> bool:  # GitHub sends github.com/<owner>/<repo>/raw/... on to raw.githubusercontent
            return image_url_ok(final, entry.get("repo"))
    else:
        raise CatalogueError("This firmware has no picture in the list.")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with opener(request, timeout=timeout) as response:
            if not came_ok(response.geturl()):
                raise CatalogueError("The picture came from somewhere unexpected.")
            length = response.headers.get("Content-Length") if getattr(response, "headers", None) else None
            if length and length.isdigit() and int(length) > most:
                raise CatalogueError("The picture is too big.")
            raw = response.read(most + 1)
    except OSError as e:
        raise CatalogueError("Couldn't get the picture (%s)." % e) from e
    if not raw or len(raw) > most:
        raise CatalogueError("The picture is missing or too big.")
    return raw


def asset_url(entry: dict, opener=urllib.request.urlopen) -> str:
    """The one .fwsc of the maker's release, from GitHub's API. Never the Hub's mirror. A mutant.cloud entry
    already names its file on the maker's GitHub, so that is used without asking the API."""
    if entry.get("pkg_url") and maker_download_ok(entry["pkg_url"], entry.get("repo"), entry.get("file")):
        return entry["pkg_url"]
    repo, release = entry.get("repo"), entry.get("release")
    if not repo or not release_url_ok(release, repo, entry.get("tag")):
        raise CatalogueError("This firmware has no maker release to download from.")
    tag = urllib.parse.unquote(urllib.parse.urlsplit(release).path.rsplit("/", 1)[1])
    api = "https://api.github.com/repos/%s/releases/tags/%s" % (repo, urllib.parse.quote(tag, safe=""))
    request = urllib.request.Request(api, headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
    try:
        with opener(request, timeout=20) as response:
            final = urllib.parse.urlsplit(response.geturl())
            if final.scheme != "https" or final.hostname != "api.github.com":
                raise CatalogueError("GitHub's answer came from somewhere unexpected.")
            payload = response.read(MAX_API + 1)
    except OSError as e:
        raise CatalogueError("Couldn't ask GitHub for the release (%s)." % e) from e
    try:
        data = json.loads(payload)
    except ValueError as e:
        raise CatalogueError("GitHub's answer wasn't what was expected.") from e
    if len(payload) > MAX_API or not isinstance(data, dict) or data.get("tag_name") != tag:
        raise CatalogueError("GitHub's answer wasn't the release asked for.")
    try:
        pattern = re.compile(entry["asset"]) if entry.get("asset") else None
    except re.error as e:
        raise CatalogueError("The catalogue's file name pattern is broken.") from e
    found = []
    prefix = "/%s/releases/download/%s/" % (repo, urllib.parse.quote(tag, safe=""))
    for asset in data.get("assets") or []:
        name, url = (asset or {}).get("name"), (asset or {}).get("browser_download_url")
        if not isinstance(name, str) or not isinstance(url, str) or not name.endswith(".fwsc"):
            continue
        p = urllib.parse.urlsplit(url)
        if (p.scheme != "https" or p.hostname != "github.com" or p.query or p.fragment
                or not p.path.startswith(prefix) or urllib.parse.unquote(p.path.rsplit("/", 1)[1]) != name):
            continue
        if pattern is None or pattern.fullmatch(name):
            found.append(url)
    if len(found) != 1:
        raise CatalogueError("Expected one .fwsc in the maker's release, found %d." % len(found))
    return found[0]


def download(entry: dict, opener=urllib.request.urlopen, progress=lambda done, total: None) -> bytes:
    """The package's bytes, from the maker, checked against the catalogue's size and SHA-256."""
    if not entry.get("downloadable"):
        raise CatalogueError("This firmware can't be downloaded here: use its maker's own installer.")
    url = asset_url(entry, opener)
    size = entry["size"]
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    chunks, got = [], 0
    try:
        with opener(request, timeout=30) as response:
            final = urllib.parse.urlsplit(response.geturl())
            if final.scheme != "https":
                raise CatalogueError("The download left HTTPS.")
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                got += len(chunk)
                if got > size:
                    raise CatalogueError("The download is bigger than the catalogue says.")
                chunks.append(chunk)
                progress(got, size)
    except OSError as e:
        raise CatalogueError("The download failed (%s)." % e) from e
    raw = b"".join(chunks)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise CatalogueError("The download doesn't match the catalogue (size or SHA-256). Not kept.")
    return raw


SORTS = ("popular", "newest", "name", "maker", "ready")


def view(entries: list[dict], search: str = "", kind: str = "", chip: str = "", sort: str = "popular",
         favourites: set | None = None, only_favourites: bool = False, show_beta: bool = True,
         device: str = "") -> list[dict]:
    """The entries to show: filtered and sorted. Favourites first. device "fm1" or "keyboard": only those."""
    favourites = favourites or set()
    words = search.lower().split()
    out = []
    for e in entries:
        hay = " ".join([e["name"], e["author"], e["what"], " ".join(e["kinds"])]).lower()
        if any(w not in hay for w in words):
            continue
        if kind and kind not in e["kinds"]:
            continue
        if device and e.get("device", "fm1") != device:
            continue
        if chip and e["chip"] not in (None, chip):
            continue
        if only_favourites and e["id"] not in favourites:
            continue
        if not show_beta and e["beta"]:
            continue
        out.append(e)
    if sort == "name":
        out.sort(key=lambda e: e["name"].lower())
    elif sort == "newest":  # the most recent release first
        out.sort(key=lambda e: (e.get("date") or "", e["name"].lower()), reverse=True)
        out.sort(key=lambda e: not e.get("date"))
    elif sort == "maker":  # by who made it, then by name
        out.sort(key=lambda e: (e["author"].lower() or "~", e["name"].lower()))
    elif sort == "ready":  # what can be installed here first, then by how popular
        out.sort(key=lambda e: (not e["downloadable"], e["installs"] is None, -(e["installs"] or 0), e["name"].lower()))
    else:
        out.sort(key=lambda e: (e["installs"] is None, -(e["installs"] or 0), e["name"].lower()))
    out.sort(key=lambda e: e["id"] not in favourites)
    return out


def chip_rule(entries: list[dict], sha256: str) -> str | None:
    """What the list says of the package with this SHA-256: "old", "new", or None if it isn't in the list."""
    for e in entries:
        if e.get("sha256") == sha256:
            return e.get("chip")
    return None


def kinds(entries: list[dict]) -> list[str]:
    return sorted({k for e in entries for k in e["kinds"]})
