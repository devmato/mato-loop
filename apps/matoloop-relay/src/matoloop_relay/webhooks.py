import hashlib
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from matoloop_relay_protocol.webhooks import (
    DELIVERY_ID,
    ROUTE,
    authenticated,
    delivery_id,
    parse_payload,
    read_body,
)

TTL = 24 * 60 * 60


def initialize_queue(database: Path) -> None:
    with closing(sqlite3.connect(database)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS deliveries (
            route TEXT NOT NULL, id TEXT NOT NULL, digest TEXT NOT NULL,
            body TEXT, expires INTEGER NOT NULL, PRIMARY KEY (route, id)
        )""")


def install_queue(
    app: FastAPI, database: Path, lookup: Callable[[str], tuple[str, bytes, object]],
    authorize: Callable[[Request], None],
) -> None:
    @app.post("/webhooks/{route}", status_code=202)
    async def receive(route: str, request: Request):
        if not ROUTE.fullmatch(route):
            raise HTTPException(404)
        auth, key, generation = lookup(route)
        try:
            body = await read_body(request.stream())
        except TimeoutError:
            raise HTTPException(408) from None
        except ValueError:
            raise HTTPException(413) from None
        # A slow sender must not cross a disable/re-enable or re-pair boundary.
        if lookup(route)[2] is not generation:
            raise HTTPException(409)
        if not authenticated(auth, key, request.headers, body):
            raise HTTPException(401)
        try:
            parse_payload(body)
        except (ValueError, RecursionError):
            raise HTTPException(400) from None
        identifier = delivery_id(request.headers)
        digest = hashlib.sha256(body).hexdigest()
        now = int(time.time())
        with closing(sqlite3.connect(database, isolation_level="IMMEDIATE")) as db, db:
            db.execute("DELETE FROM deliveries WHERE expires <= ?", (now,))
            if db.execute(
                "SELECT 1 FROM deliveries WHERE route = ? AND id = ?", (route, identifier),
            ).fetchone():
                return {"status": "duplicate"}
            count, pending = db.execute("SELECT COUNT(*), COUNT(body) FROM deliveries").fetchone()
            if count >= 4096 or pending >= 256:
                raise HTTPException(503, headers={"Retry-After": "60"})
            db.execute("INSERT INTO deliveries VALUES (?, ?, ?, ?, ?)",
                       (route, identifier, digest, body.decode(), now + TTL))
        return {"status": "queued"}

    @app.get("/webhook-relay/v1/deliveries")
    async def deliveries(request: Request):
        authorize(request)
        with closing(sqlite3.connect(database)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("DELETE FROM deliveries WHERE expires <= ?", (int(time.time()),))
            rows = db.execute("""SELECT route, id, digest, body FROM deliveries
                WHERE body IS NOT NULL ORDER BY rowid LIMIT 8""").fetchall()
        return [dict(row) for row in rows]

    @app.delete("/webhook-relay/v1/deliveries/{route}/{identifier}", status_code=204)
    async def acknowledge(route: str, identifier: str, request: Request):
        authorize(request)
        if not ROUTE.fullmatch(route) or not DELIVERY_ID.fullmatch(identifier):
            raise HTTPException(404)
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE deliveries SET body = NULL WHERE route = ? AND id = ?", (route, identifier))
        return Response(status_code=204)
