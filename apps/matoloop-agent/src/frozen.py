"""PyInstaller entry point. The executable is an Agent, not a Python interpreter."""

import os
import sys


def restore_host_environment() -> None:
    # Do not let the bootloader redirect system commands to bundled libraries.
    if sys.platform == "linux":
        original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is None:
            os.environ.pop("LD_LIBRARY_PATH", None)
        else:
            os.environ["LD_LIBRARY_PATH"] = original
    elif sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.SetDllDirectoryW(None)
    # Re-executing the Agent must initialize the loader afresh, too.
    for name in list(os.environ):
        if name.startswith("_PYI_"):
            del os.environ[name]


def main() -> None:
    restore_host_environment()
    command = sys.argv[1] if len(sys.argv) > 1 else None
    if os.name == "posix" and command == "__installer":
        from matoloop_agent_installer import main as install

        del sys.argv[1]
        return install()
    if os.name == "posix" and command == "__administrator":
        from matoloop_agent.administrator import main as administrator

        return administrator()
    if sys.platform == "darwin" and command == "__chdir":
        from matoloop_agent.posix_process import exec_in_directory

        exec_in_directory(int(sys.argv[2]), sys.argv[3:])
    if command == "__playwright":
        from playwright.__main__ import main as playwright

        del sys.argv[1]
        return playwright()

    from matoloop_agent.__main__ import main as agent

    agent()


if __name__ == "__main__":
    main()
