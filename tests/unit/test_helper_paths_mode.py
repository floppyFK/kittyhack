"""Helper / paths / mode / clock / versioning unit coverage."""

from src.clock import monotonic_time, sleep, wall_time
from src.helper import EventType, Versioning, is_valid_uuid4
from src.mode import is_remote_mode, remote_mode_marker_path
from src.paths import (
    install_base,
    kittyhack_root,
    labelstudio_root,
    models_yolo_root,
    pictures_original_dir,
    pictures_root,
    pictures_thumbnails_dir,
)
from src.system import ServiceOps
from src.backend import constants


def test_clock_helpers():
    assert monotonic_time() >= 0
    assert wall_time() > 0
    sleep(0.0)


def test_paths_and_mode(monkeypatch, tmp_path):
    root = kittyhack_root()
    assert root.endswith("fk_kth") or "fk_kth" in root or "src" not in root
    monkeypatch.setenv("KITTYHACK_INSTALL_BASE", str(tmp_path))
    install_base.cache_clear()
    assert install_base() == str(tmp_path.resolve())
    assert pictures_root().startswith(str(tmp_path.resolve()))
    assert "original_images" in pictures_original_dir()
    assert "thumbnails" in pictures_thumbnails_dir()
    assert "yolo" in models_yolo_root()
    assert "labelstudio" in labelstudio_root()
    install_base.cache_clear()

    monkeypatch.setenv("KITTYHACK_MODE", "remote")
    assert is_remote_mode() is True
    monkeypatch.setenv("KITTYHACK_MODE", "target")
    assert is_remote_mode() is False
    monkeypatch.delenv("KITTYHACK_MODE", raising=False)
    assert remote_mode_marker_path().endswith(".remote-mode")


def test_versioning_normalize_and_compare():
    assert Versioning.normalize_version("v2.5.4") == "2.5.4"
    assert Versioning.normalize_version("2.5.4-abc1234") == "2.5.4"
    assert Versioning.is_same_kittyhack_version("v1", "v1") is True
    assert Versioning.is_same_kittyhack_version("abc1234", "main@abc1234") is True
    assert Versioning.is_same_kittyhack_version("", "v1") is False
    assert Versioning.is_same_kittyhack_version("a", "b") is False


def test_beta_version_tag_helpers():
    assert Versioning.is_beta_version_tag("v2.6.3_beta_1") is True
    assert Versioning.is_beta_version_tag("V2.6.3_beta_1") is True
    assert Versioning.is_beta_version_tag("2.6.3_beta_12") is True
    assert Versioning.is_beta_version_tag("v2.6.3") is False
    assert Versioning.is_beta_version_tag("v2.6.3-beta.1") is False
    assert Versioning.is_beta_version_tag("") is False

    assert Versioning.is_stable_version_tag("v2.6.3") is True
    assert Versioning.is_stable_version_tag("2.6.3") is True
    assert Versioning.is_stable_version_tag("main") is False
    assert Versioning.is_stable_version_tag("v2.6.3_beta_1") is False
    assert Versioning.is_stable_version_tag("") is False

    assert Versioning.beta_version_sort_key("v2.6.3_beta_1") == (2, 6, 3, 1)
    assert Versioning.beta_version_sort_key("V2.6.3_beta_10") == (2, 6, 3, 10)

    tags = [
        "v2.6.2",
        "v2.6.3_beta_1",
        "v2.6.3_beta_2",
        "v2.6.4_beta_1",
        "v2.6.3",
        "V2.5.9_beta_9",
    ]
    assert Versioning.pick_latest_beta_tag(tags) == "v2.6.4_beta_1"
    assert Versioning.pick_latest_non_beta_tag(tags) == "v2.6.3"
    assert Versioning.pick_latest_beta_tag(["v2.6.3", "main"]) is None
    assert Versioning.pick_latest_non_beta_tag(["v2.6.3_beta_1"]) is None
    assert Versioning.pick_latest_non_beta_tag(["main", "develop"]) is None

    # Beta channel: beta ahead of release → keep beta
    assert Versioning.pick_latest_beta_channel_tag(tags) == "v2.6.4_beta_1"
    # No beta tags → fall back to latest release (not "unknown")
    assert Versioning.pick_latest_beta_channel_tag(["v2.6.3", "v2.6.2", "main"]) == "v2.6.3"
    assert Versioning.pick_latest_beta_channel_tag(["main"]) is None
    # Release base >= beta base → prefer the shipped release
    assert (
        Versioning.pick_latest_beta_channel_tag(
            ["v2.6.3", "v2.6.3_beta_4", "v2.6.2_beta_9"]
        )
        == "v2.6.3"
    )
    # Release older than beta base → keep beta
    assert (
        Versioning.pick_latest_beta_channel_tag(["v2.6.2", "v2.6.3_beta_1"])
        == "v2.6.3_beta_1"
    )
    # Only betas → keep latest beta
    assert (
        Versioning.pick_latest_beta_channel_tag(["v2.6.3_beta_1", "v2.6.3_beta_2"])
        == "v2.6.3_beta_2"
    )


