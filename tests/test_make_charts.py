"""scripts/make_charts.py: the hand-written PNG encoder round-trips pixels exactly."""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("make_charts", REPO / "scripts" / "make_charts.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def test_encode_png_round_trips_and_has_no_metadata():
    w, h = 7, 3
    rgb = bytes((x * 37 + y * 11 + c * 5) % 256 for y in range(h) for x in range(w) for c in range(3))
    data = M.encode_png(rgb, w, h)
    im = Image.open(io.BytesIO(data))
    im.load()
    assert im.mode == "RGB" and im.size == (w, h)
    assert im.tobytes() == rgb
    assert im.info == {}
    assert M.encode_png(rgb, w, h) == data


def test_committed_charts_regenerate_byte_identical():
    assert M.main(["--check"]) == 0
