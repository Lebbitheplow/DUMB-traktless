"""Check a release's real audio tracks before accepting it.

Release names and country flags are only hints. Once a cached torrent has been
added, its file can be opened through the debrid service, so read the track list
and compare it with the title's original language:

    good     the default track is the original language, or English
    mixed    such a track exists, but another language plays by default
    wrong    every track is in some other language
    unknown  the tracks could not be read, or are not labelled

``Downloader`` takes the first good or unknown release, falls back to a mixed one
when there is nothing better, and never takes a wrong one.
"""

import json
import subprocess
from typing import Iterable, Optional

from loguru import logger

FFPROBE_TIMEOUT = 40
VIDEO_EXTENSIONS = (".mkv", ".mp4", ".avi", ".m4v", ".ts", ".m2ts")

# Tags that carry no information about what is spoken.
_UNLABELLED = {"", "und", "mis", "mul", "zxx", "qaa", "xx"}

# File tags are mostly ISO 639-2, TMDB and TVDB use ISO 639-1.
_CODES = {
    "af": "afr", "ar": "ara", "bg": "bul", "bn": "ben", "ca": "cat",
    "cs": "ces cze", "da": "dan", "de": "deu ger", "el": "ell gre",
    "en": "eng", "es": "spa", "et": "est", "fa": "fas per pes", "fi": "fin",
    "fr": "fra fre", "he": "heb iw", "hi": "hin", "hr": "hrv", "hu": "hun",
    "id": "ind", "is": "isl ice", "it": "ita", "ja": "jpn", "kn": "kan",
    "ko": "kor", "lt": "lit", "lv": "lav", "ml": "mal", "mr": "mar",
    "ms": "msa may zsm", "nl": "nld dut", "no": "nor nob nno nb nn",
    "pl": "pol", "pt": "por", "ro": "ron rum", "ru": "rus", "sh": "hbs",
    "si": "sin", "sk": "slk slo", "sl": "slv", "sr": "srp scc", "sv": "swe",
    "ta": "tam", "te": "tel", "tg": "tgk", "th": "tha", "tl": "tgl fil",
    "tr": "tur", "uk": "ukr", "ur": "urd", "vi": "vie",
    "zh": "zho chi cmn yue cn",
}
_TO_SHORT = {code: short for short, codes in _CODES.items() for code in codes.split()}


def normalise_language(tag: Optional[str]) -> Optional[str]:
    """Reduce 'eng', 'en-US' or 'EN' to 'en'. None when it says nothing."""
    tag = (tag or "").strip().lower().replace("_", "-").split("-")[0]
    if tag in _UNLABELLED:
        return None
    return _TO_SHORT.get(tag, tag)


def judge(tracks: list[tuple[Optional[str], bool]], wanted: Iterable[str]) -> str:
    """Judge ``(language, is_default)`` tracks. See the module docstring."""
    if not tracks:
        return "unknown"
    wanted = set(wanted)
    languages = [normalise_language(language) for language, _ in tracks]
    default = next((i for i, (_, is_default) in enumerate(tracks) if is_default), 0)

    if languages[default] is None:
        # The right language labelled on another track suggests the default is a dub.
        return "mixed" if wanted & set(languages) else "unknown"
    if languages[default] in wanted:
        return "good"
    # An unlabelled track beside a foreign one might be the original audio.
    if wanted & set(languages) or None in languages:
        return "mixed"
    return "wrong"


def parse_ffprobe(output: str) -> list[tuple[Optional[str], bool]]:
    return [
        (
            stream.get("tags", {}).get("language"),
            bool(stream.get("disposition", {}).get("default")),
        )
        for stream in json.loads(output).get("streams", [])
    ]


def _file_url(service, torrent_id: str, filename: str) -> Optional[str]:
    if service.key == "realdebrid":
        from program.services.downloaders.realdebrid_adds import file_url

        return file_url(service.api, torrent_id, filename)

    link = _find_link(service.get_files_and_links(torrent_id) or [], filename)
    if not link:
        return None
    from program.utils.request import HttpMethod

    data = service.api.request_handler.execute(
        HttpMethod.GET, "link/unlock", params={"link": link}
    )
    return data.get("link")


def read_tracks(service, torrent_id: str, filename: str) -> Optional[list]:
    """Read a file's audio tracks through the service, or None if that fails."""
    if not (url := _file_url(service, torrent_id, filename)):
        return None
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-rw_timeout", "20000000",
            "-select_streams", "a",
            "-show_entries", "stream=index:stream_tags=language:stream_disposition=default",
            "-of", "json", url,
        ],
        capture_output=True,
        text=True,
        timeout=FFPROBE_TIMEOUT,
    )
    return parse_ffprobe(result.stdout) if result.returncode == 0 else None


def _find_link(entries: list, filename: str) -> Optional[str]:
    for entry in entries:
        if "e" in entry:
            if link := _find_link(entry["e"], filename):
                return link
        elif entry.get("n") == filename and entry.get("l"):
            return entry["l"]
    return None


def pick_file(item, files: list, parse) -> Optional[str]:
    """Name of the file to sample: the item's own, or one episode of a pack."""
    parsed = [
        (file.filename, parse(file.filename))
        for file in files
        if file.filename.lower().endswith(VIDEO_EXTENSIONS)
    ]
    if item.type == "movie":
        # Riven keeps the last movie file when a torrent holds several.
        movies = [name for name, data in parsed if data.item_type == "movie"]
        return movies[-1] if movies else None

    episodes = [(name, data) for name, data in parsed if data.episodes]
    if item.type == "episode":
        for name, data in episodes:
            if data.season == item.parent.number and item.number in data.episodes:
                return name
    if item.type == "season":
        for name, data in episodes:
            if data.season == item.number:
                return name
    return episodes[0][0] if episodes else None


def check_audio(service, item, download_result) -> str:
    """Judge an added release. Any trouble reading it counts as 'unknown'."""
    from program.services.downloaders.shared import parse_filename
    from program.services.scrapers.language import original_language
    from program.settings.manager import settings_manager

    if not settings_manager.settings.scraping.check_audio_tracks:
        return "unknown"
    if getattr(service, "key", None) not in ("alldebrid", "realdebrid"):
        return "unknown"
    try:
        original = normalise_language(original_language(item))
        filename = pick_file(item, download_result.container.files, parse_filename)
        if not original or not filename:
            return "unknown"
        tracks = read_tracks(service, download_result.id, filename)
    except Exception as e:
        if type(e).__name__ == "ReleaseBlocked":
            logger.debug(f"The file for {item.log_string} is blocked by the service")
            return "wrong"
        # The type only: the message can contain the private download link.
        logger.debug(f"Could not read the audio of {item.log_string}: {type(e).__name__}")
        return "unknown"

    verdict = judge(tracks or [], {original, "en"})
    logger.log(
        "DEBRID",
        f"Audio check for {item.log_string}: {verdict} "
        f"({', '.join((lang or 'unlabelled') + ('*' if default else '') for lang, default in tracks or []) or 'no tracks read'})",
    )
    return verdict
