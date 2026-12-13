"""Pause camera-only unlocks after repeated unlocks without entry."""
from src.backend.decisions import (
    build_unlock_inside_conditions,
    camera_unlock_paused,
    register_unlock_miss,
)


def test_third_miss_in_window_starts_pause():
    misses, until = register_unlock_miss([], 100.0)
    assert misses == [100.0] and until == 0.0
    misses, until = register_unlock_miss(misses, 200.0)
    assert misses == [100.0, 200.0] and until == 0.0
    misses, until = register_unlock_miss(misses, 300.0)
    assert misses == [] and until == 600.0


def test_old_misses_drop_out_of_window():
    misses, until = register_unlock_miss([100.0, 200.0], 801.0)
    assert misses == [801.0] and until == 0.0


def test_rule_disabled_and_bad_input():
    assert register_unlock_miss([1.0, 2.0], 3.0, max_misses=0) == ([], 0.0)
    assert register_unlock_miss([1.0, 2.0], 3.0, pause_s=0) == ([], 0.0)
    assert register_unlock_miss(["x", None, 2.0], 3.0, max_misses=3) == ([2.0, 3.0], 0.0)
    assert register_unlock_miss([], 3.0, window_s="x") == ([], 0.0)


def test_future_timestamps_ignored():
    misses, until = register_unlock_miss([500.0, 600.0], 100.0)
    assert misses == [100.0] and until == 0.0


def test_pause_blocks_camera_only_and_rfid_bypasses():
    assert camera_unlock_paused(600.0, 599.9, None) is True
    assert camera_unlock_paused(600.0, 600.0, None) is False
    assert camera_unlock_paused(600.0, 300.0, "900263000123456") is False
    assert camera_unlock_paused(0.0, 300.0, None) is False
    assert camera_unlock_paused("x", 300.0, None) is False


def test_condition_key_default_and_blocking():
    base = dict(
        motion_outside=True, tag_id_valid=True, inside_locked=True, mouse_check=True,
        outside_locked=True, no_unlock_queued=True, no_prey_within_timeout_effective=True,
        not_manually_locked=True,
    )
    assert build_unlock_inside_conditions(**base)["not_in_miss_pause"] is True
    c = build_unlock_inside_conditions(**base, not_in_miss_pause=False)
    assert not all(c.values())


def test_pause_and_window_are_capped_and_non_finite_disables():
    misses, until = register_unlock_miss([1.0, 2.0], 3.0, pause_s=86400.0)
    assert until == 3603.0
    assert register_unlock_miss([1.0, 2.0], 3.0, pause_s=float("inf")) == ([], 0.0)
    assert register_unlock_miss([1.0, 2.0], 3.0, window_s=float("nan")) == ([], 0.0)
    assert register_unlock_miss(["1"], 2.0, max_misses="3") == ([1.0, 2.0], 0.0)


def test_turning_rule_off_ends_running_pause():
    assert camera_unlock_paused(600.0, 300.0, None, enabled=3) is True
    assert camera_unlock_paused(600.0, 300.0, None, enabled=0) is False
    assert camera_unlock_paused(600.0, 300.0, None, enabled="x") is False


def test_ui_settings_round_trip():
    from src.server_ui.configuration import camera_unlock_miss_settings_from_ui as f
    # unchanged fields keep hand-tuned values
    assert f(15, 90.0, True, 10, 2) == (15, 90.0)
    assert f(1, 0.0, True, 2, 5) == (1, 0.0)
    # empty fields keep stored values, switch off -> 0
    assert f(4, 600.0, True, None, None) == (4, 600.0)
    assert f(4, 600.0, False, 4, 10) == (0, 600.0)
    # new values are clamped
    assert f(0, 300.0, True, 99, 120) == (10, 3600.0)
    assert f(0, 300.0, True, 3, 5) == (3, 300.0)
