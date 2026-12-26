"""Shared by the tests: small clips, frame readers, and running a command function without its printing."""
import contextlib, io, subprocess, sys, tempfile, unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "mastercut"
sys.path.insert(0, str(TOOLS))

import numpy as np


class TempCase(unittest.TestCase):
    """Every test works in its own temporary folder; nothing is written to the project."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="vd_test_", ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name).resolve()


def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *map(str, args)], check=True)


def clip(path, seconds=1.0, size="160x120", rate=24, audio=None, source="testsrc2"):
    """A test clip; `audio` is the length of its sound track in seconds."""
    src = ["-f", "lavfi", "-i", f"{source}{'=' if '=' not in source else ':'}s={size}:r={rate}:d={seconds}"]
    if audio:
        src += ["-f", "lavfi", "-i", f"sine=d={audio}"]
    ff(*src, "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", path)
    return path


def frames(path, w, h):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-fps_mode", "passthrough", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3).astype(np.int16)


def quiet(fn, *args):
    """(what it printed, the exit message or code, None when it ended normally)."""
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            fn(*args)
    except SystemExit as e:
        return out.getvalue(), e.code
    return out.getvalue(), None
