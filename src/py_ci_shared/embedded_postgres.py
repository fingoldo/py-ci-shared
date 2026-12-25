"""Run a command against a throwaway local Postgres, and find the main checkout's ``.env`` from a worktree.

Two gaps production_scrapers hit on 2026-09-11/12, both of the "a gate that silently checks nothing" kind:

* **The integration tier never ran.** It needs a real server; the fixture used Docker; the development
  machine had none and the CI runner was unavailable. Three integration files turned out never to have
  executed -- rows the schema rejects, a query that was empty by construction, a timing that could not
  hold. ``run`` starts a private server from plain Postgres binaries (``PG_BIN``, or the ``pgserver``
  wheel's, which ship for Windows, Linux and macOS), sets one DSN variable for the command, and stops
  the server afterwards. With no binaries it says so LOUDLY and exits with ``--missing-exit`` (0 by
  default for a pre-push hook) rather than passing in silence.
* **Live-database hooks passed silently in a worktree.** ``.env`` is untracked, so a git worktree has
  none; every ``--skip-without-db`` hook found no DSN and passed. ``main_checkout_file`` locates the
  same relative path in the main worktree via ``git rev-parse --git-common-dir``.

CLI::

    python -m py_ci_shared.embedded_postgres run --env PS_INTEGRATION_PG_DSN -- python -m pytest -m integration integration
"""

from __future__ import annotations
from ._core.inputs import find_program
from ._core.cache_files import cache_home
from ._core.console import write_text
from ._core.file_lock import file_lock
from ._core.scratch import remove_tree

import argparse
import contextlib
import ipaddress
import logging
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from urllib.parse import unquote

__all__ = [
    "NotAThrowawayServerError",
    "PGSERVER_VERSION",
    "TZDATA_VERSION",
    "cache_bin_dir",
    "embedded_postgres",
    "fetch",
    "find_pg_bin",
    "free_port",
    "fresh_database",
    "main",
    "main_checkout_file",
    "require_loopback_dsn",
    "run",
    "throwaway_dsn_from_env",
    "wheel_platform",
]

_SERVER_COMMAND_TIMEOUT_S = 600  # initdb / pg_ctl: a hung server command must not hang the test session behind it
_DOWNLOAD_TIMEOUT_S = 900  # pip download from the index: a stalled index must not hang the caller

logger = logging.getLogger(__name__)

_EXE = ".exe" if os.name == "nt" else ""


def cache_bin_dir() -> Path:
    """Where ``fetch`` unpacks the server binaries: ``$PY_CI_SHARED_CACHE`` or ``~/.cache/py-ci-shared``, then ``pginstall/bin``.

    ``OSError`` when the variable is not set and nobody knows the home directory."""
    base = Path(os.environ.get("PY_CI_SHARED_CACHE") or cache_home() / "py-ci-shared")
    return base / "pginstall" / "bin"


def find_pg_bin(explicit: "str | None" = None) -> "Path | None":
    """A directory holding ``initdb`` and ``pg_ctl``: *explicit*, ``$PG_BIN``, the ``fetch`` cache, an installed ``pgserver``, or PATH."""
    candidates = [Path(value) for value in (explicit, os.environ.get("PG_BIN")) if value]
    with contextlib.suppress(OSError):  # swallow-ok: without a home directory nothing was fetched, and the other places are looked at
        candidates.append(cache_bin_dir())
    try:
        import pgserver  # type: ignore[import-not-found]

        candidates.append(Path(pgserver.__file__).resolve().parent / "pginstall" / "bin")
    except Exception:  # swallow-ok: pgserver is an optional source of binaries; its absence is the normal case
        pass
    which = find_program("pg_ctl")
    if which:
        candidates.append(Path(which).parent)
    return next((c for c in candidates if (c / f"initdb{_EXE}").is_file() and (c / f"pg_ctl{_EXE}").is_file()), None)


