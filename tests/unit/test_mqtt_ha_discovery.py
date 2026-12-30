"""Home Assistant discovery can be turned off and moved to another prefix."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import src.mqtt as mqtt
from src.baseconfig import CONFIG


@pytest.fixture
def publisher(monkeypatch):
    monkeypatch.setitem(CONFIG, "MQTT_DEVICE_ID", "flap")
    monkeypatch.setitem(CONFIG, "MQTT_HA_DISCOVERY_ENABLED", True)
    monkeypatch.setitem(CONFIG, "MQTT_HA_DISCOVERY_PREFIX", "homeassistant")
    monkeypatch.setattr(mqtt, "_last_discovery_prefix", None)
    pub = mqtt.StatePublisher.__new__(mqtt.StatePublisher)
    pub.mqtt_client = MagicMock()
    return pub


def _run(pub):
    """Publish and return (published topics, cleared topics)."""
    pub.mqtt_client.reset_mock()
    pub.publish_discovery_topics()
    published = {c.args[0] for c in pub.mqtt_client.publish.call_args_list}
    cleared = {c.args[0] for c in pub.mqtt_client.client.publish.call_args_list}
    return published, {t for t in cleared if "/switch/" not in t}


def test_enabled_publishes_and_clears_nothing(publisher):
    published, cleared = _run(publisher)
    assert len(published) == 9
    assert "homeassistant/sensor/flap/flap_events/config" in published
    assert cleared == set()


def test_disabled_clears_all_entities(publisher):
    published, _cleared = _run(publisher)
    CONFIG["MQTT_HA_DISCOVERY_ENABLED"] = False
    assert _run(publisher) == (set(), published)


def test_changed_prefix_moves_entities(publisher):
    old, _cleared = _run(publisher)
    CONFIG["MQTT_HA_DISCOVERY_PREFIX"] = "custom/ha"
    published, cleared = _run(publisher)
    assert cleared == old
    assert published == {t.replace("homeassistant/", "custom/ha/", 1) for t in old}
    assert _run(publisher) == (published, set())


@pytest.mark.parametrize(
    "value, expected",
    [("", "homeassistant"), ("/ha/", "ha"), ("a/b", "a/b"), ("ha/#", "ha"), (" + ", "homeassistant")],
)
def test_prefix_is_a_valid_topic(value, expected):
    assert mqtt.ha_discovery_prefix(value) == expected
