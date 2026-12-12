"""Live view tab UI, door actions, last events."""

import asyncio
import os
import pandas as pd
from datetime import datetime, timedelta
from shiny import render, ui, reactive
import logging
import html as html_module
from zoneinfo import ZoneInfo
from faicons import icon_svg
import hashlib
from src.baseconfig import (
    CONFIG,
    AllowedToEnter,
    normalize_event_subject_mode,
    set_language,
    update_single_config_parameter,
)
from src.helper import (
    DateTimeUtil,
    EventType,
    Result,
)
from src.database import (
    CatsRepo,
    EventsRepo,
    ReturnDataCatDB,
    VisitStatsRepo,
    last_imgblock_ts,
)
from src.statistics import apply_manual_location, format_duration, parse_utc_datetime
from src.event_timeline import (
    TimelineAction,
    timeline_append,
    timeline_entries_to_html,
    timeline_fallback_from_event_type,
    timeline_extract_latest_event,
)
from src.mode import is_remote_mode
from src.backend import backend_main, update_mqtt_config, manual_door_override
from src.server_ui.state import (
    bump_reload_trigger_photos,
    event_subject_mode_revision,
    reload_trigger_photos,
    reload_trigger_config,
)
from src.server_ui.context import SessionContext
from src.server_ui.helpers import (
    event_subject_mode_button,
    subject_mode_click_advanced,
    toggle_event_subject_mode,
)

_ = set_language(CONFIG["LANGUAGE"])

if is_remote_mode():
    from src.remote.hardware import Magnets, Pir  # type: ignore
else:
    from src.magnets_rfid import Magnets
    from src.pir import Pir

from src.server_ui.event_modal import btn_show_event, show_event_server


def _clean_cell(value) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except TypeError:
        pass
    return str(value).strip()


def _cat_initial(name: str) -> str:
    text = str(name or "").strip()
    if not text:
        return "?"
    return text[0].upper()


def _is_jpeg_b64(value: str) -> bool:
    if not value or len(value) > 200_000:
        return False
    return all(ch.isalnum() or ch in "+/=" for ch in value)


def resolve_event_subject(
    rfid,
    seen: dict | None,
    cat_label_names,
    name_to_rfid: dict,
    min_threshold: float,
    mode: str = "camera",
) -> tuple[str, str | None]:
    """Choose who a last-events row names when the chip column may be empty.

    A chip on the event wins in both modes. ``chip`` then keeps the previous
    labels: a registered cat class is "unknown", a person is a person, and a
    generic ``cat`` class is ignored. ``camera`` maps that registered class to
    the cat's RFID when it is at least as strong as a person and a generic cat.

    Returns ``("chip"|"camera", rfid)`` or ``("unknown"|"person"|"none", None)``.
    """
    if rfid:
        return "chip", str(rfid)
    seen = seen or {}
    labels = {str(name).lower() for name in cat_label_names}
    cat_hits = [
        (str(name), float(prob or 0.0))
        for name, prob in seen.items()
        if str(name).lower() in labels
    ]
    best_name, cat_prob = max(cat_hits, key=lambda item: item[1]) if cat_hits else ("", 0.0)
    person_prob = float(seen.get("person", 0.0) or 0.0)
    threshold = float(min_threshold or 0.0)
    if normalize_event_subject_mode(mode) == "chip":
        if cat_prob >= threshold and cat_prob > 0.0 and cat_prob >= person_prob:
            return "unknown", None
        if person_prob >= threshold and person_prob > 0.0:
            return "person", None
        return "none", None
    generic_cat = float(seen.get("cat", 0.0) or 0.0)
    if (
        cat_prob >= threshold
        and cat_prob > 0.0
        and cat_prob >= person_prob
        and cat_prob >= generic_cat
    ):
        matched = name_to_rfid.get(str(best_name).lower())
        if matched:
            return "camera", matched
        return "unknown", None
    if generic_cat >= threshold and generic_cat > 0.0 and generic_cat >= person_prob:
        return "unknown", None
    if person_prob >= threshold and person_prob > 0.0:
        return "person", None
    return "none", None


def _cat_avatar_html(name: str, thumb_b64: str | None) -> str:
    """Round photo, or the first letter of the name when there is no photo."""
    safe_title = html_module.escape(name or "", quote=True)
    if thumb_b64 and _is_jpeg_b64(thumb_b64):
        return (
            f'<img class="kh-cat-avatar" alt="" title="{safe_title}" '
            f'src="data:image/jpeg;base64,{thumb_b64}">'
        )
    letter = html_module.escape(_cat_initial(name), quote=True)
    return (
        f'<span class="kh-cat-avatar kh-cat-avatar--letter" title="{safe_title}" '
        f'aria-hidden="true">{letter}</span>'
    )


def _configured_cats() -> list[dict]:
    """Configured cats as ``{id, name, rfid}``, RFID or lowercased name."""
    try:
        df = CatsRepo.db_get_cats(
            CONFIG["KITTYHACK_DATABASE_PATH"], ReturnDataCatDB.all_except_photos
        )
    except Exception as e:
        logging.error(f"[SERVER] Failed to read cats for the location strip: {e}")
        return []
    if df is None or df.empty:
        return []
    cats = []
    for __, row in df.iterrows():
        name = _clean_cell(row.get("name"))
        rfid = _clean_cell(row.get("rfid"))
        key = rfid or name.lower()
        if not key:
            continue
        try:
            cat_id = int(row["id"])
        except (TypeError, ValueError):
            continue
        try:
            if not bool(int(row.get("show_location", 1))):
                continue
        except (TypeError, ValueError):
            pass
        cats.append({"id": cat_id, "name": name or key, "rfid": key})
    cats.sort(key=lambda cat: cat["name"].casefold())
    return cats


