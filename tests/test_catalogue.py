import hashlib
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

from fm1zero import catalogue, pkg, store
from tests.fake import _noise, make_fwsc

FWSC = make_fwsc("FM-1_123", _noise(0x20000, 5))
SHA = hashlib.sha256(FWSC).hexdigest()
RELEASE = "https://github.com/example-maker/sample-fw/releases/tag/v1.2.3"
ASSET = "https://github.com/example-maker/sample-fw/releases/download/v1.2.3/sample-fw-1.2.3.fwsc"

FEED = {
    "license": {"license": "CC-BY-4.0"},
    "updated": "2026-11-14 21:01 UTC",
    "firmwares": [
        {"id": "sample-fw", "kind": "synth", "name": "Sample Synth", "author": "Example Maker",
         "repo": "example-maker/sample-fw", "what": "A test synth.", "version": "1.2.3",
         "pkg": "fw/sample-1.2.3.fwsc", "product": "FM-1_123", "size": len(FWSC), "sha256": SHA,
         "release": RELEASE, "tag": "v1.2.3", "assetPkg": "sample-fw-[0-9.]+\\.fwsc", "chip": "new",
         "installs": 123, "installs7": 9, "color": "#ff60be", "base": ["felucca"], "vintage": True,
         "ambient": False, "generative": True, "added": "2026-10-08", "play": "https://play.example/?fw=sample",
         "editor": None, "hid": {"keyboard": True, "mouse": False}},
        {"id": "external-only", "kind": ["groove", "dev"], "name": "External Installer",
         "author": "Another Maker", "repo": "another-maker/installer", "what": "Link only."},
        {"id": "evil", "name": "Evil", "repo": "example-maker/sample-fw", "pkg": "x", "size": 10,
         "sha256": "a" * 64, "release": "https://evil.example/example-maker/sample-fw/releases/tag/v1"},
    ],
}


# mutant.cloud's shape: one row per package, no licence block, tags, dates and the package's file name
MUTANT = {
    "updated": "2026-12-05", "hub": "https://mutant.cloud", "count": 3,
    "firmwares": [
        {"id": "mc-sample", "entry": "mc-sample", "kind": "synth", "tags": ["synth", "poly"], "primaryTag": "poly",
         "name": "Sample Synth", "added": "2026-10-09", "editor": "https://edit.example/sample/",
         "author": "example-maker", "repo": "example-maker/sample-fw", "what": "A test synth.", "version": "1.2.3",
         "pkg": ASSET, "file": "sample-fw-1.2.3.fwsc", "product": "FM-1_123", "size": len(FWSC), "sha256": SHA,
         "release": RELEASE, "chip": "any", "date": "2026-11-01"},
        {"id": "newer", "entry": "newer", "kind": "drums", "name": "Newer Drums", "author": "drummer",
         "repo": "drummer/newer", "what": "Only on mutant.cloud.", "version": "2.0", "file": "newer-2.0.fwsc",
         "pkg": "https://github.com/drummer/newer/releases/download/v2/newer-2.0.fwsc", "product": "FM-1_900",
         "size": 1000, "sha256": "b" * 64, "release": "https://github.com/drummer/newer/releases/tag/v2",
         "chip": "new", "date": "2026-12-01"},
        {"id": "smk-thing", "entry": "smk-thing", "kind": "synth", "name": "Keyboard Thing", "author": "k",
         "repo": "k/smk", "file": "smk.fwsc", "pkg": "https://github.com/k/smk/releases/download/v1/smk.fwsc",
         "product": "SMK-37 Pro_900", "size": 1000, "sha256": "c" * 64,
         "release": "https://github.com/k/smk/releases/tag/v1", "date": "2026-10-01"},
    ],
}


class Response(io.BytesIO):
    def __init__(self, data, url, headers=None):
        super().__init__(data)
        self._url, self.headers = url, headers or {}

    def geturl(self):
        return self._url


class Web:
    """A pretend internet: url -> bytes, counting what was asked for."""

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def __call__(self, request, timeout=0):
        url = request.full_url
        self.asked.append((url, dict(request.header_items())))
        if url not in self.pages:
            raise urllib.error.URLError("no such page")
        return Response(self.pages[url], url, {"ETag": '"e1"'})


