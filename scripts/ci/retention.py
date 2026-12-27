"""Conservative, revision-wide retention for the GitHub develop publisher."""

import json
import os
import re
import subprocess
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from components import references, release_assets

REPO = "devmato/mato-loop"
API = f"repos/{REPO}"
IMAGES = (
    "mato-loop",
    "matoloop-teams-relay",
    "matoloop-relay",
    "matoloop-agent",
    "matoloop-server",
)
KEEP = 20
AGE = timedelta(days=7)
BATCH = 3  # Bound registry/API work and space out writes during a backlog.


def api(path, *args):
    command = ["gh", "api", "--hostname", "github.com", *args, path]
    data = subprocess.check_output(command, timeout=90)
    return json.loads(data) if data else None


def pages(path):
    for page in api(f"{path}?per_page=100", "--paginate", "--slurp"):
        yield from page


def history(head):
    # Resolve the publisher's UTC date/SHA8 format only within develop history.
    log = subprocess.check_output(["git", "log", "--format=%ct %H", head], text=True)
    versions = {}
    for line in log.splitlines():
        timestamp, sha = line.split()
        day = datetime.fromtimestamp(int(timestamp), UTC).date()
        version = f"{day}-{sha[:8]}"
        versions[version] = sha if version not in versions else None
    return versions


def git_tags():
    return {item["name"]: item["commit"]["sha"] for item in pages(f"{API}/tags")}


def package_path(image):
    return f"users/devmato/packages/container/mato-loop%2F{image}/versions"


def native_release(item, sha):
    files = item["assets"]
    expected = release_assets(sha, references(file["name"] for file in files))
    return (
        item["tag_name"] == f"native-{sha}"
        and item["target_commitish"] == sha
        and item["author"]["login"] == "github-actions[bot]"
        and item["name"] == f"MatoLoop native packages {sha[:8]}"
        and item["prerelease"] is True
        and item["draft"] is False
        and item.get("immutable") is False
        and len(files) == len(expected)
        and {file["name"] for file in files if file["state"] == "uploaded"} == expected
    )


def candidates(head, versions, tags, releases, images, now):
    # Any other Git tag (including annotated stable tags and operator pins)
    # protects the whole revision, even before its GitHub release exists.
    by_sha = {sha: version for version, sha in versions.items() if sha}
    pinned = {sha for tag, sha in tags.items() if tag != f"native-{sha}"}
    for item in releases:
        sha = item["target_commitish"]
        if item["tag_name"] != f"native-{sha}":
            pinned.add(sha)
    stable = {v for v, sha in versions.items() if not sha or sha in pinned or v in tags}
    stable.update(item["tag_name"] for item in releases if item["tag_name"] in versions)
    keep = stable | {by_sha[head]}
    native = {}
    grouped = defaultdict(dict)
    published = {}

    def protect_recent(dates):
        # Keep the union across each package and native releases. A partial
        # publish must not displace a usable rollback in another package.
        if not dates:
            return
        cutoff = min(now - AGE, min(sorted(dates.values(), reverse=True)[:KEEP]))
        for version, date in dates.items():
            if date >= cutoff:
                keep.add(version)
            published[version] = max(date, published.get(version, date))

    dates = {}
    for item in releases:
        tag = item["tag_name"]
        sha = tag.removeprefix("native-")
        version = by_sha.get(sha)
        if not version or version in stable:
            continue
        if tags.get(tag) != sha or not native_release(item, sha) or version in native:
            keep.add(version)
            continue
        native[version] = item
        dates[version] = datetime.fromisoformat(item["published_at"])
    protect_recent(dates)
    for image in IMAGES:
        dates = {}
        for item in images[image]:
            labels = item["metadata"]["container"]["tags"]
            # Never infer that an untagged digest is unused: it may be a child manifest.
            for version in labels:
                if version not in versions or version in stable:
                    continue
                if labels != [version] or image in grouped[version]:
                    keep.add(version)
                grouped[version][image] = item
                dates[version] = datetime.fromisoformat(item["created_at"])
        protect_recent(dates)
    # Protect referenced downloads until the last dependent image is gone.
    # Keeping its whole image set too would pin an unbounded chain of backends.
    referenced = set()
    for item in releases:
        owner = item["target_commitish"]
        version = by_sha.get(owner)
        if version in native and version not in keep and version not in grouped:
            continue
        refs = references(file["name"] for file in item["assets"])
        if refs:
            referenced.update(refs[key] for key in ("agent", "desktop", "legacy") if refs[key] != owner)
    for version in sorted(published, key=published.get):
        sha = versions[version]
        if version in keep or (f"native-{sha}" in tags and version not in native):
            continue
        if sha in referenced:
            if grouped[version]:
                yield version, sha, grouped[version], None
            continue
        yield version, sha, grouped[version], native.get(version)


