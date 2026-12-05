"""Message delivery as pure state machines: the sender's and the receiver's side of the protocol.

Neither class does I/O. Each call returns actions (publish, write an inbox file, remove an
outbox file) for the engine to carry out, and time comes from an injected monotonic clock.
"""

import logging
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol, Union

from .config import (
    ANSWER_TIMEOUT_S,
    DEDUPE_TTL_S,
    OUTBOX_MAX_AGE_S,
    PUBACK_TIMEOUT_S,
    RATE_MAX,
    RATE_WINDOW_S,
)
from .ulid import MonotonicUlid
from .wire import (
    DELIVERED,
    MSG,
    READ,
    TEXT,
    UNDELIVERABLE,
    WireError,
    build_message,
    build_topic,
    decode_payload,
    encode_payload,
    format_address,
    is_too_large,
    parse_address,
    validate_message,
)

# Undeliverable reasons.
DEVICE_OFFLINE = "device-offline"
AGENT_NOT_FOUND = "agent-not-found"
EXPIRED = "expired"
TOO_LARGE = "too-large"
RATE_LIMITED = "rate-limited"
REJECTED = "rejected"
UNKNOWN = "unknown"

# PUBACK reason codes the protocol gives a meaning to.
PUBACK_SUCCESS = 0x00
PUBACK_NO_MATCHING_SUBSCRIBERS = 0x10

_ANSWER_KINDS = (DELIVERED, UNDELIVERABLE)

log = logging.getLogger(__name__)


class Liveness(Protocol):
    """What the delivery logic needs to know about who is there (the engine adapts its views to it)."""

    def is_device_alive(self, device: str) -> bool:
        """Whether another device is alive (see the protocol's Liveness section)."""

    def has_agent(self, device: str, agent: str) -> bool:
        """Whether an agent of another device is in that device's latest heartbeat."""

    def is_local_agent_alive(self, agent: str) -> bool:
        """Whether an agent of this device passes the local checks."""


@dataclass(frozen=True)
class Publish:
    """Publish `payload` on `topic` with QoS 1.

    With `puback_for` set, the engine reports the PUBACK through `Sender.on_puback(puback_for, ...)`.
    """

    topic: str
    payload: bytes
    puback_for: Optional[str] = None


@dataclass(frozen=True)
class WriteInbox:
    """Write `message` to the inbox of `agent` (a local agent), under a new key."""

    agent: str
    message: dict


@dataclass(frozen=True)
class RemoveOutbox:
    """Remove the outbox file `<message_id>.json` of `agent`."""

    agent: str
    message_id: str


Action = Union[Publish, WriteInbox, RemoveOutbox]


def _build_answer(
    ids: MonotonicUlid, wall_clock_ms: Callable[[], int], original: dict, kind: str, body: dict
) -> dict:
    """An answer to `original`: from the address it was sent to, to its sender."""
    return build_message(
        ids.next(), original["to"], original["from"], wall_clock_ms(), kind, body, original["id"]
    )


def _undeliverable_body(reason: str, detail: Optional[str] = None) -> dict:
    body = {"reason": reason}
    if detail is not None:
        body["detail"] = detail
    return body


@dataclass
class _Pending:
    message: dict
    pair: tuple[str, str]
    awaiting_puback: bool
    deadline: float


@dataclass
class _Pair:
    """Messages of one sender->target pair: waiting ones by ID, and the one awaiting its PUBACK."""

    queue: dict[str, dict]
    in_flight: Optional[str] = None


