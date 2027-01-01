"""Patch groups 10, 11 and 13: Real-Debrid adds, pacing and servable releases.

Same tuple layout as ``PATCHES`` in ``apply.py``, which describes each group.
These build on the code that groups 4 and 9 leave behind, so they come last.
"""

DEBRID_PATCHES = [
    # -- 10. Real-Debrid adds ----------------------------------------------
    (
        "realdebrid-adds",
        "program/services/downloaders/realdebrid.py",
        "from program.services.downloaders.realdebrid_adds import",
        "from program.settings.manager import settings_manager\n",
        "from program.services.downloaders.realdebrid_adds import (\n"
        "    ReleaseBlocked,\n"
        "    add_magnet,\n"
        "    as_refusal,\n"
        "    is_fake,\n"
        "    keep_checked,\n"
        "    read_info,\n"
        ")\n"
        "from program.services.downloaders.refusal import DebridRefused\n"
        "from program.settings.manager import settings_manager\n",
    ),
    (
        "realdebrid-adds",
        "program/services/downloaders/realdebrid.py",
        "return add_magnet(self.api, infohash)",
        """            magnet = f"magnet:?xt=urn:btih:{infohash}"
            response = self.api.request_handler.execute(
                HttpMethod.POST,
                "torrents/addMagnet",
                data={"magnet": magnet.lower()}
            )
            return response["id"]
        except Exception as e:
""",
        """            return add_magnet(self.api, infohash)
        except (DebridRefused, ReleaseBlocked):
            raise
        except Exception as e:
""",
    ),
    (
        "realdebrid-adds",
        "program/services/downloaders/realdebrid.py",
        "data = read_info(self.api, torrent_id)",
        '            data = self.api.request_handler.execute(HttpMethod.GET, f"torrents/info/{torrent_id}")\n',
        "            data = read_info(self.api, torrent_id)\n",
    ),
    (
        "realdebrid-adds",
        "program/services/downloaders/realdebrid.py",
        "error = as_refusal(e)",
        """            logger.debug(f"Failed to get instant availability for {infohash}: [ReadTimeout] {e}")
        except Exception as e:
""",
        """            logger.debug(f"Failed to get instant availability for {infohash}: [ReadTimeout] {e}")
        except DebridRefused:
            raise
        except RealDebridError as e:
            # Trouble while looking at the torrent says nothing about the release.
            error = as_refusal(e)
            if not isinstance(error, ReleaseBlocked):
                raise error from e
        except Exception as e:
""",
    ),
    (
        "realdebrid-adds",
        "program/services/downloaders/realdebrid.py",
        "not keep_checked(infohash, torrent_id, bool(container))",
        "            if torrent_id is not None:\n                try:\n",
        "            if torrent_id is not None and not keep_checked(infohash, torrent_id, bool(container)):\n"
        "                try:\n",
    ),
    (
        "realdebrid-adds",
        "program/services/downloaders/realdebrid.py",
        "if is_fake(torrent_info.files):",
        '        if torrent_info.status == "waiting_files_selection":\n            video_file_ids',
        "        if is_fake(torrent_info.files):\n"
        '            logger.debug(f"Skipping {infohash}: it contains a program, so it is a fake")\n'
        "            return None\n\n"
        '        if torrent_info.status == "waiting_files_selection":\n            video_file_ids',
    ),
    # -- 11. Pacing ----------------------------------------------------------
    (
        "pacing",
        "program/services/downloaders/alldebrid.py",
        "from program.services.downloaders.pacing import take_turn",
        "from program.settings.manager import settings_manager\n",
        "from program.services.downloaders.pacing import take_turn\n"
        "from program.settings.manager import settings_manager\n",
    ),
    (
        "pacing",
        "program/services/downloaders/alldebrid.py",
        "        take_turn()\n",
        """    def add_torrent(self, infohash: str) -> str:
        \"\"\"
        Add a torrent by infohash
        Required by DownloaderBase
        \"\"\"
""",
        """    def add_torrent(self, infohash: str) -> str:
        \"\"\"
        Add a torrent by infohash
        Required by DownloaderBase
        \"\"\"
        take_turn()
""",
    ),
    (
        "pacing",
        "program/services/downloaders/__init__.py",
        "from program.services.downloaders.pacing import prioritise",
        "from .alldebrid import AllDebridDownloader\n",
        "from program.services.downloaders.pacing import prioritise\n\n"
        "from .alldebrid import AllDebridDownloader\n",
    ),
    (
        "pacing",
        "program/services/downloaders/__init__.py",
        "        prioritise(item)\n",
        "    def run(self, item: MediaItem):\n",
        "    def run(self, item: MediaItem):\n        prioritise(item)\n",
    ),
    (
        "pacing",
        "program/program.py",
        "urgent = urgent or is_recent(",
        "            for item_to_submit in items_to_submit:\n",
        """            from program.services.downloaders.pacing import is_recent

            urgent = urgent or is_recent(existing_item or event.content_item)
            for item_to_submit in items_to_submit:
""",
    ),
    # -- 13. Servable releases -------------------------------------------------
    (
        "servable",
        "program/services/scrapers/torrentio.py",
        "import is_unservable",
        "from program.settings.manager import settings_manager\n",
        "from program.services.scrapers.servable import is_unservable\n"
        "from program.settings.manager import settings_manager\n",
    ),
    (
        "servable",
        "program/services/scrapers/torrentio.py",
        "if is_unservable(stream, raw_title):",
        '            raw_title = stream_title.split("\\n")[0]\n',
        '            raw_title = stream_title.split("\\n")[0]\n'
        "            if is_unservable(stream, raw_title):\n"
        "                continue\n",
    ),
    (
        "servable",
        "program/services/scrapers/comet.py",
        "import comet_title, is_unservable",
        "from program.settings.manager import settings_manager\n",
        "from program.services.scrapers.servable import comet_title, is_unservable\n"
        "from program.settings.manager import settings_manager\n",
    ),
    (
        "servable",
        "program/services/scrapers/comet.py",
        "stream.infoHash: comet_title(stream.description)",
        'stream.infoHash: stream.description.split("\\n")[0]',
        "stream.infoHash: comet_title(stream.description)",
    ),
    (
        "servable",
        "program/services/scrapers/comet.py",
        "and not is_unservable(",
        "            and stream.infoHash\n        }\n",
        "            and stream.infoHash\n"
        "            and not is_unservable(stream, comet_title(stream.description))\n        }\n",
    ),
    (
        "servable",
        "program/services/scrapers/__init__.py",
        "import merge_results",
        "from program.settings.manager import settings_manager\n",
        "from program.services.scrapers.servable import merge_results\n"
        "from program.settings.manager import settings_manager\n",
    ),
    (
        "servable",
        "program/services/scrapers/__init__.py",
        "merge_results(results, service_results)",
        "results.update(service_results)",
        "merge_results(results, service_results)",
    ),
]