def test_parse_repo_spec():
    owner, repo, ref = Versioning._parse_repo_spec("floppyFK/kittyhack@main")
    assert owner == "floppyFK" and repo == "kittyhack" and ref == "main"
    assert Versioning._parse_repo_spec("") == (None, None, None)
    owner, repo, ref = Versioning._parse_repo_spec("floppyFK/kittyhack@v2.6.3_beta_1")
    assert owner == "floppyFK" and repo == "kittyhack" and ref == "v2.6.3_beta_1"


def test_branch_display_version_is_not_a_checkout_ref():
    """``branch@sha`` is a UI label. Git must be given the branch, not that string."""
    label = "python3.14_statistics@e991f8f"
    assert Versioning.split_branch_display_version(label) == (
        "python3.14_statistics",
        "e991f8f",
    )
    assert Versioning.split_branch_display_version("v3.0.0") is None
    assert Versioning.split_branch_display_version("python3.14_statistics@not-a-sha") is None

    assert Versioning.git_checkout_command(None, "v3.0.0") == [
        "/bin/git",
        "checkout",
        "v3.0.0",
    ]
    assert Versioning.git_checkout_command("python3.14_statistics", label) == [
        "/bin/git",
        "checkout",
        "-B",
        "python3.14_statistics",
        "origin/python3.14_statistics",
    ]
    # Flap config still on standard: the label alone must not be checked out.
    assert Versioning.git_checkout_command(None, label) == [
        "/bin/git",
        "checkout",
        "-B",
        "python3.14_statistics",
        "origin/python3.14_statistics",
    ]
    assert "python3.14_statistics@e991f8f" not in Versioning.git_checkout_command(None, label)


def test_explicit_update_source_from_controller():
    assert Versioning.explicit_update_source(
        "floppyFK", "kittyhack", "python3.14_statistics"
    ) == ("floppyFK", "kittyhack", "python3.14_statistics")
    assert Versioning.explicit_update_source("floppyFK", "kittyhack", "") == (
        "floppyFK",
        "kittyhack",
        None,
    )
    assert Versioning.explicit_update_source("floppyFK", "kittyhack", None) == (
        "floppyFK",
        "kittyhack",
        None,
    )
    assert Versioning.explicit_update_source("../etc", "kittyhack", "main") is None
    assert Versioning.explicit_update_source("floppyFK", "kittyhack", "-evil") is None
    assert Versioning.explicit_update_source("", "kittyhack", "main") is None