def _format_elapsed(created_at) -> tuple[str, int | None]:
    """Visible time-since label and the passage time as unix milliseconds."""
    dt = parse_utc_datetime(created_at)
    if dt is None:
        return "", None
    seconds = (datetime.now(ZoneInfo("UTC")) - dt.astimezone(ZoneInfo("UTC"))).total_seconds()
    if seconds < 60:
        text = _("Just now")
    else:
        text = format_duration(max(seconds, 0), d=_("d"), h=_("h"), m=_("m"))
    return text, int(dt.timestamp() * 1000)


def _location_state_label(direction: str) -> str:
    """Short place name for a cat: indoors or outdoors."""
    return _("Indoors") if direction == "in" else _("Outdoors")


def _location_cycle_icon() -> str:
    """Hover hint that a click switches the cat's place."""
    return (
        '<span class="kh-cat-loc-cycle" aria-hidden="true">'
        + str(icon_svg("rotate", margin_left="0", margin_right="0", width="1em", height="1em"))
        + "</span>"
    )


def _location_button(
    cat_id: int,
    name: str,
    direction: str,
    *,
    current: bool,
    time_html: str = "",
) -> str:
    """State button. ``direction`` is the direction this click will store.

    A current state shows that state and stores the opposite. An unknown
    choice shows the direction it will store.
    """
    if current:
        label = _location_state_label("in" if direction == "out" else "out")
        tone = " kh-cat-loc-btn--inside" if direction == "out" else " kh-cat-loc-btn--outside"
    else:
        label = _location_state_label(direction)
        tone = ""
    aria_template = (
        _("Mark {name} as indoors") if direction == "in" else _("Mark {name} as outdoors")
    )
    aria = aria_template.format(name=name)
    return (
        f'<button type="button" class="kh-cat-loc-btn{tone}" '
        f'data-cat-id="{int(cat_id)}" data-direction="{direction}" '
        f'aria-label="{html_module.escape(aria, quote=True)}">'
        f'<span class="kh-cat-loc-copy">'
        f'<span class="kh-cat-loc-label">{html_module.escape(label)}</span>'
        f"{time_html}</span>"
        f"{_location_cycle_icon()}</button>"
    )


def _cat_locations_html() -> str:
    cats = _configured_cats()
    if not cats:
        return ""
    database = CONFIG["KITTYHACK_DATABASE_PATH"]
    chips = []
    for cat in cats:
        try:
            last = VisitStatsRepo.get_last_passed(database, cat["rfid"])
        except Exception as e:
            logging.error(f"[SERVER] Failed to read location for {cat['rfid']}: {e}")
            last = None
        try:
            thumb = CatsRepo.get_cat_thumbnail(database, cat["id"])
        except Exception:
            thumb = None
        direction = (last or {}).get("direction")
        avatar = _cat_avatar_html(cat["name"], thumb)
        if direction in ("in", "out"):
            target = "out" if direction == "in" else "in"
            elapsed, since_ms = _format_elapsed((last or {}).get("created_at"))
            time_html = ""
            if elapsed and since_ms is not None:
                time_html = (
                    f'<span class="kh-cat-loc-time" data-since="{since_ms}">'
                    f"{html_module.escape(elapsed)}</span>"
                )
            state = _location_button(
                cat["id"], cat["name"], target, current=True, time_html=time_html
            )
        else:
            state = (
                '<div class="kh-cat-loc-actions">'
                + _location_button(cat["id"], cat["name"], "in", current=False)
                + _location_button(cat["id"], cat["name"], "out", current=False)
                + "</div>"
            )
        chips.append(f'<div class="kh-cat-loc">{avatar}{state}</div>')
    strip_i18n = (
        f'data-inside="{html_module.escape(_("Indoors"), quote=True)}" '
        f'data-outside="{html_module.escape(_("Outdoors"), quote=True)}" '
        f'data-just-now="{html_module.escape(_("Just now"), quote=True)}" '
        f'data-unit-d="{html_module.escape(_("d"), quote=True)}" '
        f'data-unit-h="{html_module.escape(_("h"), quote=True)}" '
        f'data-unit-m="{html_module.escape(_("m"), quote=True)}" '
        f'data-aria-in="{html_module.escape(_("Mark {name} as indoors"), quote=True)}" '
        f'data-aria-out="{html_module.escape(_("Mark {name} as outdoors"), quote=True)}"'
    )
    return (
        f'<div class="kh-cat-loc-strip" {strip_i18n}>'
        f'<template class="kh-cat-loc-cycle-tpl">{_location_cycle_icon()}</template>'
        + "".join(chips)
        + "</div>"
    )


def _parse_cat_location_input(payload) -> tuple[int | None, str | None]:
    if not isinstance(payload, dict):
        return None, None
    raw_id = payload.get("cat_id")
    raw_dir = payload.get("direction")
    if isinstance(raw_id, list):
        raw_id = raw_id[0] if raw_id else None
    if isinstance(raw_dir, list):
        raw_dir = raw_dir[0] if raw_dir else None
    try:
        cat_id = int(raw_id)
    except (TypeError, ValueError):
        return None, None
    direction = str(raw_dir or "").strip()
    if direction not in ("in", "out"):
        return None, None
    return cat_id, direction


_EVENT_TABLE_COLUMNS = 5
_MAX_BULK_DELETE = 2000


