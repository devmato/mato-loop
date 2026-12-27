"""Pin native and web payloads to published source revisions, never a branch tip."""

import json
import re
import subprocess
from datetime import UTC, datetime
from functools import cache

COMPONENTS = ("agent", "desktop", "web", "legacy")
DESKTOP = {"linux-x64": ("AppImage", "deb"), "macos-arm64": ("dmg", "zip"), "windows-x64": ("exe",)}
DEVELOP_TARGETS = ("linux-x64", "linux-arm64", "windows-x64")
MAC = "macos-arm64"
# The release listing includes asset names, so retention can protect references
# without downloading a manifest per release or parsing editable release notes.
MARKER = re.compile(r"matoloop-components-" + "-".join([r"([0-9a-f]{40})"] * 4) + r"\.json")
SETUP = (
    "scripts/install-matoloop-agent.sh", "scripts/install-matoloop-agent.ps1",
    "scripts/matoloop-agent-installer.py", "libs/python/version/src", "libs/python/version/pyproject.toml",
    ".github/workflows/desktop.yml", "scripts/ci/native-assets.py", "scripts/ci/components.py",
)
WEB = (
    "apps/frontend", ":!apps/frontend/test*", ":!apps/frontend/tests/**", ":!apps/frontend/*.md",
)
INPUTS = {
    "web": WEB,
    "desktop": (*WEB, *SETUP, "scripts/install.ps1", "apps/desktop", ":!apps/desktop/*.md",
                ":!apps/desktop/tests/**", ":!apps/desktop/*.test.cjs"),
    "agent": (*SETUP, "scripts/build-agent.py", "scripts/matoloop-agent.cmd",
              "scripts/matoloop-agent-cli.ps1", "apps/frontend/public/icons/icon-512.png",
              "apps/matoloop-agent", ":!apps/matoloop-agent/tests/**", ":!apps/matoloop-agent/*.md",
              ":!apps/matoloop-agent/Dockerfile.dev"),
}


def marker(refs):
    return "matoloop-components-" + "-".join(refs[name] for name in COMPONENTS) + ".json"


def references(names):
    matches = [MARKER.fullmatch(name) for name in names if name.startswith("matoloop-components-")]
    if not matches:
        return None
    if len(matches) != 1 or not matches[0]:
        raise SystemExit("Ambiguous component manifest")
    return dict(zip(COMPONENTS, matches[0].groups(), strict=True))


def files(sha, platform, component):
    extensions = DESKTOP.get(platform, ())
    if component == "agent":
        extensions = ("zip" if platform.startswith("windows-") else "tar.gz",)
    names = {f"matoloop-{component}-{sha}-{platform}.{ext}" for ext in extensions}
    names |= {name + ".sha256" for name in names}
    if component == "desktop" and platform == "linux-x64":
        names.add(f"matoloop-desktop-{sha}.json")
    return names


def release_assets(sha, refs=None, *, existing=()):
    # Develop never needs macOS. A stable promotion may have added entire Mac sets.
    names = {marker(refs)} if refs else set()
    for key in ("agent", "desktop"):
        if not refs or refs[key] == sha:
            for platform in DEVELOP_TARGETS:
                names |= files(sha, platform, key)
            mac = files(sha, MAC, key)
            if not mac.isdisjoint(existing):
                names |= mac
    return names


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


@cache
def target(sha):
    timestamp = int(git("show", "-s", "--format=%ct", sha))
    date = datetime.fromtimestamp(timestamp, UTC).date()
    return {"revision": sha, "version": f"{date}-{sha[:8]}"}


def manifest(head, refs):
    return {"backend": head, **{key: target(refs[key]) for key in COMPONENTS}}


@cache
def published(sha):
    tag = f"native-{sha}"
    if not git("tag", "--list", tag):
        return None
    fields = "assets,targetCommitish,isDraft,isPrerelease"
    release = json.loads(subprocess.check_output(["gh", "release", "view", tag, "--json", fields], timeout=60))
    if (release["targetCommitish"] != sha or release["isDraft"] or not release["isPrerelease"]
            or any(item["state"] != "uploaded" for item in release["assets"])
            or git("rev-parse", f"refs/tags/{tag}^{{commit}}") != sha):
        raise SystemExit(f"Invalid native release: {sha}")
    return {item["name"] for item in release["assets"]}


def unchanged(head, sha, component):
    # Compare complete trees, not the last push: releases can skip commits.
    return not git("diff", "--name-only", "--no-renames", sha, head, "--", *INPUTS[component])


def select(head):
    tag = git("describe", "--tags", "--match", "native-*", "--abbrev=0", "--always", head)
    if not tag.startswith("native-"):
        return dict.fromkeys(COMPONENTS, head)
    previous = git("rev-parse", f"refs/tags/{tag}^{{commit}}")
    if tag != f"native-{previous}":
        raise SystemExit("Unexpected native tag")
    refs = references(published(previous))
    if not refs:  # First publication after the switch must serve all legacy clients.
        return dict.fromkeys(COMPONENTS, head)
    for sha in set(refs.values()):
        subprocess.run(["git", "merge-base", "--is-ancestor", sha, previous], check=True)
    for key in INPUTS:
        if not unchanged(head, refs[key], key):
            refs[key] = head
    if refs["agent"] == refs["desktop"]:
        refs["legacy"] = refs["agent"]
    return refs