def free_port() -> int:
    """A TCP port on 127.0.0.1 that was free when asked (bound to port 0 and released again)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _quiet(cmd: list[str], *, check: bool, log: "Path | None" = None, also: Sequence[Path] = ()) -> None:
    """Run with no inherited pipe (the server outlives pg_ctl, and a pipe would hold the call open).

    Output goes to *log* (a FILE, which does not hold the call open) or to DEVNULL. With *check*, a failure raises a
    ``RuntimeError`` carrying the tail of *log* and of every file in *also* (the server log), since the data directory
    holding them is deleted on the way out.
    """
    with open(log, "ab") if log is not None else open(os.devnull, "wb") as out:
        code = subprocess.run(cmd, check=False, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, timeout=_SERVER_COMMAND_TIMEOUT_S).returncode
    if check and code != 0:
        tails = []
        for path in ([log] if log is not None else []) + list(also):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:  # swallow-ok: a log that cannot be read adds no tail; the error still names the command and exit code
                continue
            tails.append(f"--- {path.name} ---\n" + "\n".join(text.splitlines()[-40:]))
        raise RuntimeError(f"{Path(cmd[0]).name} failed with exit code {code}:\n" + ("\n".join(tails) or "(no output)"))


def _reap_orphans(bin_dir: Path, tmp: Path) -> None:
    """Stop and delete the servers of earlier processes that died without running their cleanup (a killed test worker).

    A directory is an orphan when its ``owner.pid`` names a process that no longer exists. Directories of live owners, other sessions and
    other users are left alone; without psutil nothing can be judged, so nothing is reaped.
    """
    try:
        import psutil  # type: ignore[import-not-found]
    except ImportError:
        logger.warning("psutil is not installed, so servers left by killed processes are not reaped; install it (it is in the dev extra)")
        return
    pg_ctl = str(bin_dir / f"pg_ctl{_EXE}")
    for d in tmp.glob("pg-embedded-*"):
        try:
            owner = int((d / "owner.pid").read_text(encoding="ascii").strip())
        except (OSError, ValueError):  # swallow-ok: an unreadable owner.pid leaves the directory alone, which is the conservative choice
            continue
        if psutil.pid_exists(owner):
            continue
        if hasattr(os, "getuid") and d.stat().st_uid != os.getuid():  # another user's server: not ours to stop or delete
            continue
        if _still_runs(d / "db"):
            _quiet([pg_ctl, "-D", str(d / "db"), "-m", "immediate", "-w", "stop"], check=False)
        shutil.rmtree(d, ignore_errors=True)


#: How far the start that ``postmaster.pid`` names may lie behind the start of the process itself. A server writes it as its first act, late on a busy machine.
_SAME_START_S = 60


def _still_runs(db: Path) -> bool:
    """Whether the server of the data directory *db* is the process whose number stands in its ``postmaster.pid``.

    ``pg_ctl stop`` signals that number whoever has it by now: after a restart of the machine it can be the PostgreSQL service."""
    import psutil  # type: ignore[import-not-found]

    try:
        lines = (db / "postmaster.pid").read_text(encoding="utf-8", errors="replace").splitlines()
        return bool(abs(psutil.Process(int(lines[0])).create_time() - int(lines[2])) < _SAME_START_S)
    except (OSError, ValueError, IndexError, psutil.Error) as exc:
        logger.debug("no running server behind %s: %s", db, type(exc).__name__)
        return False


@contextlib.contextmanager
def embedded_postgres(bin_dir: Path, *, port: "int | None" = None, user: str = "postgres") -> Iterator[str]:
    """A running server in a temporary data directory, as a libpq DSN; stopped and deleted on exit.

    Servers left behind by a process that was killed (so its ``finally`` never ran) are stopped and deleted first; see :func:`_reap_orphans`.
    """
    port = port or free_port()
    _reap_orphans(bin_dir, Path(tempfile.gettempdir()))
    data = Path(tempfile.mkdtemp(prefix="pg-embedded-"))
    (data / "owner.pid").write_text(str(os.getpid()), encoding="ascii")
    pg_ctl = str(bin_dir / f"pg_ctl{_EXE}")
    try:
        _quiet(
            [str(bin_dir / f"initdb{_EXE}"), "-D", str(data / "db"), "-U", user, "-A", "trust", "-E", "UTF8", "--no-locale", "--no-sync"],
            check=True,
            log=data / "initdb.log",
        )
        # The packaged default socket directory (/var/run/postgresql) is not writable for an unprivileged user, so the
        # server would refuse to start; keep the socket inside the throwaway data directory. Windows has no such dir.
        options = f"-p {port} -c listen_addresses=127.0.0.1 -c fsync=off -c synchronous_commit=off -c full_page_writes=off"
        if os.name != "nt":
            options += f" -k {shlex.quote(str(data))}"
        _quiet(
            [pg_ctl, "-D", str(data / "db"), "-o", options, "-l", str(data / "server.log"), "-w", "start"],
            check=True,
            log=data / "pg_ctl.log",
            also=[data / "server.log"],
        )
        try:
            yield f"host=127.0.0.1 port={port} user={user} dbname=postgres"
        finally:
            _quiet([pg_ctl, "-D", str(data / "db"), "-m", "fast", "-w", "stop"], check=False)
    finally:
        shutil.rmtree(data, ignore_errors=True)


def fresh_database(cluster_dsn: str) -> str:
    """A new empty database on *cluster_dsn*'s server, as a DSN for it. The name is generated here, never taken from input."""
    import uuid

    import psycopg2
    from psycopg2.extensions import make_dsn

    name = "t_" + uuid.uuid4().hex[:12]
    conn = psycopg2.connect(cluster_dsn, keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}"')
    finally:
        conn.close()
    if _URI.match(cluster_dsn.strip()):
        return _uri_of_database(cluster_dsn.strip(), name)
    return str(make_dsn(cluster_dsn, dbname=name))  # reads a quoted name and a DSN without one; replacing text in it returned the caller's own database


