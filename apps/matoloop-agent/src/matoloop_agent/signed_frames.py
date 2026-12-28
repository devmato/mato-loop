"""Verify backend frames in order, within a single agent connection."""

import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .protocol import Cancel, Hello, Request, Welcome, parse_inbound


def _split(frame: str | bytes) -> tuple[bytes, str]:
    if not isinstance(frame, str) or not re.match(r"[0-9a-f]{128}:", frame):
        raise ValueError("Invalid signed frame")
    return bytes.fromhex(frame[:128]), frame[129:]


class SignedFrames:
    def __init__(self, hello: Hello, frame: str | bytes) -> None:
        signature, payload = _split(frame)
        # Only the welcome must be parsed before verification to obtain the candidate key.
        welcome = parse_inbound(payload)
        if not isinstance(welcome, Welcome) or welcome.agent_id != hello.agent_id:
            raise ValueError("Invalid backend welcome")
        self._prefix = f"matoloop-agent-v2:{hello.agent_id}:{hello.nonce}:"
        self._sequence = 0
        self.signing_key = welcome.signing_key
        self._key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(self.signing_key))
        self._verify(signature, payload)

    def _verify(self, signature: bytes, payload: str) -> None:
        prefix = f"{self._prefix}{self._sequence}:".encode("ascii")
        try:
            self._key.verify(signature, prefix + payload.encode("utf-8"))
        except InvalidSignature:
            raise ValueError("Invalid backend signature") from None
        self._sequence += 1

    def receive(self, frame: str | bytes) -> Request | Cancel:
        signature, payload = _split(frame)
        self._verify(signature, payload)
        message = parse_inbound(payload)
        if isinstance(message, Welcome):
            raise ValueError("Unexpected backend welcome")
        return message
