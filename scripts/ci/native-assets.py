"""Collect native runner output and publish one complete set per source revision."""

import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

DESKTOP = {"linux-x64": ("AppImage", "deb"), "macos-arm64": ("dmg", "zip"), "windows-x64": ("exe",)}
AGENT_TARGETS = (*DESKTOP, "linux-arm64")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(target: str, revision: str) -> None:
    output = Path("dist")
    for extension in DESKTOP[target]:
        (package,) = Path("apps/desktop/dist").glob(f"*.{extension}")
        path = output / f"matoloop-desktop-{revision}-{target}.{extension}"
        package.replace(path)
        (output / (path.name + ".sha256")).write_text(
            f"{digest(path)}  {path.name}\n", encoding="ascii", newline="\n"
        )
    if target == "linux-x64":
        metadata = {
            "revision": revision,
            "version": os.environ["MATOLOOP_VERSION"],
            "build": int(os.environ["MATOLOOP_DESKTOP_BUILD"]),
        }
        (output / f"matoloop-desktop-{revision}.json").write_text(json.dumps(metadata))


def publish(root: Path, revision: str) -> None:
    tag = f"native-{revision}"
    metadata = root / f"matoloop-desktop-{revision}.json"
    manifest = json.loads(metadata.read_text())
    if manifest != {
        "revision": revision,
        "version": subprocess.check_output(
            [sys.executable, "scripts/check-version.py"], text=True
        ).strip(),
        "build": int(subprocess.check_output(["git", "rev-list", "--count", "HEAD"])),
    }:
        raise SystemExit("Desktop metadata does not match the publication checkout")
    files = [metadata]
    # Pin the updater to the final, renamed assets in this release, not to latest.
    manifest["sha512"] = {}
    for target in AGENT_TARGETS:
        archive = "zip" if target.startswith("windows-") else "tar.gz"
        names = [f"matoloop-agent-{revision}-{target}.{archive}"]
        names.extend(
            f"matoloop-desktop-{revision}-{target}.{ext}" for ext in DESKTOP.get(target, ())
        )
        for name in names:
            path, checksum = root / name, root / (name + ".sha256")
            if checksum.read_text().split() != [digest(path), name]:
                raise SystemExit(f"Incorrect native package checksum: {name}")
            if name.endswith((".exe", ".AppImage")):
                with path.open("rb") as stream:
                    value = hashlib.file_digest(stream, "sha512").digest()
                manifest["sha512"][name] = base64.b64encode(value).decode("ascii")
            files.extend([path, checksum])

    # A tag push and a develop push can refer to the same commit. Never replace
    # a published archive with the output of a second, non-identical build.
    existing = subprocess.run(
        ["gh", "release", "view", tag, "--json", "assets,targetCommitish,isDraft"],
        capture_output=True,
        text=True,
    )
    if existing.returncode == 0:
        release = json.loads(existing.stdout)
        if (
            release["targetCommitish"] != revision
            or release["isDraft"]
            or {item["name"] for item in release["assets"]} != {p.name for p in files}
        ):
            raise SystemExit("Native release is incomplete or points to a different commit")
        return
    metadata.write_text(json.dumps(manifest), encoding="ascii")
    subprocess.run(
        [
            "gh",
            "release",
            "create",
            tag,
            "--target",
            revision,
            "--prerelease",
            "--latest=false",
            "--title",
            f"MatoLoop native packages {revision[:8]}",
            "--notes",
            "Native downloads. SHA-256 files are checksums, not signatures.",
            *files,
        ],
        check=True,
    )


if __name__ == "__main__":
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if sys.argv[1] == "publish":
        publish(Path(sys.argv[2]), head)
    else:
        prepare(sys.argv[1], head)
