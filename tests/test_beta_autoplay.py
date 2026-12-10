"""The beta autoplay algorithm and the beta-mode switch behind it."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.music import beta_autoplay as beta  # noqa: E402
from utils.premium import BetaAccess  # noqa: E402
from utils import beta_experiments  # noqa: E402


class SongIdentityTests(unittest.TestCase):
    def test_versions_of_one_song_share_an_identity(self):
        studio = beta.song_identity("Radiohead", "Creep")

        for title in (
            "Creep (Live)",
            "Creep - Remastered 2011",
            "Creep (Sped Up)",
            "Creep (Official Video)",
            "Radiohead - Creep (Lyrics)",
        ):
            self.assertEqual(
                beta.song_identity("Radiohead", title).song_id,
                studio.song_id,
                title,
            )

    def test_the_variant_is_kept_without_changing_the_song(self):
        live = beta.song_identity("Radiohead", "Creep (Live)")
        studio = beta.song_identity("Radiohead", "Creep")

        self.assertEqual(live.variant, "live")
        self.assertEqual(studio.variant, "")
        self.assertTrue(beta.same_song(live, studio))

    def test_upload_noise_does_not_eat_a_real_title_word(self):
        # "Video Games" is the song, not an upload label.
        self.assertEqual(
            beta.song_identity("Lana Del Rey", "Video Games").title, "video games"
        )

    def test_the_upload_channel_is_not_the_artist(self):
        self.assertEqual(beta.normalise_artist("Radiohead - Topic"), "radiohead")
        self.assertEqual(beta.normalise_artist("RickAstleyVEVO"), "rickastley")

    def test_a_cover_by_another_artist_is_a_different_song(self):
        original = beta.song_identity("Radiohead", "Creep")
        cover = beta.song_identity("Postmodern Jukebox", "Creep")

        self.assertFalse(beta.same_song(original, cover))


def _candidate(artist, title, score, uri=""):
    return beta.Candidate(
        row={"author": artist, "title": title, "uri": uri},
        song=beta.song_identity(artist, title),
        score=score,
    )


class SelectionTests(unittest.TestCase):
    def test_one_copy_per_song_and_at_most_two_per_artist(self):
        candidates = [
            _candidate("Radiohead", "Creep", 9),
            _candidate("Radiohead", "Creep (Live)", 8),
            _candidate("Radiohead", "Creep (Sped Up)", 8),
            _candidate("Radiohead", "Karma Police", 7),
            _candidate("Radiohead", "No Surprises", 6),
            _candidate("Portishead", "Glory Box", 5),
            _candidate("Portishead", "Roads", 4),
        ]

        picked = beta.select(candidates, 5, max_per_artist=2)

        ids = [item.song.song_id for item in picked]
        self.assertEqual(len(ids), len(set(ids)), "a version of one song slipped in")
        artists = [item.song.artist for item in picked]
        self.assertLessEqual(artists.count("radiohead"), 2)
        self.assertLessEqual(len(picked), 5)

    def test_the_best_version_of_a_song_is_the_one_kept(self):
        best = _candidate("Radiohead", "Creep", 9)
        worse = _candidate("Radiohead", "Creep (Live)", 2)

        self.assertEqual(beta.select([worse, best], 2), [best])


class ResultPickTests(unittest.TestCase):
    def test_a_wrong_version_is_refused(self):
        target = beta.song_identity("Radiohead", "Creep")
        results = [
            type("T", (), {"author": "Radiohead", "title": "Creep (Sped Up)", "length": 238000})(),
            type("T", (), {"author": "Radiohead", "title": "Creep (Live)", "length": 240000})(),
        ]

        self.assertIsNone(beta.pick_result(results, target, 238000))

    def test_the_matching_length_and_official_channel_win(self):
        target = beta.song_identity("Radiohead", "Creep")
        exact = type("T", (), {"author": "Radiohead - Topic", "title": "Creep", "length": 238000})()
        long = type("T", (), {"author": "Fan Upload", "title": "Creep", "length": 600000})()

        self.assertIs(beta.pick_result([long, exact], target, 238000), exact)

    def test_a_different_song_is_refused(self):
        target = beta.song_identity("Radiohead", "Creep")
        other = type("T", (), {"author": "Radiohead", "title": "Karma Police", "length": 240000})()

        self.assertIsNone(beta.pick_result([other], target, 240000))


class ScoringTests(unittest.TestCase):
    def test_an_artist_co_liked_with_the_seed_beats_an_unrelated_one(self):
        seed = beta.song_identity("A", "Seed")
        rows = [
            {"user_id": 1, "author": "A", "title": "Seed"},
            {"user_id": 2, "author": "A", "title": "Seed"},
            {"user_id": 1, "author": "B", "title": "Close"},
            {"user_id": 2, "author": "B", "title": "Close"},
            {"user_id": 3, "author": "C", "title": "Unrelated"},
        ]

        scored = beta.score_likes(rows, seed)
        artists = [item.song.artist for item in scored]

        self.assertLess(artists.index("b"), artists.index("c"))
        # The seed itself is never queued again.
        self.assertNotIn(seed.song_id, [item.song.song_id for item in scored])


class PlayHistoryTests(unittest.TestCase):
    def test_history_picks_are_queued_and_repeats_rank_higher(self):
        seed = beta.song_identity("A", "Seed")
        likes = [
            {"user_id": 1, "author": "A", "title": "Seed"},
            {"user_id": 2, "author": "A", "title": "Seed"},
        ]
        history = [
            {"user_id": 1, "author": "D", "title": "Rare", "plays": 1},
            {"user_id": 2, "author": "E", "title": "Often", "plays": 12},
        ]

        titles = [item.song.title for item in beta.score_taste(likes, history, seed)]

        self.assertIn("rare", titles)
        self.assertIn("often", titles)
        self.assertLess(titles.index("often"), titles.index("rare"))

    def test_the_playing_song_is_not_queued_from_history(self):
        seed = beta.song_identity("A", "Seed")
        history = [{"user_id": 1, "author": "A", "title": "Seed", "plays": 9}]

        self.assertEqual(beta.score_taste([], history, seed), [])

    def test_a_like_can_be_picked_from_history_alone(self):
        seed = beta.song_identity("A", "Seed")
        likes = [{"user_id": 1, "author": "A", "title": "Seed"}]
        history = [{"user_id": 1, "author": "B", "title": "Box", "plays": 3}]

        picks = beta.score_taste(likes, history, seed)

        self.assertEqual([item.song.title for item in picks], ["box"])

    def test_the_caps_still_hold_when_both_sources_are_used(self):
        seed = beta.song_identity("A", "Seed")
        likes = [
            {"user_id": 1, "author": "B", "title": title}
            for title in ("One", "Two", "Three")
        ]
        history = [
            {"user_id": 2, "author": "B", "title": "One (Live)", "plays": 5},
            {"user_id": 2, "author": "C", "title": "Four", "plays": 5},
        ]

        picks = beta.select(beta.score_taste(likes, history, seed), 5)
        artists = [item.song.artist for item in picks]
        ids = [item.song.song_id for item in picks]

        self.assertLessEqual(artists.count("b"), 2)
        self.assertEqual(len(ids), len(set(ids)))


class _Docs:
    """The slice of the document store BetaAccess reads and writes."""

    def __init__(self):
        self.rows: dict[int, dict] = {}

    async def read_one(self, filter_doc):
        return self.rows.get(int(filter_doc["user_id"]))

    async def write(self, document, key=None):
        self.rows[int(document["user_id"])] = dict(document)
        return document

    async def update(self, filter_doc, update, upsert=False):
        row = self.rows.setdefault(int(filter_doc["user_id"]), {})
        row.update(update.get("$set") or {})
        return {"matched_count": 1}


class _Pool:
    def __init__(self):
        self.store = _Docs()

    def documents(self, _name):
        return self.store


class BetaModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_beta_mode_needs_a_grant(self):
        pool = _Pool()

        self.assertFalse(await BetaAccess.mode_enabled(pool, 7))
        self.assertFalse(await BetaAccess.set_mode(pool, 7, True))

        await BetaAccess.add(pool, 7)
        self.assertTrue(await BetaAccess.set_mode(pool, 7, True))
        self.assertTrue(await BetaAccess.mode_enabled(pool, 7))

        self.assertTrue(await BetaAccess.set_mode(pool, 7, False))
        self.assertFalse(await BetaAccess.mode_enabled(pool, 7))

    def test_the_experiments_registry_lists_the_autoplay_algorithm(self):
        keys = [experiment.key for experiment in beta_experiments.active()]

        self.assertIn("autoplay-algorithm", keys)
        experiment = next(e for e in beta_experiments.active() if e.key == "autoplay-algorithm")
        self.assertTrue(experiment.status)
        self.assertTrue(experiment.details)


if __name__ == "__main__":
    unittest.main()
