from __future__ import annotations

import ast
import asyncio
import fnmatch
import getopt
import hashlib
import json
import os
import posixpath
import re
import shlex
import shutil
import signal
import stat
import sys
import time
from codecs import getincrementaldecoder
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import tree_sitter_bash
from tree_sitter import Language, Node, Parser

from .config import AgentConfig
from .errors import AgentError
from .filesystem import Filesystem, _parts, _path
from .posix_process import descriptor_argv, descriptor_cwd
from .temporary import integrated_environment

StreamCallback = Callable[[str, str], Awaitable[None]]


class ProcessOutput:
    """Stream the beginning and retain a bounded end for each output channel."""

    _marker = b"\n[Middle of process output omitted]\n"

    def __init__(self, limit: int, stream: StreamCallback, *, retain_tail: bool = True) -> None:
        self.stream = stream
        self.tail_limit = limit // 8 if retain_tail else 0
        self.head_remaining = limit - 2 * self.tail_limit
        self.sent = dict.fromkeys(("stdout", "stderr"), 0)
        self.truncated = dict.fromkeys(self.sent, False)
        self.tails = {channel: b"" for channel in self.sent}

    async def _send(self, channel: str, data: bytes) -> None:
        text = data.decode("utf-8", errors="ignore")
        if text:
            await self.stream(channel, text)
            self.sent[channel] += len(text.encode("utf-8"))

    async def drain(self, channel: str, reader: asyncio.StreamReader) -> None:
        decoder = getincrementaldecoder("utf-8")(errors="replace")
        while chunk := await reader.read(16 * 1024):
            await self._append(channel, decoder.decode(chunk).encode("utf-8"))
        await self._append(channel, decoder.decode(b"", final=True).encode("utf-8"))

    async def _append(self, channel: str, data: bytes) -> None:
        if self.head_remaining and data:
            head = data[: self.head_remaining].decode("utf-8", errors="ignore").encode("utf-8")
            self.head_remaining -= len(head)
            data = data[len(head) :]
            if data:
                self.head_remaining = 0
            await self._send(channel, head)
        if data:
            if not self.tail_limit:
                self.truncated[channel] = True
                return
            tail = self.tails[channel] + data
            if self.truncated[channel] or len(tail) > self.tail_limit:
                self.truncated[channel] = True
                # Retain one byte before the cut to recognize a complete first line.
                tail = tail[-(self.tail_limit - len(self._marker) + 1) :]
            self.tails[channel] = tail

    async def finish(self) -> None:
        for channel, tail in self.tails.items():
            if self.truncated[channel] and tail:
                await self._send(channel, self._marker)
                # A line cut at the start could hide the header name from the redactor.
                boundary = min(
                    (i for i in (tail.find(b"\n"), tail.find(b"\r")) if i >= 0),
                    default=len(tail),
                )
                tail = tail[boundary + 1 :]
            # Keep each event bounded; a UTF-8 character may straddle a chunk boundary.
            start = 0
            while start < len(tail):
                end = min(start + 16 * 1024, len(tail))
                while end < len(tail) and tail[end] & 0xC0 == 0x80:
                    end += 1
                await self._send(channel, tail[start:end])
                start = end

    async def finish_bounded(self) -> None:
        try:
            await asyncio.wait_for(self.finish(), timeout=1)
        except TimeoutError:
            for channel, tail in self.tails.items():
                if tail:
                    self.truncated[channel] = True


_BASH_LANGUAGE = Language(tree_sitter_bash.language())
EXECUTION_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
if sys.platform == "darwin":
    EXECUTION_PATH = "/opt/homebrew/bin:" + EXECUTION_PATH
_ALWAYS_WRITES = {
    "chgrp",
    "chmod",
    "chown",
    "cp",
    "install",
    "kill",
    "ln",
    "mkdir",
    "mkfifo",
    "mknod",
    "mount",
    "mv",
    "reboot",
    "shutdown",
    "tee",
    "touch",
    "umount",
}
_ALWAYS_DELETES = {"rm", "rmdir", "shred", "truncate", "unlink"}
_DELETE_ACTIONS = {"rm", "clean", "delete", "remove", "uninstall", "autoremove", "purge", "unlink"}
_WRITE_SUBCOMMANDS = {
    "apt": {"autoremove", "full-upgrade", "install", "purge", "remove", "update", "upgrade"},
    "apt-get": {"autoremove", "dist-upgrade", "install", "purge", "remove", "update", "upgrade"},
    "bun": {"add", "install", "link", "remove", "update"},
    "cargo": {"add", "build", "clean", "fix", "install", "remove", "update"},
    "docker": {
        "build",
        "commit",
        "cp",
        "create",
        "import",
        "kill",
        "load",
        "login",
        "logout",
        "pause",
        "pull",
        "push",
        "restart",
        "rename",
        "rm",
        "rmi",
        "run",
        "start",
        "stop",
        "tag",
        "unpause",
        "update",
    },
    "git": {
        "add",
        "am",
        "apply",
        "bisect",
        "checkout",
        "cherry-pick",
        "clean",
        "clone",
        "commit",
        "fetch",
        "gc",
        "init",
        "merge",
        "mv",
        "pull",
        "push",
        "rebase",
        "reset",
        "restore",
        "revert",
        "rm",
        "switch",
    },
    "go": {"build", "clean", "generate", "get", "install", "mod", "work"},
    "kubectl": {
        "annotate",
        "apply",
        "attach",
        "autoscale",
        "cordon",
        "create",
        "delete",
        "drain",
        "edit",
        "exec",
        "expose",
        "label",
        "patch",
        "replace",
        "rollout",
        "run",
        "scale",
        "set",
        "taint",
        "uncordon",
    },
    "npm": {"add", "ci", "install", "link", "remove", "uninstall", "update"},
    "pip": {"install", "uninstall"},
    "pip3": {"install", "uninstall"},
    "pnpm": {"add", "deploy", "install", "link", "remove", "self-update", "update"},
    "systemctl": {
        "daemon-reload",
        "disable",
        "edit",
        "enable",
        "isolate",
        "kill",
        "mask",
        "reenable",
        "reload",
        "restart",
        "revert",
        "set-default",
        "start",
        "stop",
        "unmask",
    },
    "yarn": {"add", "install", "link", "remove", "set", "unlink", "upgrade"},
}
# Nested Git operations, separated into writes and deletions. Stash pop requires both.
_GIT_NESTED = {
    "remote": (
        {"add", "rename", "set-branches", "set-head", "set-url", "update"},
        {"prune", "remove", "rm"},
    ),
    "stash": (
        {None, "apply", "branch", "create", "export", "import", "push", "save", "store"},
        {"clear", "drop"},
    ),
    "worktree": ({"add", "lock", "move", "repair", "unlock"}, {"prune", "remove"}),
}
_DOCKER_LIFECYCLE = {"create", "kill", "pause", "restart", "rm", "run", "start", "stop", "unpause"}
_DOCKER_WRITE_SUBCOMMANDS = {
    "compose": _DOCKER_LIFECYCLE | {"build", "cp", "down", "pull", "push", "scale", "up", "watch"},
    "container": _DOCKER_LIFECYCLE | {"attach", "commit", "cp", "prune", "rename", "update"},
    "image": {"build", "import", "load", "prune", "pull", "push", "rm", "tag"},
    "network": {"connect", "create", "disconnect", "prune", "rm"},
    "volume": {"create", "prune", "rm", "update"},
    "system": {"prune"},
}
_DOCKER_EXEC_COMMANDS = (
    ["docker", "exec"],
    ["docker", "container", "exec"],
    ["docker", "compose", "exec"],
)
_FIND_WRITE_ACTIONS = {
    "-delete",
    "-exec",
    "-execdir",
    "-fls",
    "-fprint",
    "-fprint0",
    "-fprintf",
    "-ok",
    "-okdir",
}
_CURL_WRITE_OPTIONS = {
    "--data",
    "--data-ascii",
    "--data-binary",
    "--data-raw",
    "--data-urlencode",
    "--form",
    "--form-string",
    "--json",
    "--output",
    "--remote-name",
    "--remote-name-all",
    "--upload-file",
    "-F",
    "-O",
    "-T",
    "-d",
    "-o",
}
_MUTATING_HTTP_METHODS = {"DELETE", "PATCH", "POST", "PUT"}
_READ_PATH_COMMANDS = {
    "cat",
    "cmp",
    "head",
    "ls",
    "readlink",
    "realpath",
    "sha256sum",
    "stat",
    "tail",
    "wc",
}
_OPTIONS_WITH_VALUES = {
    "cmp": {"-i", "--ignore-initial", "-n", "--bytes"},
    "head": {"-c", "--bytes", "-n", "--lines"},
    "ls": {"-I", "--ignore", "-w", "--width"},
    "realpath": {"--relative-base", "--relative-to"},
    "stat": {"-c", "--format", "--printf"},
    "tail": {"-c", "--bytes", "-n", "--lines", "--pid", "-s", "--sleep-interval"},
}
_OUTPUT_REDIRECT = re.compile(r"^\s*(?:\d+)?\s*(&>>|&>|>>|>\||<>|>&|>|<<-?|<<<|<&|<)")
_NODE = {"node", "nodejs"}
_NODE_INLINE = {"-e", "--eval", "-p", "--print"}
_INTERPRETERS = {"bash", "dash", "perl", "python", "python3", "ruby", "sh"} | _NODE
_DYNAMIC_SHELL_NODES = {
    "expansion",
    "simple_expansion",
    "command_substitution",
    "process_substitution",
    "arithmetic_expansion",
}
_PREFIX_ARITY = {
    ("aws",): 3,
    ("az",): 3,
    ("bun",): 2,
    ("bun", "run"): 3,
    ("cargo",): 2,
    ("gcloud",): 3,
    ("gh",): 3,
    ("git",): 2,
    ("git", "config"): 3,
    ("git", "remote"): 3,
    ("git", "stash"): 3,
    ("go",): 2,
    ("kubectl",): 2,
    ("npm",): 2,
    ("npm", "exec"): 3,
    ("npm", "init"): 3,
    ("npm", "run"): 3,
    ("pip",): 2,
    ("pnpm",): 2,
    ("pnpm", "exec"): 3,
    ("pnpm", "run"): 3,
    ("python",): 2,
    ("terraform",): 2,
    ("terraform", "workspace"): 3,
    ("yarn",): 2,
    ("yarn", "run"): 3,
}
_MAX_PREFIX_KEY = max(map(len, _PREFIX_ARITY))


