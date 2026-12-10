"""The beta autoplay algorithm: a local queue from the server's taste.

The public design rule is simple: five tracks a member will actually want, and
never two versions of the same song. Everything here is pure (no Discord, no
network) so the scoring can be tested with plain rows and fake search results:

* :func:`song_identity` turns YouTube's messy metadata into one identity per
  song, with the version (live, remix, sped up, remaster) kept as a tag.
* :func:`score_likes` scores every liked track by how strongly its artist is
  co-liked with the playing artist.
* :func:`score_taste` adds each member's play history to that score, so a
  track people actually listen to can be picked without being liked.
* :func:`select` picks the queue with maximal marginal relevance (MMR), so a
  second track by the same artist is only chosen when it is clearly better.
* :func:`pick_result` chooses one search result for a pick, and refuses a
  result that is a different song or an unwanted version.
"""

from __future__ import annotations

import difflib
import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass

#: Version tags, longest intent first. A tag never changes the song's identity;
#: it only decides which version is acceptable to play.
_VARIANTS: tuple[tuple[str, str], ...] = (
    ("sped up", r"sped\s*up|speed\s*up|nightcore|daycore"),
    ("slowed", r"slowed(?:\s*\+?\s*reverb)?|\b8d\b|reverb"),
    ("live", r"\blive\b|in concert"),
    ("acoustic", r"acoustic|unplugged"),
    ("instrumental", r"instrumental|karaoke|backing track"),
    ("cover", r"\bcover\b|\btribute\b"),
    ("demo", r"\bdemo\b|outtake"),
    ("remix", r"\bremix\b|\bmix\b|mashup|bootleg"),
    ("remaster", r"remaster(?:ed)?"),
    ("edit", r"radio edit|single edit|extended|short version"),
)

#: Upload wording that is never part of a song title. It is only removed inside
#: brackets or as a trailing "- Official Video" tail: a bare word match would
#: turn "Video Games" into "Games".
_NOISE = re.compile(
    r"\b(?:official|lyrics?|audio|video|visuali[sz]er|hd|hq|4k|8k|m/v)\b"
)
_BRACKETED = re.compile(r"[\(\[]\s*([^\)\]]*?)\s*[\)\]]")
_TRAILING_NOISE = re.compile(
    r"\s*[-–—]\s*(?:official\s*(?:music\s*)?(?:video|audio)|lyric\s*video|lyrics|"
    r"audio|video|visuali[sz]er|hd|4k|8k|m/v)\s*$",
    re.IGNORECASE,
)
_FEAT = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|with)\s+.*$", re.IGNORECASE)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")


@dataclass(frozen=True)
class SongIdentity:
    """One song, whatever version of it a video title describes."""

    song_id: str
    artist: str
    title: str
    variant: str


def _ascii_lower(text: str) -> str:
    folded = unicodedata.normalize("NFKD", str(text or ""))
    return folded.encode("ascii", "ignore").decode("ascii").lower()


