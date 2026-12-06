"""Home Assistant MQTT Discovery publisher and command listener."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

import paho.mqtt.client as mqtt

from . import __version__
from .config import Settings

log = logging.getLogger(__name__)


def _iso_utc(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def build_discovery_configs(settings: Settings) -> list[tuple[str, dict[str, Any]]]:
    """Build Home Assistant MQTT Discovery (topic, payload) pairs."""
    p = settings.mqtt_prefix
    dp = settings.mqtt_discovery_prefix
    node = p.replace("/", "_")
    state_topic = f"{p}/state"
    avail_topic = f"{p}/availability"

    device: dict[str, Any] = {
        "identifiers": [node],
        "name": "gphoto-export",
        "manufacturer": "gphoto-export",
        "model": "Google Photos Takeout Archiver",
        "sw_version": __version__,
    }
    if settings.panel_url:
        device["configuration_url"] = settings.panel_url

    base = {
        "availability_topic": avail_topic,
        "payload_available": "online",
        "payload_not_available": "offline",
        "device": device,
    }

    entities: list[tuple[str, str, dict[str, Any]]] = [
        ("sensor", "status", {
            "name": "Status",
            "state_topic": state_topic,
            "value_template": "{{ value_json.activity }}",
            "icon": "mdi:google-photos",
        }),
        ("sensor", "media_count", {
            "name": "Media files",
            "state_topic": state_topic,
            "value_template": "{{ value_json.media_count }}",
            "state_class": "total",
            "icon": "mdi:image-multiple",
        }),
        ("sensor", "library_size", {
            "name": "Library size",
            "state_topic": state_topic,
            "value_template": "{{ value_json.media_gb }}",
            "unit_of_measurement": "GB",
            "state_class": "measurement",
            "icon": "mdi:harddisk",
        }),
        ("sensor", "albums_count", {
            "name": "Albums",
            "state_topic": state_topic,
            "value_template": "{{ value_json.albums_count }}",
            "icon": "mdi:folder-multiple-image",
        }),
        ("sensor", "progress", {
            "name": "Sync progress",
            "state_topic": state_topic,
            "value_template": "{{ value_json.progress_pct }}",
            "unit_of_measurement": "%",
            "icon": "mdi:progress-download",
        }),
        ("sensor", "last_sync", {
            "name": "Last sync",
            "state_topic": state_topic,
            "value_template": "{{ value_json.last_sync }}",
            "device_class": "timestamp",
        }),
        ("sensor", "last_error", {
            "name": "Last error",
            "state_topic": state_topic,
            "value_template": "{{ value_json.last_error[:255] }}",
            "entity_category": "diagnostic",
            "icon": "mdi:alert-circle-outline",
        }),
        ("binary_sensor", "running", {
            "name": "Running",
            "state_topic": state_topic,
            "value_template": "{{ 'ON' if value_json.running else 'OFF' }}",
            "device_class": "running",
        }),
        ("binary_sensor", "takeout_stale", {
            "name": "Takeout stale",
            "state_topic": state_topic,
            "value_template": "{{ 'ON' if value_json.takeout_stale else 'OFF' }}",
            "device_class": "problem",
            "entity_category": "diagnostic",
        }),
        ("binary_sensor", "error", {
            "name": "Error",
            "state_topic": state_topic,
            "value_template": "{{ 'ON' if value_json.has_error else 'OFF' }}",
            "device_class": "problem",
            "entity_category": "diagnostic",
        }),
        ("button", "sync_now", {
            "name": "Sync now",
            "command_topic": f"{p}/cmd/sync",
            "icon": "mdi:sync",
        }),
        ("button", "stop_sync", {
            "name": "Stop sync",
            "command_topic": f"{p}/cmd/stop",
            "icon": "mdi:stop-circle-outline",
        }),
        ("button", "retry_failed", {
            "name": "Retry failed parts",
            "command_topic": f"{p}/cmd/retry",
            "icon": "mdi:refresh-circle",
            "entity_category": "diagnostic",
        }),
    ]

    out: list[tuple[str, dict[str, Any]]] = []
    for domain, obj_id, cfg in entities:
        topic = f"{dp}/{domain}/{node}/{obj_id}/config"
        payload = {**base, "unique_id": f"{node}_{obj_id}", "object_id": f"{node}_{obj_id}", **cfg}
        out.append((topic, payload))
    return out


def format_state_payload(status: dict[str, Any]) -> dict[str, Any]:
    """Convert internal status dict into a flat MQTT JSON payload."""
    stats = status["stats"]
    progress = status.get("progress")
    if progress and progress[1]:
        pct = round(100.0 * progress[0] / progress[1], 1)
    else:
        pct = 100.0 if status.get("running") else 0.0
    last_error = status.get("last_error") or ""
    has_error = bool(last_error) or bool(stats.get("parts_error"))
    return {
        "running": bool(status.get("running")),
        "activity": status.get("activity") or "idle",
        "progress_pct": pct,
        "media_count": stats.get("media", 0),
        "media_gb": round(stats.get("media_bytes", 0) / (1024**3), 2),
        "albums_count": stats.get("albums", 0),
        "without_json": stats.get("without_json", 0),
        "deferred": stats.get("deferred", 0),
        "parts_pending": stats.get("parts_pending", 0),
        "parts_error": stats.get("parts_error", 0),
        "connected": bool(status.get("connected")),
        "takeout_stale": bool(status.get("takeout_stale")),
        "has_error": has_error,
        "last_error": last_error,
        "last_sync": _iso_utc(status.get("last_cycle_end")),
        "next_sync": _iso_utc(status.get("next_run_at")),
    }


class MqttBridge:
    def __init__(
        self,
        settings: Settings,
        get_status: Callable[[], dict[str, Any]],
        on_sync: Callable[[], None],
        on_stop: Callable[[], None],
        on_retry: Callable[[], None],
    ):
        self.s = settings
        self.get_status = get_status
        self.on_sync = on_sync
        self.on_stop = on_stop
        self.on_retry = on_retry
        self._stop_ev = threading.Event()
        self._poke = threading.Event()
        self._thread: threading.Thread | None = None
        self._client: mqtt.Client | None = None
        self._connected = False

    def start(self) -> None:
        if not self.s.mqtt_host:
            return
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{self.s.mqtt_prefix}-{int(time.time())}")
        if self.s.mqtt_username:
            client.username_pw_set(self.s.mqtt_username, self.s.mqtt_password)
        client.will_set(f"{self.s.mqtt_prefix}/availability", "offline", qos=1, retain=True)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        client.reconnect_delay_set(min_delay=2, max_delay=60)
        self._client = client
        try:
            client.connect_async(self.s.mqtt_host, self.s.mqtt_port, keepalive=60)
            client.loop_start()
        except Exception as e:
            log.warning("MQTT connection setup failed (%s:%s): %s", self.s.mqtt_host, self.s.mqtt_port, e)
            return
        self._thread = threading.Thread(target=self._publish_loop, name="mqtt", daemon=True)
        self._thread.start()
        log.info("MQTT bridge enabled (%s:%s, prefix=%s).", self.s.mqtt_host, self.s.mqtt_port, self.s.mqtt_prefix)

    def stop(self) -> None:
        self._stop_ev.set()
        self._poke.set()
        if self._thread:
            self._thread.join(timeout=5)
        if self._client:
            try:
                if self._connected:
                    self._client.publish(f"{self.s.mqtt_prefix}/availability", "offline", qos=1, retain=True)
                self._client.loop_stop()
                self._client.disconnect()
            except Exception:
                pass
            self._client = None

    def notify(self) -> None:
        """Request an immediate state publish (e.g. on sync start/end)."""
        self._poke.set()

    # -- callbacks ---------------------------------------------------------
    def _on_connect(self, client: mqtt.Client, _userdata, _flags, reason_code, _properties) -> None:
        if reason_code.is_failure:
            log.warning("MQTT broker rejected connection: %s", reason_code)
            return
        self._connected = True
        log.info("Connected to MQTT broker %s:%s.", self.s.mqtt_host, self.s.mqtt_port)
        p = self.s.mqtt_prefix
        client.subscribe(f"{p}/cmd/#", qos=1)
        client.subscribe(f"{self.s.mqtt_discovery_prefix}/status", qos=1)
        self._publish_discovery()
        self._publish_state()

    def _on_disconnect(self, _client, _userdata, _disconnect_flags, reason_code, _properties) -> None:
        self._connected = False
        if not self._stop_ev.is_set():
            log.warning("Disconnected from MQTT broker (%s) – will reconnect.", reason_code)

    def _on_message(self, _client, _userdata, msg: mqtt.MQTTMessage) -> None:
        topic = msg.topic
        payload = msg.payload.decode("utf-8", errors="ignore").strip()
        if topic == f"{self.s.mqtt_discovery_prefix}/status":
            if payload.lower() == "online":
                log.info("Home Assistant came online – re-publishing MQTT discovery.")
                self._publish_discovery()
                self._publish_state()
            return
        p = self.s.mqtt_prefix
        if topic == f"{p}/cmd/sync":
            log.info("MQTT command: sync")
            self.on_sync()
        elif topic == f"{p}/cmd/stop":
            log.info("MQTT command: stop")
            self.on_stop()
        elif topic == f"{p}/cmd/retry":
            log.info("MQTT command: retry")
            self.on_retry()
        self.notify()

    # -- publishing --------------------------------------------------------
    def _publish_discovery(self) -> None:
        if not self._client or not self._connected:
            return
        for topic, payload in build_discovery_configs(self.s):
            self._client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=1, retain=True)
        self._client.publish(f"{self.s.mqtt_prefix}/availability", "online", qos=1, retain=True)

    def _publish_state(self) -> None:
        if not self._client or not self._connected:
            return
        try:
            payload = format_state_payload(self.get_status())
            self._client.publish(
                f"{self.s.mqtt_prefix}/state", json.dumps(payload, ensure_ascii=False), qos=0, retain=True
            )
        except Exception as e:
            log.debug("Failed to publish MQTT state: %s", e)

    def _publish_loop(self) -> None:
        while not self._stop_ev.is_set():
            self._poke.clear()
            if self._connected:
                self._publish_state()
            self._poke.wait(timeout=max(5, self.s.mqtt_publish_interval))