def _option_present(arguments: list[str], options: set[str]) -> bool:
    return any(
        (arg.partition("=")[0] if arg.startswith("--") else arg) in options for arg in arguments
    )


def _short_option_present(arguments: list[str], options: set[str]) -> bool:
    return any(
        argument.startswith(option) and argument != option
        for argument in arguments
        for option in options
        if option.startswith("-") and not option.startswith("--")
    )


def _subcommand(arguments: list[str], value_options: set[str]) -> str | None:
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == "--":
            return arguments[index + 1] if index + 1 < len(arguments) else None
        if argument in value_options:
            index += 2
            continue
        if argument.startswith("-"):
            index += 1
            continue
        return argument
    return None


def _git_clean_dry_run(arguments: list[str]) -> bool:
    # GNU getopt can stop at operands under this host setting; never exempt a partial parse.
    if os.environ.get("POSIXLY_CORRECT"):
        return False
    try:
        _, remaining = getopt.getopt(
            arguments,
            "C:c:",
            [
                "git-dir=",
                "work-tree=",
                "namespace=",
                "config-env=",
                "no-pager",
                "paginate",
                "bare",
                "literal-pathspecs",
                "glob-pathspecs",
                "noglob-pathspecs",
                "icase-pathspecs",
                "no-optional-locks",
                "no-replace-objects",
            ],
        )
        if remaining[:1] != ["clean"]:
            return False
        options, _ = getopt.gnu_getopt(
            remaining[1:],
            "dfinqxXe:",
            ["dry-run", "force", "interactive", "quiet", "exclude="],
        )
    except getopt.GetoptError:
        return False
    return any(option in {"-n", "--dry-run"} for option, _ in options) and not any(
        option in {"-i", "--interactive"} for option, _ in options
    )


def _git_deletion_requested(subcommand: str, arguments: list[str]) -> bool:
    value_options = (
        {"--repo", "--receive-pack", "--exec", "--push-option", "--recurse-submodules"}
        if subcommand == "push"
        else {
            "--set-upstream-to",
            "--contains",
            "--no-contains",
            "--merged",
            "--no-merged",
            "--sort",
            "--points-at",
            "--format",
        }
    )
    operands = []
    repository_option = False
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == "--":
            operands.extend(arguments[index + 1 :])
            break
        if argument.startswith("--"):
            option, separator, _value = argument.partition("=")
            if option == "--delete" or subcommand == "push" and option in {"--prune", "--mirror"}:
                return True
            repository_option |= subcommand == "push" and option == "--repo"
            if option in value_options and not separator:
                index += 1
        elif argument.startswith("-") and argument != "-":
            for offset, option in enumerate(argument[1:], start=1):
                if option == "d" or subcommand == "branch" and option == "D":
                    return True
                if option == ("o" if subcommand == "push" else "u"):
                    if offset == len(argument) - 1:
                        index += 1
                    break
        else:
            operands.append(argument)
        index += 1
    refspecs = operands if repository_option else operands[1:]
    return subcommand == "push" and any(re.fullmatch(r"\+?:.+", value) for value in refspecs)


def _xargs_payload(
    arguments: list[str], depth: int = 0
) -> tuple[list[str], list[tuple[str, int, str]]] | None:
    """Return static argv and read-source operands with their original indices and kinds."""
    if depth > 8:
        return None
    required = {
        "--arg-file",
        "--delimiter",
        "--max-args",
        "--max-procs",
        "--max-chars",
        "--process-slot-var",
    }
    optional = {"--eof", "--replace", "--max-lines"}
    flags = {
        "--null",
        "--open-tty",
        "--interactive",
        "--no-run-if-empty",
        "--verbose",
        "--exit",
        "--show-limits",
        "--help",
        "--version",
    }
    files = []
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == "--":
            index += 1
            break
        if argument == "-" or not argument.startswith("-"):
            break
        if argument.startswith("--"):
            option, separator, value = argument.partition("=")
            if option in required:
                if not separator:
                    index += 1
                    if index == len(arguments):
                        return None
                    value = arguments[index]
                if option == "--arg-file":
                    files.append((value, index, "input"))
            elif option not in optional and (option not in flags or separator):
                return None
        else:
            for offset, option in enumerate(argument[1:], start=1):
                if option in "0oprtx":
                    continue
                if option not in "adEILnPseil":
                    return None
                value = argument[offset + 1 :]
                if not value and option not in "eil":
                    index += 1
                    if index == len(arguments):
                        return None
                    value = arguments[index]
                if option == "a":
                    files.append((value, index, "input"))
                break
        index += 1
    payload = arguments[index:] or ["echo"]
    if "/" in payload[0]:
        files.append((payload[0], index, "executable"))
    if Path(payload[0]).name == "xargs":
        nested = _xargs_payload(payload[1:], depth + 1)
        if nested is not None:
            files.extend((path, index + 1 + offset, kind) for path, offset, kind in nested[1])
    return payload, files


def _docker_command(arguments: list[str]) -> tuple[list[str], list[str]] | None:
    # Classification and reusable prefixes must agree on the operation, not option values.
    semantic = ["docker"]
    value_options = {
        "--config",
        "--context",
        "-c",
        "--host",
        "-H",
        "--log-level",
        "-l",
        "--tlscacert",
        "--tlscert",
        "--tlskey",
    }
    flags = {"--debug", "-D", "--help", "-h", "--tls", "--tlsverify", "--version", "-v"}
    while arguments:
        argument = arguments[0]
        # Peel known boolean short flags before handling an optional value-taking option.
        while len(argument) > 2 and argument[:2] in flags and argument[2] not in "=-":
            argument = "-" + argument[2:]
        option = argument.partition("=")[0]
        if argument == "--":
            arguments = arguments[1:]
            if not arguments:
                return None
        elif argument in value_options:
            if len(arguments) < 2:
                return None
            arguments = arguments[2:]
            continue
        elif (
            option in value_options
            or option in flags
            or _short_option_present([argument], value_options)
        ):
            arguments = arguments[1:]
            continue
        elif argument.startswith("-"):
            # Unknown option arity cannot yield a trustworthy operation or prefix.
            return None
        semantic.append(arguments[0])
        arguments = arguments[1:]
        if len(semantic) == 3 or semantic[1] not in _DOCKER_WRITE_SUBCOMMANDS:
            return semantic, arguments
        if semantic[1] == "compose":
            value_options |= {
                "--ansi",
                "--env-file",
                "--file",
                "-f",
                "--parallel",
                "--profile",
                "--progress",
                "--project-directory",
                "--project-name",
                "-p",
            }
            flags |= {"--all-resources", "--compatibility", "--dry-run"}
    return (semantic, arguments) if len(semantic) == 1 else None