def normalise_artist(artist: str) -> str:
    """The artist behind an upload channel: ``Artist - Topic`` → ``artist``."""
    text = _ascii_lower(artist)
    text = re.sub(r"\s*[-–—]\s*topic$", "", text)
    text = re.sub(r"vevo$", "", text)
    text = re.sub(r"\bofficial\b", " ", text)
    text = _FEAT.sub("", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def split_variant(title: str) -> tuple[str, str]:
    """Return ``(base_title, variant)`` for one video title."""
    text = _ascii_lower(title)
    variant = ""
    for label, pattern in _VARIANTS:
        if re.search(pattern, text):
            variant = label
            break

    def _drop_bracket(match: re.Match) -> str:
        inner = match.group(1)
        if _NOISE.search(inner) or any(re.search(p, inner) for _, p in _VARIANTS):
            return " "
        return match.group(0)

    text = _BRACKETED.sub(_drop_bracket, text)
    text = _TRAILING_NOISE.sub(" ", text)
    for _, pattern in _VARIANTS:
        text = re.sub(pattern, " ", text)
    text = _FEAT.sub("", text)
    text = _YEAR.sub(" ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split()), variant


def song_identity(artist: str, title: str) -> SongIdentity:
    """The one identity every version of this song shares."""
    artist_key = normalise_artist(artist)
    raw_title = str(title or "")
    lowered = _ascii_lower(raw_title)
    if artist_key and lowered.startswith(artist_key + " - "):
        raw_title = raw_title[len(artist_key) + 3:]
    base, variant = split_variant(raw_title)
    digest = hashlib.sha1(f"{artist_key}|{base}".encode("utf-8")).hexdigest()
    return SongIdentity(song_id=digest, artist=artist_key, title=base, variant=variant)


def same_song(left: SongIdentity, right: SongIdentity) -> bool:
    """Whether two identities are the same recording of the same song."""
    if not left.title or not right.title:
        return left.song_id == right.song_id
    if left.song_id == right.song_id:
        return True
    if left.artist != right.artist:
        return False
    return difflib.SequenceMatcher(None, left.title, right.title).ratio() >= 0.9


@dataclass
class Candidate:
    """One liked row with its identity and score."""

    row: dict
    song: SongIdentity
    score: float


def _score_rows(rows, seed: SongIdentity) -> list[Candidate]:
    """Score ``(row, weight)`` pairs by how closely their artists sit with the seed.

    The signal is co-listening: if members who liked or played the playing
    artist also did the same with this artist, this artist is close. Rare
    artists weigh more than popular ones, which stops one huge artist from
    filling the queue. The weight lets a play count for less than a like.
    """
    by_user: dict[int, list[tuple[SongIdentity, dict, float]]] = {}
    for index, (row, weight) in enumerate(rows or ()):
        if not isinstance(row, dict):
            continue
        author = str(row.get("author") or "").strip()
        title = str(row.get("title") or "").strip()
        if not author or not title:
            continue
        identity = song_identity(author, title)
        if not identity.title:
            continue
        user = int(row.get("user_id") or 0) or index + 1
        by_user.setdefault(user, []).append((identity, row, float(weight)))

    if not by_user:
        return []

    artist_users: dict[str, set[int]] = {}
    for user, items in by_user.items():
        for artist in {identity.artist for identity, _row, _w in items if identity.artist}:
            artist_users.setdefault(artist, set()).add(user)

    seed_fans = artist_users.get(seed.artist, set())
    listener_count = len(by_user)
    best: dict[str, Candidate] = {}
    for user, items in by_user.items():
        for identity, row, weight in items:
            if same_song(identity, seed):
                continue
            fans = artist_users.get(identity.artist, set())
            shared = len(seed_fans & fans)
            rarity = math.log(1 + listener_count / max(1, len(fans)))
            score = 0.4 * rarity + 0.8 * min(len(fans), 4)
            if identity.artist == seed.artist:
                score += 2.5
            if seed_fans:
                score += 3.0 * shared / len(seed_fans)
            candidate = Candidate(row=row, song=identity, score=score * weight)
            current = best.get(identity.song_id)
            if current is None or candidate.score > current.score:
                best[identity.song_id] = candidate
    return sorted(best.values(), key=lambda item: item.score, reverse=True)


def score_likes(rows, seed: SongIdentity) -> list[Candidate]:
    """Score liked rows; a like is a deliberate signal, so it weighs fully."""
    return _score_rows([(row, 1.0) for row in rows or ()], seed)


def play_weight(row) -> float:
    """How much a played row counts next to a like: repeats add a little."""
    try:
        plays = int((row or {}).get("plays") or 1)
    except (TypeError, ValueError):
        plays = 1
    return min(1.0, 0.25 + 0.25 * math.log1p(max(1, plays)))


def score_taste(likes, history, seed: SongIdentity) -> list[Candidate]:
    """Score likes and play history together, with one candidate per song."""
    pairs = [(row, 1.0) for row in likes or ()]
    pairs.extend((row, play_weight(row)) for row in history or ())
    return _score_rows(pairs, seed)


def _similarity(left: Candidate, right: Candidate) -> float:
    if left.song.artist and left.song.artist == right.song.artist:
        return 1.0
    if left.song.title == right.song.title:
        return 0.6
    return 0.0


def select(
    candidates: list[Candidate],
    limit: int,
    *,
    max_per_artist: int = 2,
    lambda_: float = 0.7,
) -> list[Candidate]:
    """Pick *limit* candidates with MMR, one per song and few per artist."""
    chosen: list[Candidate] = []
    artists: dict[str, int] = {}
    while len(chosen) < limit:
        best: Candidate | None = None
        best_value = float("-inf")
        for candidate in candidates:
            if candidate in chosen:
                continue
            artist = candidate.song.artist
            if artist and artists.get(artist, 0) >= max_per_artist:
                continue
            if any(same_song(candidate.song, item.song) for item in chosen):
                continue
            penalty = max((_similarity(candidate, item) for item in chosen), default=0.0)
            value = lambda_ * candidate.score - (1.0 - lambda_) * penalty
            if value > best_value:
                best, best_value = candidate, value
        if best is None:
            break
        chosen.append(best)
        if best.song.artist:
            artists[best.song.artist] = artists.get(best.song.artist, 0) + 1
    return chosen


def result_score(track, target: SongIdentity, expected_ms: int | None = None) -> float:
    """How well one search result matches the pick; ``-inf`` means reject."""
    identity = song_identity(
        getattr(track, "author", "") or "", getattr(track, "title", "") or ""
    )
    if identity.song_id != target.song_id:
        if identity.artist != target.artist:
            return float("-inf")
        if difflib.SequenceMatcher(None, identity.title, target.title).ratio() < 0.9:
            return float("-inf")

    # The version is part of the request: a live take must not stand in for
    # the studio recording, and a sped-up upload must not stand in for either.
    if identity.variant != target.variant:
        return float("-inf")

    score = 3.0

    channel = _ascii_lower(getattr(track, "author", "") or "")
    if channel.endswith("- topic") or channel == target.artist:
        score += 2.0

    length = int(getattr(track, "length", 0) or 0)
    if expected_ms and length:
        delta = abs(length - int(expected_ms)) / max(1, int(expected_ms))
        if delta <= 0.05:
            score += 3.0
        elif delta >= 0.6:
            score -= 3.0

    title = _ascii_lower(getattr(track, "title", "") or "")
    if re.search(r"full album|1 hour|loop|compilation", title):
        score -= 3.0
    if length and length < 45_000 and not expected_ms:
        score -= 1.0
    return score


def pick_result(results, target: SongIdentity, expected_ms: int | None = None):
    """The best playable result for a pick, or ``None`` when none fits."""
    if not results:
        return None
    tracks = list(results) if isinstance(results, list) else [results]
    ranked = []
    for track in tracks:
        if not getattr(track, "title", None) or not getattr(track, "author", None):
            continue
        ranked.append((result_score(track, target, expected_ms), track))
    if not ranked:
        return None
    score, track = max(ranked, key=lambda pair: pair[0])
    return track if score > 0 else None
