"""Build and smoke-test the native Agent archive for the current host with uv."""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "apps/matoloop-agent"
VERSION_HELPER = ROOT / "libs/python/version/src/matoloop_version/__init__.py"
PYINSTALLER = "pyinstaller==6.19.0"

# Keep a console bootloader even in the .app: CLI pairing and the worker protocols use stdio.
# PyInstaller's BUNDLE arranges framework symlinks and signs nested code ad hoc by default.
SPEC = """\
import sys
from pathlib import Path
from PyInstaller.utils.hooks import copy_metadata

root = Path.cwd()
source = root / 'apps/matoloop-agent/src'
icon = str(root / 'apps/frontend/public/icons/icon-512.png')
datas = [(str(Path(SPECPATH) / 'build-version.txt'), 'matoloop_version')]
datas.append((str(Path(SPECPATH) / 'worker.pyz'), 'matoloop_agent'))
if sys.platform == 'linux':
    datas.append((str(source / 'matoloop_agent/browser-setup.sh'), 'matoloop_agent'))
analysis = Analysis(
    [str(source / 'frozen.py')],
    pathex=[SPECPATH],
    datas=datas + copy_metadata('mcp'),
    excludes=['playwright', 'PIL', 'matoloop_agent.browser_worker'],
)
exe = EXE(
    PYZ(analysis.pure), analysis.scripts, [('X utf8', None, 'OPTION'), ('u', None, 'OPTION')],
    name='matoloop-agent', exclude_binaries=True, console=True, upx=False,
    icon=icon if sys.platform == 'win32' else None,
)
folder = COLLECT(exe, analysis.binaries, analysis.datas, name='bin', upx=False)
if sys.platform == 'darwin':
    BUNDLE(
        folder, name='MatoLoop Agent.app', icon=icon, bundle_identifier='com.matoloop.agent',
        info_plist={'LSBackgroundOnly': True, 'LSUIElement': True},
    )
"""


def target_platform() -> str:
    system = {"linux": "linux", "darwin": "macos", "win32": "windows"}.get(sys.platform)
    machine = platform.machine().lower()
    if system == "windows":
        # An emulated x64 interpreter on ARM still produces an x64 executable.
        machine = sysconfig.get_platform().removeprefix("win-")
    arch = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if not system or not arch or (system == "macos" and arch != "arm64"):
        raise SystemExit(f"Unsupported Agent build platform: {sys.platform}/{machine}")
    return f"{system}-{arch}"


