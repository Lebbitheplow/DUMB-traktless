"""Behaviour of the modules the Riven patch set copies in.

They run inside Riven's own virtualenv, so they are loaded here by path with
loguru stubbed when it is not installed.
"""

import importlib.util
import os
import sys
import tempfile
import threading
import types
import unittest
from concurrent import futures
from pathlib import Path
from unittest import mock

from utils.riven_patches.apply import FILES

HOUR = 3600


try:
    import loguru  # noqa: F401
except ImportError:
    sys.modules["loguru"] = types.SimpleNamespace(logger=mock.MagicMock())


def load(relative: str, package: str = "services"):
    path = FILES / "program" / package / relative
    name = f"riven_payload_{path.stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses looks its module up by name.
    spec.loader.exec_module(module)
    return module


language = load("scrapers/language.py")
health = load("link_health.py")
audio = load("downloaders/audio.py")
lanes = load("lanes.py", "managers")


def band(title, languages=(), flags="", dubbed=False):
    flagged = language.FlaggedTitle(title, language.parse_flags(flags))
    return language.language_band(flagged, languages, dubbed)


class LanguageBandTests(unittest.TestCase):
    def test_parses_torrentio_flags(self):
        self.assertEqual(language.parse_flags("a\n🇬🇧 / 🇷🇺 / 🇺🇦"), {"gb", "ru", "ua"})
        self.assertEqual(language.parse_flags("no flags"), frozenset())

    def test_clean_release(self):
        self.assertEqual(band("Shelter.2026.1080p.WEB-DL.H264-GRP"), 0)
        self.assertEqual(band("Shelter.2026.1080p.WEB-DL", ["en"], "🇬🇧"), 0)
        self.assertEqual(band("Shelter 2026 1080p Multi Subs"), 0)

    def test_foreign_audio_alongside_english(self):
        self.assertEqual(band("Hypnotic.2023.iTA-ENG.1080p", ["en", "it"]), 1)
        self.assertEqual(band("The.Ledge.2022.MULTi.1080p", [], "🇫🇷"), 1)
        # Nothing in the name gives this one away; only the flags do.
        self.assertEqual(band("Creep.2.2017.1080p.WEB-DL", [], "🇬🇧 / 🇷🇺"), 1)

    def test_foreign_market_title_or_group(self):
        aliases = {"it": ["Oceania 2"], "us": ["Moana Two"], "es": ["Moana 2"]}
        foreign = language.is_foreign_title
        self.assertTrue(foreign("Oceania 2", "Moana 2", aliases))
        self.assertFalse(foreign("Moana 2", "Moana 2", aliases))
        self.assertFalse(foreign("Moana Two", "Moana 2", aliases))
        self.assertFalse(foreign("Something Else", "Moana 2", None))
        self.assertEqual(language.language_band("Oceania.2.2024.1080p", foreign_title=True), 1)
        self.assertEqual(band("Obsession.2025.1080p.WEB-DL.H.264-FHC.mkv"), 1)

    def test_no_sign_of_english(self):
        self.assertEqual(band("Madame.Web.2024.FRENCH.HDRip", ["fr"], "🇫🇷"), 2)
        self.assertEqual(band("Чёрный Адам (2022) WEB-DL 1080p", ["ru"]), 2)

    def test_order_survives_being_stored_as_a_rank(self):
        def stream(name, rank):
            return types.SimpleNamespace(name=name, rank=rank)

        # The extremes RTN gives in practice must not blur one band into another.
        streams = [
            stream("foreign", 8450 - 2 * language.BAND_PENALTY),
            stream("mixed", 8450 - language.BAND_PENALTY),
            stream("clean-first", -10000),
            stream("clean-second", 8450),
        ]
        self.assertEqual(
            [s.name for s in language.preferred_order(streams)],
            ["clean-first", "clean-second", "mixed", "foreign"],
        )

    def test_language_comes_from_the_show_and_failed_lookups_are_retried(self):
        show = types.SimpleNamespace(type="show", language=None, imdb_id="tt9", parent=None)
        season = types.SimpleNamespace(type="season", language=None, parent=show)
        episode = types.SimpleNamespace(type="episode", language=None, parent=season)
        with mock.patch.object(language, "_lookup_language", side_effect=[None, "en"]) as lookup:
            self.assertIsNone(language.original_language(episode))
            self.assertEqual(language.original_language(episode), "en")
            self.assertEqual(language.original_language(episode), "en")
        self.assertEqual(lookup.call_count, 2)
        self.assertEqual(show.language, "en")