def _uri_of_database(uri: str, name: str) -> str:
    """*uri* with the database *name*. It stays a URI, since SQLAlchemy and others read nothing else."""
    head, mark, query = uri.partition("?")
    scheme, _, rest = head.partition("://")
    options = "&".join(option for option in query.split("&") if option.partition("=")[0] != "dbname")
    return f"{scheme}://{rest.partition('/')[0]}/{name}{mark if options else ''}{options}"


class NotAThrowawayServerError(RuntimeError):
    """A DSN that a writing test would use does not name a loopback TCP server, so it may be a real one."""


_LOOPBACK_NAMES = frozenset({"localhost", "::1"})
_URI = re.compile(r"^postgres(?:ql)?://", re.IGNORECASE)


def _is_loopback_host(host: str) -> bool:
    host = host.strip().strip("[]").lower()
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError as exc:
        logger.debug("host is not an IP address, not loopback: %s", type(exc).__name__)
        return False


def _split_uri(dsn: str) -> "dict[str, str]":
    """The host-bearing parts of a ``postgresql://`` URI: the authority's host list (``host``), and any ``host`` or
    ``hostaddr`` query parameter, which libpq lets override it."""
    rest = _URI.sub("", dsn.strip(), count=1)
    rest, _, query = rest.partition("?")
    authority = rest.split("/", 1)[0]
    hosts = authority.rsplit("@", 1)[-1]
    out: dict[str, str] = {}
    if hosts:
        # `[::1]:5432,[::2]:5433`: split on commas, strip each port. A bracketed IPv6 keeps its colons.
        parts = []
        for chunk in hosts.split(","):
            chunk = chunk.strip()
            parts.append(chunk[1 : chunk.index("]")] if chunk.startswith("[") and "]" in chunk else chunk.split(":", 1)[0])
        out["host"] = ",".join(unquote(p) for p in parts)
    for pair in query.split("&"):
        key, _, value = pair.partition("=")
        if key in ("host", "hostaddr"):
            out[key] = unquote(value)
    return out


_KEY_VALUE = re.compile(r"\s*([^\s=]+)\s*=\s*(?:'((?:\\.|[^'\\])*)'|((?:\\.|[^\s\\])+))")


