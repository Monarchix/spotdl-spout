import io
import logging
from pathlib import Path

import pytest

from spotdl.console import download as download_module
from spotdl.console.download import download, download_in_batches, iter_queries


class FakeProgress:
    def __init__(self):
        self.resets = 0

    def reset(self):
        self.resets += 1


class FakeDownloader:
    """
    Downloader that "downloads" every song whose name does not start with bad
    """

    def __init__(self, batch=True):
        self.settings = {
            "batch": batch,
            "ytm_data": False,
            "playlist_numbering": False,
            "ignore_albums": None,
            "album_type": None,
            "playlist_retain_track_cover": False,
        }
        self.errors = ["left over from an earlier query"]
        self.progress_handler = FakeProgress()
        self.batches = []

    def download_multiple_songs(self, songs):
        self.batches.append(list(songs))
        return [
            (song, None if song.startswith("bad") else Path(f"{song}.mp3"))
            for song in songs
        ]


@pytest.fixture()
def fake_search(monkeypatch):
    def fake_get_simple_songs(query, **_):
        (request,) = query
        if request == "broken":
            raise ValueError("Playlist not found")

        return [f"{request}-1", f"bad-{request}-2"]

    monkeypatch.setattr(download_module, "get_simple_songs", fake_get_simple_songs)


def test_iter_queries_reads_stream():
    """
    A "-" is replaced by the non-empty lines of the stream, in place
    """

    stream = io.StringIO("two\n\n  three  \n")

    assert list(iter_queries(["one", "-", "four"], stream)) == [
        "one",
        "two",
        "three",
        "four",
    ]


def test_batches_run_one_query_at_a_time(fake_search, caplog):
    """
    Every query is downloaded on its own and a failing query does not stop the run
    """

    caplog.set_level(logging.INFO, logger="spotdl.console.download")
    downloader = FakeDownloader()

    failed = download_in_batches(["a", "broken", "b"], downloader)

    assert failed == 1
    assert downloader.batches == [["a-1", "bad-a-2"], ["b-1", "bad-b-2"]]
    assert downloader.progress_handler.resets == 3
    assert downloader.errors == []

    messages = [record.getMessage() for record in caplog.records]
    assert messages[0].startswith("Query done: a | songs=2 downloaded=1 failed=1 | ")
    assert messages[1] == "broken - ValueError: Playlist not found"
    assert messages[2] == "Query failed: broken"
    assert messages[3].startswith("Query done: b | songs=2 downloaded=1 failed=1 | ")


def test_download_uses_batches_for_stdin(fake_search, monkeypatch):
    """
    A "-" query turns batch mode on, and a failed query gives exit code 1
    """

    downloader = FakeDownloader(batch=False)
    monkeypatch.setattr("sys.stdin", io.StringIO("a\nbroken\n"))

    with pytest.raises(SystemExit) as exc_info:
        download(["-"], downloader)

    assert exc_info.value.code == 1
    assert downloader.batches == [["a-1", "bad-a-2"]]


def test_download_without_batch_is_unchanged(monkeypatch):
    """
    Without --batch all queries are resolved first and downloaded together
    """

    calls = []

    def fake_get_simple_songs(query, **_):
        calls.append(list(query))
        return ["song"]

    monkeypatch.setattr(download_module, "get_simple_songs", fake_get_simple_songs)
    downloader = FakeDownloader(batch=False)

    download(["a", "b"], downloader)

    assert calls == [["a", "b"]]
    assert downloader.batches == [["song"]]
    assert downloader.progress_handler.resets == 0
