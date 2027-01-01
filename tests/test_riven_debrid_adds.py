"""Pacing of debrid adds, and how Real-Debrid's answers are understood."""

import importlib.util
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from utils.riven_patches.apply import FILES

try:
    import loguru  # noqa: F401
except ImportError:
    sys.modules["loguru"] = types.SimpleNamespace(logger=mock.MagicMock())

DOWNLOADERS = "program.services.downloaders"


class HttpError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.response = types.SimpleNamespace(status_code=status)


class FakeApi:
    """Answers addMagnet from a list: a torrent id, or an HTTP status to raise."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.magnets = []
        self.deleted = []
        self.timeouts = []
        self.request_handler = self

    def execute(self, method, endpoint, data=None, timeout=30):
        if method == "DELETE":
            self.deleted.append(endpoint.rsplit("/", 1)[1])
            return {}
        self.magnets.append(data["magnet"])
        self.timeouts.append(timeout)
        answer = self.answers.pop(0)
        if isinstance(answer, int):
            # Riven's handler wraps the original error.
            raise RuntimeError("Request failed") from HttpError(answer)
        return {"id": answer}


class DebridAddTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        method = types.SimpleNamespace(POST="POST", GET="GET", DELETE="DELETE")
        stubs = {
            name: types.ModuleType(name)
            for name in ("program", "program.services", DOWNLOADERS, "sqlalchemy")
        }
        stubs["sqlalchemy"].select = mock.MagicMock()
        stubs["program.utils"] = types.SimpleNamespace(data_dir_path=Path(self.temp.name))
        stubs["program.utils.request"] = types.SimpleNamespace(HttpMethod=method)
        patcher = mock.patch.dict(sys.modules, stubs)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.pacing = self.load("pacing")
        self.refusal = self.load("refusal")
        self.adds = self.load("realdebrid_adds")
        self.now = 1000.0
        self.pacing.time = types.SimpleNamespace(
            monotonic=lambda: self.now, sleep=self.sleep
        )
        self.adds.release_name = lambda infohash: "Film 2020 1080p BluRay x265"

    def load(self, name):
        path = FILES / "program/services/downloaders" / f"{name}.py"
        spec = importlib.util.spec_from_file_location(f"{DOWNLOADERS}.{name}", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module

    def sleep(self, seconds):
        self.now += seconds

    def item(self, days_old, **extra):
        requested = datetime.now() - timedelta(days=days_old)
        return types.SimpleNamespace(type="movie", requested_at=requested, **extra)

    def take(self, count):
        for _ in range(count):
            self.pacing.take_turn()

    # -- pacing --------------------------------------------------------------

    def test_adds_are_spaced_out(self):
        self.take(3)
        self.assertEqual(self.now, 1000 + 2 * self.pacing.GAP)

    def test_only_the_backlog_has_an_hourly_limit(self):
        self.pacing.GAP = 1
        self.pacing.prioritise(self.item(200))
        self.take(self.pacing.BACKLOG_PER_HOUR)
        with self.assertRaises(self.pacing.DebridRefused):
            self.pacing.take_turn()

        self.pacing.prioritise(self.item(1))
        self.take(500)

        self.pacing.prioritise(self.item(200))
        with self.assertRaises(self.pacing.DebridRefused):
            self.pacing.take_turn()
        self.now += self.pacing.HOUR
        self.pacing.take_turn()

    def test_a_new_request_comes_back_as_soon_as_a_pause_ends(self):
        self.pacing.prioritise(self.item(1))
        self.refusal.refused("Real-Debrid is not answering properly (502)")
        wait = self.pacing.retry_at() - datetime.now()
        self.assertLess(wait, timedelta(minutes=11))

    def test_an_episode_is_as_recent_as_its_show(self):
        show = self.item(1)
        season = types.SimpleNamespace(type="season", parent=show, requested_at=None)
        episode = types.SimpleNamespace(type="episode", parent=season, requested_at=None)
        self.assertTrue(self.pacing.is_recent(episode))
        show.requested_at -= timedelta(days=30)
        self.assertFalse(self.pacing.is_recent(episode))
        self.assertFalse(self.pacing.is_recent(None))

    def test_one_refusal_stops_every_item(self):
        self.refusal.refused("Invalid response from AllDebrid MAGNET_TOO_MANY")
        self.assertTrue(self.refusal.is_refusing())
        with self.assertRaises(self.pacing.DebridRefused):
            self.pacing.take_turn()
        self.now += self.refusal.PAUSE + 1
        self.pacing.take_turn()

    # -- Real-Debrid -----------------------------------------------------------

    def test_sends_the_release_name_unchanged(self):
        api = FakeApi("ID1")
        self.assertEqual(self.adds.add_magnet(api, "ABC"), "ID1")
        self.assertEqual(
            api.magnets,
            ["magnet:?xt=urn:btih:abc&dn=Film%202020%201080p%20BluRay%20x265"],
        )

    def test_waits_out_the_search_for_an_unknown_torrent(self):
        api = FakeApi("id1")
        self.adds.add_magnet(api, "AB")
        self.assertGreater(api.timeouts[0], 60)

    def test_a_checked_torrent_is_not_added_twice(self):
        api = FakeApi("ID1", "ID2", "ID3")
        self.adds.add_magnet(api, "ABC")
        self.assertTrue(self.adds.keep_checked("ABC", "ID1", True))
        self.assertEqual(self.adds.add_magnet(api, "abc"), "ID1")
        self.assertEqual(self.adds.add_magnet(api, "abc"), "ID2")
        self.assertFalse(self.adds.keep_checked("ABC", "ID2", False))
        self.assertEqual(self.adds.add_magnet(api, "abc"), "ID3")

    def test_does_not_ask_about_names_that_are_always_blocked(self):
        for name in ("A.1080p.WEB-DL.x", "A.webrip.x", "A.BluRay.x264-B"):
            self.adds.release_name = lambda infohash, name=name: name
            api = FakeApi()
            with self.assertRaises(self.adds.ReleaseBlocked):
                self.adds.add_magnet(api, "abc")
            self.assertEqual(api.magnets, [])
        self.assertFalse(self.adds.name_is_blocked("A 1080p BluRay x265 B"))

    def test_a_blocked_release_is_a_verdict_on_that_release_only(self):
        api = FakeApi(451, 451, "CONTROL", "ID2")
        for infohash in ("a", "b"):
            with self.assertRaises(self.adds.ReleaseBlocked):
                self.adds.add_magnet(api, infohash)
        self.assertEqual(api.deleted, ["CONTROL"])
        self.assertEqual(self.adds.add_magnet(api, "c"), "ID2")
        self.assertFalse(self.refusal.is_refusing())

    def test_an_account_on_hold_blames_no_release(self):
        api = FakeApi(451, 451, 451)
        with self.assertRaises(self.adds.ReleaseBlocked):
            self.adds.add_magnet(api, "a")
        with self.assertRaises(self.pacing.DebridRefused):
            self.adds.add_magnet(api, "b")
        self.assertTrue(self.refusal.is_refusing())
        with self.assertRaises(self.pacing.DebridRefused):
            self.adds.add_magnet(api, "c")
        self.assertEqual(len(api.magnets), 3)

    def test_service_trouble_blames_no_release(self):
        for status in (401, 403, 429, 502, 503):
            self.now += self.pacing.HOUR
            with self.assertRaises(self.pacing.DebridRefused):
                self.adds.add_magnet(FakeApi(status), "a")

    def test_finds_the_link_of_the_file_riven_wants(self):
        info = {
            "status": "downloaded",
            "files": [
                {"path": "/a/readme.txt", "selected": 0},
                {"path": "/a/E01.mkv", "selected": 1},
                {"path": "/a/E02.mkv", "selected": 1},
            ],
            "links": ["one", "two"],
        }
        asked = []

        def execute(method, endpoint, data=None):
            if method == "GET":
                return info
            asked.append(data["link"])
            return {"download": "url"}

        api = types.SimpleNamespace(
            request_handler=types.SimpleNamespace(execute=execute)
        )
        self.assertEqual(self.adds.file_url(api, "ID", "E02.mkv"), "url")
        self.assertEqual(asked, ["two"])
        info["links"] = ["archive"]
        self.assertIsNone(self.adds.file_url(api, "ID", "E02.mkv"))

    def test_a_torrent_with_a_program_is_a_fake(self):
        files = {1: {"filename": "Film.2026.1080p.EXE"}, 2: {"filename": "readme.mkv"}}
        self.assertTrue(self.adds.is_fake(files))
        self.assertFalse(self.adds.is_fake({1: {"filename": "Film.exe.mkv"}}))

    # -- searching -------------------------------------------------------------

    def servable(self, **enabled):
        services = types.SimpleNamespace(**{
            name: types.SimpleNamespace(enabled=enabled.get(name, False))
            for name in ("real_debrid", "all_debrid", "torbox")
        })
        manager = types.SimpleNamespace(
            settings=types.SimpleNamespace(downloaders=services)
        )
        sys.modules["program.settings"] = types.ModuleType("program.settings")
        sys.modules["program.settings.manager"] = types.SimpleNamespace(
            settings_manager=manager
        )
        scrapers = "program.services.scrapers"
        sys.modules[scrapers] = types.ModuleType(scrapers)
        for name in ("language", "servable"):
            path = FILES / "program/services/scrapers" / f"{name}.py"
            spec = importlib.util.spec_from_file_location(f"{scrapers}.{name}", path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
        return module

    @staticmethod
    def listed(filename=None):
        hints = types.SimpleNamespace(**({"filename": filename} if filename else {}))
        return types.SimpleNamespace(behaviorHints=hints)

    def test_the_file_name_can_block_a_release_its_title_does_not(self):
        servable = self.servable(real_debrid=True)
        blocked = self.listed("Show.S01E08.1080p.WEB.H264-GRP.mkv")
        self.assertTrue(servable.is_unservable(blocked, "Show S01E08 1080p WEB H264-GRP"))
        self.assertTrue(servable.is_unservable(self.listed(), "Film 2020 WEB-DL"))
        self.assertTrue(servable.is_unservable(types.SimpleNamespace(), "Film WEBRip"))
        self.assertFalse(servable.is_unservable(self.listed("Film.x265.mkv"), "Film x265"))

    def test_other_services_still_get_every_release(self):
        for services in ({"all_debrid": True}, {"real_debrid": True, "all_debrid": True}):
            servable = self.servable(**services)
            self.assertFalse(servable.is_unservable(self.listed("A.WEB-DL.mkv"), "A WEB-DL"))

    def test_reads_comet_listings(self):
        title = self.servable(real_debrid=True).comet_title(
            "\N{PAGE FACING UP} Film.2007.1080p.mkv\n46 GB\n\U0001F1EB\U0001F1F7"
        )
        self.assertEqual(title, "Film.2007.1080p.mkv")
        self.assertEqual(title.flags, {"fr"})

    def test_a_file_name_never_replaces_the_release_title(self):
        servable = self.servable(real_debrid=True)
        file_name = servable.comet_title("readme.mkv")
        for order in (["Film 2026", file_name], [file_name, "Film 2026"]):
            results = {}
            for title in order:
                servable.merge_results(results, {"abc": title})
            self.assertEqual(results, {"abc": "Film 2026"})


if __name__ == "__main__":
    unittest.main()