def _event_select_bar_html(panel_prefix: str) -> str:
    """Selection toolbar rendered above an event table. Not a Shiny input."""
    scope = html_module.escape(panel_prefix, quote=True)
    select_all = html_module.escape(_("Select all"), quote=True)
    count_one = html_module.escape(_("1 selected"), quote=True)
    count_many = html_module.escape(_("{} selected"), quote=True)
    clear_label = html_module.escape(_("Clear"), quote=True)
    delete_label = html_module.escape(_("Delete"), quote=True)
    return (
        f'<div class="kh-event-list" data-kh-event-scope="{scope}">'
        '<div class="kh-event-select-bar" '
        f'data-count-one="{count_one}" data-count-many="{count_many}" '
        f'data-label-all="{select_all}">'
        '<label class="kh-event-select-all">'
        f'<input type="checkbox" class="kh-event-select-all-input" aria-label="{select_all}">'
        f'<span class="kh-event-select-count">{select_all}</span>'
        "</label>"
        '<button type="button" class="btn btn-sm btn-outline-secondary kh-event-select-clear" hidden>'
        f"{clear_label}</button>"
        '<button type="button" class="btn btn-sm btn-danger kh-event-delete-selected" hidden disabled>'
        f"{delete_label}</button>"
        "</div>"
    )


def _sanitize_block_ids(raw, limit: int = _MAX_BULK_DELETE) -> tuple[list[int], bool]:
    """Return ``(ids, too_many)``. Non-integers and non-positive ids are dropped."""
    if isinstance(raw, dict):
        raw = list(raw.values())
    elif isinstance(raw, (str, int)):
        raw = [raw]
    elif not isinstance(raw, (list, tuple)):
        return [], False
    seen: set[int] = set()
    out: list[int] = []
    for item in raw:
        try:
            bid = int(item)
        except (TypeError, ValueError):
            continue
        if bid <= 0 or bid in seen:
            continue
        seen.add(bid)
        out.append(bid)
        if len(out) > limit:
            return [], True
    return out, False


def _cat_subject_html(name: str, thumb_b64: str | None) -> str:
    """Avatar plus name span (name is CSS-hidden on small displays)."""
    return (
        f"{_cat_avatar_html(name, thumb_b64)} "
        f'<span class="kh-event-cat-name">{html_module.escape(name)}</span>'
    )


def _primary_event_type(type_list) -> str:
    """First non-flag type of a comma-separated event_type, else the first."""
    return next(
        (t for t in type_list if t not in EventType.VERDICT_FLAG_TYPES),
        type_list[0] if type_list else "",
    )


def _system_event_label_html(event_type_value, event_text="") -> str:
    """Description label for a system event row (instead of cat avatar/name).

    Full text goes into the title for hover; CSS ellipsizes the visible text.
    """
    type_list = [
        et.strip() for et in str(event_type_value or "").split(",") if et.strip()
    ]
    primary_type = _primary_event_type(type_list)
    text = EventType.to_pretty_string(primary_type)
    detail = str(event_text or "").strip()
    if detail and detail not in text:
        text = f"{text} ({detail})"
    escaped = html_module.escape(text, quote=True)
    return (
        f'<span class="kh-event-system-label" title="{escaped}">'
        f"{html_module.escape(text)}</span>"
    )


def _event_icon_html(event_type_value) -> str:
    """One fixed-width composite icon for a (comma-separated) event type.

    The primary type provides the main glyph; prey/verdict flags become up
    to two corner badges, so every row has the same icon column width.
    """
    type_list = [
        et.strip() for et in str(event_type_value or "").split(",") if et.strip()
    ]
    primary_type = _primary_event_type(type_list)
    badges = (
        []
        if primary_type in EventType.VERDICT_FLAG_TYPES
        else EventType.to_badges(type_list)
    )
    badge_html = "".join(
        f'<span class="kh-event-icon-badge kh-event-icon-badge--{slot} '
        f'{modifier}" aria-hidden="true">{badge_icon}</span>'
        for slot, modifier, badge_icon in badges
    )
    tooltip_text = " + ".join(
        EventType.to_pretty_string(t) for t in type_list
    ) or EventType.to_pretty_string("")
    tooltip_attr = html_module.escape(tooltip_text, quote=True)
    return (
        f'<span class="kh-event-icon" title="{tooltip_attr}" '
        f'role="img" aria-label="{tooltip_attr}">'
        f'<span class="kh-event-icon-main" aria-hidden="true">'
        f"{EventType.to_main_icon(primary_type)}</span>"
        f"{badge_html}</span>"
    )


