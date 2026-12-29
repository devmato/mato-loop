import asyncio
import base64
import hashlib
from uuid import uuid4

import pytest

from mato_loop_backend.execution.relay import relays
from mato_loop_backend.execution.transfers import MAX_TRANSFER_BYTES, TransferError


def _header(data: bytes) -> str:
    return "sha-256=" + base64.b64encode(hashlib.sha256(data).digest()).decode()


async def _body(data: bytes):
    yield data
    yield b""


async def _stalled():
    await asyncio.Event().wait()
    yield b"x"


async def test_grants_require_the_right_agent_direction_and_token_once() -> None:
    source, destination = uuid4(), uuid4()
    with relays.open(source, destination, 0) as relay:
        for grant, owner, direction in (
            (relay.upload, source, "upload"),
            (relay.download, destination, "download"),
        ):
            ticket, token = grant.ticket_id, grant.token
            other = destination if owner == source else source
            wrong_direction = "download" if direction == "upload" else "upload"
            with pytest.raises(TransferError, match="invalidTicket"):
                relays.claim(ticket, token, direction, owner_id=other)
            with pytest.raises(TransferError, match="invalidTicket"):
                relays.claim(ticket, "wrong", direction, owner_id=owner)
            with pytest.raises(TransferError, match="invalidTicket"):
                relays.claim(ticket, token, wrong_direction, owner_id=owner)
            assert relays.contains(ticket)
            assert relays.claim(ticket, token, direction, owner_id=owner) is relay
            with pytest.raises(TransferError, match="invalidTicket"):
                relays.claim(ticket, token, direction, owner_id=owner)
            if direction == "upload":
                await relay.receive(_body(b""), content_length=0, digest_header=_header(b""))
        assert [part async for part in relay.stream()] == []


@pytest.mark.parametrize("valid", [True, False])
async def test_stream_starts_before_eof_but_cannot_complete_without_validation(valid) -> None:
    eof = asyncio.Event()

    async def body():
        yield b"abc"
        await eof.wait()
        yield b""

    expected = b"abc" if valid else b"abd"
    async with asyncio.timeout(2):
        with relays.open(uuid4(), uuid4(), 3) as relay:
            upload = asyncio.create_task(
                relay.receive(body(), content_length=3, digest_header=_header(expected))
            )
            assert await relay.digest() == hashlib.sha256(expected).hexdigest()
            assert relay.digest_header == _header(expected)
            stream = relay.stream()
            assert await anext(stream) == b"ab"
            last = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
            assert not last.done()
            eof.set()
            if valid:
                await upload
                assert await last == b"c"
                assert await anext(stream, None) is None
            else:
                for task in (upload, last):
                    with pytest.raises(TransferError, match="invalidContent"):
                        await task


@pytest.mark.parametrize(
    ("length", "header", "body"),
    [
        (2, _header(b"a"), b"a"),
        (1, "sha-256=YQ==", b"a"),
        (1, _header(b""), b""),
        (1, _header(b"ab"), b"ab"),
    ],
)
async def test_invalid_headers_and_size_wake_waiters(length, header, body) -> None:
    async with asyncio.timeout(2):
        with relays.open(uuid4(), uuid4(), 1) as relay:
            with pytest.raises(TransferError, match="invalidContent"):
                await relay.receive(_body(body), content_length=length, digest_header=header)
            with pytest.raises(TransferError, match="invalidContent"):
                await relay.digest()


async def test_large_transfer_backpressure_and_early_download_close() -> None:
    drained = False

    async def body():
        nonlocal drained
        yield bytes(9 * 1024 * 1024)
        drained = True

    async with asyncio.timeout(2):
        with relays.open(uuid4(), uuid4(), MAX_TRANSFER_BYTES + 1) as relay:
            upload = asyncio.create_task(
                relay.receive(body(), content_length=relay.size, digest_header=_header(b""))
            )
            await relay.digest()
            stream = relay.stream()
            assert await anext(stream)
            assert not drained
            await stream.aclose()
            with pytest.raises(TransferError, match="invalidContent"):
                await upload


async def test_context_exit_revokes_both_grants_and_interrupts_stalled_body() -> None:
    async with asyncio.timeout(2):
        with relays.open(uuid4(), uuid4(), 1) as relay:
            upload = asyncio.create_task(
                relay.receive(_stalled(), content_length=1, digest_header=_header(b"x"))
            )
            await relay.digest()
        assert not relays.contains(relay.upload.ticket_id)
        assert not relays.contains(relay.download.ticket_id)
        with pytest.raises(TransferError, match="invalidTicket"):
            await upload


@pytest.mark.parametrize("cancel", [True, False])
async def test_cancelled_or_idle_upload_interrupts_download(monkeypatch, cancel) -> None:
    monkeypatch.setattr("mato_loop_backend.execution.relay._IDLE_SECONDS", 0.05)
    async with asyncio.timeout(2):
        with relays.open(uuid4(), uuid4(), 1) as relay:
            upload = asyncio.create_task(
                relay.receive(_stalled(), content_length=1, digest_header=_header(b"x"))
            )
            await relay.digest()
            if cancel:
                upload.cancel()
            with pytest.raises(TransferError, match="invalidContent" if cancel else "expired"):
                await anext(relay.stream())
            with pytest.raises(asyncio.CancelledError if cancel else TransferError):
                await upload
