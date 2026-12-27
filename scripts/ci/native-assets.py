"""Collect, validate and publish revision-pinned develop or release assets."""

import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import components


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(platform: str, revision: str) -> None:
    output = Path("dist")
    output.mkdir(exist_ok=True)
    for extension in components.DESKTOP[platform]:
        (package,) = Path("apps/desktop/dist").glob(f"*.{extension}")
        path = output / f"matoloop-desktop-{revision}-{platform}.{extension}"
        package.replace(path)
        (output / (path.name + ".sha256")).write_text(
            f"{digest(path)}  {path.name}\n", encoding="ascii", newline="\n"
        )
    if platform == "linux-x64":
        metadata = {**components.target(revision), "build": int(os.environ["MATOLOOP_DESKTOP_BUILD"])}
        (output / f"matoloop-desktop-{revision}.json").write_text(json.dumps(metadata))


def required(head, refs, mode):
    # Old clients need one complete pair. Stable releases can add macOS to
    # previously published develop targets, but never replace an existing file.
    if mode not in ("develop", "release"):
        raise SystemExit("Expected develop or release publication")
    platforms = components.DEVELOP_TARGETS
    if mode == "release":
        platforms = (*platforms, components.MAC)
    jobs = {}
    # The legacy target always supplies both; other revisions may supply just one.
    builds = {head: set(), refs["legacy"]: {"agent", "desktop"}}
    for key in ("agent", "desktop"):
        builds.setdefault(refs[key], set()).add(key)
    for sha, keys in builds.items():
        assets = components.published(sha)
        if assets is not None:
            source = refs if sha == head else components.references(assets)
            if not source or any(source[key] != sha for key in keys):
                raise SystemExit(f"Invalid native reference: {sha}")
            if assets != components.release_assets(sha, source, existing=assets):
                raise SystemExit(f"Unexpected or incomplete native assets: {sha}")
        elif sha != head:
            raise SystemExit(f"Referenced native release is missing: {sha}")
        for platform in platforms:
            missing = {key for key in keys if components.files(sha, platform, key) - (assets or set())}
            if missing:
                jobs[sha, platform] = missing
    return jobs


def plan(head, mode):
    refs = components.select(head)
    jobs = required(head, refs, mode)
    # Keep the existing desktop tests and Linux Electron smoke test even on
    # backend-only pushes. No native package is built in a test-only job.
    for platform in ("linux-x64", "windows-x64"):
        jobs.setdefault((head, platform), set())
    matrix = [{"revision": sha, "target": platform, "agent": "agent" in keys,
               "desktop": "desktop" in keys} for (sha, platform), keys in jobs.items()]
    print("components=" + json.dumps(components.manifest(head, refs), separators=(",", ":")))
    print("packages=" + ("true" if any(jobs.values()) else "false"))
    print("matrix=" + json.dumps({"include": matrix}, separators=(",", ":")))


def verify(root, expected, head):
    actual = {path.name for path in root.iterdir()} if root.exists() else set()
    if actual != expected:
        raise SystemExit(f"Native artifacts do not match the publication plan: {actual ^ expected}")
    metadata = root / f"matoloop-desktop-{head}.json"
    digests = {}
    for name in sorted(expected):
        if name == metadata.name or name.endswith(".sha256"):
            continue
        path, checksum = root / name, root / (name + ".sha256")
        if checksum.read_text().split() != [digest(path), name]:
            raise SystemExit(f"Incorrect native package checksum: {name}")
        if name.endswith((".exe", ".AppImage")):
            with path.open("rb") as stream:
                digests[name] = base64.b64encode(hashlib.file_digest(stream, "sha512").digest()).decode("ascii")
    if metadata.name in expected:
        info = json.loads(metadata.read_text())
        if info != {**components.target(head), "build": int(components.git("rev-list", "--count", "HEAD"))}:
            raise SystemExit("Desktop metadata does not match the publication checkout")
        metadata.write_text(json.dumps({**info, "sha512": digests}), encoding="ascii")


def publish(root, head, mode):
    refs = components.select(head)
    data = components.manifest(head, refs)
    if data != json.loads(os.environ["MATOLOOP_COMPONENTS"]):
        raise SystemExit("Component plan differs from the publication checkout")
    jobs = required(head, refs, mode)
    if not jobs and components.published(head) is not None:
        # A failed image push can leave all native files published. A retry
        # still has the original artifacts, which must not replace those files.
        return
    groups = {head: set()}
    for (sha, platform), keys in jobs.items():
        for key in keys:
            groups.setdefault(sha, set()).update(components.files(sha, platform, key))
    verify(root, set().union(*groups.values()), head)
    for sha, names in groups.items():
        if components.published(sha) is not None and names:
            subprocess.run(["gh", "release", "upload", f"native-{sha}",
                            *(root / name for name in sorted(names))], check=True)
    if components.published(head) is not None:
        return
    root.mkdir(exist_ok=True, parents=True)
    filename = components.marker(refs)
    (root / filename).write_text(json.dumps(data, indent=2) + "\n", encoding="ascii")
    notes = ["Native downloads. SHA-256 files are checksums, not signatures."]
    for key in ("agent", "desktop"):
        if refs[key] != head:
            notes.append(f"[{key.title()} downloads](https://github.com/{os.environ['GITHUB_REPOSITORY']}/releases/tag/native-{refs[key]})")
    subprocess.run([
        "gh", "release", "create", f"native-{head}", "--target", head, "--prerelease", "--latest=false",
        "--title", f"MatoLoop native packages {head[:8]}", "--notes", "\n\n".join(notes),
        *(root / name for name in sorted(groups[head] | {filename})),
    ], check=True)


if __name__ == "__main__":
    head = components.git("rev-parse", "HEAD")
    if sys.argv[1] == "prune":
        from retention import prune

        prune(head, sys.argv[2:])
    elif sys.argv[1] == "plan":
        plan(head, sys.argv[2])
    elif sys.argv[1] == "publish":
        _, _, directory, mode = sys.argv
        publish(Path(directory), head, mode)
    else:
        prepare(sys.argv[1], head)
