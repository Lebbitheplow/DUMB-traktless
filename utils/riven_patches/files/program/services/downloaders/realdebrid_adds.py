"""Add magnets to Real-Debrid the way it accepts them since October 2026.

It answers 451 ``infringing_file`` in three different situations:

* The magnet has no name. Upstream sends only the hash, so every add failed.
* The release is blocked, by its hash or by a pattern in its name.
* The whole account is on hold for a few minutes, usually after adding too fast.

Only the second one says anything about the release.
"""

import re
import time
from typing import Optional
from urllib.parse import quote

from loguru import logger
from sqlalchemy import select

from program.services.downloaders.pacing import DebridRefused, take_turn
from program.services.downloaders.refusal import accepted, refused
from program.utils.request import HttpMethod

# Reported in rivenmedia/riven#1415. Asking would only use up an add.
_BLOCKED_NAMES = (
    re.compile(r"WEB-DL|WEB\.x264|WEB\.H264"),
    re.compile(
        r"WEBRip|BDRip|HDRip|DVDRip|HDTV\.x264|HDTV\.XviD|BluRay\.x264|p\.BluRay\.DTS",
        re.IGNORECASE,
    ),
)
# Big Buck Bunny, a free film: if this is refused, the account is on hold.
_CONTROL = ("dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c", "Big Buck Bunny")
_VERDICTS = (400, 404, 451)
# It searches 30 seconds for a torrent it does not know before it answers. Giving up
# earlier looks like an outage, and leaves the torrent behind without its id.
_ADD_TIMEOUT = 75
_PROGRAMS = (".exe", ".msi", ".scr", ".bat", ".cmd", ".lnk")
_state = {"last_was_blocked": False}
_checked: dict[str, str] = {}


class ReleaseBlocked(Exception):
    """Real-Debrid will not serve this release."""


def name_is_blocked(name: str) -> bool:
    return any(pattern.search(name) for pattern in _BLOCKED_NAMES)


def release_name(infohash: str) -> Optional[str]:
    """The name this release was found under."""
    from program.db.db import db
    from program.media.stream import Stream

    with db.Session() as session:
        return session.execute(
            select(Stream.raw_title).where(Stream.infohash == infohash).limit(1)
        ).scalar()


def http_status(error: Optional[BaseException]) -> Optional[int]:
    """Status code behind an error. Riven wraps the original, losing it."""
    while error is not None:
        response = getattr(error, "response", None)
        if response is not None:
            return response.status_code
        error = error.__cause__
    return None


def as_refusal(error: Exception) -> Exception:
    """Tell a verdict on the release from trouble with the service."""
    if isinstance(error, (DebridRefused, ReleaseBlocked)):
        return error
    status = http_status(error)
    if status in _VERDICTS:
        return ReleaseBlocked(f"Infringing or invalid torrent ({status})")
    return refused(f"Real-Debrid is not answering properly ({status or type(error).__name__})")


def _send(api, infohash: str, name: Optional[str]) -> str:
    take_turn()
    magnet = f"magnet:?xt=urn:btih:{infohash.lower()}"
    if name:
        magnet += f"&dn={quote(name)}"
    response = api.request_handler.execute(
        HttpMethod.POST, "torrents/addMagnet", data={"magnet": magnet}, timeout=_ADD_TIMEOUT
    )
    accepted()
    return response["id"]


def _account_on_hold(api) -> bool:
    try:
        torrent_id = _send(api, *_CONTROL)
    except DebridRefused:
        raise
    except Exception as e:
        return http_status(e) == 451
    api.request_handler.execute(HttpMethod.DELETE, f"torrents/delete/{torrent_id}")
    return False


def keep_checked(infohash: str, torrent_id: str, usable: bool) -> bool:
    """Hand a usable torrent from the availability check on to the download.

    Upstream deletes it and adds it again at once. That takes two adds, and
    Real-Debrid can lose the second one.
    """
    if usable:
        _checked[infohash.lower()] = torrent_id
    return usable


def add_magnet(api, infohash: str) -> str:
    """Add a release and return its torrent id."""
    if torrent_id := _checked.pop(infohash.lower(), None):
        return torrent_id
    name = release_name(infohash)
    if name and name_is_blocked(name):
        raise ReleaseBlocked("Infringing name")
    try:
        torrent_id = _send(api, infohash, name)
    except DebridRefused:
        raise
    except Exception as e:
        error = as_refusal(e)
        if isinstance(error, ReleaseBlocked) and http_status(e) == 451:
            # A refusal can put the account on hold, so do not trust a second one.
            if _state["last_was_blocked"] and _account_on_hold(api):
                _state["last_was_blocked"] = False
                raise refused("Real-Debrid refuses every torrent for now") from e
            _state["last_was_blocked"] = True
            logger.debug(f"Real-Debrid blocks {infohash} ({name or 'no name known'})")
        raise error from e
    _state["last_was_blocked"] = False
    return torrent_id


def is_fake(files: dict) -> bool:
    """Whether a torrent carries a program. Those pose as new films, with a clip."""
    return any(file["filename"].lower().endswith(_PROGRAMS) for file in files.values())


def read_info(api, torrent_id: str) -> dict:
    """Torrent details, once Real-Debrid has worked out what the magnet holds."""
    for attempt in range(4):
        data = api.request_handler.execute(HttpMethod.GET, f"torrents/info/{torrent_id}")
        if data["status"] != "magnet_conversion" or attempt == 3:
            return data
        time.sleep(1.5)


def file_url(api, torrent_id: str, filename: str) -> Optional[str]:
    """Direct address of one file. Raises ReleaseBlocked if it cannot be served."""
    data = read_info(api, torrent_id)
    selected = [file for file in data["files"] if file["selected"]]
    if len(selected) != len(data["links"]):
        return None  # Packed into an archive, so links do not match files.
    for file, link in zip(selected, data["links"]):
        if file["path"].split("/")[-1] == filename:
            try:
                reply = api.request_handler.execute(
                    HttpMethod.POST, "unrestrict/link", data={"link": link}
                )
            except Exception as e:
                if http_status(e) == 451:
                    raise ReleaseBlocked("Infringing file") from e
                raise
            return reply.get("download")
    return None
