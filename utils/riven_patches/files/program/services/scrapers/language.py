"""Prefer original-English releases for original-English titles.

Torrentio appends a line of country flags to each stream title naming the audio
languages it detected. Upstream Riven keeps only the first line, so a Russian or
Italian release of an English film ranks the same as a clean one. That is how
files end up with a foreign default audio track, or no English at all.

Releases are sorted into bands, and the band is folded into the stream's rank:

    0  nothing suggests another language
    1  another language alongside English (dual audio, MULTi)
    2  another language and no sign of English

The offsets are far larger than any rank RTN produces, so the band can be read
back from a stored rank and used to order streams at download time. Titles whose
original language is not English are left alone.
"""

import re
from typing import Iterable, Optional

from loguru import logger

BAND_PENALTY = 100_000

ENGLISH_COUNTRIES = {"gb", "us", "au", "ca", "nz", "ie"}

_FLAG = re.compile("[\U0001F1E6-\U0001F1FF]{2}")
_CYRILLIC = re.compile("[\u0400-\u04FF]")
_MULTI = re.compile(r"\b(?:multi|dual)\b(?![ ._-]*subs?\b)", re.IGNORECASE)
# Original audio with French subtitles: foreign-market release, English audio.
_ORIGINAL_AUDIO = re.compile(r"\b(?:vostfr|subfrench)\b", re.IGNORECASE)
# Italian group whose dual-audio releases often mention no language at all.
_DUAL_AUDIO_GROUP = re.compile(r"\bFHC(?:_CREW)?\b")

# imdb_id -> language, for items indexed before the language was recorded.
_language_cache: dict[str, str] = {}


class FlaggedTitle(str):
    """A release title that remembers the country flags it was listed with.

    Scrapers hand results around as ``{infohash: title}``; being a ``str`` lets
    the flags travel through that without changing every scraper's signature.
    """

    flags: frozenset

    def __new__(cls, title: str, flags: Iterable[str] = ()):
        instance = super().__new__(cls, title)
        instance.flags = frozenset(flags)
        return instance


def parse_flags(text: str) -> frozenset:
    """Return the lower-case country codes of the flag emoji in ``text``."""
    return frozenset(
        "".join(chr(ord(char) - 0x1F1E6 + ord("a")) for char in flag)
        for flag in _FLAG.findall(text or "")
    )


def _normalise(title: str) -> str:
    return "".join(char for char in title.lower() if char.isalnum())


def is_foreign_title(parsed_title: str, correct_title: str, aliases: Optional[dict]) -> bool:
    """Whether a release uses a title the film only goes by in other countries."""
    parsed = _normalise(parsed_title or "")
    if not parsed or parsed == _normalise(correct_title or ""):
        return False
    countries = {
        country.lower()
        for country, titles in (aliases or {}).items()
        if any(_normalise(title) == parsed for title in titles)
    }
    return bool(countries) and not countries & ENGLISH_COUNTRIES


def language_band(
    raw_title: str,
    languages: Iterable[str] = (),
    dubbed: bool = False,
    foreign_title: bool = False,
) -> int:
    """Band a release of an English title. See the module docstring."""
    flags = getattr(raw_title, "flags", frozenset())
    languages = set(languages or ())

    # Hints of another market that do not say English is absent.
    multi = (
        dubbed
        or foreign_title
        or bool(_MULTI.search(raw_title))
        or bool(_DUAL_AUDIO_GROUP.search(raw_title))
    )
    foreign = (
        bool(languages - {"en"})
        or bool(flags - ENGLISH_COUNTRIES)
        or bool(_CYRILLIC.search(raw_title))
    )
    if not foreign and not multi:
        return 0

    english = (
        multi
        or "en" in languages
        or bool(flags & ENGLISH_COUNTRIES)
        or bool(_ORIGINAL_AUDIO.search(raw_title))
    )
    return 1 if english else 2


def band_from_rank(rank: Optional[int]) -> int:
    """Recover the band from a rank stored by ``band * -BAND_PENALTY + rank``."""
    return max(0, min(2, round(-(rank or 0) / BAND_PENALTY)))


def preferred_order(streams: Iterable) -> list:
    """Order streams by language band, otherwise keeping their existing order."""
    return sorted(streams, key=lambda stream: band_from_rank(stream.rank))


def original_language(item) -> Optional[str]:
    """Original language of the movie or show that ``item`` belongs to."""
    top = item
    while getattr(top, "type", None) in ("season", "episode") and top.parent:
        top = top.parent

    if top.language:
        return top.language
    if not top.imdb_id:
        return None
    if top.imdb_id not in _language_cache:
        language = _lookup_language(top.imdb_id, top.type)
        if not language:
            return None  # Not cached, so a transient failure is retried.
        _language_cache[top.imdb_id] = language

    top.language = _language_cache[top.imdb_id]
    return top.language


def _lookup_language(imdb_id: str, item_type: str) -> Optional[str]:
    try:
        from kink import di

        from program.apis.tmdb_api import TMDBAPI

        data = di[TMDBAPI]._get(f"find/{imdb_id}?external_source=imdb_id")
        key = "movie_results" if item_type == "movie" else "tv_results"
        results = getattr(data, key, None) or []
        return getattr(results[0], "original_language", None) if results else None
    except Exception as e:
        logger.debug(f"Could not look up the original language of {imdb_id}: {e}")
        return None