def _docker_exec_payload(
    arguments: list[str], *, compose: bool
) -> tuple[list[str], list[str]] | None:
    value_options = {"--env", "-e", "--user", "-u", "--workdir", "-w"}
    value_options |= {"--index"} if compose else {"--env-file", "--detach-keys"}
    flags = {"--detach", "-d", "--interactive", "-i", "--tty", "-t"}
    if compose:
        flags |= {"--no-TTY", "-T"}
    host_files = []
    while arguments:
        argument = arguments[0]
        if argument == "--":
            arguments = arguments[1:]
            break
        if not argument.startswith("-"):
            break
        while len(argument) > 2 and argument[:2] in flags and argument[2] not in "=-":
            argument = "-" + argument[2:]
        option, separator, value = argument.partition("=")
        if option in value_options:
            if not separator:
                if len(arguments) < 2:
                    return None
                value = arguments[1]
                arguments = arguments[1:]
            if option == "--env-file":
                host_files.append(value)
        elif option in flags and (not separator or value in {"true", "false"}):
            pass
        elif any(
            argument.startswith(option) and argument != option for option in ("-e", "-u", "-w")
        ):
            pass
        else:
            # Unknown option arity and privileged execution retain the write classification.
            return None
        arguments = arguments[1:]
    if len(arguments) < 2 or not arguments[0] or not arguments[1] or arguments[1].startswith("-"):
        return None
    return arguments[1:], host_files


def _ssh_payload(arguments: list[str]) -> tuple[str, list[str]] | None:
    try:
        options, remaining = getopt.getopt(arguments, "1246AaCfgKknqTtvXxYyb:c:e:i:J:l:m:o:p:")
    except getopt.GetoptError:
        return None
    if (
        len(remaining) < 2
        or not remaining[0]
        or not remaining[1].strip()
        or remaining[1].startswith("-")
    ):
        return None
    for option, value in options:
        if option == "-o" and re.split(r"[=\s]", value.strip(), maxsplit=1)[0].lower() in {
            "controlmaster",
            "controlpath",
            "dynamicforward",
            "knownhostscommand",
            "localcommand",
            "localforward",
            "proxycommand",
            "remotecommand",
            "remoteforward",
            "sessiontype",
        }:
            return None
    # shortcut: implicit SSH config stays opaque; inspect it when config effects need enforcement.
    return " ".join(remaining[1:]), [value for option, value in options if option == "-i"]


def _docker_run_host_paths(arguments: list[str]) -> list[str] | None:
    value_options = {"--mount", "--volume", "-v", "--workdir", "-w"}
    flags = {
        "--detach",
        "-d",
        "--init",
        "--interactive",
        "-i",
        "--read-only",
        "--rm",
        "--tty",
        "-t",
    }
    host_paths = []
    while arguments:
        argument = arguments[0]
        if argument == "--":
            return host_paths if len(arguments) > 1 else None
        if not argument.startswith("-"):
            return host_paths
        while len(argument) > 2 and argument[:2] in flags and argument[2] not in "=-":
            argument = "-" + argument[2:]
        option, separator, value = argument.partition("=")
        if option in value_options:
            if not separator:
                if len(arguments) < 2:
                    return None
                value = arguments[1]
                arguments = arguments[1:]
            if option in {"--volume", "-v"}:
                parts = value.split(":")
                if len(parts) not in {1, 2, 3} or not all(parts):
                    return None
                if len(parts) > 1 and parts[0].startswith(("/", "./", "../")):
                    host_paths.append(parts[0])
            elif option == "--mount":
                fields = dict(field.split("=", 1) for field in value.split(",") if "=" in field)
                if fields.get("type") == "bind":
                    source = fields.get("source") or fields.get("src")
                    if not source:
                        return None
                    host_paths.append(source)
        elif option in flags and (not separator or value in {"true", "false"}):
            pass
        else:
            return None
        arguments = arguments[1:]
    return None


def _container_command_categories(
    tokens: list[str], depth: int, stdin: Node | None = None
) -> set[str]:
    # ponytail: bound wrapper nesting; unfamiliar shell forms keep the former write class.
    if depth > 8 or not tokens or any(c in tokens[0] for c in "$`*?[]{}~"):
        return {"write"}
    executable = Path(tokens[0]).name
    if executable == "env":
        # Preserve the wrapper's write floor and detect deletion in its command.
        for i, arg in enumerate(tokens[1:], 1):
            if "=" not in arg and not arg.startswith("-"):
                return {"write"} | _container_command_categories(tokens[i:], depth + 1, stdin)
        return {"write"}
    if executable == "xargs":
        payload = _xargs_payload(tokens[1:])
        return (
            {"write"} if payload is None else _container_command_categories(payload[0], depth + 1)
        )
    if executable not in {"sh", "bash", "dash"}:
        if tokens[0] == "." or executable in {"sudo", "eval", "exec", "command", "source"}:
            return {"write"}
        return _command_categories(tokens, depth=depth, stdin=stdin)
    if len(tokens) < 3 or not re.fullmatch(r"-[elux]*c[elux]*", tokens[1]) or "\\\n" in tokens[2]:
        return {"write"}
    source = tokens[2].encode("utf-8")
    try:
        root = _parse_shell(tokens[2])
    except AgentError as exc:
        if exc.code != "process.invalidSyntax":
            raise
        return {"write"}
    categories: set[str] = set()
    if _nodes(root, "expansion", "simple_expansion", "variable_assignment", "ansi_c_string"):
        categories.add("write")
    for redirect in _nodes(root, "file_redirect"):
        match = _OUTPUT_REDIRECT.match(_node_text(source, redirect))
        if match is None:
            categories.add("write")
            continue
        operator = match.group(1)
        if ">" in operator:
            destination = redirect.child_by_field_name("destination")
            if (
                operator != ">&"
                or destination is None
                or not re.fullmatch(r"\d+-?|-", _node_text(source, destination))
            ):
                # Remote/container /dev/null cannot use the host's verified discard exemption.
                categories.add("write")
                if _clearing_redirect(source, redirect, operator):
                    categories.add("delete")
    commands = _nodes(root, "command")
    if len(commands) > 64:
        categories.add("write")
    for command in commands:
        words, stdin = _command_parts(command)
        inner = _command_tokens(source, words)
        if inner is None or len(inner) != len(words):
            categories.add("write")
            continue
        if Path(inner[0]).name in {
            "docker",
            "ssh",
            "sh",
            "bash",
            "dash",
        } and _unresolved_wrapper_words(source, words):
            categories.add("write")
        categories.update(_container_command_categories(inner, depth + 1, stdin))
    return categories or {"read"}


def _clearing_redirect(source: bytes, redirect: Node, operator: str) -> bool:
    if operator not in {">", ">|", "&>", ">&"}:
        return False
    parent = redirect.parent
    body = (
        parent
        if parent is not None and parent.type == "command"
        else parent.child_by_field_name("body")
        if parent is not None
        else None
    )
    if body is None:
        return True
    tokens = _command_tokens(source, _command_parts(body)[0]) if body.type == "command" else None
    return tokens in ([":"], ["true"], ["printf", ""])


def _python_command(arguments: list[str]) -> tuple[str, list[str]] | None:
    # Stop at the execution operand: subsequent options belong to the script/module.
    while arguments:
        argument, *remaining = arguments
        if argument == "--":
            return "script", remaining
        if argument == "-" or not argument.startswith("-"):
            return "script", arguments
        if argument in {"--help", "--help-env", "--help-xoptions", "--help-all", "--version"}:
            return "", []
        for index, option in enumerate(argument[1:], start=1):
            if option in "cmWX":
                value = argument[index + 1 :]
                if not value:
                    if not remaining:
                        return None
                    value, *remaining = remaining
                if option in "cm":
                    return option, [value, *remaining]
                break
            if option in "hV?":
                return "", []
            if option not in "bBdEiIOPqRsSuvx":
                return None
        arguments = remaining
    return "", []


def _curl_options(arguments: list[str]) -> Iterator[tuple[str, str, int]]:
    value_options = {
        "--url",
        "--user-agent",
        "--header",
        "--user",
        "--proxy-user",
        "--proxy",
        "--max-time",
        "--connect-timeout",
        "--retry",
        "--range",
        "--referer",
        "--cookie",
        "--cacert",
        "--cert",
        "--key",
        "--interface",
        "--resolve",
        "--connect-to",
        "--config",
        "--write-out",
        "--request",
        *(
            option
            for option in _CURL_WRITE_OPTIONS
            if option.startswith("--") and option not in {"--remote-name", "--remote-name-all"}
        ),
    }
    skip_next = False
    for index, argument in enumerate(arguments):
        if skip_next:
            skip_next = False
            continue
        if argument == "--":
            break
        option, separator, value = argument.partition("=")
        following = arguments[index + 1] if index + 1 < len(arguments) else ""
        if option in value_options:
            skip_next = not separator
            yield option, value if separator else following, index if separator else index + 1
        elif option.startswith("--") and option in _CURL_WRITE_OPTIONS:
            yield option, "", index
        elif argument.startswith("-") and not argument.startswith("--"):
            for offset, option in enumerate(argument[1:], start=1):
                if option == "O":
                    yield "-O", "", index
                elif option in "AbcCDeEFHKmPQrtTUuwxXyYzdo":
                    skip_next = offset == len(argument) - 1
                    value = argument[offset + 1 :] or following
                    yield "-" + option, value, index + 1 if skip_next else index
                    break
                # Only peel known switches; other options may consume the remaining text.
                elif option not in "#012346aBfgGiIjJklLMnNpRqsSvVZ":
                    break


