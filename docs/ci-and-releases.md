# CI and Releases

GitHub is the primary host at [devmato/mato-loop](https://github.com/devmato/mato-loop). GitHub Actions verifies MatoLoop and publishes GHCR images and GitHub releases. Forgejo remains a Git pull mirror with Actions disabled. Both `.github/workflows` and `.forgejo/workflows` stay in the repository; Forgejo workflows remain usable if it is the primary host. CI does not deploy MatoLoop, update a server, touch deployment storage, or perform Docker garbage collection on runners.

## Published Artifacts

GitHub Actions publishes three OCI builds under these primary names:

```text
ghcr.io/devmato/mato-loop/matoloop-server
ghcr.io/devmato/mato-loop/matoloop-agent
ghcr.io/devmato/mato-loop/matoloop-relay
```

For existing deployments, `mato-loop` and `matoloop-teams-relay` remain publication aliases of `matoloop-server` and `matoloop-relay`, respectively. Each pair uses the same build and tag policy. Historic tags are not copied to the new names.

All images currently target `linux/amd64` only. Every source version uses `YYYY-MM-DD-<SHA8>`, derived from the commit date in UTC and its first eight SHA characters. The same commit has the same version on `develop` and `main`; local changes append `-dirty`. Native downloads use full component revisions, not a moving branch.

The tag policy deliberately limits mutable artifact storage:

| Source | Checks | Image build | Publish |
| --- | --- | --- | --- |
| Pull request | CI checks and tests | All three images | Never |
| Feature branch push | CI checks and tests | No | Never |
| `develop` push | CI checks and tests | All three images | Mutable `develop` and immutable date/SHA tag |
| `main` push | CI checks and tests | No | Never; release tags only |
| Date/SHA release tag | CI checks and tests | All three images | Immutable date/SHA tag and `latest` |
| Manual GitHub Release | Full checks, tests, and migration round trip | All three images | Immutable date/SHA tag and `latest` |
| Manual GitHub CI | Full checks, tests, migrations, and version validation | All three images | Never |

Fixed tags never move, but [develop retention](#develop-retention) limits their availability. The retained Forgejo workflows publish `matoloop-server` (also as `mato-loop`) and `matoloop-agent` to their configured `${CONTAINER_REGISTRY}/${CONTAINER_IMAGE_NAMESPACE}`. Forgejo registry retention remains an operator responsibility.

The verification path also includes migration and source-version jobs; "checks and tests" does not mean only unit tests. Manual CI dispatch builds without publication. Use tags only from successful publication runs.

Pull requests run the main CI checks and production-image builds, but registry login, publication, and release creation are disabled. Repository secrets must not be passed to pull request jobs. This applies to same-repository and fork pull requests.

## Desktop test packages

Run `./scripts/dev.sh test desktop` for the Node tests. This uses the frontend development image without installing dependencies or launching Electron. After changing `apps/desktop/package.json` dependencies, run `./scripts/dev.sh lock desktop` and review `package-lock.json`.

For macOS, `native/package.cjs` builds the universal notification module with Xcode's Clang and the build Node installation's Node-API headers before signing. Build on a Mac. Cross-packaging requires the matching Mac-built `native/notifications.node` in the build directory; do not commit generated binaries. Check permission prompts and delivery in the signed application, not an unsigned CI artifact.

**Native packages** (`desktop.yml`) builds the Agent through its setup scripts and verifies each archive without registering a service. Desktop runners use the same `npm run bundle` and `npm run dist` commands as local setup. Linux x64 smoke-tests sandboxed Electron under Xvfb.

- Accepted `develop` pushes require Linux x64 (Agent and AppImage/deb), Linux ARM64 (Agent only) and Windows x64 (Agent and NSIS). Neither native publication nor image publication waits for a macOS runner.
- Release tags and the manual **Release** workflow require those targets plus macOS ARM64 (Agent and DMG/ZIP).
- Relevant pull requests and manual **Native packages** runs build all targets as seven-day test artifacts only. They never publish.

Before a GitHub publication, `scripts/ci/components.py` compares each component's build inputs with the revisions in the last published ancestor. Include new packaging inputs there. Shared installer changes affect both native components; frontend changes affect both web and Desktop. The first publication creates a complete baseline. Subsequent runs build only missing native packages and retain the existing CI tests. PRs and local development need no release lookup.

Each `native-<backend SHA>` prerelease contains a JSON manifest pinning Agent, Desktop, web and a complete legacy pair. Its filename encodes those four SHAs in that order for retention. The server image carries the same manifest and stamps the PWA with its web target; the Agent image reports the Agent target even though OCI tags and labels still identify the deployment commit. A backend-only change needs no new native archive. Follow the links in the prerelease to reused downloads. The publisher checks referenced asset sets and verifies new package names, metadata and checksums before publishing images.

Stable promotion adds missing macOS files and checksums to the referenced `develop` sets, building each from its pinned source. Neither run replaces artifacts or the updater manifest. A complete set also satisfies a later `develop` retry. Investigate drafts and unexpected or partial asset sets before retrying publication.

Desktop packages use the commit count from full history as a build sequence. Only a higher build matching the instance's Desktop target can trigger an offer. Publication includes SHA-512 digests for the final NSIS and AppImage assets in the existing desktop JSON manifest. `electron-updater` uses this exact release, not a moving feed. The instance cannot specify download URLs. GitHub and HTTPS are the trust boundary: checksums are not independent signatures. There is no signing secret or unattended installation.

## Develop retention

After a successful `develop` publication, the existing GitHub CI job keeps stable releases permanently, plus **at least the newest 20 develop versions and every version published in the last seven days**. A revision kept for any of the five GHCR names or native downloads is kept for all of them. `latest`, `develop`, extra image tags and non-native Git tags protect their revisions. To pin an older deployment, maintain a separate Git tag such as `keep-office` on its exact commit **before** it expires. CI cannot discover external deployments.

Additionally, installed targets referenced by retained releases and still-published backend images protect their native downloads, including the legacy pair. This additional protection does not extend the lifetime of unrelated old image tags.

From a full, current `develop` checkout, preview candidates with `python3 scripts/ci/native-assets.py prune` using authenticated GitHub CLI access and Docker Buildx. Only the GitHub develop push job passes `--apply`. It rechecks Git refs, package versions and the native release, then removes up to three expired revisions per run, oldest first. It removes GHCR versions before the native prerelease and its `native-<SHA>` tag. Historical images without a native release must still match the full revision, source and version in their OCI labels. Ambiguous sets and untagged digests (potential child manifests) are not deleted.

The publishing repository needs **Admin** access to each GHCR package for deletion via `GITHUB_TOKEN`. A cleanup failure stops further deletes without invalidating the publication. Deletion across registries is not atomic. Inspect the failed step and rerun the preview before intervening; the next successful develop publication reevaluates remaining versions. No deployment, runner cache or local Docker storage is pruned by this step.

## Runner Requirements

GitHub CI uses GitHub-hosted `ubuntu-latest` runners, plus `windows-latest` for the `windows-agent` job. That job tests the native Windows runtime and browser, including setup, automation, authenticated streaming, file staging, and chat isolation. It gates publication alongside the Linux jobs. Linux native test jobs keep the same pinned toolchains and system packages as the Forgejo jobs. The migration job publishes its PostgreSQL service port and connects through `localhost`; Forgejo job containers use the `db` hostname.

The separate **macOS Agent** workflow uses `macos-15` for native ARM64 verification. It runs on pull requests that change the agent, the shared version library, the macOS installer, or the workflow itself, or manually under **Actions > macOS Agent**. Its results do not block main CI, image builds, or publication.

The GitHub Linux Agent tests run as root for device-node and ownership fixtures, matching the development container. CI creates the virtual environment in a temporary copy of the Agent and version library so the reset cleaner can start Python and import the Agent after dropping privileges without access to the private checkout.

The publication helper copies the caller's Docker `config.json` into a private temporary directory so existing runner authentication remains available; cleanup removes only the temporary copy. No personal Docker Hub token is required.

GitHub Actions pulls the migration database and the BuildKit builder directly from `mirror.gcr.io` before any build runs. When updating either image, verify that the mirror serves the upstream Docker Hub digest for `linux/amd64` and update the tag and index digest together. BuildKit also tries this mirror for Docker Hub base images, with Docker Hub as fallback on a cache miss.

The retained Forgejo jobs require a self-hosted Forgejo Runner registered with the `ubuntu-latest` label and running on `linux/amd64`. The runner needs:

- a Docker daemon available to job containers, commonly through `/var/run/docker.sock` or an isolated Docker service
- Bash, Python 3.11 or newer, Git, and permission to install the checked toolchains and system packages
- permission to build, tag, inspect, and push OCI images
- outbound access to Forgejo, GitHub, Node.js, PyPI, Yarn/npm package sources, base-image registries, and the Forgejo container registry
- enough CPU, memory, and disk for the MatoLoop and MatoLoop Agent images to build concurrently
- a current Git client and normal TLS trust for the configured endpoints
- Forgejo Actions task-queue concurrency enabled so publication workflows with the same group are serialized
- an empty runner `[container].network` setting so the migration job can reach its `db` service by hostname

Docker socket access is effectively root access to the runner host. Pull request builds execute repository code and Dockerfiles even though they receive no secrets. Run untrusted pull requests only on ephemeral, isolated runners with no production mounts, credentials, internal-network privileges, or reusable trusted-job workspace. Do not colocate this runner with a MatoLoop production deployment.

Forgejo Runner does not own host Docker retention. Configure image, layer, BuildKit cache, container, and volume garbage collection outside the workflows and monitor disk use. Never solve runner pressure by mounting or pruning deployment Docker storage.

Each workflow uses its host's Actions cache for locked UV and Yarn package downloads. Yarn's global cache override is disabled so `YARN_CACHE_FOLDER` selects the persisted cache in CI and development containers. Cache misses only make dependency installation slower; they never skip `uv sync --frozen` or `yarn install --immutable`.

GitHub CI builds the three images in parallel after version validation, while tests run. Buildx reads a separate GitHub Actions layer cache per image. Only `develop` pushes export layers. Keep dependency and browser installation before the revision stamp so new commits can reuse those layers. BuildKit package-cache mounts remain local to the builder.

Only publication pushes transfer image archives between jobs. After every required check and image build passes, the publication job verifies artifact digests, loads all three images and checks their revision and version before any registry push. A failed-jobs rerun can reuse successful builds from the same run. After the one-day artifacts expire, use **Re-run all jobs** for **CI** to rebuild them. This does not apply to the separate manual **Release** workflow.

The backend test job uses a separate UV cache key for its development and documentation dependencies, distinct from the migration job's production-only install. It saves a new cache immediately after successful dependency installation, even if later checks or tests fail. Backend system and Python installation have separate steps so their timings remain visible; native system packages use `--no-install-recommends`, matching the backend images.

Backend and agent test jobs report their slowest tests using the test runners' built-in duration reporting. GitHub CI runs the default backend suite with up to four pytest-xdist workers. Reproduce it locally with `./scripts/dev.sh test backend -n logical --maxprocesses=4 --dist=worksteal --durations=20`. Keep test IDs and collection order deterministic across workers; use explicit IDs for randomized parameters. The ordinary local command stays serial.

Develop publication checks the current branch head before building and again before publishing; superseded revisions skip unnecessary image builds, and revisions superseded during a build skip publication.

Develop and release publication workflows share one serialized concurrency group without automatic cancellation: a release and develop push can reference the same immutable version. Superseded develop revisions still skip building or publishing through the branch-head checks. Other refs supersede older runs of that ref. Interrupted publication can leave an incomplete set of images; only use tags from successful runs. Retries reuse validated existing fixed images. Runs already queued with an older workflow retain its concurrency settings.

## Test Environment Parity

The backend, frontend, and agent test jobs run directly in the runner environment, not in the application images. System dependency changes must update both Dockerfiles and the corresponding CI installation. Webfetch's `curl_cffi` transport is installed from the backend Python lockfile; no separate browser binary is required.

After a Dockerfile change, run `./scripts/dev.sh compose build backend` (or the affected service) before validation: `dev.sh check` and `dev.sh test` reuse existing images. Bind-mounted source changes do not install new system dependencies.

For shared prompt, tool schema, settings default, and error contract changes, run the complete affected target test suite and update its expectations in the same change. Prefer focused behavior assertions over a digest of all prompt text and schemas; a digest also fails on unrelated, intentional wording changes and cannot explain which contract changed.

Passing the default suites does not imply all integration tests ran. Backend PostgreSQL tests need their explicit flags or environment variables, RAG tests use `./scripts/dev.sh test rag`, and additional agent browser scenarios require their documented opt-in environment. Native Windows tests skip on Linux. The agent's packaged OpenSCAD test also skips when OpenSCAD/Xvfb are absent; the native CI job does not install them. Review skip reasons separately from failures and report which opt-in checks actually ran.

### Test structure

Keep tests with the behavior they exercise. Approval-card interactions share one component suite; notification-center tests cover the notification UI. Reused backend setup lives in domain-specific `tests/*_helpers.py` modules, not in another test module. Prefer standard-library helpers such as `contextlib.nullcontext` to no-op session context classes; retain custom fakes when their lifecycle is itself under test.

Backend tests with incomplete database mocks explicitly request `mock_db_settings`; settings behavior is not patched automatically for the entire suite. Frontend component tests reuse `tests/quasar-options.js` for real Quasar components and directives. Supply required router context and mock only browser APIs unavailable in jsdom instead of suppressing Vue warnings.

Runtime tests that resolve default skills explicitly request `skill_library`, which publishes the bundled packages into a per-test temporary directory. They must pass with an empty `MATO_LOOP_DATA_DIR`, without relying on initialized development storage.

Keep compatibility cases only for a concrete supported boundary: persisted user data, supported upgrades, or active interfaces. Retire obsolete fixtures with their removed feature. A guard that rejects an obsolete pending approval is still a safety boundary, not an alternate execution path to preserve for its own sake.

## GitHub Configuration

Set `develop` as the default branch. Checks use `contents: read`; image publication gets `packages: write`, and release preparation/publication gets `contents: write`. All GitHub jobs use the automatic `GITHUB_TOKEN`, with no personal token, registry secrets, or publication toggle. For anonymous pulls, make each GHCR package public after its first publication.

For `matoloop-server` and `matoloop-relay`, the GHCR publication build produces a single `linux/amd64` manifest with the repository, revision and version labels. It omits BuildKit's separate provenance attestation so that an untagged manifest cannot create the package first. Compatibility names reuse the same build. If GHCR denies publication of an existing package, check **Package settings → Manage Actions access** for write access by `devmato/mato-loop` before retrying. Workflow permissions alone do not grant access to an unrelated package.

The manually dispatched **Release** workflow verifies the migration round trip, then runs `./scripts/release.sh` to check, test, commit, tag, and push. Pushes using `GITHUB_TOKEN` do not trigger push workflows, so dependent jobs check out the newly generated commit and publish the native downloads and all three images before creating the GitHub release. Both GitHub workflows use the same `ci-publication` concurrency group. Local releases still trigger CI through the maintainer's normal Git credentials. No repository secret is required for the Release button.

Protect `develop`, `main`, and date/SHA tags. Branch and tag rules must permit the GitHub Actions token to push the checked release commit, fast-forward `main`, and create the release tag; `contents: write` does not bypass protection rules or required checks. Include `.github/workflows`, `.forgejo/workflows`, CI helpers, Dockerfiles, and lockfiles in workflow reviews.

Shared helpers `scripts/ci/create-release.py` and `scripts/ci/check-develop-revision.py` receive `CI_API_URL`, `CI_REPOSITORY`, and `CI_TOKEN` from the workflow. GitHub passes its API URL; Forgejo passes its server URL with `/api/v1`. Release notes, changelog generation, image tags, and source-version checks are shared.

## Historical GitHub Cutover and Current Forgejo Mirror

The cutover checklist below records the migration procedure, not installation steps for a new MatoLoop deployment. GitHub is now the primary source. The current mirror copies Git refs only and should keep Actions disabled.

1. Create an empty public `devmato/mato-loop` repository without an initial README or license commit. Configure GitHub permissions before uploading; matching pushes start CI and publication immediately.
2. Commit the migration changes. Transfer the existing Forgejo server branches and tags to GitHub from a fresh bare clone, rather than pushing every local working branch. Include the migration commit on `develop`.
3. Set GitHub's default branch to `develop`, verify the first CI/publication run and anonymous pulls of the public GHCR images, then switch this checkout's `origin` to `git@github.com:devmato/mato-loop.git`. Keep the old remote as `forgejo` if useful.
4. Rename the existing Forgejo repository to preserve its issues, PRs, and Actions history. Create a new migration under the previous `devmato/MatoLoop` name from `https://github.com/devmato/mato-loop.git`, selecting **This repository will be a mirror**. Forgejo cannot convert an existing repository into a pull mirror. Disable Actions on the mirror, synchronize it, and compare branch/tag object IDs with GitHub.
5. Update deployment image addresses deliberately. Keep existing Forgejo images available for rollback. Existing managed Agents preserve their stored source URL and can continue fetching from the Forgejo mirror; new installations default to GitHub.

The mirror copies Git commits, branches, and tags; it does not continuously synchronize issues, PRs, release entries, or images. Start releases only on the primary host or locally against it.

## Retained Forgejo Configuration

Configure these repository or organization Action variables:

| Variable | Value |
| --- | --- |
| `CONTAINER_REGISTRY` | Forgejo registry host and optional port, without `https://` |
| `CONTAINER_IMAGE_NAMESPACE` | Optional image path; defaults to the lowercase Forgejo `owner/repository` |

Configure these Action secrets only for trusted `develop` and release jobs:

| Secret | Purpose |
| --- | --- |
| `CONTAINER_USERNAME` | Dedicated registry publisher account |
| `CONTAINER_PASSWORD` | Token with permission to write packages in the image namespace |
| `FORGEJO_TOKEN` | Token with repository branch, tag, and release write permission |

The release job uses the configured `FORGEJO_TOKEN`; it is not a registry credential. Pull request jobs receive none of these configured secrets. The runner registration token belongs in the runner's external configuration, not in repository variables or secrets.

Use a dedicated least-privilege publisher account. Allow it to update protected `develop`, `main`, and date/SHA release tags. The registry token needs no MatoLoop application, database, deployment-host, provider, or MatoLoop Agent credentials.

Protect `develop`, `main`, and date/SHA tags so only trusted maintainers can modify them. Require the CI workflow for branch changes and protect reviews of `.forgejo/`, `scripts/ci/`, `scripts/release.sh`, Dockerfiles, `libs/python/version`, and package lockfiles. The Forgejo server URL must use HTTPS.

## Release Process

`develop` is the default branch. Releases originate there and fast-forward release-only `main`.

Noteworthy changes use native Git trailers at the end of the commit message. Write the text in English and repeat the trailer when one commit contains multiple noteworthy changes:

```text
Add mail integration

Release-Note: Added: Add IMAP and SMTP integration.
Release-Note: Security: Reject credentials in mail server URLs.
```

The supported categories are `Added`, `Changed`, `Fixed`, and `Security`. Keep multiple trailers together in the final commit-message paragraph so Git recognizes all of them. The trailer is optional; commits without one and merge commits are omitted. CI rejects malformed trailers.

There are no major/minor/patch increments or `Release-Bump` trailers. Python/npm manifest versions are fixed packaging placeholders, not product versions. The shared `libs/python/version` helper calculates the product version and writes `build-version.txt` before packaging. Backend, Linux Agent, and Windows Agent report this version; installed packages do not need Git. Development checkouts read Git directly; missing metadata reports `unknown`.

Start a release manually from the `develop` branch in GitHub under **Actions > Release**, or from a clean, current local `develop` checkout. The retained Forgejo workflow has the same manual entry point when Forgejo is the primary host:

```bash
./scripts/release.sh
```

Local releases require Git, Python 3, Docker/Compose, and both local `develop` and `main` exactly matching their remote branches. The local script runs checks/tests; the GitHub manual workflow additionally verifies the migration round trip before invoking it. Inspect `--dry-run` before preparing a local release.

The script adds dated notes to `docs/user/changelog.md`, runs all checks and tests, and commits on `develop`. It derives the version from that final commit, fast-forwards `main`, creates the annotated date/SHA tag, returns to `develop`, and atomically pushes both branches and the tag. A committed changelog cannot contain its own commit hash, so it uses date headings while the hosted release carries the exact version. Package manifests and lockfiles are not rewritten. `--dry-run` previews the notes and validates the branch state. CI accepts only tags matching their clean source version and pointing to commits on `main`. Do not create release tags manually. Previous `v*` tags remain valid release-note baselines during migration.

After checks and all required `linux/amd64` builds succeed, the release job publishes these tags on each image:

```text
2026-10-08-a1b2c3d4
latest
```

It then creates the matching hosted release from the same categorized notes stored in the changelog. Workflow retries preserve existing fixed tags, publication workflows are serialized, and `latest` never moves to an older source revision. Git ancestry determines release order, including multiple releases on the same day; hashes are not compared alphabetically. Forgejo concurrency is best-effort, so the required task queue and branch/tag protections remain part of the integrity boundary when running there. Registry pushes across image repositories are not transactional: if publication stops partway through, no hosted release is created; retry to publish any missing images. For a failed manual GitHub publication, use **Re-run failed jobs** so the successful preparation job's commit/tag outputs are reused instead of creating another release. Artifact publication is not deployment automation; operators choose when to pull a version.

CI passes the calculated version through `MATOLOOP_VERSION` and the full commit through `BUILD_REVISION`. Local Docker builds calculate them from a read-only Git mount in a version build stage, without copying Git into the runtime image. Linked worktrees need host-calculated `MATOLOOP_VERSION` and `BUILD_REVISION` arguments because their Git metadata is outside the build context. Recompute them after source changes. Without a valid full revision the backend cannot provide a managed Agent installation target. The shared helper can be run directly:

```bash
python3 libs/python/version/src/matoloop_version/__init__.py
```

### Local release failure recovery

The local release script does not automatically undo preparation after failure. Before retrying, inspect `git status`, local/remote `develop` and `main`, release tags, and any triggered publication run. A failure may occur after a changelog edit, release commit, local fast-forward/tag, or remote push. Determine the last completed stage before making another release; blindly rerunning preparation can create duplicate or conflicting release state. For failed manual GitHub publication, reuse **Re-run failed jobs** as described above.

## Compose and Rollback

`docker-compose.yaml` uses the published MatoLoop and MatoLoop Agent images configured in the production `.env`. Start from the tracked template:

```bash
cp .env.example .env
# Set the password, public origin, host paths/binding, and matching published image tags.
# Configure HTTPS before production login with Secure cookies.
docker compose pull
docker compose up -d
```

Use `docker compose -f docker-compose.no-agent.yaml up -d --remove-orphans` for a production stack without a MatoLoop Agent. `--remove-orphans` also removes a `matoloop-agent` container left by an earlier standard-stack deployment.

For a reproducible `develop` deployment, set the same immutable commit tag on both images and pull before recreating containers:

```env
MATO_LOOP_IMAGE=ghcr.io/devmato/mato-loop/matoloop-server:2026-10-08-a1b2c3d4
MATOLOOP_AGENT_IMAGE=ghcr.io/devmato/mato-loop/matoloop-agent:2026-10-08-a1b2c3d4
```

```bash
docker compose pull
docker compose up -d
```

Use the same date/SHA tag for MatoLoop and the MatoLoop Agent. `develop` and `latest` are not reproducible deployment references. Integrated computers update only through the image. Standalone Docker Agents can also synchronize to the running backend's Agent target through the WebUI. Such updates survive container restarts, while recreating the container restores the selected image; credentials and workspaces stay in their mounts. See [computer-maintenance.md](computer-maintenance.md).

If you use Teams, pin the separately deployed relay to the same date/SHA tag as MatoLoop. See the [Teams deployment guide](user/kanaele.md) for the Portainer image setting.

Use the mutable `develop` tag only for short-lived test environments and run `docker compose pull` before every recreation. Never use `develop` as a rollback target.

Rollback by setting both image variables to the previous fixed date/SHA tag, pulling, and recreating the containers. Because startup applies Alembic migrations, an image rollback may also require restoring the database and `/data` from the matching pre-upgrade backup. Never use `develop` or `latest` as a rollback target.

Use the German [operations and recovery runbook](user/betrieb-und-datensicherung.md) for initial configuration, reverse-proxy requirements, monitoring, and a coordinated database/files/key backup. Documentation builds and worktree isolation are described in [development.md](development.md).
