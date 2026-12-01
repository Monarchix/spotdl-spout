import asyncio
import threading
import time
from types import SimpleNamespace

from spotdl.download import downloader as downloader_module
from spotdl.download.downloader import Downloader


def make_downloader(search_lyrics, blocked=False):
    """
    Just enough of a Downloader to run the lyrics helpers
    """

    fake = SimpleNamespace(
        lyrics_providers=[SimpleNamespace(blocked=blocked, name="Fake")],
        search_lyrics=search_lyrics,
    )
    fake.start_lyrics_search = lambda song, loop: Downloader.start_lyrics_search(
        fake, song, loop
    )
    fake.collect_lyrics = lambda song, task: Downloader.collect_lyrics(fake, song, task)

    return fake


def make_song():
    return SimpleNamespace(display_name="Artist - Song", lyrics=None)


def test_lyrics_search_does_not_block():
    """
    The search runs in the background and its result lands on the song
    """

    release = threading.Event()

    def search_lyrics(_song):
        release.wait(5)
        return "la la la"

    async def scenario():
        fake = make_downloader(search_lyrics)
        song = make_song()

        started = time.monotonic()
        task = fake.start_lyrics_search(song, asyncio.get_running_loop())
        assert time.monotonic() - started < 1
        assert song.lyrics is None

        release.set()
        await fake.collect_lyrics(song, task)
        return song

    assert asyncio.run(scenario()).lyrics == "la la la"


def test_slow_lyrics_are_given_up(monkeypatch):
    """
    A search that outlives its budget is dropped instead of awaited
    """

    monkeypatch.setattr(downloader_module, "LYRICS_BUDGET", 0.2)
    release = threading.Event()

    def search_lyrics(_song):
        release.wait(5)
        return "too late"

    async def scenario():
        fake = make_downloader(search_lyrics)
        song = make_song()

        task = fake.start_lyrics_search(song, asyncio.get_running_loop())
        started = time.monotonic()
        await fake.collect_lyrics(song, task)
        waited = time.monotonic() - started

        release.set()
        await asyncio.sleep(0.1)
        return song, waited

    song, waited = asyncio.run(scenario())
    assert song.lyrics is None
    assert waited < 2


def test_lyrics_errors_are_swallowed():
    """
    A crashing provider never fails the download
    """

    def search_lyrics(_song):
        raise RuntimeError("boom")

    async def scenario():
        fake = make_downloader(search_lyrics)
        song = make_song()
        task = fake.start_lyrics_search(song, asyncio.get_running_loop())
        await fake.collect_lyrics(song, task)
        return song

    assert asyncio.run(scenario()).lyrics is None


def test_no_search_when_all_providers_blocked():
    """
    Nothing is started once every provider is known to be blocked
    """

    def search_lyrics(_song):
        raise AssertionError("should not be called")

    async def scenario():
        fake = make_downloader(search_lyrics, blocked=True)
        song = make_song()
        task = fake.start_lyrics_search(song, asyncio.get_running_loop())
        assert task is None
        await fake.collect_lyrics(song, task)
        return song

    assert asyncio.run(scenario()).lyrics is None
