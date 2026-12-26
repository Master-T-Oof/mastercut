"""Test MasterCut: `python tests/run.py [word ...]` (only the tests with one of these words in their name).
Free and local: nothing is downloaded or sent, nothing written to your ads. About a minute or two."""
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent


def names(suite):
    for t in suite:
        yield from names(t) if isinstance(t, unittest.TestSuite) else [t.id()]


def one(name):
    t = time.time()
    r = subprocess.run([sys.executable, "-W", "ignore", "-m", "unittest", name], cwd=HERE, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    print(f"{'ok    ' if not r.returncode else 'FAILED'} {name}  ({time.time() - t:.0f} s)", flush=True)
    return name, r.returncode, r.stderr


def main():
    sys.path.insert(0, str(HERE))
    todo = [n for n in names(unittest.defaultTestLoader.discover(str(HERE)))
            if not sys.argv[1:] or any(w in n for w in sys.argv[1:])]
    if not todo:
        sys.exit("no test with that name")
    with ThreadPoolExecutor(max(2, min(6, (os.cpu_count() or 4) // 2))) as pool:
        results = list(pool.map(one, todo))
    bad = [r for r in results if r[1]]
    for name, _, err in bad:
        print(f"\n===== {name}\n{err[-1800:]}")
    print(f"\n{len(results) - len(bad)} of {len(results)} passed")
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
