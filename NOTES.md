# spotDL fork for Spout — notes

Fork of [spotDL](https://github.com/spotDL/spotify-downloader) **4.6.0**
(upstream commit `58ced9a`), branch `spout`, version `4.6.0+spout.1`. Made for
the Spout desktop app; it also works as a normal `spotdl` command.

Build the wheel with `uv build --wheel`; it lands in `dist/`.

## Timings

Same machine, same links, mp3, 16 threads, default lyrics providers, everything
through a local HTTP proxy, downloading into an empty temp folder. On that
connection the lyrics sites refused every request. Wall-clock seconds for the whole `spotdl download … --simple-tui
--print-errors` process.

| Case | spotDL 4.6.0 (PyPI) | This fork (from the wheel) |
|---|---|---|
| Single track, first run (no session file) | 50.5 / 57.0 / 49.7 | 21.9 |
| Single track, later runs | (same as above, nothing is kept) | 15.7 / 16.6 |
| Single track, `--lyrics` not given at all | — | 16.9 |
| Playlist, 10 songs | 88.7 / 96.2 | 44.6 / 48.3 |

Where the time went:

| Milestone | 4.6.0 | Fork |
|---|---|---|
| Track: `Processing query` printed | 4.7–6 s | ~2.0 s |
| Track: `Searching for song` (Spotify metadata done) | 35–39 s | ~2.8 s |
| Playlist: `Found 10 songs` | 20–21 s | 3–3.5 s |
| Playlist: first `Downloading` | ~60 s | 12–14 s |
| Spotify lookup alone | ~30 s | 6 s first run, 0.2–0.6 s after |
| Bad / private link → error and exit | not measured | ~3 s |
| Official API, default keys, rate-limited | sleeps (Retry-After 86400 s) | fails in 0.7 s |

Links used: track `https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT`,
playlist `https://open.spotify.com/playlist/4T5GzSPqt89tOyYcKT1ueJ`.
What is left in the single-track time is the YouTube search and the download
itself. Re-measure with `python bench/run.py <venv> <label> <link>`.

## Changes

### 1. Spotify metadata, free client — `spotdl/utils/spotify_free.py` (new)

- One shared web session for the whole process (page, access token, client
  token, device id, query hashes) instead of a new one per lookup. spotapi's
  `BaseClient` is replaced by a shared subclass in every spotapi module that
  uses it.
- Query hashes, tokens and the web-player build file name are saved to
  `~/.spotdl/spotify-web-session.json` (atomic write). The hash set is tied to
  the build file name; a new build means only that part is re-read.
  - Override the location with the environment variable `SPOTDL_FREE_CACHE`.
  - `--no-cache` disables the file.
- JS chunks are fetched 16 at a time, only when a hash is actually missing.
- Hashes are refreshed only when a query is rejected (Spotify answers 401 or a
  `PersistedQueryNotFound` body for a stale hash), then the query is retried
  once.
- The artist lookup that was only used for genres is skipped with the free
  client (it always returned no genres there; tags are unchanged).
- Albums are cached in memory during a run (playlists with several songs from
  one album).
- `redis` and `pymongo` (pulled in by spotapi, never used) are no longer
  imported.
- Clear errors: `SpotifyFreeError: Track not found or not available: <url>`,
  and for playlists `Playlist not available or not accessible, make sure it is
  public.`
- The TOTP secret request now also goes through `--proxy`.

Earlier Spout versions patched spotapi from outside for part of this; that
patch is no longer needed and must not run together with the fork.

### 2. Lyrics — `spotdl/download/downloader.py`, `spotdl/providers/lyrics/*`

- The lyrics search starts as soon as a song begins and runs next to the
  YouTube search and the download; it is collected just before the tags are
  written.
- Whole search is given up after 15 s (`LYRICS_BUDGET`); each request has a
  5 s timeout (`LYRICS_TIMEOUT`). They used to have no timeout.
- A provider that answers 401 / 403 / 429 is skipped for the rest of the run
  at once; one that fails twice in a row for other reasons is skipped too
  (`MAX_FAILURES`). When every provider is blocked no search is started.
- A failing lyrics search never fails the download.

### 3. Start-up

- `spotipy`, `SpotipyFree`, `fastapi`/`uvicorn` (web mode) and `pykakasi` are
  only imported when used. Import time is about 1.8–1.9 s now; roughly 0.9 s of
  that is yt-dlp and cannot be avoided.
- The "YouTube Music might be blocked" check runs in the background instead of
  holding up the start.
- **Batch mode** (new) removes the start-up cost per link, see below.

### 4. Batch mode — `spotdl/console/download.py`

- `--batch`: every query on the command line is handled on its own, one after
  the other, in one process. A failing query does not stop the others.
- A query of `-` reads further queries from standard input, one per line
  (blank lines ignored), and turns batch mode on.
- Exit code is 1 when at least one query failed, else 0.

Example:

```
spotdl download - --batch --simple-tui --print-errors --output "…" < links.txt
```

### 5. Private and Spotify-owned playlists

- Free client: private or deleted playlists and bad track links end in about
  3 s with the errors quoted above. Spotify's own playlists (Today's Top Hits,
  Discover Weekly) work with the free client.
