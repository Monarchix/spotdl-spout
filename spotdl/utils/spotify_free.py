"""
Fast path for the free Spotify client (SpotipyFree on top of spotapi).

Stock spotapi builds a new ``BaseClient`` for every lookup. Each one fetches
open.spotify.com, asks for a token and then downloads the web-player bundle
plus about 77 chunk files one after another, only to find a handful of GraphQL
query hashes. That costs 9 to 30 seconds per lookup.

This module keeps one session for the whole process and remembers it between
processes:

- one ``TLSClient`` and one ``BaseClient`` shared by every spotapi class
- tokens, client version and query hashes are stored in a small JSON file
- hashes are keyed by the web-player bundle file name; when the bundle changes
  the chunks are fetched again, in parallel
- when a query fails with stale hashes they are refreshed once and the call is
  retried

Nothing here talks to the official Spotify Web API.
"""

import ast
import copy
import importlib.util
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from spotdl.utils.config import get_spotdl_path

__all__ = [
    "SpotifyFreeError",
    "create_free_client",
    "get_free_cache_path",
    "reset_shared_session",
]

logger = logging.getLogger(__name__)

CACHE_VERSION = 1
CACHE_ENV = "SPOTDL_FREE_CACHE"
HASH_PATTERN = re.compile(r'"(\w+)","(?:query|mutation)","([0-9a-f]{64})"')
CHUNK_BASE_URL = "https://open.spotifycdn.com/cdn/build/web-player/"
REQUEST_TIMEOUT = 15
CHUNK_WORKERS = 16
CLIENT_TOKEN_TTL = 12 * 60 * 60
TOTP_SECRET_TTL = 24 * 60 * 60
SECRETS_URL = (
    "https://code.thetadev.de/ThetaDev/spotify-secrets/raw/branch/main/"
    "secrets/secretDict.json"
)

_SHARED: Dict[str, Any] = {"base": None}
_SHARED_LOCK = threading.RLock()


class SpotifyFreeError(Exception):
    """
    Raised when the free Spotify client can't return what was asked for.
    """


class _DeferredModule(types.ModuleType):
    """
    Stand-in for a module that is imported the first time it is used.
    """

    def __getattr__(self, attr: str) -> Any:
        if attr in ("__spec__", "__file__", "__loader__", "__cached__"):
            raise AttributeError(attr)

        name = self.__name__
        with _SHARED_LOCK:
            if sys.modules.get(name) is self:
                del sys.modules[name]
            real = importlib.import_module(name)
            self.__dict__.update(real.__dict__)

        return getattr(real, attr)


def _defer_import(name: str) -> None:
    """
    Register `name` as a module that is only imported when it is used.

    spotapi imports redis and pymongo for session savers spotdl never uses.
    Together they cost about 0.6s at start-up.
    """

    if name in sys.modules:
        return

    try:
        if importlib.util.find_spec(name) is None:
            return
    except (ImportError, ValueError):
        return

    sys.modules[name] = _DeferredModule(name)


def _prepare_imports() -> None:
    """
    Run before the first `import spotapi`.
    """

    for name in ("redis", "pymongo"):
        _defer_import(name)


def get_free_cache_path() -> Path:
    """
    Where the shared session (tokens and query hashes) is stored.

    ### Returns
    - The path from the SPOTDL_FREE_CACHE environment variable when it is set,
      otherwise `spotify-web-session.json` in the spotdl folder.
    """

    override = os.environ.get(CACHE_ENV)
    if override:
        return Path(override)

    return get_spotdl_path() / "spotify-web-session.json"


def extract_hashes(js_code: str) -> Dict[str, str]:
    """
    Find every persisted query hash in a piece of web-player javascript.

    ### Arguments
    - js_code: the javascript source.

    ### Returns
    - A dictionary of operation name to sha256 hash.
    """

    return dict(HASH_PATTERN.findall(js_code))


def extract_chunk_names(js_code: str) -> List[str]:
    """
    Get the chunk file names the main web-player bundle refers to.

    ### Arguments
    - js_code: the main bundle source.

    ### Returns
    - The chunk file names, or an empty list when the bundle has no chunk map.
    """

    matches = re.findall(r"\{\d+:\"[^\"]+\"(?:,\d+:\"[^\"]+\")*\}", js_code)
    if len(matches) < 5:
        return []

    try:
        hash_map = ast.literal_eval(matches[3])
        name_map = ast.literal_eval(matches[4])
    except (ValueError, SyntaxError):
        return []

    return [
        f"{name_map[key]}.{hash_map[key]}.js" for key in name_map if key in hash_map
    ]


