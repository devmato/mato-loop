# New Docker Compose installations

Each directory is a complete stack for Docker Compose v2 or Arcane on Linux/amd64. Start with `matoloop`. No checkout, overrides, shared networks or named volumes are needed on the target host.

| Source | New project directory | Persistent paths relative to that directory |
| --- | --- | --- |
| [matoloop](matoloop/compose.yaml) | `/srv/stacks/matoloop` | `data/db`, `data/server`, `data/agent/provisioning`, optionally `data/agent/homes` and `data/embedding-cache` |
| [matoloop-agent](matoloop-agent/compose.yaml) | `/srv/stacks/matoloop-agent` | `data/state`, `data/workspace` on a separate computer |
| [matoloop-relay](matoloop-relay/compose.yaml) | `/srv/stacks/matoloop-relay` | `data` for the managed public relay |

**Not an upgrade or migration.** Do not replace an existing Compose file, `.env`, project name or mount layout. A new path can start an empty instance. Keep the existing database credentials, storage and image references; older tags may only exist under their original names. See [updates and rollback](../docs/user/aktualisierung.md).

## Prepare a project

1. Use a new private directory on the Docker host. Copy only the matching `compose.yaml` and `.env.example` from the chosen release, naming the latter `.env` (mode `0600`). In Arcane use the same project directory, Compose content and environment. Verify that `./data` resolves **on the Docker host** under that project and that the intended profiles are active. Never put runtime files or a rendered Compose configuration in Git.
2. Set `MATOLOOP_VERSION` to the same [published immutable date/SHA tag](../docs/ci-and-releases.md#published-artifacts) for every stack, not the example value, `latest` or `develop`. Replace example hostnames. Configure the relevant stack below **before** deploying it.
3. Check `docker compose config --quiet` and `docker compose config --services` in the project directory. Deploy in Arcane or run `docker compose pull`, `docker compose up -d` and `docker compose ps`. Use one manager per project. Check the [operations and backup guide](../docs/user/betrieb-und-datensicherung.md) before updating.

### Server

Set a unique random hexadecimal `POSTGRES_PASSWORD` before initialization; it is also part of a URL. Set `MATO_LOOP_PUBLIC_BASE_URL` to the HTTPS origin without a path. Terminate TLS at a reverse proxy with WebSocket upgrades and unbuffered SSE. The server uses secure cookies and publishes HTTP on host loopback port `10020` by default. For a separate proxy, configure `MATO_LOOP_HOST_ADDRESS` and `MATO_LOOP_HOST_PORT` as needed and restrict access to that proxy.

| Optional services | `COMPOSE_PROFILES` | `MATO_LOOP_EMBEDDING_ENABLED` |
| --- | --- | --- |
| None | empty | `false` |
| Bundled Agent | `agent` | `false` |
| Local CPU embeddings | `embeddings` | `true` |
| Both | `agent,embeddings` | `true` |

Set both values together. The server does not wait for the first model download. Stop an optional service while its profile is still active before disabling it. PostgreSQL and Infinity have no published ports.

### Bundled or standalone Agent

For the bundled Agent, enable **Administration > Computer > Integrierten Computer bereitstellen** after starting the `agent` profile. The launcher pairs each account automatically. [Integrated computers](../docs/computer-maintenance.md#integrated-computers) have separate Linux users but share network and resources. Use only in trusted groups. The health check monitors the launcher, **not** individual connections.

For a separate Agent, set `MATOLOOP_AGENT_BACKEND_URL` to the server's `wss://` endpoint. The standalone Agent runs as root. Both stacks disable Docker seccomp; limit mounts and network access. Never share state with another instance. After startup, [add a computer](../docs/user/computer-und-terminal.md#computer-einrichten) and run `docker compose exec matoloop-agent matoloop-agent pair` in the standalone project. Confirm the URL and enter the ID and one-time token interactively. Verify the connection in MatoLoop. Do not save the token in `.env`.

### Managed relay

Set `MATO_RELAY_PUBLIC_URL` to the public HTTPS origin, for example `https://relay.example.com`. No Teams variables are required. Before the first start, create the **new** data directory for container UID/GID `10001:10001` (adjust for user namespace mapping):

```sh
sudo install -d -m 0700 -o 10001 -g 10001 /srv/stacks/matoloop-relay/data
```

The relay writes to `/data` inside a read-only container. Protect this directory and its backups as secrets. Proxy HTTPS to HTTP on host loopback port `3978` by default (`MATO_RELAY_HOST_ADDRESS`, `MATO_RELAY_HOST_PORT` for a restricted private binding). Check `/health` locally. Keep proxy logs free of credentials and query strings.

In the running relay's interactive container console, run `matoloop-relay pair` (from the host: `docker compose exec relay matoloop-relay pair`). Keep the terminal open. Enter the HTTPS origin and code under **Administration > Relay**, select the features and connect. Never put the code in `.env`, chat or logs. See the [relay setup instructions](../docs/user/betrieb-und-datensicherung.md#separates-relay-bereitstellen).
