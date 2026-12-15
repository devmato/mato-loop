import hashlib
import hmac
import json
import re
import socket
from contextlib import contextmanager
from secrets import token_hex, token_urlsafe
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from matoloop_relay import managed
from matoloop_relay.app import create_app
from matoloop_relay.cli import SOCKET
from matoloop_relay.config import PublicRelayConfig

ORIGIN = "https://relay.example.test"
CHAT = "https://chat.example.test"
CALLBACK = CHAT + "/api/mcp/oauth/callback"
PAIR = "/manage/v1/pair"
CONFIRM = PAIR + "/confirm"
STATUS = "/manage/v1/status"
CONFIG = "/manage/v1/config"
METADATA = "/mcp/oauth/client-metadata"
QUEUE = "/webhook-relay/v1/deliveries"


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


@pytest.fixture
def public(tmp_path):
    return PublicRelayConfig(managed_dir=tmp_path, public_url=ORIGIN)


@contextmanager
def console(directory, command="pair"):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(3)
        sock.connect(str(directory / "relay-state" / SOCKET))
        sock.sendall((command + "\n").encode())
        with sock.makefile("r") as stream:
            yield lambda: json.loads(stream.readline())


def challenge(read):
    prompt = read()["message"]
    code = re.search(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", prompt).group()
    return {"code": code, "token": token_hex(32)}


def pair(client, directory):
    with console(directory) as read:
        credentials = challenge(read)
        response = client.post(PAIR, json=credentials)
        assert response.status_code == 200 and read()["ok"] is None
        assert client.put(CONFIRM, headers=bearer(credentials["token"])).status_code == 204
        assert read()["ok"] is True
        assert response.json()["publicUrl"] == ORIGIN and response.json()["version"]
        return credentials


def test_short_codes_expire_rotate_and_lock_out(public, tmp_path, monkeypatch):
    now = 100.0
    monkeypatch.setattr(managed, "monotonic", lambda: now)
    with TestClient(create_app(public=public)) as client:
        with console(tmp_path) as first:
            old = challenge(first)
            with console(tmp_path) as second:
                current = challenge(second)
                assert not first()["ok"]
                for _ in range(5):
                    assert client.post(PAIR, json=old).status_code == 401
                assert not second()["ok"]
                assert client.post(PAIR, json=current).status_code == 401
        with console(tmp_path) as read:
            expired = challenge(read)
            now += 600
            assert client.post(PAIR, json=expired).status_code == 401
            assert not read()["ok"]
        pair(client, tmp_path)
        with console(tmp_path) as read:
            assert not read()["ok"]


def test_one_owner_across_restarts_and_authenticated_metadata(public, tmp_path):
    snapshot = {"callbackUrl": CALLBACK, "teams": None, "webhooksEnabled": False, "routes": []}
    with TestClient(create_app(public=public)) as client:
        assert client.get(METADATA).status_code == 404
        assert client.post(PAIR, json={"code": token_urlsafe(32), "token": token_hex(32)}).status_code == 401
        with console(tmp_path) as read:
            credentials = challenge(read)
            assert client.post(PAIR, json=credentials).status_code == 200
            assert read()["ok"] is None
            assert not (tmp_path / "pairing-code").exists()
            owner = bearer(credentials["token"])
            assert client.put(CONFIG, json=snapshot).status_code == 401
            assert client.put(CONFIG, json=snapshot, headers=bearer(token_hex(32))).status_code == 401
            assert client.put(CONFIG, json=snapshot, headers=owner).status_code == 204
            assert client.put(CONFIRM, headers=bearer(token_hex(32))).status_code == 401
            with console(tmp_path, "status") as status:
                assert "Bestätigung von MatoLoop ausstehend" in status()["message"]
            assert client.put(CONFIRM, headers=owner).status_code == 204
            assert read()["ok"] is True

    with TestClient(create_app(public=public)) as client:
        retry = client.post(PAIR, json=credentials)
        assert retry.status_code == 200
        assert retry.json() == client.get(STATUS, headers=owner).json()
        assert client.post(PAIR, json={**credentials, "token": token_hex(32)}).status_code == 401
        response = client.get(METADATA)
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["client_id"] == ORIGIN + METADATA
        assert response.json()["redirect_uris"] == [CALLBACK]
        assert client.delete(PAIR).status_code == 401
        assert client.delete(PAIR, headers=owner).status_code == 204
        assert client.get(METADATA).status_code == 404
        assert client.get(STATUS, headers=owner).status_code == 401
        assert client.post(PAIR, json=credentials).status_code == 401


def test_route_credentials_and_pending_events_are_revoked(public, tmp_path):
    routes = [
        {"route": f"hook-{uuid4().hex}", "auth": auth, "secret": token_urlsafe(32)}
        for auth in ("bearer", "hmac")
    ]
    snapshot = {"callbackUrl": None, "teams": None, "webhooksEnabled": True, "routes": routes}
    body = b'{"action":"opened"}'
    sender = bearer(routes[0]["secret"])
    signature = hmac.digest(routes[1]["secret"].encode(), body, "sha256").hex()
    signed = {"X-Hub-Signature-256": "sha256=" + signature}
    with TestClient(create_app(public=public)) as client:
        owner = bearer(pair(client, tmp_path)["token"])
        assert client.put(CONFIG, headers=owner, json=snapshot).status_code == 204
        bearer_path, hmac_path = ("/webhooks/" + r["route"] for r in routes)
        assert client.post(bearer_path, headers=owner, content=body).status_code == 401
        assert client.post(hmac_path, headers=signed, content=body + b" ").status_code == 401
        assert client.post(bearer_path, headers=sender, content=body).status_code == 202
        assert client.post(hmac_path, headers=signed, content=body).status_code == 202
        assert client.get(QUEUE, headers=sender).status_code == 401
        deliveries = client.get(QUEUE, headers=owner).json()
        assert [{k: v for k, v in event.items() if k != "id"} for event in deliveries] == [
            {"route": r["route"], "digest": hashlib.sha256(body).hexdigest(), "body": body.decode()}
            for r in routes
        ]
        assert client.post(bearer_path, headers=sender, content=body).json() == {"status": "queued"}
        retry = {**sender, "Idempotency-Key": str(uuid4())}
        client.post(bearer_path, headers=retry, content=body)
    with TestClient(create_app(public=public)) as client:
        pending = client.get(QUEUE, headers=owner).json()
        assert len(pending) == 4 and pending[:2] == deliveries
        event = pending[-1]
        assert client.delete(f"{QUEUE}/{event['route']}/{event['id']}", headers=owner).status_code == 204
        assert client.post(bearer_path, headers=retry, content=body).json() == {"status": "duplicate"}
        assert client.get(QUEUE, headers=owner).json() == pending[:-1]
        snapshot["routes"] = routes[1:]
        assert client.put(CONFIG, headers=owner, json=snapshot).status_code == 204
        assert client.post(bearer_path, headers=sender, content=body).status_code == 404
        assert [e["route"] for e in client.get(QUEUE, headers=owner).json()] == [routes[1]["route"]]
        with console(tmp_path, "status") as read:
            assert read()["message"] == f"{ORIGIN}\nLokal gekoppelt\nAktiv: Webhooks"
        with console(tmp_path, "unpair") as read:
            assert read()["ok"]
        assert client.get(QUEUE, headers=owner).status_code == 401
        new_owner = bearer(pair(client, tmp_path)["token"])
        assert client.get(QUEUE, headers=new_owner).json() == []


def test_managed_teams_has_separate_auth_and_spool(public, tmp_path):
    teams = {
        "appId": str(uuid4()), "tenantId": str(uuid4()), "matoloopUrl": CHAT,
        "clientSecret": token_urlsafe(32), "relayToken": token_urlsafe(32),
    }
    snapshot = {"callbackUrl": None, "teams": teams, "webhooksEnabled": False, "routes": []}
    status = "/relay/v1/status?include_pairing_origin=true"
    receiver = bearer(teams["relayToken"])
    with TestClient(create_app(public=public)) as client:
        owner = bearer(pair(client, tmp_path)["token"])
        assert client.get(status, headers=receiver).status_code == 404
        assert client.put(CONFIG, json=snapshot, headers=receiver).status_code == 401
        assert client.put(CONFIG, json=snapshot, headers=owner).status_code == 204
        assert client.get(status, headers=owner).status_code == 401
        assert client.post("/api/messages", json={}).status_code == 401
        result = client.get(status, headers=receiver).json()
        assert result["app_id"] == teams["appId"] and result["tenant_id"] == teams["tenantId"]
        assert result["pairing_origin"] == CHAT
        spool, = (tmp_path / "relay-state").glob("teams-*")
        teams["matoloopUrl"] = "https://new.example.test"
        assert client.put(CONFIG, json=snapshot, headers=owner).status_code == 204
        assert client.get(status, headers=receiver).json()["pairing_origin"] == teams["matoloopUrl"]
        assert spool.is_dir()
        teams["relayToken"] = token_urlsafe(32)
        assert client.put(CONFIG, json=snapshot, headers=owner).status_code == 204
        assert client.get(status, headers=receiver).status_code == 401
        receiver = bearer(teams["relayToken"])
    with TestClient(create_app(public=public)) as client:
        assert client.get(status, headers=receiver).status_code == 200
        assert spool.is_dir()
        assert client.delete(PAIR, headers=owner).status_code == 204
        assert client.get(status, headers=receiver).status_code == 404
        assert not spool.exists()