class Receiver:
    """The target's daemon: dedupe, size, rate and liveness checks, then delivery and an answer.

    A `read` receipt gets only the dedupe and liveness checks, and is never answered.
    """

    def __init__(
        self,
        device: str,
        liveness: Liveness,
        clock: Callable[[], float],
        ids: MonotonicUlid,
        wall_clock_ms: Callable[[], int],
    ) -> None:
        self._device = device
        self._liveness = liveness
        self._clock = clock
        self._ids = ids
        self._wall_clock_ms = wall_clock_ms
        # id -> (expiry, answer). Insertion order is expiry order on the monotonic clock.
        self._seen: dict[str, tuple[float, dict]] = {}
        self._arrivals: dict[tuple[str, str], deque[float]] = {}
        # id -> expiry of the `read` receipts delivered, in expiry order.
        self._seen_reads: dict[str, float] = {}

    def handle(self, raw: bytes) -> list[Action]:
        """Handle a message addressed to this device. Only `text` and `read` are acted on."""
        try:
            message = validate_message(decode_payload(raw), device=self._device)
        except WireError:
            return []
        if message["kind"] == READ:
            return self._handle_read(message)
        if message["kind"] != TEXT:
            return []

        now = self._clock()
        self._forget_expired(now)
        seen = self._seen.get(message["id"])
        if seen is not None:
            return self._route_answer(seen[1])

        _, target_agent = parse_address(message["to"])
        if is_too_large(raw):
            reason, detail = TOO_LARGE, "message over 64 KiB"
        elif self._over_rate_limit(message, target_agent, now):
            reason, detail = RATE_LIMITED, "more than 10 messages in the last minute"
        elif not self._liveness.is_local_agent_alive(target_agent):
            reason, detail = AGENT_NOT_FOUND, "agent not alive on this device"
        else:
            reason = None

        actions: list[Action] = []
        if reason is None:
            actions.append(WriteInbox(target_agent, message))
            answer = _build_answer(self._ids, self._wall_clock_ms, message, DELIVERED, {})
        else:
            body = _undeliverable_body(reason, detail)
            answer = _build_answer(self._ids, self._wall_clock_ms, message, UNDELIVERABLE, body)
        self._seen[message["id"]] = (now + DEDUPE_TTL_S, answer)
        return actions + self._route_answer(answer)

    def _handle_read(self, message: dict) -> list[Action]:
        """Write a receipt to the inbox of its live target; drop it silently otherwise."""
        now = self._clock()
        while self._seen_reads:
            oldest = next(iter(self._seen_reads))
            if self._seen_reads[oldest] > now:
                break
            del self._seen_reads[oldest]
        if message["id"] in self._seen_reads:
            return []
        _, target_agent = parse_address(message["to"])
        if not self._liveness.is_local_agent_alive(target_agent):
            return []
        self._seen_reads[message["id"]] = now + DEDUPE_TTL_S
        return [WriteInbox(target_agent, message)]

    def _forget_expired(self, now: float) -> None:
        while self._seen:
            oldest = next(iter(self._seen))
            if self._seen[oldest][0] > now:
                return
            del self._seen[oldest]

    def _over_rate_limit(self, message: dict, target_agent: str, now: float) -> bool:
        """Whether this is over the limit; counts the arrival either way."""
        arrivals = self._arrivals.setdefault((message["from"], target_agent), deque())
        while arrivals and arrivals[0] <= now - RATE_WINDOW_S:
            arrivals.popleft()
        limited = len(arrivals) >= RATE_MAX
        arrivals.append(now)
        return limited

    def _route_answer(self, answer: dict) -> list[Action]:
        """Straight to the inbox for an agent of this device, otherwise over MQTT."""
        sender_device, sender_agent = parse_address(answer["to"])
        if sender_device == self._device:
            return [WriteInbox(sender_agent, answer)]
        topic = build_topic(MSG, sender_device, sender_agent)
        return [Publish(topic, encode_payload(answer))]


