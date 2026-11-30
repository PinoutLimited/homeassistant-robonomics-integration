"""Authenticates commands that arrive over libp2p (/call) or launch.

Pure module: no Home Assistant imports, so it is unit-tested on its own.

A command is accepted only if all of these hold:
  1. it is a NaCl box (never plaintext JSON);
  2. it opens with the claimed sender's public key, which proves the sender holds that key;
  3. the sender is in the RWS devices list of the subscription;
  4. the boxed body is version 2 with a timestamp within WINDOW_S of now;
  5. its nonce has not been seen within the window (replay).
"""

from __future__ import annotations

import json
import time
import typing as tp

WINDOW_S = 60


class Rejected(Exception):
    """The command was refused; str(e) is the reason that goes to the log."""


class Command(tp.NamedTuple):
    sender: str
    platform: str
    name: str
    entity_id: str
    params: dict | None


class CommandGuard:
    def __init__(self, window_s: int = WINDOW_S, clock: tp.Callable[[], float] = time.time) -> None:
        self._window = window_s
        self._clock = clock
        self._seen: dict[str, float] = {}

    def check(
        self,
        message: tp.Any,
        devices: tp.Collection[str],
        open_box: tp.Callable[[str, str], str],
    ) -> Command:
        """`message` is the decoded /call payload; `open_box(hex, sender)` returns plaintext or raises."""
        if not isinstance(message, dict) or not isinstance(message.get("sender"), str) or not isinstance(message.get("data"), str):
            raise Rejected("not an encrypted command: expected {sender, data}")
        sender = message["sender"]
        if sender not in devices:
            raise Rejected(f"sender {sender} is not a device of the subscription")
        try:
            body = json.loads(open_box(message["data"], sender))
        except Exception as e:  # wrong key, tampered box, garbage
            raise Rejected(f"box does not open for sender {sender}: {type(e).__name__}") from None
        return self._accept(sender, body)

    def _accept(self, sender: str, body: tp.Any) -> Command:
        if not isinstance(body, dict) or body.get("v") != 2:
            raise Rejected("unversioned command; only v2 is accepted")
        ts, nonce = body.get("ts"), body.get("nonce")
        if not isinstance(ts, (int, float)) or not isinstance(nonce, str) or len(nonce) < 16:
            raise Rejected("v2 command without ts/nonce")
        now = self._clock()
        if abs(now - ts) > self._window:
            raise Rejected(f"stale command: ts {ts}, now {int(now)}")
        self._seen = {k: t for k, t in self._seen.items() if now - t <= self._window}
        key = f"{sender}:{nonce}"
        if key in self._seen:
            raise Rejected("replayed command")
        params = body.get("params")
        if not isinstance(body.get("platform"), str) or not isinstance(body.get("name"), str) or not isinstance(params, dict) or not isinstance(params.get("entity_id"), str):
            raise Rejected("malformed command body")
        self._seen[key] = now
        rest = {k: v for k, v in params.items() if k != "entity_id"}
        return Command(sender, body["platform"], body["name"], params["entity_id"], rest or None)
