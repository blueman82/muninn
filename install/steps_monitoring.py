"""Turn local monitoring on or off, and offer to install the Homebrew tools.

ADR 0035 gives the design. The marker file ``monitoring.on`` in the data dir
holds the choice. With monitoring on, the launchd service
``com.muninn.metrics`` runs the exporter. The Prometheus and Grafana files
go in ``~/.local/share/muninn-monitoring/``. The installer never reads or
writes a Homebrew file. It tells the person when a different application
holds a monitoring port.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

from install import configedit as ce
from install.context import Ctx, dry, job, must, wait
from install.record import Record, save
from install.steps_release import check_plist
from muninn.obs import METRICS_LABEL
from muninn.obs_alerts import ALERTS, MONITORING_ON
from muninn.platform_io import ensure_private_dir, open_private

FOLDER = ".local/share/muninn-monitoring"
METRICS_PLIST = f"Library/LaunchAgents/{METRICS_LABEL}.plist"
METRICS_SOURCE = f"current/launchd/{METRICS_LABEL}.plist"
SOURCE = "integrations/monitoring"
TEMPLATES = f"current/{SOURCE}"
# A preview of a first install has no release. The port note then reads the
# templates of this checkout.
SHIPPED = Path(__file__).resolve().parents[1] / SOURCE
CONNECT_TIMEOUT_S = 0.5
# This is the limit of one HTTP call or one lsof call, not of the full run.
SIGNAL_TIMEOUT_S = 1.0
CONFIG_PATH = "/api/v1/status/config"
BODY_LIMIT = 1048576
# The Muninn prometheus.yml sets this job name. A different Prometheus on
# the port has no such job. Only one part of the pattern can take each run
# of spaces. Then the time of the search is linear for each config text.
MUNINN_JOB = re.compile(r"^ *(?:- +)?job_name: muninn *$", re.MULTILINE)
LSOF = "/usr/sbin/lsof"
LOCAL_HOST = "127.0.0.1"
PROMETHEUS = "Prometheus"
GRAFANA = "Grafana"
MARK = "?"  # The note prints it where str.isprintable() gives False.
# Muninn owns the dashboard, so each install replaces it. The person can
# edit the other files, so an install keeps them.
DASHBOARD = "dashboards/muninn.json"
PROMETHEUS_ARGS = "prometheus.args"
GRAFANA_INI = "grafana.ini"
CONFIG_FILES = (
    "prometheus.yml",
    PROMETHEUS_ARGS,
    GRAFANA_INI,
    "provisioning/datasources/muninn.yaml",
    "provisioning/dashboards/muninn.yaml",
    DASHBOARD,
)
PASSWORD = "grafana-admin-password"
BREW_ARGS = ("install", "prometheus", "grafana")
BREW_COMMAND = "brew " + " ".join(BREW_ARGS)


def _folder(ctx: Ctx) -> Path:
    """Return the folder of the Prometheus and Grafana files."""
    return ctx.home / FOLDER


def _plist(ctx: Ctx) -> Path:
    """Return the path of the metrics plist in ``~/Library/LaunchAgents``."""
    return ctx.home / METRICS_PLIST


def _target(ctx: Ctx) -> str:
    """Return the launchd service target of the metrics service."""
    return f"gui/{ctx.uid}/{METRICS_LABEL}"


def _word(on: bool) -> str:
    """Return ``on`` or ``off``."""
    return "on" if on else "off"


def choose_monitoring(ctx: Ctx) -> bool:
    """Show the monitoring state and ask the person for the state to set.

    The function changes no file. The step ``set_monitoring`` does.

    Args:
        ctx: The run context. ``monitoring`` holds the value of the flag.

    Returns:
        True for on. With no flag and no answer, the state that is there.
    """
    current = (ctx.data / MONITORING_ON).exists()
    ctx.say(f"Monitoring now: {_word(current)}.")
    if ctx.monitoring is not None:
        return ctx.monitoring
    if ctx.dry_run or not sys.stdin.isatty():
        return current
    try:
        choice = input(
            f"Monitoring: [o]n or o[f]f (default: {_word(current)})? "
        )
    except (EOFError, OSError):
        return current
    answers = {"o": True, "on": True, "f": False, "off": False}
    return answers.get(choice.strip().casefold(), current)


def _running(ctx: Ctx) -> bool:
    """Tell whether launchd shows a pid for the metrics service."""
    found = job(ctx, _target(ctx))
    return bool(found and found["pid"])


def stop_metrics(ctx: Ctx) -> None:
    """Stop the metrics service and remove its plist, if the plist exists.

    With no plist, the function makes no ``launchctl`` call.

    Args:
        ctx: The run context.
    """
    if not _plist(ctx).exists():
        return
    if job(ctx, _target(ctx)) is not None:
        ctx.run(["launchctl", "bootout", _target(ctx)])
        wait(
            ctx,
            lambda: job(ctx, _target(ctx)) is None,
            30,
            "metrics job still loaded",
        )
    _plist(ctx).unlink()


def _encode(path: Path) -> str | None:
    """Return the bytes of a file as base64 text, or None with no file."""
    if not path.exists():
        return None
    return base64.b64encode(path.read_bytes()).decode()


def _put_back(path: Path, data: str | None, mode: int) -> None:
    """Write recorded base64 bytes to a path, or remove the path for None.

    Args:
        path: The file to restore.
        data: The base64 text of the bytes, or None for no file.
        mode: The mode of a restored file.
    """
    if data is None:
        path.unlink(missing_ok=True)
    else:
        ce.atomic_write(path, base64.b64decode(data), mode)


def _make_marker(ctx: Ctx) -> None:
    """Make the empty marker file ``monitoring.on`` with mode 0600."""
    path = ctx.data / MONITORING_ON
    if not path.exists():
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        os.close(open_private(path, flags))


def restore_monitoring(ctx: Ctx, state: dict[str, Any]) -> None:
    """Put monitoring back as the run record shows it before the run.

    Args:
        ctx: The run context.
        state: The state that ``set_monitoring`` recorded.

    Raises:
        StepFailedError: If launchd refuses to start the service again.
    """
    stop_metrics(ctx)
    if state["marker"]:
        _make_marker(ctx)
    else:
        (ctx.data / MONITORING_ON).unlink(missing_ok=True)
    _put_back(ctx.data / ALERTS, state["alerts"], 0o600)
    _put_back(_plist(ctx), state["plist"], 0o644)
    if state["loaded"]:
        must(ctx, ["launchctl", "bootstrap", f"gui/{ctx.uid}", _plist(ctx)])


def _write_files(ctx: Ctx) -> None:
    """Copy the pinned templates and make the Grafana password file.

    A file that exists stays byte for byte, except the dashboard.

    Args:
        ctx: The run context.
    """
    folder = _folder(ctx)
    for rel in CONFIG_FILES:
        path = folder / rel
        for parent in reversed(Path(rel).parents):
            ensure_private_dir(folder / parent)
        if path.exists() and rel != DASHBOARD:
            ctx.say(f"Monitoring file kept: {path}")
            continue
        ce.atomic_write(path, (ctx.lib / TEMPLATES / rel).read_bytes(), 0o600)
    password = folder / PASSWORD
    token = secrets.token_urlsafe(24).encode()
    if not ce.create_file(password, token, 0o600):
        ctx.say(f"Monitoring file kept: {password}")
    ctx.say(f"Grafana admin password file: {password}")


def _prometheus_port(text: str) -> str:
    """Return the port text of the listen address, or an empty text."""
    found = re.findall(
        r"^[ \t]*--web\.listen-address=\S*:(\S*)", text, re.MULTILINE
    )
    return found[-1] if found else ""


def _grafana_port(text: str) -> str:
    """Return ``http_port`` of the part ``[server]``, or an empty text."""
    # configparser refuses a key before the first part, so read the lines.
    in_server, port = False, ""
    for line in map(str.strip, text.splitlines()):
        if line.startswith("["):
            in_server = line.startswith("[server]")
        elif in_server:
            key, _, value = line.partition("=")
            if key.strip() == "http_port":
                port = re.split(r"\s[#;]", value)[0].strip()
    return port


def _has_muninn_job(port: int) -> bool | None:
    """Ask the Prometheus on a local port if its config has the Muninn job.

    The function sends one GET to 127.0.0.1 and reads a limited body.

    Args:
        port: The port that answers on 127.0.0.1.

    Returns:
        True or False for a Prometheus config with or without the job.
        None when the port gives no Prometheus config.
    """
    conn = http.client.HTTPConnection(
        LOCAL_HOST, port, timeout=SIGNAL_TIMEOUT_S
    )
    try:
        with contextlib.closing(conn):
            conn.request("GET", CONFIG_PATH)
            response = conn.getresponse()
            if response.status != 200:
                return None
            # A longer body stops here, and then it is not JSON.
            answer: Any = json.loads(response.read(BODY_LIMIT))
        # A body of a different form has no text of the config at this key.
        text: object = answer["data"]["yaml"]
    except (
        OSError,
        http.client.HTTPException,
        ValueError,
        LookupError,
        TypeError,
        RecursionError,
    ):
        return None
    if not isinstance(text, str):
        return None
    return MUNINN_JOB.search(text) is not None


def _listener(port: int) -> str | None:
    """Return the name of the one application that listens on a port.

    The function runs ``lsof`` one time.

    Args:
        port: The TCP port.

    Returns:
        The name of the application that listens on ``port``. None when
        ``lsof`` stops with an error, a time-out or an output that is not
        UTF-8. None when ``lsof`` gives no name, two or more different
        names, or one empty name.
    """
    command = [LSOF, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fcn"]
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            check=True,
            text=True,
            encoding="utf-8",
            timeout=SIGNAL_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    names = {
        line[1:] for line in done.stdout.splitlines() if line.startswith("c")
    }
    return names.pop() or None if len(names) == 1 else None


def _note_ports(ctx: Ctx) -> None:
    """Print one line for each monitoring port that Muninn does not hold.

    The function connects to 127.0.0.1 only and writes no file. For a port
    that answers, it asks a Prometheus for its config and asks ``lsof`` for
    the name of the listener. A port that Muninn holds gets no line. A file
    that is not there gives its port from the shipped template.

    Args:
        ctx: The run context.
    """
    files = (
        (PROMETHEUS_ARGS, PROMETHEUS, _prometheus_port),
        (GRAFANA_INI, GRAFANA, _grafana_port),
    )
    for rel, name, parse in files:
        path = _folder(ctx) / rel
        source = path if os.path.lexists(path) else SHIPPED / rel
        try:
            text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        port = parse(text)
        if not re.fullmatch(r"\d{1,5}", port) or not 0 < int(port) <= 65535:
            continue
        address = (LOCAL_HOST, int(port))
        try:
            with socket.create_connection(address, CONNECT_TIMEOUT_S):
                pass
        except OSError:
            continue
        # Most Grafana answers need a login, so only Prometheus gets the call.
        job = _has_muninn_job(int(port)) if name == PROMETHEUS else None
        if job:
            continue
        holder = _listener(int(port))
        # Homebrew names each process as its service, in small letters.
        if name == GRAFANA and holder == name.lower():
            continue
        shown = "".join(c if c.isprintable() else MARK for c in holder or "")
        if job is False or holder not in (None, name.lower()):
            by = f" by {shown}" if holder else ""
            ctx.say(
                f"Port {port} is in use{by}, not by Muninn."
                f" Change the port in {path}"
            )
        else:
            ctx.say(
                f"Port {port} is in use; if this is not the Muninn {name},"
                f" change the port in {path}"
            )


def _start(ctx: Ctx) -> None:
    """Write the checked metrics plist and start or restart the service.

    Raises:
        StepFailedError: If the plist is wrong or the service has no pid.
    """
    data = (ctx.lib / METRICS_SOURCE).read_bytes()
    check_plist(ctx, data, METRICS_LABEL)
    plist = _plist(ctx)
    plist.parent.mkdir(parents=True, exist_ok=True)
    ce.atomic_write(plist, data, 0o644)
    if job(ctx, _target(ctx)) is not None:
        must(ctx, ["launchctl", "kickstart", "-k", _target(ctx)])
    else:
        must(ctx, ["launchctl", "bootstrap", f"gui/{ctx.uid}", plist])
    wait(ctx, lambda: _running(ctx), 30, "metrics job has no live PID")


def set_monitoring(ctx: Ctx, rec: Record) -> None:
    """Turn monitoring on or off as ``ctx.monitoring`` says.

    Args:
        ctx: The run context. ``monitoring`` of None keeps the state.
        rec: The run record. It gets the monitoring state before the step.

    Raises:
        StepFailedError: If the metrics plist is wrong or the service does
            not start.
        OSError: If the step cannot write a file.
    """
    marker = ctx.data / MONITORING_ON
    on = marker.exists() if ctx.monitoring is None else ctx.monitoring
    plan = (
        f"would turn monitoring on: start {METRICS_LABEL}"
        f" and write the files in {_folder(ctx)}"
        if on
        else "would turn monitoring off"
    )
    if on:
        _note_ports(ctx)
    if dry(ctx, plan):
        return
    plist = _plist(ctx)
    rec["monitoring"] = {
        "marker": marker.exists(),
        "alerts": _encode(ctx.data / ALERTS),
        "plist": _encode(plist),
        "loaded": plist.exists() and job(ctx, _target(ctx)) is not None,
    }
    # The rollback of a crashed run needs the state before the change.
    save(ctx, rec)
    if on:
        _start(ctx)
        _make_marker(ctx)
        _write_files(ctx)
    else:
        stop_metrics(ctx)
        (ctx.data / ALERTS).unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
    ctx.say(f"Monitoring set: {_word(on)}.")


def offer_brew(ctx: Ctx) -> None:
    """Print the Homebrew steps and offer to run ``brew`` one time.

    A missing or failed ``brew`` prints a note and does not fail the
    install.

    Args:
        ctx: The run context. ``monitoring`` holds the chosen state.
    """
    if not ctx.monitoring:
        return
    folder = _folder(ctx)
    ctx.say(f"Prometheus and Grafana come from Homebrew: {BREW_COMMAND}")
    ctx.say("Then point the Homebrew services at the Muninn files by hand:")
    ctx.say(
        "  Prometheus: put the lines of"
        f" {folder / PROMETHEUS_ARGS} in its prometheus.args."
    )
    ctx.say(f"  Grafana: start it with the config {folder / GRAFANA_INI}.")
    if ctx.dry_run or not sys.stdin.isatty():
        return
    try:
        choice = input(
            "Install Prometheus and Grafana now with Homebrew? [y/N] "
        )
    except (EOFError, OSError):
        return
    if choice.strip().casefold() not in ("y", "yes"):
        return
    brew = shutil.which("brew")
    if brew is None:
        ctx.say(f"brew not found. Run {BREW_COMMAND} by hand later.")
        return
    try:
        code = ctx.run([brew, *BREW_ARGS]).returncode
    except (OSError, subprocess.TimeoutExpired):
        code = None
    if code:
        ctx.say(f"brew exited {code}.")
    if code != 0:
        ctx.say(f"Muninn is installed. Run {BREW_COMMAND} by hand later.")
