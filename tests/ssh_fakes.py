"""Q.2: scripted SSH/SFTP fakes for unit tests (no live Paramiko)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

CmdMatcher = str | Callable[[str], bool]
CmdResult = tuple[int, str, str]


class FakeRemote:
    """Scripted responses for run_remote_command / sftp_put_file."""

    def __init__(self, default: CmdResult = (0, "", "")):
        self.default = default
        self._rules: list[tuple[CmdMatcher, CmdResult | Callable[[str], CmdResult]]] = []
        self.calls: list[str] = []
        self.put_calls: list[dict[str, Any]] = []

    def on_cmd(
        self,
        matcher: CmdMatcher,
        result: CmdResult | Callable[[str], CmdResult],
    ) -> FakeRemote:
        self._rules.append((matcher, result))
        return self

    def _match(self, cmd: str) -> CmdResult:
        for matcher, result in self._rules:
            ok = matcher(cmd) if callable(matcher) else matcher in cmd
            if not ok:
                continue
            return result(cmd) if callable(result) else result
        return self.default

    def run(
        self,
        host: str,
        port: int,
        username: str,
        key_path: str | None,
        command: str | list[str],
        timeout: float,
    ) -> CmdResult:
        if isinstance(command, list):
            cmd = " ".join(str(x) for x in command)
        else:
            cmd = str(command)
        self.calls.append(cmd)
        return self._match(cmd)

    def run_bytes(
        self,
        host: str,
        port: int,
        username: str,
        key_path: str | None,
        command: str | list[str],
        timeout: float,
        via_iface: str | None = None,
    ) -> tuple[int, bytes, bytes]:
        code, out, err = self.run(host, port, username, key_path, command, timeout)
        return code, out.encode("utf-8"), err.encode("utf-8")

    def sftp_put(
        self,
        host: str,
        port: int,
        username: str,
        key_path: str | None,
        local_path: Path,
        remote_path: str,
        timeout: float,
        mode: int = 0o755,
        progress_hook: Callable[[int, int], None] | None = None,
    ) -> None:
        lp = Path(local_path)
        size = lp.stat().st_size if lp.is_file() else 0
        self.put_calls.append(
            {
                "host": host,
                "local": str(lp),
                "remote": remote_path,
                "mode": mode,
                "size": size,
            }
        )
        if progress_hook is not None:
            progress_hook(size, size or 1)

    def install(self, monkeypatch: Any, *module_paths: str) -> FakeRemote:
        """Patch imported names on consumer modules (from remote_ssh import …)."""
        for mod in module_paths:
            monkeypatch.setattr(f"{mod}.run_remote_command", self.run, raising=False)
            monkeypatch.setattr(f"{mod}.run_remote_command_bytes", self.run_bytes, raising=False)
            monkeypatch.setattr(f"{mod}.sftp_put_file", self.sftp_put, raising=False)
        return self