def browser_payload(work: Path, packages: list[dict]) -> None:
    """Ship the worker protocol and its locked download recipe, not its interpreter or wheels."""
    target = target_platform()
    wheel_tag = {
        "linux-x64": "manylinux2014_x86_64.whl",
        "linux-arm64": "manylinux2014_aarch64.musllinux_1_1_aarch64.whl",
        "macos-arm64": "macosx_11_0_arm64.whl",
        "windows-x64": "win_amd64.whl",
        "windows-arm64": "win_arm64.whl",
    }[target]
    uv = next(package for package in packages if package["name"] == "uv")
    (wheel,) = [item for item in uv["wheels"] if item["url"].endswith(wheel_tag)]
    requirements = subprocess.check_output(
        [
            "uv",
            "export",
            "--frozen",
            "--only-group",
            "browser-worker",
            "--no-header",
            "--no-annotate",
            "--format",
            "requirements-txt",
        ],
        cwd=PROJECT,
    ).replace(b"\r\n", b"\n")
    modules = [
        "browser_worker",
        "browser_contracts",
        "browser_storage",
        "protocol",
        "strict_json",
        "errors",
        "windows_paths",
    ]
    if os.name == "nt":
        modules.extend(["windows_handles", "windows_job"])
    with zipfile.ZipFile(work / "worker.pyz", "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("uv.json", json.dumps({key: wheel[key] for key in ("url", "hash", "size")}))
        bundle.writestr("requirements.txt", requirements)
        bundle.writestr("__main__.py", "from matoloop_agent.browser_worker import main\nmain()\n")
        # Do not import the Agent core from the worker environment.
        bundle.writestr("matoloop_agent/__init__.py", "")
        for module in modules:
            path = f"matoloop_agent/{module}.py"
            bundle.write(PROJECT / "src" / path, path)

    # Missing worker modules must fail the build even when the full Agent imports fine.
    subprocess.run(
        [
            "uv",
            "run",
            "--isolated",
            "--frozen",
            "--only-group",
            "browser-worker",
            "--python",
            "3.13",
            "python",
            "-I",
            "-c",
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from matoloop_agent.browser_worker import main",
            work / "worker.pyz",
        ],
        cwd=PROJECT,
        check=True,
    )


def freeze(work: Path, package: Path) -> None:
    packages = tomllib.loads((PROJECT / "uv.lock").read_text(encoding="utf-8"))["package"]
    browser_payload(work, packages)
    # PyInstaller converts the PNG icon at build time. Never collect Pillow into the Agent.
    icon_deps = []
    if sys.platform in {"win32", "darwin"}:
        pillow = next(item["version"] for item in packages if item["name"] == "pillow")
        icon_deps = ["--with", f"pillow=={pillow}"]
    stamp = work / "build-version.txt"
    subprocess.run([sys.executable, VERSION_HELPER, "--output", stamp], cwd=ROOT, check=True)
    spec = work / "agent.spec"
    spec.write_text(SPEC, encoding="utf-8")
    if os.name == "posix":
        # Import as a fixed module so Analysis also collects all installer dependencies.
        shutil.copyfile(
            ROOT / "scripts/matoloop-agent-installer.py", work / "matoloop_agent_installer.py"
        )
    subprocess.run(
        [
            "uv",
            "run",
            "--project",
            PROJECT,
            "--python",
            "3.13",
            "--frozen",
            "--no-dev",
            "--with",
            PYINSTALLER,
            *icon_deps,
            "python",
            "-m",
            "PyInstaller",
            "--distpath",
            work / "dist",
            "--workpath",
            work / "build",
            spec,
        ],
        cwd=ROOT,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(work / "venv")},
        check=True,
    )
    if sys.platform == "darwin":
        app = package / "MatoLoop Agent.app"
        (work / "dist" / app.name).rename(app)
        subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
        executable = app / "Contents/MacOS/matoloop-agent"
    else:
        (work / "dist/bin").rename(package / "bin")
        executable = (
            package / "bin" / ("matoloop-agent.exe" if os.name == "nt" else "matoloop-agent")
        )
    version = subprocess.check_output([executable, "--version"], cwd=package, text=True).strip()
    if version != stamp.read_text(encoding="ascii").strip():
        raise SystemExit("The packaged Agent reported an incorrect version")
    for path in package.rglob("*"):
        if path.name.lower() in {"playwright", "pil", "node", "node.exe"}:
            raise SystemExit(f"Unexpected browser dependency in native package: {path.name}")
    if os.name == "posix":
        subprocess.run(
            [executable, "__installer", "--help"],
            cwd=package,
            stdout=subprocess.DEVNULL,
            check=True,
        )


def archive(package: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as bundle:
            for path in package.rglob("*"):
                if path.is_file():
                    bundle.write(path, path.relative_to(package))
    else:
        with tarfile.open(destination, "w:gz", dereference=False) as bundle:
            for path in package.iterdir():
                bundle.add(path, arcname=path.name)
    with destination.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    destination.with_name(destination.name + ".sha256").write_text(
        f"{digest}  {destination.name}\n", encoding="ascii", newline="\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    target = target_platform()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    revision = os.environ.get("BUILD_REVISION") or head
    if not re.fullmatch("[0-9a-f]{40}", revision) or revision != head:
        raise SystemExit("BUILD_REVISION must match the full checkout revision")
    suffix = "zip" if os.name == "nt" else "tar.gz"
    destination = args.output_dir / f"matoloop-agent-{revision}-{target}.{suffix}"
    with tempfile.TemporaryDirectory(prefix="matoloop-build-") as temporary:
        work = Path(temporary)
        package = work / "package"
        package.mkdir()
        freeze(work, package)
        (package / "revision.txt").write_text(revision + "\n", encoding="ascii", newline="\n")
        scripts = package / "scripts"
        scripts.mkdir()
        for name in (
            "install-matoloop-agent.sh",
            "install-matoloop-agent.ps1",
            "matoloop-agent-installer.py",
            "matoloop-agent.cmd",
            "matoloop-agent-cli.ps1",
        ):
            shutil.copy2(ROOT / "scripts" / name, scripts / name)
        archive(package, destination)
    print(destination)


if __name__ == "__main__":
    main()
