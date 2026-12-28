from __future__ import annotations

from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.key_files import load_key_file


def signing_key() -> Ed25519PrivateKey:
    path = get_runtime_config().secrets_dir / "signing.key"
    raw = load_key_file(path, lambda: Ed25519PrivateKey.generate().private_bytes_raw())
    return Ed25519PrivateKey.from_private_bytes(raw)


class AgentSigner:
    """One ordered WebSocket stream, starting with welcome at sequence zero."""

    def __init__(self, agent_id: UUID, nonce: str) -> None:
        self._key = signing_key()
        self.public_key = self._key.public_key().public_bytes_raw().hex()
        self._prefix = f"matoloop-agent-v2:{agent_id}:{nonce}:"
        self._sequence = 0

    def frame(self, payload: str) -> str:
        data = f"{self._prefix}{self._sequence}:{payload}".encode()
        signature = self._key.sign(data)
        self._sequence += 1
        return f"{signature.hex()}:{payload}"
