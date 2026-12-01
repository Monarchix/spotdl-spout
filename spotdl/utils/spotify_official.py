"""
Spotipy-backed client for the official Spotify Web API.

Kept apart from `spotdl.utils.spotify` so that spotipy is only imported when
`--use-official-api` (or an option that needs it) is given.
"""

import json
from typing import Dict, Optional

import requests
from spotipy import Spotify
from spotipy.cache_handler import CacheFileHandler, MemoryCacheHandler
from spotipy.oauth2 import SpotifyClientCredentials, SpotifyOAuth
from spotipy.util import Retry

from spotdl.utils.config import get_cache_path, get_spotify_cache_path

__all__ = ["OfficialSpotifyClient", "SpotifyRateLimitError", "MAX_RETRY_AFTER"]

# Longest "Retry-After" we are willing to sleep for. Spotify answers a rate
# limited app with waits of many hours; stock spotipy sleeps through them,
# which looks like a hang.
MAX_RETRY_AFTER = 30


class SpotifyRateLimitError(Exception):
    """
    Raised when the official API asks us to wait longer than MAX_RETRY_AFTER.
    """


class CappedRetry(Retry):
    """
    Retry policy that refuses to sleep for hours on a 429.
    """

    def get_retry_after(self, response):
        """
        Returns the wait Spotify asked for, or raises when it is too long.
        """

        wait = super().get_retry_after(response)
        if wait is not None and wait > MAX_RETRY_AFTER:
            raise SpotifyRateLimitError(
                "The official Spotify API rate limited this app: retry after "
                f"{int(wait)} seconds. Use your own --client-id/--client-secret "
                "or drop --use-official-api."
            )

        return wait


class OfficialSpotifyClient(Spotify):
    """
    Spotipy-backed Spotify client used when the official API is requested.
    """

    cache: Dict[str, Optional[Dict]] = {}

    @classmethod
    def init(
        cls,
        client_id: str,
        client_secret: str,
        user_auth: bool = False,
        no_cache: bool = False,
        headless: bool = False,
        max_retries: int = 3,
        use_cache_file: bool = False,
        auth_token: Optional[str] = None,
        cache_path: Optional[str] = None,
    ) -> "OfficialSpotifyClient":
        """
        Initializes the official SpotifyClient implementation.
        """

        credential_manager = None

        cache_handler = (
            CacheFileHandler(cache_path or get_cache_path())
            if not no_cache
            else MemoryCacheHandler()
        )
        if user_auth:
            credential_manager = SpotifyOAuth(
                client_id=client_id,
                client_secret=client_secret,
                redirect_uri="http://127.0.0.1:9900/",
                scope="user-library-read,user-follow-read,playlist-read-private",
                cache_handler=cache_handler,
                open_browser=not headless,
            )
        else:
            credential_manager = SpotifyClientCredentials(
                client_id=client_id,
                client_secret=client_secret,
                cache_handler=cache_handler,
            )

        if auth_token is not None:
            credential_manager = None

        client = cls(
            auth=auth_token,
            auth_manager=credential_manager,
            status_forcelist=(429, 500, 502, 503, 504, 404),
        )
        # Swap in the capped retry policy (same counts and status codes)
        retry = CappedRetry(
            total=client.retries,
            connect=None,
            read=False,
            allowed_methods=frozenset(["GET", "POST", "PUT", "DELETE"]),
            status=client.status_retries,
            backoff_factor=client.backoff_factor,
            status_forcelist=client.status_forcelist,
        )
        adapter = requests.adapters.HTTPAdapter(max_retries=retry)
        client._session.mount("http://", adapter)  # pylint: disable=W0212
        client._session.mount("https://", adapter)  # pylint: disable=W0212

        client.user_auth = user_auth
        client.no_cache = no_cache
        client.max_retries = max_retries
        client.use_cache_file = use_cache_file

        cache_file_loc = get_spotify_cache_path()
        if use_cache_file and cache_file_loc.exists():
            with open(cache_file_loc, "r", encoding="utf-8") as cache_file:
                client.cache = json.load(cache_file)
        elif use_cache_file:
            with open(cache_file_loc, "w", encoding="utf-8") as cache_file:
                json.dump(client.cache, cache_file)

        return client

    def _get(self, url, args=None, payload=None, **kwargs):
        """
        Overrides the get method of the SpotifyClient.
        Allows us to cache requests.
        """

        use_cache = not self.no_cache  # type: ignore # pylint: disable=E1101

        if args:
            kwargs.update(args)

        cache_key = None
        if use_cache:
            key_obj = dict(kwargs)
            key_obj["url"] = url
            key_obj["data"] = json.dumps(payload)
            cache_key = json.dumps(key_obj)
            if cache_key is None:
                cache_key = url
            if self.cache.get(cache_key) is not None:
                return self.cache[cache_key]

        response = None
        retries = self.max_retries  # type: ignore # pylint: disable=E1101
        while response is None:
            try:
                response = self._internal_call("GET", url, payload, kwargs)
            except (requests.exceptions.Timeout, requests.ConnectionError) as exc:
                retries -= 1
                if retries <= 0:
                    raise exc

        if use_cache and cache_key is not None:
            self.cache[cache_key] = response

        return response