class AudioTests(unittest.TestCase):
    def judge(self, *tracks, wanted=("en",)):
        return audio.judge(list(tracks), wanted)

    def test_verdicts(self):
        self.assertEqual(self.judge(("eng", True)), "good")
        self.assertEqual(self.judge(("rus", False), ("en-US", True)), "good")
        self.assertEqual(self.judge(("rus", True), ("eng", False)), "mixed")
        # With no default set, players start with the first track.
        self.assertEqual(self.judge(("ita", False), ("eng", False)), "mixed")
        self.assertEqual(self.judge(("rus", True), ("ukr", False)), "wrong")

    def test_unlabelled_audio_is_not_rejected(self):
        self.assertEqual(self.judge(), "unknown")
        self.assertEqual(self.judge(("und", True)), "unknown")
        self.assertEqual(self.judge((None, True), ("rus", False)), "unknown")
        self.assertEqual(self.judge(("rus", True), (None, False)), "mixed")

    def test_unlabelled_default_beside_the_right_language_is_a_likely_dub(self):
        tracks = [(None, True), (None, False), ("tur", False)]
        self.assertEqual(audio.judge(tracks, {"tr", "en"}), "mixed")

    def test_foreign_titles_accept_their_own_language_or_english(self):
        korean = {audio.normalise_language("ko"), "en"}
        self.assertEqual(self.judge(("kor", True), wanted=korean), "good")
        self.assertEqual(self.judge(("eng", True), wanted=korean), "good")
        self.assertEqual(self.judge(("rus", True), wanted=korean), "wrong")
        cantonese = {audio.normalise_language("cn"), "en"}
        self.assertEqual(self.judge(("yue", True), wanted=cantonese), "good")
        for original, tag in (("fr", "fre"), ("de", "ger"), ("tl", "fil"), ("no", "nob")):
            self.assertEqual(audio.normalise_language(tag), original)

    def test_samples_the_file_riven_will_use(self):
        def parse(name):
            season, episode = int(name[1]), int(name[3])
            return types.SimpleNamespace(item_type="show", season=season, episodes=[episode])

        files = [types.SimpleNamespace(filename=f"s{s}e{e}.mkv") for s in (1, 2) for e in (1, 2)]
        season = types.SimpleNamespace(type="season", number=2)
        episode = types.SimpleNamespace(type="episode", number=2, parent=season)
        self.assertEqual(audio.pick_file(episode, files, parse), "s2e2.mkv")
        self.assertEqual(audio.pick_file(season, files, parse), "s2e1.mkv")

    def test_finds_links_in_nested_folders(self):
        tree = [{"n": "dir", "e": [{"n": "a.mkv", "s": 1, "l": "link"}]}]
        self.assertEqual(audio._find_link(tree, "a.mkv"), "link")
        self.assertIsNone(audio._find_link(tree, "b.mkv"))


class LinkHealthTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.library = self.root / "library"
        self.library.mkdir()
        self.state = health.load_state(self.root / "absent.json")

    def add(self, name, mount="alldebrid", exists=True, season="Season 01"):
        folder = self.root / mount / "__all__" / name
        target = folder / f"{name}.mkv"
        if exists:
            folder.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"video")
        link = self.library / season / f"{name}.mkv"
        link.parent.mkdir(exist_ok=True)
        os.symlink(target, link)
        return str(link)

    def check(self, now, probes=0, probe_fn=None):
        return health.check(self.library, self.state, probes, now, probe_fn or (lambda p: "ok"))

    def test_missing_target_counts_only_after_the_grace_period(self):
        self.add("good")
        dead = self.add("dead", exists=False)
        first = self.check(now=0)
        self.assertEqual((first.missing, first.waiting), ([], 1))
        self.assertEqual([l.path for l in self.check(now=2 * HOUR).missing], [dead])

    def test_a_link_that_recovers_starts_again(self):
        self.add("good")
        self.add("flaky", exists=False)
        self.check(now=0)
        folder = self.root / "alldebrid/__all__/flaky"
        folder.mkdir()
        (folder / "flaky.mkv").write_bytes(b"video")
        self.check(now=HOUR)
        (folder / "flaky.mkv").unlink()
        self.assertEqual(self.check(now=2 * HOUR).missing, [])

    def test_unavailable_mounts_never_condemn_their_links(self):
        self.add("good")
        for i in range(30):
            self.add(f"rd{i}", mount="gone", exists=False)
            self.add(f"empty{i}", mount="empty", exists=False)
        (self.root / "empty/__all__").mkdir(parents=True)
        self.check(now=0)
        result = self.check(now=1000 * HOUR)
        self.assertEqual(result.missing, [])
        self.assertEqual(len(result.held), 2)

    def test_losing_a_large_share_of_a_mount_is_treated_as_an_outage(self):
        for i in range(30):
            self.add(f"ok{i}")
        for i in range(10):
            self.add(f"dead{i}", exists=False)
        self.check(now=0)
        result = self.check(now=1000 * HOUR)
        self.assertEqual(result.missing, [])
        self.assertEqual(len(result.held), 1)

    def test_unreadable_file_needs_repeated_failures_over_time(self):
        for i in range(10):
            self.add(f"ok{i}")
        bad = self.add("bad")
        read = lambda path: "failed" if path == bad else "ok"
        for now in (0, 4 * HOUR, 8 * HOUR):
            self.assertEqual(self.check(now, 20, read).unplayable, [])
        self.assertEqual([l.path for l in self.check(13 * HOUR, 20, read).unplayable], [bad])

    def test_recovery_clears_read_failures(self):
        for i in range(10):
            self.add(f"ok{i}")
        bad = self.add("bad")
        self.check(0, 20, lambda p: "failed" if p == bad else "ok")
        self.assertIn(bad, self.state["failing"])
        self.check(4 * HOUR, 20)
        self.assertEqual(self.state["failing"], {})

    def test_provider_outage_condemns_nothing(self):
        for i in range(20):
            self.add(f"file{i}")
        for hour in range(0, 100, 4):
            result = self.check(hour * HOUR, 20, lambda p: "failed")
            self.assertEqual(result.unplayable, [])
        self.assertEqual(self.state["failing"], {})

    def test_outage_does_not_finish_off_a_file_that_was_already_failing(self):
        for i in range(10):
            self.add(f"ok{i}")
        bad = self.add("bad")
        self.check(0, 20, lambda p: "failed" if p == bad else "ok")
        for hour in range(4, 60, 4):
            self.check(hour * HOUR, 20, lambda p: "failed")
        self.assertEqual(self.state["failing"][bad]["count"], 1)

    def test_timeouts_stop_probing_and_are_not_failures(self):
        for i in range(20):
            self.add(f"file{i}")
        result = self.check(0, 20, lambda p: "timeout")
        self.assertEqual(result.probed["timeout"], health.MAX_PROBE_TIMEOUTS)
        self.assertEqual(self.state["failing"], {})

    def test_replaced_link_does_not_inherit_failures(self):
        for i in range(5):
            self.add(f"ok{i}")
        bad = self.add("bad")
        self.check(0, 20, lambda p: "failed" if p == bad else "ok")
        os.unlink(bad)
        self.add("other")
        os.symlink(self.root / "alldebrid/__all__/other/other.mkv", bad)
        self.check(HOUR, 0)
        self.assertEqual(self.state["failing"], {})

    def test_batches_keep_seasons_whole_and_respect_the_repair_limit(self):
        def link(name, season):
            return health.Link(f"/lib/{season}/{name}", "/m/__all__/x/y", 0)

        findings = health.Findings(
            missing=[link(f"e{i}", "s1") for i in range(8)]
            + [link(f"e{i}", "s2") for i in range(8)]
            + [link("film", "movie"), link("looping", "movie2")]
        )
        self.state["repairs"]["/lib/movie2/looping"] = [1, 2, 3]
        batch = [l.path for l, _ in health.select_batch(findings, self.state, 10)]
        self.assertEqual(batch[0], "/lib/movie/film")
        self.assertEqual({os.path.dirname(p) for p in batch[1:]}, {"/lib/s1"})
        self.assertEqual(len(batch), 9)

    def test_real_probe(self):
        good = self.root / "good"
        good.write_bytes(b"x")
        self.assertEqual(health.probe(str(good)), "ok")
        self.assertEqual(health.probe(str(self.root / "absent")), "failed")


class LanedExecutorTests(unittest.TestCase):
    def setUp(self):
        self.executor = lanes.LanedExecutor("test")
        self.addCleanup(self.executor.shutdown)
        self.ran = []
        self.gate = threading.Event()
        started = threading.Event()
        self.executor.submit(lambda: (started.set(), self.gate.wait(5)))
        started.wait(5)  # The worker is busy, so everything below has to queue.

    def test_urgent_jobs_take_every_second_slot(self):
        jobs = [self.executor.submit(self.ran.append, f"n{i}") for i in range(4)]
        jobs += [self.executor.submit_urgent(self.ran.append, f"u{i}") for i in range(2)]
        self.gate.set()
        futures.wait(jobs, 5)
        self.assertEqual(self.ran, ["u0", "n0", "u1", "n1", "n2", "n3"])

    def test_cancelled_jobs_are_skipped_and_errors_do_not_stop_the_worker(self):
        cancelled = self.executor.submit(self.ran.append, "cancelled")
        urgent = self.executor.submit_urgent(self.ran.append, "cancelled")
        broken = self.executor.submit(lambda: 1 / 0)
        last = self.executor.submit(self.ran.append, "last")
        self.assertTrue(cancelled.cancel() and urgent.cancel())
        self.gate.set()
        self.assertIsInstance(broken.exception(5), ZeroDivisionError)
        last.result(5)
        self.assertEqual(self.ran, ["last"])
        self.assertEqual(self.executor.submit(lambda: 7).result(5), 7)


if __name__ == "__main__":
    unittest.main()