def _python_effects(code: str) -> set[str]:
    # Inspect literal code only, never import it or follow names into user files.
    if len(code) > 32_768:
        return {"write"}
    try:
        tree = ast.parse(code)
    except (ValueError, SyntaxError, RecursionError):
        return {"write"}
    effects = set()
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        fn = call.func
        name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
        owner = getattr(fn.value, "id", None) if isinstance(fn, ast.Attribute) else None
        if name in {"unlink", "rmdir", "removedirs", "rmtree", "truncate"} or (
            name == "remove" and owner == "os"
        ):
            effects.add("delete")
        elif name in {"write_text", "write_bytes", "mkdir", "makedirs", "touch", "rename", "chmod"}:
            effects.add("write")
        elif name in {"copyfile", "copy2", "copytree", "move", "symlink_to", "hardlink_to"}:
            effects.add("write")
        elif (owner, name) in {("shutil", "copy"), ("os", "replace")}:
            effects.add("write")
        elif name == "open":
            # open(path, mode) and Path(...).open(mode) have different positions.
            pos = 0 if isinstance(fn, ast.Attribute) and owner not in {"io", "builtins"} else 1
            default = call.args[pos] if len(call.args) > pos else None
            mode = next((kw.value for kw in call.keywords if kw.arg == "mode"), default)
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
                if any(c in mode.value for c in "wax+"):
                    effects.add("write")
    return effects or {"read"}


def _node_inline(executable: str, arguments: list[str]) -> bool:
    return executable in _NODE and len(arguments) >= 2 and arguments[0] in _NODE_INLINE


def _node_effects(code: str) -> set[str]:
    # Only match call sites, not examples in literal strings or comments.
    code = re.sub(
        r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|//[^\n]*|/\*.*?(?:\*/|\Z)""",
        " ",
        code,
        flags=re.S,
    )
    calls = {name.removesuffix("Sync") for name in re.findall(r"\b(\w+)\s*\(", code)}
    effects = set()
    if calls & {"unlink", "rm", "rmdir", "truncate"}:
        effects.add("delete")
    if calls & {"writeFile", "appendFile", "createWriteStream", "mkdir", "rename", "copyFile"}:
        effects.add("write")
    return effects or {"read"}