def test_update_changes_runtime_files(monkeypatch):
    """Heavy-update detection compares REQUIRED_PYTHON and this host's requirements file."""
    import src.baseconfig as baseconfig

    monkeypatch.setitem(baseconfig.CONFIG, "UPDATE_REPOSITORY_MODE", "standard")
    monkeypatch.setitem(baseconfig.CONFIG, "UPDATE_REPOSITORY", "")
    monkeypatch.setattr("src.mode.is_remote_mode", lambda: False)

    monkeypatch.setattr(Versioning, "resolve_update_checkout_ref", lambda _v=None: "v9.9.9")
    monkeypatch.setattr(
        Versioning,
        "_read_local_repo_file",
        lambda rel: "3.11\n" if rel.endswith("REQUIRED_PYTHON") else "pkg==1\n",
    )
    monkeypatch.setattr(
        Versioning,
        "_read_repo_file_at_ref_via_git",
        lambda ref, rel: (True, "3.11\n")
        if rel.endswith("REQUIRED_PYTHON")
        else (True, "pkg==1\n"),
    )
    monkeypatch.setattr(
        Versioning,
        "_read_repo_file_at_ref_via_github",
        lambda owner, repo, ref, rel, timeout=8: (True, "3.14\n")
        if rel.endswith("REQUIRED_PYTHON")
        else (True, "pkg==1\n"),
    )
    assert Versioning.update_changes_runtime_files("v9.9.9") is True
    assert Versioning.update_changes_required_python("v9.9.9") is True
    changes = Versioning.get_runtime_file_changes("v9.9.9")
    assert changes["setup/REQUIRED_PYTHON"] is True
    assert changes["requirements.txt"] is False
    assert "requirements_remote.txt" not in changes

    monkeypatch.setattr(
        Versioning,
        "_read_repo_file_at_ref_via_github",
        lambda owner, repo, ref, rel, timeout=8: (True, "3.11\n")
        if rel.endswith("REQUIRED_PYTHON")
        else (True, "pkg==2\n"),
    )
    assert Versioning.update_changes_runtime_files("v9.9.9") is True
    assert Versioning.update_changes_required_python("v9.9.9") is False

    monkeypatch.setattr(
        Versioning,
        "_read_repo_file_at_ref_via_github",
        lambda owner, repo, ref, rel, timeout=8: (True, "3.11\n")
        if rel.endswith("REQUIRED_PYTHON")
        else (True, "pkg==1\n"),
    )
    assert Versioning.update_changes_runtime_files("v9.9.9") is False
    assert Versioning.update_changes_required_python("v9.9.9") is False


def test_heavy_update_repo_files_remote_uses_remote_requirements(monkeypatch):
    """Remote hosts watch requirements_remote.txt, not the Kittyflap file."""
    from src.baseconfig import CONFIG
    from src.helper import heavy_update_repo_files

    previous = CONFIG.get("INFERENCE_DEVICE")
    CONFIG["INFERENCE_DEVICE"] = "cpu"
    try:
        monkeypatch.setattr("src.mode.is_remote_mode", lambda: False)
        assert heavy_update_repo_files() == ("setup/REQUIRED_PYTHON", "requirements.txt")

        monkeypatch.setattr("src.mode.is_remote_mode", lambda: True)
        assert heavy_update_repo_files() == (
            "setup/REQUIRED_PYTHON",
            "requirements_remote.txt",
        )
        CONFIG["INFERENCE_DEVICE"] = "cuda:0"
        assert heavy_update_repo_files() == (
            "setup/REQUIRED_PYTHON",
            "requirements_remote_cuda.txt",
        )
    finally:
        CONFIG["INFERENCE_DEVICE"] = previous


def test_read_latest_kittyhack_version_beta_channel(monkeypatch):
    """Beta channel must fall back to stable instead of reporting 'unknown'."""
    import src.baseconfig as baseconfig

    monkeypatch.setitem(baseconfig.CONFIG, "UPDATE_REPOSITORY_MODE", "beta")
    monkeypatch.setitem(baseconfig.CONFIG, "UPDATE_REPOSITORY", "")

    # No beta tags → latest non-beta release
    monkeypatch.setattr(
        Versioning,
        "_list_github_tag_names",
        lambda owner, repo, timeout=10: ["v2.6.3", "v2.6.2", "main"],
    )
    assert Versioning.read_latest_kittyhack_version(timeout=1) == "v2.6.3"

    # Release base >= beta base → prefer shipped release
    monkeypatch.setattr(
        Versioning,
        "_list_github_tag_names",
        lambda owner, repo, timeout=10: [
            "v2.6.3",
            "v2.6.3_beta_4",
            "v2.6.2_beta_9",
            "main",
        ],
    )
    assert Versioning.read_latest_kittyhack_version(timeout=1) == "v2.6.3"

    # Beta ahead of release → keep beta
    monkeypatch.setattr(
        Versioning,
        "_list_github_tag_names",
        lambda owner, repo, timeout=10: ["v2.6.2", "v2.6.3_beta_1", "main"],
    )
    assert Versioning.read_latest_kittyhack_version(timeout=1) == "v2.6.3_beta_1"

    # Nothing usable → unknown
    monkeypatch.setattr(
        Versioning,
        "_list_github_tag_names",
        lambda owner, repo, timeout=10: ["main", "develop"],
    )
    assert Versioning.read_latest_kittyhack_version(timeout=1) == "unknown"


