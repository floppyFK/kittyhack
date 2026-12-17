"""Main backend control loop (door / motion / RFID / prey decisions)."""
import threading
import time as tm
import logging
from datetime import datetime, timezone
from threading import Lock
from src.clock import monotonic_time, wall_time
from src.baseconfig import AllowedToEnter, AllowedToExit, CONFIG, set_language, UserNotifications
from src.helper import (
    EventType,
    DateTimeUtil,
    check_allowed_to_exit,
    sigterm_monitor,
)
from src.database import (
    CatsRepo,
    EventsRepo,
)
from src.mode import is_remote_mode
from src.hardware_sim import create_hardware, FakeRfid
from src.camera import image_buffer
from src.event_timeline import TimelineAction, timeline_append

from src.backend.constants import (
    TAG_TIMEOUT,
    RFID_READER_OFF_DELAY,
    RFID_FIELD_RETRY_SECONDS,
    OPEN_OUTSIDE_TIMEOUT,
    MAX_UNLOCK_TIME,
    LAZY_CAT_DELAY_PIR_MOTION,
    LAZY_CAT_DELAY_CAM_MOTION,
    FAST_EXIT_POST_CAPTURE_SECONDS,
    EVENT_COOLDOWN_SECONDS,
    MAX_MOTION_BLOCK_SECONDS,
    INSIDE_UNLOCK_CONFIRM_QUIET_SECONDS,
    INSIDE_UNLOCK_SAFETY_COOLDOWN_SECONDS,
    VIDEO_ID_MIN_FRAMES,
    VIDEO_ID_SWITCH_RATIO,
)
import src.backend.model_runtime as model_runtime
import src.model.model_handler as _model_handler_module
import src.backend.mqtt_bridge as mqtt_bridge
from src.model import YoloModel
from src.backend.entry_policy import (
    _identified_tag_for_entry,
    _compute_tag_id_valid_for_entry,
    _entry_decision_follows_video,
    _set_per_cat_entry_verdict_flag,
)
from src.backend.decisions import (
    camera_unlock_paused,
    register_unlock_miss,
    resolve_per_cat_exit,
    resolve_prey_detection_enabled,
    compute_mouse_check,
    no_prey_within_timeout,
    build_unlock_inside_conditions,
    conclude_motion_event_type,
    pir_ok_for_camera_entry,
)
from src.runtime_flags import is_simulate_mode
from src.statistics import record_motion_conclusion

# Aliases for in-place mutable / callable symbols (safe to bind once).
manual_door_override = mqtt_bridge.manual_door_override
_start_model_thread = model_runtime._start_model_thread
reload_model_handler_runtime = model_runtime.reload_model_handler_runtime
init_mqtt_client = mqtt_bridge.init_mqtt_client
cleanup_mqtt = mqtt_bridge.cleanup_mqtt


def _persist_concluded_motion(
    database: str,
    buffer_block_id: int,
    all_events: str,
    *,
    write_pictures: bool,
    timeline_entries: list | None,
    rfid,
    cat_name,
    created_at: str,
    extra_infos: list | None,
):
    """Record visit_stats always; persist pictures only when ``write_pictures``."""
    try:
        result = record_motion_conclusion(
            database,
            created_at=created_at,
            rfid=rfid,
            cat_name=cat_name,
            event_type=all_events,
            additional_verdict_infos=extra_infos,
        )
        if not result.success:
            logging.error(
                "[BACKEND] Failed to record visit statistics: %s",
                result.message,
            )
    except Exception as e:
        logging.error(f"[BACKEND] Failed to record visit statistics: {e}")
    if write_pictures:
        EventsRepo.write_motion_block_to_db(
            database,
            buffer_block_id,
            all_events,
            timeline_entries=timeline_entries,
        )


# Prepare gettext for translations based on the configured language
_ = set_language(CONFIG['LANGUAGE'])

# Global variable for motion states
motion_state = {"outside": 0, "inside": 0}
motion_state_lock = Lock()


class BackendLoopContext:
    """Pumpable backend loop handle for unit tests (production uses backend_main)."""

    def __init__(self, *, pir, magnets, rfid, tick, shutdown):
        self.pir = pir
        self.magnets = magnets
        self.rfid = rfid
        self._tick = tick
        self._shutdown = shutdown

    def tick(self):
        """Run one control-loop iteration (no inter-tick sleep)."""
        self._tick()

    def shutdown(self):
        """RFID / MQTT / magnets teardown (same as end of backend_main)."""
        self._shutdown()


# Capture startup state (does not change at runtime)
DISABLE_RFID_READER_STARTUP = CONFIG.get('DISABLE_RFID_READER', False)