def register_live_view(input, output, session, ctx: SessionContext):
    """Register Live View tab UI, door actions, and last-events handlers."""

    @output
    @render.ui
    def ui_live_view():
        live_view = ui.card(
            ui.output_ui("live_view_aspect_style"),
            ui.output_ui("live_view_warning_panel"),
            ui.div(
                ui.output_ui("live_view_image"),
                ui.output_ui("live_view_overlay_clock"),
                id="live_view_stage",
                class_="live-view-stage",
            ),
            ui.output_ui("live_view_overlay_status"),
            full_screen=False,
            class_="image-container live-view-card",
        )
        return ui.div(
            live_view,
        )

    @render.ui
    def live_view_warning_panel():
        # Dedicated, stable warning slot outside image processing/render path.
        html = ctx.live_view_warning_html.get() or ""
        if not html:
            return ui.HTML("")
        return ui.div(
            ui.HTML(html),
            ui.div(
                ui.input_action_button(
                    "btn_dismiss_live_view_warning",
                    _("Dismiss"),
                    class_="btn btn-sm btn-outline-secondary",
                ),
                class_="live-view-warning-dismiss",
            ),
            class_="live-view-warning-panel",
        )

    @output
    @render.ui
    def ui_live_view_footer():
        # Quick access controls for ALLOWED_TO_ENTER and ALLOWED_TO_EXIT
        return ui.div(
            ui.card(
                ui.row(
                    ui.column(
                        6,
                        ui.input_select(
                            id="quick_allowed_to_enter",
                            label=_("Entry through the flap"),
                            choices={
                                AllowedToEnter.ALL.value: _(
                                    "All cats (unlock when motion is detected)"
                                ),
                                AllowedToEnter.ALL_RFIDS.value: _(
                                    "All cats with a microchip"
                                ),
                                AllowedToEnter.KNOWN.value: _("Only registered cats"),
                                AllowedToEnter.NONE.value: _("No cats"),
                                AllowedToEnter.CONFIGURE_PER_CAT.value: _(
                                    "Set rules for each cat"
                                ),
                            },
                            selected=str(CONFIG["ALLOWED_TO_ENTER"].value),
                            width="100%",
                        ),
                    ),
                    ui.column(
                        6,
                        ui.input_select(
                            id="quick_allowed_to_exit",
                            label=_("Exit through the flap"),
                            choices={
                                "allow": _("Allow exit"),
                                "deny": _("Block exit"),
                                "configure_per_cat": _(
                                    "Set rules for each cat"
                                ),
                            },
                            selected=str(CONFIG["ALLOWED_TO_EXIT"].value),
                            width="100%",
                        ),
                    ),
                ),
                ui.div(
                    ui.tooltip(
                        icon_svg(
                            "circle-info", margin_left="-0.1em", margin_right="auto"
                        ),
                        _(
                            "You can set rules for each cat in the Cats section."
                        ),
                        id="tooltip_configure_per_cat_quick",
                        options={"trigger": "hover click"},
                    ),
                    style_="position: absolute; top: 6px; right: 10px;",
                ),
                class_="image-container",
                style_="margin-top: 0px; margin-bottom: 20px; padding-top: 8px; padding-bottom: 0px; position: relative;",
            ),
            ui.card(
                ui.input_action_button(
                    id="bManualOverride",
                    label=_("Unlock inside"),
                    icon=icon_svg("unlock"),
                    disabled=True,
                ),
                class_="image-container",
                style_="margin-top: 0px;",
            ),
            ui.card(
                ui.input_action_button(
                    id="bResetPreyCooldown",
                    label=_("Resume prey detection"),
                    icon=icon_svg("clock-rotate-left"),
                    disabled=True,
                ),
                class_="image-container",
                style_="margin-top: 10px;",
            ),
        )

    pending_lock_enter = reactive.Value(None)
    pending_lock_exit = reactive.Value(None)

    def _apply_allowed_to_enter(value: str):
        _old = CONFIG["ALLOWED_TO_ENTER"]
        CONFIG["ALLOWED_TO_ENTER"] = AllowedToEnter(value)
        update_single_config_parameter("ALLOWED_TO_ENTER")
        update_mqtt_config("ALLOWED_TO_ENTER")
        if EventsRepo.record_allowed_mode_change(
            CONFIG["KITTYHACK_DATABASE_PATH"], "entry", _old, CONFIG["ALLOWED_TO_ENTER"]
        ):
            bump_reload_trigger_photos(seen_ts=last_imgblock_ts.get_timestamp())
        reload_trigger_config.set(reload_trigger_config.get() + 1)

    def _apply_allowed_to_exit(value: str):
        from src.baseconfig import AllowedToExit as ATE

        _old = CONFIG["ALLOWED_TO_EXIT"]
        CONFIG["ALLOWED_TO_EXIT"] = ATE(value)
        update_single_config_parameter("ALLOWED_TO_EXIT")
        update_mqtt_config("ALLOWED_TO_EXIT")
        if EventsRepo.record_allowed_mode_change(
            CONFIG["KITTYHACK_DATABASE_PATH"], "exit", _old, CONFIG["ALLOWED_TO_EXIT"]
        ):
            bump_reload_trigger_photos(seen_ts=last_imgblock_ts.get_timestamp())
        reload_trigger_config.set(reload_trigger_config.get() + 1)

    @reactive.Effect
    @reactive.event(input.quick_allowed_to_enter)
    def quick_update_allowed_to_enter():
        new = str(input.quick_allowed_to_enter() or "")
        old = str(CONFIG["ALLOWED_TO_ENTER"].value)
        if new == old:
            return
        if new == AllowedToEnter.NONE.value:
            pending_lock_enter.set(new)
            ui.update_select("quick_allowed_to_enter", selected=old)
            ui.modal_show(
                ui.modal(
                    _("Block all cats from entering?"),
                    title=_("Change entry settings"),
                    easy_close=False,
                    footer=ui.div(
                        ui.input_action_button(
                            "btn_modal_confirm_lock_enter_ok", _("Block entry")
                        ),
                        ui.input_action_button("btn_modal_cancel", _("Cancel")),
                    ),
                )
            )
            return
        _apply_allowed_to_enter(new)

    @reactive.Effect
    @reactive.event(input.quick_allowed_to_exit)
    def quick_update_allowed_to_exit():
        from src.baseconfig import AllowedToExit as ATE

        new = str(input.quick_allowed_to_exit() or "")
        old = str(CONFIG["ALLOWED_TO_EXIT"].value)
        if new == old:
            return
        if new == ATE.DENY.value:
            pending_lock_exit.set(new)
            ui.update_select("quick_allowed_to_exit", selected=old)
            ui.modal_show(
                ui.modal(
                    _("Block all cats from exiting?"),
                    title=_("Change exit settings"),
                    easy_close=False,
                    footer=ui.div(
                        ui.input_action_button(
                            "btn_modal_confirm_lock_exit_ok", _("Block exit")
                        ),
                        ui.input_action_button("btn_modal_cancel", _("Cancel")),
                    ),
                )
            )
            return
        _apply_allowed_to_exit(new)

    @reactive.Effect
    @reactive.event(input.btn_modal_confirm_lock_enter_ok)
    def on_confirm_lock_enter():
        value = pending_lock_enter.get()
        pending_lock_enter.set(None)
        ui.modal_remove()
        if not value:
            return
        _apply_allowed_to_enter(value)
        ui.update_select("quick_allowed_to_enter", selected=value)

    @reactive.Effect
    @reactive.event(input.btn_modal_confirm_lock_exit_ok)
    def on_confirm_lock_exit():
        value = pending_lock_exit.get()
        pending_lock_exit.set(None)
        ui.modal_remove()
        if not value:
            return
        _apply_allowed_to_exit(value)
        ui.update_select("quick_allowed_to_exit", selected=value)

    @reactive.Effect
    @reactive.event(input.btn_modal_cancel)
    def on_cancel_lock_mode():
        pending_lock_enter.set(None)
        pending_lock_exit.set(None)

    @reactive.Effect
    @reactive.event(input.bManualOverride)
    def on_action_let_kitty_in():
        magnets = getattr(Magnets, "instance", None)
        if magnets is None:
            logging.info(
                "[SERVER] Manual override ignored: magnets not initialized yet."
            )
            return

        inside_state = magnets.get_inside_state()
        if inside_state == False:
            logging.info(
                f"[SERVER] Manual override from Live View - letting Kitty in now"
            )
            manual_door_override["unlock_inside"] = True
        else:
            logging.info(f"[SERVER] Manual override from Live View - close inside now")
            manual_door_override["lock_inside"] = True

    @reactive.Effect
    @reactive.event(input.bResetPreyCooldown)
    def on_action_reset_prey_cooldown():
        logging.info(f"[SERVER] Resetting prey cooldown now")
        backend_main.prey_detection_tm = 0.0
        backend_main.prey_detection_mono = 0.0
        _entries = []
        timeline_append(_entries, TimelineAction.PREY_COOLDOWN_RESET)
        _result = EventsRepo.write_standalone_event(
            CONFIG["KITTYHACK_DATABASE_PATH"],
            EventType.PREY_COOLDOWN_RESET,
            timeline_entries=_entries,
        )
        if _result.success:
            bump_reload_trigger_photos(seen_ts=last_imgblock_ts.get_timestamp())
        else:
            logging.error(f"[SERVER] Failed to record prey cooldown reset: {_result.message}")

        # Add a delayed-load flag for the Last Events table

    last_events_ready = reactive.Value(False)
    cat_location_refresh = reactive.Value(0)

    def refresh_cat_locations() -> None:
        with reactive.isolate():
            revision = cat_location_refresh.get()
        cat_location_refresh.set(revision + 1)

    @reactive.Effect
    def init_last_events_delay():
        # Schedule one re-run ~1s later; set the flag only on that re-run
        if not hasattr(init_last_events_delay, "scheduled"):
            init_last_events_delay.scheduled = False

        if not last_events_ready.get():
            if not init_last_events_delay.scheduled:
                reactive.invalidate_later(0.5)
                init_last_events_delay.scheduled = True
                return
                # Second run (after 1s): mark ready
            last_events_ready.set(True)
            # The location output can be sent before a restored mobile page has
            # rebound its nested Shiny output. Send it again once the surrounding
            # recent-events UI is ready.
            refresh_cat_locations()

    @output
    @render.ui
    def ui_cat_locations():
        reload_trigger_photos.get()
        cat_location_refresh.get()
        return ui.HTML(_cat_locations_html())

    @reactive.Effect
    @reactive.event(input.cat_location_resync, ignore_none=True)
    def on_cat_location_resync():
        refresh_cat_locations()

    @reactive.Effect
    @reactive.event(input.cat_location_set, ignore_none=True)
    def on_cat_location_set():
        cat_id, direction = _parse_cat_location_input(input.cat_location_set())
        if cat_id is None or direction is None:
            return
        match = next((cat for cat in _configured_cats() if cat["id"] == cat_id), None)
        if match is None:
            return
        created_at = DateTimeUtil.get_utc_date_string(
            datetime.now(ZoneInfo("UTC")).timestamp()
        )
        result = apply_manual_location(
            CONFIG["KITTYHACK_DATABASE_PATH"],
            cat_rfid=match["rfid"],
            cat_name=match["name"],
            direction=direction,
            created_at=created_at,
        )
        if not result.success:
            logging.error(
                "[SERVER] Manual location failed for cat %s: %s",
                cat_id,
                result.message,
            )
            ui.notification_show(
                _("The location could not be saved. Try again."),
                duration=5,
                type="error",
            )
            return
        if result.message != "unchanged":
            reload_trigger_photos.set(reload_trigger_photos.get() + 1)

    @output
    @render.ui
    def ui_last_events():
        return ui.layout_column_wrap(
            ui.div(
                ui.output_ui("ui_cat_locations"),
                ui.card(
                    ui.card_header(
                        ui.div(
                            ui.h5(_("Recent events"), class_="kh-events-card-title"),
                            ui.output_ui("ui_event_subject_mode_live"),
                            class_="kh-events-card-header",
                        )
                    ),
                    ui.output_ui("ui_last_events_table"),
                    full_screen=False,
                    class_="generic-container kh-event-list-card",
                    style_="margin-bottom: 40px;",
                    min_height="150px",
                ),
                width="400px",
            )
        )

    _subject_mode_click = {"previous": None}

    @output
    @render.ui
    def ui_event_subject_mode_live():
        event_subject_mode_revision.get()
        return event_subject_mode_button("event_subject_mode_live")

    @output
    @render.ui
    def ui_event_subject_mode_photos():
        event_subject_mode_revision.get()
        return event_subject_mode_button("event_subject_mode_photos")

    @reactive.Effect
    @reactive.event(input.event_subject_mode_clicked)
    def _toggle_event_subject_mode():
        previous = _subject_mode_click["previous"]
        toggled, _subject_mode_click["previous"] = subject_mode_click_advanced(
            previous, input.event_subject_mode_clicked()
        )
        if toggled:
            toggle_event_subject_mode()

    @render.text
    @reactive.event(
        reload_trigger_photos,
        last_events_ready,
        event_subject_mode_revision,
        ignore_none=True,
    )
    def ui_last_events_table():
        # Show a loading spinner until the delayed flag is set
        if not last_events_ready.get():
            return ui.HTML(
                '<div class="spinner-container"><div class="spinner"></div></div>'
            )
        return get_events_table_html(block_count=25, panel_prefix="last")

    @output
    @render.ui
    def ui_events_by_date():
        return ui.card(
            ui.output_ui("ui_events_by_date_table"),
            full_screen=False,
            class_="generic-container kh-photos-grouped-card",
            min_height="150px",
        )

    @render.text
    @reactive.event(
        input.date_selector,
        input.button_cat_only,
        input.button_mouse_only,
        reload_trigger_photos,
        event_subject_mode_revision,
        ignore_none=True,
    )
    def ui_events_by_date_table():
        date_start = DateTimeUtil.format_date_minmax(input.date_selector(), True)
        date_end = DateTimeUtil.format_date_minmax(input.date_selector(), False)
        timezone = ZoneInfo(CONFIG["TIMEZONE"])
        # Convert date_start and date_end to timezone-aware datetime strings in the UTC timezone
        date_start = (
            datetime.strptime(date_start, "%Y-%m-%d %H:%M:%S")
            .replace(tzinfo=timezone)
            .astimezone(ZoneInfo("UTC"))
            .strftime("%Y-%m-%d %H:%M:%S%z")
        )
        date_end = (
            datetime.strptime(date_end, "%Y-%m-%d %H:%M:%S")
            .replace(tzinfo=timezone)
            .astimezone(ZoneInfo("UTC"))
            .strftime("%Y-%m-%d %H:%M:%S%z")
        )

        # Use the refactored function that returns HTML
        return get_events_table_html(
            0,
            date_start,
            date_end,
            input.button_cat_only(),
            input.button_mouse_only(),
            CONFIG["MOUSE_THRESHOLD"],
            panel_prefix="photos",
        )

    _pending_delete_ids: list[int] = []
    _delete_busy = [False]

    def _finish_bulk_delete_ui(ok: bool, block_ids: list[int] | None = None):
        # send_custom_message is async. Calling it without scheduling the
        # coroutine drops the message, and the browser keeps Delete disabled.
        payload = {
            "ok": bool(ok),
            "block_ids": [int(block_id) for block_id in (block_ids or [])],
        }

        async def _notify():
            try:
                await session.send_custom_message(
                    "events-bulk-delete-finished", payload
                )
            except Exception as exc:
                logging.debug(
                    "Could not notify the browser about event delete: %s", exc
                )

        try:
            asyncio.get_running_loop().create_task(_notify())
        except RuntimeError:
            logging.debug("No running loop; cannot notify the browser about event delete")

    # No ignore_init: this input does not exist until the browser sends it, so
    # the first value is the click. ignore_init would swallow that click.
    # ignore_none (the default) still skips a missing value.
    @reactive.effect
    @reactive.event(input.events_bulk_delete)
    def _request_bulk_delete():
        if _delete_busy[0]:
            return
        payload = input.events_bulk_delete()
        if not isinstance(payload, dict):
            _finish_bulk_delete_ui(False)
            return
        ids, too_many = _sanitize_block_ids(payload.get("block_ids"))
        if too_many:
            _pending_delete_ids.clear()
            ui.notification_show(
                _("Too many events selected. Select fewer and try again."),
                duration=5,
                type="warning",
            )
            _finish_bulk_delete_ui(False)
            return
        if not ids:
            _finish_bulk_delete_ui(False)
            return
        _pending_delete_ids.clear()
        _pending_delete_ids.extend(ids)
        count = len(ids)
        if count == 1:
            body = _("Delete this event and all its pictures?")
            title = _("Delete event")
        else:
            body = _("Delete these {} events and all their pictures?").format(count)
            title = _("Delete events")
        ui.modal_remove()
        ui.modal_show(
            ui.modal(
                body,
                title=title,
                easy_close=False,
                footer=ui.div(
                    ui.input_action_button(
                        "btn_modal_delete_selected_events_ok",
                        _("Delete"),
                        class_="btn-danger",
                    ),
                    ui.input_action_button("btn_modal_cancel", _("Cancel")),
                ),
            )
        )

    @reactive.effect
    @reactive.event(input.btn_modal_cancel)
    def _cancel_bulk_delete():
        if _delete_busy[0] or not _pending_delete_ids:
            return
        _pending_delete_ids.clear()
        ui.modal_remove()
        _finish_bulk_delete_ui(False)

    @reactive.effect
    @reactive.event(input.btn_modal_delete_selected_events_ok)
    async def _confirm_bulk_delete():
        if _delete_busy[0]:
            return
        ids = list(_pending_delete_ids)
        if not ids:
            ui.modal_remove()
            _finish_bulk_delete_ui(False)
            return
        _delete_busy[0] = True
        _pending_delete_ids.clear()
        try:
            result = await asyncio.to_thread(
                EventsRepo.delete_photos_by_block_ids,
                CONFIG["KITTYHACK_DATABASE_PATH"],
                ids,
            )
        except Exception as exc:
            logging.error("Bulk event delete failed: %s", exc)
            result = Result(False, str(exc))
        finally:
            _delete_busy[0] = False
        ui.modal_remove()
        if result.success:
            try:
                deleted = int(result.message)
            except (TypeError, ValueError):
                deleted = len(ids)
            if deleted == 1:
                message = _("Event deleted.")
            elif deleted > 1:
                message = _("{} events deleted.").format(deleted)
            else:
                message = None
            if message:
                ui.notification_show(message, duration=3, type="message")
            reload_trigger_photos.set(reload_trigger_photos.get() + 1)
            _finish_bulk_delete_ui(True, ids)
            return
        ui.notification_show(
            _("Events could not be deleted. Try again."),
            duration=5,
            type="error",
        )
        _finish_bulk_delete_ui(False)

    def get_events_table_html(
        block_count=0,
        date_start="2020-01-01 00:00:00",
        date_end="2100-12-31 23:59:59",
        cats_only=False,
        mouse_only=False,
        mouse_probability=0.0,
        panel_prefix="last",
    ):
        try:
            logging.info(
                f"Reading events from the database for block_count={block_count}, date_start={date_start}, date_end={date_end}, cats_only={cats_only}, mouse_only={mouse_only}, mouse_probability={mouse_probability}"
            )
            df_events = EventsRepo.db_get_motion_blocks(
                CONFIG["KITTYHACK_DATABASE_PATH"],
                block_count,
                date_start,
                date_end,
                cats_only,
                mouse_only,
                mouse_probability,
            )

            if df_events.empty:
                return ui.HTML(
                    '<table class="dataframe shiny-table table w-auto">'
                    "<tbody><tr><td>" + _("No events yet.") + "</td></tr></tbody>"
                    "</table>"
                )

                # Convert UTC timestamps to local timezone
            df_events["created_at"] = pd.to_datetime(
                df_events["created_at"]
            ).dt.tz_convert(CONFIG["TIMEZONE"])
            df_events = df_events.sort_values(by="created_at", ascending=False)
            df_events["date"] = df_events["created_at"].dt.date
            df_events["time"] = df_events["created_at"].dt.strftime("%H:%M:%S")

            # Replace dates with "Today" and "Yesterday"
            today = datetime.now(ZoneInfo(CONFIG["TIMEZONE"])).date()
            yesterday = today - timedelta(days=1)
            date_format = (
                CONFIG["DATE_FORMAT"]
                .lower()
                .replace("yyyy", "%Y")
                .replace("mm", "%m")
                .replace("dd", "%d")
            )
            df_events["date_display"] = df_events["date"].apply(
                lambda date: (
                    _("Today")
                    if date == today
                    else (
                        _("Yesterday")
                        if date == yesterday
                        else date.strftime(date_format)
                    )
                )
            )

            # Show the cat name instead of the RFID, and prepare thumbnails
            cat_name_dict = CatsRepo.get_cat_name_rfid_dict(
                CONFIG["KITTYHACK_DATABASE_PATH"]
            )
            # Build a dict: rfid -> (cat_id, name)
            df_cats = CatsRepo.db_get_cats(
                CONFIG["KITTYHACK_DATABASE_PATH"], ReturnDataCatDB.all
            )
            rfid_to_catid = {
                row["rfid"]: row["id"] for __, row in df_cats.iterrows() if row["rfid"]
            }
            cat_thumbnails = {}
            for rfid, cat_id in rfid_to_catid.items():
                thumb = CatsRepo.get_cat_thumbnail(
                    CONFIG["KITTYHACK_DATABASE_PATH"], cat_id
                )
                if thumb:
                    cat_thumbnails[rfid] = thumb

            def cat_name_with_icon(rfid):
                name = cat_name_dict.get(
                    rfid,
                    _("Unknown microchip") + f": {rfid}"
                    if rfid
                    else _("No microchip found"),
                )
                thumb = cat_thumbnails.get(rfid)
                return _cat_subject_html(name, thumb)

            block_ids = [int(b) for b in df_events["block_id"].tolist()]
            cat_label_names = [str(n).lower() for n in cat_name_dict.values()]
            name_to_rfid = {
                str(name).lower(): rfid_tag
                for rfid_tag, name in cat_name_dict.items()
                if name
            }
            subject_mode = normalize_event_subject_mode(
                CONFIG.get("EVENT_SUBJECT_MODE")
            )
            # Chip mode does not ask for the generic "cat" class. A registered
            # cat that happens to be named "cat" is already in cat_label_names.
            object_names = cat_label_names + ["person"]
            if subject_mode == "camera":
                object_names.append("cat")
            block_object_max = EventsRepo.db_get_block_object_max(
                CONFIG["KITTYHACK_DATABASE_PATH"],
                block_ids,
                object_names,
            )
            min_threshold = float(CONFIG.get("MIN_THRESHOLD", 0.0) or 0.0)
            camera_name_title = html_module.escape(
                _(
                    "Recognized by the camera. No microchip was stored for this event."
                ),
                quote=True,
            )

            def event_subject(row):
                # A stored chip names that cat. In camera mode, a class that
                # matches a registered cat keeps that name when no chip was stored.
                kind, subject_rfid = resolve_event_subject(
                    row["rfid"],
                    block_object_max.get(int(row["block_id"]), {}),
                    cat_label_names,
                    name_to_rfid,
                    min_threshold,
                    subject_mode,
                )
                if kind == "camera" and subject_rfid:
                    return (
                        f'<span class="kh-event-subject-camera" title="{camera_name_title}">'
                        f"{cat_name_with_icon(subject_rfid)}</span>"
                    )
                if kind == "chip" and subject_rfid:
                    return cat_name_with_icon(subject_rfid)
                if kind == "unknown":
                    label = _("Unknown cat")
                elif kind == "person":
                    label = _("Person")
                else:
                    return cat_name_with_icon(row["rfid"])
                return _cat_subject_html(label, None)

            df_events["cat_name"] = df_events.apply(event_subject, axis=1)

            timelines_by_block = EventsRepo.db_get_motion_timelines(
                CONFIG["KITTYHACK_DATABASE_PATH"], block_ids
            )
            event_row_title = html_module.escape(_("Show event details"))

            # Process event types into HTML with icons: exactly one fixed-width
            # icon slot per row, verdict/prey info as small corner badges.
            event_icons = {
                idx: _event_icon_html(row["event_type"])
                for idx, row in df_events.iterrows()
            }

                # Start building the HTML table
            html = _event_select_bar_html(panel_prefix)
            html += '<table class="dataframe shiny-table table w-100 kh-event-table">'
            html += (
                "<colgroup>"
                '<col class="kh-col-select"><col class="kh-col-time">'
                '<col class="kh-col-icon"><col class="kh-col-cat">'
                '<col class="kh-col-action">'
                "</colgroup>"
            )
            html += "<tbody>"

            # Iterate through the events and add date rows when the date changes
            last_date = None
            for idx, row in df_events.iterrows():
                if row["date_display"] != last_date:
                    html += (
                        f'<tr class="date-separator-row"><td colspan="{_EVENT_TABLE_COLUMNS}" '
                        f'class="event-date-separator">{row["date_display"]}</td></tr>'
                    )
                    last_date = row["date_display"]

                icons_html = event_icons[idx]
                block_id = int(row["block_id"])
                panel_id = f"event-timeline-{panel_prefix}-{block_id}"
                timeline_entries = timelines_by_block.get(block_id)
                if not timeline_entries:
                    timeline_entries = timeline_fallback_from_event_type(
                        row["event_type"], CONFIG["TIMEZONE"], row["created_at"]
                    )
                else:
                    timeline_entries = timeline_extract_latest_event(timeline_entries)
                timeline_html = timeline_entries_to_html(
                    timeline_entries, CONFIG["TIMEZONE"]
                )
                select_label = html_module.escape(
                    _("Select event at {}").format(row["time"]),
                    quote=True,
                )
                _type_list = [
                    et.strip()
                    for et in str(row["event_type"]).split(",")
                    if et.strip()
                ]
                is_system_row = EventType.is_system_event_type(
                    _primary_event_type(_type_list)
                )
                html += (
                    f'<tr class="event-data-row kh-event-row-toggle'
                    f'{" event-system-row" if is_system_row else ""}" '
                    f'data-kh-panel-id="{panel_id}" '
                    f'tabindex="0" aria-expanded="false" aria-controls="{panel_id}" '
                    f'title="{event_row_title}">'
                )
                html += (
                    f'<td class="event-select-cell">'
                    f'<label class="kh-event-select-label">'
                    f'<input type="checkbox" class="kh-event-select" data-block-id="{block_id}" '
                    f'aria-label="{select_label}">'
                    f"</label></td>"
                )
                html += f"<td>{row['time']}</td>"
                html += (
                    f'<td><div class="event-icons-cell">'
                    f'<div class="event-icons">{icons_html}</div>'
                    f"</div></td>"
                )
                if is_system_row:
                    # No cat/avatar and no (pictureless) details button: the
                    # event description itself takes the name's place.
                    html += (
                        f'<td class="event-system-cell">'
                        f'{_system_event_label_html(row["event_type"], row.get("event_text", ""))}'
                        f"</td>"
                    )
                    html += '<td class="event-action-cell"></td>'
                else:
                    html += f'<td class="event-cat-cell">{row["cat_name"]}</td>'
                    unique_id = hashlib.md5(os.urandom(16)).hexdigest()
                    btn_id = f"btn_show_event_{unique_id}"
                    html += f'<td class="event-action-cell"><div>{btn_show_event(btn_id)}</div></td>'
                    show_event_server(btn_id, row["block_id"])
                html += "</tr>"
                html += (
                    f'<tr class="event-timeline-row">'
                    f'<td colspan="{_EVENT_TABLE_COLUMNS}" class="event-timeline-row-cell">'
                    f'<div class="event-timeline-panel collapse" id="{panel_id}">{timeline_html}</div>'
                    f"</td></tr>"
                )

            html += "</tbody></table></div>"
            return ui.HTML(html)
        except Exception as e:
            logging.error(f"Failed to read events from the database: {e}")
            return ui.HTML(
                '<table class="dataframe shiny-table table w-auto">'
                '<tbody><tr><td class="error">'
                + _("Events could not be loaded. Try again.")
                + "</td></tr></tbody>"
                "</table>"
            )