def _read_cache(path: Optional[Path]) -> Dict[str, Any]:
    """
    Read the session file. A missing or broken file is an empty session.
    """

    if path is None:
        return {}

    try:
        with open(path, "r", encoding="utf-8") as cache_file:
            data = json.load(cache_file)
    except (OSError, ValueError):
        return {}

    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return {}

    return data


def _write_cache(path: Optional[Path], data: Dict[str, Any]) -> None:
    """
    Write the session file atomically, so parallel spotdl processes never
    read half a file.
    """

    if path is None:
        return

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=path.name, suffix=".tmp"
        )
        with os.fdopen(handle, "w", encoding="utf-8") as cache_file:
            json.dump(data, cache_file)
        os.replace(temp_name, path)
    except OSError as exc:
        logger.debug("Could not save the Spotify session cache: %s", exc)


def _build_shared_base(cache_path: Optional[Path], proxy: Optional[str]) -> Any:
    """
    Create the process-wide spotapi BaseClient.
    """

    # pylint: disable=import-outside-toplevel,too-many-statements
    import requests
    import spotapi.client as spotapi_client
    from spotapi.client import BaseClient
    from spotapi.http.request import TLSClient
    from spotapi.types.alias import _Undefined

    class SharedBaseClient(BaseClient):  # type: ignore[misc,valid-type]
        """
        A BaseClient that loads its state from disk and is safe to share
        between threads.
        """

        def __init__(self, client: Any) -> None:
            super().__init__(client)
            self.lock = threading.RLock()
            self.cache_path = cache_path
            self.hashes: Dict[str, str] = {}
            self.hashes_from_cache = False
            self.hashes_refreshed = False
            self.page_loaded = False
            self.client_token_time = 0.0
            self.last_response: Any = None
            self._load()

        # -- persistence -------------------------------------------------

        def _load(self) -> None:
            data = _read_cache(self.cache_path)
            if not data:
                return

            for key in ("js_pack", "client_version", "client_id", "device_id"):
                if data.get(key):
                    setattr(self, key, data[key])

            hashes = data.get("hashes")
            if data.get("js_pack") and isinstance(hashes, dict) and hashes:
                self.hashes = hashes
                self.hashes_from_cache = True
                self.raw_hashes = _hashes_as_js(hashes)

            expires = float(data.get("access_token_expires_at_ms") or 0)
            if (
                data.get("access_token")
                and data.get("client_id")
                and expires > time.time() * 1000 + 60_000
            ):
                self.access_token = data["access_token"]
                self.access_token_expires_at_ms = expires

            token_time = float(data.get("client_token_time") or 0)
            if (
                data.get("client_token")
                and time.time() - token_time < CLIENT_TOKEN_TTL
                and self.client_version is not _Undefined
            ):
                self.client_token = data["client_token"]
                self.client_token_time = token_time

            secret = data.get("totp_secret")
            if (
                isinstance(secret, dict)
                and time.time() - float(secret.get("time") or 0) < TOTP_SECRET_TTL
            ):
                # pylint: disable=protected-access
                spotapi_client._secret_cache = (
                    secret["version"],
                    bytearray(secret["bytes"]),
                )
                spotapi_client._cache_expiry = time.time() + 15 * 60

        def save(self) -> None:
            """
            Store the session for the next spotdl process.
            """

            def known(value: Any) -> Any:
                return None if value is _Undefined else value

            data: Dict[str, Any] = {
                "version": CACHE_VERSION,
                "js_pack": known(self.js_pack),
                "hashes": self.hashes,
                "client_version": known(self.client_version),
                "client_id": known(self.client_id),
                "device_id": known(self.device_id),
                "access_token": known(self.access_token),
                "access_token_expires_at_ms": self.access_token_expires_at_ms,
                "client_token": known(self.client_token),
                "client_token_time": self.client_token_time,
            }
            # pylint: disable=protected-access
            secret = spotapi_client._secret_cache
            if secret:
                old = _read_cache(self.cache_path).get("totp_secret")
                same = (
                    isinstance(old, dict)
                    and old.get("version") == secret[0]
                    and time.time() - float(old.get("time") or 0) < TOTP_SECRET_TTL
                )
                data["totp_secret"] = (
                    old
                    if same
                    else {
                        "version": secret[0],
                        "bytes": list(secret[1]),
                        "time": time.time(),
                    }
                )

            _write_cache(self.cache_path, data)

        # -- session and tokens ------------------------------------------

        def _auth_rule(self, kwargs: dict) -> dict:
            with self.lock:
                return super()._auth_rule(kwargs)

        def _handle_auth_failure(self, resp: Any) -> bool:
            with self.lock:
                return super()._handle_auth_failure(resp)

        def get_session(self) -> None:
            with self.lock:
                old_pack = self.js_pack
                self.page_loaded = True
                super().get_session()
                if old_pack is not _Undefined and old_pack != self.js_pack:
                    logger.debug("Spotify web player was updated, dropping hashes")
                    self.hashes = {}
                    self.hashes_from_cache = False
                    self.raw_hashes = _Undefined
                self.save()

        def _get_auth_vars(self) -> None:
            with self.lock:
                needs_token = (
                    self.access_token is _Undefined or self.client_id is _Undefined
                )
                if needs_token and not self.page_loaded:
                    # A fresh process has no cookies yet. Load the page first:
                    # it sets them, and tells us if the web player changed.
                    self.get_session()
                    return

                super()._get_auth_vars()
                if needs_token:
                    self.save()

        def get_client_token(self) -> None:
            with self.lock:
                super().get_client_token()
                self.client_token_time = time.time()
                self.save()

        # -- query hashes ------------------------------------------------

        def part_hash(self, name: str) -> str:
            with self.lock:
                if not self.hashes:
                    self.get_sha256_hash()

                if name not in self.hashes and not self.hashes_refreshed:
                    self.refresh_hashes()

                if name not in self.hashes:
                    raise SpotifyFreeError(
                        f"Spotify web player has no query named {name}"
                    )

                return self.hashes[name]

        def get_sha256_hash(self) -> None:
            with self.lock:
                if self.hashes:
                    return

                if self.js_pack is _Undefined or not self.js_pack:
                    self.get_session()

                if self.js_pack is _Undefined or not self.js_pack:
                    raise SpotifyFreeError("Could not find the Spotify web player")

                started = time.perf_counter()
                main_js = self._fetch_text(str(self.js_pack))
                sources = [main_js]
                urls = [CHUNK_BASE_URL + name for name in extract_chunk_names(main_js)]
                if urls:
                    with ThreadPoolExecutor(max_workers=CHUNK_WORKERS) as pool:
                        sources.extend(pool.map(self._fetch_text, urls))

                hashes: Dict[str, str] = {}
                for source in sources:
                    hashes.update(extract_hashes(source))

                if not hashes:
                    raise SpotifyFreeError(
                        "Could not find any query hashes in the Spotify web player"
                    )

                self.hashes = hashes
                self.hashes_from_cache = False
                self.hashes_refreshed = True
                self.raw_hashes = _hashes_as_js(hashes)
                self.save()
                logger.debug(
                    "Fetched %d Spotify query hashes from %d files in %.1fs",
                    len(hashes),
                    len(sources),
                    time.perf_counter() - started,
                )

        def refresh_hashes(self) -> None:
            """
            Throw the stored hashes away and read them from the web player
            again. Done at most once per process.
            """

            with self.lock:
                self.hashes_refreshed = True
                self.hashes = {}
                self.raw_hashes = _Undefined
                self.js_pack = _Undefined
                self.get_session()
                self.get_sha256_hash()

        def _fetch_text(self, url: str) -> str:
            resp = self.client.get(url)
            if resp.fail:
                raise SpotifyFreeError(f"Could not download {url}")

            return str(resp.response)

    client = TLSClient("chrome120", "", auto_retries=2)
    client.timeout = REQUEST_TIMEOUT
    if proxy:
        client.proxies = {"http": proxy, "https": proxy}

    base = SharedBaseClient(client)

    # Remember the last API answer, so a failed lookup can be explained.
    original_post = client.post

    def recording_post(url: Any, **kwargs: Any) -> Any:
        resp = original_post(url, **kwargs)
        if "pathfinder" in str(url):
            base.last_response = resp
        return resp

    client.post = recording_post  # type: ignore[method-assign]

    # The TOTP secret is fetched with plain requests and no proxy argument.
    def get_secret_with_proxy() -> Any:
        # pylint: disable=protected-access
        if spotapi_client._secret_cache and time.time() < spotapi_client._cache_expiry:
            return spotapi_client._secret_cache

        try:
            response = requests.get(
                SECRETS_URL,
                timeout=5,
                proxies={"http": proxy, "https": proxy} if proxy else None,
            )
            response.raise_for_status()
            secrets = response.json()
            version = max(secrets, key=int)
            spotapi_client._secret_cache = (version, bytearray(secrets[version]))
            spotapi_client._cache_expiry = time.time() + 15 * 60
            return spotapi_client._secret_cache
        except Exception as exc:  # pylint: disable=broad-except
            logger.debug("Could not fetch Spotify secrets, using fallback: %s", exc)
            return spotapi_client._FALLBACK_SECRET

    spotapi_client.get_latest_totp_secret = get_secret_with_proxy

    return base


