"""System events in the event list: standalone writer, types, badges, mode changes."""

import html as html_module
import sqlite3

from src.baseconfig import AllowedToEnter, AllowedToExit
from src.database import EventsRepo
from src.event_timeline import TimelineAction, timeline_format_message
from src.helper import EventType


def _event_types(db):
    con = sqlite3.connect(db)
    try:
        return [
            r[0]
            for r in con.execute("SELECT event_type FROM events ORDER BY block_id")
        ]
    finally:
        con.close()


def test_write_standalone_event_allocates_blocks_and_timeline(tmp_kittyhack_db):
    entries = [
        {"action": "outside_opened_manual", "at": "2026-12-11 12:00:00+00:00"}
    ]
    first = EventsRepo.write_standalone_event(
        tmp_kittyhack_db,
        EventType.MANUALLY_UNLOCKED_OUTSIDE,
        timeline_entries=entries,
    )
    assert first.success
    assert first.message == "1"

    second = EventsRepo.write_standalone_event(
        tmp_kittyhack_db, EventType.CAMERA_CONNECTION_LOST
    )
    assert second.success
    assert second.message == "2"

    assert _event_types(tmp_kittyhack_db) == [
        EventType.MANUALLY_UNLOCKED_OUTSIDE,
        EventType.CAMERA_CONNECTION_LOST,
    ]

    timelines = EventsRepo.db_get_motion_timelines(tmp_kittyhack_db, [1, 2])
    assert timelines[1][0]["action"] == "outside_opened_manual"
    assert 2 not in timelines


def test_write_standalone_event_updates_last_imgblock_ts(tmp_kittyhack_db):
    # The UI reload poll keys off this timestamp (see ext_trigger_reload_photos).
    import time as tm

    from src.database import last_imgblock_ts

    last_imgblock_ts.update_timestamp(12345.0)
    try:
        result = EventsRepo.write_standalone_event(
            tmp_kittyhack_db, EventType.CAMERA_CONNECTION_LOST
        )
        assert result.success
        assert last_imgblock_ts.get_timestamp() > 12345.0
    finally:
        last_imgblock_ts.update_timestamp(tm.time())


def test_standalone_event_writes_no_visit_stats(tmp_kittyhack_db):
    result = EventsRepo.write_standalone_event(
        tmp_kittyhack_db, EventType.PREY_COOLDOWN_RESET
    )
    assert result.success
    con = sqlite3.connect(tmp_kittyhack_db)
    try:
        tables = [
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%visit%'"
            )
        ]
        for table in tables:
            assert con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    finally:
        con.close()


def test_record_allowed_mode_change_only_on_actual_change(tmp_kittyhack_db):
    assert (
        EventsRepo.record_allowed_mode_change(
            tmp_kittyhack_db, "entry", AllowedToEnter.ALL, AllowedToEnter.ALL
        )
        is False
    )
    assert _event_types(tmp_kittyhack_db) == []

    assert (
        EventsRepo.record_allowed_mode_change(
            tmp_kittyhack_db, "entry", AllowedToEnter.ALL, AllowedToEnter.KNOWN
        )
        is True
    )
    assert (
        EventsRepo.record_allowed_mode_change(
            tmp_kittyhack_db, "exit", "allow", "deny"
        )
        is True
    )
    assert _event_types(tmp_kittyhack_db) == [
        EventType.ALLOWED_TO_ENTER_CHANGED,
        EventType.ALLOWED_TO_EXIT_CHANGED,
    ]

    con = sqlite3.connect(tmp_kittyhack_db)
    try:
        detail = con.execute(
            "SELECT event_text FROM events WHERE event_type=?",
            (EventType.ALLOWED_TO_ENTER_CHANGED,),
        ).fetchone()[0]
    finally:
        con.close()
    assert detail == "all -> known"

    timelines = EventsRepo.db_get_motion_timelines(tmp_kittyhack_db, [1])
    message = timeline_format_message(timelines[1][0])
    assert "all -> known" in message


NEW_SYSTEM_TYPES = [
    EventType.MANUALLY_UNLOCKED_OUTSIDE,
    EventType.MANUALLY_LOCKED_OUTSIDE,
    EventType.MAX_UNLOCK_TIME_EXCEEDED_OUTSIDE,
    EventType.INSIDE_UNLOCK_SAFETY_COOLDOWN,
    EventType.ALLOWED_TO_ENTER_CHANGED,
    EventType.ALLOWED_TO_EXIT_CHANGED,
    EventType.PREY_COOLDOWN_STARTED,
    EventType.PREY_COOLDOWN_RESET,
    EventType.PREY_COOLDOWN_EXPIRED,
    EventType.CAMERA_CONNECTION_LOST,
    EventType.CAMERA_CONNECTION_RESTORED,
]


