import json
import sys
import time
from types import SimpleNamespace

import pytest

from spotdl.utils import spotify_free


def test_extract_hashes():
    """
    Query and mutation hashes are both found, other strings are ignored
    """

    js_code = (
        'foo("getTrack","query","' + "a" * 64 + '",null),'
        'bar("addToPlaylist","mutation","' + "b" * 64 + '"),'
        '("tooShort","query","abc")'
    )

    assert spotify_free.extract_hashes(js_code) == {
        "getTrack": "a" * 64,
        "addToPlaylist": "b" * 64,
    }


def test_extract_chunk_names():
    """
    Chunk file names are built as <name>.<hash>.js from the 4th and 5th maps
    """

    maps = [
        '{1:"x"}',
        '{2:"y"}',
        '{3:"z"}',
        '{10:"aaaa1111",11:"bbbb2222"}',
        '{10:"xpui-routes-album",11:"xpui-routes-track",12:"no-hash"}',
    ]
    js_code = ";".join(f"var m{i}={value}" for i, value in enumerate(maps))

    assert spotify_free.extract_chunk_names(js_code) == [
        "xpui-routes-album.aaaa1111.js",
        "xpui-routes-track.bbbb2222.js",
    ]
    assert spotify_free.extract_chunk_names("no maps here") == []


def test_cache_roundtrip(tmp_path):
    """
    The session file survives a write/read cycle and bad files read as empty
    """

    path = tmp_path / "nested" / "session.json"
    data = {"version": spotify_free.CACHE_VERSION, "hashes": {"getTrack": "a" * 64}}

    spotify_free._write_cache(path, data)
    assert spotify_free._read_cache(path) == data
    assert list(path.parent.iterdir()) == [path]

    path.write_text("{not json", encoding="utf-8")
    assert spotify_free._read_cache(path) == {}

    path.write_text(json.dumps({"version": -1}), encoding="utf-8")
    assert spotify_free._read_cache(path) == {}

    assert spotify_free._read_cache(None) == {}
    spotify_free._write_cache(None, data)


def test_cache_path_env(monkeypatch, tmp_path):
    """
    SPOTDL_FREE_CACHE overrides the session file location
    """

    target = tmp_path / "custom.json"
    monkeypatch.setenv(spotify_free.CACHE_ENV, str(target))

    assert spotify_free.get_free_cache_path() == target

    monkeypatch.delenv(spotify_free.CACHE_ENV)
    assert spotify_free.get_free_cache_path().name == "spotify-web-session.json"


def response(status_code, body):
    return SimpleNamespace(
        status_code=status_code,
        response=body,
        fail=not 200 <= status_code <= 302,
    )


@pytest.mark.parametrize(
    "last_response, expected",
    [
        (None, True),
        (response(400, "bad request"), True),
        (response(401, None), True),
        (response(403, None), False),
        (response(412, {}), True),
        (response(404, {}), False),
        (response(429, "slow down"), False),
        (response(200, "not json"), True),
        (response(200, {"errors": [{"message": "PersistedQueryNotFound"}]}), True),
        (
            response(200, {"data": {"playlistV2": {"__typename": "NotFound"}}}),
            False,
        ),
    ],
)
def test_query_was_rejected(last_response, expected):
    """
    Only answers that look like an unknown query ask for fresh hashes
    """

    base = SimpleNamespace(last_response=last_response)

    assert spotify_free._query_was_rejected(base) is expected


def test_deferred_import(monkeypatch, tmp_path):
    """
    A deferred module is only imported when one of its attributes is used
    """

    (tmp_path / "spotdl_lazy_probe.py").write_text(
        "import time\nLOADED_AT = time.time()\nVALUE = 42\n", encoding="utf-8"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "spotdl_lazy_probe", raising=False)

    before = time.time()
    spotify_free._defer_import("spotdl_lazy_probe")
    stub = sys.modules["spotdl_lazy_probe"]
    assert isinstance(stub, spotify_free._DeferredModule)
    assert "VALUE" not in vars(stub)

    import spotdl_lazy_probe  # pylint: disable=import-error,import-outside-toplevel

    assert spotdl_lazy_probe.VALUE == 42
    assert spotdl_lazy_probe.LOADED_AT >= before
    assert not isinstance(
        sys.modules["spotdl_lazy_probe"], spotify_free._DeferredModule
    )

    # A module that does not exist is left alone
    spotify_free._defer_import("spotdl_module_that_does_not_exist")
    assert "spotdl_module_that_does_not_exist" not in sys.modules

    monkeypatch.delitem(sys.modules, "spotdl_lazy_probe", raising=False)
