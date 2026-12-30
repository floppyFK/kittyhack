"""Shared module-level reactive triggers and update-progress state for the UI."""

import logging
import os
import threading
import time as tm

from shiny import reactive

from src.paths import kittyhack_root

reload_trigger_wlan = reactive.Value(0)
reload_trigger_photos = reactive.Value(0)

# Process-wide "already reloaded for this last_imgblock_ts" stand. The DB
# poll in session_setup runs once per browser session, but
# reload_trigger_photos is global: without this shared stand, every session
# would bump (and re-render) once per new event, staggered by poll phase.
_photos_imgblock_seen: list = [None]


def photos_imgblock_seen_ts():
    """Last last_imgblock_ts value already turned into a reload (or None)."""
    return _photos_imgblock_seen[0]


def mark_photos_imgblock_seen(ts) -> None:
    """Record ``ts`` as already handled, without bumping the trigger."""
    if ts is not None:
        _photos_imgblock_seen[0] = float(ts)


def take_photos_imgblock_reload(ts) -> bool:
    """True exactly once per new ``ts`` process-wide (first call = baseline)."""
    if ts is None:
        return False
    ts = float(ts)
    if _photos_imgblock_seen[0] is None:
        _photos_imgblock_seen[0] = ts
        return False
    if ts == _photos_imgblock_seen[0]:
        return False
    _photos_imgblock_seen[0] = ts
    return True


def bump_reload_trigger_photos(seen_ts=None) -> None:
    """Bump the photos reload trigger, optionally marking ``seen_ts`` handled."""
    if seen_ts is not None:
        mark_photos_imgblock_seen(seen_ts)
    reload_trigger_photos.set(reload_trigger_photos.get() + 1)
event_subject_mode_revision = reactive.Value(0)
reload_trigger_ai = reactive.Value(0)
reload_trigger_config = reactive.Value(0)
reload_trigger_api_tokens = reactive.Value(0)
stats_hidden_cats_revision = reactive.Value(0)

ls_project_choices = reactive.Value({})

live_view_refresh_nonce = reactive.Value(0)
live_view_aspect = reactive.Value((4, 3))

update_progress_state = {
    "in_progress": False,
    "step": 0,
    "max_steps": 8,
    "message": "",
    "detail": "",
    "result": None,
    "error_msg": "",
    "is_venv_update": False,
    # False: the failure did not change the install, so the UI must not demand a reboot.
    "reboot_required": True,
}
update_progress_lock = threading.Lock()


def set_update_progress(**kwargs):
    """Thread-safe update of keys in ``update_progress_state``."""
    with update_progress_lock:
        update_progress_state.update(kwargs)


def get_update_progress():
    """Return a copy of the current update-progress snapshot."""
    with update_progress_lock:
        return update_progress_state.copy()


def update_dialog_is_open() -> bool:
    """True while the update progress or reboot/error dialog should stay in front.

    A remote update drops the control websocket on purpose. That must not raise
    the "remote disconnected" modal over the update dialog.
    """
    state = get_update_progress()
    if state.get("in_progress"):
        return True
    return state.get("result") in ("ok", "error", "reboot_dialog")


user_wlan_action_in_progress = False


def _wlan_action_marker_path() -> str:
    """Filesystem path for the cross-service WLAN-action-in-progress marker."""
    return os.path.join(kittyhack_root(), ".wlan-action-in-progress")


def _set_wlan_action_in_progress(active: bool) -> None:
    """Set/clear a cross-service marker for intentional WLAN reconfiguration."""
    global user_wlan_action_in_progress
    user_wlan_action_in_progress = bool(active)

    marker = _wlan_action_marker_path()
    if active:
        try:
            with open(marker, "w", encoding="utf-8") as f:
                f.write(str(tm.time()))
        except Exception as e:
            logging.warning(
                f"[WLAN ACTION] Failed to create marker file '{marker}': {e}"
            )
    else:
        try:
            if os.path.exists(marker):
                os.remove(marker)
        except Exception as e:
            logging.warning(
                f"[WLAN ACTION] Failed to remove marker file '{marker}': {e}"
            )