def test_system_event_types_have_pretty_string_and_icon():
    for event_type in NEW_SYSTEM_TYPES:
        assert EventType.to_pretty_string(event_type) != "Unknown event"
        assert "<svg" in EventType.to_main_icon(event_type)


def test_manual_flag_gets_badge_below_denied():
    def modifiers(types):
        return {
            mod for _slot, mod, _html in EventType.to_badges(types)
        }

    manual = EventType.to_badges(
        [EventType.CAT_WENT_INSIDE, EventType.MANUALLY_UNLOCKED]
    )
    assert [(slot, mod) for slot, mod, _ in manual] == [
        ("top", "kh-event-icon-badge--manual")
    ]
    assert "lock-open" not in manual[0][2]  # raw svg path data, glyph check below
    assert "<svg" in manual[0][2]

    # Denied still wins the shared top slot over a manual flag.
    assert modifiers(
        [
            EventType.CAT_WENT_INSIDE,
            EventType.ENTRY_PER_CAT_DENIED,
            EventType.MANUALLY_LOCKED,
        ]
    ) == {"kh-event-icon-badge--denied"}

    # Uncertain "?" still wins over manual.
    assert modifiers(
        [EventType.CAT_WENT_PROBABLY_INSIDE, EventType.MANUALLY_UNLOCKED]
    ) == {"kh-event-icon-badge--uncertain"}


def test_timeline_messages_for_system_actions():
    # Language depends on the active CONFIG locale (en locally, de on the flap).
    assert timeline_format_message(
        {"action": TimelineAction.OUTSIDE_OPENED_MANUAL}
    ) in ("Outside unlocked manually", "Außen manuell entriegelt")
    assert timeline_format_message(
        {"action": TimelineAction.CAMERA_CONNECTION_LOST}
    ) in ("Connection to the camera lost", "Verbindung zur Kamera verloren")
    assert timeline_format_message(
        {"action": TimelineAction.PREY_COOLDOWN_STARTED}
    ) in (
        "Entry locked because prey was detected",
        "Eingang wegen erkannter Beute gesperrt",
    )
    assert timeline_format_message(
        {"action": TimelineAction.PREY_COOLDOWN_EXPIRED}
    ) in (
        "Entry released again after the prey lock duration elapsed",
        "Eingang nach Ablauf der Beute-Sperrdauer wieder freigegeben",
    )
    assert timeline_format_message(
        {"action": TimelineAction.PREY_COOLDOWN_RESET}
    ) in (
        "Entry released again after the prey cooldown was reset manually",
        "Eingang nach manuellem Zurücksetzen des Beute-Cooldowns wieder freigegeben",
    )
    msg = timeline_format_message(
        {"action": TimelineAction.MODE_CHANGED, "mode": "exit", "detail": "allow -> deny"}
    )
    assert msg.startswith(("Exit mode changed", "Auslass-Modus geändert"))
    assert "allow -> deny" in msg


def test_system_event_type_classification():
    assert EventType.SYSTEM_EVENT_TYPES == frozenset(
        NEW_SYSTEM_TYPES
        + [
            EventType.MANUALLY_UNLOCKED,
            EventType.MANUALLY_LOCKED,
            EventType.MAX_UNLOCK_TIME_EXCEEDED,
        ]
    )
    for event_type in EventType.SYSTEM_EVENT_TYPES:
        assert EventType.is_system_event_type(event_type) is True
    for event_type in (
        EventType.CAT_WENT_INSIDE,
        EventType.MOTION_OUTSIDE_ONLY,
        EventType.ENTRY_PER_CAT_ALLOWED,
        EventType.PER_CAT_PREY_DISABLED,
        "",
        None,
    ):
        assert EventType.is_system_event_type(event_type) is False


def test_primary_event_type_and_mixed_classification():
    from src.server_ui.live_view import _primary_event_type

    mixed = [EventType.CAT_WENT_INSIDE, EventType.MANUALLY_UNLOCKED]
    assert _primary_event_type(mixed) == EventType.CAT_WENT_INSIDE
    # A manual flag on a cat event does not turn the row into a system row.
    assert EventType.is_system_event_type(_primary_event_type(mixed)) is False

    assert _primary_event_type([EventType.MANUALLY_UNLOCKED]) == (
        EventType.MANUALLY_UNLOCKED
    )
    assert EventType.is_system_event_type(
        _primary_event_type([EventType.MANUALLY_UNLOCKED])
    )
    # Flag-only fallback stays the flag itself; empty stays empty.
    assert _primary_event_type([EventType.ENTRY_PER_CAT_DENIED]) == (
        EventType.ENTRY_PER_CAT_DENIED
    )
    assert _primary_event_type([]) == ""