def _hashes_as_js(hashes: Dict[str, str]) -> str:
    """
    The hashes in the text form spotapi's own `part_hash` understands.
    """

    return ",".join(f'"{name}","query","{value}"' for name, value in hashes.items())


def _install_shared_base(base: Any) -> None:
    """
    Make every spotapi class that is used without a login reuse `base`.
    """

    # pylint: disable=import-outside-toplevel
    import spotapi.album
    import spotapi.artist
    import spotapi.playlist
    import spotapi.podcast
    import spotapi.public
    import spotapi.song
    from spotapi.client import BaseClient

    default_clients = set()
    for cls in (
        spotapi.song.Song,
        spotapi.album.PublicAlbum,
        spotapi.artist.Artist,
        spotapi.playlist.PublicPlaylist,
        spotapi.podcast.Podcast,
    ):
        init = getattr(cls.__init__, "__wrapped__", cls.__init__)
        default = (init.__kwdefaults__ or {}).get("client")
        if default is not None:
            default_clients.add(id(default))

    def base_factory(client: Any = None, language: str = "en") -> Any:
        # Classes used with a login pass that login's own client: those keep
        # the stock behaviour. Everything else shares one session.
        if client is None or client is base.client or id(client) in default_clients:
            return base

        return BaseClient(client=client, language=language)

    # spotapi.Public takes its clients from a pool: hand out the shared one.
    spotapi.public.client_pool.clear()
    spotapi.public.client_pool.obj_factory = lambda: base.client

    for module in (
        spotapi.song,
        spotapi.album,
        spotapi.artist,
        spotapi.playlist,
        spotapi.podcast,
    ):
        module.BaseClient = base_factory  # type: ignore[attr-defined]


