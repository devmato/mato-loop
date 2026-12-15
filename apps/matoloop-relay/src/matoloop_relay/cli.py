"""Local control of a running managed relay. Never use public HTTP for these commands."""

import argparse
import json
import socket
import sys
from asyncio import StreamWriter
from contextlib import suppress

from .config import PublicRelayConfig

SOCKET = "control.sock"
TTL = 600
ATTEMPTS = 5


def reply(writer: StreamWriter, message: str, *, ok: bool | None = None):
    # A disconnected terminal cannot roll back an accepted HTTPS request.
    with suppress(OSError):
        if not writer.is_closing():
            writer.write((json.dumps({"message": message, "ok": ok}) + "\n").encode())


def main() -> int:
    parser = argparse.ArgumentParser(prog="matoloop-relay", description="MatoLoop Relay verwalten")
    parser.add_argument("command", choices=("pair", "status", "unpair"))
    command = parser.parse_args().command
    root = PublicRelayConfig().managed_dir
    if not root:
        parser.error("Diese Befehle erfordern ein verwaltetes Relay.")
    if command != "status" and not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error("Öffne eine interaktive Container-Konsole.")
    try:
        if command == "unpair":
            print("Das Relay löscht seine Kopplung, Konfiguration und ausstehende Zustellungen. "
                  "Die Einstellungen in MatoLoop bleiben unverändert.")
            if input("Zum Bestätigen TRENNEN eingeben: ").strip() != "TRENNEN":
                print("Abgebrochen.")
                return 1
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(15)
            sock.connect(str(root / "relay-state" / SOCKET))
            sock.sendall((command + "\n").encode())
            with sock.makefile("r", encoding="utf-8") as stream:
                for line in stream:
                    response = json.loads(line)
                    print(response["message"], flush=True)
                    if response["ok"] is not None:
                        return 0 if response["ok"] else 1
                    sock.settimeout(TTL + 10)
    except (KeyboardInterrupt, EOFError):
        print("\nAbgebrochen.")
        return 1
    except OSError:
        pass
    print("Keine Verbindung zum laufenden Relay. Prüfe den Containerstatus.", file=sys.stderr)
    return 1
