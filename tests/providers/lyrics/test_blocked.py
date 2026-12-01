from types import SimpleNamespace

import pytest

from spotdl.providers.lyrics.base import (
    MAX_FAILURES,
    LyricsBlockedError,
    LyricsProvider,
)


class FakeProvider(LyricsProvider):
    """
    Lyrics provider that fails the way it is told to
    """

    def __init__(self, error=None):
        super().__init__()
        self.error = error
        self.calls = 0

    def get_results(self, name, artists, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error

        return {f"{name} - {', '.join(artists)}": "url"}

    def extract_lyrics(self, url, **kwargs):
        return "la la la"


def test_blocked_provider_is_skipped():
    """
    One "you are blocked" answer stops further requests for this run
    """

    provider = FakeProvider(LyricsBlockedError("Received HTTP 429"))

    assert provider.get_lyrics("Song", ["Artist"]) is None
    assert provider.blocked is True

    assert provider.get_lyrics("Other", ["Artist"]) is None
    assert provider.calls == 1


def test_repeated_failures_block_provider():
    """
    Ordinary errors only block after MAX_FAILURES lookups in a row
    """

    provider = FakeProvider(RuntimeError("boom"))

    for _ in range(MAX_FAILURES):
        assert provider.blocked is False
        provider.get_lyrics("Song", ["Artist"])

    assert provider.blocked is True
    provider.get_lyrics("Song", ["Artist"])
    assert provider.calls == MAX_FAILURES


def test_success_resets_failures():
    """
    A lookup that works forgives the failures before it
    """

    provider = FakeProvider(RuntimeError("boom"))
    provider.get_lyrics("Song", ["Artist"])
    assert provider.failures == 1

    provider.error = None
    assert provider.get_lyrics("Song", ["Artist"]) == "la la la"
    assert provider.failures == 0
    assert provider.blocked is False


@pytest.mark.parametrize("status_code", [401, 403, 429])
def test_check_response_blocked(status_code):
    """
    Refusals raise LyricsBlockedError
    """

    provider = FakeProvider()
    resp = SimpleNamespace(status_code=status_code, ok=False, url="https://x")

    with pytest.raises(LyricsBlockedError):
        provider.check_response(resp)


def test_check_response_other():
    """
    Other failures raise a plain RuntimeError and good answers nothing
    """

    provider = FakeProvider()

    provider.check_response(SimpleNamespace(status_code=200, ok=True, url="u"))

    with pytest.raises(RuntimeError) as exc_info:
        provider.check_response(SimpleNamespace(status_code=500, ok=False, url="u"))

    assert not isinstance(exc_info.value, LyricsBlockedError)