def matches_image(image, digest, version, sha):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        return False
    # Inspect the immutable digest, not a mutable tag. No Docker pull or prune.
    command = [
        "docker",
        "buildx",
        "imagetools",
        "inspect",
        f"ghcr.io/{REPO}/{image}@{digest}",
        "--format",
        "{{json .Image}}",
    ]
    config = json.loads(subprocess.check_output(command, timeout=45))
    labels = config.get("config", {}).get("Labels", {})
    return (
        labels.get("org.opencontainers.image.revision") == sha
        and labels.get("org.opencontainers.image.version") == version
        and labels.get("org.opencontainers.image.source") == f"https://github.com/{REPO}"
    )


def check_native(item, sha):
    release = api(f"{API}/releases/{int(item['id'])}")
    ref = api(f"{API}/git/ref/tags/native-{sha}")["object"]
    if (
        ref["type"] != "commit"
        or ref["sha"] != sha
        or not native_release(release, sha)
        or release["updated_at"] != item["updated_at"]
    ):
        raise SystemExit("Native release changed during retention")


def check_image(path, item, version):
    live = api(path)
    if live["name"] != item["name"] or live["metadata"]["container"]["tags"] != [version]:
        raise SystemExit(f"Changed GHCR version: {path} {version}")


def delete(path):
    api(path, "--method", "DELETE")
    time.sleep(1)


def prune(head, args):
    if args not in ([], ["--apply"]):
        raise SystemExit("Usage: native-assets.py prune [--apply]")
    apply = bool(args)
    if apply and not (
        os.getenv("GITHUB_ACTIONS") == "true"
        and os.getenv("GITHUB_REPOSITORY") == REPO
        and os.getenv("GITHUB_EVENT_NAME") == "push"
        and os.getenv("GITHUB_REF") == "refs/heads/develop"
        and os.getenv("GITHUB_SHA") == head
    ):
        raise SystemExit("Deletion is restricted to the develop publisher")
    if api(f"{API}/branches/develop")["commit"]["sha"] != head:
        raise SystemExit("Retention requires the current develop checkout")
    versions = history(head)
    tags = git_tags()
    images = {image: list(pages(package_path(image))) for image in IMAGES}
    current = next(v for v, sha in versions.items() if sha == head)
    for image, items in images.items():
        if not any({current, "develop"} <= set(i["metadata"]["container"]["tags"]) for i in items):
            raise SystemExit(f"Missing current develop publication for {image}")
    releases = list(pages(f"{API}/releases"))
    if tags.get(f"native-{head}") != head or not any(
        r["tag_name"] == f"native-{head}" and r["target_commitish"] == head for r in releases
    ):
        raise SystemExit("Missing current native publication")
    plan = candidates(head, versions, tags, releases, images, datetime.now(UTC))
    count = 0
    for version, sha, group, release in plan:
        if not all(matches_image(name, item["name"], version, sha) for name, item in group.items()):
            print(f"Keeping {sha}: ambiguous OCI metadata")
            continue
        targets = {f"{package_path(name)}/{int(i['id'])}": i for name, i in group.items()}
        for path, item in targets.items():
            check_image(path, item, version)
        if release:
            check_native(release, sha)
        action = "Prune" if apply else "Would prune"
        print(f"{action} {sha}: {list(group)}, native={bool(release)}", flush=True)
        if apply:
            if git_tags() != tags or api(f"{API}/branches/develop")["commit"]["sha"] != head:
                raise SystemExit("Git refs changed during retention")
            for path, item in targets.items():
                check_image(path, item, version)
                delete(path)
            if release:
                if git_tags() != tags:
                    raise SystemExit("Git tags changed; keeping the native release")
                check_native(release, sha)
                delete(f"{API}/releases/{int(release['id'])}")
                if git_tags() != tags:
                    raise SystemExit("Git tags changed; leaving the native tag intact")
                delete(f"{API}/git/refs/tags/native-{sha}")
                del tags[f"native-{sha}"]
        count += 1
        if apply and count == BATCH:
            break
    print(f"{'Pruned' if apply else 'Dry run:'} {count} develop revision(s)")
