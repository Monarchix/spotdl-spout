"""
Base module for all other lyrics providers.
"""

import logging
from typing import Dict, List, Optional

from spotdl.utils.formatter import ratio, slugify
from spotdl.utils.matching import based_sort

__all__ = ["LyricsProvider", "LyricsBlockedError", "LYRICS_TIMEOUT"]
logger = logging.getLogger(__name__)

# Seconds a single lyrics request may take.
LYRICS_TIMEOUT = 5

# Failed lookups in a row after which a provider is left alone for the rest
# of the run.
MAX_FAILURES = 2

# Answers that mean "you are not welcome here", not "no such song".
BLOCKED_STATUS_CODES = (401, 403, 429)


class LyricsBlockedError(RuntimeError):
    """
    Raised by a provider when the site refuses to talk to us (rate limit,
    forbidden, missing token). The provider is skipped for the rest of the run.
    """


class LyricsProvider:
    """
    Base class for all other lyrics providers.
    """

    def __init__(self):
        """
        Init the lyrics provider searchand set headers.
        """

        self.headers = {
            "Connection": "keep-alive",
            "Pragma": "no-cache",
            "Cache-Control": "no-cache",
            "sec-ch-ua": '"Chromium";v="104", " Not A;Brand";v="99", "Google Chrome";v="104"',
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/104.0.0.0 Safari/537.36",
            "Accept": "*/*",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "Accept-Language": "en-US;q=0.8,en;q=0.7",
        }
        self.timeout = LYRICS_TIMEOUT
        self.blocked = False
        self.failures = 0

    def check_response(self, response) -> None:
        """
        Raise the right error for a failed http response.

        ### Arguments
        - response: a `requests` response.
        """

        if response.status_code in BLOCKED_STATUS_CODES:
            raise LyricsBlockedError(
                f"Received HTTP {response.status_code} from {response.url}"
            )

        if not response.ok:
            raise RuntimeError(
                f"Received HTTP {response.status_code} from {response.url}"
            )

    def note_failure(self, exc: Exception) -> None:
        """
        Remember a failed lookup. A provider that refuses us, or fails
        MAX_FAILURES times in a row, is not asked again during this run.

        ### Arguments
        - exc: the error the lookup ended with.
        """

        self.failures += 1
        if isinstance(exc, LyricsBlockedError) or self.failures >= MAX_FAILURES:
            if not self.blocked:
                logger.debug(
                    "%s: not reachable, skipping it for the rest of this run (%s)",
                    self.name,
                    exc,
                )
            self.blocked = True

    def get_results(self, name: str, artists: List[str], **kwargs) -> Dict[str, str]:
        """
        Returns the results for the given song.

        ### Arguments
        - name: The name of the song.
        - artists: The artists of the song.
        - kwargs: Additional arguments.

        ### Returns
        - A dictionary with the results. (The key is the title and the value is the url.)
        """

        raise NotImplementedError

    def extract_lyrics(self, url: str, **kwargs) -> Optional[str]:
        """
        Extracts the lyrics from the given url.

        ### Arguments
        - url: The url to extract the lyrics from.
        - kwargs: Additional arguments.

        ### Returns
        - The lyrics of the song or None if no lyrics were found.
        """

        raise NotImplementedError

    def get_lyrics(self, name: str, artists: List[str], **kwargs) -> Optional[str]:
        """
        Returns the lyrics for the given song.

        ### Arguments
        - name: The name of the song.
        - artists: The artists of the song.
        - kwargs: Additional arguments.

        ### Returns
        - The lyrics of the song or None if no lyrics were found.
        """
        if self.blocked:
            return None

        try:
            results = self.get_results(name, artists, **kwargs)
        except Exception as exc:
            logger.debug(
                "%s: Failed to get results for %s - %s: %s",
                self.name,
                name,
                ", ".join(artists),
                exc,
            )
            self.note_failure(exc)
            return None

        self.failures = 0

        if not results:
            return None

        results_with_score = {}
        for title, url in results.items():
            result_title = slugify(title)
            match_title = slugify(f"{name} - {', '.join(artists)}")

            res_list, song_list = based_sort(
                result_title.split("-"), match_title.split("-")
            )
            result_title, match_title = "-".join(res_list), "-".join(song_list)

            score = ratio(result_title, match_title)
            results_with_score[score] = url

        if not results_with_score:
            return None

        # Get song url with highest title match
        score, url = max(results_with_score.items(), key=lambda x: x[0])

        # Only return lyrics if the title match is at least 55%
        if score < 55:
            return None

        try:
            return self.extract_lyrics(url, **kwargs)
        except Exception as exc:
            logger.debug(
                "%s: Failed to extract lyrics from %s: %s", self.name, url, exc
            )
            if isinstance(exc, LyricsBlockedError):
                self.note_failure(exc)
            return None

    @property
    def name(self) -> str:
        """
        Returns the name of the lyrics provider.
        """

        return self.__class__.__name__