def backend_main(
    simulate_kittyflap=None,
    *,
    hardware=None,
    sleep_fn=None,
    mono_fn=None,
    wall_fn=None,
    start_model=True,
    start_mqtt=True,
    start_hw_threads=True,
    run_forever=True,
):
    """Main door-control loop: PIR/RFID/camera, entry/exit policy, MQTT, and event finalization.

    ``simulate_kittyflap`` is optional for backwards compatibility; when omitted,
    ``is_simulate_mode()`` (env / ``--simulate``) is used. Prefer setting
    ``KITTYHACK_SIMULATE`` rather than this argument.

    Optional kwargs (tests): ``hardware=(pir, magnets, rfid)``, injectable
    ``sleep_fn`` / ``mono_fn`` / ``wall_fn``, ``start_model`` / ``start_mqtt`` /
    ``start_hw_threads``, and ``run_forever=False`` to return a ``BackendLoopContext``.
    """
    if simulate_kittyflap is None:
        simulate_kittyflap = is_simulate_mode()
    elif simulate_kittyflap:
        from src.runtime_flags import set_simulate_mode
        set_simulate_mode(True)
        simulate_kittyflap = True
    else:
        simulate_kittyflap = False

    _sleep = sleep_fn if sleep_fn is not None else tm.sleep
    _mono = mono_fn if mono_fn is not None else monotonic_time
    _wall = wall_fn if wall_fn is not None else wall_time

    # RfidRunState is only needed for comparisons in the loop body.
    if is_remote_mode():
        from src.remote.hardware import RfidRunState  # type: ignore  # noqa: F401
    else:
        from src.magnets_rfid import RfidRunState  # noqa: F401

    tag_id = None
    tag_id_valid = False
    tag_id_from_video = None
    tag_timestamp = 0.0
    tag_seen_mono = 0.0
    # Remote mode echoes the antenna flag from the flap. Request it once, then
    # retry slowly if the echo never arrives, instead of every control tick.
    rfid_field_requested = False
    rfid_field_requested_mono = 0.0
    rfid_field_echo_warned = False
    remote_observer_logged = False
    motion_outside = 0
    motion_inside = 0
    motion_outside_raw = 0
    motion_inside_raw = 0
    unlock_inside_decision_made = False
    motion_outside_tm = 0.0
    motion_inside_tm = 0.0
    motion_inside_raw_tm = 0.0
    last_motion_outside_tm = 0.0
    last_motion_inside_tm = 0.0
    last_motion_inside_raw_tm = 0.0
    first_motion_outside_tm = 0.0
    first_motion_inside_tm = 0.0
    first_motion_inside_raw_tm = 0.0
    # Monotonic counterparts for all duration/timeout logic.
    motion_outside_mono = 0.0
    motion_inside_mono = 0.0
    motion_inside_raw_mono = 0.0
    last_motion_outside_mono = 0.0
    last_motion_inside_mono = 0.0
    last_motion_inside_raw_mono = 0.0
    first_motion_outside_mono = 0.0
    first_motion_inside_mono = 0.0
    first_motion_inside_raw_mono = 0.0
    motion_block_id = 0
    ids_with_mouse = []
    ids_of_current_motion_block = []
    known_rfid_tags = []
    cat_rfid_name_dict = CatsRepo.get_cat_name_rfid_dict(CONFIG['KITTYHACK_DATABASE_PATH'])
    cat_settings_map = CatsRepo.get_cat_settings_map(CONFIG['KITTYHACK_DATABASE_PATH'])
    unlock_inside_tm = 0.0
    unlock_inside = False
    miss_times = []  # camera unlocks without entry (mono)
    miss_pause_until = 0.0
    miss_cam_unlock_mono = 0.0
    unlock_outside_tm = 0.0
    # When per-cat exit is configured and no RFID is known yet while inside motion is active,
    # keep checking for RFID until we can decide.
    pending_exit_rfid_check = False
    inside_manually_unlocked = False
    inside_manually_locked_tm = 0.0
    backend_main.prey_detection_tm = 0.0
    backend_main.prey_detection_mono = 0.0
    additional_verdict_infos = []
    motion_timeline_entries = []
    timeline_inside_reported = None
    timeline_prey_logged = False
    timeline_no_prey_logged = False
    timeline_video_cat_logged = None
    timeline_rfid_cat_logged = None
    timeline_outside_reported = None
    previous_use_camera_for_motion = None
    exit_in_progress = False
    motion_block_active = False
    suppress_outside_motion_block = False
    suppress_inside_motion_block = False
    suppress_entry_decision_after_fast_exit = False
    # If entry was skipped because an exit was active earlier in the same motion block,
    # keep this marker so we can log the skip once and re-evaluate later if exit ends.
    deferred_entry_due_to_exit = False
    # After an exit timeout closes the outside lock, require a fresh outside-motion rising edge
    # before allowing any new entry decision. This prevents reusing the same continuous
    # outside motion (and stale RFID) as a phantom re-entry in the same block.
    wait_for_outside_rising_after_exit = False
    last_outside_crossing = 0
    last_inside_crossing = 0
    last_inside_raw_crossing = 0
    pending_fast_exit_finalize_mono = 0.0
    # Immediate-lock-after-passage state:
    #   entry_unlocked_in_block  -> an entry was granted (inside auto-unlocked) during the current motion block
    #   entry_unlocked_mono      -> monotonic time of that entry unlock (debounce reference, survives prey re-lock)
    #   event_cooldown_until_mono-> while now < this value, no new motion triggers are accepted (PIR settling)
    entry_unlocked_in_block = False
    entry_unlocked_mono = 0.0
    event_cooldown_until_mono = 0.0
    # Magnet protection after MAX_UNLOCK_TIME: confirm-hold, then safety cooldown.
    inside_unlock_needs_confirm = False
    inside_unlock_safety_cooldown_until_mono = 0.0
    consecutive_max_unlocks_without_passage = 0
    magnet_protection_notified = False
    # Camera connection edge detector (standalone lost/restored events).
    cam_last_frame_id = 0
    cam_last_frame_change_mono = 0.0
    cam_connection_lost = False
    cam_detector_ready_mono = None
    # Previous tick's prey-cooldown activity (edge detection for the
    # prey-lock started/expired standalone events).
    prey_cooldown_was_active = False
    last_pir_outside = 0
    pir_outside = 0
    pir_outside_raw = 0
    last_camera_cat_seen_mono = 0.0

    # Register task in the sigterm_monitor object
    sigterm_monitor.register_task()

    # Initialize PIRs, Magnets and RFID (fakes when simulating)
    if hardware is not None:
        pir, magnets, rfid = hardware
    else:
        pir, magnets, rfid = create_hardware(simulate=simulate_kittyflap)
    pir.init()
    if DISABLE_RFID_READER_STARTUP and not is_remote_mode() and hardware is None:
        rfid = FakeRfid()
    magnets.init()

    # Start the camera/model thread.
    # In remote-mode this intentionally happens after remote-control client init,
    # so the MJPEG relay is already reachable when VideoStream is created.
    if start_model:
        logging.info("[BACKEND] Start the camera...")
        if not _start_model_thread(start_paused=True):
            logging.error("[BACKEND] Could not start model thread at backend startup.")
    else:
        logging.info("[BACKEND] Skipping camera/model thread (start_model=False).")

    logging.info("[BACKEND] Wait for the sensors to stabilize...")
    _sleep(5.0)

    # Start the magnet control thread
    magnets.start_magnet_control()

    pir_thread = None
    rfid_thread = None
    if start_hw_threads:
        # Start PIR monitoring thread
        pir_thread = threading.Thread(target=pir.read, args=(), daemon=True)
        pir_thread.start()

        # Start the RFID reader (without the field enabled)
        rfid_thread = threading.Thread(target=rfid.run, args=(), daemon=True)
        rfid_thread.start()
    else:
        logging.info("[BACKEND] Skipping PIR/RFID threads (start_hw_threads=False).")

    # Start the MQTT client
    if start_mqtt:
        init_mqtt_client(magnets_instance=magnets, motion_outside=motion_outside, motion_inside=motion_inside)
    else:
        logging.info("[BACKEND] Skipping MQTT client (start_mqtt=False).")

    def lazy_cat_workaround(current_motion_state: int | bool, last_motion_state: int | bool, current_motion_timestamp: float, delay=LAZY_CAT_DELAY_PIR_MOTION) -> int | bool:
        """Hold motion active for ``delay`` seconds after a falling edge (monotonic window)."""
        # Use monotonic time so system clock changes don't affect the workaround window.
        now_mono = _mono()
        if ( (current_motion_state == 0) and 
                (last_motion_state == 1) and
                ((now_mono - current_motion_timestamp) < delay) ):
            current_motion_state = 1
            logging.debug(f"[BACKEND] Lazy cat workaround: Keep the PIR active for {delay-(now_mono-current_motion_timestamp):.1f} seconds.")
        return current_motion_state
    
    def get_cat_name(rfid_tag):
        if rfid_tag:
            return cat_rfid_name_dict.get(rfid_tag, f"{_('Unknown RFID')}: {rfid_tag}")
        else:
            return _("No RFID found")

    def _timeline_log_inside_open(manual=False):
        """Append inside-open timeline entry once per open within an active motion block."""
        nonlocal timeline_inside_reported
        # Never mutate the timeline buffer outside an active motion block. Door state that
        # changes between blocks (e.g. trailing/forced locks) is re-synced from the actual
        # magnet state when the next block starts (see _timeline_start_motion_block).
        if not motion_block_active:
            return
        if timeline_inside_reported == "open":
            return
        timeline_inside_reported = "open"
        timeline_append(
            motion_timeline_entries,
            TimelineAction.INSIDE_OPENED_MANUAL if manual else TimelineAction.INSIDE_OPENED,
        )

    def _timeline_log_inside_close(close_action):
        """Append the given inside-close timeline action once per close in the block."""
        nonlocal timeline_inside_reported
        if not motion_block_active:
            return
        if timeline_inside_reported == "closed":
            return
        timeline_inside_reported = "closed"
        timeline_append(motion_timeline_entries, close_action)

    def _timeline_log_outside_open():
        """Append outside-open timeline entry once per open within an active motion block."""
        nonlocal timeline_outside_reported
        if not motion_block_active:
            return
        if timeline_outside_reported == "open":
            return
        timeline_outside_reported = "open"
        timeline_append(motion_timeline_entries, TimelineAction.OUTSIDE_OPENED)

    def _timeline_log_outside_close():
        """Append outside-close timeline entry once per close within an active motion block."""
        nonlocal timeline_outside_reported
        if not motion_block_active:
            return
        if timeline_outside_reported == "closed":
            return
        timeline_outside_reported = "closed"
        timeline_append(motion_timeline_entries, TimelineAction.OUTSIDE_CLOSED)

    def _write_standalone_system_event(event_type, timeline_action, event_text=""):
        """Write a picture-less system event (manual door action, cooldown, ...)."""
        entries = []
        timeline_append(entries, timeline_action)
        result = EventsRepo.write_standalone_event(
            CONFIG['KITTYHACK_DATABASE_PATH'],
            str(event_type),
            timeline_entries=entries,
            event_text=event_text,
        )
        if not result.success:
            logging.error(f"[BACKEND] Failed to record system event '{event_type}': {result.message}")
        return result

    def _track_door_action(event_type_flag, timeline_action):
        """Annotate the active motion block with a flag, or - when no motion
        block is active - record the door action as a standalone event so
        manual unlocks/locks outside cat events stay visible in the list."""
        if first_motion_outside_mono > 0.0:
            flag = str(event_type_flag)
            if flag not in additional_verdict_infos:
                additional_verdict_infos.append(flag)
                logging.info(f"[BACKEND] Added verdict info '{flag}'.")
        else:
            _write_standalone_system_event(event_type_flag, timeline_action)

    def _timeline_log_entry_decision(identified_tag, id_source, allowed, rfid_for_name=None):
        """Record an entry allowed/denied decision with cat name and ID source."""
        name_tag = identified_tag or rfid_for_name
        cat_name = get_cat_name(name_tag) if name_tag else _("Unknown cat")
        source_label = {"RFID": _("RFID"), "video": _("video")}.get(id_source or "", id_source or "")
        timeline_append(
            motion_timeline_entries,
            TimelineAction.ENTRY_ALLOWED if allowed else TimelineAction.ENTRY_DENIED,
            cat_name=cat_name,
            source=source_label,
        )

    def _timeline_start_motion_block(start_with_inside: bool = False):
        """Reset verdict/timeline state and mark a new motion block as active."""
        nonlocal additional_verdict_infos
        nonlocal motion_timeline_entries
        nonlocal timeline_inside_reported
        nonlocal timeline_prey_logged
        nonlocal timeline_no_prey_logged
        nonlocal timeline_video_cat_logged
        nonlocal timeline_rfid_cat_logged
        nonlocal timeline_outside_reported
        nonlocal motion_block_active

        # Start a fresh verdict-info and timeline collection for this motion block.
        additional_verdict_infos = []
        motion_timeline_entries = []
        timeline_inside_reported = "open" if magnets.get_inside_state() else "closed"
        timeline_prey_logged = False
        timeline_no_prey_logged = False
        timeline_video_cat_logged = None
        timeline_rfid_cat_logged = None
        timeline_outside_reported = "open" if magnets.get_outside_state() else "closed"
        timeline_append(
            motion_timeline_entries,
            TimelineAction.MOTION_INSIDE if start_with_inside else TimelineAction.MOTION_OUTSIDE,
        )
        motion_block_active = True

    def _reset_inside_unlock_escalation(reason: str):
        """Clear confirm-hold, safety cooldown, and consecutive max-unlock count."""
        nonlocal inside_unlock_needs_confirm
        nonlocal inside_unlock_safety_cooldown_until_mono
        nonlocal consecutive_max_unlocks_without_passage
        nonlocal magnet_protection_notified

        if (
            inside_unlock_needs_confirm
            or inside_unlock_safety_cooldown_until_mono > 0.0
            or consecutive_max_unlocks_without_passage > 0
        ):
            logging.info(
                f"[BACKEND] Resetting inside-unlock magnet protection ({reason})."
            )
        inside_unlock_needs_confirm = False
        inside_unlock_safety_cooldown_until_mono = 0.0
        consecutive_max_unlocks_without_passage = 0
        magnet_protection_notified = False

    def _notify_magnet_protection():
        """Queue a one-shot WebUI warning the first time magnet protection engages."""
        nonlocal magnet_protection_notified
        if magnet_protection_notified:
            return
        magnet_protection_notified = True
        try:
            UserNotifications.add(
                header=_("Persistent outside detection"),
                message=(
                    _("The inside lock stayed unlocked for the maximum time without a cat passing through. "
                      "Kittyhack protected the magnets: camera detection alone will not keep the inside open.")
                    + "\n\n"
                    + _("If this continues, a 60 second lock cooldown is applied. "
                      "A detected RFID chip or a manual unlock still works during the cooldown.")
                    + "\n\n"
                    + _("What you can do:")
                    + "\n"
                    + _("- Optionally require the outside PIR as a second factor for camera-based entry "
                      "(Configuration)")
                    + "\n"
                    + _("- Check the outside camera for sun glare or reflections")
                    + "\n"
                    + _("- Raise the cat detection threshold")
                    + "\n"
                    + _("- Train the model with typical false-detection frames")
                ),
                type="warning",
                id=UserNotifications.ID_INSIDE_UNLOCK_HELD_AFTER_MAX_TIME,
                skip_if_id_exists=True,
                muteable=True,
            )
        except Exception as e:
            logging.warning(f"[BACKEND] Failed to add magnet-protection user notification: {e}")

    def _apply_fast_crossing_locks():
        """On fast in/out crossing: lock both sides, suppress further block/entry handling."""
        nonlocal exit_in_progress
        nonlocal suppress_outside_motion_block
        nonlocal suppress_inside_motion_block
        nonlocal suppress_entry_decision_after_fast_exit
        nonlocal unlock_inside_tm
        nonlocal timeline_outside_reported

        timeline_append(motion_timeline_entries, TimelineAction.FAST_IN_OUT_CROSSING)
        suppress_entry_decision_after_fast_exit = True
        if magnets.get_inside_state() and magnets.check_queued("lock_inside") == False and inside_manually_unlocked == False:
            magnets.queue_command("lock_inside")
            unlock_inside_tm = 0.0
            _timeline_log_inside_close(TimelineAction.INSIDE_CLOSED_FAST_IN_OUT)
        if magnets.get_outside_state() and magnets.check_queued("lock_outside") == False:
            if timeline_outside_reported != "closed":
                timeline_outside_reported = "closed"
                timeline_append(motion_timeline_entries, TimelineAction.OUTSIDE_CLOSED_FAST_IN_OUT)
            magnets.queue_command("lock_outside")
        suppress_outside_motion_block = True
        suppress_inside_motion_block = True
        _reset_inside_unlock_escalation("fast in/out crossing")

    def _remote_link_up() -> bool:
        """True on the flap, and on the remote only while the control socket is held.

        A half-open socket after a network cut leaves this false once the client
        drops it. The flap then runs kittyhack itself, so this device must not
        record camera-only passages as if it still owned the door.
        """
        if not is_remote_mode():
            return True
        from src.remote.control_client import RemoteControlClient
        return RemoteControlClient.instance().has_control()

    def _finalize_motion_block(trigger_source: str = "outside_motion_end", locks_already_applied: bool = False):
        """Conclude the motion block: lock if needed, classify event, persist DB/MQTT, reset state."""
        nonlocal miss_times, miss_pause_until, miss_cam_unlock_mono
        nonlocal unlock_inside_decision_made
        nonlocal tag_id_valid
        nonlocal additional_verdict_infos
        nonlocal motion_timeline_entries
        nonlocal first_motion_outside_tm
        nonlocal first_motion_inside_tm
        nonlocal first_motion_inside_raw_tm
        nonlocal first_motion_outside_mono
        nonlocal first_motion_inside_mono
        nonlocal first_motion_inside_raw_mono
        nonlocal last_motion_outside_tm
        nonlocal tag_id_from_video
        nonlocal exit_in_progress
        nonlocal motion_block_active
        nonlocal suppress_outside_motion_block
        nonlocal suppress_inside_motion_block
        nonlocal suppress_entry_decision_after_fast_exit
        nonlocal wait_for_outside_rising_after_exit
        nonlocal unlock_inside_tm
        nonlocal timeline_outside_reported
        nonlocal pending_fast_exit_finalize_mono
        nonlocal entry_unlocked_in_block
        nonlocal entry_unlocked_mono
        nonlocal remote_observer_logged
        nonlocal event_cooldown_until_mono
        nonlocal pending_exit_rfid_check
        nonlocal deferred_entry_due_to_exit
        nonlocal inside_unlock_needs_confirm

        if not motion_block_active:
            return

        pending_fast_exit_finalize_mono = 0.0
        # A block started by inside motion that never saw outside motion: nobody crossed
        # the flap (e.g. cat sniffing at the open exit). It only ends via the timeout and
        # must neither hold the inside auto-unlock nor be recorded as a passage.
        inside_only_block = first_motion_outside_mono <= 0.0

        if trigger_source == "outside_motion_end":
            timeline_append(motion_timeline_entries, TimelineAction.MOTION_OUTSIDE_END)
        if trigger_source == "outside_motion_timeout" and not inside_only_block:
            if not inside_unlock_needs_confirm:
                logging.warning(
                    "[BACKEND] Motion-block timeout with outside motion still active. "
                    "Holding inside auto-unlock until RFID, a new outside PIR trigger, or camera quiet."
                )
            inside_unlock_needs_confirm = True
            _notify_magnet_protection()
        # Note: the "Cat crossed the flap" (FAST_IN_OUT_CROSSING) timeline entry is added exactly
        # once by _apply_fast_crossing_locks(), which is the single source for fast-crossing locks.

        exit_in_progress = False
        deferred_entry_due_to_exit = False
        wait_for_outside_rising_after_exit = False
        unlock_inside_decision_made = False
        tag_id_valid = False

        if trigger_source == "fast_in_out_crossing" and not locks_already_applied:
            _apply_fast_crossing_locks()
        elif (
            magnets.get_inside_state() == True
            and magnets.check_queued("lock_inside") == False
            and inside_manually_unlocked == False
        ):
            magnets.queue_command("lock_inside")
            _timeline_log_inside_close(TimelineAction.INSIDE_CLOSED_MOTION_END)

        if inside_only_block:
            logging.info("[BACKEND] Motion event conclusion: Inside motion only, nobody crossed the flap. No event recorded.")
        elif first_motion_inside_raw_mono == 0.0 or (first_motion_outside_mono - first_motion_inside_raw_mono) > 60.0:
            if unlock_inside_tm > first_motion_outside_mono and tag_id is not None:
                logging.info("[BACKEND] Motion event conclusion: No motion inside detected but the inside was unlocked. Cat went probably to the inside (PIR interference issue).")
            elif mouse_check_conditions["no_mouse_detected"]:
                logging.info("[BACKEND] Motion event conclusion: No one went inside.")
            else:
                logging.info("[BACKEND] Motion event conclusion: Motion outside with mouse detected and entry blocked.")
        elif first_motion_outside_mono < first_motion_inside_raw_mono:
            if mouse_check_conditions["no_mouse_detected"]:
                logging.info("[BACKEND] Motion event conclusion: Cat went inside.")
            else:
                logging.info("[BACKEND] Motion event conclusion: Cat went inside with mouse detected.")
        else:
            logging.info("[BACKEND] Motion event conclusion: Cat went outside.")

        event_type = conclude_motion_event_type(
            first_motion_outside_mono=first_motion_outside_mono,
            first_motion_inside_raw_mono=first_motion_inside_raw_mono,
            unlock_inside_tm=unlock_inside_tm,
            tag_id=tag_id,
            no_mouse_detected=mouse_check_conditions["no_mouse_detected"],
        )
        if event_type in (
            EventType.CAT_WENT_INSIDE,
            EventType.CAT_WENT_INSIDE_WITH_MOUSE,
            EventType.CAT_WENT_OUTSIDE,
            EventType.CAT_WENT_PROBABLY_INSIDE,
        ):
            _reset_inside_unlock_escalation(f"passage conclusion {event_type}")

        # Camera unlocks without entry -> pause camera-only unlocks.
        try:
            _cam_unlock = float(miss_cam_unlock_mono or 0.0)
            _miss_count = int(CONFIG.get("CAMERA_UNLOCK_MISS_COUNT", 0) or 0)
            if (
                _miss_count > 0
                and event_type == EventType.MOTION_OUTSIDE_ONLY
                and first_motion_outside_mono > 0.0
                and _cam_unlock >= first_motion_outside_mono
            ):
                miss_times, _until = register_unlock_miss(
                    miss_times,
                    _mono(),
                    float(CONFIG.get("CAMERA_UNLOCK_MISS_WINDOW_S", 600.0) or 0.0),
                    _miss_count,
                    float(CONFIG.get("CAMERA_UNLOCK_MISS_PAUSE_S", 300.0) or 0.0),
                )
                if _until > 0.0:
                    miss_pause_until = _until
                    logging.info(
                        f"[BACKEND] [PAUSE] {_miss_count} camera unlocks without entry: "
                        f"camera-only entry paused for {float(CONFIG.get('CAMERA_UNLOCK_MISS_PAUSE_S', 300.0) or 0.0):.0f} s (RFID still allowed)."
                    )
                else:
                    logging.info(f"[BACKEND] [PAUSE] camera unlock without entry ({len(miss_times)} in window).")
            elif event_type in (
                EventType.CAT_WENT_INSIDE,
                EventType.CAT_WENT_INSIDE_WITH_MOUSE,
                EventType.CAT_WENT_PROBABLY_INSIDE,
            ):
                miss_times = []
        except Exception as _e:
            miss_times = []
            logging.warning(f"[BACKEND] [PAUSE] miss counting failed: {_e}")
        miss_cam_unlock_mono = 0.0

        if event_type is not None:
            timeline_append(
                motion_timeline_entries,
                TimelineAction.EVENT_CONCLUSION,
                conclusion=str(event_type),
            )

        # Guard against state combinations where an outside-motion block is finalized
        # without a properly initialized outside start timestamp (e.g. block started from
        # inside motion first). Without this fallback, the image window can expand to epoch 0.
        outside_start_tm = first_motion_outside_tm if first_motion_outside_tm > 0.0 else first_motion_inside_tm
        outside_start_mono = first_motion_outside_mono if first_motion_outside_mono > 0.0 else first_motion_inside_mono
        if outside_start_tm <= 0.0:
            outside_start_tm = _wall()
        if outside_start_mono <= 0.0:
            outside_start_mono = _mono()

        if first_motion_outside_tm <= 0.0:
            # Expected for inside-only blocks; only warn for real outside blocks.
            log_fn = logging.debug if inside_only_block else logging.warning
            log_fn(
                "[BACKEND] Missing first outside-motion timestamp while finalizing block; "
                f"using fallback start time {outside_start_tm}."
            )
            first_motion_outside_tm = outside_start_tm
            first_motion_outside_mono = outside_start_mono

        if use_camera_for_motion:
            if event_type == EventType.CAT_WENT_OUTSIDE:
                if first_motion_inside_tm > 0.0:
                    log_start_tm = min(outside_start_tm, first_motion_inside_tm + 2.5)
                else:
                    log_start_tm = outside_start_tm
            else:
                log_start_tm = outside_start_tm - 2.5
        else:
            log_start_tm = outside_start_tm if outside_start_tm > 0.0 else first_motion_inside_raw_tm

        if trigger_source == "fast_in_out_crossing" and last_motion_outside_tm <= 0.0:
            last_motion_outside_tm = _wall()

        all_events = str(event_type) if event_type is not None else "inside_motion_only"
        verdict_snapshot = list(additional_verdict_infos) if additional_verdict_infos else []
        if additional_verdict_infos:
            for info in additional_verdict_infos:
                all_events += "," + str(info)
        additional_verdict_infos = []

        img_ids_for_motion_block = image_buffer.get_filtered_ids(log_start_tm, last_motion_outside_tm)
        ids_exceeding_mouse_th = image_buffer.get_filtered_ids(log_start_tm, last_motion_outside_tm, min_mouse_probability=CONFIG['MIN_THRESHOLD'])
        ids_exceeding_nomouse_th = image_buffer.get_filtered_ids(log_start_tm, last_motion_outside_tm, min_no_mouse_probability=CONFIG['MIN_THRESHOLD'])
        ids_exceeding_own_cat_th = image_buffer.get_filtered_ids(log_start_tm, last_motion_outside_tm, min_own_cat_probability=CONFIG['MIN_THRESHOLD'])
        logging.info(f"""[BACKEND] {motion_source}-based motion detection: Detection summary ({trigger_source}):
                                                            - {len(img_ids_for_motion_block)} elements in current motion block (between {first_motion_outside_tm} and {last_motion_outside_tm})
                                                            - {len(ids_exceeding_mouse_th)} elements where "mouse" detection exceeded the min. logging threshold of {CONFIG['MIN_THRESHOLD']}
                                                            - {len(ids_exceeding_nomouse_th)} elements where "no-mouse" detection exceeded the min. logging threshold of {CONFIG['MIN_THRESHOLD']}
                                                            - {len(ids_exceeding_own_cat_th)} elements where "own cat" detection exceeded the min. logging threshold of {CONFIG['MIN_THRESHOLD']}
                                                            Event type: {all_events}
                                                            RFID tag: {tag_id or 'None'} 
                                                            Video tag: {tag_id_from_video or 'None'}""")
        persist_rfid = tag_id if tag_id is not None else tag_id_from_video
        persist_name = cat_rfid_name_dict.get(persist_rfid) if persist_rfid else None
        persist_at = DateTimeUtil.get_utc_date_string(
            first_motion_outside_tm if first_motion_outside_tm > 0.0 else _wall()
        )
        record_here = _remote_link_up()
        if record_here:
            remote_observer_logged = False
        elif not remote_observer_logged:
            logging.warning(
                "[BACKEND] Remote control link is down. Motion is not stored on this device; "
                "the flap runs standalone until the link returns."
            )
            remote_observer_logged = True
        # Inside-only blocks (event_type None) are not a passage: nothing to persist.
        persist_event = record_here and event_type is not None
        should_write_pictures = persist_event and (
            (len(ids_exceeding_mouse_th) + len(ids_exceeding_nomouse_th) + len(ids_exceeding_own_cat_th) > 0)
            or (event_type in [EventType.CAT_WENT_OUTSIDE])
            or (tag_id is not None)
            or (tag_id_from_video is not None)
        )
        if should_write_pictures:
            for element in img_ids_for_motion_block:
                image_buffer.update_block_id(element, motion_block_id)
                if tag_id is not None:
                    image_buffer.update_tag_id(element, tag_id)
                elif tag_id_from_video is not None:
                    image_buffer.update_tag_id(element, tag_id_from_video)
            logging.info(f"[BACKEND] Minimal threshold exceeded or tag ID detected. Images will be written to the database. Updated block ID for {len(img_ids_for_motion_block)} elements to '{motion_block_id}' and tag ID to '{tag_id if tag_id is not None else ''}'")
            timeline_snapshot = list(motion_timeline_entries)
        else:
            if persist_event:
                logging.info(f"[BACKEND] No elements found that exceed the minimal threshold '{CONFIG['MIN_THRESHOLD']}' and no tag ID was detected. No picture database entry will be created.")
            if len(img_ids_for_motion_block) > 0:
                for element in img_ids_for_motion_block:
                    image_buffer.delete_by_id(element)
            timeline_snapshot = None

        if persist_event:
            db_thread = threading.Thread(
                target=_persist_concluded_motion,
                args=(CONFIG['KITTYHACK_DATABASE_PATH'], motion_block_id, all_events),
                kwargs={
                    "write_pictures": should_write_pictures,
                    "timeline_entries": timeline_snapshot,
                    "rfid": persist_rfid,
                    "cat_name": persist_name,
                    "created_at": persist_at,
                    "extra_infos": verdict_snapshot,
                },
                daemon=True,
            )
            db_thread.start()

        first_motion_outside_tm = 0.0
        first_motion_inside_tm = 0.0
        first_motion_inside_raw_tm = 0.0
        first_motion_outside_mono = 0.0
        first_motion_inside_mono = 0.0
        first_motion_inside_raw_mono = 0.0
        motion_block_active = False

        # Reset per-block passage state and start the post-event cooldown so that trailing PIR
        # motion (cat settling on the other side, sensor ghosting) cannot spawn a phantom event.
        entry_unlocked_in_block = False
        entry_unlocked_mono = 0.0
        pending_exit_rfid_check = False
        if CONFIG.get('IMMEDIATE_LOCK_AFTER_PASSAGE'):
            event_cooldown_until_mono = _mono() + EVENT_COOLDOWN_SECONDS

        if record_here and mqtt_bridge.mqtt_publisher:
            if tag_id is not None:
                cat_name = get_cat_name(tag_id)
            else:
                cat_name = get_cat_name(tag_id_from_video)
            if persist_event:
                mqtt_bridge.mqtt_publisher.publish_event_type(all_events, cat_name)
            mqtt_bridge.mqtt_publisher.publish_motion_outside(False)

        tag_id_from_video = None
        motion_timeline_entries = []
        if tag_id is not None:
            rfid.set_tag(None, 0.0)
            logging.info("[BACKEND] Forget the tag ID from the RFID reader.")

    def _motion_processing_suspended() -> bool:
        """True while new motion triggers must be ignored (fast-exit capture or post-event cooldown)."""
        if pending_fast_exit_finalize_mono > 0.0:
            return True
        if event_cooldown_until_mono > 0.0 and _mono() < event_cooldown_until_mono:
            return True
        return False

    # Periodically persist effective FPS into the active YOLO model metadata.
    last_fps_metadata_write_mono = 0.0
    last_written_effective_fps: float | None = None
    # Auto-recovery for rare post-boot degraded inference states.
    low_fps_window_count = 0
    last_low_fps_check_mono = 0.0
    last_auto_model_recover_mono = 0.0
    # Locals written each tick but also read by nested helpers (e.g. _finalize_motion_block).
    mouse_check_conditions = {
        "mouse_check_disabled": True,
        "no_mouse_detected": True,
        "sufficient_analysis_time": False,
    }
    motion_source = "PIR"
    use_camera_for_motion = False

    def process_tick():
        nonlocal cat_rfid_name_dict, cat_settings_map, deferred_entry_due_to_exit, entry_unlocked_in_block, entry_unlocked_mono, exit_in_progress, first_motion_inside_mono, first_motion_inside_raw_mono
        nonlocal first_motion_inside_raw_tm, first_motion_inside_tm, first_motion_outside_mono, first_motion_outside_tm, ids_of_current_motion_block, ids_with_mouse, inside_manually_locked_tm, inside_manually_unlocked
        nonlocal known_rfid_tags, last_auto_model_recover_mono, last_fps_metadata_write_mono, last_inside_crossing, last_inside_raw_crossing, last_low_fps_check_mono, last_motion_inside_mono, last_motion_inside_raw_mono
        nonlocal last_motion_outside_mono, last_motion_outside_tm, last_outside_crossing, last_written_effective_fps, low_fps_window_count, motion_block_id, motion_inside, motion_inside_mono
        nonlocal motion_inside_raw, motion_inside_raw_mono, motion_outside, motion_outside_mono, motion_outside_raw, pending_exit_rfid_check, pending_fast_exit_finalize_mono, previous_use_camera_for_motion
        nonlocal rfid_thread, rfid_field_echo_warned, rfid_field_requested, rfid_field_requested_mono, remote_observer_logged, suppress_entry_decision_after_fast_exit, suppress_inside_motion_block, suppress_outside_motion_block, tag_id, tag_id_from_video, tag_id_valid, tag_seen_mono
        nonlocal tag_timestamp, timeline_no_prey_logged, timeline_prey_logged, timeline_rfid_cat_logged, timeline_video_cat_logged, unlock_inside, unlock_inside_decision_made, unlock_inside_tm
        nonlocal miss_cam_unlock_mono
        nonlocal unlock_outside_tm, wait_for_outside_rising_after_exit
        nonlocal mouse_check_conditions, motion_source, use_camera_for_motion
        nonlocal motion_block_active, event_cooldown_until_mono, additional_verdict_infos, motion_timeline_entries
        nonlocal timeline_inside_reported, timeline_outside_reported, motion_inside_tm, motion_inside_raw_tm, motion_outside_tm
        nonlocal inside_unlock_needs_confirm, inside_unlock_safety_cooldown_until_mono, consecutive_max_unlocks_without_passage
        nonlocal magnet_protection_notified, last_pir_outside, pir_outside, pir_outside_raw, last_camera_cat_seen_mono
        nonlocal cam_last_frame_id, cam_last_frame_change_mono, cam_connection_lost, cam_detector_ready_mono
        nonlocal prey_cooldown_was_active

        # Camera connection edge detector: exactly one standalone event per
        # lost/restored transition, based on frame-id progress (boot-tolerant,
        # no events while no videostream exists, e.g. in tests).
        try:
            _videostream = getattr(_model_handler_module, "videostream", None)
            if _videostream is not None:
                _now_mono_cam = _mono()
                if cam_detector_ready_mono is None:
                    cam_detector_ready_mono = _now_mono_cam
                    cam_last_frame_id = int(_videostream.get_latest_frame_id() or 0)
                    cam_last_frame_change_mono = _now_mono_cam
                else:
                    _fid = int(_videostream.get_latest_frame_id() or 0)
                    if _fid != cam_last_frame_id:
                        cam_last_frame_id = _fid
                        cam_last_frame_change_mono = _now_mono_cam
                        if cam_connection_lost:
                            cam_connection_lost = False
                            logging.info("[BACKEND] Camera connection restored.")
                            _write_standalone_system_event(
                                EventType.CAMERA_CONNECTION_RESTORED,
                                TimelineAction.CAMERA_CONNECTION_RESTORED,
                            )
                    elif not cam_connection_lost and (_now_mono_cam - cam_last_frame_change_mono) > 25.0:
                        cam_connection_lost = True
                        logging.warning("[BACKEND] Camera connection lost (no new frames).")
                        _write_standalone_system_event(
                            EventType.CAMERA_CONNECTION_LOST,
                            TimelineAction.CAMERA_CONNECTION_LOST,
                        )
        except Exception:
            logging.debug("[BACKEND] Camera connection check failed", exc_info=True)

        # Persist effective FPS into info.json for the active YOLO model while running.
        try:
            if model_runtime.model_handler.get_run_state() and (not (CONFIG.get('TFLITE_MODEL_VERSION') or '').strip()):
                active_yolo_id = (CONFIG.get('YOLO_MODEL') or '').strip()
                now_mono = _mono()
                now_wall = _wall()
                if active_yolo_id and (now_mono - last_fps_metadata_write_mono) >= 60.0:
                    effective_fps, fps_tm = model_runtime.model_handler.get_effective_fps_snapshot()
                    # Write only if we have a reasonably fresh measurement.
                    if effective_fps is not None and fps_tm and (now_wall - float(fps_tm)) <= 180.0:
                        if (
                            last_written_effective_fps is None
                            or abs(float(effective_fps) - float(last_written_effective_fps)) >= 0.2
                            or (now_mono - last_fps_metadata_write_mono) >= 600.0
                        ):
                            wrote = YoloModel.update_model_metadata(
                                active_yolo_id,
                                {
                                    "EFFECTIVE_FPS": round(float(effective_fps), 2),
                                    "EFFECTIVE_FPS_UPDATED_AT_UTC": datetime.now(timezone.utc).isoformat(),
                                },
                            )
                            if wrote:
                                last_written_effective_fps = float(effective_fps)
                            # Rate-limit retries even if the write failed (missing model, FS error).
                            last_fps_metadata_write_mono = now_mono
        except Exception as e:
            logging.debug(f"[BACKEND] Failed to persist effective FPS to model info.json: {e}")

        # In remote-mode, recover automatically if inference gets stuck at very low FPS for sustained periods.
        try:
            if (
                is_remote_mode()
                and model_runtime.model_handler.get_run_state()
                and (not (CONFIG.get('TFLITE_MODEL_VERSION') or '').strip())
            ):
                now_mono = _mono()
                now_wall = _wall()
                if (now_mono - last_low_fps_check_mono) >= 60.0:
                    eff_fps, avg_inf_fps, fps_tm = model_runtime.model_handler.get_fps_metrics_snapshot()
                    fps_fresh = bool(fps_tm) and ((now_wall - float(fps_tm)) <= 180.0)

                    unhealthy = bool(
                        fps_fresh
                        and (eff_fps is not None)
                        and (avg_inf_fps is not None)
                        and (float(eff_fps) < 1.0)
                        and (float(avg_inf_fps) < 1.0)
                    )

                    if unhealthy:
                        low_fps_window_count += 1
                    else:
                        low_fps_window_count = 0

                    if (
                        low_fps_window_count >= 2
                        and (now_mono - last_auto_model_recover_mono) >= 300.0
                    ):
                        logging.warning(
                            "[BACKEND] Detected sustained low inference throughput "
                            f"(effective={float(eff_fps):.2f} FPS, avg inference={float(avg_inf_fps):.2f} FPS). "
                            "Reloading model runtime automatically."
                        )
                        ok, __handler = reload_model_handler_runtime()
                        if ok:
                            logging.info("[BACKEND] Automatic model runtime reload completed.")
                        else:
                            logging.warning("[BACKEND] Automatic model runtime reload failed.")
                        last_auto_model_recover_mono = now_mono
                        low_fps_window_count = 0

                    last_low_fps_check_mono = now_mono
        except Exception as e:
            logging.debug(f"[BACKEND] Low-FPS auto-recovery check failed: {e}")

        # Decide if the camera or the PIR should be used for motion detection
        use_camera_for_motion = CONFIG['USE_CAMERA_FOR_MOTION_DETECTION']

        # Log if the configuration has changed
        if use_camera_for_motion != previous_use_camera_for_motion and model_runtime.model_handler.check_videostream_status():
            previous_use_camera_for_motion = use_camera_for_motion
            if use_camera_for_motion:
                motion_source = "Camera"
                model_runtime.model_handler.set_videostream_buffer_size(1)
                # Check whether the model handler is running. If not, start it.
                if model_runtime.model_handler.get_run_state() == False:
                    logging.info("[BACKEND] Starting model handler for camera-based motion detection.")
                    model_runtime.model_handler.resume()
                    _sleep(0.5)
            else:
                motion_source = "PIR"
                model_runtime.model_handler.set_videostream_buffer_size(30)
                if motion_outside == 0 and model_runtime.model_handler.get_run_state() == True:
                    logging.info("[BACKEND] Currently no motion outside detected. Pausing model handler for PIR-based motion detection.")
                    model_runtime.model_handler.pause()
            logging.info(f"[BACKEND] Outside motion detection mode changed to {motion_source}.")
            image_buffer.clear()  # Clear the image buffer when switching motion detection mode

        last_outside = motion_outside
        last_inside = motion_inside
        last_inside_raw = motion_inside_raw
        last_outside_crossing_prev = last_outside_crossing
        last_inside_crossing_prev = last_inside_crossing
        last_inside_raw_crossing_prev = last_inside_raw_crossing

        if use_camera_for_motion:
            # Decide if motion occured currently. Look up to 5 seconds into the past for images with cats
            cat_imgs = image_buffer.get_filtered_ids_recent(seconds=5.0, min_own_cat_probability=CONFIG['CAT_THRESHOLD'])
            motion_outside = 1 if len(cat_imgs) > 0 else 0
            # Motion raw does not exist for the camera, so we set it to the same value as motion_outside
            motion_outside_raw = motion_outside
            # Still sample both PIRs: inside for passage, outside as confirm/2FA (not as motion)
            pir_outside, motion_inside, pir_outside_raw, motion_inside_raw = pir.get_states()
            if motion_outside == 1:
                last_camera_cat_seen_mono = _mono()
        else:
            pir_outside, motion_inside, pir_outside_raw, motion_inside_raw = pir.get_states()
            motion_outside = pir_outside
            motion_outside_raw = pir_outside_raw

        # Threshold-filtered motion (not raw PIR) for immediate-lock crossing detection.
        motion_outside_crossing = motion_outside
        motion_inside_crossing = motion_inside
        # Raw inside PIR (pre-lazy, pre-threshold) is additionally tracked for entry crossings:
        # very fast cats can trigger the inside PIR too briefly to pass the threshold filter, so
        # relying on the filtered signal alone would miss them.
        motion_inside_raw_crossing = motion_inside_raw

        # Update the motion timestamps
        if motion_outside == 1:
            motion_outside_mono = _mono()
        if motion_inside == 1:
            motion_inside_mono = _mono()
        if motion_inside_raw == 1:
            motion_inside_raw_mono = _mono()

        if use_camera_for_motion:
            # If we use the camera for motion detection, keep the outside motion-indicator longer active, since normally
            # no motion is detected anymore by the camera, when the cat is very close to the flap.
            motion_outside = lazy_cat_workaround(motion_outside, last_outside, motion_outside_mono, LAZY_CAT_DELAY_CAM_MOTION)
        else:
            # Since the PIR tracks motion in a wider area (and even directly in front of the flap), we do not need to keep
            # the motion active as long as with the camera motion detection
            motion_outside = lazy_cat_workaround(motion_outside, last_outside, motion_outside_mono, LAZY_CAT_DELAY_PIR_MOTION)
        
        motion_inside = lazy_cat_workaround(motion_inside, last_inside, motion_inside_mono, LAZY_CAT_DELAY_PIR_MOTION)
        motion_inside_raw = lazy_cat_workaround(motion_inside_raw, last_inside_raw, motion_inside_raw_mono, LAZY_CAT_DELAY_PIR_MOTION)

        # Update the shared motion state
        with motion_state_lock:
            motion_state["outside"] = motion_outside
            motion_state["inside"] = motion_inside

        previous_tag_id = tag_id
        tag_id, tag_timestamp = rfid.get_tag()

        # Track last-seen time for the currently active RFID tag using monotonic time.
        if tag_id is not None:
            if tag_seen_mono == 0.0 or tag_id != previous_tag_id:
                tag_seen_mono = _mono()

        # Magnet protection: expire safety cooldown, then allow RFID / PIR-rise / camera-quiet to resume.
        in_safety_cooldown = (
            inside_unlock_safety_cooldown_until_mono > 0.0
            and _mono() < inside_unlock_safety_cooldown_until_mono
        )
        if inside_unlock_safety_cooldown_until_mono > 0.0 and not in_safety_cooldown:
            logging.info(
                "[BACKEND] Inside-unlock safety cooldown ended. "
                "Still requiring a new confirmation (RFID or PIR rising edge)."
            )
            inside_unlock_safety_cooldown_until_mono = 0.0

        pir_outside_rising = last_pir_outside == 0 and pir_outside == 1
        last_pir_outside = pir_outside

        if tag_id is not None and tag_id != previous_tag_id:
            if inside_unlock_needs_confirm or in_safety_cooldown:
                logging.info(
                    f"[BACKEND] RFID tag '{tag_id}' clears inside-unlock magnet protection."
                )
            inside_unlock_needs_confirm = False
            inside_unlock_safety_cooldown_until_mono = 0.0
            in_safety_cooldown = False

        if pir_outside_rising and inside_unlock_needs_confirm and not in_safety_cooldown:
            logging.info(
                "[BACKEND] Outside PIR rising edge clears inside-unlock confirm hold."
            )
            inside_unlock_needs_confirm = False

        if (
            use_camera_for_motion
            and last_camera_cat_seen_mono > 0.0
            and (_mono() - last_camera_cat_seen_mono) >= INSIDE_UNLOCK_CONFIRM_QUIET_SECONDS
        ):
            _reset_inside_unlock_escalation("camera quiet")
            last_camera_cat_seen_mono = 0.0

        # Check if the RFID reader is still running. Otherwise restart it.
        if rfid.get_run_state() == RfidRunState.stopped:
            logging.warning("[BACKEND] RFID reader stopped unexpectedly. Restarting RFID reader.")
            rfid_thread = threading.Thread(target=rfid.run, args=(), daemon=True)
            rfid_thread.start()

        # Outside motion stopped
        if suppress_outside_motion_block and motion_outside == 0 and motion_outside_crossing == 0:
            suppress_outside_motion_block = False
        if suppress_inside_motion_block and motion_inside == 0 and motion_inside_crossing == 0:
            suppress_inside_motion_block = False

        if pending_fast_exit_finalize_mono > 0.0 and _mono() >= pending_fast_exit_finalize_mono:
            pending_fast_exit_finalize_mono = 0.0
            last_motion_outside_tm = _wall()
            logging.info(
                f"[BACKEND] Fast-exit post-capture finished. Finalizing motion block '{motion_block_id}'."
            )
            _finalize_motion_block("fast_in_out_crossing", locks_already_applied=True)

        # Safety net: finalize very long motion blocks even when outside motion never
        # cleanly falls to 0 (continuous movement near flap, camera noise).
        if motion_block_active and pending_fast_exit_finalize_mono <= 0.0:
            block_start_mono = first_motion_outside_mono if first_motion_outside_mono > 0.0 else first_motion_inside_raw_mono
            if block_start_mono <= 0.0:
                block_start_mono = first_motion_inside_mono
            if block_start_mono > 0.0 and (_mono() - block_start_mono) >= MAX_MOTION_BLOCK_SECONDS:
                last_motion_outside_tm = _wall()
                logging.warning(
                    f"[BACKEND] Motion block '{motion_block_id}' exceeded {MAX_MOTION_BLOCK_SECONDS:.0f}s. "
                    "Finalizing to prevent endless block growth."
                )
                _finalize_motion_block("outside_motion_timeout")

        if last_outside == 1 and motion_outside == 0:
            if not use_camera_for_motion and pending_fast_exit_finalize_mono <= 0.0:
                if model_runtime.model_handler.get_run_state() == True:
                    model_runtime.model_handler.pause()
                    # Wait for the last image to be processed
                    _sleep(0.5)
            last_motion_outside_tm = _wall()
            last_motion_outside_mono = _mono()
            if pending_fast_exit_finalize_mono > 0.0:
                logging.debug(
                    "[BACKEND] Motion stopped OUTSIDE during fast-exit post-capture; "
                    "waiting for capture timer before finalizing."
                )
            else:
                logging.info(f"[BACKEND] {motion_source}-based motion detection: Motion stopped OUTSIDE (Block ID: '{motion_block_id}')")
                _finalize_motion_block("outside_motion_end")
            if motion_inside == 0 and motion_inside_raw == 0:
                suppress_entry_decision_after_fast_exit = False

        if last_inside_raw == 1 and motion_inside_raw == 0: # Inside motion stopped (raw)
            last_motion_inside_raw_mono = motion_inside_raw_mono
            logging.debug(f"[BACKEND] Motion stopped INSIDE (raw)")
        
        if last_inside == 1 and motion_inside == 0: # Inside motion stopped
            last_motion_inside_mono = motion_inside_mono
            logging.info(f"[BACKEND] Motion stopped INSIDE")
            # Publish the inside motion state to MQTT
            if mqtt_bridge.mqtt_publisher:
                mqtt_bridge.mqtt_publisher.publish_motion_inside(False)
            if motion_outside == 0 and motion_inside_raw == 0:
                suppress_entry_decision_after_fast_exit = False

        # Enable the RFID antenna as soon as motion is detected. On the flap the
        # flag flips immediately. In remote mode it only flips when the flap
        # echoes it, so a missing echo must not re-arm the antenna every tick.
        if rfid.get_field():
            rfid_field_requested = False
            rfid_field_echo_warned = False
        elif (
            _remote_link_up()
            and (motion_outside == 1 or motion_inside == 1)
            and (tag_id == None or tag_id not in known_rfid_tags)
        ):
            now_mono = _mono()
            retry_due = (not rfid_field_requested) or (
                (now_mono - rfid_field_requested_mono) >= RFID_FIELD_RETRY_SECONDS
            )
            if retry_due:
                rfid.set_field(True)
                if rfid_field_requested and not rfid_field_echo_warned:
                    logging.warning(
                        "[BACKEND] RFID field was requested but is still off. "
                        f"Retrying every {RFID_FIELD_RETRY_SECONDS:.0f}s."
                    )
                    rfid_field_echo_warned = True
                elif not rfid_field_requested:
                    logging.info("[BACKEND] Enabled RFID field.")
                rfid_field_requested = True
                rfid_field_requested_mono = now_mono
        
        # Outside motion detected. Besides the rising edge, a block is also started while outside motion
        # persists without an outside block start: after MAX_MOTION_BLOCK_SECONDS finalized the block, or
        # when the rising edge fell into the post-event cooldown. Otherwise first_motion_outside_mono stays
        # 0, the prey analysis time never elapses and a cat sitting at the flap is never let in, not even
        # after its RFID tag was read.
        outside_start_missing = first_motion_outside_mono <= 0.0 and pending_fast_exit_finalize_mono <= 0.0
        if (last_outside == 0 or outside_start_missing) and motion_outside == 1 and not suppress_outside_motion_block and not _motion_processing_suspended():
            if last_outside == 1:
                logging.info("[BACKEND] Outside motion still present without an outside block start. Starting a new motion block.")
            if wait_for_outside_rising_after_exit:
                wait_for_outside_rising_after_exit = False
                # This is the first outside-motion rise after an exit just completed. With
                # immediate-lock-after-passage this is typically the (camera-delayed) reappearance
                # of the cat that just left: the outside camera only classifies the cat once it has
                # fully emerged, seconds after the inside PIR went quiet and the outside was re-locked.
                # Its RFID tag is still remembered, so the entry logic would otherwise immediately
                # re-open the inside for the cat that just exited. Suppress the entry decision for
                # this presence. Because this is set on a rising edge, the matching falling edge
                # (cat leaves the zone) is guaranteed to clear it via the motion-stop handlers above,
                # so it can never get stuck.
                if CONFIG.get('IMMEDIATE_LOCK_AFTER_PASSAGE'):
                    suppress_entry_decision_after_fast_exit = True
            motion_block_id += 1
            # Start a fresh block unless one is already active (e.g. started by an
            # inside-motion trigger in the same block). Keying this off motion_block_active
            # (not the timeline buffer) guarantees the block is activated even if a stale
            # timeline entry lingered from a previous, already-finalized block.
            if not motion_block_active:
                _timeline_start_motion_block(start_with_inside=False)
            else:
                timeline_append(motion_timeline_entries, TimelineAction.MOTION_OUTSIDE)
            # If we use the camera for motion detection, set the first motion timestamp a bit earlier to avoid missing the first motion
            if use_camera_for_motion:
                first_motion_outside_tm = _wall() - 0.5
                first_motion_outside_mono = _mono() - 0.5
                additional_log_info = f"| configured cat detection threshold: {CONFIG['CAT_THRESHOLD']} "
            else:
                first_motion_outside_tm = _wall()
                first_motion_outside_mono = _mono()
                model_runtime.model_handler.resume()
                additional_log_info = ""
            logging.info(f"[BACKEND] {motion_source}-based motion detection: Motion detected OUTSIDE {additional_log_info}(Block ID: {motion_block_id})")
            known_rfid_tags = CatsRepo.db_get_all_rfid_tags(CONFIG['KITTYHACK_DATABASE_PATH'])
            cat_rfid_name_dict = CatsRepo.get_cat_name_rfid_dict(CONFIG['KITTYHACK_DATABASE_PATH'])
            cat_settings_map = CatsRepo.get_cat_settings_map(CONFIG['KITTYHACK_DATABASE_PATH'])
            logging.info(f"[BACKEND] cat_settings_map: {cat_settings_map}")
            if mqtt_bridge.mqtt_publisher:
                mqtt_bridge.mqtt_publisher.publish_motion_outside(True)
        
        if last_inside_raw == 0 and motion_inside_raw == 1: # Inside motion detected
            logging.debug("[BACKEND] Motion detected INSIDE (raw)")
            first_motion_inside_raw_tm = _wall()
            first_motion_inside_raw_mono = _mono()

        # Immediate lock after passage: detect that the cat has crossed to the other side of the
        # flap and lock + finalize the event right away. The exit crossing uses the threshold-
        # filtered PIR/camera signal to avoid ghost triggers; the entry crossing additionally
        # accepts the raw inside PIR so very fast cats are not missed.
        if CONFIG.get('IMMEDIATE_LOCK_AFTER_PASSAGE') and not _motion_processing_suspended():
            # Exit passage: outside motion appears while an exit is in progress and the outside is unlocked.
            fast_exit_crossing = (
                motion_block_active
                and exit_in_progress
                and unlock_outside_tm > 0.0
                and magnets.get_outside_state()
                and last_outside_crossing_prev == 0
                and motion_outside_crossing == 1
                and _mono() > unlock_outside_tm + 0.2
            )
            # Entry passage: inside motion appears after an entry was granted in this block.
            # This intentionally does NOT require the inside to still be unlocked, so that a late
            # (often false-positive) prey re-lock cannot turn the cat finishing its entry into a
            # spurious exit. entry_unlocked_mono is the debounce reference and survives the re-lock.
            # We accept a rising edge on EITHER the filtered inside PIR OR the raw inside PIR: for
            # very fast cats the inside motion is often too brief to pass the threshold filter, so
            # the raw signal is required to not miss the passage.
            inside_crossing_rising = (
                (last_inside_crossing_prev == 0 and motion_inside_crossing == 1)
                or (last_inside_raw_crossing_prev == 0 and motion_inside_raw_crossing == 1)
            )
            fast_entry_crossing = (
                motion_block_active
                and not exit_in_progress
                and entry_unlocked_in_block
                and not inside_manually_unlocked
                and inside_crossing_rising
                and _mono() > entry_unlocked_mono + 0.2
            )

            if fast_exit_crossing or fast_entry_crossing:
                if fast_exit_crossing:
                    logging.info("[BACKEND] Immediate lock after passage: outside motion detected after unlock (exit crossing).")
                else:
                    logging.info("[BACKEND] Immediate lock after passage: inside motion detected after unlock (entry crossing).")

                # Make sure both motion timestamps exist so the event conclusion and the image
                # capture window are computed correctly.
                if first_motion_outside_mono <= 0.0 and motion_outside_crossing == 1:
                    motion_block_id += 1
                    first_motion_outside_tm = _wall()
                    first_motion_outside_mono = _mono()
                    if not any(e.get("action") == TimelineAction.MOTION_OUTSIDE for e in motion_timeline_entries):
                        timeline_append(motion_timeline_entries, TimelineAction.MOTION_OUTSIDE)
                if first_motion_inside_mono <= 0.0 and (motion_inside_crossing == 1 or motion_inside_raw_crossing == 1):
                    first_motion_inside_tm = _wall()
                    first_motion_inside_mono = _mono()
                    first_motion_inside_raw_tm = first_motion_inside_tm
                    first_motion_inside_raw_mono = first_motion_inside_mono
                last_motion_outside_tm = _wall()

                # Lock the flap immediately. This is the single source of the "Cat crossed the flap"
                # timeline entry and of the suppression flags.
                _apply_fast_crossing_locks()

                if fast_exit_crossing:
                    # Keep recording for a short while so the outside camera captures the cat that
                    # just left, then finalize. The post-capture window also blocks every new
                    # trigger via _motion_processing_suspended().
                    pending_fast_exit_finalize_mono = _mono() + FAST_EXIT_POST_CAPTURE_SECONDS
                    logging.info(
                        "[BACKEND] Immediate lock after exit passage: flap locked, "
                        f"continuing capture for {FAST_EXIT_POST_CAPTURE_SECONDS:.1f}s before finalizing event."
                    )
                else:
                    _finalize_motion_block("fast_in_out_crossing", locks_already_applied=True)

        if last_inside == 0 and motion_inside == 1 and not suppress_inside_motion_block and not _motion_processing_suspended(): # Inside motion detected
            logging.info("[BACKEND] Motion detected INSIDE")
            # For exit flows, inside motion can happen before outside motion.
            # Start the timeline early so the order is logical in the UI.
            if first_motion_outside_mono <= 0.0 and not motion_block_active:
                _timeline_start_motion_block(start_with_inside=True)
            else:
                timeline_append(motion_timeline_entries, TimelineAction.MOTION_INSIDE)
            cat_settings_map = CatsRepo.get_cat_settings_map(CONFIG['KITTYHACK_DATABASE_PATH'])
            logging.info(f"[BACKEND] cat_settings_map: {cat_settings_map}")
            first_motion_inside_tm = _wall()
            first_motion_inside_mono = _mono()
            # Determine if exit is allowed globally and per-cat (if identifiable and configured per-cat)
            per_cat_exit_allowed = False
            try:
                per_cat_exit_allowed, pending_exit_rfid_check, exit_flag = resolve_per_cat_exit(
                    CONFIG['ALLOWED_TO_EXIT'],
                    tag_id,
                    cat_settings_map,
                )
                if pending_exit_rfid_check:
                    if not rfid.get_field():
                        rfid.set_field(True)
                    logging.info("[BACKEND] Per-cat exit: waiting for RFID tag while inside motion is active (camera tag ignored).")
                elif exit_flag is not None:
                    try:
                        if exit_flag not in additional_verdict_infos:
                            additional_verdict_infos.append(exit_flag)
                            logging.info(f"[BACKEND] Per-cat exit: added verdict info '{exit_flag}' for RFID tag '{tag_id}'.")
                    except Exception:
                        pass
            except Exception:
                per_cat_exit_allowed = True
                pending_exit_rfid_check = False

            # Only attempt unlock now if we are not waiting for an RFID tag
            if not pending_exit_rfid_check:
                if check_allowed_to_exit() == True and per_cat_exit_allowed:
                    if magnets.get_inside_state() == True:
                        logging.info("[BACKEND] Inside magnet is already unlocked. Only one magnet is allowed. --> Outside magnet will not be unlocked.")
                    else:
                        logging.info("[BACKEND] Allow cats to exit.")
                        if magnets.check_queued("unlock_outside") == False:
                            magnets.queue_command("unlock_outside")
                            unlock_outside_tm = _mono()
                            _timeline_log_outside_open()
                            # Mark this motion block as exit
                            exit_in_progress = True
                else:
                    logging.info("[BACKEND] No cats are allowed to exit. YOU SHALL NOT PASS!")
            
            # Publish the inside motion state to MQTT
            if mqtt_bridge.mqtt_publisher:
                mqtt_bridge.mqtt_publisher.publish_motion_inside(True)

        # Turn off the RFID reader if no motion outside and inside
        if ( (motion_outside == 0) and (motion_inside == 0) and
            ((_mono() - last_motion_outside_mono) > RFID_READER_OFF_DELAY) and
            ((_mono() - last_motion_inside_mono) > RFID_READER_OFF_DELAY) ):
            if rfid.get_field():
                logging.info(f"[BACKEND] No motion outside since {RFID_READER_OFF_DELAY} seconds after the last motion. Stopping RFID reader.")
                rfid.set_field(False)
        
        # Close the magnet to the outside after the timeout
        if ( (motion_inside == 0) and
            (magnets.get_outside_state() == True) and
            ((_mono() - last_motion_inside_mono) > OPEN_OUTSIDE_TIMEOUT) and
            (magnets.check_queued("lock_outside") == False) ):
                magnets.queue_command("lock_outside")
                # Exit passage has ended from the control perspective. Keep the current
                # motion block alive but allow a fresh entry decision if outside motion
                # persists and turns into a valid entry attempt.
                exit_in_progress = False
                wait_for_outside_rising_after_exit = True
                _timeline_log_outside_close()

        # Check also for a cat via the camera, if the option is enabled and no RFID tag is detected.
        # Every frame of the motion block votes for its most prominent registered cat, weighted by
        # probability and box size: a cat directly at the flap fills the image, a second cat further
        # away on the stairs only a small box. The result is re-evaluated while the block runs, so a
        # single misdetected frame neither decides nor locks the identification, and an existing
        # identification is only revised when another cat scores clearly higher (hysteresis).
        if CONFIG['USE_CAMERA_FOR_CAT_DETECTION'] and motion_outside == 1 and first_motion_outside_tm > 0.0:
            imgs_with_cats = image_buffer.get_filtered_ids(first_motion_outside_tm, min_own_cat_probability=CONFIG['CAT_THRESHOLD'])
            if len(imgs_with_cats) > 0:
                # Only consider labels that belong to a registered cat; other classes
                # (e.g. persons or a vacuum robot) must not win the identification.
                known_cat_names = {str(name).lower() for name in cat_rfid_name_dict.values()}
                votes = {}  # cat name -> [frames, weighted score, best probability, best image ID]
                for element in imgs_with_cats:
                    img = image_buffer.get_by_id(element)
                    frame_cat = ""
                    frame_score = 0.0
                    frame_prob = 0.0
                    for obj in getattr(img, 'detected_objects', []):
                        obj_name = getattr(obj, 'object_name', '').lower()
                        obj_probability = getattr(obj, 'probability', 0.0)
                        obj_area = max(getattr(obj, 'width', 0.0), 0.0) * max(getattr(obj, 'height', 0.0), 0.0)
                        obj_score = obj_probability * obj_area
                        if obj_name in known_cat_names and obj_score > frame_score:
                            frame_score = obj_score
                            frame_prob = obj_probability
                            frame_cat = obj_name
                    if frame_cat:
                        vote = votes.setdefault(frame_cat, [0, 0.0, 0.0, None])
                        vote[0] += 1
                        vote[1] += frame_score
                        if frame_prob > vote[2]:
                            vote[2] = frame_prob
                            vote[3] = element
                detected_cat = ""
                eligible = {name: v for name, v in votes.items() if v[0] >= VIDEO_ID_MIN_FRAMES}
                if eligible:
                    detected_cat, (frames, score, max_prob, best_element) = max(
                        eligible.items(), key=lambda item: item[1][1]
                    )
                    current_cat = str(cat_rfid_name_dict.get(tag_id_from_video, "")).lower() if tag_id_from_video else ""
                    if current_cat and current_cat != detected_cat and current_cat in votes:
                        if score < votes[current_cat][1] * VIDEO_ID_SWITCH_RATIO:
                            detected_cat = current_cat
                # Look for the cat name in the values of the dictionary
                matching_tag = next((rfid for rfid, name in cat_rfid_name_dict.items() if name.lower() == detected_cat), None) if detected_cat else None
                if matching_tag and matching_tag != tag_id_from_video:
                    vote_summary = ", ".join(f"{name}: {v[0]} frames / score {v[1]:.0f}" for name, v in sorted(votes.items()))
                    if tag_id_from_video is None:
                        logging.info(f"[BACKEND] Detected cat '{detected_cat}' by video stream in {frames} frames (max probability {max_prob:.2f}, image ID {best_element}; votes: {vote_summary})")
                    else:
                        logging.info(f"[BACKEND] Revised video identification from '{get_cat_name(tag_id_from_video)}' to '{detected_cat}' (votes: {vote_summary})")
                    tag_id_from_video = matching_tag
                    logging.info(f"[BACKEND] Detected cat '{detected_cat}' matches RFID tag '{tag_id_from_video}'")
                    # The vote can switch cats after the entry decision was already taken.
                    # Redo that decision while the camera is still the authority, and lock
                    # again if the newly identified cat is not allowed in.
                    if unlock_inside_decision_made and _entry_decision_follows_video(
                        CONFIG['ALLOWED_TO_ENTER'], tag_id, tag_id_from_video, known_rfid_tags
                    ):
                        identified_tag, id_source = _identified_tag_for_entry(
                            tag_id, tag_id_from_video, known_rfid_tags, CONFIG['ALLOWED_TO_ENTER']
                        )
                        old_tag_id_valid = tag_id_valid
                        tag_id_valid = _compute_tag_id_valid_for_entry(
                            CONFIG['ALLOWED_TO_ENTER'], tag_id, identified_tag, cat_settings_map
                        )
                        logging.info(
                            f"[BACKEND] Revised video identification updates the entry decision "
                            f"for '{detected_cat}' (allowed={tag_id_valid})."
                        )
                        if CONFIG['ALLOWED_TO_ENTER'] == AllowedToEnter.CONFIGURE_PER_CAT and identified_tag is not None:
                            new_flag = _set_per_cat_entry_verdict_flag(additional_verdict_infos, tag_id_valid)
                            logging.info(
                                f"[BACKEND] Per-cat entry: updated verdict info '{new_flag}' "
                                f"for tag '{identified_tag}' after video revision (source: {id_source})."
                            )
                        _timeline_log_entry_decision(
                            identified_tag, id_source, tag_id_valid, rfid_for_name=tag_id
                        )
                        if old_tag_id_valid and not tag_id_valid:
                            if (
                                magnets.get_inside_state()
                                and magnets.check_queued("lock_inside") == False
                                and inside_manually_unlocked == False
                            ):
                                magnets.queue_command("lock_inside")
                                unlock_inside_tm = 0.0
                                _timeline_log_inside_close(TimelineAction.INSIDE_CLOSED_ENTRY_DENIED)
                                logging.info(
                                    "[BACKEND] Entry denied after the video identification was revised. "
                                    "Locking the inside door."
                                )
                    if timeline_video_cat_logged != matching_tag:
                        timeline_video_cat_logged = matching_tag
                        timeline_append(
                            motion_timeline_entries,
                            TimelineAction.CAT_DETECTED_VIDEO,
                            cat_name=get_cat_name(matching_tag),
                        )
            
        # A tag reported by the reader is real even when the field echo has not
        # arrived yet. Gating on the echo dropped chips for the whole visit
        # whenever the flap never confirmed the antenna.
        if tag_id and tag_id != previous_tag_id:
            logging.info(f"[BACKEND] RFID tag detected: '{tag_id}'.")
            if timeline_rfid_cat_logged != tag_id:
                timeline_rfid_cat_logged = tag_id
                timeline_append(
                    motion_timeline_entries,
                    TimelineAction.CAT_DETECTED_RFID,
                    cat_name=get_cat_name(tag_id),
                )
            if tag_id in known_rfid_tags:
                rfid.set_field(False)
                logging.info(f"[BACKEND] Detected RFID tag {tag_id} matches a known tag. Disabled RFID field.")

        # RFID overrides a prior video identification when both tags disagree.
        # In per-cat and known-cat modes, any newly read RFID must be authoritative,
        # even if the tag is unknown, to avoid keeping a stale video-based allow decision.
        if (
            motion_outside
            and tag_id
            and tag_id != previous_tag_id
            and not exit_in_progress
            and unlock_inside_decision_made
            and tag_id_from_video
            and tag_id != tag_id_from_video
            and (
                CONFIG['ALLOWED_TO_ENTER'] in (AllowedToEnter.CONFIGURE_PER_CAT, AllowedToEnter.KNOWN)
                or tag_id in known_rfid_tags
            )
        ):
            identified_tag, id_source = _identified_tag_for_entry(
                tag_id, tag_id_from_video, known_rfid_tags, CONFIG['ALLOWED_TO_ENTER']
            )
            old_tag_id_valid = tag_id_valid
            tag_id_valid = _compute_tag_id_valid_for_entry(
                CONFIG['ALLOWED_TO_ENTER'], tag_id, identified_tag, cat_settings_map
            )
            logging.info(
                f"[BACKEND] RFID tag '{tag_id}' overrides video tag '{tag_id_from_video}' "
                f"for entry decision (source: {id_source})."
            )
            timeline_append(
                motion_timeline_entries,
                TimelineAction.RFID_OVERRIDES_VIDEO,
                rfid_cat_name=get_cat_name(tag_id),
                video_cat_name=get_cat_name(tag_id_from_video),
            )
            _timeline_log_entry_decision(
                identified_tag,
                id_source,
                tag_id_valid,
                rfid_for_name=tag_id,
            )
            if CONFIG['ALLOWED_TO_ENTER'] == AllowedToEnter.CONFIGURE_PER_CAT:
                new_flag = _set_per_cat_entry_verdict_flag(additional_verdict_infos, tag_id_valid)
                logging.info(
                    f"[BACKEND] Per-cat entry: updated verdict info '{new_flag}' "
                    f"for tag '{identified_tag}' (source: {id_source})."
                )
                if tag_id_valid:
                    logging.info("[BACKEND] Per-cat mode: entry allowed for this cat.")
                else:
                    logging.info("[BACKEND] Per-cat mode: entry not allowed (unknown or disabled).")
            if old_tag_id_valid and not tag_id_valid:
                if (
                    magnets.get_inside_state()
                    and magnets.check_queued("lock_inside") == False
                    and inside_manually_unlocked == False
                ):
                    magnets.queue_command("lock_inside")
                    unlock_inside_tm = 0.0
                    _timeline_log_inside_close(TimelineAction.INSIDE_CLOSED_ENTRY_DENIED)
                    logging.info(
                        "[BACKEND] Entry denied after RFID overrode video identification; locking inside door."
                    )

        # Handle pending per-cat exit decision while inside motion remains active
        if pending_exit_rfid_check and not _motion_processing_suspended():
            if motion_inside == 0:
                pending_exit_rfid_check = False
                logging.info("[BACKEND] Inside motion ended before RFID tag was detected; outside will remain locked.")
            elif tag_id is not None:
                try:
                    per_cat_exit_allowed2, _, exit_flag2 = resolve_per_cat_exit(
                        AllowedToExit.CONFIGURE_PER_CAT,
                        tag_id,
                        cat_settings_map,
                    )

                    if magnets.get_inside_state() == True:
                        logging.info("[BACKEND] Inside magnet is already unlocked. Only one magnet is allowed. --> Outside magnet will not be unlocked.")
                    else:
                        flag = exit_flag2 or str(EventType.EXIT_PER_CAT_DENIED)
                        if check_allowed_to_exit() and per_cat_exit_allowed2:
                            logging.info("[BACKEND] Allow cats to exit (per-cat: RFID tag detected).")
                            if magnets.check_queued("unlock_outside") == False:
                                magnets.queue_command("unlock_outside")
                                unlock_outside_tm = _mono()
                                _timeline_log_outside_open()
                                # Mark this motion block as exit
                                exit_in_progress = True
                        else:
                            logging.info("[BACKEND] No cats are allowed to exit (per-cat decision). YOU SHALL NOT PASS!")

                        if flag not in additional_verdict_infos:
                            additional_verdict_infos.append(flag)
                            logging.info(f"[BACKEND] Per-cat exit: added verdict info '{flag}' for RFID tag '{tag_id}'.")
                            
                except Exception as _e:
                    logging.error(f"[BACKEND] Error while deciding per-cat exit after RFID detection: {_e}")
                finally:
                    pending_exit_rfid_check = False

        # Check if we are allowed to open the inside direction
        if (
            motion_outside
            and not unlock_inside_decision_made
            and not suppress_entry_decision_after_fast_exit
            and not wait_for_outside_rising_after_exit
        ):
            # Skip entry decision if this motion block represents an exit
            if exit_in_progress:
                if not deferred_entry_due_to_exit:
                    deferred_entry_due_to_exit = True
                    timeline_append(motion_timeline_entries, TimelineAction.EXIT_SKIPPED_ENTRY)
                    logging.info("[BACKEND] Skipping entry decision because exit is in progress for this motion block.")
            else:
                if deferred_entry_due_to_exit:
                    logging.info("[BACKEND] Exit flow ended while outside motion persists. Re-evaluating entry decision for current motion block.")
                    deferred_entry_due_to_exit = False
                identified_tag, id_source = _identified_tag_for_entry(
                    tag_id, tag_id_from_video, known_rfid_tags, CONFIG['ALLOWED_TO_ENTER']
                )

                # Decide by mode
                if CONFIG['ALLOWED_TO_ENTER'] == AllowedToEnter.CONFIGURE_PER_CAT and identified_tag is not None:
                    tag_id_valid = _compute_tag_id_valid_for_entry(
                        CONFIG['ALLOWED_TO_ENTER'], tag_id, identified_tag, cat_settings_map
                    )
                    unlock_inside_decision_made = True
                    try:
                        flag = _set_per_cat_entry_verdict_flag(additional_verdict_infos, tag_id_valid)
                        logging.info(
                            f"[BACKEND] Per-cat entry: set verdict info '{flag}' "
                            f"for tag '{identified_tag}' (source: {id_source})."
                        )
                    except Exception:
                        pass
                    if tag_id_valid:
                        logging.info("[BACKEND] Per-cat mode: entry allowed for this cat.")
                    else:
                        logging.info("[BACKEND] Per-cat mode: entry not allowed (unknown or disabled).")
                    _timeline_log_entry_decision(identified_tag, id_source, tag_id_valid, rfid_for_name=tag_id)
                elif CONFIG['ALLOWED_TO_ENTER'] == AllowedToEnter.KNOWN and identified_tag is not None:
                    tag_id_valid = True
                    unlock_inside_decision_made = True
                    _timeline_log_entry_decision(identified_tag, id_source, True, rfid_for_name=tag_id)
                    logging.info("[BACKEND] Detected RFID tag is in the database. Kitty is allowed to enter...")
                elif CONFIG['ALLOWED_TO_ENTER'] == AllowedToEnter.KNOWN and tag_id and tag_id not in known_rfid_tags:
                    tag_id_valid = False
                    unlock_inside_decision_made = True
                    _timeline_log_entry_decision(None, "RFID", False, rfid_for_name=tag_id)
                    logging.info("[BACKEND] Unknown RFID tag is not registered. Entry denied.")
                elif CONFIG['ALLOWED_TO_ENTER'] == AllowedToEnter.ALL_RFIDS and tag_id is not None:
                    tag_id_valid = True
                    unlock_inside_decision_made = True
                    logging.info("[BACKEND] All RFID tags are allowed. Kitty is allowed to enter...")
                elif CONFIG['ALLOWED_TO_ENTER'] == AllowedToEnter.NONE:
                    tag_id_valid = False
                    unlock_inside_decision_made = True
                    logging.info("[BACKEND] No cats are allowed to enter. The door stays closed.")
                elif CONFIG['ALLOWED_TO_ENTER'] == AllowedToEnter.ALL:
                    tag_id_valid = True
                    unlock_inside_decision_made = True
                    logging.info("[BACKEND] All cats are allowed to enter. Kitty is allowed to enter...")

        # Forget the tag after the tag timeout and no motion outside:
        if ( (tag_id is not None) and 
            (tag_seen_mono > 0.0) and
            (_mono() > (tag_seen_mono + TAG_TIMEOUT)) and
            (motion_outside == 0) ):
            rfid.set_tag(None, 0.0)
            tag_seen_mono = 0.0
            logging.info("[BACKEND] Tag timeout reached. Forget the tag.")

        if image_buffer.size() > 0 and first_motion_outside_mono > 0.0:
            # Process all elements in the buffer
            ids_of_current_motion_block = image_buffer.get_filtered_ids_mono(min_timestamp_mono=first_motion_outside_mono)
            ids_with_mouse = image_buffer.get_filtered_ids_mono(min_timestamp_mono=first_motion_outside_mono, min_mouse_probability=CONFIG['MOUSE_THRESHOLD'])
        else:
            ids_of_current_motion_block = []
            ids_with_mouse = []

        # Check if the inside magnet should be unlocked
        # Apply per-cat prey detection override (disable prey detection for this cat if configured)
        prey_detection_enabled, per_cat_prey_detection_disabled = resolve_prey_detection_enabled(
            CONFIG['MOUSE_CHECK_ENABLED'],
            tag_id,
            tag_id_from_video,
            cat_settings_map,
        )
        try:
            if per_cat_prey_detection_disabled:
                current_tag_any = tag_id if tag_id else tag_id_from_video
                try:
                    flag = str(EventType.PER_CAT_PREY_DISABLED)
                    if flag not in additional_verdict_infos:
                        additional_verdict_infos.append(flag)
                        id_source = "RFID" if tag_id else "video"
                        logging.info(
                            f"[BACKEND] Per-cat prey detection: added verdict info '{flag}' "
                            f"for tag '{current_tag_any}' (source: {id_source})."
                        )
                        timeline_append(
                            motion_timeline_entries,
                            TimelineAction.PER_CAT_PREY_DISABLED,
                            cat_name=get_cat_name(current_tag_any),
                        )
                except Exception:
                    pass
        except Exception:
            pass

        analysis_elapsed_s = 0.0
        try:
            if first_motion_outside_mono > 0.0:
                analysis_elapsed_s = max(0.0, _mono() - float(first_motion_outside_mono))
        except Exception:
            analysis_elapsed_s = 0.0

        mouse_check, mouse_check_conditions = compute_mouse_check(
            prey_detection_enabled,
            len(ids_with_mouse),
            analysis_elapsed_s,
            float(CONFIG.get('MIN_SECONDS_TO_ANALYZE', 0.0) or 0.0),
        )

        # If per-cat prey detection is disabled for the currently identified cat,
        # ignore the global prey timeout gate for unlocking. This ensures that
        # late RFID identification can still disable prey gating even if prey was
        # detected a few seconds earlier by the camera.
        # prey_detection_mono == 0.0 means no prey has been detected since the
        # backend started — treat that as "timeout elapsed", otherwise the check
        # would falsely block the unlock for LOCK_DURATION_AFTER_PREY_DETECTION
        # seconds after every service restart (_mono() is small just
        # after boot, so the difference would be < the configured duration).
        prey_mono = float(getattr(backend_main, "prey_detection_mono", 0.0) or 0.0)
        no_prey_within_timeout_effective = no_prey_within_timeout(
            per_cat_prey_detection_disabled,
            prey_mono,
            _mono(),
            float(CONFIG['LOCK_DURATION_AFTER_PREY_DETECTION']),
        )

        # Prey cooldown expiry edge: active -> inactive through elapsed time
        # (prey_mono still set) writes one standalone event and clears the
        # timestamps. A manual reset zeroes prey_detection_mono first (its
        # own event already exists), so it must not double-fire here.
        _prey_cooldown_active = prey_mono > 0.0 and (
            _mono() - prey_mono
        ) <= float(CONFIG['LOCK_DURATION_AFTER_PREY_DETECTION'])
        if prey_cooldown_was_active and not _prey_cooldown_active and prey_mono > 0.0:
            logging.info("[BACKEND] Prey lock duration elapsed - entry released again.")
            _write_standalone_system_event(
                EventType.PREY_COOLDOWN_EXPIRED,
                TimelineAction.PREY_COOLDOWN_EXPIRED,
            )
            backend_main.prey_detection_mono = 0.0
            backend_main.prey_detection_tm = 0.0
            prey_mono = 0.0
        prey_cooldown_was_active = _prey_cooldown_active

        unlock_inside_conditions = build_unlock_inside_conditions(
            motion_outside=motion_outside == 1,
            tag_id_valid=tag_id_valid,
            inside_locked=magnets.get_inside_state() == False,
            mouse_check=mouse_check,
            outside_locked=magnets.get_outside_state() == False,
            no_unlock_queued=magnets.check_queued("unlock_inside") == False,
            no_prey_within_timeout_effective=no_prey_within_timeout_effective,
            not_manually_locked=inside_manually_locked_tm == 0.0 or (_mono() - inside_manually_locked_tm) > MAX_UNLOCK_TIME,
            not_held_after_max_unlock=not inside_unlock_needs_confirm,
            not_in_safety_cooldown=(
                inside_unlock_safety_cooldown_until_mono <= 0.0
                or _mono() >= inside_unlock_safety_cooldown_until_mono
            ),
            pir_ok_for_camera_entry=pir_ok_for_camera_entry(
                bool(CONFIG.get("REQUIRE_OUTSIDE_PIR_FOR_CAMERA_ENTRY", False)),
                bool(CONFIG.get("USE_CAMERA_FOR_MOTION_DETECTION", False)),
                bool(CONFIG.get("USE_CAMERA_FOR_CAT_DETECTION", False)),
                pir_outside == 1,
            ),
            not_in_miss_pause=not camera_unlock_paused(
                miss_pause_until, _mono(), tag_id,
                enabled=CONFIG.get("CAMERA_UNLOCK_MISS_COUNT", 0),
            ),
        )

        if not hasattr(backend_main, "previous_mouse_check_conditions"):
            backend_main.previous_mouse_check_conditions = mouse_check_conditions
        else:
            for key, value in mouse_check_conditions.items():
                if backend_main.previous_mouse_check_conditions[key] != value:
                    logging.info(f"[BACKEND] Mouse check condition '{key}' changed to {value}.")
            
            # If the prey detection is enabled, check if this is the first iteration with detected prey
            if (
                mouse_check == False
                and mouse_check_conditions["no_mouse_detected"] == False
                and backend_main.previous_mouse_check_conditions["no_mouse_detected"] == True
                and not exit_in_progress
            ):
                backend_main.prey_detection_mono = _mono()
                backend_main.prey_detection_tm = _wall()
                # Cooldown start edge: the entry is now locked due to detected
                # prey (either the inside is re-locked below, or the unlock
                # gate stays blocked for the lock duration). One standalone
                # event per active window - a refresh while already active
                # only extends it, and expiry/reset write the closing event.
                if not prey_cooldown_was_active:
                    prey_cooldown_was_active = True
                    _write_standalone_system_event(
                        EventType.PREY_COOLDOWN_STARTED,
                        TimelineAction.PREY_COOLDOWN_STARTED,
                        event_text=f"{int(float(CONFIG['LOCK_DURATION_AFTER_PREY_DETECTION']))} s",
                    )
                if not timeline_prey_logged:
                    timeline_prey_logged = True
                    timeline_append(motion_timeline_entries, TimelineAction.PREY_DETECTED)
                logging.info(
                    f"[BACKEND] Detected prey in the images. Set prey detection times (mono={backend_main.prey_detection_mono}, wall={backend_main.prey_detection_tm})."
                )

            if backend_main.previous_mouse_check_conditions != mouse_check_conditions:
                logging.info(f"[BACKEND] Mouse check conditions: {mouse_check_conditions}")
                backend_main.previous_mouse_check_conditions = mouse_check_conditions

        if not hasattr(backend_main, "previous_unlock_inside_conditions"):
            backend_main.previous_unlock_inside_conditions = unlock_inside_conditions
        else:
            for key, value in unlock_inside_conditions.items():
                if backend_main.previous_unlock_inside_conditions.get(key) != value:
                    logging.info(f"[BACKEND] Unlock inside Condition '{key}' changed to {value}. ({sum(unlock_inside_conditions.values())}/{len(unlock_inside_conditions)} conditions fulfilled)")
                    if key == "inside_locked" and mqtt_bridge.mqtt_publisher:
                        mqtt_bridge.mqtt_publisher.publish_lock_inside(value)
                    elif key == "outside_locked" and mqtt_bridge.mqtt_publisher:
                        mqtt_bridge.mqtt_publisher.publish_lock_outside(value)
                    elif key == "no_prey_within_timeout" and mqtt_bridge.mqtt_publisher:
                        mqtt_bridge.mqtt_publisher.publish_prey_detected(not value)
            if backend_main.previous_unlock_inside_conditions != unlock_inside_conditions:
                logging.info(f"[BACKEND] Unlock inside conditions: {unlock_inside_conditions}")
                backend_main.previous_unlock_inside_conditions = unlock_inside_conditions

        unlock_inside = all(unlock_inside_conditions.values())

        if (
            mouse_check
            and prey_detection_enabled
            and not timeline_no_prey_logged
            and first_motion_outside_mono > 0.0
            and not exit_in_progress
        ):
            timeline_no_prey_logged = True
            timeline_append(motion_timeline_entries, TimelineAction.NO_PREY_DETECTED)

        # Lock the inside if there was a mouse detected after the door was already unlocked
        if (mouse_check == False and magnets.get_inside_state() and magnets.check_queued("lock_inside") == False and inside_manually_unlocked == False):
                magnets.queue_command("lock_inside")
                unlock_inside_tm = 0.0
                _timeline_log_inside_close(TimelineAction.INSIDE_CLOSED_PREY)

        if (unlock_inside and not _motion_processing_suspended()) or manual_door_override['unlock_inside']:
            logging.info(f"[BACKEND] Door unlock requested {'(manual override)' if manual_door_override['unlock_inside'] else ''}")
            logging.debug(f"[BACKEND] Motion outside: {motion_outside}, Motion inside: {motion_inside}, Tag ID: {tag_id}, Tag valid: {tag_id_valid}, Motion block ID: {motion_block_id}, Images with mouse: {len(ids_with_mouse)}, Images in current block: {len(ids_of_current_motion_block)} ({ids_of_current_motion_block})")
            if manual_door_override['unlock_inside'] and magnets.get_inside_state():
                logging.info("[BACKEND] Manual override: Inside door is already open.")
            else:
                magnets.empty_queue()
                magnets.queue_command("unlock_inside")
                unlock_inside_tm = _mono()
                if not manual_door_override['unlock_inside'] and not tag_id:
                    miss_cam_unlock_mono = unlock_inside_tm
                _timeline_log_inside_open(manual=bool(manual_door_override['unlock_inside']))
                if manual_door_override['unlock_inside']:
                    inside_manually_unlocked = True
                    inside_unlock_needs_confirm = False
                    inside_unlock_safety_cooldown_until_mono = 0.0
                    _track_door_action(EventType.MANUALLY_UNLOCKED, TimelineAction.INSIDE_OPENED_MANUAL)
                else:
                    inside_manually_unlocked = False
                    # Remember that an entry was granted in this block. Used by the immediate-lock
                    # entry-passage detection so the cat finishing its entry is not mistaken for an exit.
                    entry_unlocked_in_block = True
                    entry_unlocked_mono = _mono()
            
            manual_door_override['unlock_inside'] = False

        if manual_door_override['unlock_outside']:
            if magnets.get_outside_state():
                logging.info("[BACKEND] Manual override: Outside door is already open.")
            else:
                logging.info("[BACKEND] Manual override: Opening outside door")
                magnets.empty_queue()
                magnets.queue_command("unlock_outside")
                unlock_outside_tm = _mono()
                _timeline_log_outside_open()
                _track_door_action(EventType.MANUALLY_UNLOCKED_OUTSIDE, TimelineAction.OUTSIDE_OPENED_MANUAL)

            manual_door_override['unlock_outside'] = False

        if manual_door_override['lock_outside']:
            if magnets.get_outside_state():
                logging.info("[BACKEND] Manual override: Locking outside door")
                magnets.empty_queue()
                # Same remote-mode reasoning as lock_inside below: queue the
                # lock explicitly so the flap locks even when empty_queue()
                # only clears local pending intents.
                if magnets.get_outside_state() and magnets.check_queued("lock_outside") == False:
                    magnets.queue_command("lock_outside")
                _timeline_log_outside_close()
                _track_door_action(EventType.MANUALLY_LOCKED_OUTSIDE, TimelineAction.OUTSIDE_CLOSED_MANUAL)
            else:
                logging.info("[BACKEND] Manual override: Outside door is already locked.")
            manual_door_override['lock_outside'] = False

        if manual_door_override['lock_inside']:
            if magnets.get_inside_state():
                logging.info("[BACKEND] Manual override: Locking inside door")
                magnets.empty_queue()
                # On the flap, empty_queue() locks immediately. In remote mode it
                # only clears local pending intents, so the flap stays open unless
                # lock_inside is sent. A recognized cat keeps mouse_check True, so
                # the prey re-lock path will not close the door either.
                if magnets.get_inside_state() and magnets.check_queued("lock_inside") == False:
                    magnets.queue_command("lock_inside")
                _timeline_log_inside_close(TimelineAction.INSIDE_CLOSED_MANUAL)
                _track_door_action(EventType.MANUALLY_LOCKED, TimelineAction.INSIDE_CLOSED_MANUAL)
            else:
                logging.info("[BACKEND] Manual override: Inside door is already locked.")
            inside_manually_unlocked = False
            inside_manually_locked_tm = _mono()  # Set the timestamp when manually locked
            manual_door_override['lock_inside'] = False
            
        # Check if maximum unlock time is exceeded
        if magnets.get_inside_state() and (_mono() - unlock_inside_tm > MAX_UNLOCK_TIME) and magnets.check_queued("lock_inside") == False:
            logging.warning("[BACKEND] Maximum unlock time exceeded for inside door. Forcing lock.")
            magnets.queue_command("lock_inside")
            _timeline_log_inside_close(TimelineAction.INSIDE_CLOSED_MAX_TIME)
            was_manual_unlock = bool(inside_manually_unlocked)
            if inside_manually_unlocked:
                inside_manually_unlocked = False
            was_held = inside_unlock_needs_confirm
            inside_unlock_needs_confirm = True
            if not was_manual_unlock:
                consecutive_max_unlocks_without_passage += 1
                if consecutive_max_unlocks_without_passage >= 2:
                    inside_unlock_safety_cooldown_until_mono = _mono() + INSIDE_UNLOCK_SAFETY_COOLDOWN_SECONDS
                    logging.warning(
                        "[BACKEND] Second max-unlock without passage. "
                        f"Starting {INSIDE_UNLOCK_SAFETY_COOLDOWN_SECONDS:.0f}s inside-unlock safety cooldown "
                        "(camera and PIR auto-unlock blocked; RFID and manual unlock still work)."
                    )
                    _write_standalone_system_event(
                        EventType.INSIDE_UNLOCK_SAFETY_COOLDOWN,
                        TimelineAction.INSIDE_UNLOCK_SAFETY_COOLDOWN,
                    )
                else:
                    logging.warning(
                        "[BACKEND] Inside unlock held after max time. "
                        "Camera-only motion will not re-unlock until RFID, a new outside PIR trigger, "
                        "or camera detections go quiet."
                    )
            else:
                logging.warning(
                    "[BACKEND] Inside unlock held after manual max time. "
                    "Camera-only motion will not re-unlock until confirmation."
                )
            if not was_held:
                _notify_magnet_protection()
            _track_door_action(EventType.MAX_UNLOCK_TIME_EXCEEDED, TimelineAction.INSIDE_CLOSED_MAX_TIME)

        if magnets.get_outside_state() and (_mono() - unlock_outside_tm > MAX_UNLOCK_TIME) and magnets.check_queued("lock_outside") == False:
            logging.warning("[BACKEND] Maximum unlock time exceeded for outside door. Forcing lock.")
            magnets.queue_command("lock_outside")
            _timeline_log_outside_close()
            _track_door_action(EventType.MAX_UNLOCK_TIME_EXCEEDED_OUTSIDE, TimelineAction.OUTSIDE_CLOSED_MAX_TIME)

        last_outside_crossing = motion_outside_crossing
        last_inside_crossing = motion_inside_crossing
        last_inside_raw_crossing = motion_inside_raw_crossing
            

    def _shutdown_backend():
        # RFID Cleanup on shutdown:
        rfid.stop_read(wait_for_stop=True)
        rfid.set_field(False)
        rfid.set_power(False)

        # MQTT Cleanup on shutdown:
        cleanup_mqtt()

        # Ensure all magnets are locked before exit
        if magnets:
            magnets.empty_queue(shutdown=True)

        logging.info("[BACKEND] Stopped backend.")
        sigterm_monitor.signal_task_done()

    if not run_forever:
        return BackendLoopContext(
            pir=pir,
            magnets=magnets,
            rfid=rfid,
            tick=process_tick,
            shutdown=_shutdown_backend,
        )

    while not sigterm_monitor.stop_now:
        try:
            _sleep(0.1)  # sleep to reduce CPU load
            process_tick()
        except Exception as e:
            # Log full traceback to identify the real call site in case of an exception in the backend loop
            logging.exception(f"[BACKEND] Exception in backend occured: {e}")
        
    _shutdown_backend()