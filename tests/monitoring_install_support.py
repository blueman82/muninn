"""A fake metrics job, a fake brew and a fake connect for the installer."""

from __future__ import annotations

import argparse
import dataclasses
import shutil
import socket
import subprocess
import sys
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

from install import entry
from install import installer as co
from install.context import Ctx
from tests.installer_support import ROOT, World, done, git
from tests.monitoring_signal_fakes import HttpFake, LsofFake

METRICS = "com.muninn.metrics"
FAKE_BREW = "/fake/bin/brew"
MONITORING = ".local/share/muninn-monitoring"
TEMPLATES = "integrations/monitoring"
CONFIG_FILES = (
    "prometheus.yml",
    "prometheus.args",
    "grafana.ini",
    "provisioning/datasources/muninn.yaml",
    "provisioning/dashboards/muninn.yaml",
    "dashboards/muninn.json",
)
PASSWORD = "grafana-admin-password"
MONITOR_QUESTION = "Monitoring: [o]n or o[f]f (default: {})?"
BREW_QUESTION = "Install Prometheus and Grafana now with Homebrew? [y/N]"
BREW_COMMAND = "brew install prometheus grafana"
REAL_CONNECT = socket.create_connection
_REAL_WHICH = shutil.which


def rendered(home: Path, rel: str) -> bytes:
    """Return a monitoring template with the home folder in place.

    Args:
        home: The temp HOME.
        rel: The path of the template below ``integrations/monitoring``.

    Returns:
        The bytes that the installer must write.
    """
    data = (ROOT / TEMPLATES / rel).read_bytes()
    return data.replace(b"@HOME@", str(home).encode())


def has(asked: Sequence[str], part: str) -> bool:
    """Tell whether one question holds a text.

    Args:
        asked: The questions of a run.
        part: The text to find.

    Returns:
        True when a question holds the text.
    """
    return any(part in question for question in asked)


class ConnectFake:
    """Model ``socket.create_connection`` with a set of busy ports."""

    def __init__(self) -> None:
        """Start with no busy port, so the fake refuses each connect."""
        self.busy: set[int] = set()
        self.error: type[OSError] = ConnectionRefusedError
        self.calls: list[tuple[tuple[str, int], Any]] = []

    def __call__(
        self,
        address: tuple[str, int],
        timeout: float | None = None,
        *rest: Any,
        **kw: Any,
    ) -> mock.MagicMock:
        """Record one connect and answer for a busy port only.

        Args:
            address: The host and the port.
            timeout: The timeout of the connect.
            *rest: Other values of the real function.
            **kw: Other named values of the real function.

        Returns:
            A fake socket for a busy port.

        Raises:
            OSError: If the port is not busy.
        """
        self.calls.append((address, timeout))
        if address[1] not in self.busy:
            raise self.error()
        return mock.MagicMock()

    def ports(self) -> set[int]:
        """Return the ports of all connects."""
        return {address[1] for address, _ in self.calls}