def web(asset=FWSC, assets=None):
    api = "https://api.github.com/repos/example-maker/sample-fw/releases/tags/v1.2.3"
    listing = {"tag_name": "v1.2.3", "html_url": RELEASE, "assets": assets if assets is not None else [
        {"name": "sample-fw-1.2.3.fwsc", "browser_download_url": ASSET},
        {"name": "notes.txt", "browser_download_url": ASSET.replace(".fwsc", ".txt")}]}
    return Web({catalogue.URL: json.dumps(FEED).encode(), catalogue.MUTANT_URL: json.dumps(MUTANT).encode(),
                api: json.dumps(listing).encode(), ASSET: asset})


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.entries = catalogue.normalise(FEED)

    def test_normalise(self):
        sample, external, evil = self.entries
        self.assertTrue(sample["downloadable"])
        self.assertEqual(sample["kinds"], ["synth"])
        self.assertFalse(external["downloadable"])
        self.assertEqual(external["kinds"], ["groove", "dev"])
        self.assertFalse(evil["downloadable"])  # its release isn't on github.com
        self.assertIsNone(evil["release"])

    def test_extra_fields(self):
        sample, external, evil = self.entries
        self.assertEqual(sample["colour"], "#FF60BE")
        self.assertEqual(sample["tags"], ["synth", "vintage", "generative"])
        self.assertEqual(sample["base"], ["felucca"])
        self.assertEqual(sample["installs7"], 9)
        self.assertEqual(sample["added"], "2026-10-08")
        self.assertEqual((sample["play"], sample["editor"]), ("https://play.example/?fw=sample", None))
        self.assertEqual(sample["hid"], {"keyboard": True, "mouse": False})
        self.assertEqual(external["tags"], ["groovebox", "for developers"])
        self.assertEqual({k: evil[k] for k in catalogue.EXTRAS}, catalogue.EXTRAS)  # nothing said: the defaults
        self.assertEqual({k: external[k] for k in catalogue.EXTRAS if k != "tags"},
                         {k: v for k, v in catalogue.EXTRAS.items() if k != "tags"})

    def test_extra_fields_with_bad_values_fall_back(self):
        feed = json.loads(json.dumps(FEED))
        feed["firmwares"][0].update(color="#ff60b", installs7="9", base=["felucca", 3, "", None], added="8 Oct",
                                    play="http://play.example/", editor="javascript:alert(1)",
                                    hid={"keyboard": "yes", "mouse": 1}, kind=["other", "Synth", "synth", 4],
                                    vintage="true")
        sample = catalogue.normalise(feed)[0]
        self.assertIsNone(sample["colour"])
        self.assertIsNone(sample["installs7"])
        self.assertEqual(sample["base"], ["felucca"])
        self.assertEqual(sample["added"], "")
        self.assertEqual((sample["play"], sample["editor"]), (None, None))
        self.assertEqual(sample["hid"], {"keyboard": False, "mouse": False})
        self.assertEqual(sample["tags"], ["synth", "generative"])
        for bad in ("#GGGGGG", "FF60BE", "#ff60be0", 0xFF60BE, True):
            feed["firmwares"][0].update(color=bad)
            self.assertIsNone(catalogue.normalise(feed)[0]["colour"])
        for bad in (True, -1, 1.5, None):
            feed["firmwares"][0].update(installs7=bad)
            self.assertIsNone(catalogue.normalise(feed)[0]["installs7"])
        for bad in ("https://", "https://user:pw@evil.example/", "https://a b.example/", "ftp://x.example/", 7):
            feed["firmwares"][0].update(play=bad)
            self.assertIsNone(catalogue.normalise(feed)[0]["play"])

    def test_mutant_tags_put_the_primary_tag_first_and_stop_at_six(self):
        doc = json.loads(json.dumps(MUTANT))
        doc["firmwares"][1].update(tags=["a", "B", "c", "d", "e", "f", "g", "a", 5], primaryTag="G")
        mutant = catalogue.normalise(doc, "mutant")
        self.assertEqual(mutant[0]["tags"], ["poly", "synth"])
        self.assertEqual(mutant[1]["tags"], ["g", "a", "b", "c", "d", "e"])
        self.assertEqual(mutant[2]["tags"], [])  # no tags, and the Hub's kinds are not mutant.cloud's
        self.assertEqual((mutant[0]["added"], mutant[0]["editor"]), ("2026-10-09", "https://edit.example/sample/"))
        self.assertEqual((mutant[0]["colour"], mutant[0]["base"], mutant[0]["installs7"]), (None, [], None))

    def test_wrong_licence_is_refused(self):
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.normalise({"license": {"license": "other"}, "firmwares": []})

    def test_refresh_once_a_day(self):
        with tempfile.TemporaryDirectory() as d:
            path, pages, clock = Path(d) / "c.json", web(), [1000.0]
            cache, message = catalogue.refresh(path, pages, lambda: clock[0])
            self.assertEqual(len(cache["entries"]), 5)  # 3 from mutant.cloud, 2 more only on the Hub
            self.assertIn("mutant.cloud and The Firmware Hub", message)
            self.assertEqual(len(pages.asked), 2)  # both lists, once
            self.assertTrue(all("fm1-zero" in h["User-agent"] for _, h in pages.asked))
            clock[0] += 3600
            catalogue.refresh(path, pages, lambda: clock[0])
            self.assertEqual(len(pages.asked), 2)  # not asked again
            clock[0] += catalogue.DAY
            catalogue.refresh(path, pages, lambda: clock[0])
            self.assertEqual(len(pages.asked), 4)
            self.assertTrue(all(h["If-none-match"] == '"e1"' for _, h in pages.asked[2:]))

    def test_failed_refresh_keeps_the_list_and_still_waits_a_day(self):
        with tempfile.TemporaryDirectory() as d:
            path, clock = Path(d) / "c.json", [1000.0]
            catalogue.refresh(path, web(), lambda: clock[0])
            clock[0] += catalogue.DAY + 1
            down = Web({})
            cache, message = catalogue.refresh(path, down, lambda: clock[0])
            self.assertEqual(len(cache["entries"]), 5)
            self.assertIn("Kept", message)
            clock[0] += 60
            catalogue.refresh(path, down, lambda: clock[0])
            self.assertEqual(len(down.asked), 2)

    def test_one_list_down_keeps_its_last_copy(self):
        with tempfile.TemporaryDirectory() as d:
            path, clock = Path(d) / "c.json", [1000.0]
            catalogue.refresh(path, web(), lambda: clock[0])
            clock[0] += catalogue.DAY + 1
            only_hub = Web({catalogue.URL: json.dumps(FEED).encode()})
            cache, message = catalogue.refresh(path, only_hub, lambda: clock[0])
            self.assertEqual(len(cache["entries"]), 5)  # mutant.cloud's last copy is still there
            self.assertIn("Couldn't read mutant.cloud", message)

    def test_merge_keeps_the_hub_id_picture_and_installs(self):
        feed = json.loads(json.dumps(FEED))
        feed["firmwares"][0]["card"] = "fw/cards/sample.png"
        merged = catalogue.merge(catalogue.normalise(MUTANT, "mutant"), catalogue.normalise(feed))
        sample = [e for e in merged if e["sha256"] == SHA]
        self.assertEqual(len(sample), 1)  # in both lists, shown once
        sample = sample[0]
        self.assertEqual(sample["id"], "sample-fw")  # the Hub's id: favourites and saved packages still match
        self.assertEqual((sample["card"], sample["installs"]), ("fw/cards/sample.png", 123))
        self.assertEqual(sample["chip"], "new")  # mutant.cloud says "any": the Hub knows better
        self.assertEqual(sample["kinds"], ["synth", "poly"])
        self.assertEqual(sample["tags"], ["poly", "synth"])  # mutant.cloud's own tags
        self.assertEqual((sample["colour"], sample["installs7"], sample["base"]), ("#FF60BE", 9, ["felucca"]))
        self.assertEqual(sample["editor"], "https://edit.example/sample/")  # mutant.cloud's row keeps its own
        self.assertEqual(sample["asset"], "sample\\-fw\\-1\\.2\\.3\\.fwsc")  # exactly its file
        self.assertTrue(sample["downloadable"])
        self.assertEqual({e["id"] for e in merged}, {"sample-fw", "newer", "smk-thing", "external-only", "evil"})

    def test_merge_uses_the_hubs_tags_when_mutant_has_none(self):
        doc = json.loads(json.dumps(MUTANT))
        doc["firmwares"][0].update(tags=[], primaryTag=None)
        merged = catalogue.merge(catalogue.normalise(doc, "mutant"), self.entries)
        sample = [e for e in merged if e["id"] == "sample-fw"][0]
        self.assertEqual(sample["tags"], ["synth", "vintage", "generative"])
        newer = [e for e in merged if e["id"] == "newer"][0]  # not on the Hub: the defaults
        self.assertEqual((newer["colour"], newer["installs7"], newer["base"]), (None, None, []))

    def test_mutant_list_needs_no_licence_but_the_hub_does(self):
        self.assertEqual(len(catalogue.normalise(MUTANT, "mutant")), 3)
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.normalise(MUTANT, "hub")

    def test_mutant_download_picks_its_own_file_from_a_release_with_two(self):
        sample = catalogue.normalise(MUTANT, "mutant")[0]
        two = [{"name": "sample-fw-1.2.3.fwsc", "browser_download_url": ASSET},
               {"name": "sample-fw-usb-1.2.3.fwsc", "browser_download_url": ASSET.replace("fw-1", "fw-usb-1")}]
        self.assertEqual(catalogue.asset_url(sample, web(assets=two)), ASSET)

    def test_newest_sort_and_device_filter(self):
        entries = catalogue.merge(catalogue.normalise(MUTANT, "mutant"), catalogue.normalise(FEED))
        newest = [e["id"] for e in catalogue.view(entries, sort="newest", device="fm1")]
        self.assertEqual(newest[:2], ["newer", "sample-fw"])
        self.assertNotIn("smk-thing", newest)
        self.assertEqual([e["id"] for e in catalogue.view(entries, device="keyboard")], ["smk-thing"])

    def test_several_packages_of_one_firmware_say_which(self):
        doc = json.loads(json.dumps(MUTANT))
        twin = dict(doc["firmwares"][1], id="newer-usb", file="newer-usb-2.0.fwsc", sha256="d" * 64)
        doc["firmwares"].append(twin)
        names = sorted(e["name"] for e in catalogue.merge(catalogue.normalise(doc, "mutant"), []) if e["entry"] == "newer")
        self.assertEqual(names, ["Newer Drums (newer-2.0)", "Newer Drums (newer-usb-2.0)"])

    def test_download_comes_from_the_maker_and_matches(self):
        pages = web()
        self.assertEqual(catalogue.download(self.entries[0], pages), FWSC)
        self.assertTrue(all("thefirmwarehub" not in url for url, _ in pages.asked))

    def test_download_with_wrong_bytes_is_refused(self):
        bad = bytearray(FWSC)
        bad[100] ^= 1
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.download(self.entries[0], web(bytes(bad)))
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.download(self.entries[0], web(FWSC + b"x"))

    def test_asset_elsewhere_is_refused(self):
        elsewhere = [{"name": "sample-fw-1.2.3.fwsc",
                      "browser_download_url": "https://evil.example/sample-fw-1.2.3.fwsc"}]
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.asset_url(self.entries[0], web(assets=elsewhere))

    def test_external_only_is_not_downloadable(self):
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.download(self.entries[1], web())

    def test_view(self):
        names = [e["id"] for e in catalogue.view(self.entries)]
        self.assertEqual(names[0], "sample-fw")  # the most installs first
        self.assertEqual([e["id"] for e in catalogue.view(self.entries, search="groove")], ["external-only"])
        self.assertEqual([e["id"] for e in catalogue.view(self.entries, favourites={"evil"})][0], "evil")
        self.assertEqual([e["id"] for e in catalogue.view(self.entries, kind="synth")], ["sample-fw"])

    def test_card_path_is_kept_only_if_it_is_a_hub_card(self):
        feed = json.loads(json.dumps(FEED))
        feed["firmwares"][0]["card"] = "fw/cards/sample-fw-a1b2c3.w640.webp"
        feed["firmwares"][1]["card"] = "https://evil.example/x.png"
        feed["firmwares"][2]["card"] = "../../etc/passwd"
        self.assertEqual([e["card"] for e in catalogue.normalise(feed)],
                         ["fw/cards/sample-fw-a1b2c3.w640.webp", None, None])

    def test_card_comes_from_the_hub_only(self):
        entry = dict(self.entries[0], card="fw/cards/a.png")
        pages = Web({"https://thefirmwarehub.com/fw/cards/a.png": b"PNGDATA"})
        self.assertEqual(catalogue.card(entry, pages), b"PNGDATA")
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.card(dict(entry, card="//evil.example/a.png"), pages)
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.card(dict(entry, card=None), pages)

    def test_old_cache_without_pictures_is_read_in_full_again(self):
        with tempfile.TemporaryDirectory() as d:
            path, clock = Path(d) / "c.json", [catalogue.DAY * 3]
            path.write_text(json.dumps({"schema": 1, "entries": self.entries, "triedAt": 0, "etag": '"old"'}))
            pages = web()
            cache, _ = catalogue.refresh(path, pages, lambda: clock[0])
            self.assertTrue(all("If-none-match" not in h for _, h in pages.asked))
            self.assertEqual(cache["schema"], catalogue.SCHEMA)

    def test_schema_3_and_4_caches_get_the_new_fields_and_still_wait_a_day(self):
        for schema in (3, 4):
            with self.subTest(schema=schema):
                with tempfile.TemporaryDirectory() as d:
                    path, clock = Path(d) / "c.json", [catalogue.DAY * 3]
                    old = [{k: v for k, v in e.items() if k not in catalogue.EXTRAS} for e in self.entries]
                    mutant = [{k: v for k, v in e.items() if k not in catalogue.EXTRAS}
                              for e in catalogue.normalise(MUTANT, "mutant")]
                    path.write_text(json.dumps({"schema": schema, "entries": old, "sources": {"hub": old, "mutant": mutant},
                                                "etags": {"hub": '"e0"', "mutant": '"e0"'}, "triedAt": clock[0] - 3600,
                                                "tried": {"hub": clock[0] - 3600, "mutant": clock[0] - 2 * catalogue.DAY}}))
                    cache = catalogue.read_cache(path)
                    self.assertTrue(all(set(catalogue.EXTRAS) <= set(e) for e in cache["entries"] + cache["sources"]["hub"]))
                    pages = web()
                    cache, _ = catalogue.refresh(path, pages, lambda: clock[0])
                    self.assertEqual([url for url, _ in pages.asked], [catalogue.MUTANT_URL])  # the Hub waits its day
                    self.assertTrue(all("If-none-match" not in h for _, h in pages.asked))  # read in full
                    self.assertEqual(cache["schema"], catalogue.SCHEMA)
                    self.assertTrue(all(set(catalogue.EXTRAS) <= set(e) for e in cache["entries"]))
                    clock[0] += catalogue.DAY
                    catalogue.refresh(path, pages, lambda: clock[0])
                    self.assertEqual([url for url, _ in pages.asked][1:], [catalogue.MUTANT_URL, catalogue.URL])
                    self.assertTrue(all("If-none-match" not in h for _, h in pages.asked[2:]))  # the Hub's old ETag is gone
                    self.assertEqual(pages.asked[1][1].get("If-none-match"), '"e1"')

    def test_schema_4_cache_keeps_both_lists_and_their_days(self):
        with tempfile.TemporaryDirectory() as d:
            path, clock = Path(d) / "c.json", [catalogue.DAY * 3]
            mutant = catalogue.normalise(MUTANT, "mutant")
            path.write_text(json.dumps({"schema": 4, "entries": mutant + self.entries,
                                        "sources": {"hub": self.entries, "mutant": mutant}, "triedAt": clock[0] - 60,
                                        "tried": {"hub": clock[0] - 2 * catalogue.DAY, "mutant": clock[0] - 60}}))
            pages = web()
            cache, _ = catalogue.refresh(path, pages, lambda: clock[0])
            self.assertEqual([url for url, _ in pages.asked], [catalogue.URL])  # mutant.cloud was read a minute ago
            self.assertEqual(len(cache["sources"]["mutant"]), len(mutant))  # and its list is kept, not taken as the Hub's

    def test_upgrade_reads_mutant_now_but_not_the_hub_twice_in_a_day(self):
        with tempfile.TemporaryDirectory() as d:
            path, clock = Path(d) / "c.json", [catalogue.DAY * 3]
            path.write_text(json.dumps({"schema": 2, "entries": self.entries, "triedAt": clock[0] - 3600}))
            pages = web()
            cache, _ = catalogue.refresh(path, pages, lambda: clock[0])
            self.assertEqual([url for url, _ in pages.asked], [catalogue.MUTANT_URL])  # the Hub waits its day
            self.assertEqual(len(cache["entries"]), 5)  # the Hub's last copy, merged in
            clock[0] += catalogue.DAY - 3000
            catalogue.refresh(path, pages, lambda: clock[0])
            self.assertEqual([url for url, _ in pages.asked][1:], [catalogue.URL])  # now the Hub's day is up

    def test_mutant_package_address_must_be_the_makers_own_github(self):
        ok = catalogue.maker_download_ok
        repo = "drummer/newer"
        self.assertTrue(ok("https://github.com/drummer/newer/releases/download/v2/newer-2.0.fwsc", repo, "newer-2.0.fwsc"))
        self.assertTrue(ok("https://github.com/drummer/other/releases/download/v2/newer-2.0.fwsc", repo, "newer-2.0.fwsc"))
        self.assertFalse(ok("https://github.com/someone/newer/releases/download/v2/newer-2.0.fwsc", repo, "newer-2.0.fwsc"))
        self.assertFalse(ok("https://drummer.github.io/newer/newer-2.0.fwsc", repo, "newer-2.0.fwsc"))
        self.assertFalse(ok("https://github.com/drummer/newer/releases/download/v2/x.fwsc", repo, "newer-2.0.fwsc"))
        self.assertFalse(ok("https://github.com/drummer/newer/raw/main/newer-2.0.fwsc", repo, "newer-2.0.fwsc"))
        newer = catalogue.normalise(MUTANT, "mutant")[1]
        self.assertTrue(newer["downloadable"])
        self.assertEqual(catalogue.asset_url(newer, Web({})), MUTANT["firmwares"][1]["pkg"])  # no API call needed
        doc = json.loads(json.dumps(MUTANT))
        doc["firmwares"][1]["pkg"] = "https://evil.example/newer-2.0.fwsc"
        self.assertFalse(catalogue.normalise(doc, "mutant")[1]["downloadable"])

    def test_a_fork_with_the_same_file_does_not_take_the_hubs_firmware(self):
        doc = json.loads(json.dumps(MUTANT))
        fork = dict(doc["firmwares"][0], id="fork", entry="fork", name="Fork", repo="forker/sample-fw",
                    pkg="https://github.com/forker/sample-fw/releases/download/v1/sample-fw-1.2.3.fwsc")
        doc["firmwares"].insert(0, fork)
        merged = {e["id"]: e for e in catalogue.merge(catalogue.normalise(doc, "mutant"), self.entries)}
        self.assertEqual(merged["sample-fw"]["name"], "Sample Synth")
        self.assertEqual(merged["fork"]["installs"], None)