def _split_key_value(dsn: str) -> "dict[str, str]":
    """``host``/``hostaddr`` of a ``key=value`` libpq string. Raises ValueError on text that is not ``key=value`` pairs."""
    out: dict[str, str] = {}
    pos, text = 0, dsn.strip()
    if not text:
        raise ValueError("empty")
    while pos < len(text):
        match = _KEY_VALUE.match(text, pos)
        if match is None:
            raise ValueError("not key=value")
        value = match.group(2) if match.group(2) is not None else match.group(3)
        out[match.group(1)] = re.sub(r"\\(.)", r"\1", value)
        pos = match.end()
    return out


def require_loopback_dsn(dsn: str) -> str:
    """Return *dsn* unchanged when every host it connects to is a loopback TCP address, else raise
    :class:`NotAThrowawayServerError`.

    A writing test must reach only the server :func:`embedded_postgres` starts, which listens on ``127.0.0.1``. A free-form
    environment variable can be overwritten with a production DSN, so the test refuses anything that is not loopback:
    a remote host, a DSN with no host (libpq then falls back to ``PGHOST`` or a local socket, neither of which is the
    harness), a unix-socket path, an unparseable string. Every host of a multi-host DSN, and ``hostaddr`` when present,
    must qualify. The message names the reason only: never the DSN, its host or its password, because the DSN may be real.
    """
    text = dsn if isinstance(dsn, str) else ""
    try:
        parts = _split_uri(text) if _URI.match(text.strip()) else _split_key_value(text)
    except ValueError:
        raise NotAThrowawayServerError("the DSN is not parseable, so it cannot be shown to name a loopback server") from None
    hosts = [h for h in (parts.get("hostaddr", "") or parts.get("host", "")).split(",")]
    if not any(h.strip() for h in hosts):
        raise NotAThrowawayServerError("the DSN names no host (a local socket or the PGHOST default), which is not the loopback throwaway server")
    if not all(_is_loopback_host(h) for h in hosts):
        raise NotAThrowawayServerError("the DSN names a host that is not a loopback address, so it may be a real server")
    return dsn


def throwaway_dsn_from_env(var: str, *, environ: "Mapping[str, str] | None" = None) -> "str | None":
    """The DSN in environment variable *var* (the one ``run --env`` sets), checked by :func:`require_loopback_dsn`; None
    when it is unset or empty, which is how a writing test knows it is outside the harness and must skip.

    The refusal names *var* and the reason, never the value.
    """
    raw = (os.environ if environ is None else environ).get(var) or None
    if raw is None:
        return None
    try:
        return require_loopback_dsn(raw)
    except NotAThrowawayServerError as exc:
        raise NotAThrowawayServerError(f"{var}: {exc}; a writing test runs only against the local throwaway server") from None