def test_read_latest_kittyhack_version_standard_ignores_betas(monkeypatch):
    """Standard channel must never surface ``_beta_N`` tags as LATEST_VERSION."""
    import src.baseconfig as baseconfig
    import src.helper as helper_mod

    monkeypatch.setitem(baseconfig.CONFIG, "UPDATE_REPOSITORY_MODE", "standard")
    monkeypatch.setitem(baseconfig.CONFIG, "UPDATE_REPOSITORY", "")

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

        def raise_for_status(self):
            return None

    # Happy path: /releases/latest is stable even when betas exist elsewhere.
    def _get_stable(url, timeout=10, params=None):
        assert "/releases/latest" in url
        return _Resp({"tag_name": "v2.6.4"})

    monkeypatch.setattr(helper_mod.requests, "get", _get_stable)
    assert Versioning.read_latest_kittyhack_version(timeout=1) == "v2.6.4"

    # Mis-published beta as non-prerelease "latest" → reject and pick stable.
    def _get_beta_as_latest(url, timeout=10, params=None):
        assert "/releases/latest" in url
        return _Resp({"tag_name": "v2.6.5_beta_1"})

    monkeypatch.setattr(helper_mod.requests, "get", _get_beta_as_latest)
    monkeypatch.setattr(
        Versioning,
        "_list_github_tag_names",
        lambda owner, repo, timeout=10: [
            "v2.6.5_beta_1",
            "v2.6.4",
            "v2.6.3",
            "main",
        ],
    )
    assert Versioning.read_latest_kittyhack_version(timeout=1) == "v2.6.4"


def test_list_changelogs_hides_betas_unless_requested(tmp_path):
    changelog_dir = tmp_path / "changelogs"
    changelog_dir.mkdir()
    (changelog_dir / "changelog_v2.6.4_en.md").write_text("# v2.6.4\n\nStable.\n", encoding="utf-8")
    (changelog_dir / "changelog_v2.6.5_beta_1_en.md").write_text(
        "# v2.6.5_beta_1\n\nBeta.\n", encoding="utf-8"
    )
    (changelog_dir / "changelog_v2.6.3_en.md").write_text("# v2.6.3\n\nOlder.\n", encoding="utf-8")

    stable_only = Versioning.list_changelogs(
        after_version="v1.0.0",
        language="en",
        include_beta=False,
        changelog_dir=str(changelog_dir),
    )
    assert [e["version"] for e in stable_only] == ["v2.6.4", "v2.6.3"]
    assert all(not e["is_beta"] for e in stable_only)

    with_beta = Versioning.list_changelogs(
        after_version="v1.0.0",
        language="en",
        include_beta=True,
        changelog_dir=str(changelog_dir),
    )
    assert [e["version"] for e in with_beta] == [
        "v2.6.5_beta_1",
        "v2.6.4",
        "v2.6.3",
    ]
    assert with_beta[0]["is_beta"] is True

    # Stable of same base sorts above its betas
    (changelog_dir / "changelog_v2.6.5_en.md").write_text("# v2.6.5\n\nRelease.\n", encoding="utf-8")
    mixed = Versioning.list_changelogs(
        after_version="v1.0.0",
        language="en",
        include_beta=True,
        changelog_dir=str(changelog_dir),
    )
    assert [e["version"] for e in mixed][:2] == ["v2.6.5", "v2.6.5_beta_1"]