class MetricsFake:
    """Model the metrics job in launchd and the ``brew`` command.

    Every other command goes to the runner of the world.
    """

    def __init__(self, world: World) -> None:
        """Start with no metrics job and a ``brew`` that succeeds.

        Args:
            world: The installer world that runs the other commands.
        """
        self.world = world
        self.inner = world.fake.run
        self.loaded = False
        self.pid = 90000
        self.calls: list[list[str]] = []
        self.brew: list[list[str]] = []
        self.brew_rc = 0

    def run(
        self,
        argv: Sequence[str | Path],
        env: Mapping[str, str] | None = None,
        input: bytes | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        """Answer a metrics or ``brew`` command, or pass it on.

        Args:
            argv: Program and arguments.
            env: Environment the command would receive.
            input: Standard input the command would receive.

        Returns:
            The result of the fake.
        """
        words = [str(word) for word in argv]
        name = Path(words[0]).name
        if name == "brew":
            self.brew.append(words)
            return done(rc=self.brew_rc)
        if name == "launchctl" and any(METRICS in w for w in words):
            self.calls.append(words)
            return self._launchctl(words[1])
        if name == "ps" and self.loaded and words[-1] == str(self.pid):
            lib = self.world.home / ".local/lib/muninn"
            return done(f"{lib}/current/bin/muninn metrics serve".encode())
        return self.inner(argv, env=env, input=input)

    def _launchctl(self, verb: str) -> subprocess.CompletedProcess[bytes]:
        """Model print, bootstrap, kickstart and bootout of the job.

        Args:
            verb: The launchctl verb.

        Returns:
            The result. A verb that launchd would refuse fails.
        """
        if verb == "print":
            if self.loaded:
                return done(b"\tpid = %d\n" % self.pid)
            return done(rc=113)
        rc = 0
        if verb == "bootstrap":
            rc = 5 if self.loaded else 0
            self.loaded = True
        elif verb == "kickstart":
            rc = 0 if self.loaded else 113
        elif verb == "bootout":
            rc = 0 if self.loaded else 3
            self.loaded = False
        if verb in ("bootstrap", "kickstart") and rc == 0:
            self.pid += 1
        return done(rc=rc)

    def mutations(self) -> list[list[str]]:
        """Return the metrics calls that are not ``launchctl print``."""
        return [call for call in self.calls if call[1] != "print"]


class MonitoringCase(unittest.TestCase):
    """A world whose repo holds the metrics plist and the templates."""

    def setUp(self) -> None:
        self.w = w = World(self)
        shipped = [
            "launchd/com.muninn.metrics.plist",
            *(f"{TEMPLATES}/{rel}" for rel in CONFIG_FILES),
        ]
        for rel in shipped:
            if not (ROOT / rel).is_file():
                continue  # before the change, so a guard test still runs
            (w.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, w.repo / rel)
        w.sha = self.commit("monitoring")
        self.fake = MetricsFake(w)
        self.home = w.home
        self.data = w.home / ".local/share/muninn"
        self.plist = w.home / f"Library/LaunchAgents/{METRICS}.plist"
        self.folder = w.home / MONITORING
        self.stamp = 1
        self.brew_path: str | None = FAKE_BREW
        self.tools: set[str] = set()
        patch = mock.patch("shutil.which", side_effect=self.which)
        patch.start()
        self.addCleanup(patch.stop)
        self.connect = ConnectFake()
        connects = mock.patch("socket.create_connection", self.connect)
        connects.start()
        self.addCleanup(connects.stop)
        # No test runs the real lsof or sends a real HTTP request.
        self.lsof = LsofFake()
        self.http = HttpFake()
        signals = (
            mock.patch("subprocess.run", self.lsof),
            mock.patch("http.client.HTTPConnection", self.http),
        )
        for signal in signals:
            signal.start()
            self.addCleanup(signal.stop)

    def which(self, cmd: str, *rest: Any) -> str | None:
        """Find ``brew`` at ``brew_path`` and the monitoring ``tools``.

        Other programs are found as usual.

        Args:
            cmd: The program name.
            *rest: The mode and the search path of ``shutil.which``.

        Returns:
            The path of the program, or None.
        """
        if cmd == "brew":
            return self.brew_path
        if cmd in ("prometheus", "grafana"):
            return f"/fake/{cmd}" if cmd in self.tools else None
        return _REAL_WHICH(cmd, *rest)

    def commit(self, note: str) -> str:
        """Commit the repo of the world with a changed note file.

        Args:
            note: The text of ``bin/note`` and the commit message.

        Returns:
            The new commit.
        """
        (self.w.repo / "bin/note").write_text(f"{note}\n")
        git(self.w.repo, "add", "-A")
        git(self.w.repo, "commit", "-qm", note)
        return git(self.w.repo, "rev-parse", "HEAD").decode().strip()

    def ctx(self, **kw: Any) -> Ctx:
        """Build a context whose runner is the metrics fake.

        Args:
            **kw: Extra ``Ctx`` fields, such as ``fresh`` or ``monitoring``.

        Returns:
            The context. An upgrade gets a new run time.
        """
        ctx = self.w.ctx(**kw)
        if kw.get("upgrade"):
            self.stamp += 1
            ctx = dataclasses.replace(ctx, ts=f"2026100{self.stamp}T000000Z")
        ctx.run = self.fake.run
        return ctx

    def fresh(self, monitoring: bool | None, **kw: Any) -> co.Record:
        """Run a fresh install.

        Args:
            monitoring: The value of ``Ctx.monitoring``. None sets no
                field, so a guard test also runs before the change.
            **kw: Extra ``Ctx`` fields, such as ``dry_run``.

        Returns:
            The install record.
        """
        if monitoring is not None:
            kw["monitoring"] = monitoring
        ctx = self.ctx(fresh=True, **kw)
        return co.install(ctx, self.w.repo, self.w.sha)

    def upgrade(self, monitoring: bool | None) -> co.Record:
        """Run an upgrade to a new commit.

        Args:
            monitoring: The value of ``Ctx.monitoring``. None sets no
                field.

        Returns:
            The install record.
        """
        sha = self.commit(f"v{self.stamp + 1}")
        kw: dict[str, Any] = {"upgrade": True}
        if monitoring is not None:
            kw["monitoring"] = monitoring
        return co.install(self.ctx(**kw), self.w.repo, sha)

    def run_entry(
        self,
        ctx: Ctx,
        answers: Mapping[str, str] | None,
        sha: str | None = None,
    ) -> tuple[int, list[str]]:
        """Run the command path of the installer with fake answers.

        Args:
            ctx: The context of the run.
            answers: Each key is a part of a question, and each value is
                its answer. None means no terminal.
            sha: The commit to install. None means the first commit.

        Returns:
            The exit code and the questions in the order of the asks.
        """
        asked: list[str] = []

        def ask(prompt: str = "") -> str:
            asked.append(prompt)
            for part, answer in (answers or {}).items():
                if part in prompt:
                    return answer
            return ""

        tty = answers is not None
        args = argparse.Namespace(repo=self.w.repo, sha=sha or self.w.sha)
        with (
            mock.patch.object(co, "choose_cursor_hooks", return_value=False),
            mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: tty)),
            mock.patch("builtins.input", side_effect=ask),
        ):
            code = entry._run(ctx, args)
        return code, asked

    def offer(self, answer: str | None) -> mock.Mock:
        """Run ``offer_brew`` with monitoring on and one answer.

        Args:
            answer: What the person types. None means no terminal.

        Returns:
            The fake ``input``.
        """
        ctx = self.ctx(monitoring=True)
        tty = answer is not None
        with (
            mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: tty)),
            mock.patch("builtins.input", return_value=answer or "") as ask,
        ):
            co.offer_brew(ctx)
        return ask

    def said(self) -> str:
        """Return all printed lines of the world as one text."""
        return "\n".join(self.w.out)

    def assert_no_monitoring(self) -> None:
        """Assert that no monitoring file and no metrics job is there."""
        for path in (
            self.data / "monitoring.on",
            self.data / "alerts.json",
            self.plist,
        ):
            self.assertFalse(path.exists(), path)
        self.assertFalse(self.fake.loaded)