def main_checkout_file(relative: "str | Path", *, cwd: "Path | None" = None) -> "Path | None":
    """*relative* (to the repository root) in the MAIN worktree, when *cwd* is inside a linked worktree."""
    cwd = cwd or Path.cwd()
    from ._core.git import GitError, git_output

    try:
        common = git_output(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    except GitError as exc:
        logger.debug("could not resolve git common dir: %s", type(exc).__name__)
        return None
    main_root = Path(common).parent
    candidate = main_root / relative
    return candidate if candidate.is_file() else None


def run(argv: Sequence[str], *, env_var: str, bin_dir: "Path | None", missing_exit: int = 0) -> int:
    """Run ``argv`` with a throwaway Postgres server's DSN in ``env_var``; without binaries print a loud skip notice and return ``missing_exit``."""
    if bin_dir is None:
        write_text(
            err=True,
            text="\n" + "!" * 78 + "\n"
            f"!! SKIPPED: no Postgres binaries (set PG_BIN, or `pip install pgserver`). The command\n"
            f"!! below did NOT run, so nothing it guards was checked:\n!!   {' '.join(argv)}\n" + "!" * 78 + "\n\n",
        )
        return missing_exit
    with embedded_postgres(bin_dir) as dsn:
        return subprocess.run(list(argv), env={**os.environ, env_var: dsn}, check=False).returncode


#: The pgserver wheel carries a relocatable PostgreSQL build; its binaries do not depend on the Python it was
#: built for, so a cp312 wheel serves any interpreter.
PGSERVER_VERSION = "0.1.4"
#: The file beside ``bin`` that names the version of the binaries, and the version of a cache from before it was written.
_VERSION_FILE = "pgserver-version"
_UNMARKED_VERSION = "0.1.4"
#: SHA-256 of the pgserver wheel per platform tag, for the cp312 wheel that ``fetch`` asks pip for. The bytes are checked before
#: anything is unpacked: a wheel whose digest is not listed, or does not match, is never extracted. A platform with no digest here
#: fails with the ``PG_BIN`` hint rather than running unverified binaries.
_PGSERVER_WHEEL_SHA256 = {
    "win_amd64": "406e9355334e40754160a33d93f18a848720a38cd0b68da50be2ea272c89ed2d",  # pragma: allowlist secret
    "manylinux_2_17_x86_64": "1a5d07c61d51f2abfef4ef61e2ef5cd014b994f7e09de8d3c140d2cf370e84a8",  # pragma: allowlist secret
    "macosx_11_0_arm64": "780fa89f26a960cca0215caf471e70848dd8597bd8ceaeba7faf42170278980c",  # pragma: allowlist secret
    "macosx_10_9_x86_64": "dc34f88561b18bc08edd98a84528f99a3720fe713a4e39a4a6210a4d009fe465",  # pragma: allowlist secret
}
#: The tzdata wheel (pure Python, so one digest for every platform) that the timezone database is copied from.
TZDATA_VERSION = "2026.5"
_TZDATA_WHEEL_SHA256 = "b683bd1b6659ddcd810ff02ad09ba821d4bf1065072805063eb35c49617905ac"  # pragma: allowlist secret
#: (sys.platform prefix, normalised machine) -> wheel platform tag. The machine matters: an x86-64 Mac or an arm64 Linux
#: box given the other architecture's binaries fails at the first exec.
_WHEEL_PLATFORM = {
    ("win32", "x86_64"): "win_amd64",
    ("linux", "x86_64"): "manylinux_2_17_x86_64",
    ("linux", "aarch64"): "manylinux_2_17_aarch64",
    ("darwin", "arm64"): "macosx_11_0_arm64",
    ("darwin", "x86_64"): "macosx_10_9_x86_64",
}
_MACHINE_ALIASES = {"amd64": "x86_64", "x64": "x86_64", "arm64": "arm64", "aarch64": "aarch64"}


def wheel_platform(sys_platform: "str | None" = None, machine: "str | None" = None) -> "str | None":
    """The pgserver wheel platform tag for this OS and CPU, or None when no wheel is known for the pair."""
    sys_platform = sys_platform or sys.platform
    raw = (machine or platform.machine() or "").lower()
    arch = _MACHINE_ALIASES.get(raw, raw)
    if sys_platform.startswith("darwin") and arch == "aarch64":
        arch = "arm64"
    if sys_platform.startswith("linux") and arch == "arm64":
        arch = "aarch64"
    return next((tag for (key, cpu), tag in _WHEEL_PLATFORM.items() if sys_platform.startswith(key) and cpu == arch), None)


def _verified_wheel(directory: str, pattern: str, digest: str) -> Path:
    """The single wheel matching *pattern* in *directory*, after its SHA-256 has been checked against *digest*."""
    import hashlib

    wheel = next(Path(directory).glob(pattern))
    actual = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if actual != digest:
        raise RuntimeError(f"{wheel.name} does not match its pinned SHA-256 (got {actual}); refusing to unpack it")
    return wheel


def _install_timezone_database(target: Path) -> None:
    """Give an unpacked pgserver build its ``timezone/`` directory from the ``tzdata`` wheel; a no-op when it is already there.

    The pgserver build ships ``timezonesets`` (abbreviations) but not the zone files, so ``SET TimeZone = 'UTC'`` or ``'Europe/Moscow'``
    is refused ("invalid value for parameter TimeZone") and every test or statement that sets a session zone fails on the embedded
    server only. The ``tzdata`` wheel carries the same TZif files Postgres reads. A download that fails is reported and not fatal: the
    server still starts, and only the tests that name a zone cannot run.
    """
    import zipfile

    tz_dir = target / "share" / "postgresql" / "timezone"
    if (tz_dir / "UTC").is_file():
        return
    with tempfile.TemporaryDirectory() as tmp:
        try:
            subprocess.run(
                [sys.executable, "-m", "pip", "download", f"tzdata=={TZDATA_VERSION}", "--no-deps", "--only-binary=:all:", "-d", tmp, "-q"],
                check=True,
                timeout=_DOWNLOAD_TIMEOUT_S,
            )
            wheel = _verified_wheel(tmp, "tzdata-*.whl", _TZDATA_WHEEL_SHA256)
            with zipfile.ZipFile(wheel) as zf:
                members = [m for m in zf.namelist() if m.startswith("tzdata/zoneinfo/") and not m.endswith("/")]
                zf.extractall(tmp, members)
            _copy_with_last(Path(tmp) / "tzdata" / "zoneinfo", tz_dir, "UTC")
        except (subprocess.CalledProcessError, StopIteration, OSError, RuntimeError) as exc:
            write_text(err=True, text=f"!! no timezone database for the embedded Postgres ({type(exc).__name__}): tests that SET TimeZone cannot run on it\n")


def _copy_with_last(source: Path, target: Path, last: str) -> None:
    """Copy the tree *source* into *target*, the file *last* after all others: whoever looks for that one file finds a complete copy or none."""

    def without_last(folder: str, names: "list[str]") -> "set[str]":
        return {name for name in names if Path(folder, name) == source / last}

    shutil.copytree(source, target, dirs_exist_ok=True, ignore=without_last)
    shutil.copy2(source / last, target / last)


def _make_room(unpacked: Path, target: Path, *, own: bool) -> None:
    """Remove *target*, the tool's *own* cache, with what an earlier unpack left there. In a folder of the caller nothing is removed, and nothing that is there
    is written over."""
    if not own:
        files = [file.relative_to(unpacked) for file in unpacked.rglob("*") if file.is_file()]  # walk-ok: the server archive, unpacked a moment ago
        taken = [target / file for file in files if (target / file).exists()]
        if taken:
            raise RuntimeError(f"{taken[0]} is there already ({len(taken)} such files), and fetch writes over nothing in a folder of yours: name an empty one")
        return
    if not target.exists():
        return
    old = target.with_name(f"{target.name}.old-{os.getpid()}")
    try:
        os.rename(target, old)  # as a whole or not at all: a server that runs from there keeps its files
    except OSError as exc:
        raise RuntimeError(f"{target} cannot be replaced, a server from there may be running: {exc}") from exc
    remove_tree(old)


def _unpacked_version(bin_dir: Path) -> "str | None":
    """The version of the binaries in *bin_dir*, None when there are none."""
    if not (bin_dir / f"initdb{_EXE}").is_file():
        return None
    mark = bin_dir.parent / _VERSION_FILE
    return mark.read_text(encoding="utf-8").strip() if mark.is_file() else _UNMARKED_VERSION


def fetch(dest: "Path | None" = None, *, version: str = PGSERVER_VERSION) -> Path:
    """Download the pgserver wheel for this platform and unpack its ``pginstall/`` into the cache, plus the timezone database. Idempotent.

    *dest* names a ``bin`` folder elsewhere; ``lib/`` and ``share/`` go beside it. No file that is there already is replaced or removed. Another version in the
    cache is replaced, unless a server runs from it. Of two processes that need the binaries at once, one downloads them and the other one waits."""
    if dest is not None and dest.name != "bin":
        raise ValueError(f"dest must be a folder called bin, the wheel has its lib and share beside that: {dest}")
    if dest is not None:
        return _fetch_into(dest, version, own=False)
    bin_dir = cache_bin_dir()
    bin_dir.parent.parent.mkdir(parents=True, exist_ok=True)

    def waiting() -> None:
        logger.warning("another process is unpacking the PostgreSQL binaries into %s; waiting for it", bin_dir.parent)

    with file_lock(bin_dir.parent.with_name(f"{bin_dir.parent.name}.lock"), _DOWNLOAD_TIMEOUT_S, waiting) as alone:
        if not alone:
            raise RuntimeError(f"another process has been unpacking the binaries into {bin_dir.parent} for {_DOWNLOAD_TIMEOUT_S} s")
        return _fetch_into(bin_dir, version, own=True)


def _fetch_into(bin_dir: Path, version: str, *, own: bool) -> Path:
    import zipfile

    there = _unpacked_version(bin_dir)
    if there is not None and there != version and not own:
        raise RuntimeError(f"{bin_dir} holds version {there}, not {version}, and fetch replaces nothing in a folder of yours: name an empty one")
    if there == version:
        if (bin_dir.parent / "share" / "postgresql").is_dir():  # a real pginstall; an unpack from before the tz step lacks the zone files
            _install_timezone_database(bin_dir.parent)
        return bin_dir
    tag = wheel_platform()
    if tag is None or tag not in _PGSERVER_WHEEL_SHA256:
        raise RuntimeError(f"no pgserver wheel with a verified digest for {sys.platform}/{platform.machine()}; set PG_BIN instead")
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                f"pgserver=={version}",
                "--no-deps",
                "--only-binary=:all:",
                "--python-version",
                "3.12",
                "--platform",
                tag,
                "-d",
                tmp,
                "-q",
            ],
            check=True,
            timeout=_DOWNLOAD_TIMEOUT_S,
        )
        wheel = _verified_wheel(tmp, "pgserver-*.whl", _PGSERVER_WHEEL_SHA256[tag])
        with zipfile.ZipFile(wheel) as zf:
            members = [m for m in zf.namelist() if m.startswith("pgserver/pginstall/")]
            zf.extractall(tmp, members)
        target = bin_dir.parent
        unpacked = Path(tmp) / "pgserver" / "pginstall"
        (unpacked / _VERSION_FILE).write_text(f"{version}\n", encoding="utf-8")
        _make_room(unpacked, target, own=own)
        _copy_with_last(unpacked, target, f"bin/initdb{_EXE}")  # its presence is what says that the server is there
    _install_timezone_database(bin_dir.parent)
    return bin_dir