class StoreTests(unittest.TestCase):
    def test_packages_backups_and_state(self):
        with tempfile.TemporaryDirectory() as d:
            s = store.Store(Path(d))
            entry = catalogue.normalise(FEED)[0]
            saved = s.add_package(entry, FWSC)
            self.assertEqual(saved.meta["product"], "FM-1_123")
            self.assertEqual(s.package_for(entry).path, saved.path)
            self.assertEqual(pkg.load(saved.path).sha256, SHA)
            with self.assertRaises(pkg.PackageError):
                s.add_package(dict(entry, product="SMK-37 Elite_016"), FWSC)
            with self.assertRaises(pkg.PackageError):
                s.add_package(entry, FWSC[:-10])
            backup = s.add_backup(_noise(0x100000, 2), {"uid": "AB"})
            self.assertEqual([b.name for b in s.backups()], [backup.name])
            with self.assertRaises(ValueError):
                s.add_backup(b"short", {})
            self.assertTrue(s.toggle_favourite("sample-fw"))
            s.note("Installed Sample Synth", history=True)
            again = store.Store(Path(d))
            self.assertEqual(again.favourites, {"sample-fw"})
            self.assertEqual(again.state["history"][0]["what"], "Installed Sample Synth")
            s.delete(backup)
            self.assertEqual(s.backups(), [])


