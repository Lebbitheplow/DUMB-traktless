"""Reset a broken library file so Riven fetches it again. See ``link_health``."""

import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from sqlalchemy import delete, insert, select

from program.db.db import db
from program.media.item import MediaItem
from program.media.state import States
from program.media.stream import Stream, StreamBlacklistRelation, StreamRelation

if TYPE_CHECKING:
    from program.services.link_health import Link


def repair(link: "Link", reason: str, journal: Path) -> Optional[list[str]]:
    """Reset the items behind a link so Riven fetches them again.

    Returns their ids, or None when Riven does not manage this file, in which
    case nothing is touched.
    """
    with db.Session() as session:
        items = (
            session.execute(
                select(MediaItem).where(
                    MediaItem.symlink_path == link.path,
                    MediaItem.type.in_(("movie", "episode")),
                )
            )
            .unique()
            .scalars()
            .all()
        )
        if not items:
            return None
        if any(item.is_parent_blocked() for item in items):
            return []
        if not os.path.islink(link.path) or os.readlink(link.path) != link.target:
            return []  # Riven replaced it since the scan.

        entry = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "reason": reason,
            "link": link.path,
            "target": link.target,
            "items": [
                {"id": item.id, "active_stream": item.active_stream} for item in items
            ],
        }
        with open(journal, "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")

        for item in items:
            infohash = (item.active_stream or {}).get("infohash")
            # A missing torrent may be fine once added again. One that is listed
            # but unreadable is not, so never pick that release again.
            if reason == "unplayable" and infohash:
                stream_id = session.execute(
                    select(Stream.id).where(Stream.infohash == infohash).limit(1)
                ).scalar()
                already = any(s.infohash == infohash for s in item.blacklisted_streams)
                if stream_id and not already:
                    session.execute(
                        insert(StreamBlacklistRelation).values(
                            media_item_id=item.id, stream_id=stream_id
                        )
                    )
            # Old results were ranked without language bands; scrape afresh.
            session.execute(
                delete(StreamRelation).where(StreamRelation.parent_id == item.id)
            )

            item.file = None
            item.folder = None
            item.alternative_folder = None
            item.active_stream = {}
            item.symlinked = False
            item.symlinked_at = None
            item.symlinked_times = 0
            item.symlink_path = None
            item.update_folder = None
            item.key = None
            item.guid = None
            item.scraped_at = None
            item.scraped_times = 0
            item.failed_attempts = 0
            session.flush()
            session.expire(item, ["streams", "blacklisted_streams"])
            item.store_state()

        for item in items:
            if item.type == "episode":
                item.parent.parent.store_state()
        ids = [item.id for item in items]
        session.commit()

    os.unlink(link.path)
    return ids


def waiting_items(journal: Path) -> list[str]:
    """Ids of reset items that have not been searched for yet, oldest first."""
    try:
        lines = journal.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    ids = list(
        dict.fromkeys(
            item["id"] for line in lines if line for item in json.loads(line)["items"]
        )
    )
    with db.Session() as session:
        waiting = set(
            session.execute(
                select(MediaItem.id).where(
                    MediaItem.id.in_(ids),
                    MediaItem.last_state == States.Indexed,
                    MediaItem.scraped_at.is_(None),
                )
            ).scalars()
        )
    return [item_id for item_id in ids if item_id in waiting]