def main(args: "Sequence[str] | None" = None) -> int:
    """Command line entry point of the embedded Postgres helper: ``fetch`` downloads the binaries, ``run`` runs a command against a throwaway server."""
    parser = argparse.ArgumentParser(prog="python -m py_ci_shared.embedded_postgres")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch", help=f"download the pgserver {PGSERVER_VERSION} binaries into $PY_CI_SHARED_CACHE or ~/.cache/py-ci-shared")
    r = sub.add_parser("run", help="run a command with a throwaway server's DSN in an environment variable")
    r.add_argument("--env", required=True, help="the environment variable to set to the DSN")
    r.add_argument("--pg-bin", default=None)
    r.add_argument("--missing-exit", type=int, default=0, help="exit code when no binaries are found (default 0, printed loudly)")
    r.add_argument("command", nargs=argparse.REMAINDER)
    ns = parser.parse_args(args)
    if ns.cmd == "fetch":
        try:
            cache_bin_dir()
        except OSError as exc:
            parser.error(f"{exc} Name a folder in PY_CI_SHARED_CACHE.")
        write_text(f"{fetch()}\n")
        return 0
    # Only the separator itself: a `--` further on belongs to the command (`pytest -- -x`, `git log -- path`).
    command = list(ns.command[1:] if ns.command[:1] == ["--"] else ns.command)
    if not command:
        parser.error("no command given after --")
    return run(command, env_var=ns.env, bin_dir=find_pg_bin(ns.pg_bin), missing_exit=ns.missing_exit)


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
