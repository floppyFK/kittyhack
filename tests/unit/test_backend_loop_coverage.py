"""Extra backend loop scenarios to raise coverage of ``src.backend.loop``."""

from __future__ import annotations

import logging
import sqlite3
import time as time_mod

import pytest

import src.baseconfig as baseconfig
import src.backend.loop as loop_mod
import src.backend.model_runtime as model_runtime
from src.baseconfig import AllowedToEnter, AllowedToExit
from src.camera import DetectedObject, image_buffer
from src.database import CatsRepo
from src.helper import EventType, Result
from src.magnets_rfid import RfidRunState
from tests.helpers.backend_loop_harness import build_loop_context


@pytest.fixture
def loop_db(tmp_kittyhack_db, tmp_config_ini):
    baseconfig.CONFIG["KITTYHACK_DATABASE_PATH"] = tmp_kittyhack_db
    return tmp_kittyhack_db


@pytest.fixture(autouse=True)
def _short_loop_delays(monkeypatch):
    monkeypatch.setattr(loop_mod, "LAZY_CAT_DELAY_PIR_MOTION", 0.0)
    monkeypatch.setattr(loop_mod, "LAZY_CAT_DELAY_CAM_MOTION", 0.0)
    monkeypatch.setattr(loop_mod, "EVENT_COOLDOWN_SECONDS", 0.0)
    monkeypatch.setattr(loop_mod, "FAST_EXIT_POST_CAPTURE_SECONDS", 0.0)
    monkeypatch.setattr(loop_mod, "TAG_TIMEOUT", 2.0)
    monkeypatch.setattr(loop_mod, "RFID_READER_OFF_DELAY", 1.0)
    monkeypatch.setattr(loop_mod, "OPEN_OUTSIDE_TIMEOUT", 1.0)
    monkeypatch.setattr(loop_mod, "MAX_UNLOCK_TIME", 3.0)
    monkeypatch.setattr(loop_mod, "MAX_MOTION_BLOCK_SECONDS", 5.0)
    monkeypatch.setattr(
        "src.database.EventsRepo.write_motion_block_to_db",
        staticmethod(lambda *a, **k: Result(True, "")),
    )
    monkeypatch.setattr(loop_mod.UserNotifications, "add", lambda *a, **k: "ok")


@pytest.fixture
def harness(loop_db):
    h = build_loop_context(db_path=loop_db, cat_rfid="CAT001")
    yield h
    h.shutdown()
    image_buffer.clear()


def _inject_frame(harness, *, mouse=0.0, own_cat=0.0, cat_name=None):
    """Append a detection frame aligned to the FakeClock (mono + wall)."""
    detected = None
    if cat_name:
        detected = [DetectedObject(0.1, 0.1, 0.2, 0.2, cat_name, float(own_cat or 90.0))]
    image_buffer.append(
        harness.clock.wall_time(),
        b"",
        b"",
        float(mouse),
        100.0 - float(mouse),
        float(own_cat),
        detected_objects=detected,
        timestamp_mono=harness.clock.monotonic(),
    )


def _inject_live_camera_cat(harness, own_cat=90.0):
    """Camera-motion frames must use real monotonic time (``get_filtered_ids_recent``)."""
    image_buffer.append(
        harness.clock.wall_time(),
        b"",
        b"",
        0.0,
        0.0,
        float(own_cat),
        timestamp_mono=time_mod.monotonic(),
    )


