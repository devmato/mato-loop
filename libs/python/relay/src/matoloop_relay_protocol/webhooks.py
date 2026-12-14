"""Stateless validation shared by direct and relayed webhook ingress."""

import asyncio
import hashlib
import hmac
import json
import re
import secrets
from collections.abc import AsyncIterable, Mapping

MAX_BODY = 64 * 1024
ROUTE = re.compile(r"hook-[a-f0-9]{32}")
DELIVERY_ID = re.compile(r"[a-f0-9]{64}")


async def read_body(stream: AsyncIterable[bytes]) -> bytes:
    body = bytearray()
    async with asyncio.timeout(10):
        async for chunk in stream:
            if len(body) + len(chunk) > MAX_BODY:
                raise ValueError("Webhook body exceeds its limit")
            body.extend(chunk)
    return bytes(body)


def parse_payload(body: bytes) -> dict:
    if len(body) > MAX_BODY:
        raise ValueError("Webhook body exceeds its limit")
    value = json.loads(body.decode())
    if not isinstance(value, dict):
        raise ValueError("Webhook body must be an object")
    if b"\\u0000" in json.dumps(value, ensure_ascii=False, allow_nan=False).encode():
        raise ValueError("Webhook body contains a null character")
    return value


def authenticated(auth: str, key: bytes, headers: Mapping[str, str], body: bytes) -> bool:
    if auth == "bearer":
        return hmac.compare_digest(headers.get("authorization", "").encode(), b"Bearer " + key)
    signature = headers.get("x-hub-signature-256", "").removeprefix("sha256=")
    if not signature:
        signature = headers.get("x-forgejo-signature", "")
    return auth == "hmac" and hmac.compare_digest(
        signature.encode(), hmac.digest(key, body, "sha256").hex().encode(),
    )


def delivery_id(headers: Mapping[str, str]) -> str:
    """Only explicit sender IDs identify retries. Never deduplicate by payload."""
    for name in ("idempotency-key", "x-github-delivery", "x-forgejo-delivery", "x-gitea-delivery"):
        if value := headers.get(name, "").strip():
            return hashlib.sha256(f"{name}:{value}".encode()).hexdigest()
    return secrets.token_hex(32)
