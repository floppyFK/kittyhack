"""Live-view overlay clock: state follows the picture, no own timer."""

from datetime import datetime
from pathlib import Path

from src.server_ui.session_setup import _build_clock_state, _live_view_clock_html

FRAME_DT = datetime(2026, 12, 11, 12, 34, 56)


def test_build_clock_state_visible_formats_timestamp():
    state = _build_clock_state(True, FRAME_DT, 5.0, 3)
    assert state == {
        "visible": True,
        "ts": "12:34:56",
        "interval_s": 5.0,
        "cycle": 3,
    }


def test_build_clock_state_no_picture_stays_hidden():
    # No connection / frozen stream: caller passes visible=False.
    assert _build_clock_state(False, FRAME_DT, 5.0, 1)["visible"] is False
    assert _build_clock_state(False, FRAME_DT, 5.0, 1)["ts"] == ""
    # Visible flag without a frame timestamp must not invent a time.
    assert _build_clock_state(True, None, 5.0, 1)["visible"] is False


def test_clock_html_hidden_renders_empty():
    assert _live_view_clock_html(None) == ""
    assert _live_view_clock_html({}) == ""
    assert _live_view_clock_html(_build_clock_state(False, FRAME_DT, 5.0, 1)) == ""


def test_clock_html_progress_only_above_one_second():
    html = _live_view_clock_html(_build_clock_state(True, FRAME_DT, 5.0, 1))
    assert "12:34:56" in html
    assert "kh-clock-progress" in html
    assert "--kh-clock-interval:5.000s" in html

    for interval in (0.1, 0.5, 1.0):
        fast = _live_view_clock_html(_build_clock_state(True, FRAME_DT, interval, 1))
        assert "12:34:56" in fast
        assert "kh-clock-progress" not in fast
        assert "--kh-clock-interval" not in fast


def test_clock_state_cycle_changes_trigger_rerender():
    first = _build_clock_state(True, FRAME_DT, 5.0, 1)
    second = _build_clock_state(True, FRAME_DT, 5.0, 2)
    assert first != second
    assert first["ts"] == second["ts"]


def test_clock_css_has_progress_animation():
    css = (Path(__file__).resolve().parents[2] / "www" / "styles.css").read_text(
        encoding="utf-8"
    )
    assert ".kh-clock-progress" in css
    assert "@keyframes kh-clock-progress" in css
    assert "prefers-reduced-motion" in css
