"""Patch groups 6-9: release language, in-use torrents, link health
and refused torrents.

Same tuple layout as ``PATCHES`` in ``apply.py``, which describes each group.
"""

PLAYBACK_PATCHES = [
    # -- 6. Release language ----------------------------------------------
    (
        "language",
        "program/settings/models.py",
        "prefer_original_english: bool",
        "    dubbed_anime_only: bool = False\n",
        "    dubbed_anime_only: bool = False\n"
        "    prefer_original_english: bool = True\n"
        "    reject_foreign_only: bool = False\n"
        "    check_audio_tracks: bool = True\n",
    ),
    (
        "language",
        "program/services/scrapers/torrentio.py",
        "import FlaggedTitle, parse_flags",
        "from program.services.scrapers.shared import (\n",
        "from program.services.scrapers.language import FlaggedTitle, parse_flags\n"
        "from program.services.scrapers.shared import (\n",
    ),
    (
        "language",
        "program/services/scrapers/torrentio.py",
        "FlaggedTitle(raw_title, parse_flags(stream.title))",
        "            torrents[stream.infoHash] = raw_title\n",
        "            torrents[stream.infoHash] = FlaggedTitle(raw_title, parse_flags(stream.title))\n",
    ),
    (
        "language",
        "program/services/scrapers/shared.py",
        "from program.services.scrapers.language import",
        "from program.settings.manager import settings_manager\n",
        "from program.services.scrapers.language import BAND_PENALTY, is_foreign_title, language_band, original_language\n"
        "from program.settings.manager import settings_manager\n",
    ),
    (
        "language",
        "program/services/scrapers/shared.py",
        "wants_english = ",
        """    logger.debug(f"Processing {len(results)} results for {item.log_string}")
""",
        """    logger.debug(f"Processing {len(results)} results for {item.log_string}")

    # Read live rather than from the module-level copy, so a settings change applies.
    language_settings = settings_manager.settings.scraping
    wants_english = language_settings.prefer_original_english and original_language(item) == "en"
""",
    ),
    (
        "language",
        "program/services/scrapers/shared.py",
        "raw_title=str(raw_title)",
        "                raw_title=raw_title,\n",
        "                raw_title=str(raw_title),\n",
    ),
    (
        "language",
        "program/services/scrapers/shared.py",
        "band = language_band(",
        """            torrents.add(torrent)
            processed_infohashes.add(infohash)
""",
        """            if wants_english:
                band = language_band(
                    raw_title,
                    torrent.data.languages,
                    torrent.data.dubbed,
                    is_foreign_title(torrent.data.parsed_title, correct_title, aliases),
                )
                if band == 2 and language_settings.reject_foreign_only:
                    logger.debug(f"Skipping release with no English audio for {item.log_string}: {raw_title}")
                    continue
                # Torrent is frozen, and this loop swallows exceptions as garbage releases.
                torrent = torrent.model_copy(update={"rank": torrent.rank - band * BAND_PENALTY})

            torrents.add(torrent)
            processed_infohashes.add(infohash)
""",
    ),
    (
        "language",
        "program/services/downloaders/__init__.py",
        "from program.services.scrapers.language import preferred_order",
        "from program.services.downloaders.shared import parse_filename\n",
        "from program.services.downloaders.audio import check_audio\n"
        "from program.services.downloaders.in_use import library_uses\n"
        "from program.services.downloaders.shared import parse_filename\n"
        "from program.services.scrapers.language import preferred_order\n",
    ),
    (
        "language",
        "program/services/downloaders/__init__.py",
        "candidates = preferred_order(item.streams)",
        """        for stream in item.streams:
            container: Optional[TorrentContainer] = self.validate_stream(stream, item)
            if not container:
                continue

            try:
                download_result = self.download_cached_stream(stream, container)
""",
        """        candidates = preferred_order(item.streams)
        second_choices = set()
        for stream in candidates:
            container: Optional[TorrentContainer] = self.validate_stream(stream, item)
            if not container:
                continue

            download_result = None
            try:
                download_result = self.download_cached_stream(stream, container)
                if stream.infohash not in second_choices:
                    audio = check_audio(self.service, item, download_result)
                    if audio == "wrong":
                        raise NoMatchingFilesException(f"No original or English audio in '{stream.raw_title}'")
                    if audio == "mixed":
                        # Come back to it only if every other release turns out worse.
                        second_choices.add(stream.infohash)
                        candidates.append(stream)
                        if not library_uses(stream.infohash):
                            self.service.delete_torrent(download_result.id)
                        continue
""",
    ),
    # -- 7. In-use torrents -----------------------------------------------
    (
        "in-use",
        "program/services/downloaders/__init__.py",
        "not library_uses(download_result.infohash)",
        "                if 'download_result' in locals() and download_result.id:\n",
        "                if download_result and download_result.id and not library_uses(download_result.infohash):\n",
    ),
    (
        "in-use",
        "program/services/downloaders/alldebrid.py",
        "from .in_use import library_uses",
        "from .shared import DownloaderBase, premium_days_left\n",
        "from .in_use import library_uses\n"
        "from .shared import DownloaderBase, premium_days_left\n",
    ),
    (
        "in-use",
        "program/services/downloaders/alldebrid.py",
        "        status = None\n",
        "        torrent_id = None\n        return_value = None\n",
        "        torrent_id = None\n        status = None\n        return_value = None\n",
    ),
    (
        "in-use",
        "program/services/downloaders/alldebrid.py",
        "            status = info.status\n",
        """            info = self.get_torrent_info(torrent_id)
            if info.status == "Ready":
""",
        """            info = self.get_torrent_info(torrent_id)
            status = info.status
            if info.status == "Ready":
""",
    ),
    (
        "in-use",
        "program/services/downloaders/alldebrid.py",
        "library_uses(infohash)",
        """            if torrent_id:
                self.delete_torrent(torrent_id)
            return return_value""",
        """            # The id is shared with any copy already in the account, so deleting it
            # would break every file streamed from this torrent. One that is known
            # not to be ready serves nothing, so that can still go.
            if torrent_id and not (status in (None, "Ready") and library_uses(infohash)):
                self.delete_torrent(torrent_id)
            return return_value""",
    ),
    (
        "in-use",
        "routers/secure/scrape.py",
        "from program.services.downloaders.in_use import library_uses",
        "from program.services.downloaders import Downloader\n",
        "from program.services.downloaders import Downloader\n"
        "from program.services.downloaders.in_use import library_uses\n",
    ),
    (
        "in-use",
        "routers/secure/scrape.py",
        "not library_uses(session.magnet)",
        "        if session and session.torrent_id and self.downloader:\n",
        "        if session and session.torrent_id and self.downloader and not library_uses(session.magnet):\n",
    ),
    # -- 8. Link health ---------------------------------------------------
    (
        "link-health",
        "program/settings/models.py",
        "link_health_mode: str",
        "    repair_interval: float = 6  # hours\n",
        "    repair_interval: float = 6  # hours\n"
        '    link_health_mode: str = "report"  # off, report or repair\n'
        "    link_health_interval: float = 0.5  # hours\n"
        "    link_health_batch: int = 25  # links replaced per run\n"
        "    link_health_probes: int = 40  # files read-tested per run\n",
    ),
    (
        "link-health",
        "program/program.py",
        "def _check_link_health(self)",
        "    def _schedule_functions(self) -> None:\n",
        """    def _check_link_health(self) -> None:
        \"\"\"Find library files that no longer play and queue replacements.\"\"\"
        from program.services.link_health import run_link_health
        from program.services.link_repair import waiting_items
        from program.utils import data_dir_path

        # A restart forgets the urgent queue. Refill it on the second run, once
        # the start-up retry has queued its own copies and they can be cancelled.
        sent = self.__dict__.get("_link_health_sent")
        if sent is None:
            sent = self._link_health_sent = set()
        elif settings_manager.settings.symlink.link_health_mode == "repair":
            for item_id in waiting_items(data_dir_path / "link_health_journal.jsonl"):
                if item_id not in sent:
                    sent.add(item_id)
                    self.em.cancel_job(item_id, suppress_logs=True)
                    self.em.add_event(Event(emitted_by="LinkHealth", item_id=item_id))

        def queue_item(item_id):
            sent.add(item_id)
            self.em.add_event(Event(emitted_by="LinkHealth", item_id=item_id))

        run_link_health(queue_item)

    def _schedule_functions(self) -> None:
""",
    ),
    (
        "link-health",
        "program/program.py",
        "scheduled_functions[self._check_link_health]",
        "        if settings_manager.settings.symlink.repair_symlinks:\n",
        """        if settings_manager.settings.symlink.link_health_mode != "off":
            scheduled_functions[self._check_link_health] = {
                "interval": 60 * 60 * settings_manager.settings.symlink.link_health_interval
            }

        if settings_manager.settings.symlink.repair_symlinks:
""",
    ),
    (
        "link-health",
        "program/program.py",
        'urgent = event.emitted_by == "LinkHealth"',
        "            for item_to_submit in items_to_submit:\n",
        """            urgent = event.emitted_by == "LinkHealth"
            for item_to_submit in items_to_submit:
""",
    ),
    (
        "link-health",
        "program/program.py",
        "self.em.submit_job(next_service, self, event, urgent)",
        "self.em.submit_job(next_service, self, event)",
        "self.em.submit_job(next_service, self, event, urgent)",
    ),
    (
        "link-health",
        "program/managers/event_manager.py",
        "from program.managers.lanes import LanedExecutor",
        "from program.managers.websocket_manager import",
        "from program.managers.lanes import LanedExecutor\n"
        "from program.managers.websocket_manager import",
    ),
    (
        "link-health",
        "program/managers/event_manager.py",
        "_executor = LanedExecutor(",
        "_executor = ThreadPoolExecutor(thread_name_prefix=service_name, max_workers=1)",
        "_executor = LanedExecutor(thread_name_prefix=service_name)",
    ),
    (
        "link-health",
        "program/managers/event_manager.py",
        "event=None, urgent=False",
        "    def submit_job(self, service, program, event=None):\n",
        "    def submit_job(self, service, program, event=None, urgent=False):\n",
    ),
    (
        "link-health",
        "program/managers/event_manager.py",
        "executor.submit_urgent if urgent",
        "        future = executor.submit(db_functions",
        "        submit = executor.submit_urgent if urgent else executor.submit\n"
        "        future = submit(db_functions",
    ),
    # -- 9. Refused torrents ----------------------------------------------
    (
        "refused",
        "program/services/downloaders/alldebrid.py",
        "from program.services.downloaders.refusal import",
        "from program.settings.manager import settings_manager\n",
        "from program.services.downloaders.refusal import DebridRefused, accepted, refused\n"
        "from program.settings.manager import settings_manager\n",
    ),
    (
        "refused",
        "program/services/downloaders/alldebrid.py",
        'error = (response.data or {}).get("error")',
        '            raise AllDebridError("Invalid response from AllDebrid")\n',
        """            error = (response.data or {}).get("error") or {}
            raise AllDebridError(f"Invalid response from AllDebrid {error.get('code', '')}".strip())
""",
    ),
    (
        "refused",
        "program/services/downloaders/alldebrid.py",
        "raise refused(str(e)) from e",
        """            response = self.api.request_handler.execute(
                HttpMethod.GET,
                "magnet/upload",
                params={"magnets[]": infohash}
            )
""",
        """            try:
                response = self.api.request_handler.execute(
                    HttpMethod.GET,
                    "magnet/upload",
                    params={"magnets[]": infohash}
                )
            except Exception as e:
                raise refused(str(e)) from e
            accepted()
""",
    ),
    (
        "refused",
        "program/services/downloaders/alldebrid.py",
        "        refusal = None\n",
        "        return_value = None\n",
        "        refusal = None\n        return_value = None\n",
    ),
    (
        "refused",
        "program/services/downloaders/alldebrid.py",
        "            refusal = e\n",
        """            logger.debug(f"{infohash}: {e}")
        except Exception as e:
            logger.error(f"Failed to get instant availability: {e}")
""",
        """            logger.debug(f"{infohash}: {e}")
        except DebridRefused as e:
            refusal = e
        except Exception as e:
            logger.error(f"Failed to get instant availability: {e}")
""",
    ),
    (
        "refused",
        "program/services/downloaders/alldebrid.py",
        "            if refusal:\n",
        "                self.delete_torrent(torrent_id)\n            return return_value",
        """                self.delete_torrent(torrent_id)
            if refusal:
                raise refusal
            return return_value""",
    ),
    (
        "refused",
        "program/services/downloaders/__init__.py",
        "from program.services.downloaders.refusal import",
        "from program.services.downloaders.in_use import library_uses\n",
        "from program.services.downloaders.in_use import library_uses\n"
        "from program.services.downloaders.refusal import DebridRefused, retry_at\n",
    ),
    (
        "refused",
        "program/services/downloaders/__init__.py",
        "yield from self._download(item)",
        "    def run(self, item: MediaItem):\n",
        """    def run(self, item: MediaItem):
        try:
            yield from self._download(item)
        except DebridRefused as e:
            logger.warning(f"{item.log_string} has to wait, the debrid service takes no new torrents: {e}")
            yield item, retry_at()

    def _download(self, item: MediaItem):
""",
    ),
    (
        "refused",
        "program/services/downloaders/__init__.py",
        "            except DebridRefused:\n",
        "            except Exception as e:\n                logger.debug(f\"Stream {stream.infohash} failed: {e}\")\n",
        "            except DebridRefused:\n                raise\n"
        "            except Exception as e:\n                logger.debug(f\"Stream {stream.infohash} failed: {e}\")\n",
    ),
]
