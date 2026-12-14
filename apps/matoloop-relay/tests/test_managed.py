import hashlib
import hmac
from secrets import token_hex, token_urlsafe
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from matoloop_relay.app import create_app
from matoloop_relay.config import PublicRelayConfig

ORIGIN = "https://relay.example.test"
CHAT = "https://chat.example.test"
CALLBACK = CHAT + "/api/mcp/oauth/callback"
PAIR = "/manage/v1/pair"
STATUS = "/manage/v1/status"
CONFIG = "/manage/v1/config"
METADATA = "/mcp/oauth/client-metadata"
QUEUE = "/webhook-relay/v1/deliveries"


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


@pytest.fixture
def public(tmp_path):
    return PublicRelayConfig(managed_dir=tmp_path, public_url=ORIGIN)


def pair(client, directory):
    code = (directory / "pairing-code").read_text().strip()
    credentials = {"code": code, "token": token_hex(32)}
    response = client.post(PAIR, json=credentials)
    assert response.status_code == 200
    assert response.json()["publicUrl"] == ORIGIN and response.json()["version"]
    return credentials


def test_one_owner_across_restarts_and_authenticated_metadata(public, tmp_path):
    snapshot = {"callbackUrl": CALLBACK, "teams": None, "webhooksEnabled": False, "routes": []}
    with TestClient(create_app(public=public)) as client:
        assert client.get(METADATA).status_code == 404
        assert client.post(PAIR, json={"code": token_urlsafe(32), "token": token_hex(32)}).status_code == 401
        credentials = pair(client, tmp_path)
        assert not (tmp_path / "pairing-code").exists()
        owner = bearer(credentials["token"])
        assert client.put(CONFIG, json=snapshot).status_code == 401
        assert client.put(CONFIG, json=snapshot, headers=bearer(token_hex(32))).status_code == 401
        assert client.put(CONFIG, json=snapshot, headers=owner).status_code == 204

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
        assert client.delete(PAIR, headers=owner).status_code == 204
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
