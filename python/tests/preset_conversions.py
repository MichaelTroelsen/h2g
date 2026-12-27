"""One conversion per (file, options) in a test process, and the per-song list.

The corpus walks ask the same question of the same bytes: the tables walk, the
pattern-count walk, the packed-size walk and the two-readers walk all convert
every tune under its shipped presets. Split into one case per tune, the cases
of one worker share the conversion through here.

Only for tests that run the converter AS IT IS. A test that monkeypatches the
converter (a spy, a disabled rule) must call `convert` itself: the key holds
the inputs, not the state of the code, and a cached blob would answer for code
that never ran.

The key is the path and the repr of every option, so two option sets cannot
share an entry. What comes back is `bytes`, which no test can mutate. A
conversion that raises is not cached and raises again for the next caller.
"""
from corpus import CORPUS

import fidelity as F

# A missing corpus still yields one case per function, so that it reports what
# it always did (`needs_corpus`, or the test's own early return) rather than
# pytest's "got empty parameter set".
NO_CORPUS = "no-corpus"
SONGS = sorted(p.name for p in CORPUS.glob("*.sid")) or [NO_CORPUS]

_BLOBS: dict = {}


def preset_convert(path, opts: dict) -> bytes:
    """`convert(path, **opts)` with a silent log, once per process."""
    key = (str(path), repr(sorted(opts.items())))
    if key not in _BLOBS:
        _BLOBS[key] = F.convert(str(path), log=lambda m: None, **opts)
    return _BLOBS[key]
