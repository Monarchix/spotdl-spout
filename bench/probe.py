"""Time free-client lookups: python bench/probe.py <kind> <id> [...]"""

import logging, os, sys, time

logging.basicConfig(
    level=logging.DEBUG if os.environ.get("PROBE_DEBUG") else logging.WARNING
)
t0 = time.perf_counter()
from spotdl.utils.spotify import SpotifyClient

SpotifyClient.init(
    client_id="",
    client_secret="",
    proxy=os.environ.get("BENCH_PROXY") or None,
)
c = SpotifyClient()
print(f"init {time.perf_counter()-t0:.2f}s")
args = sys.argv[1:]
for kind, ident in zip(args[::2], args[1::2]):
    t = time.perf_counter()
    try:
        r = getattr(c, kind)(ident)
        desc = (
            r.get("name")
            if isinstance(r, dict) and "name" in r
            else (
                f"{len(r.get('items', []))} items" if isinstance(r, dict) else type(r)
            )
        )
        print(f"{kind} {ident}: {time.perf_counter()-t:.2f}s -> {desc}")
    except Exception as e:
        print(
            f"{kind} {ident}: {time.perf_counter()-t:.2f}s !! {type(e).__name__}: {e}"
        )
