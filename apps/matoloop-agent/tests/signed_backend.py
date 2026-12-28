import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from matoloop_agent.credentials import CredentialState
from matoloop_agent.platform import current_platform

KEY = Ed25519PrivateKey.generate()
PUBLIC_KEY = KEY.public_key().public_bytes_raw().hex()


def store_legacy(config, access_key):
    with current_platform().credential_store(config.data_dir) as store:
        store.save(
            CredentialState(
                version=1,
                backendUrl=config.backend_url,
                agentId=config.agent_id,
                accessKey=access_key,
                lastPairingTokenHash="a" * 64,
            )
        )


class Backend:
    def __init__(self, hello, key=KEY):
        self.hello = hello
        self.key = key
        self.sequence = 0

    def sign(self, message):
        payload = json.dumps(message, ensure_ascii=False)
        prefix = f"matoloop-agent-v2:{self.hello['agentId']}:{self.hello['nonce']}:{self.sequence}:"
        self.sequence += 1
        return self.key.sign((prefix + payload).encode()).hex() + ":" + payload

    def welcome(self):
        return self.sign(
            {
                "type": "welcome",
                "protocolVersion": 2,
                "agentId": self.hello["agentId"],
                "signingKey": self.key.public_key().public_bytes_raw().hex(),
            }
        )

    @classmethod
    async def connect(cls, socket):
        backend = cls(json.loads(await socket.recv()))
        await socket.send(backend.welcome())
        return backend