def test_event_type_pretty_and_uuid():
    pretty = EventType.to_pretty_string(EventType.CAT_WENT_INSIDE)
    assert isinstance(pretty, str) and len(pretty) > 0
    assert is_valid_uuid4("550e8400-e29b-41d4-a716-446655440000") is True
    assert is_valid_uuid4("not-a-uuid") is False


def test_event_type_single_main_icon_and_badges():
    primaries = [
        EventType.MOTION_OUTSIDE_ONLY,
        EventType.MOTION_OUTSIDE_WITH_MOUSE,
        EventType.CAT_WENT_INSIDE,
        EventType.CAT_WENT_PROBABLY_INSIDE,
        EventType.CAT_WENT_INSIDE_WITH_MOUSE,
        EventType.CAT_WENT_OUTSIDE,
        EventType.MANUALLY_UNLOCKED,
        EventType.MANUALLY_LOCKED,
        EventType.MAX_UNLOCK_TIME_EXCEEDED,
    ]
    for event_type in primaries:
        assert "<svg" in EventType.to_main_icon(event_type)

    def modifiers(types):
        return {(slot, mod) for slot, mod, _html in EventType.to_badges(types)}

    prey = ("bottom", "kh-event-icon-badge--prey")
    assert modifiers([EventType.CAT_WENT_PROBABLY_INSIDE]) == {
        ("top", "kh-event-icon-badge--uncertain")
    }
    assert modifiers([EventType.CAT_WENT_INSIDE_WITH_MOUSE]) == {prey}
    assert modifiers(
        [EventType.MOTION_OUTSIDE_WITH_MOUSE, EventType.ENTRY_PER_CAT_DENIED]
    ) == {prey, ("top", "kh-event-icon-badge--denied")}
    assert modifiers(
        [EventType.CAT_WENT_INSIDE, EventType.PER_CAT_PREY_DISABLED]
    ) == {("top", "kh-event-icon-badge--info")}
    # The uncertain "?" wins the shared top slot over allowed/info flags.
    assert modifiers(
        [
            EventType.CAT_WENT_PROBABLY_INSIDE,
            EventType.ENTRY_PER_CAT_ALLOWED,
            EventType.PER_CAT_PREY_DISABLED,
        ]
    ) == {("top", "kh-event-icon-badge--uncertain")}

    # Backward-compatible single-type list: main + its badge, flags alone stay single.
    assert len(EventType.to_icons(EventType.CAT_WENT_PROBABLY_INSIDE)) == 2
    assert len(EventType.to_icons(EventType.ENTRY_PER_CAT_DENIED)) == 1


def test_event_icon_html_one_slot_and_cat_subject_span():
    from src.server_ui import live_view

    combined = (
        f"{EventType.CAT_WENT_INSIDE_WITH_MOUSE},"
        f"{EventType.ENTRY_PER_CAT_DENIED},"
        f"{EventType.PER_CAT_PREY_DISABLED}"
    )
    html = live_view._event_icon_html(combined)
    assert html.count('class="kh-event-icon"') == 1
    assert "kh-event-icon-badge--prey" in html
    assert "kh-event-icon-badge--denied" in html
    assert 'role="img"' in html
    for event_type in combined.split(","):
        assert EventType.to_pretty_string(event_type.strip()) in html

    subject = live_view._cat_subject_html("Sir <Longname>", None)
    assert "kh-cat-avatar" in subject
    assert '<span class="kh-event-cat-name">Sir &lt;Longname&gt;</span>' in subject


