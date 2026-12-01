"""
Download module for the console.
"""

import logging
import sys
import time
from typing import Iterable, Iterator, List

from spotdl.download.downloader import Downloader
from spotdl.utils.search import get_simple_songs

__all__ = ["download", "download_in_batches", "iter_queries", "STDIN_QUERY"]

# A query that means "read more queries from stdin, one per line"
STDIN_QUERY = "-"

logger = logging.getLogger(__name__)


def download(
    query: List[str],
    downloader: Downloader,
) -> None:
    """
    Find songs with the provided audio provider and save them to the disk.

    ### Arguments
    - query: list of strings to search for.
    """

    if downloader.settings.get("batch") or STDIN_QUERY in query:
        failed = download_in_batches(query, downloader)
        if failed:
            sys.exit(1)

        return

    # Parse the query
    songs = get_simple_songs(
        query,
        use_ytm_data=downloader.settings["ytm_data"],
        playlist_numbering=downloader.settings["playlist_numbering"],
        albums_to_ignore=downloader.settings["ignore_albums"],
        album_type=downloader.settings["album_type"],
        playlist_retain_track_cover=downloader.settings["playlist_retain_track_cover"],
    )

    # Download the songs
    downloader.download_multiple_songs(songs)


def iter_queries(query: Iterable[str], stream=None) -> Iterator[str]:
    """
    Yield the queries one by one. A `-` is replaced by the lines of `stream`
    (stdin by default), read as they arrive until the stream is closed.

    ### Arguments
    - query: the queries from the command line.
    - stream: where to read the extra queries from.
    """

    for request in query:
        if request != STDIN_QUERY:
            yield request
            continue

        for line in stream if stream is not None else sys.stdin:
            line = line.strip()
            if line:
                yield line


def download_in_batches(query: List[str], downloader: Downloader, stream=None) -> int:
    """
    Handle every query on its own: find its songs, download them, report,
    then go on to the next query. A query that fails does not stop the run.

    ### Arguments
    - query: list of strings to search for, `-` to read them from stdin.
    - downloader: the downloader to use.
    - stream: where `-` reads from (stdin by default).

    ### Returns
    - the number of queries that failed as a whole.
    """

    failed_queries = 0
    for request in iter_queries(query, stream):
        start_time = time.perf_counter()
        downloader.errors = []
        downloader.progress_handler.reset()

        try:
            songs = get_simple_songs(
                [request],
                use_ytm_data=downloader.settings["ytm_data"],
                playlist_numbering=downloader.settings["playlist_numbering"],
                albums_to_ignore=downloader.settings["ignore_albums"],
                album_type=downloader.settings["album_type"],
                playlist_retain_track_cover=downloader.settings[
                    "playlist_retain_track_cover"
                ],
            )
            results = downloader.download_multiple_songs(songs)
        except Exception as exc:  # pylint: disable=broad-except
            failed_queries += 1
            logger.debug("Query failed", exc_info=True)
            # Same shape as the --print-errors lines: "<what> - <Error>: <text>"
            logger.error("%s - %s: %s", request, exc.__class__.__name__, exc)
            logger.info("Query failed: %s", request)
            continue

        downloaded = sum(1 for _, path in results if path is not None)
        logger.info(
            "Query done: %s | songs=%d downloaded=%d failed=%d | %.1fs",
            request,
            len(results),
            downloaded,
            len(results) - downloaded,
            time.perf_counter() - start_time,
        )

    return failed_queries
