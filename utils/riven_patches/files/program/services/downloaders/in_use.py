"""Stop Riven deleting debrid torrents the library is already streaming from.

AllDebrid returns the same magnet id every time a given hash is added. Riven's
cache check adds a hash and then always deletes the id it got back, so checking
a season pack for one missing episode removes the copy that every other episode
is symlinked to.
"""

from loguru import logger
from sqlalchemy import func, select


def library_uses(infohash: str) -> bool:
    """Whether any movie or episode is served from this torrent.

    Answers True if the database cannot be read: a leftover torrent is harmless,
    a deleted one breaks files.
    """
    from program.db.db import db
    from program.media.item import MediaItem

    if not infohash:
        return False
    try:
        with db.Session() as session:
            return (
                session.execute(
                    select(MediaItem.id)
                    .where(
                        func.lower(MediaItem.active_stream["infohash"].as_string())
                        == infohash.lower(),
                        MediaItem.type.in_(("movie", "episode")),
                    )
                    .limit(1)
                ).first()
                is not None
            )
    except Exception as e:
        logger.warning(f"Could not check whether {infohash} is in use, keeping it: {e}")
        return True