def reset_shared_session() -> None:
    """
    Forget the shared session (used by tests).
    """

    with _SHARED_LOCK:
        _SHARED["base"] = None


def _query_was_rejected(base: Any) -> bool:
    """
    True when the last API answer looks like Spotify did not know the query,
    which is what an outdated hash produces.
    """

    resp = base.last_response
    if resp is None:
        return True

    if resp.fail:
        # A 401 that is still there after spotapi renewed the token is what
        # Spotify answers for a hash it does not know.
        return resp.status_code not in (403, 404, 429)

    body = resp.response
    if not isinstance(body, dict):
        return True

    errors = body.get("errors")
    if errors and not body.get("data"):
        return True

    return "PersistedQueryNotFound" in json.dumps(errors or "")


def create_free_client(
    no_cache: bool = False, proxy: Optional[str] = None, **kwargs: Any
) -> Any:
    """
    Build the SpotipyFree client on top of the shared session.

    ### Arguments
    - no_cache: don't read or write the session file.
    - proxy: http(s) proxy for all Spotify requests.
    - kwargs: ignored official-API options.

    ### Returns
    - A SpotipyFree `Spotify` object with the same methods as before.
    """

    # pylint: disable=import-outside-toplevel
    _prepare_imports()
    from SpotipyFree import Spotify as FreeSpotify

    del kwargs

    with _SHARED_LOCK:
        if _SHARED["base"] is None:
            _SHARED["base"] = _build_shared_base(
                None if no_cache else get_free_cache_path(), proxy
            )
            _install_shared_base(_SHARED["base"])
        base = _SHARED["base"]

    class FastFreeSpotify(FreeSpotify):  # type: ignore[misc,valid-type]
        """
        SpotipyFree with a shared session, stale-hash recovery and clear
        errors for playlists that can't be read.
        """

        shared_base = base
        album_cache: Dict[str, Any] = {}
        album_cache_lock = threading.Lock()

        def _call(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
            base.last_response = None
            try:
                return func(*args, **kwargs)
            except SpotifyFreeError:
                raise
            except Exception:
                can_refresh = base.hashes_from_cache and not base.hashes_refreshed
                if not (can_refresh and _query_was_rejected(base)):
                    raise

            logger.debug("Spotify query failed with stored hashes, refreshing them")
            base.refresh_hashes()
            return func(*args, **kwargs)

        def track(self, trackId: Any, *args: Any, **kwargs: Any) -> Any:
            # pylint: disable=invalid-name
            try:
                return self._call(super().track, trackId, *args, **kwargs)
            except SpotifyFreeError:
                raise
            except (KeyError, TypeError) as exc:
                raise SpotifyFreeError(
                    f"Track not found or not available: {trackId}"
                ) from exc

        def album(self, albumId: Any, *args: Any, **kwargs: Any) -> Any:
            # pylint: disable=invalid-name
            # Songs of one playlist often share an album, and every song asks
            # for its album: answer repeats from memory.
            key = str(albumId).rsplit("/", maxsplit=1)[-1].split("?")[0]
            with self.album_cache_lock:
                cached = self.album_cache.get(key)
            if cached is not None:
                return copy.deepcopy(cached)

            try:
                album = self._call(super().album, albumId, *args, **kwargs)
                with self.album_cache_lock:
                    self.album_cache[key] = copy.deepcopy(album)
                return album
            except SpotifyFreeError:
                raise
            except (KeyError, TypeError) as exc:
                raise SpotifyFreeError(
                    f"Album not found or not available: {albumId}"
                ) from exc

        def album_tracks(self, albumId: Any, *args: Any, **kwargs: Any) -> Any:
            # pylint: disable=invalid-name
            return self._call(super().album_tracks, albumId, *args, **kwargs)

        def artist(self, artistId: Any, *args: Any, **kwargs: Any) -> Any:
            # pylint: disable=invalid-name
            try:
                return self._call(super().artist, artistId, *args, **kwargs)
            except SpotifyFreeError:
                raise
            except (KeyError, TypeError) as exc:
                raise SpotifyFreeError(
                    f"Artist not found or not available: {artistId}"
                ) from exc

        def artist_albums(self, artistId: Any, *args: Any, **kwargs: Any) -> Any:
            # pylint: disable=invalid-name
            return self._call(super().artist_albums, artistId, *args, **kwargs)

        def search(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            return self._call(super().search, query, *args, **kwargs)

        def _playlist_error(self, playlist_id: str) -> SpotifyFreeError:
            typename = None
            resp = base.last_response
            if resp is not None and isinstance(resp.response, dict):
                data = resp.response.get("data") or {}
                typename = (data.get("playlistV2") or {}).get("__typename")

            reason = f" (Spotify answered: {typename})" if typename else ""
            return SpotifyFreeError(
                f"Playlist not found, private or not available without login: "
                f"{playlist_id}{reason}"
            )

        def playlist(self, playlistId: Any, *args: Any, **kwargs: Any) -> Any:
            # pylint: disable=invalid-name
            try:
                return self._call(super().playlist, playlistId, *args, **kwargs)
            except SpotifyFreeError:
                raise
            except (KeyError, TypeError) as exc:
                raise self._playlist_error(str(playlistId)) from exc

        def playlist_items(self, *args: Any, **kwargs: Any) -> Any:
            try:
                return self._call(super().playlist_items, *args, **kwargs)
            except SpotifyFreeError:
                raise
            except (KeyError, TypeError) as exc:
                raise self._playlist_error(str(args[0] if args else "")) from exc

    return FastFreeSpotify()
