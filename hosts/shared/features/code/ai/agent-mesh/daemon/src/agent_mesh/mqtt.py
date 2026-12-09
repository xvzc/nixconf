"""The MQTT adapter: one paho client per connection attempt, its callbacks turned into engine events.

paho's network thread only passes events to `sink` (a thread-safe queue put); the engine
thread does everything else. A connection never reconnects by itself: once it ends, the
engine closes it and opens a new one, so paho never resends a QoS 1 message that was
queued on an earlier connection.
"""

from dataclasses import dataclass
from typing import Any, Callable, Optional

import paho.mqtt.client as paho
from paho.mqtt.enums import CallbackAPIVersion
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

from .config import KEEPALIVE_S


@dataclass(frozen=True)
class Connected:
    """The CONNACK arrived; a reason code of 0x80 or more means the broker refused."""

    connection: Any
    reason_code: int


@dataclass(frozen=True)
class Subscribed:
    """The SUBACK arrived, with one reason code per filter (0x80 or more: refused)."""

    connection: Any
    reason_codes: tuple[int, ...]


@dataclass(frozen=True)
class Published:
    """A publish finished: the PUBACK's reason code for QoS 1, 0 once a QoS 0 publish is written."""

    connection: Any
    mid: int
    reason_code: int


@dataclass(frozen=True)
class Received:
    connection: Any
    topic: str
    payload: bytes


@dataclass(frozen=True)
class Disconnected:
    """The connection ended. `reason_code` is None if it never came up (the network connect failed)."""

    connection: Any
    reason_code: Optional[int]
    from_server: bool


class MqttConnection:
    """One connection attempt to the broker, started at construction."""

    def __init__(
        self,
        sink: Callable[[object], None],
        will_topic: str,
        will_payload: bytes,
        *,
        client_id: str,
        host: str,
        port: int,
        client_factory: Callable[..., paho.Client] = paho.Client,
    ) -> None:
        self._sink = sink
        self._disconnect_requested = False
        client = client_factory(
            CallbackAPIVersion.VERSION2, client_id=client_id, protocol=paho.MQTTv5
        )
        # No Will properties, so the Will Delay is 0.
        client.will_set(will_topic, will_payload, qos=1, retain=False)
        client.on_connect = self._on_connect
        client.on_connect_fail = self._on_connect_fail
        client.on_subscribe = self._on_subscribe
        client.on_publish = self._on_publish
        client.on_message = self._on_message
        client.on_disconnect = self._on_disconnect
        properties = Properties(PacketTypes.CONNECT)
        properties.SessionExpiryInterval = 0
        client.connect_async(
            host, port, keepalive=KEEPALIVE_S, clean_start=True, properties=properties
        )
        self._client = client
        client.loop_start()

    # Called on the engine thread.

    def subscribe(self, filters: list[str]) -> None:
        self._client.subscribe([(topic_filter, 1) for topic_filter in filters])

    def publish(self, topic: str, payload: bytes, qos: int) -> int:
        """Hand the message to paho without waiting; return its mid for matching `Published`."""
        return self._client.publish(topic, payload, qos=qos, retain=False).mid

    def disconnect(self) -> None:
        """A normal DISCONNECT, so the broker does not send the Will."""
        self._disconnect_requested = True
        self._client.disconnect()

    def close(self) -> None:
        """Stop paho's network thread; call once the connection has ended or after `disconnect()`."""
        self._client.loop_stop()

    # Called on paho's network thread. paho retries on its own unless the client is
    # disconnecting, so each terminal callback calls `disconnect()` first; the socket is
    # already closed then, so nothing is sent.

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            client.disconnect()
        self._sink(Connected(self, reason_code.value))

    def _on_connect_fail(self, client, userdata) -> None:
        client.disconnect()
        self._sink(Disconnected(self, None, False))

    def _on_subscribe(self, client, userdata, mid, reason_code_list, properties) -> None:
        self._sink(Subscribed(self, tuple(code.value for code in reason_code_list)))

    def _on_publish(self, client, userdata, mid, reason_code, properties) -> None:
        self._sink(Published(self, mid, reason_code.value))

    def _on_message(self, client, userdata, message) -> None:
        self._sink(Received(self, message.topic, message.payload))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        if not self._disconnect_requested:
            client.disconnect()
        self._sink(
            Disconnected(self, reason_code.value, flags.is_disconnect_packet_from_server)
        )