- `--use-official-api`: a 404 on a playlist becomes a `PlaylistError` that says
  it may be private or Spotify-owned and suggests the free client. Not tested
  live (the built-in keys are rate-limited and there are no own keys here).
- `--use-official-api` with rate-limited keys: spotipy used to sleep for the
  server's `Retry-After` (86400 s with the built-in keys). Anything above 30 s
  now raises `SpotifyRateLimitError` straight away
  (`spotdl/utils/spotify_official.py`).

### 6. Other

- YouTube (non-Music) fallback search uses yt-dlp's flat extraction: about
  2 s instead of 30 s. Same result list; the uploader name may now be the
  channel name and durations can differ by a second.
- `--proxy` is also exported as `HTTP_PROXY` / `HTTPS_PROXY` (only when those
  are not already set) so libraries that ignore the option still use it.
- **yt-dlp pin**: upstream has `yt-dlp[default]>=2026.10.21,<2027`. The upper
  bound is removed (`>=2026.10.21`). yt-dlp uses date versions and must be
  updated often because YouTube changes; a cap by year would block every 2027
  release on 1 January for no technical reason. spotDL only uses the stable
  `YoutubeDL` API.
- `uv.lock` was not regenerated; it still describes upstream's dependency set.

## Output differences against 4.6.0 (`--simple-tui --print-errors`)

Everything Spout parses today is unchanged in a normal (non-batch) run:
`Processing query: …`, `Found N songs in X (Type)`, `<song>: <stage>` lines,
`N/M complete`, `Downloaded "name": url`, `Skipping …`, and error lines
`XError: msg` / `https://… - XError: msg`.

Differences:

1. `spotdl --version` prints `4.6.0+spout.1`. Anything that compares the
   version with PyPI must treat this as 4.6.0 (or skip the check).
2. The warning `YouTube Music might be blocked…` can appear a little later
   (after `Processing query`) because the check runs in the background.
3. Errors for bad links have new, clearer text and class names:
   `SpotifyFreeError: Track not found or not available: <url>`,
   `SpotifyException: Playlist not available or not accessible, make sure it is public.`,
   `SpotifyRateLimitError: …` (official API), `PlaylistError: …` (official API
   404). They keep the `XError: msg` shape.
4. Lyrics failures: fewer lines. A blocked provider is asked once or twice per
   run, not once per song.
5. Only with `--batch` or `-`:
   - after each query: `Query done: <query> | songs=N downloaded=D failed=F | X.Xs`
   - for a query that could not be resolved: `<query> - <ErrorClass>: <message>`
     followed by `Query failed: <query>`
   - the `N/M complete` counter starts again for every query
   - the "errors" summary is printed per query, not once at the end
6. Exit code 1 in batch mode when a query failed.

## Installing

```
uv build --wheel
uv pip install dist/spotdl-4.6.0+spout.1-py3-none-any.whl yt-dlp
```

Spout carries this wheel inside the app and installs it into its own venv.
For any other program that drives spotDL:

- the arguments of spotDL 4.6.0 work unchanged;
- set `SPOTDL_FREE_CACHE` to choose where the session file goes;
- do not combine it with a patch of spotapi's `BaseClient` (the fork replaces
  the same internals);
- optional: send several links to one process with `-` and read the
  `Query done:` / `Query failed:` lines.

## Tests

- Offline suite (`pytest -m "not live"`): upstream 164 passed; fork 194 passed,
  1 skipped, 4 xfailed. New tests: `tests/utils/test_spotify_free.py`,
  `tests/providers/lyrics/test_blocked.py`, `tests/console/test_batch.py`,
  `tests/test_lyrics_parallel.py`.
- Live suite (needs the network): the same tests pass or fail as on upstream.
  `tests/test_init.py::test_download` fails on both because its YouTube video
  is no longer available.
- pylint 9.92/10, mypy clean on the changed modules.

## Findings worth knowing

- Many 4.6.0 runs in a row made open.spotify.com answer HTTP 429 for a while
  (each lookup fetched ~80 files). The fork fetches them once.
- The built-in official-API keys were rate-limited (Retry-After of a day)
  during every test.
- A lyrics provider that refuses requests now costs almost nothing instead
  of ~4 s per song.