class Sender:
    """The sender's daemon: orders, publishes and tracks each outbox message until it has an outcome."""

    def __init__(
        self,
        device: str,
        liveness: Liveness,
        receiver: Receiver,
        clock: Callable[[], float],
        ids: MonotonicUlid,
        wall_clock_ms: Callable[[], int],
    ) -> None:
        self._device = device
        self._liveness = liveness
        self._receiver = receiver
        self._clock = clock
        self._ids = ids
        self._wall_clock_ms = wall_clock_ms
        self._pairs: dict[tuple[str, str], _Pair] = {}
        self._pending: dict[str, _Pending] = {}

    def submit(
        self, outbox_agent: str, message_id: str, message: Any, file_age_s: float
    ) -> list[Action]:
        """Take an outbox file of `outbox_agent`, named `<message_id>.json`, parsed, `file_age_s` old.

        The engine submits the files it sees in ID order, and again on each poll until the
        removal is done: a message already queued or pending is ignored.
        """
        remove = RemoveOutbox(outbox_agent, message_id)
        if not isinstance(message, dict):
            log.warning("removing outbox file %s/%s.json: not a JSON object", outbox_agent, message_id)
            return [remove]
        try:
            sender_address = format_address(self._device, outbox_agent)
            validate_message(message)
        except WireError:
            return [remove]
        if (
            message["id"] != message_id
            or message["from"] != sender_address
            or message["kind"] not in (TEXT, READ)
        ):
            return [remove]
        if message["kind"] == READ:
            return self._submit_read(message, remove, file_age_s)
        pair_key = (outbox_agent, message["to"])
        if message_id in self._pending or message_id in self._pairs.get(pair_key, _Pair({})).queue:
            return []
        if file_age_s > OUTBOX_MAX_AGE_S:
            return [remove, self._outcome(message, EXPIRED, "outbox file older than 5 s")]

        target_device, _ = parse_address(message["to"])
        if target_device == self._device:
            return [remove] + self._receiver.handle(encode_payload(message))

        self._pairs.setdefault(pair_key, _Pair(queue={})).queue[message_id] = message
        return self._drain(pair_key)

    def _submit_read(self, message: dict, remove: RemoveOutbox, file_age_s: float) -> list[Action]:
        """A read receipt is best effort: sent once, untracked, outside the pair ordering, no outcome."""
        if file_age_s > OUTBOX_MAX_AGE_S:
            return [remove]
        target_device, target_agent = parse_address(message["to"])
        if target_device == self._device:
            return [remove] + self._receiver.handle(encode_payload(message))
        if not (
            self._liveness.is_device_alive(target_device)
            and self._liveness.has_agent(target_device, target_agent)
        ):
            return [remove]
        topic = build_topic(MSG, target_device, target_agent)
        return [remove, Publish(topic, encode_payload(message))]

    def on_puback(self, message_id: str, reason_code: Optional[int]) -> list[Action]:
        """The PUBACK's reason code for a published message, or None if it never came."""
        pending = self._pending.get(message_id)
        if pending is None or not pending.awaiting_puback:
            return []
        if reason_code == PUBACK_SUCCESS:
            pending.awaiting_puback = False
            pending.deadline = self._clock() + ANSWER_TIMEOUT_S
            return self._release(pending)
        if reason_code is None:
            outcome = (UNKNOWN, "no PUBACK in 5 s")
        elif reason_code == PUBACK_NO_MATCHING_SUBSCRIBERS:
            outcome = (DEVICE_OFFLINE, "no matching subscribers")
        else:
            outcome = (REJECTED, f"PUBACK reason code 0x{reason_code:02x}")
        return self._finish(pending, self._outcome(pending.message, *outcome))

    def on_answer(self, answer: dict) -> list[Action]:
        """An answer (`delivered` or `undeliverable`) that arrived from another device."""
        try:
            validate_message(answer)
        except WireError:
            return []
        if answer["kind"] not in _ANSWER_KINDS:
            return []
        pending = self._pending.get(answer["reply_to"])
        # Anyone can publish to our topic: only the target's own answer counts.
        if (
            pending is None
            or answer["from"] != pending.message["to"]
            or answer["to"] != pending.message["from"]
        ):
            return []
        _, sender_agent = parse_address(pending.message["from"])
        return self._finish(pending, WriteInbox(sender_agent, answer))

    def tick(self) -> list[Action]:
        """Apply the PUBACK and answer timeouts that are due."""
        now = self._clock()
        actions: list[Action] = []
        due = sorted(
            (pending for pending in self._pending.values() if pending.deadline <= now),
            key=lambda pending: pending.deadline,
        )
        for pending in due:
            if pending.message["id"] not in self._pending:
                continue
            if pending.awaiting_puback:
                actions += self.on_puback(pending.message["id"], None)
            else:
                outcome = self._outcome(pending.message, UNKNOWN, "no answer in 10 s")
                actions += self._finish(pending, outcome)
        return actions

    def next_deadline(self) -> Optional[float]:
        """The earliest time `tick` has work, on the injected clock."""
        return min((pending.deadline for pending in self._pending.values()), default=None)

    def _outcome(self, message: dict, reason: str, detail: str) -> WriteInbox:
        answer = _build_answer(
            self._ids,
            self._wall_clock_ms,
            message,
            UNDELIVERABLE,
            _undeliverable_body(reason, detail),
        )
        _, sender_agent = parse_address(message["from"])
        return WriteInbox(sender_agent, answer)

    def _finish(self, pending: _Pending, inbox_write: WriteInbox) -> list[Action]:
        del self._pending[pending.message["id"]]
        return [inbox_write] + self._release(pending)

    def _release(self, pending: _Pending) -> list[Action]:
        """Let the pair's next message go if this one was holding it up."""
        pair = self._pairs.get(pending.pair)
        if pair is None or pair.in_flight != pending.message["id"]:
            return []
        pair.in_flight = None
        return self._drain(pending.pair)

    def _drain(self, pair_key: tuple[str, str]) -> list[Action]:
        """Send queued messages in ID order until one is awaiting its PUBACK."""
        outbox_agent, target = pair_key
        pair = self._pairs[pair_key]
        target_device, target_agent = parse_address(target)
        actions: list[Action] = []
        while pair.in_flight is None and pair.queue:
            message_id = min(pair.queue)
            message = pair.queue.pop(message_id)
            actions.append(RemoveOutbox(outbox_agent, message_id))
            if not self._liveness.is_device_alive(target_device):
                actions.append(self._outcome(message, DEVICE_OFFLINE, "device not alive"))
            elif not self._liveness.has_agent(target_device, target_agent):
                actions.append(self._outcome(message, AGENT_NOT_FOUND, "agent not on its device"))
            else:
                self._pending[message_id] = _Pending(
                    message, pair_key, True, self._clock() + PUBACK_TIMEOUT_S
                )
                pair.in_flight = message_id
                topic = build_topic(MSG, target_device, target_agent)
                actions.append(Publish(topic, encode_payload(message), puback_for=message_id))
        if pair.in_flight is None:
            del self._pairs[pair_key]
        return actions
