"""Collect native runner output and publish revision-pinned develop or release assets."""

import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

DESKTOP = {"linux-x64": ("AppImage", "deb"), "macos-arm64": ("dmg", "zip"), "windows-x64": ("exe",)}
DEVELOP_TARGETS = ("linux-x64", "linux-arm64", "windows-x64")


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


def packages(revision: str, target: str) -> list[str]:
    archive = "zip" if target.startswith("windows-") else "tar.gz"
    return [f"matoloop-agent-{revision}-{target}.{archive}"] + [
        f"matoloop-desktop-{revision}-{target}.{ext}" for ext in DESKTOP.get(target, ())
    ]


def asset_names(packages: list[str]) -> set[str]:
    return set(packages) | {name + ".sha256" for name in packages}


def develop_assets(revision: str) -> set[str]:
    common = [name for target in DEVELOP_TARGETS for name in packages(revision, target)]
    return asset_names(common) | {f"matoloop-desktop-{revision}.json"}


def publish(root: Path, revision: str, mode: str) -> None:
    if mode not in ("develop", "release"):
        raise SystemExit("Expected develop or release publication")
    tag = f"native-{revision}"
    metadata = root / f"matoloop-desktop-{revision}.json"
    develop = develop_assets(revision)
    complete = develop | asset_names(packages(revision, "macos-arm64"))
    expected = develop if mode == "develop" else complete
    if {path.name for path in root.iterdir()} != expected:
        raise SystemExit(f"Native artifacts do not match the {mode} package set")
    manifest = json.loads(metadata.read_text())
    if manifest != {
        "revision": revision,
        "version": subprocess.check_output(
            [sys.executable, "scripts/check-version.py"], text=True
        ).strip(),
        "build": int(subprocess.check_output(["git", "rev-list", "--count", "HEAD"])),
    }:
        raise SystemExit("Desktop metadata does not match the publication checkout")
    # Pin the updater to the final, renamed assets in this release, not to latest.
    manifest["sha512"] = {}
    for name in sorted(expected):
        if name == metadata.name or name.endswith(".sha256"):
            continue
        path, checksum = root / name, root / (name + ".sha256")
        if checksum.read_text().split() != [digest(path), name]:
            raise SystemExit(f"Incorrect native package checksum: {name}")
        if name.endswith((".exe", ".AppImage")):
            with path.open("rb") as stream:
                value = hashlib.file_digest(stream, "sha512").digest()
            manifest["sha512"][name] = base64.b64encode(value).decode("ascii")

    # A tag push and a develop push can refer to the same commit. Never replace
    # a published archive with the output of a second, non-identical build.
    existing = subprocess.run(
        ["gh", "release", "view", tag, "--json", "assets,targetCommitish,isDraft,isPrerelease"],
        capture_output=True,
        text=True,
    )
    if existing.returncode == 0:
        release = json.loads(existing.stdout)
        published = {item["name"] for item in release["assets"]}
        if (
            release["targetCommitish"] != revision
            or release["isDraft"]
            or not release["isPrerelease"]
            or published not in (develop, complete)
            or any(item["state"] != "uploaded" for item in release["assets"])
        ):
            raise SystemExit("Native release is incomplete or points to a different commit")
        # The updater manifest covers only Linux and Windows. Keep it with its original builds.
        if published == develop and mode == "release":
            additions = [root / name for name in sorted(complete - develop)]
            subprocess.run(["gh", "release", "upload", tag, *additions], check=True)
        return
    if existing.stderr.strip() != "release not found":
        existing.check_returncode()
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
            *(root / name for name in sorted(expected)),
        ],
        check=True,
    )


if __name__ == "__main__":
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if sys.argv[1] == "prune":
        from retention import prune

        prune(head, develop_assets, sys.argv[2:])
    elif sys.argv[1] == "publish":
        _, _, directory, mode = sys.argv
        publish(Path(directory), head, mode)
    else:
        prepare(sys.argv[1], head)