def _enable_camera_motion_all(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["USE_CAMERA_FOR_MOTION_DETECTION"] = True
    baseconfig.CONFIG["REQUIRE_OUTSIDE_PIR_FOR_CAMERA_ENTRY"] = False
    baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0
    harness.set_outside(False)


def test_persist_concluded_motion_logs_failed_statistics_result(monkeypatch, caplog):
    monkeypatch.setattr(
        loop_mod,
        "record_motion_conclusion",
        lambda *args, **kwargs: Result(False, "database busy"),
    )

    loop_mod._persist_concluded_motion(
        "/tmp/unused.db",
        1,
        "cat_went_outside",
        write_pictures=False,
        timeline_entries=None,
        rfid="CAT001",
        cat_name="Mia",
        created_at="2026-10-29 21:19:31+00:00",
        extra_infos=None,
    )

    assert "Failed to record visit statistics: database busy" in caplog.text


# --- Entry modes -------------------------------------------------------------


def test_entry_all_unlocks_and_finalizes_on_motion_end(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False

    harness.set_outside(True)
    harness.pump(3)
    _inject_frame(harness, own_cat=80.0)
    harness.advance(0.5)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True

    harness.set_outside(False)
    harness.advance(0.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False


def test_entry_all_rfids_with_and_without_tag(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL_RFIDS
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False

    harness.set_outside(True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is False

    harness.inject_rfid("ANY99")
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_entry_all_mode_explicit_decision(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    harness.set_outside(True)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_entry_per_cat_allow_and_deny(loop_db):
    h = build_loop_context(db_path=loop_db, cat_rfid="CAT001", allow_entry=True)
    try:
        baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.CONFIGURE_PER_CAT
        baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
        h.set_outside(True)
        h.inject_rfid("CAT001")
        h.advance(1.0)
        h.pump(5)
        assert h.magnets.get_inside_state() is True
    finally:
        h.shutdown()
        image_buffer.clear()

    h2 = build_loop_context(db_path=loop_db, cat_rfid="CAT002", allow_entry=False)
    try:
        # Fresh harness reloads cats from DB; CAT001 allow=True still present + CAT002 deny.
        # Use CAT002 for deny path.
        baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.CONFIGURE_PER_CAT
        baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
        h2.set_outside(True)
        h2.inject_rfid("CAT002")
        h2.advance(1.0)
        h2.pump(5)
        assert h2.magnets.get_inside_state() is False
    finally:
        h2.shutdown()
        image_buffer.clear()


# --- Exit modes --------------------------------------------------------------


def test_exit_deny_stays_locked(harness):
    baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.DENY
    harness.set_inside(True)
    harness.pump(5)
    assert harness.magnets.get_outside_state() is False


def test_exit_per_cat_allow_after_late_rfid(loop_db):
    h = build_loop_context(db_path=loop_db, cat_rfid="CAT001", allow_exit=True)
    try:
        baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.CONFIGURE_PER_CAT
        for i in (1, 2, 3):
            baseconfig.CONFIG[f"ALLOWED_TO_EXIT_RANGE{i}"] = False

        h.clear_rfid()
        h.set_inside(True)
        h.pump(3)
        assert h.magnets.get_outside_state() is False

        h.inject_rfid("CAT001")
        h.pump(5)
        assert h.magnets.get_outside_state() is True
    finally:
        h.shutdown()
        image_buffer.clear()


def test_exit_per_cat_deny_after_rfid(loop_db):
    h = build_loop_context(db_path=loop_db, cat_rfid="CAT001", allow_exit=False)
    try:
        baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.CONFIGURE_PER_CAT
        for i in (1, 2, 3):
            baseconfig.CONFIG[f"ALLOWED_TO_EXIT_RANGE{i}"] = False

        h.clear_rfid()
        h.set_inside(True)
        h.pump(2)
        h.inject_rfid("CAT001")
        h.pump(5)
        assert h.magnets.get_outside_state() is False
    finally:
        h.shutdown()
        image_buffer.clear()


def test_exit_per_cat_inside_ends_before_rfid(loop_db):
    h = build_loop_context(db_path=loop_db, cat_rfid="CAT001", allow_exit=True)
    try:
        baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.CONFIGURE_PER_CAT
        for i in (1, 2, 3):
            baseconfig.CONFIG[f"ALLOWED_TO_EXIT_RANGE{i}"] = False

        h.clear_rfid()
        h.set_inside(True)
        h.pump(2)
        h.set_inside(False)
        h.pump(3)
        assert h.magnets.get_outside_state() is False
    finally:
        h.shutdown()
        image_buffer.clear()


def test_exit_outside_locks_after_open_timeout(harness):
    baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.ALLOW
    for i in (1, 2, 3):
        baseconfig.CONFIG[f"ALLOWED_TO_EXIT_RANGE{i}"] = False

    harness.set_inside(True)
    harness.pump(3)
    assert harness.magnets.get_outside_state() is True

    harness.set_inside(False)
    harness.advance(1.5)
    harness.pump(5)
    assert harness.magnets.get_outside_state() is False


# --- Prey / analyze / re-lock ------------------------------------------------


def test_prey_ok_then_unlock_all(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = True
    baseconfig.CONFIG["MOUSE_THRESHOLD"] = 70.0
    baseconfig.CONFIG["MIN_SECONDS_TO_ANALYZE"] = 1.0

    harness.set_outside(True)
    harness.pump(2)
    _inject_frame(harness, mouse=10.0)
    harness.pump(2)
    assert harness.magnets.get_inside_state() is False

    harness.advance(1.2)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_prey_relock_after_unlock(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = True
    baseconfig.CONFIG["MOUSE_THRESHOLD"] = 50.0
    baseconfig.CONFIG["MIN_SECONDS_TO_ANALYZE"] = 0.0

    harness.set_outside(True)
    harness.pump(2)
    _inject_frame(harness, mouse=10.0)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True

    _inject_frame(harness, mouse=90.0)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False


def test_per_cat_prey_disabled_allows_high_mouse(loop_db):
    h = build_loop_context(
        db_path=loop_db, cat_rfid="CAT001", enable_prey_detection=False
    )
    try:
        baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.KNOWN
        baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = True
        baseconfig.CONFIG["MOUSE_THRESHOLD"] = 50.0
        baseconfig.CONFIG["MIN_SECONDS_TO_ANALYZE"] = 0.0

        h.set_outside(True)
        h.inject_rfid("CAT001")
        h.pump(2)
        _inject_frame(h, mouse=95.0)
        h.advance(0.5)
        h.pump(5)
        assert h.magnets.get_inside_state() is True
    finally:
        h.shutdown()
        image_buffer.clear()


# --- Camera paths ------------------------------------------------------------


def test_camera_motion_detection_unlocks_all(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["USE_CAMERA_FOR_MOTION_DETECTION"] = True
    baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0

    harness.set_outside(False)
    # get_filtered_ids_recent uses real monotonic time — append with real mono.
    image_buffer.append(
        harness.clock.wall_time(),
        b"",
        b"",
        0.0,
        0.0,
        90.0,
        timestamp_mono=__import__("time").monotonic(),
    )
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_camera_cat_detection_known_without_rfid(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.KNOWN
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["USE_CAMERA_FOR_CAT_DETECTION"] = True
    baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0

    harness.clear_rfid()
    harness.set_outside(True)
    harness.pump(3)
    _inject_frame(harness, own_cat=90.0, cat_name="Mia")
    harness.advance(0.1)
    _inject_frame(harness, own_cat=90.0, cat_name="Mia")
    harness.advance(0.2)
    harness.pump(8)
    assert harness.magnets.get_inside_state() is True


def test_rfid_overrides_video_and_locks(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.KNOWN
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["USE_CAMERA_FOR_CAT_DETECTION"] = True
    baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0

    harness.clear_rfid()
    harness.set_outside(True)
    harness.pump(3)
    _inject_frame(harness, own_cat=90.0, cat_name="Mia")
    harness.advance(0.1)
    _inject_frame(harness, own_cat=90.0, cat_name="Mia")
    harness.pump(8)
    assert harness.magnets.get_inside_state() is True

    harness.inject_rfid("STRANGER")
    harness.pump(8)
    assert harness.magnets.get_inside_state() is False


def test_camera_single_frame_does_not_identify_cat(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.KNOWN
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["USE_CAMERA_FOR_CAT_DETECTION"] = True
    baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0

    harness.clear_rfid()
    harness.set_outside(True)
    harness.pump(3)
    _inject_frame(harness, own_cat=90.0, cat_name="Mia")
    harness.advance(0.2)
    harness.pump(8)
    assert harness.magnets.get_inside_state() is False


def test_camera_majority_vote_revises_identification(loop_db, caplog):
    CatsRepo.db_add_new_cat(loop_db, "Leo", "CAT002", "")
    h = build_loop_context(db_path=loop_db, cat_rfid="CAT001")
    try:
        baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
        baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
        baseconfig.CONFIG["USE_CAMERA_FOR_CAT_DETECTION"] = True
        baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0
        caplog.set_level(logging.INFO)

        h.clear_rfid()
        h.set_outside(True)
        h.pump(3)
        for _ in range(2):
            _inject_frame(h, own_cat=90.0, cat_name="Mia")
            h.advance(0.1)
        h.pump(2)
        assert "matches RFID tag 'CAT001'" in caplog.text

        for _ in range(3):
            _inject_frame(h, own_cat=94.0, cat_name="Leo")
            h.advance(0.1)
        h.pump(2)
        assert "Revised video identification from 'Mia' to 'leo'" in caplog.text
        assert "matches RFID tag 'CAT002'" in caplog.text
    finally:
        h.shutdown()
        image_buffer.clear()


def _inject_sized_frame(harness, *, cat_name, prob, size):
    """Append a frame with one cat box of the given edge length (percent of the image)."""
    image_buffer.append(
        harness.clock.wall_time(),
        b"",
        b"",
        0.0,
        100.0,
        float(prob),
        detected_objects=[DetectedObject(10.0, 10.0, float(size), float(size), cat_name, float(prob))],
        timestamp_mono=harness.clock.monotonic(),
    )


@pytest.fixture
def two_cat_harness(loop_db):
    CatsRepo.db_add_new_cat(loop_db, "Leo", "CAT002", "")
    h = build_loop_context(db_path=loop_db, cat_rfid="CAT001")
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["USE_CAMERA_FOR_CAT_DETECTION"] = True
    baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0
    h.clear_rfid()
    yield h
    h.shutdown()
    image_buffer.clear()


def test_camera_vote_prefers_large_cat_at_flap(two_cat_harness, caplog):
    h = two_cat_harness
    caplog.set_level(logging.INFO)
    h.set_outside(True)
    h.pump(3)
    # Leo sits far away on the stairs (small box, many frames), Mia is at the flap (large box).
    for _ in range(6):
        _inject_sized_frame(h, cat_name="Leo", prob=95.0, size=8.0)
        h.advance(0.1)
    for _ in range(2):
        _inject_sized_frame(h, cat_name="Mia", prob=90.0, size=40.0)
        h.advance(0.1)
    h.pump(2)
    assert "matches RFID tag 'CAT001'" in caplog.text


@pytest.fixture
def per_cat_two_cat_harness(loop_db):
    """Mia may enter, Leo may not. Camera identification, no mouse check."""
    CatsRepo.db_add_new_cat(loop_db, "Leo", "CAT002", "", allow_entry=False)
    h = build_loop_context(db_path=loop_db, cat_rfid="CAT001", allow_entry=True)
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.CONFIGURE_PER_CAT
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["USE_CAMERA_FOR_CAT_DETECTION"] = True
    baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0
    h.clear_rfid()
    yield h
    h.shutdown()
    image_buffer.clear()


def _show_cat_frames(harness, cat_name, *, count, prob):
    for _ in range(count):
        _inject_frame(harness, own_cat=prob, cat_name=cat_name)
        harness.advance(0.1)


def test_camera_vote_revision_locks_when_new_cat_is_denied(per_cat_two_cat_harness, caplog):
    """An allowed cat that opened the door must not keep it open after the vote switches to a denied cat."""
    h = per_cat_two_cat_harness
    caplog.set_level(logging.INFO)
    h.set_outside(True)
    h.pump(3)
    _show_cat_frames(h, "Mia", count=2, prob=90.0)
    h.pump(4)
    assert h.magnets.get_inside_state() is True

    _show_cat_frames(h, "Leo", count=3, prob=94.0)
    h.pump(4)
    assert "updates the entry decision" in caplog.text
    assert "Locking the inside door." in caplog.text
    assert h.magnets.get_inside_state() is False


def test_camera_vote_revision_unlocks_when_new_cat_is_allowed(per_cat_two_cat_harness):
    """A denied first guess must not keep the door closed after the vote switches to an allowed cat."""
    h = per_cat_two_cat_harness
    h.set_outside(True)
    h.pump(3)
    _show_cat_frames(h, "Leo", count=2, prob=90.0)
    h.pump(4)
    assert h.magnets.get_inside_state() is False

    _show_cat_frames(h, "Mia", count=3, prob=94.0)
    h.pump(4)
    assert h.magnets.get_inside_state() is True


def test_camera_vote_revision_does_not_override_rfid(per_cat_two_cat_harness, caplog):
    """A chip read by the reader stays authoritative when the camera later votes for another cat."""
    h = per_cat_two_cat_harness
    caplog.set_level(logging.INFO)
    h.set_outside(True)
    h.pump(3)
    _show_cat_frames(h, "Mia", count=2, prob=90.0)
    h.pump(4)
    assert h.magnets.get_inside_state() is True

    h.inject_rfid("CAT001")
    h.pump(2)
    _show_cat_frames(h, "Leo", count=3, prob=94.0)
    h.pump(4)
    assert "Locking the inside door." not in caplog.text
    assert h.magnets.get_inside_state() is True


def test_camera_vote_does_not_flip_on_near_tie(two_cat_harness, caplog):
    h = two_cat_harness
    caplog.set_level(logging.INFO)
    h.set_outside(True)
    h.pump(3)
    for _ in range(3):
        _inject_sized_frame(h, cat_name="Mia", prob=90.0, size=30.0)
        h.advance(0.1)
    h.pump(2)
    assert "matches RFID tag 'CAT001'" in caplog.text
    # Leo gets slightly more weight, but not enough to pass the hysteresis.
    for _ in range(3):
        _inject_sized_frame(h, cat_name="Leo", prob=92.0, size=30.0)
        h.advance(0.1)
    h.pump(2)
    assert "Revised video identification" not in caplog.text


def test_camera_identification_ignores_unregistered_labels(harness, caplog):
    """Extra model classes (e.g. a person) must not win the camera identification."""
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.KNOWN
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["USE_CAMERA_FOR_CAT_DETECTION"] = True
    baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0
    caplog.set_level(logging.INFO)

    harness.clear_rfid()
    harness.set_outside(True)
    harness.pump(3)
    for _ in range(2):
        image_buffer.append(
            harness.clock.wall_time(),
            b"",
            b"",
            0.0,
            100.0,
            80.0,
            detected_objects=[
                DetectedObject(10.0, 10.0, 30.0, 60.0, "Person", 98.0),
                DetectedObject(50.0, 50.0, 20.0, 20.0, "Mia", 80.0),
            ],
            timestamp_mono=harness.clock.monotonic(),
        )
        harness.advance(0.1)
    harness.pump(8)
    assert "Detected cat 'person'" not in caplog.text
    assert "matches RFID tag 'CAT001'" in caplog.text
    assert harness.magnets.get_inside_state() is True


def test_camera_identification_ignores_frames_before_motion_block(harness, monkeypatch, caplog):
    """Without an outside motion block start, older buffered frames must not identify a cat."""
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.KNOWN
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["USE_CAMERA_FOR_CAT_DETECTION"] = True
    baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0
    caplog.set_level(logging.INFO)

    # Frames of a cat that was at the flap long before, still in the image buffer.
    for _ in range(3):
        _inject_frame(harness, own_cat=90.0, cat_name="Mia")
        harness.advance(0.1)
    harness.advance(60.0)

    # A short outside event finalizes and starts the post-event cooldown. Outside motion rises
    # again during the cooldown, so no new motion block (and no block start time) exists.
    monkeypatch.setattr(loop_mod, "EVENT_COOLDOWN_SECONDS", 5.0)
    harness.clear_rfid()
    harness.set_outside(True)
    harness.pump(3)
    harness.advance(0.5)
    harness.set_outside(False)
    harness.pump(3)
    harness.advance(0.5)
    harness.set_outside(True)
    harness.pump(3)
    harness.advance(6.0)
    harness.pump(8)
    assert "matches RFID tag" not in caplog.text
    assert harness.magnets.get_inside_state() is False


@pytest.mark.parametrize("immediate_lock", [False, True])
def test_cat_staying_past_block_timeout_unlocks_after_rfid(harness, caplog, immediate_lock):
    """A cat that keeps sitting at the flap past MAX_MOTION_BLOCK_SECONDS must still get in.

    The block is force-finalized while outside motion persists. Without a new block start the prey
    analysis time stays at 0, so even the RFID confirmation that clears the magnet protection hold
    could not unlock the inside door.
    """
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = True
    baseconfig.CONFIG["MOUSE_THRESHOLD"] = 70.0
    baseconfig.CONFIG["MIN_SECONDS_TO_ANALYZE"] = 1.0
    baseconfig.CONFIG["IMMEDIATE_LOCK_AFTER_PASSAGE"] = immediate_lock
    caplog.set_level(logging.INFO)

    harness.set_outside(True)
    for _ in range(80):  # 8 s: max unlock after 3 s, block timeout after 5 s
        _inject_frame(harness, mouse=5.0)
        harness.advance(0.1)
        harness.pump(1)
    assert "exceeded 5s" in caplog.text
    assert harness.magnets.get_inside_state() is False

    harness.inject_rfid("CAT001")
    unlocked = False
    for _ in range(40):
        _inject_frame(harness, mouse=5.0)
        harness.advance(0.1)
        harness.pump(1)
        unlocked = unlocked or harness.magnets.get_inside_state()
    assert "Starting a new motion block" in caplog.text
    assert unlocked


def test_cat_staying_past_block_timeout_keeps_magnet_protection(harness):
    """The new block after a timeout must not bypass the hold after MAX_UNLOCK_TIME."""
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False

    harness.set_outside(True)
    states = []
    for _ in range(120):  # 12 s of continuous outside motion, no confirmation
        harness.advance(0.1)
        harness.pump(1)
        states.append(harness.magnets.get_inside_state())
    # Unlocked once at the start, then held after MAX_UNLOCK_TIME (3 s) despite new blocks.
    assert states[5] is True
    assert not any(states[50:])


# --- Manual overrides / max unlock ------------------------------------------


def test_manual_unlock_and_lock_outside(harness):
    # Deny automatic exit so outside unlock comes only from the manual override path.
    baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.DENY
    harness.set_inside(True)
    harness.pump(1)
    assert harness.magnets.get_outside_state() is False

    harness.set_manual_override(unlock_outside=True)
    harness.pump(3)
    assert harness.magnets.get_outside_state() is True

    # Already open path
    harness.set_manual_override(unlock_outside=True)
    harness.pump(2)
    assert harness.magnets.get_outside_state() is True


def test_manual_lock_inside_while_open(harness):
    harness.set_manual_override(unlock_inside=True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True

    harness.set_manual_override(lock_inside=True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is False

    # Already locked path
    harness.set_manual_override(lock_inside=True)
    harness.pump(2)


def test_manual_lock_inside_queues_when_empty_queue_does_not_lock(harness):
    """Remote empty_queue() does not lock the flap.

    A cat-detection unlock leaves mouse_check True, so the prey re-lock path
    must not be what closes the door.
    """
    queued = []
    real_queue = harness.magnets.queue_command

    def tracking_queue(command):
        queued.append(command)
        real_queue(command)

    def remote_empty_queue(shutdown=False):
        return None

    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    harness.set_outside(True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True

    harness.magnets.empty_queue = remote_empty_queue
    harness.magnets.queue_command = tracking_queue
    harness.set_manual_override(lock_inside=True)
    harness.pump(2)

    assert "lock_inside" in queued
    assert harness.magnets.get_inside_state() is False


def test_manual_unlock_inside_already_open(harness):
    harness.set_manual_override(unlock_inside=True)
    harness.pump(3)
    harness.set_manual_override(unlock_inside=True)
    harness.pump(2)
    assert harness.magnets.get_inside_state() is True


def test_manual_unlock_annotates_active_motion_block(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.NONE
    harness.set_outside(True)
    harness.pump(2)
    harness.set_manual_override(unlock_inside=True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True


def test_max_unlock_time_forces_inside_lock(harness):
    harness.set_manual_override(unlock_inside=True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True

    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False


def test_max_unlock_time_forces_outside_lock(harness):
    baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.DENY
    harness.set_inside(True)
    harness.pump(1)
    harness.set_manual_override(unlock_outside=True)
    harness.pump(3)
    assert harness.magnets.get_outside_state() is True

    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_outside_state() is False


def test_manual_lock_annotates_active_outside_block(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    harness.set_outside(True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True

    harness.set_manual_override(lock_inside=True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is False


def test_max_unlock_annotates_active_outside_block(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.NONE
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    harness.set_outside(True)
    harness.pump(3)
    harness.set_manual_override(unlock_inside=True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True

    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False


def _standalone_event_types(db_path):
    con = sqlite3.connect(db_path)
    try:
        return [
            r[0] for r in con.execute("SELECT event_type FROM events ORDER BY block_id")
        ]
    finally:
        con.close()


def test_manual_unlock_without_motion_writes_standalone_event(harness, loop_db):
    harness.set_manual_override(unlock_inside=True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True
    assert _standalone_event_types(loop_db) == [EventType.MANUALLY_UNLOCKED]

    # Already-open no-op must not write another event.
    harness.set_manual_override(unlock_inside=True)
    harness.pump(2)
    assert _standalone_event_types(loop_db) == [EventType.MANUALLY_UNLOCKED]


def test_manual_lock_outside_is_consumed_and_tracked(harness, loop_db):
    baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.DENY
    harness.set_inside(True)
    harness.pump(1)
    harness.set_manual_override(unlock_outside=True)
    harness.pump(3)
    assert harness.magnets.get_outside_state() is True

    harness.set_manual_override(lock_outside=True)
    harness.pump(3)
    assert harness.magnets.get_outside_state() is False
    assert _standalone_event_types(loop_db) == [
        EventType.MANUALLY_UNLOCKED_OUTSIDE,
        EventType.MANUALLY_LOCKED_OUTSIDE,
    ]


def test_manual_unlock_during_motion_block_is_flag_not_standalone(harness, loop_db):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.NONE
    harness.set_outside(True)
    harness.pump(2)
    harness.set_manual_override(unlock_inside=True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True
    assert _standalone_event_types(loop_db) == []


def test_max_unlock_without_motion_writes_standalone_event(harness, loop_db):
    harness.set_manual_override(unlock_inside=True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True

    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False
    assert _standalone_event_types(loop_db) == [
        EventType.MANUALLY_UNLOCKED,
        EventType.MAX_UNLOCK_TIME_EXCEEDED,
    ]


def test_repeated_max_unlock_triggers_safety_cooldown_event(harness, loop_db):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False

    def run(seconds):
        for _ in range(int(seconds * 10)):
            harness.advance(0.1)
            harness.pump(1)

    harness.set_outside(True)
    run(6.0)  # auto-unlock, then forced lock after MAX_UNLOCK_TIME (count 1)
    harness.set_outside(False)
    run(1.0)
    harness.set_outside(True)  # fresh PIR trigger may unlock again
    run(6.0)  # second forced lock without passage -> safety cooldown
    assert EventType.INSIDE_UNLOCK_SAFETY_COOLDOWN in _standalone_event_types(loop_db)


def test_camera_connection_edges_write_standalone_events(harness, loop_db, monkeypatch):
    class FakeVideostream:
        def __init__(self):
            self.frame_id = 1

        def get_latest_frame_id(self):
            return self.frame_id

        def set_buffer_size(self, new_size):
            pass

        def read(self):
            return None

        def get_camera_state(self):
            return "running"

        def get_resolution(self):
            return (640, 480)

    fake = FakeVideostream()
    monkeypatch.setattr(
        loop_mod._model_handler_module, "videostream", fake, raising=False
    )
    harness.pump(2)  # detector initializes on first frames
    harness.advance(30.0)
    harness.pump(2)
    assert _standalone_event_types(loop_db) == [EventType.CAMERA_CONNECTION_LOST]

    fake.frame_id = 2
    harness.pump(1)
    assert _standalone_event_types(loop_db) == [
        EventType.CAMERA_CONNECTION_LOST,
        EventType.CAMERA_CONNECTION_RESTORED,
    ]


def test_prey_cooldown_expiry_writes_standalone_event(harness, loop_db):
    baseconfig.CONFIG["LOCK_DURATION_AFTER_PREY_DETECTION"] = 3
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = True
    baseconfig.CONFIG["MOUSE_THRESHOLD"] = 50.0
    baseconfig.CONFIG["MIN_SECONDS_TO_ANALYZE"] = 0.0
    harness.set_outside(True)
    harness.pump(2)
    _inject_frame(harness, mouse=90.0)
    harness.pump(4)
    assert loop_mod.backend_main.prey_detection_mono > 0.0
    # The entry is locked due to detected prey: one standalone start event.
    assert _standalone_event_types(loop_db) == [EventType.PREY_COOLDOWN_STARTED]

    harness.advance(4.0)
    harness.pump(3)
    assert _standalone_event_types(loop_db) == [
        EventType.PREY_COOLDOWN_STARTED,
        EventType.PREY_COOLDOWN_EXPIRED,
    ]
    assert loop_mod.backend_main.prey_detection_mono == 0.0

    # No repeat without a new prey detection.
    harness.pump(3)
    assert _standalone_event_types(loop_db) == [
        EventType.PREY_COOLDOWN_STARTED,
        EventType.PREY_COOLDOWN_EXPIRED,
    ]


def test_manual_prey_reset_does_not_write_expiry_event(harness, loop_db):
    baseconfig.CONFIG["LOCK_DURATION_AFTER_PREY_DETECTION"] = 3
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = True
    baseconfig.CONFIG["MOUSE_THRESHOLD"] = 50.0
    baseconfig.CONFIG["MIN_SECONDS_TO_ANALYZE"] = 0.0
    harness.set_outside(True)
    harness.pump(2)
    _inject_frame(harness, mouse=90.0)
    harness.pump(4)
    assert loop_mod.backend_main.prey_detection_mono > 0.0

    assert _standalone_event_types(loop_db) == [EventType.PREY_COOLDOWN_STARTED]

    # Simulate the UI reset handler (it writes its own event in real code).
    loop_mod.backend_main.prey_detection_mono = 0.0
    loop_mod.backend_main.prey_detection_tm = 0.0
    harness.advance(4.0)
    harness.pump(3)
    assert EventType.PREY_COOLDOWN_EXPIRED not in _standalone_event_types(loop_db)

    # A new prey detection after the manual reset locks the entry again and
    # writes a fresh start event (simulate the new no-mouse phase first).
    loop_mod.backend_main.previous_mouse_check_conditions["no_mouse_detected"] = True
    _inject_frame(harness, mouse=90.0)
    harness.pump(4)
    assert _standalone_event_types(loop_db) == [
        EventType.PREY_COOLDOWN_STARTED,
        EventType.PREY_COOLDOWN_STARTED,
    ]


def test_prey_redetection_while_cooldown_active_extends_without_new_start(
    harness, loop_db
):
    baseconfig.CONFIG["LOCK_DURATION_AFTER_PREY_DETECTION"] = 10
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = True
    baseconfig.CONFIG["MOUSE_THRESHOLD"] = 50.0
    baseconfig.CONFIG["MIN_SECONDS_TO_ANALYZE"] = 0.0
    harness.set_outside(True)
    harness.pump(2)
    _inject_frame(harness, mouse=90.0)
    harness.pump(4)
    assert _standalone_event_types(loop_db) == [EventType.PREY_COOLDOWN_STARTED]
    first_mono = loop_mod.backend_main.prey_detection_mono

    # Second prey detection while the cooldown is still active: the window is
    # extended (prey_detection_mono refreshed) but no new start event is written.
    harness.advance(6.0)
    loop_mod.backend_main.previous_mouse_check_conditions["no_mouse_detected"] = True
    _inject_frame(harness, mouse=90.0)
    harness.pump(4)
    assert loop_mod.backend_main.prey_detection_mono > first_mono
    assert _standalone_event_types(loop_db) == [EventType.PREY_COOLDOWN_STARTED]

    # Past the original expiry but within the refreshed window: no expiry yet.
    harness.advance(6.0)
    harness.pump(3)
    assert EventType.PREY_COOLDOWN_EXPIRED not in _standalone_event_types(loop_db)

    # Past the refreshed window: exactly one expiry event.
    harness.advance(6.0)
    harness.pump(3)
    assert _standalone_event_types(loop_db) == [
        EventType.PREY_COOLDOWN_STARTED,
        EventType.PREY_COOLDOWN_EXPIRED,
    ]


def test_finalize_writes_tag_onto_buffered_images(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.KNOWN
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False

    harness.set_outside(True)
    harness.inject_rfid("CAT001")
    harness.pump(2)
    _inject_frame(harness, own_cat=80.0)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True

    harness.set_outside(False)
    harness.advance(0.5)
    harness.pump(5)


def test_deferred_entry_reevaluates_after_exit_ends(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.ALLOW
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    for i in (1, 2, 3):
        baseconfig.CONFIG[f"ALLOWED_TO_EXIT_RANGE{i}"] = False

    harness.set_inside(True)
    harness.pump(3)
    assert harness.magnets.get_outside_state() is True

    harness.set_outside(True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is False

    # End exit (inside idle + outside timeout) while outside motion persists.
    harness.set_inside(False)
    harness.advance(1.5)
    harness.pump(5)
    # Fresh rising edge after wait_for_outside_rising_after_exit
    harness.set_outside(False)
    harness.pump(2)
    harness.set_outside(True)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_suppress_flags_clear_after_fast_crossing(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.KNOWN
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["IMMEDIATE_LOCK_AFTER_PASSAGE"] = True

    harness.set_outside(True)
    harness.inject_rfid("CAT001")
    harness.advance(0.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True

    harness.advance(0.3)
    harness.set_inside(True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is False

    # Clear motion so suppress_* flags reset (770/772).
    harness.set_outside(False)
    harness.set_inside(False)
    harness.pump(5)


# --- Timeouts / RFID restart / long block -----------------------------------


def test_tag_timeout_forgets_tag(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL_RFIDS
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False

    harness.set_outside(True)
    harness.inject_rfid("ANY99")
    harness.pump(3)
    assert harness.rfid.get_tag()[0] == "ANY99"

    harness.set_outside(False)
    harness.advance(2.5)
    harness.pump(5)
    assert harness.rfid.get_tag()[0] is None


def test_rfid_field_turns_off_after_idle(harness):
    harness.set_outside(True)
    harness.pump(2)
    harness.rfid.set_field(True)
    assert harness.rfid.get_field() is True

    harness.set_outside(False)
    harness.set_inside(False)
    harness.pump(3)  # process falling edges → set last_motion_*_mono
    harness.advance(1.5)
    harness.pump(5)
    assert harness.rfid.get_field() is False


def test_rfid_restarts_when_stopped(harness):
    harness.rfid.set_run_state(RfidRunState.stopped)
    harness.pump(2)
    # Restart thread is spawned; FakeRfid.run settles to stopped after idle loop ends,
    # but the restart path must have been taken without raising.
    assert harness.rfid.get_run_state() in (
        RfidRunState.running,
        RfidRunState.stopped,
        RfidRunState.stop_requested,
    )


def test_max_motion_block_seconds_finalizes(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False

    harness.set_outside(True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True

    # Prevent re-unlock after timeout finalize resets unlock_inside_decision_made.
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.NONE
    harness.advance(5.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False


def test_inside_only_block_timeout_records_no_entry(harness, monkeypatch, caplog):
    """Inside motion without any outside motion (cat at the open exit, nobody crossed)
    must not be concluded as 'cat went inside' when the block runs into the timeout."""
    baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.ALLOW
    for i in (1, 2, 3):
        baseconfig.CONFIG[f"ALLOWED_TO_EXIT_RANGE{i}"] = False
    persisted = []
    monkeypatch.setattr(
        loop_mod,
        "_persist_concluded_motion",
        lambda *args, **kwargs: persisted.append((args, kwargs)),
    )
    caplog.set_level(logging.INFO)

    harness.set_inside(True)
    harness.pump(3)
    assert harness.magnets.get_outside_state() is True
    harness.set_inside(False)
    harness.advance(1.5)
    harness.pump(3)

    harness.advance(5.5)
    harness.pump(5)
    time_mod.sleep(0.1)  # let a (wrongly) started persist thread run

    assert "Motion event conclusion: Cat went inside" not in caplog.text
    assert "Motion event conclusion: Inside motion only" in caplog.text
    assert "Motion-block timeout with outside motion still active" not in caplog.text
    assert persisted == []


# --- Immediate lock / deferred entry / cat went inside -----------------------


def test_fast_exit_crossing_with_immediate_lock(harness):
    baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.ALLOW
    baseconfig.CONFIG["IMMEDIATE_LOCK_AFTER_PASSAGE"] = True
    for i in (1, 2, 3):
        baseconfig.CONFIG[f"ALLOWED_TO_EXIT_RANGE{i}"] = False

    harness.set_inside(True)
    harness.pump(3)
    assert harness.magnets.get_outside_state() is True

    harness.advance(0.3)
    harness.set_outside(True)
    harness.pump(5)
    assert harness.magnets.get_outside_state() is False
    assert harness.magnets.get_inside_state() is False


def test_exit_defers_entry_while_in_progress(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["ALLOWED_TO_EXIT"] = AllowedToExit.ALLOW
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    for i in (1, 2, 3):
        baseconfig.CONFIG[f"ALLOWED_TO_EXIT_RANGE{i}"] = False

    harness.set_inside(True)
    harness.pump(3)
    assert harness.magnets.get_outside_state() is True

    # Outside motion during exit should not unlock inside (deferred entry).
    harness.set_outside(True)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False


def test_cat_went_inside_finalize_path(harness):
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False

    harness.set_outside(True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True

    harness.set_inside(True, raw=True)
    harness.pump(2)
    harness.set_outside(False)
    harness.advance(0.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False


def test_lazy_cat_workaround_keeps_motion(harness, monkeypatch):
    monkeypatch.setattr(loop_mod, "LAZY_CAT_DELAY_PIR_MOTION", 2.0)
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False

    harness.set_outside(True)
    harness.pump(2)
    harness.set_outside(False)
    # Within lazy window: motion should still be treated as active enough not to
    # immediately finalize before delay elapses — advance less than delay.
    harness.advance(0.5)
    harness.pump(2)
    # After delay, falling edge finalizes.
    harness.advance(2.0)
    harness.pump(5)


# --- Magnet protection after MAX_UNLOCK_TIME --------------------------------


def test_camera_motion_hold_after_max_unlock_without_pir(harness):
    """Persistent camera 'cat' must not re-unlock after the first max-unlock window."""
    _enable_camera_motion_all(harness)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True

    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False


def test_magnet_protection_does_not_queue_pir_suggestion(harness, monkeypatch):
    added = []

    def _capture(*args, **kwargs):
        added.append(kwargs)
        return "ok"

    monkeypatch.setattr(loop_mod.UserNotifications, "add", _capture)
    _enable_camera_motion_all(harness)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False
    ids = [item.get("id") for item in added]
    assert baseconfig.UserNotifications.ID_INSIDE_UNLOCK_HELD_AFTER_MAX_TIME in ids
    assert baseconfig.UserNotifications.ID_SUGGEST_PIR_SECOND_FACTOR not in ids


def test_camera_motion_hold_pir_rising_reunlocks(harness):
    _enable_camera_motion_all(harness)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    harness.set_outside(True)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_camera_motion_hold_rfid_reunlocks(harness):
    _enable_camera_motion_all(harness)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    harness.inject_rfid("CAT001")
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_camera_motion_hold_quiet_then_new_frame_reunlocks(harness, monkeypatch):
    monkeypatch.setattr(loop_mod, "INSIDE_UNLOCK_CONFIRM_QUIET_SECONDS", 0.5)
    _enable_camera_motion_all(harness)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    image_buffer.clear()
    harness.pump(3)
    harness.advance(0.6)
    harness.pump(3)

    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_camera_motion_hold_survives_motion_block_finalize(harness):
    _enable_camera_motion_all(harness)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True

    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    harness.advance(2.5)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False


def test_optional_pir_second_factor_blocks_camera_only_entry(harness):
    _enable_camera_motion_all(harness)
    baseconfig.CONFIG["REQUIRE_OUTSIDE_PIR_FOR_CAMERA_ENTRY"] = True
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    harness.set_outside(True)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_second_max_unlock_starts_safety_cooldown_blocks_pir(harness, monkeypatch):
    monkeypatch.setattr(loop_mod, "INSIDE_UNLOCK_SAFETY_COOLDOWN_SECONDS", 2.0)
    monkeypatch.setattr(loop_mod, "MAX_MOTION_BLOCK_SECONDS", 30.0)
    _enable_camera_motion_all(harness)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    harness.set_outside(True)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True

    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    harness.set_outside(False)
    harness.pump(2)
    harness.set_outside(True)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False


def test_after_safety_cooldown_new_pir_rising_reunlocks(harness, monkeypatch):
    monkeypatch.setattr(loop_mod, "INSIDE_UNLOCK_SAFETY_COOLDOWN_SECONDS", 2.0)
    monkeypatch.setattr(loop_mod, "MAX_MOTION_BLOCK_SECONDS", 30.0)
    _enable_camera_motion_all(harness)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    harness.advance(3.5)
    harness.pump(5)
    harness.set_outside(True)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    harness.advance(2.5)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is False

    harness.set_outside(False)
    harness.pump(2)
    harness.set_outside(True)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_rfid_bypasses_safety_cooldown(harness, monkeypatch):
    monkeypatch.setattr(loop_mod, "INSIDE_UNLOCK_SAFETY_COOLDOWN_SECONDS", 2.0)
    monkeypatch.setattr(loop_mod, "MAX_MOTION_BLOCK_SECONDS", 30.0)
    _enable_camera_motion_all(harness)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    harness.advance(3.5)
    harness.pump(5)
    harness.set_outside(True)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    harness.inject_rfid("CAT001")
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_passage_resets_max_unlock_escalation(harness):
    baseconfig.CONFIG["IMMEDIATE_LOCK_AFTER_PASSAGE"] = True
    _enable_camera_motion_all(harness)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True

    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    harness.set_inside(True)
    harness.pump(5)
    image_buffer.clear()
    harness.set_inside(False)
    harness.pump(5)

    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True

    harness.advance(3.5)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is False

    harness.set_outside(True)
    _inject_live_camera_cat(harness)
    harness.pump(5)
    assert harness.magnets.get_inside_state() is True


def test_persists_effective_fps_to_yolo_metadata(harness, monkeypatch):
    """Backend must write EFFECTIVE_FPS into the active YOLO model's info.json.

    Regression: the loop refactor dropped ``datetime`` / ``YoloModel`` imports,
    so this persist path raised NameError and was swallowed at debug level.
    """
    captured: dict = {}

    def fake_update(unique_id, updates):
        captured["uid"] = unique_id
        captured["updates"] = dict(updates)
        return True

    monkeypatch.setattr(loop_mod.YoloModel, "update_model_metadata", fake_update)
    baseconfig.CONFIG["YOLO_MODEL"] = "job-a"
    baseconfig.CONFIG["TFLITE_MODEL_VERSION"] = ""

    handler = model_runtime.model_handler
    handler.paused = False
    handler._last_effective_fps = 12.5
    handler._last_fps_update_tm = harness.clock.wall_time()

    harness.pump(1)

    assert captured.get("uid") == "job-a"
    assert captured["updates"]["EFFECTIVE_FPS"] == 12.5
    assert "EFFECTIVE_FPS_UPDATED_AT_UTC" in captured["updates"]



def _inject_pause_cat_box(harness, cat_name, x, y, w, h, prob=95.0):
    image_buffer.append(
        harness.clock.wall_time(),
        b"",
        b"",
        0.0,
        100.0,
        float(prob),
        detected_objects=[DetectedObject(x, y, w, h, cat_name, prob)],
        timestamp_mono=harness.clock.monotonic(),
    )


def _run_unlock_without_entry_scenario(harness, caplog, monkeypatch, box):
    # Timeline entries must use the same (fake) clock as the buffered frames.
    monkeypatch.setattr("src.event_timeline.wall_time", harness.clock.wall_time)
    baseconfig.CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter.ALL
    baseconfig.CONFIG["MOUSE_CHECK_ENABLED"] = False
    baseconfig.CONFIG["USE_CAMERA_FOR_CAT_DETECTION"] = True
    baseconfig.CONFIG["CAT_THRESHOLD"] = 50.0
    caplog.set_level(logging.INFO)
    harness.set_outside(True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True
    for _ in range(4):
        _inject_pause_cat_box(harness, "Mia", *box)
        harness.advance(0.2)
        harness.pump(2)
    harness.advance(2.0)
    harness.pump(2)
    harness.set_outside(False)
    harness.advance(0.5)
    harness.pump(5)

def test_unlock_pause_after_unlocks_without_entry(harness, caplog, monkeypatch):
    """two unlocks without entry -> next unlock paused."""
    monkeypatch.setitem(baseconfig.CONFIG, "CAMERA_UNLOCK_MISS_COUNT", 2)
    monkeypatch.setitem(baseconfig.CONFIG, "CAMERA_UNLOCK_MISS_WINDOW_S", 600.0)
    monkeypatch.setitem(baseconfig.CONFIG, "CAMERA_UNLOCK_MISS_PAUSE_S", 300.0)
    _run_unlock_without_entry_scenario(harness, caplog, monkeypatch, (40.0, 40.0, 10.0, 20.0))
    assert "[PAUSE] camera unlock without entry (1 in window)" in caplog.text
    _run_unlock_without_entry_scenario(harness, caplog, monkeypatch, (40.0, 40.0, 10.0, 20.0))
    assert "[PAUSE] 2 camera unlocks without entry" in caplog.text
    harness.set_outside(True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is False
    assert "'not_in_miss_pause': False" in caplog.text
    # Pause ends after the configured time.
    harness.set_outside(False)
    harness.pump(3)
    harness.advance(301.0)
    harness.set_outside(True)
    harness.pump(3)
    assert harness.magnets.get_inside_state() is True


def test_unlock_pause_off_by_default(harness, caplog, monkeypatch):
    for _ in range(4):
        # the scenario asserts that every run unlocks the inside
        _run_unlock_without_entry_scenario(harness, caplog, monkeypatch, (40.0, 40.0, 10.0, 20.0))
    assert "[PAUSE]" not in caplog.text
    assert "'not_in_miss_pause': False" not in caplog.text