def _command_categories(
    tokens: list[str],
    *,
    depth: int = 0,
    curl_discard_outputs: frozenset[int] = frozenset(),
    stdin: Node | None = None,
) -> set[str]:
    executable = Path(tokens[0]).name
    arguments = tokens[1:]
    if executable == "ssh":
        payload = _ssh_payload(arguments) if depth <= 8 else None
        return (
            {"write"}
            if payload is None
            else _container_command_categories(["sh", "-c", payload[0]], depth + 1)
        )
    if executable == "xargs":
        # Bound executor nesting; stdin-derived argv remains incomplete in inspection.
        if depth > 8:
            return {"write"}
        payload = _xargs_payload(arguments)
        return {"read"} if payload is None else _command_categories(payload[0], depth=depth + 1)
    if executable in {"sh", "bash", "dash"}:
        return (
            _container_command_categories(tokens, depth + 1)
            if len(tokens) >= 3 and re.fullmatch(r"-[elux]*c[elux]*", tokens[1])
            else {"read"}
        )
    if executable.startswith("python"):
        python = _python_command(arguments)
        if python is not None:
            mode, args = python
            if mode == "m" and args[0] == "pip":
                return _command_categories(args, depth=depth)
            if mode == "c":
                return _python_effects(args[0])
            if stdin is not None and (not mode or mode == "script" and args[:1] == ["-"]):
                return _python_effects(stdin.text.decode())
    if _node_inline(executable, arguments):
        return _node_effects(arguments[1])
    if executable in _NODE and stdin is not None and (not arguments or arguments[0] == "-"):
        return _node_effects(stdin.text.decode())
    if executable == "tar" and arguments:
        if "--delete" in arguments:
            return {"delete"}
        if "--remove-files" in arguments:
            return {"write", "delete"}
        modes = {"--create", "--extract", "--get", "--append", "--update", "--concatenate"}
        # Old-style tar options omit the leading dash; -f consumes the archive name.
        for i, arg in enumerate(arguments):
            if arg in modes or arg == "--catenate":
                return {"write"}
            if i == 0 or arg.startswith("-"):
                flags = arg.removeprefix("-").partition("f")[0]
                if flags.isalpha() and set(flags) & set("cxruA"):
                    return {"write"}
    if executable == "unzip" and arguments:
        if not re.fullmatch(r"-[qC]*[lptcvZ][qC]*", arguments[0]):
            return {"write"}
    if executable in {"awk", "gawk", "mawk"}:
        program = _subcommand(arguments, {"-F", "-v", "-f"})
        code = re.sub(r'"(?:\\.|[^"\\])*"|\([^()]*\)|#[^\n]*', " ", program or "")
        for statement in re.split(r"[;{}\n]", code):
            output = re.search(r"\bprintf?\b", statement)
            if output and ">" in statement[output.end() :]:
                return {"write"}
    if executable in _ALWAYS_DELETES:
        return {"delete"}
    if executable in _ALWAYS_WRITES:
        return {"write"}
    if executable == "docker":
        command = _docker_command(arguments)
        if command is None:
            return {"read"}
        semantic, remaining = command
        if len(semantic) == 1:
            return {"read"}
        if semantic in _DOCKER_EXEC_COMMANDS:
            payload = _docker_exec_payload(remaining, compose=semantic[1] == "compose")
            return (
                {"write"}
                if payload is None
                else _container_command_categories(payload[0], depth + 1)
            )
        group = semantic[1]
        if semantic[1:] in (
            ["save"],
            ["export"],
            ["image", "save"],
            ["container", "export"],
            ["compose", "config"],
        ):
            outputs = {"--output", "-o"}
            if group == "compose":
                outputs.add("--lock-image-digests")
            if _option_present(remaining, outputs) or _short_option_present(remaining, outputs):
                return {"write"}
        if group in _DOCKER_WRITE_SUBCOMMANDS:
            if semantic[2] not in _DOCKER_WRITE_SUBCOMMANDS[group]:
                return {"read"}
            return {"delete"} if semantic[2] in {"rm", "prune", "down"} else {"write"}
        if group in {"rm", "rmi"}:
            return {"delete"}
        return {"write"} if group in _WRITE_SUBCOMMANDS["docker"] else {"read"}
    if executable in _WRITE_SUBCOMMANDS:
        value_options = (
            {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
            if executable == "git"
            else {"--cache", "--prefix", "--registry", "--userconfig"}
            if executable in {"npm", "pnpm", "yarn"}
            else set()
        )
        subcommand = _subcommand(arguments, value_options)
        if executable == "git" and subcommand == "clean":
            return {"read"} if _git_clean_dry_run(arguments) else {"delete"}
        if subcommand in _WRITE_SUBCOMMANDS[executable]:
            if executable == "git" and subcommand == "reset" and "--hard" in arguments:
                return {"write", "delete"}
            if (
                executable == "git"
                and subcommand == "push"
                and _git_deletion_requested(
                    subcommand, arguments[arguments.index(subcommand) + 1 :]
                )
            ):
                return {"write", "delete"}
            return {"delete"} if subcommand in _DELETE_ACTIONS else {"write"}
        if executable == "git" and subcommand:
            remaining = arguments[arguments.index(subcommand) + 1 :]
            if subcommand == "branch":
                if set(remaining) & {
                    "--contains",
                    "--format",
                    "--list",
                    "--merged",
                    "--no-contains",
                    "--no-merged",
                    "--show-current",
                }:
                    return {"read"}
                if _git_deletion_requested(subcommand, remaining):
                    return {"delete"}
                flags = {"-c", "-C", "-d", "-D", "-m", "-M", "--copy", "--delete", "--move"}
                flags.update({"--edit-description", "--set-upstream-to", "--unset-upstream"})
            elif subcommand == "tag":
                if set(remaining) & {"-l", "--list"}:
                    return {"read"}
                if _option_present(remaining, {"-d", "--delete"}):
                    return {"delete"}
                flags = {"-a", "-f", "-s", "--force", "--sign"}
            if subcommand in {"branch", "tag"}:
                writes = any(arg in flags or not arg.startswith("-") for arg in remaining)
                return {"write"} if writes else {"read"}
            if subcommand == "config":
                options = set(arguments)
                if options & {"--unset", "--unset-all", "--rename-section", "--remove-section"}:
                    return {"write"} if "--rename-section" in arguments else {"delete"}
                if options & {"--get", "--get-all", "--get-regexp", "--list", "-l"}:
                    return {"read"}
                values = [arg for arg in remaining if not arg.startswith("-")]
                return {"write"} if len(values) > 1 else {"read"}
            if subcommand in _GIT_NESTED:
                nested = _subcommand(remaining, set())
                if subcommand == "stash" and nested == "pop":
                    return {"write", "delete"}
                writes, deletes = _GIT_NESTED[subcommand]
                if nested in deletes:
                    return {"delete"}
                return {"write"} if nested in writes else {"read"}
    if executable == "curl":
        categories = set()
        for option, value, index in _curl_options(arguments):
            if option in {"-o", "--output"}:
                if value != "-" and index not in curl_discard_outputs:
                    categories.add("write")
            elif option in _CURL_WRITE_OPTIONS:
                categories.add("write")
            elif option in {"-X", "--request"} and value.upper() in _MUTATING_HTTP_METHODS:
                categories.add("delete" if value.upper() == "DELETE" else "write")
        return categories or {"read"}
    if executable == "dd" and any(argument.startswith("of=") for argument in arguments):
        return {"write"}
    if executable == "find" and any(argument in _FIND_WRITE_ACTIONS for argument in arguments):
        categories = {"delete"} if "-delete" in arguments else set()
        if any(argument in {"-fls", "-fprint", "-fprint0", "-fprintf"} for argument in arguments):
            categories.add("write")
        for index, argument in enumerate(arguments):
            if argument in {"-exec", "-execdir", "-ok", "-okdir"}:
                end = next(
                    (
                        end
                        for end in range(index + 1, len(arguments))
                        if arguments[end] == ";"
                        or (
                            arguments[end] == "+"
                            and argument in {"-exec", "-execdir"}
                            and end > index + 1
                            and arguments[end - 1] == "{}"
                        )
                    ),
                    len(arguments),
                )
                payload = arguments[index + 1 : end]
                nested = (
                    _command_categories(payload, depth=depth + 1)
                    if payload and depth < 8
                    else {"write"}
                )
                categories.update(nested if nested != {"read"} else {"write"})
        return categories or {"write"}
    if executable in {"perl", "sed"} and any(
        argument == "-i"
        or (argument.startswith("-i") and not argument.startswith("--"))
        or argument.startswith("--in-place")
        for argument in arguments
    ):
        return {"write"}
    if executable == "sort" and _option_present(arguments, {"-o", "--output"}):
        return {"write"}
    if executable == "printf" and (
        _option_present(arguments, {"-v"})
        or _short_option_present(arguments, {"-v"})
        or any(
            re.search(
                r"%(?:\d+\$)?[-+ #0']*(?:\*|\d+)?(?:\.(?:\*|\d+))?"
                r"(?:hh|h|ll|l|j|z|t|L)?n",
                argument,
            )
            for argument in arguments
        )
    ):
        return {"write"}
    if executable == "wget":
        writes = "--spider" not in arguments and not any(
            argument in {"-O", "--output-document"}
            and index + 1 < len(arguments)
            and arguments[index + 1] == "-"
            for index, argument in enumerate(arguments)
        )
        return {"write"} if writes else {"read"}
    return {"read"}


def _path_operands(tokens: list[str], depth: int = 0) -> list[tuple[str, str, bool]]:
    executable = Path(tokens[0]).name
    arguments = tokens[1:]
    if executable == "xargs":
        if depth > 8:
            return []
        payload = _xargs_payload(arguments)
        if payload is None:
            return []
        # Read sources are retained separately so executable symlink chains use the
        # ordinary executable resolver, not generic no-follow content inspection.
        return _path_operands(payload[0], depth + 1)
    if tokens[0] in {".", "source"}:
        return [(arguments[0], "source", True)] if arguments else []
    if executable == "find":
        paths = []
        for argument in arguments:
            if argument.startswith("-") or argument in {"!", "(", ")"}:
                break
            paths.append((argument, "path", True))
        return paths
    if executable == "git":
        return [
            (arguments[index + 1], "path", True)
            for index, argument in enumerate(arguments[:-1])
            if argument == "-C"
        ]
    if executable.startswith("python"):
        python = _python_command(arguments)
        if python is not None:
            if python[0] != "script" or not python[1] or python[1][0] == "-":
                return []
            return [(python[1][0], "script", True)]
    if executable in _INTERPRETERS or executable.startswith("python"):
        if _node_inline(executable, arguments):
            return []
        if any(argument in {"-c", "--command", "-e", "--eval"} for argument in arguments):
            return []
        script = next((argument for argument in arguments if not argument.startswith("-")), None)
        return [(script, "script", True)] if script else []
    if executable not in _READ_PATH_COMMANDS:
        return []
    operands = []
    skip_next = False
    for argument in arguments:
        if skip_next:
            skip_next = False
            continue
        option = argument.split("=", 1)[0]
        if option in _OPTIONS_WITH_VALUES.get(executable, set()):
            skip_next = "=" not in argument
            continue
        if argument.startswith("-"):
            continue
        operands.append((argument, "path", True))
    return operands


def _nodes(root: Node, *node_types: str) -> list[Node]:
    result: list[Node] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in node_types:
            result.append(node)
        stack.extend(reversed(node.children))
    return result


def _node_text(source: bytes, node: Node) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8")


def _parse_shell(command: str) -> Node:
    if len(command) > 256 * 1024:
        raise AgentError("process.inspectionLimitExceeded", "Shell inspection exceeds its limits")
    source = command.encode("utf-8")
    parser = Parser(_BASH_LANGUAGE)
    root = parser.parse(source).root_node
    if root.has_error:
        normalized = bytearray(source)
        redirect_starts = {node.start_byte for node in _nodes(root, "file_redirect")}
        # The grammar misses POSIX <>. Change only its proven redirect operator,
        # preserving byte offsets so inspection and execution still use the original text.
        for error in _nodes(root, "ERROR"):
            start, end = error.start_byte, error.end_byte
            if (
                source[start:end] == b"<"
                and source[start : end + 1] == b"<>"
                and (
                    end in redirect_starts
                    or (
                        error.parent.type == "file_redirect"
                        and any(
                            child.type == ">" and child.start_byte == end
                            for child in error.parent.children
                        )
                    )
                )
            ):
                normalized[start] = ord(">")
            elif (
                source[start:end] == b">"
                and source[start - 1 : end] == b"<>"
                and error.parent.type == "file_redirect"
                and any(
                    child.type == "<" and child.end_byte == start for child in error.parent.children
                )
            ):
                normalized[start - 1] = ord(">")
        if normalized != source:
            root = parser.parse(bytes(normalized)).root_node
        if root.has_error:
            raise AgentError("process.invalidSyntax", "Shell command has invalid syntax")
    return root


def _has_ansi_quoting(word: Node) -> bool:
    # Quote fragments belong to this word; substitutions have their own command owners.
    return word.type == "ansi_c_string" or (
        word.type in {"command_name", "concatenation", "string"}
        and any(_has_ansi_quoting(child) for child in word.named_children)
    )


def _command_tokens(source: bytes, words: list[Node]) -> list[str] | None:
    if any(_has_ansi_quoting(word) for word in words):
        return None
    try:
        tokens = shlex.split(
            " ".join(_node_text(source, word) for word in words), comments=False, posix=True
        )
    except ValueError:
        return None
    return tokens or None


def _command_parts(node: Node) -> tuple[list[Node], Node | None]:
    words = [
        child
        for index, child in enumerate(node.children)
        if node.field_name_for_child(index) in {"name", "argument"}
    ]
    redirects = list(node.children_by_field_name("redirect"))
    if (
        node.parent.type == "redirected_statement"
        and node.parent.child_by_field_name("body") == node
    ):
        redirects.extend(node.parent.children_by_field_name("redirect"))
    stdin = None
    for redirect in redirects:
        # Repeated destinations after the first word are argv, not redirect targets.
        if redirect.type == "file_redirect":
            words.extend(redirect.children_by_field_name("destination")[1:])
        else:
            words.extend(redirect.children_by_field_name("argument"))
            if redirect.type == "heredoc_redirect":
                fd = redirect.child_by_field_name("descriptor")
                if fd is None or fd.text == b"0":
                    stdin = next(
                        (c for c in redirect.named_children if c.type == "heredoc_body"), None
                    )
    return sorted(words, key=lambda word: word.start_byte), stdin


def _unresolved_wrapper_words(source: bytes, words: list[Node]) -> bool:
    if any(_nodes(word, "ansi_c_string", *_DYNAMIC_SHELL_NODES) for word in words) or (
        words and b"\\\n" in source[words[0].start_byte : words[-1].end_byte]
    ):
        return True
    stack = list(words)
    while stack:
        word = stack.pop()
        if word.type in {"raw_string", "string"}:
            continue
        if not word.children and any(c in _node_text(source, word) for c in "*?[]{}~"):
            return True
        stack.extend(word.children)
    return False


def _command_prefix(tokens: list[str]) -> list[str] | None:
    if "/" in tokens[0]:
        return None
    executable = tokens[0]
    if executable in {"xargs", "ssh"}:
        return None
    arguments = tokens[1:]
    if executable.startswith("python"):
        python = _python_command(arguments)
        if python is None or python[0] == "c":
            return None
        if python[0] == "m":
            return [executable, python[1][0]]
    if executable == "docker":
        command = _docker_command(arguments)
        if command is not None and command[0] in _DOCKER_EXEC_COMMANDS:
            return None
        return command[0] if command is not None and len(command[0]) > 1 else None
    if _node_inline(executable, arguments):
        return None
    if executable in {"eval", "exec"} or (
        (executable in _INTERPRETERS or executable.startswith("python"))
        and any(option in arguments for option in {"-c", "--command", "-e", "--eval"})
    ):
        return None
    if executable == "git":
        while arguments and arguments[0].startswith("-"):
            option = arguments[0]
            if option == "-C":
                if len(arguments) < 2:
                    return None
                arguments = arguments[2:]
            elif option in {"--no-pager", "--literal-pathspecs"}:
                arguments = arguments[1:]
            else:
                return None
    elif arguments and arguments[0].startswith("-") and (executable,) in _PREFIX_ARITY:
        return [executable]

    semantic = [executable, *(token for token in arguments if not token.startswith("-"))]
    for length in range(min(len(semantic), _MAX_PREFIX_KEY), 0, -1):
        arity = _PREFIX_ARITY.get(tuple(semantic[:length]))
        if arity is not None:
            return semantic[:arity]
    if executable.startswith("python"):
        return semantic[:2]
    return semantic[:1]


class ProcessRunner:
    def __init__(self, config: AgentConfig, filesystem: Filesystem) -> None:
        try:
            self.shell = (
                self._resolve_executable(config.shell_executable)
                if config.shell_executable is not None
                else None
            )
        except AgentError as exc:
            raise ValueError("configured executable is unavailable") from exc
        self.default_timeout = config.default_timeout_seconds
        self.max_timeout = config.max_timeout_seconds
        self.interactive_timeout = config.interactive_shell_timeout_seconds
        self.max_output = config.max_output_bytes
        self.filesystem = filesystem

    @staticmethod
    def _resolve_executable(path: Path) -> Path:
        try:
            canonical = path.resolve(strict=True)
            metadata = canonical.stat(follow_symlinks=False)
        except OSError as exc:
            raise AgentError("process.unavailable", "Configured executable is unavailable") from exc
        if not stat.S_ISREG(metadata.st_mode) or not os.access(canonical, os.X_OK):
            raise AgentError("process.unavailable", "Configured executable is unavailable")
        return canonical

    def _cwd(self, current_directory: str) -> tuple[str, int]:
        self.filesystem.resolve_directory(current_directory)
        with self.filesystem._root_fd() as root_fd:
            directory_fd = self.filesystem._open_dir(root_fd, _parts(current_directory))
        return descriptor_cwd(directory_fd), directory_fd

    def inspect_shell(
        self, command: str, current_directory: str, *, resolve_paths: bool = True
    ) -> dict:
        current = (
            self.filesystem.resolve_directory(current_directory)["path"]
            if resolve_paths
            else _path(_parts(current_directory))
        )
        targets: list[dict] = []
        commands: list[dict] = []
        analysis_complete = resolve_paths
        extraction_complete = True
        required_categories: set[str] = set()
        unsupported_target_quoting = False

        def result() -> dict:
            if unsupported_target_quoting:
                raise AgentError(
                    "process.unsupportedTargetQuoting", "Shell path target uses unsupported quoting"
                )
            if not extraction_complete:
                for unit in commands:
                    unit.pop("prefix", None)
            writes = bool(required_categories & {"write", "delete"})
            result = {
                "targets": targets,
                "analysisComplete": analysis_complete and extraction_complete,
                "readOnly": not writes,
                "classification": "write" if writes else "read",
                "commands": commands,
                "requiredCategories": [
                    category
                    for category in ("read", "write", "delete")
                    if category in (required_categories or {"read"})
                ],
            }
            result["inspectionRevision"] = self._inspection_revision(
                {"command": command, "currentDirectory": current, **result}
            )
            return result

        root = _parse_shell(command)
        if not command.strip():
            analysis_complete = False
            return result()
        source = command.encode("utf-8")

        seen_targets: dict[tuple[str, str, str | None], dict] = {}

        def retain(target: dict, kind: str, access: str | None = None) -> None:
            target_kind = target.pop("targetKind", None)
            target["kind"] = (
                "directory"
                if target_kind == "directory" and kind not in {"toolchain_metadata", "discard"}
                else kind
            )
            if access is not None:
                target["access"] = access
            key = (target["path"], target["kind"], target.get("access"))
            if key in seen_targets:
                if "listingFingerprint" in target:
                    previous = seen_targets[key]
                    previous["listingFingerprint"] = hashlib.sha256(
                        (
                            previous.get("listingFingerprint", "") + target["listingFingerprint"]
                        ).encode()
                    ).hexdigest()
                return
            if len(targets) >= 256:
                raise AgentError(
                    "process.inspectionLimitExceeded", "Shell inspection exceeds its limits"
                )
            seen_targets[key] = target
            targets.append(target)

        def add(
            path: str,
            kind: str,
            *,
            access: str,
            must_exist: bool,
            literal: bool = True,
        ) -> None:
            nonlocal analysis_complete
            if not literal and any(c in path for c in "$`*?[]{}~"):
                analysis_complete = False
                # Keep the literal parent visible when expansion is unresolved.
                path = path.rpartition("/")[0]
                if not path or any(c in path for c in "$`*?[]{}~"):
                    return
                kind, must_exist = "directory", True
            # Missing literals still carry their absolute path for policy checks. Hard
            # no-follow/access errors must not be mistaken for incomplete analysis.
            target = (
                self.filesystem.resolve_path_target(path, current, must_exist=False)
                if resolve_paths
                else {"path": _path(_parts(posixpath.normpath(posixpath.join(current, path))))}
            )
            if must_exist and "mode" not in target:
                analysis_complete = False
            retain(target, kind, access)

        def discard(path: str) -> None:
            if not resolve_paths:
                retain({"path": path}, "discard")
                return
            target = self.filesystem.resolve_path_target(path, current, must_exist=True)
            null_device = os.makedev(3, 2) if sys.platform == "darwin" else os.makedev(1, 3)
            if not stat.S_ISCHR(target["mode"]) or target["rdev"] != null_device:
                raise AgentError("path.unsupportedType", "Discard target is not the null device")
            retain(target, "discard")

        command_nodes = _nodes(root, "command")
        if len(command_nodes) > 64:
            extraction_complete = False
        units = []
        dynamic_types = _DYNAMIC_SHELL_NODES
        for node in command_nodes:
            words, stdin = _command_parts(node)
            tokens = _command_tokens(source, words)
            serializable = tokens is not None
            if tokens is None:
                extraction_complete = False
                tokens = []
                for word in words:
                    if _has_ansi_quoting(word):
                        tokens.append(_node_text(source, word))
                        continue
                    try:
                        values = shlex.split(_node_text(source, word), comments=False, posix=True)
                    except ValueError:
                        values = []
                    tokens.append(values[0] if len(values) == 1 else "$unresolved")
            output_indices = set()
            discard_indices = set()
            if tokens and Path(tokens[0]).name == "xargs":
                # Input can append arbitrary paths/argv; no reusable prefix proves them safe.
                analysis_complete = False
                payload = _xargs_payload(tokens[1:])
                if payload is not None:
                    for path, index, kind in payload[1]:
                        output_indices.add(index + 1)
                        if index + 1 >= len(words):
                            continue
                        word = words[index + 1]
                        if _has_ansi_quoting(word):
                            unsupported_target_quoting = True
                        elif kind == "executable" and not _unresolved_wrapper_words(source, [word]):
                            executable_targets = (
                                self.filesystem.resolve_executable_targets(path, current)
                                if resolve_paths
                                else [{"path": posixpath.normpath(posixpath.join(current, path))}]
                            )
                            for target in executable_targets:
                                retain(target, "executable", "read")
                        else:
                            add(
                                path,
                                kind,
                                access="read",
                                must_exist=True,
                                literal=not _unresolved_wrapper_words(source, [word]),
                            )
            if tokens and Path(tokens[0]).name == "curl":
                for option, path, index in _curl_options(tokens[1:]):
                    if option not in {"-o", "--output"} or index + 1 >= len(words):
                        continue
                    word = words[index + 1]
                    output_indices.add(index + 1)
                    if _has_ansi_quoting(word):
                        unsupported_target_quoting = True
                        continue
                    static = not _nodes(word, *dynamic_types)
                    if static and path == "/dev/null":
                        discard(path)
                        discard_indices.add(index)
                    elif path and path != "-":
                        add(
                            path,
                            "output",
                            access="write",
                            must_exist=False,
                            literal=static and word.type in {"raw_string", "string"},
                        )
            categories = (
                _command_categories(
                    tokens, curl_discard_outputs=frozenset(discard_indices), stdin=stdin
                )
                if tokens
                else {"read"}
            )
            docker = (
                _docker_command(tokens[1:]) if tokens and Path(tokens[0]).name == "docker" else None
            )
            if (
                tokens
                and (
                    Path(tokens[0]).name == "ssh"
                    or docker is not None
                    and docker[0] in _DOCKER_EXEC_COMMANDS
                )
                and (
                    not serializable
                    or len(tokens) != len(words)
                    or _unresolved_wrapper_words(source, words)
                )
            ):
                categories.add("write")
            required_categories.update(categories)
            unit_writes = bool(categories & {"write", "delete"})
            if not tokens:
                continue
            if Path(tokens[0]).name.startswith("python") and _python_command(tokens[1:]) is None:
                extraction_complete = False
            if len(words) != len(tokens) or any(c in tokens[0] for c in "*?[]{}~"):
                extraction_complete = False
            command_unit = {
                "tokens": tokens,
                "classification": "write" if unit_writes else "read",
            }
            if (
                not serializable
                or len(commands) >= 64
                or len(tokens) > 256
                or any(
                    not token
                    or len(token) > 1_024
                    or any(
                        (ord(c) < 32 and not (index > 0 and c in "\n\t")) or 127 <= ord(c) <= 159
                        for c in token
                    )
                    for index, token in enumerate(tokens)
                )
            ):
                extraction_complete = False
            else:
                prefix = _command_prefix(tokens)
                if stdin is not None and (
                    tokens[0] in _INTERPRETERS or tokens[0].startswith("python")
                ):
                    prefix = None
                if prefix is not None and not any(
                    any(c in "$`*?[]{}~" or ord(c) < 32 or 127 <= ord(c) <= 159 for c in token)
                    for token in prefix
                ):
                    command_unit["prefix"] = prefix
                commands.append(command_unit)
            units.append((command_unit, words, "write" if unit_writes else "read", output_indices))

        if _nodes(root, "function_definition", "variable_assignment", *dynamic_types):
            extraction_complete = False

        metadata_safe = (
            resolve_paths
            and extraction_complete
            and not any(
                Path(unit["tokens"][0]).name
                in {
                    ".",
                    "source",
                    "eval",
                    "exec",
                    "export",
                    "unset",
                    "alias",
                    "unalias",
                    "hash",
                    "enable",
                    "builtin",
                    "command",
                    "env",
                    "set",
                    "shopt",
                    "trap",
                    "read",
                    "getopts",
                    "declare",
                    "typeset",
                    "local",
                    "readonly",
                }
                for unit in commands
            )
        )

        for redirect in _nodes(root, "file_redirect"):
            text = _node_text(source, redirect)
            match = _OUTPUT_REDIRECT.match(text)
            if match is None:
                analysis_complete = False
                continue
            operator = match.group(1)
            destination_node = redirect.child_by_field_name("destination")
            destination_text = (
                _node_text(source, destination_node) if destination_node is not None else ""
            )
            ansi_quoted = destination_node is not None and _has_ansi_quoting(destination_node)
            dynamic = destination_node is not None and _nodes(destination_node, *dynamic_types)
            if ansi_quoted:
                unsupported_target_quoting = True
            try:
                destination_parts = [] if ansi_quoted else shlex.split(destination_text, posix=True)
            except ValueError:
                analysis_complete = False
                destination_parts = []
            destination = destination_parts[0] if len(destination_parts) == 1 else ""
            descriptor_only = (
                operator in {">&", "<&"} and re.fullmatch(r"\d+-?|-", destination) is not None
            )
            writes = (
                ">" in operator
                and operator not in {">&"}
                or (operator == ">&" and not descriptor_only)
            )
            static = (
                destination and not dynamic and not any(c in destination_text for c in "*?[]{}~")
            )
            if writes and static and destination == "/dev/null" and operator != "<>":
                discard(destination)
                continue
            if not writes:
                if operator in {"<", "<&"} and not descriptor_only:
                    required_categories.add("read")
                    if static:
                        add(destination, "input", access="read", must_exist=True)
                    else:
                        analysis_complete = False
                continue
            required_categories.add("write")
            if _clearing_redirect(source, redirect, operator):
                required_categories.add("delete")
            if commands:
                commands[0]["classification"] = "write"
            if static and not descriptor_only:
                add(destination, "output", access="write", must_exist=False)
            elif not descriptor_only:
                analysis_complete = False

        for command_unit, words, target_access, output_indices in units:
            tokens = command_unit["tokens"]
            ansi_words = {_node_text(source, word) for word in words if _has_ansi_quoting(word)}
            docker = _docker_command(tokens[1:]) if Path(tokens[0]).name == "docker" else None
            if Path(tokens[0]).name == "ssh":
                analysis_complete = False
                payload = _ssh_payload(tokens[1:])
                if payload is not None:
                    for path in payload[1]:
                        add(
                            path,
                            "input",
                            access="read",
                            must_exist=True,
                            literal=not _unresolved_wrapper_words(source, words),
                        )
                    tokens = tokens[:1]
            elif docker is not None and docker[0] in _DOCKER_EXEC_COMMANDS:
                # Container paths cannot be verified against the agent host filesystem.
                analysis_complete = False
                semantic, remaining = docker
                payload = _docker_exec_payload(remaining, compose=semantic[1] == "compose")
                if payload is not None:
                    for path in payload[1]:
                        add(path, "input", access="read", must_exist=True)
                    tokens = tokens[: len(tokens) - len(remaining)]
            elif docker is not None and docker[0] == ["docker", "run"]:
                remaining = docker[1]
                host_paths = _docker_run_host_paths(remaining)
                if host_paths is not None:
                    for path in host_paths:
                        add(path, "path", access=target_access, must_exist=False)
                    tokens = tokens[: len(tokens) - len(remaining)]
            metadata_paths = set()
            installed_ls = (
                shutil.which(tokens[0], path=EXECUTION_PATH)
                if tokens[0] in {"ls", "/usr/bin/ls", "/bin/ls"}
                else None
            )
            literal_paths = {
                token
                for word, token in zip(words, tokens, strict=False)
                if word.type in {"raw_string", "string"} and not _nodes(word, *dynamic_types)
            }
            if (
                metadata_safe
                and tokens[0] in {"ls", "/usr/bin/ls", "/bin/ls"}
                and installed_ls in {"/usr/bin/ls", "/bin/ls"}
                and not any(
                    _node_text(source, word) != token and any(c in token for c in "*?[]")
                    for word, token in zip(words[1:], tokens[1:], strict=False)
                )
                and all(
                    not token.startswith("-") or token == "--" or re.fullmatch(r"-[aAldh1]+", token)
                    for token in tokens[1:]
                )
            ):
                for word, path in zip(words[1:], tokens[1:], strict=False):
                    raw = _node_text(source, word)
                    if path.startswith("-") or any(c in raw for c in "$`{}~\\"):
                        continue
                    glob = any(c in path for c in "*?[]")
                    if glob and (raw != path or any(s in path for s in ("[:", "[.", "[=", "[^"))):
                        continue
                    directory, _, basename = path.rpartition("/")
                    if path in EXECUTION_PATH.split(":"):
                        directory, basename = path, None
                    if directory not in EXECUTION_PATH.split(":") or basename in {"", ".", ".."}:
                        continue
                    if (
                        basename
                        and basename.startswith(".")
                        and any(fnmatch.fnmatchcase(dot, basename) for dot in (".", ".."))
                    ):
                        analysis_complete = False
                        add(directory, "path", access="read", must_exist=True)
                        if fnmatch.fnmatchcase("..", basename):
                            add(directory + "/..", "path", access="read", must_exist=True)
                        continue
                    for target in self.filesystem.inspect_toolchain_directory(
                        directory,
                        basename,
                        include_hidden=any(
                            token.startswith("-")
                            and not token.startswith("--")
                            and any(c in token for c in "aA")
                            for token in tokens[1:]
                        ),
                        max_targets=max(1, 256 - len(targets) - 3),
                    ):
                        if "mode" not in target:
                            analysis_complete = False
                        kind = target.pop("kind", "toolchain_metadata")
                        retain(target, kind, "read" if kind != "toolchain_metadata" else None)
                    metadata_paths.add(path)
                if metadata_paths:
                    retain(
                        self.filesystem.resolve_path_target(
                            installed_ls if sys.platform == "darwin" else "/usr/bin/ls",
                            current,
                            must_exist=True,
                        ),
                        "toolchain_metadata",
                    )
                    if installed_ls == "/bin/ls":
                        for target in self.filesystem.inspect_toolchain_directory("/bin", "ls"):
                            kind = target.pop("kind", "toolchain_metadata")
                            retain(target, kind, "read" if kind != "toolchain_metadata" else None)
            if "/" in tokens[0] and not (
                metadata_paths and tokens[0] in {"/usr/bin/ls", "/bin/ls"}
            ):
                if tokens[0] in ansi_words:
                    unsupported_target_quoting = True
                else:
                    executable_targets = (
                        self.filesystem.resolve_executable_targets(tokens[0], current)
                        if resolve_paths
                        else [{"path": posixpath.normpath(posixpath.join(current, tokens[0]))}]
                    )
                    for target in executable_targets:
                        if "mode" not in target:
                            analysis_complete = False
                        retain(target, "executable", "read")
            for path, kind, must_exist in _path_operands(tokens):
                if path in metadata_paths:
                    continue
                if path in ansi_words:
                    unsupported_target_quoting = True
                    continue
                add(
                    path,
                    kind,
                    access=(
                        "read"
                        if kind in {"input", "source", "script", "executable"}
                        else target_access
                    ),
                    must_exist=must_exist,
                    literal=path in literal_paths,
                )
            for index, token in enumerate(tokens[1:], start=1):
                if index in output_indices:
                    continue
                if token in ansi_words:
                    if "/" in token:
                        unsupported_target_quoting = True
                    continue
                if (
                    token in metadata_paths
                    or token.startswith("-")
                    or "://" in token
                    or (token in literal_paths and any(c in token for c in "$`*?[]{}~"))
                    or not token.startswith(("/", "./", "../"))
                ):
                    continue
                add(
                    token,
                    "path",
                    access=target_access,
                    must_exist=False,
                    literal=token in literal_paths,
                )

        return result()

    @staticmethod
    def _inspection_revision(result: dict) -> str:
        targets = []
        for target in result["targets"]:
            kind = target.get("kind")
            if kind in {"directory", "discard"}:
                # Directory entry changes and writes to the verified null device don't
                # change the inspected path binding.
                ignored = {"modifiedNs", "changedNs"}
                if kind == "directory":
                    ignored.add("size")
                target = {key: value for key, value in target.items() if key not in ignored}
            targets.append(target)
        return hashlib.sha256(
            json.dumps(
                {**result, "targets": targets}, sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()

    def _trusted_executable(self, executable: str, current_directory: str) -> Path | None:
        if "/" in executable:
            candidates = [Path(current_directory) / executable]
        else:
            candidates = [Path(directory) / executable for directory in EXECUTION_PATH.split(":")]
        for candidate in candidates:
            try:
                resolved = self._resolve_executable(candidate)
            except AgentError:
                continue
            return resolved
        return None

    def execution_argv(
        self,
        *,
        current_directory: str,
        command: str,
        expected_inspection_revision: str | None = None,
    ) -> tuple[list[str], dict | None]:
        inspection = None
        if self.shell is None:
            raise AgentError("process.notAllowed", "Shell execution is disabled")
        root = _parse_shell(command)
        if _nodes(root, "ansi_c_string") and expected_inspection_revision is None:
            self.inspect_shell(command, current_directory)
        if expected_inspection_revision is not None:
            inspection = self.inspect_shell(command, current_directory)
            actual_revision = inspection.get("inspectionRevision") or self._inspection_revision(
                inspection
            )
            if actual_revision != expected_inspection_revision:
                raise AgentError("process.inspectionChanged", "Shell inspection changed")
        if (
            inspection is not None
            and inspection.get("readOnly") is True
            and inspection.get("analysisComplete") is True
            and not any(
                target.get("kind") == "executable" and stat.S_ISLNK(target.get("mode", 0))
                for target in inspection.get("targets", [])
            )
        ):
            commands = inspection.get("commands", [])
            simple = not any(character in command for character in "();<>|&$`*?[]{}~\n\r")
            tokens = shlex.split(command, comments=True)
            if simple and len(commands) == 1 and tokens == commands[0].get("tokens"):
                current = self.filesystem.resolve_directory(current_directory)["path"]
                executable = self._trusted_executable(tokens[0], current)
                if executable is not None:
                    return [os.fspath(executable), *tokens[1:]], inspection
        return [os.fspath(self.shell), "-c", command], inspection

    @staticmethod
    def execution_environment(
        directory: str, inspection: dict | None, environment: dict[str, str] | None = None
    ) -> dict[str, str]:
        import pwd

        return {
            "HOME": pwd.getpwuid(os.geteuid()).pw_dir,
            "PWD": directory,
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "PATH": EXECUTION_PATH,
            **integrated_environment(),
            **(environment or {}),
        }

    def execution_timeout(self, timeout: float | None) -> float:
        if timeout is not None and (isinstance(timeout, bool) or not 0 < timeout <= 3600):
            raise AgentError.invalid_arguments(
                "Use a numeric timeout in seconds greater than 0 and at most 3600.", field="timeout"
            )
        return min(self.default_timeout if timeout is None else timeout, self.max_timeout)

    def validate_executable(self, executable: str) -> None:
        # Path-based exec preserves shebang $0; this check is not atomic with exec.
        try:
            metadata = self.filesystem.stat(executable)
        except AgentError as exc:
            raise AgentError("process.startFailed", "Executable is unavailable") from exc
        if metadata["kind"] != "file":
            raise AgentError("process.startFailed", "Executable is not a regular file")

    async def exec(
        self,
        *,
        current_directory: str,
        command: str,
        timeout: float | None,
        stream: StreamCallback,
        expected_inspection_revision: str | None = None,
        environment: dict[str, str] | None = None,
        temporary_session_id: str | None = None,
        interactive: bool = False,
    ) -> dict:
        timeout = (
            self.interactive_timeout
            if interactive and timeout is None
            else self.execution_timeout(timeout)
        )
        argv, inspection = self.execution_argv(
            current_directory=current_directory,
            command=command,
            expected_inspection_revision=expected_inspection_revision,
        )
        cwd, cwd_fd = self._cwd(current_directory)
        started = time.monotonic()
        try:
            # Descriptor-bound startup never supplies the logical HOME or PWD.
            process_environment = self.execution_environment(
                current_directory, inspection, environment
            )
            if temporary_session_id is not None:
                from .temporary import temporary_environment

                process_environment.update(
                    temporary_environment(self.filesystem, temporary_session_id, environment)
                )
            self.validate_executable(argv[0])
            process = await asyncio.create_subprocess_exec(
                *descriptor_argv(argv, cwd_fd),
                cwd=cwd,
                env=process_environment,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                pass_fds=(cwd_fd,),
            )
        except OSError as exc:
            raise AgentError("process.startFailed", "Process could not be started") from exc
        finally:
            os.close(cwd_fd)
        output = ProcessOutput(self.max_output, stream, retain_tail=not environment)
        drain_tasks = [
            asyncio.create_task(output.drain("stdout", process.stdout)),
            asyncio.create_task(output.drain("stderr", process.stderr)),
        ]
        timed_out = False
        try:
            async with asyncio.timeout(timeout):
                await process.wait()
                await asyncio.shield(asyncio.gather(*drain_tasks))
        except TimeoutError:
            timed_out = True
            await self._terminate(process)
            await self._finish_drains(process, drain_tasks)
        except asyncio.CancelledError:
            await self._terminate(process)
            await self._finish_drains(process, drain_tasks)
            raise
        except BaseException:
            await self._terminate(process)
            await self._finish_drains(process, drain_tasks)
            raise
        await output.finish_bounded()
        return {
            "exitCode": process.returncode,
            "timedOut": timed_out,
            "durationMs": round((time.monotonic() - started) * 1000),
            "stdoutBytes": output.sent["stdout"],
            "stderrBytes": output.sent["stderr"],
            "stdoutTruncated": output.truncated["stdout"] or drain_tasks[0].cancelled(),
            "stderrTruncated": output.truncated["stderr"] or drain_tasks[1].cancelled(),
        }

    @staticmethod
    async def _terminate(process: asyncio.subprocess.Process) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            if process.returncode is None:
                await process.wait()
            return
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), 2)
            except TimeoutError:
                pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if process.returncode is None:
            await process.wait()

    @staticmethod
    async def _finish_drains(
        process: asyncio.subprocess.Process, tasks: list[asyncio.Task]
    ) -> None:
        done, pending = await asyncio.wait(tasks, timeout=1)
        if pending:
            transport = getattr(process, "_transport", None)
            if transport is not None:
                for descriptor in (1, 2):
                    pipe = transport.get_pipe_transport(descriptor)
                    if pipe is not None:
                        pipe.close()
            for task in pending:
                task.cancel()
        await asyncio.gather(*done, *pending, return_exceptions=True)
