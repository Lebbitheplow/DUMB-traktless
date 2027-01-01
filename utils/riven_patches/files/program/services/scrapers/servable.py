"""Leave out releases Real-Debrid never serves, before Riven picks its few.

Riven keeps only the best ``scraping.bucket_limit`` releases per resolution. When
those all have a name Real-Debrid refuses, nothing is left to download even
though the search found others. The listed title can also differ from the name of
the file (``WEB H264`` for ``WEB.H264``), and a file with such a name is refused
as well, so both are checked.
"""

from program.services.scrapers.language import FlaggedTitle, parse_flags
from program.settings.manager import settings_manager


def _only_real_debrid() -> bool:
    services = settings_manager.settings.downloaders
    return services.real_debrid.enabled and not (
        services.all_debrid.enabled or services.torbox.enabled
    )


class FileTitle(FlaggedTitle):
    """A title that is only the name of the file, which can be anything."""


def comet_title(description: str) -> FileTitle:
    """The file name from Comet's listing, with the flags it shows."""
    name = description.split("\n")[0].removeprefix("\N{PAGE FACING UP}").strip()
    return FileTitle(name, parse_flags(description))


def merge_results(results: dict, found: dict) -> None:
    """Add what a scraper found, keeping a release's own title over a file name."""
    for infohash, title in found.items():
        if infohash not in results or not isinstance(title, FileTitle):
            results[infohash] = title


def is_unservable(stream, title: str) -> bool:
    """Whether Real-Debrid is the only service and refuses this release's name."""
    if not _only_real_debrid():
        return False
    from program.services.downloaders.realdebrid_adds import name_is_blocked

    filename = getattr(getattr(stream, "behaviorHints", None), "filename", None)
    return name_is_blocked(title) or name_is_blocked(filename or "")