def test_system_event_label_html():
    from src.server_ui.live_view import _system_event_label_html

    expected = EventType.to_pretty_string(EventType.MANUALLY_UNLOCKED_OUTSIDE)
    out = _system_event_label_html(EventType.MANUALLY_UNLOCKED_OUTSIDE, "")
    plain = html_module.unescape(out)
    assert "kh-event-system-label" in out
    assert f'title="{expected}"' in plain
    assert expected in plain

    mode_out = _system_event_label_html(
        EventType.ALLOWED_TO_ENTER_CHANGED, "all -> known"
    )
    assert "(all -> known)" in html_module.unescape(mode_out)

    # Prey-lock start carries the lock duration as its detail.
    prey_out = _system_event_label_html(EventType.PREY_COOLDOWN_STARTED, "300 s")
    assert "(300 s)" in html_module.unescape(prey_out)

    # event_text is escaped, never injected as markup.
    evil = _system_event_label_html(EventType.PREY_COOLDOWN_RESET, "<script>")
    assert "<script>" not in evil


def test_photos_imgblock_seen_take_once_per_timestamp():
    import src.server_ui.state as state

    state._photos_imgblock_seen[0] = None
    try:
        # First call only establishes the baseline (no bump at startup).
        assert state.take_photos_imgblock_reload(100.0) is False
        assert state.take_photos_imgblock_reload(100.0) is False
        # New timestamp: exactly one session "takes" the reload...
        assert state.take_photos_imgblock_reload(200.0) is True
        # ...all other sessions polling afterwards are deduped.
        assert state.take_photos_imgblock_reload(200.0) is False
        assert state.take_photos_imgblock_reload(200.0) is False
        assert state.take_photos_imgblock_reload(None) is False
        assert state.photos_imgblock_seen_ts() == 200.0
    finally:
        state._photos_imgblock_seen[0] = None


def test_bump_reload_trigger_marks_seen_without_poll_refire():
    from shiny import reactive

    import src.server_ui.state as state

    state._photos_imgblock_seen[0] = None
    try:
        with reactive.isolate():
            before = state.reload_trigger_photos.get()
            state.bump_reload_trigger_photos(seen_ts=300.0)
            assert state.reload_trigger_photos.get() == before + 1
        assert state.photos_imgblock_seen_ts() == 300.0
        # The 3s poll must not bump again for the same stand.
        assert state.take_photos_imgblock_reload(300.0) is False
    finally:
        state._photos_imgblock_seen[0] = None


def test_photo_row_system_event_classification():
    from src.server_ui.photos import _photo_row_is_system_event

    # Standalone picture-less system events: labeled entry, no photo card.
    assert _photo_row_is_system_event(EventType.CAMERA_CONNECTION_LOST) is True
    assert _photo_row_is_system_event(EventType.CAMERA_CONNECTION_RESTORED) is True
    assert _photo_row_is_system_event(EventType.MANUALLY_UNLOCKED) is True
    assert _photo_row_is_system_event(EventType.ALLOWED_TO_ENTER_CHANGED) is True
    assert _photo_row_is_system_event(EventType.PREY_COOLDOWN_RESET) is True

    # Cat / motion events stay photo events, even with a manual flag appended.
    assert _photo_row_is_system_event(EventType.CAT_WENT_INSIDE) is False
    assert _photo_row_is_system_event(EventType.MOTION_OUTSIDE_ONLY) is False
    assert (
        _photo_row_is_system_event(
            f"{EventType.CAT_WENT_INSIDE},{EventType.MANUALLY_UNLOCKED}"
        )
        is False
    )
    assert _photo_row_is_system_event("") is False
    assert _photo_row_is_system_event(None) is False


def test_safe_probability_tolerates_null_rows():
    import math

    from src.server_ui.photos import _safe_probability

    # NULL-probability rows (picture-less standalone events) read as 0.0;
    # a batch of only those rows must not crash the photo card builder.
    assert _safe_probability(None) == 0.0
    assert _safe_probability(math.nan) == 0.0
    assert _safe_probability("junk") == 0.0
    assert _safe_probability(42.5) == 42.5
    assert _safe_probability(0) == 0.0


def test_system_photo_label_html():
    from src.server_ui.photos import _system_photo_label_html

    expected = EventType.to_pretty_string(EventType.CAMERA_CONNECTION_LOST)
    out = _system_photo_label_html(EventType.CAMERA_CONNECTION_LOST, "")
    plain = html_module.unescape(out)
    assert "kh-event-system-label" in out
    assert expected in plain

    mode_out = _system_photo_label_html(
        EventType.ALLOWED_TO_EXIT_CHANGED, "allow -> deny"
    )
    assert "(allow -> deny)" in html_module.unescape(mode_out)

    # Escaped, never injected; JSON event_text is not shown as detail.
    assert "<script>" not in _system_photo_label_html(
        EventType.PREY_COOLDOWN_RESET, "<script>"
    )
    assert "detected_objects" not in _system_photo_label_html(
        EventType.MANUALLY_LOCKED, '{"detected_objects": []}'
    )
