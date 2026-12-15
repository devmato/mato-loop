# MatoLoop Relay

MatoLoop Relay is a standalone HTTPS service. It never runs models or tools and does
not proxy traffic to MatoLoop. Its Teams transport uses `microsoft-teams-apps` 2.2.1.
Follow the German [operator procedure](../../docs/user/kanaele.md#teams-verbinden)
for Microsoft registration, deployment, pairing, and verification. The published
image is `ghcr.io/devmato/mato-loop/matoloop-relay`; existing deployments can keep
using `ghcr.io/devmato/mato-loop/matoloop-teams-relay`.

## Deployment boundary

Run one Uvicorn worker and one replica per instance. The exclusive spool lock
rejects concurrent replicas sharing the same volume. Terminate HTTPS at a trusted
reverse proxy. Disable request-body and authorization-header logging, preserve
the `Authorization` header and rate-limit ingress. Only MatoLoop needs access to
`/manage/v1/`, `/webhook-relay/v1/` and `/relay/v1/`. No inbound connection to
MatoLoop is needed.

## Pair a managed relay

One MatoLoop instance controls OAuth metadata, webhook routes and Teams over
outbound HTTPS. Use the [standalone Compose project](../../deploy/matoloop-relay/compose.yaml)
and its [example environment](../../deploy/matoloop-relay/.env.example). Set the
public relay HTTPS origin and a published version as described in the
[installation guide](../../deploy/README.md#managed-relay). No overlay is needed.

1. Use a dedicated `./data` directory writable by UID 10001. Protect it and its
   backups: it contains the relay encryption key, encrypted configuration and
   queued events in plaintext. Setting `MATO_RELAY_MANAGED_DIR` selects
   managed mode instead of the static feature switches and secret files.
2. Run `matoloop-relay pair` in the running container's interactive console, or
   `docker compose exec relay matoloop-relay pair` on the host. Keep it open.
   Only the latest code works, for ten minutes or five failed attempts. Closing
   the command or restarting the relay invalidates a pending code. No code is
   issued at startup. Existing owners remain paired across upgrades.
3. In **Administration > Relay**, enter the HTTPS origin and code and select
   the features. `POST /api/relay/pair` accepts `publicUrl`, `code` and an optional
   `config` matching `PUT /api/relay/config` (`oauthEnabled`, `webhooksEnabled`,
   `teams`). MatoLoop calls `POST /manage/v1/pair` and then performs the same
   authenticated `GET /manage/v1/status` and `PUT /manage/v1/config` as the manual
   connection test. The relay reserves ownership when it accepts the code. Only
   after the local transaction commits does MatoLoop acknowledge terminal pairing
   with an authenticated `PUT /manage/v1/pair/confirm`. This only completes the
   waiting terminal; losing the acknowledgement does not undo the connection.
   Check MatoLoop first. If it has no saved connection, retry with the same code
   from the same instance. Only the matching management token can resume setup.
   Keep the terminal output private.

`matoloop-relay status` reports the local pairing and enabled features, not
network connectivity. The CLI uses a private Unix socket in `relay-state/`;
never proxy it or include it in a live file copy.

- **OAuth:** Set MatoLoop's browser-facing HTTPS base URL before enabling this
  feature. The relay publishes its callback URL at `/mcp/oauth/client-metadata`;
  only metadata is public, not the callback handler. No static metadata URL is needed.
- **Webhooks:** Choose the relay as the automation's webhook source. Copy the
  generated route URL and per-route key to the sender on creation or rotation.
  See [sender authentication](#sender-authentication) below. Removing or changing
  a route drops its queued deliveries; disabling webhooks drops all of them.
- **Teams:** Supply `appId`, `tenantId` and `clientSecret`. MatoLoop generates a
  dedicated Teams token and uses the managed credential for the Teams channel.
  Channel permissions and user pairing are separate. Forward `/api/messages` to
  the relay. The spool survives changes to the browser origin or secrets. Disabling
  Teams or changing the Microsoft app or tenant discards pending transfers.

**Before unpairing**, drain pending work. MatoLoop's `DELETE /api/relay/pair`
calls `DELETE /manage/v1/pair`, revokes management access, removes public
metadata, clears webhook deliveries and deletes the Teams spool. It also removes
the paired webhook registrations in MatoLoop. If the owner is lost, run
`matoloop-relay unpair` and confirm `TRENNEN` to revoke access and discard queued
work on the relay only. Use `matoloop-relay pair` to issue a fresh code.
If the relay is permanently unreachable, the explicit
`?localOnly=true` option removes only the local configuration. Block public access,
revoke credentials and retire the remote data separately; remote ingress, stored
credentials and queued events are not revoked by a local removal.

## Static Teams deployment

Without `MATO_RELAY_MANAGED_DIR`, Microsoft credentials are secret files;
the private Teams API has its own independent random bearer token.
The [explicit deployment template](compose.yaml) builds from this checkout,
runs as UID/GID 10001, mounts a persistent spool, and binds only loopback.
It is not part of either MatoLoop production stack.

Set `MATO_TEAMS_APP_ID`, `MATO_TEAMS_TENANT_ID`,
`MATO_TEAMS_SECRET_DIRECTORY` (absolute directory containing `client-secret` and
`relay-token`), and optionally `MATO_TEAMS_HOST_PORT`. Set
`MATO_TEAMS_MATOLOOP_URL` to the browser-facing MatoLoop HTTPS origin to add a
pairing button to both the installation welcome card and unpaired-message
replies. This does not require making MatoLoop publicly reachable. The relay
keeps welcome jobs and receipts for up to 24 hours in a separate, bounded
queue on the spool volume, outside the chat spool quota. It retries only
explicit throttling responses; ambiguous send outcomes are not replayed.
Secret files must be
readable by container UID 10001 but not unrelated host users. Keep this
directory outside the checkout. The relay token must have at least 43
characters; generate at least 32 cryptographically random bytes.

```bash
# Deployment only; development uses scripts/dev.sh instead.
docker compose -f apps/matoloop-relay/compose.yaml up -d --build
```

Proxy HTTPS requests to the loopback port, allow 25-second long polls with a
timeout above 40 seconds, and permit bodies up to 20 MiB. Disable request-body
and authorization-header logging. Keep Microsoft callbacks on `/api/messages`;
do not disable SDK JWT authentication. This first version supports commercial
Microsoft 365 tenants, not sovereign clouds.

For Portainer Docker Standalone with Nginx Proxy Manager on the same host, use
[compose.portainer.yaml](compose.portainer.yaml) instead. Select a matching
[published image or local archive](../../docs/user/kanaele.md) with
`MATO_TEAMS_RELAY_IMAGE`. The template joins the existing
`npm_access` network as `matoloop-teams-relay`, exposing port 3978 internally
without publishing a host port. Only trusted containers should share this
network. The secret directory is a read-only host bind mount and must already
exist; its default is `/opt/matoloop-teams-relay/secrets`.

## MCP OAuth client metadata

For a managed relay, enable OAuth in MatoLoop. For an existing static Teams
relay, set these variables instead:

- `MATO_RELAY_OAUTH_PUBLIC_ORIGIN=https://relay.example.com`
- `MATO_RELAY_OAUTH_CALLBACK_URL=https://matoloop.example.com/api/mcp/oauth/callback`

Expose `GET /mcp/oauth/client-metadata` on the relay's HTTPS origin without
authentication. Set `MATO_LOOP_MCP_OAUTH_CLIENT_METADATA_URL` on the MatoLoop
backend to `https://relay.example.com/mcp/oauth/client-metadata`. Set MatoLoop's
public base URL to the browser-facing HTTPS origin that matches the callback
exactly. The OAuth provider must reach the relay; only the browser needs to
reach the MatoLoop callback. The relay never handles authorization codes or
tokens. The provider must support URL-based client IDs and accept the configured
callback, whose URL is part of the public document. If the provider requires the
same origin for both URLs, use a browser-facing hostname with split DNS: resolve
it externally to the relay (only the metadata path) and internally to MatoLoop.
Explicitly registered OAuth client IDs are unaffected.

## Automation webhooks

Configure the webhook in the saved automation. Local senders use MatoLoop's
`/api/webhooks/{route}` directly. For external senders, enable webhooks on the
paired relay and forward `/webhooks/` to it. Only MatoLoop needs access to the
private polling and acknowledgement API under `/webhook-relay/v1/`.

### Sender authentication

POST a UTF-8 JSON object (up to 64 KiB) to the generated URL. For HMAC routes,
compute HMAC-SHA256 over the raw body and send `X-Hub-Signature-256` (`sha256=`
followed by lowercase hex) or `X-Forgejo-Signature` (lowercase hex). For managed
bearer routes, send `Authorization: Bearer <route-key>` instead.

The relay holds up to 256 pending events for 24 hours and accepts only known,
authenticated routes. Keep the spool private: it contains event bodies until MatoLoop
acknowledges them or the next queue access removes expired entries. Use ingress
rate limits and keep request-body and authorization logging disabled. The backend
fetches events outbound and acknowledges only after
admission or a deliberate filter/disabled decision.

Use a unique `Idempotency-Key` per event and reuse it for retries. The first
non-empty header in this order selects the delivery ID: `Idempotency-Key`,
`X-GitHub-Delivery`, `X-Forgejo-Delivery`, `X-Gitea-Delivery`. Without one, each
POST is a separate event. The relay persists the ID across polls until expiry;
MatoLoop deduplicates per route while the run exists. The body checksum checks
integrity, not identity. These headers are not covered by body-only HMAC and
are not replay protection. Protect the entire request in transit and in logs.
Payloads are untrusted data; tasks and permissions come from the saved automation.

## Wire contract

`libs/python/relay` contains the version-1 Pydantic contract shared with
the backend. All `/relay/v1` routes require a bearer token over verified TLS:

| Route | Meaning |
| --- | --- |
| `GET /status` | Protocol version, configured tenant/app, receiver readiness |
| `GET /events?receiver=<uuid>` | Up to 20 events, 25-second long poll; renew 40-second receiver lease |
| `POST /receipts` | Committed admission or rejection for an event/generation |
| `POST /deliveries` | Idempotent text/card/image/file-offer delivery |
| `GET /deliveries/{id}` | Persistent receipt; missing receipt is not proof of non-delivery |
| `POST /deliveries/{id}/accept` | Backend authorization of an already accepted file offer |
| `PUT /blobs/{id}?operation=<uuid>` | Upload temporary bytes bound to an outgoing delivery |
| `GET /blobs/{id}?operation=<uuid>` | Download bytes bound to the admitted incoming event |

Table paths are relative to `/relay/v1`. `/health` is public and contains no
configuration. `/api/messages` uses Microsoft SDK authentication instead of the
private bearer credential.

Identity includes configured tenant/app UUIDs, the verified Entra user object
UUID, and an opaque personal-conversation ID. Display names never grant access.
Stable UUIDs deduplicate handoffs and output parts. A backend-committed inbox
is authoritative; the relay acknowledgement alone does not start a run.

The receiver lease is process-local and fenced by a generation UUID. New
messages are rejected while offline. Handoffs expire after 30 seconds; after a
disconnect or restart, only previously committed backend admissions reconcile.
They never become newly executable offline work.

Sending is recorded before the Microsoft effect. A timeout or crash leaves an
unknown outcome; neither side blindly resends it. File offers remain pending
until decline, expiry, or upload completion. Consent does not itself authorize
an upload: the backend rechecks the owner, active configuration and pairing
before calling `/accept`. Declining one file offer does not cancel other offers
from the same reply. Sending/uploading after a crash becomes unknown.
Teams delivery is not exactly-once.

## Limits, privacy, and recovery

- The spool defaults to 256 MiB and 2,000 records. Capacity failure rejects work
  explicitly. At most eight HTTP operations and 100 requests per second are
  admitted, with bounded request bodies; upstream rate controls are still
  recommended.
- JSON bodies are limited to 2 MiB. Individual files and combined inbound
  attachments are limited to 20 MiB; MatoLoop may impose smaller limits.
- Temporary file bytes expire after 30 minutes. Minimal receipts expire after
  24 hours. Trusted conversation metadata expires after 30 days.
- Acknowledged event content is discarded. Delivered message payloads and
  completed upload URLs are discarded; pending transfer payloads expire.
  Cleanup runs periodically and on access, including crash-orphan cleanup.
- Inline PNG/JPEG/non-animated GIF images use embedded bytes, at most 1,000,000
  bytes and 1024×1024 pixels. Other images use file consent. No public image
  hosting is introduced.
- Only validated Microsoft commercial-cloud service, attachment and upload
  hosts are contacted, without redirects. Message text/HTML is never treated
  as a download URL.

Microsoft and the relay can read transferred content. The relay is a trusted
gateway: compromise of its instance credential or host permits forged channel
input, not just message observation. Existing tool policies still apply but
cannot attest the human behind compromised transport.

Preserve the spool across container replacement. Do not copy it or credentials
between instances. A lost spool cannot safely prove that a prior send did not
happen; inspect Teams and use the canonical MatoLoop session. There is no
automatic recovery by re-executing a model request.

For static Teams, rotate the Microsoft client secret by replacing its file and restarting
the relay. To rotate the relay token, replace that file, restart the relay,
and explicitly save the new token in MatoLoop. Changing the static relay
URL, token or Microsoft IDs invalidates personal pairings and pending deliveries;
users must pair again.
Deleting the spool destroys receipts and pending file offers, not MatoLoop's
canonical sessions.

## Pilot rollout and recovery

- Use a separate production Entra registration, Azure Bot, relay bearer token,
  spool volume, and HTTPS hostname. Mount the secrets read-only as in
  [the Portainer example](compose.portainer.yaml); do not use the test stack's
  environment-variable substitution. Restrict access to the spool and its
  backups because it can hold message content and files.
- Build the backend, relay, and tenant-specific app package from the same
  reviewed commit. Record the backend and relay image digests, app package
  version and checksum, and database revision. An image archive can be
  imported into Portainer without publishing it to a registry.
- Use **Gespeicherte Verbindung testen** in MatoLoop to check both relay
  connectivity and receiver readiness. Public `/health` alone does not
  confirm that MatoLoop can receive requests. For delivery failures, review
  the backend's `Teams delivery failed` log and the affected user's MatoLoop
  notification rather than replaying failed requests. External alerting is
  optional.
- Before widening access, verify pairing and unlinking, command menu and chat
  switching, requests and approvals, file uploads and downloads, and
  ordinary replies with streaming on and off. Repeat with MatoLoop offline
  and with a relay restart during a reply. Check that the canonical response
  is available in MatoLoop and an uncertain delivery is not blindly retried.
- If only streaming fails, disable **Live-Antworten in Teams** in the relay
  settings; this preserves pairings. For a relay rollback, stop the current
  container and start the previous pinned image with the same secrets and
  spool volume, only if the previous image supports the current spool and
  protocol. Recheck the receiver lease and send a fresh test message. Replacing
  the spool with an older snapshot loses delivery receipts newer than the
  snapshot; do not resume processing as if those sends had never occurred.
  For a backend rollback, follow the database and application-data backup
  procedure in [CI and Releases](../../docs/ci-and-releases.md).

## Development

```bash
./scripts/dev.sh check relay
./scripts/dev.sh test relay
./scripts/dev.sh teams-package --help
```

The opt-in development service uses worktree-owned `app_data/teams/`, never
the download cache, for secrets and spool data. See the
[development guide](../../docs/development.md#relay) for local setup.
Real Microsoft acceptance still requires an authorized tenant, app installation,
valid credentials, and publicly reachable relay TLS; unit tests do not establish it.