def test_event_list_css_separate_rows_and_truncated_cat_names():
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "www" / "styles.css").read_text(
        encoding="utf-8"
    )
    assert ".kh-event-icon {" in css
    assert ".kh-event-icon-badge--top" in css
    assert ".kh-event-cat-name" in css
    # Fixed columns + left-aligned cells keep icons/avatars in one vertical line.
    assert ".kh-event-table {" in css and "table-layout: fixed" in css
    assert ".kh-event-table .kh-col-icon" in css
    assert ".generic-container table.kh-event-table td {" in css
    assert "td.event-date-separator" in css
    # Row separation via spacing gaps (no border lines to protrude past the
    # rounded corners of system rows).
    assert "border-collapse: separate" in css
    assert "border-spacing: 0 6px" in css
    # Collapsed timeline rows must not consume spacing (double gaps).
    assert "tr.event-timeline-row:not(:has(.event-timeline-panel.show))" in css
    assert ".generic-container table.kh-event-table tr.event-data-row td" in css
    # Rounded corners on all data rows (first/last cell carry the radius).
    assert ".event-data-row td:first-child" in css
    assert "border-top-left-radius" in css
    assert ".event-data-row td:last-child" in css
    assert ".event-system-row td:first-child" not in css
    # Cat rows get their own faint primary tint, system rows stay neutral grey.
    assert ".event-data-row:not(.event-system-row) td" in css
    assert "var(--bs-primary, #0d6efd) 7%" in css
    assert ".event-data-row:not(.event-system-row):hover td" in css
    assert "var(--bs-secondary-bg, #e9ecef) 65%" in css
    # Cat names stay visible on small displays (ellipsized like system labels):
    # no visually-hidden rule and no avatar-centering rule any more.
    assert "clip: rect(0, 0, 0, 0)" not in css
    assert "td.event-cat-cell" not in css
    # Date separator: gradient + radius on the cell, not the <tr>.
    assert ".date-separator-row {" not in css
    _date_td_idx = css.index(".date-separator-row td {")
    _date_td_block = css[_date_td_idx : _date_td_idx + 600]
    assert "border-radius: 0.45rem" in _date_td_block
    assert "linear-gradient(to bottom" in _date_td_block
    # Separator look: symmetric padding (text centered) + label typography.
    assert "padding: 1.15rem 0" in _date_td_block
    assert "20px 0 5px" not in _date_td_block
    assert "line-height: 1.4" in _date_td_block
    assert "text-transform: uppercase" in _date_td_block
    assert "letter-spacing: 0.08em" in _date_td_block
    assert "font-size: 0.85rem" in _date_td_block
    # Select bar shares the data-row radius.
    _select_bar_block = css[css.index(".kh-event-select-bar {") :][:600]
    assert "border-radius: 0.45rem" in _select_bar_block
    # Event-list card header: no full-width rule sticking out past the bars.
    _card_header_block = css[
        css.index(".kh-event-list-card .card-header {") :
    ][:300]
    assert "border-bottom: none" in _card_header_block
    # Hover happens on the cells (following the radius), not rectangular on tr.
    assert ".event-data-row:hover {" not in css
    assert ".event-system-row:hover td" in css
    assert ":not(.event-system-row):hover td" in css
    # Portrait phones: shrink fixed columns so the cat name keeps more characters.
    # The select column stays at its touch-target width (not overridden here).
    _narrow_idx = css.index(
        "@media (max-width: 576px) {\n  .kh-event-table .kh-col-time {"
    )
    _narrow_block = css[_narrow_idx : _narrow_idx + 900]
    assert "width: 4.5rem" in _narrow_block
    assert ".kh-event-table .kh-col-icon" in _narrow_block
    assert "width: 2.6rem" in _narrow_block
    assert ".kh-event-table .kh-col-action" in _narrow_block
    assert "width: 3.55rem" in _narrow_block
    # Must outrank Shiny's ".table.shiny-table > tbody > tr > td" (12px).
    assert ".kh-event-table.shiny-table > tbody > tr > td" in _narrow_block
    assert "padding-left: 0.15rem" in _narrow_block
    assert "padding-right: 0.35rem" in _narrow_block
    assert "kh-col-select" not in _narrow_block


def test_serviceops_systemcmd_simulate(monkeypatch):
    monkeypatch.setenv("KITTYHACK_SIMULATE", "1")
    from src import runtime_flags

    monkeypatch.setattr(runtime_flags, "_FORCE_SIMULATE", None)
    assert ServiceOps.systemcmd(["/sbin/reboot"]) is True


def test_backend_constants_importable():
    assert constants.TAG_TIMEOUT == 30.0
    assert constants.MAX_UNLOCK_TIME == 60.0
    assert constants.EVENT_COOLDOWN_SECONDS == 3.0


def test_backend_package_lazy_exports():
    from src.backend import manual_door_override

    assert "unlock_inside" in manual_door_override