if __name__ == "__main__":
    unittest.main()


def _png(w, h, colour=(200, 40, 40, 255)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (w, h), colour).save(buf, "PNG")
    return buf.getvalue()


class MakerPictureTests(unittest.TestCase):
    """mutant.cloud's "image": the maker's own picture, for firmwares the Hub has no card for."""

    REPO = "example-maker/sample-fw"
    RAW = "https://raw.githubusercontent.com/example-maker/sample-fw/HEAD/assets/logo.png"

    def test_only_the_makers_own_github_or_mutants_screenshot(self):
        ok = catalogue.image_url_ok
        self.assertTrue(ok(self.RAW, self.REPO))
        self.assertTrue(ok("https://raw.githubusercontent.com/Example-Maker/other-repo/main/a.jpg", self.REPO))
        self.assertTrue(ok("https://github.com/example-maker/sample-fw/raw/main/docs/shot.webp", self.REPO))
        self.assertTrue(ok("https://mutant.cloud/shots/sample.png?v=b7f13f24", self.REPO))
        for bad in ("http://raw.githubusercontent.com/example-maker/sample-fw/HEAD/a.png",  # not https
                    "https://raw.githubusercontent.com/someone-else/sample-fw/HEAD/a.png",  # another account
                    "https://raw.githubusercontent.com/example-maker/sample-fw/HEAD/a.svg",  # not a picture file
                    "https://raw.githubusercontent.com/example-maker/sample-fw/HEAD/a.png?raw=1",
                    "https://raw.githubusercontent.com/example-maker/sample-fw/HEAD/../x/a.png",
                    "https://user@raw.githubusercontent.com/example-maker/sample-fw/HEAD/a.png",
                    "https://raw.githubusercontent.com:8443/example-maker/sample-fw/HEAD/a.png",
                    "https://github.com/example-maker/sample-fw/blob/main/a.png",
                    "https://example-maker.github.io/sample-fw/a.png", "https://img.youtube.com/vi/x/0.jpg",
                    "https://mutant.cloud/shots/a.png?v=1&x=2", "https://mutant.cloud/other/a.png", "", None):
            self.assertFalse(ok(bad, self.REPO), bad)
        self.assertFalse(ok(self.RAW, None))  # no repository, so no owner to check against

    def test_normalise_keeps_the_image_from_mutant_only(self):
        doc = json.loads(json.dumps(MUTANT))
        doc["firmwares"][0]["image"] = self.RAW
        doc["firmwares"][1]["image"] = "https://evil.example/a.png"
        got = catalogue.normalise(doc, "mutant")
        self.assertEqual([e["image"] for e in got[:2]], [self.RAW, None])
        hub = json.loads(json.dumps(FEED))
        hub["firmwares"][0]["image"] = self.RAW
        self.assertIsNone(catalogue.normalise(hub)[0]["image"])  # the Hub's list has no "image"
        merged = catalogue.merge(got, catalogue.normalise(FEED))
        self.assertEqual(merged[0]["image"], self.RAW)  # kept when the row is matched to the Hub's firmware

    def test_the_hub_card_first_then_the_makers_picture(self):
        entry = {"id": "x", "repo": self.REPO, "card": "fw/cards/a.png", "image": self.RAW}
        pages = Web({"https://thefirmwarehub.com/fw/cards/a.png": b"HUB", self.RAW: b"MAKER"})
        self.assertEqual(catalogue.card(entry, pages), b"HUB")
        self.assertEqual(catalogue.card(dict(entry, card=None), pages), b"MAKER")
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.card(dict(entry, card=None, image="https://evil.example/a.png"), pages)
        self.assertEqual(len(pages.asked), 2)  # the bad one was never asked for

    def test_a_makers_picture_is_capped_and_must_stay_on_their_account(self):
        entry = {"id": "x", "repo": self.REPO, "card": None, "image": self.RAW}
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.card(entry, Web({self.RAW: b"x" * (catalogue.MAX_IMAGE + 1)}))
        big = lambda request, timeout=0: Response(b"x", request.full_url, {"Content-Length": str(10 ** 9)})
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.card(entry, big)  # said to be too big: not read at all
        away = lambda request, timeout=0: Response(b"x", "https://evil.example/a.png")
        with self.assertRaises(catalogue.CatalogueError):
            catalogue.card(entry, away)  # sent on somewhere else


class StorePictureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = store.Store(Path(self.tmp.name))
        self.entry = {"id": "fw-1", "card": None, "repo": "a/b",
                      "image": "https://raw.githubusercontent.com/a/b/HEAD/logo.png"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_kept_small_never_full_size(self):
        from PIL import Image

        got = self.s.card(self.entry, lambda e: _png(3000, 1500))
        img = Image.open(io.BytesIO(got))
        self.assertEqual(img.format, "PNG")
        self.assertLessEqual(img.size[0], store.PICTURE_SIZE[0])
        self.assertLessEqual(img.size[1], store.PICTURE_SIZE[1])
        self.assertEqual(img.size, (480, 240))  # the same shape
        self.assertEqual(self.s.card_path(self.entry).read_bytes(), got)  # only the small one is kept
        self.assertEqual(self.s.card(self.entry, lambda e: self.fail("fetched twice")), got)

    def test_a_new_picture_address_is_fetched_again(self):
        mutant = dict(self.entry, image="https://mutant.cloud/shots/fw-1.png?v=aa11")
        first = self.s.card(mutant, lambda e: _png(10, 10))
        self.assertEqual(self.s.card(mutant, lambda e: self.fail("fetched twice")), first)
        for image in ("https://mutant.cloud/shots/fw-1.png?v=bb22",  # mutant.cloud's new version
                      "https://raw.githubusercontent.com/a/b/v2/logo.png"):  # another ref, the same file name
            asked = []
            self.s.card(dict(self.entry, image=image), lambda e: asked.append(1) or _png(20, 20))
            self.assertEqual(asked, [1])

    def test_a_card_kept_before_the_upgrade_is_made_small_not_fetched(self):
        hub = dict(self.entry, card="https://thefirmwarehub.com/cards/fw-1.png", image=None)
        old = self.s.cards_dir / store._safe("fw-1-fw-1.png")
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_bytes(_png(1200, 900))
        got = self.s.card(hub, lambda e: self.fail("fetched again"))
        from PIL import Image

        self.assertEqual(Image.open(io.BytesIO(got)).size, (480, 360))
        self.assertFalse(old.exists())  # the full-size file is gone
        self.assertEqual(self.s.card_path(hub).read_bytes(), got)

    def test_not_a_picture_or_too_many_pixels(self):
        with self.assertRaises(catalogue.CatalogueError):
            store.small_picture(b"<html>not found</html>")
        from PIL import Image

        buf = io.BytesIO()
        Image.new("1", (10000, 10000)).save(buf, "PNG")  # small file, huge picture
        with self.assertRaises(catalogue.CatalogueError):
            store.small_picture(buf.getvalue())

    def test_a_miss_waits_longer_each_time(self):
        clock = [1000.0]
        asked = []

        def broken(e):
            asked.append(1)
            raise catalogue.CatalogueError("429")

        for _ in range(3):
            with self.assertRaises(catalogue.CatalogueError):
                self.s.card(self.entry, broken, now=lambda: clock[0])
        self.assertEqual(len(asked), 1)  # asked once; then it waits
        clock[0] += store.RETRY_FIRST + 1
        with self.assertRaises(catalogue.CatalogueError):
            self.s.card(self.entry, broken, now=lambda: clock[0])
        self.assertEqual(len(asked), 2)
        clock[0] += store.RETRY_FIRST + 1  # the second wait is twice as long: not yet
        with self.assertRaises(catalogue.CatalogueError):
            self.s.card(self.entry, broken, now=lambda: clock[0])
        self.assertEqual(len(asked), 2)
        clock[0] += store.RETRY_FIRST
        got = self.s.card(self.entry, lambda e: _png(10, 10), now=lambda: clock[0])
        self.assertTrue(got.startswith(b"\x89PNG"))
        self.assertNotIn(self.s.card_path(self.entry).name, self.s._misses())  # a success forgets the misses
