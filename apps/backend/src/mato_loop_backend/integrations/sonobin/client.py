from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, BinaryIO
from urllib.parse import parse_qs, urlsplit

import httpx

from mato_loop_backend.integrations.mcp.client import McpClientError


def _hide_ticket_url(record: logging.LogRecord) -> bool:
    # httpx logs URLs at INFO; a media ticket is a credential.
    return not any(
        isinstance(value, httpx.URL) and value.path.rpartition("/api/stream/asset/")[1]
        and b"ticket=" in value.query
        for value in (record.args if isinstance(record.args, tuple) else ())
    )


logging.getLogger("httpx").addFilter(_hide_ticket_url)


def download_ticket(payload: dict[str, Any], asset_id: int) -> str:
    try:
        data = payload.get("structuredContent")
        if data is None:
            blocks = payload["content"]
            if len(blocks) != 1 or blocks[0]["type"] != "text":
                raise ValueError
            data = json.loads(blocks[0]["text"])
        if type(data["asset_id"]) is not int or data["asset_id"] != asset_id:
            raise ValueError
        url = urlsplit(data["url"])
        if not url.path.endswith(f"/api/stream/asset/{asset_id}"):
            raise ValueError
        ticket, = parse_qs(url.query, strict_parsing=True, max_num_fields=4)["ticket"]
        if not ticket or len(ticket) > 4096:
            raise ValueError
        return ticket
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise McpClientError("integration.invalidResponse") from None


async def download_asset(
    base_url: str, asset_id: int, ticket: str, destination: BinaryIO, limit: int,
) -> None:
    # Use the configured server and asset ID, never a remote URL or redirect target.
    url = f"{base_url}/api/stream/asset/{asset_id}"
    try:
        async with (
            asyncio.timeout(120),
            httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), trust_env=False) as client,
            client.stream(
                "GET", url, params={"ticket": ticket}, headers={"Accept-Encoding": "identity"},
                follow_redirects=False,
            ) as response,
        ):
            if response.status_code != 200:
                raise McpClientError({
                    401: "integration.authenticationFailed",
                    403: "integration.permissionDenied",
                    404: "integration.remoteNotFound",
                }.get(response.status_code, "integration.requestFailed"))
            if (not response.headers.get("content-type", "").lower().startswith("audio/")
                    or response.headers.get("content-encoding", "identity").lower() != "identity"):
                raise McpClientError("integration.invalidResponse")
            length = response.headers.get("content-length", "")
            if length.isascii() and length.isdecimal() and int(length) > limit:
                raise McpClientError("file.tooLarge")
            size = 0
            async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                size += len(chunk)
                if size > limit:
                    raise McpClientError("file.tooLarge")
                destination.write(chunk)
            if not size:
                raise McpClientError("integration.invalidResponse")
    except (httpx.HTTPError, TimeoutError):
        raise McpClientError("integration.requestFailed") from None
