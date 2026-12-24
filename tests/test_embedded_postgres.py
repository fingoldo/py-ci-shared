"""Unit tests for embedded_postgres: a throwaway server, a loud skip, and the main checkout's files."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from py_ci_shared.embedded_postgres import embedded_postgres, find_pg_bin, main_checkout_file, run
from py_ci_shared._core.git import git_env


def test_no_binaries_is_a_loud_skip_with_the_chosen_exit_code(capsys):
    assert run(["python", "-c", "raise SystemExit(9)"], env_var="X_DSN", bin_dir=None, missing_exit=3) == 3
    err = capsys.readouterr().err
    assert "SKIPPED" in err and "did NOT run" in err


def test_find_pg_bin_takes_a_directory_only_when_both_binaries_are_there(tmp_path):
    exe = ".exe" if os.name == "nt" else ""
    full, half = tmp_path / "full", tmp_path / "half"
    full.mkdir()
    half.mkdir()
    for name in ("initdb", "pg_ctl"):
        (full / f"{name}{exe}").write_text("", encoding="utf-8")
    (half / f"pg_ctl{exe}").write_text("", encoding="utf-8")
    assert find_pg_bin(str(full)) == full
    assert find_pg_bin(str(half)) != half


def test_the_fetch_cache_is_searched(tmp_path, monkeypatch):
    """A hook on a machine with no PG_BIN still finds binaries that `fetch` unpacked earlier."""
    exe = ".exe" if os.name == "nt" else ""
    monkeypatch.delenv("PG_BIN", raising=False)
    monkeypatch.setenv("PY_CI_SHARED_CACHE", str(tmp_path))
    bin_dir = tmp_path / "pginstall" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("initdb", "pg_ctl"):
        (bin_dir / f"{name}{exe}").write_text("", encoding="utf-8")
    from py_ci_shared.embedded_postgres import cache_bin_dir, fetch

    assert cache_bin_dir() == bin_dir
    assert find_pg_bin() == bin_dir
    assert fetch() == bin_dir, "fetch is idempotent: an unpacked cache is not downloaded again"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=git_env())


def test_main_checkout_file_is_found_from_a_linked_worktree(tmp_path):
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q")
    _git(main, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "x")
    (main / "sub").mkdir()
    (main / "sub" / ".env").write_text("A=1\n", encoding="utf-8")
    _git(main, "worktree", "add", "-q", "--detach", str(tmp_path / "wt"))
    found = main_checkout_file("sub/.env", cwd=tmp_path / "wt")
    assert found is not None and found.resolve() == (main / "sub" / ".env").resolve()
    assert main_checkout_file("sub/absent", cwd=tmp_path / "wt") is None


def test_outside_a_repository_there_is_no_main_checkout(tmp_path):
    assert main_checkout_file(".env", cwd=tmp_path) is None


_SERVER_GONE_GRACE_SECONDS = 20
#: The first message of the PostgreSQL wire protocol a client may send: length 8, request code 80877103 (SSLRequest). A server answers one byte, `S` or `N`.
_SSL_REQUEST = bytes.fromhex("0000000804d2162f")


def _speaks_postgres(port: int) -> bool:
    """Whether something on 127.0.0.1:*port* answers the SSLRequest of the Postgres protocol; a closed port, a timeout or another protocol is ``False``."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2) as conn:
            conn.settimeout(2)
            conn.sendall(_SSL_REQUEST)
            return conn.recv(1) in (b"S", b"N")
    except OSError:
        return False


@pytest.mark.skipif(find_pg_bin() is None, reason="no Postgres binaries here (PG_BIN / pgserver / PATH)")
@pytest.mark.xdist_group("postgres")
def test_a_real_server_starts_accepts_a_connection_and_is_gone_after():
    with embedded_postgres(find_pg_bin()) as dsn:  # type: ignore[arg-type]
        port = int(re.search(r"port=(\d+)", dsn).group(1))  # type: ignore[union-attr]
        with socket.create_connection(("127.0.0.1", port), timeout=5):
            pass
    # "Gone" means nothing on that port speaks the Postgres protocol any more, within a grace period: `pg_ctl stop -w` can return before the listener of a
    # loaded Windows machine is closed, and the port may meanwhile belong to an unrelated local process, which a bare "connection refused" check cannot tell apart.
    deadline = time.monotonic() + _SERVER_GONE_GRACE_SECONDS
    while _speaks_postgres(port):
        assert time.monotonic() < deadline, f"a Postgres server still answers on port {port} {_SERVER_GONE_GRACE_SECONDS} s after the context exited"
        time.sleep(0.25)


def _serve_once(reply: bytes) -> "tuple[int, threading.Thread]":
    """A one-shot loopback listener that reads the client's first message and answers *reply* (nothing when empty), and its port."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def _answer() -> None:
        with listener:
            conn, _ = listener.accept()
            with conn:
                conn.recv(8)
                if reply:
                    conn.sendall(reply)

    thread = threading.Thread(target=_answer, daemon=True)
    thread.start()
    return listener.getsockname()[1], thread


@pytest.mark.parametrize("reply", [b"N", b"S"])
def test_a_listener_that_answers_the_ssl_request_speaks_postgres(reply):
    port, thread = _serve_once(reply)
    assert _speaks_postgres(port) is True
    thread.join(timeout=5)


def test_a_listener_of_another_protocol_does_not_speak_postgres():
    port, thread = _serve_once(b"HTTP/1.1 400 Bad Request\r\n")
    assert _speaks_postgres(port) is False
    thread.join(timeout=5)


def test_a_closed_port_does_not_speak_postgres():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    assert _speaks_postgres(port) is False


def test_run_hands_the_command_its_dsn(monkeypatch):
    """``run`` gives the command the DSN of the server it started, in the named variable. The server is replaced by a stand-in DSN here: the contract is the handoff, not a server."""
    import contextlib

    import py_ci_shared.embedded_postgres as ep

    @contextlib.contextmanager
    def _stand_in(bin_dir, **kwargs):
        yield "host=127.0.0.1 port=5999 user=postgres dbname=postgres"

    monkeypatch.setattr(ep, "embedded_postgres", _stand_in)
    code = run([sys.executable, "-c", "import os; raise SystemExit(0 if 'port=' in os.environ['X_DSN'] else 5)"], env_var="X_DSN", bin_dir=Path(sys.executable))
    dsn_left_set = "X_DSN" in os.environ  # a bool: an operand `os.environ` makes pytest print every variable
    assert code == 0 and not dsn_left_set


def test_a_failing_setup_command_raises_with_its_output(tmp_path):
    from py_ci_shared.embedded_postgres import _quiet

    log = tmp_path / "initdb.log"
    server = tmp_path / "server.log"
    server.write_text("FATAL: could not bind\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="failed with exit code 3") as info:
        _quiet([sys.executable, "-c", "print('initdb: invalid locale'); raise SystemExit(3)"], check=True, log=log, also=[server])
    message = str(info.value)
    assert "exit code 3" in message and "initdb: invalid locale" in message and "could not bind" in message
    _quiet([sys.executable, "-c", "print('ok')"], check=True, log=log)


@pytest.mark.parametrize(
    "plat,machine,tag",
    [
        ("win32", "AMD64", "win_amd64"),
        ("linux", "x86_64", "manylinux_2_17_x86_64"),
        ("linux", "aarch64", "manylinux_2_17_aarch64"),
        ("darwin", "arm64", "macosx_11_0_arm64"),
        ("darwin", "x86_64", "macosx_10_9_x86_64"),
        ("win32", "ARM64", None),
        ("sunos5", "x86_64", None),
    ],
)
def test_the_wheel_follows_the_cpu_as_well_as_the_os(plat, machine, tag):
    from py_ci_shared.embedded_postgres import wheel_platform

    assert wheel_platform(plat, machine) == tag


def _fake_wheels(monkeypatch, ep) -> None:
    """Replace both downloads by small wheels: a server of two programs and one library, and one time zone."""
    import zipfile

    exe = ".exe" if os.name == "nt" else ""

    def fake_download(cmd, check, **_kwargs):
        out = Path(cmd[cmd.index("-d") + 1])
        if any(part.startswith("tzdata") for part in cmd):
            with zipfile.ZipFile(out / "tzdata-2026.5-py2.py3-none-any.whl", "w") as zf:
                zf.writestr("tzdata/zoneinfo/UTC", "")
            return subprocess.CompletedProcess(cmd, 0)
        with zipfile.ZipFile(out / "pgserver-0.1.4-py3-none-any.whl", "w") as zf:
            zf.writestr(f"pgserver/pginstall/bin/initdb{exe}", "")
            zf.writestr(f"pgserver/pginstall/bin/pg_ctl{exe}", "")
            zf.writestr("pgserver/pginstall/lib/libpq.so", "")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(ep, "_verified_wheel", _unverified_wheel)
    monkeypatch.setattr(ep.subprocess, "run", fake_download)
    monkeypatch.setattr(ep, "wheel_platform", lambda *a, **k: "win_amd64")


def _tree(root: Path) -> "dict[str, str]":
    return {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8") for path in root.rglob("*") if path.is_file()}


def test_fetch_into_a_custom_dest_removes_nothing(tmp_path, monkeypatch):
    """``bin``, ``lib`` and ``share`` beside *dest* were deleted before the unpack: with ``dest=tools/bin`` the caller's own ``tools/lib`` was gone."""
    import py_ci_shared.embedded_postgres as ep

    _fake_wheels(monkeypatch, ep)
    tools = tmp_path / "tools"
    for name in ("mine/keep.txt", "notes.txt", "lib/own.so", "bin/own_tool"):
        (tools / name).parent.mkdir(parents=True, exist_ok=True)
        (tools / name).write_text(f"my {name}", encoding="utf-8")
    before = _tree(tools)
    assert ep.fetch(tools / "bin") == tools / "bin"
    exe = ".exe" if os.name == "nt" else ""
    assert (tools / "bin" / f"initdb{exe}").is_file() and (tools / "lib" / "libpq.so").is_file()
    assert {name: text for name, text in _tree(tools).items() if name in before} == before


def test_fetch_writes_over_no_file_of_the_caller(tmp_path, monkeypatch):
    import py_ci_shared.embedded_postgres as ep

    _fake_wheels(monkeypatch, ep)
    own = tmp_path / "tools" / "lib" / "libpq.so"
    own.parent.mkdir(parents=True)
    own.write_text("mine", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"libpq\.so is there already \(1 such files\)"):
        ep.fetch(tmp_path / "tools" / "bin")
    assert _tree(tmp_path / "tools") == {"lib/libpq.so": "mine"}
    with pytest.raises(ValueError, match="must be a folder called bin"):
        ep.fetch(tmp_path / "postgres")


def test_an_unpack_that_was_interrupted_is_done_again(tmp_path, monkeypatch):
    """``initdb`` was among the first files, and its presence is what says that the server is there: a half cache was used from then on."""
    import py_ci_shared.embedded_postgres as ep

    _fake_wheels(monkeypatch, ep)
    monkeypatch.setattr(ep, "cache_bin_dir", lambda *a, **k: tmp_path / "cache" / "bin")
    copy, copy_tree, copied = ep.shutil.copy2, ep.shutil.copytree, []

    def full_after_one_file(source, target, **kwargs):
        if copied:
            raise OSError(28, "No space left on device")
        copied.append(Path(source).name)
        return copy(source, target, **kwargs)

    def copy_onto_a_full_disk(source, target, *args, **kwargs):
        given = {} if args else {"copy_function": full_after_one_file}  # for the folders below it calls itself, with everything by position
        return copy_tree(source, target, *args, **given, **kwargs)

    exe = ".exe" if os.name == "nt" else ""
    with monkeypatch.context() as patch:
        patch.setattr(ep.shutil, "copytree", copy_onto_a_full_disk)
        with pytest.raises((OSError, ep.shutil.Error)):
            ep.fetch()
    assert copied and copied != [f"initdb{exe}"] and not (tmp_path / "cache" / "bin" / f"initdb{exe}").exists()
    (tmp_path / "cache" / "lib").mkdir(exist_ok=True)
    (tmp_path / "cache" / "lib" / "half.so").write_text("half", encoding="utf-8")
    assert ep.fetch() == tmp_path / "cache" / "bin"
    assert set(_tree(tmp_path / "cache")) == {f"bin/initdb{exe}", f"bin/pg_ctl{exe}", "lib/libpq.so", "share/postgresql/timezone/UTC", "pgserver-version"}


def test_another_version_in_the_cache_is_replaced_and_one_of_the_caller_is_not(tmp_path, monkeypatch):
    """The folder of an old version was returned for every version, so a new ``PGSERVER_VERSION`` never reached a machine that had a cache."""
    import py_ci_shared.embedded_postgres as ep

    _fake_wheels(monkeypatch, ep)
    monkeypatch.setenv("PY_CI_SHARED_CACHE", str(tmp_path / "cache"))
    root = ep.cache_bin_dir().parent
    ep.fetch()
    (root / "lib" / "old.so").write_text("old", encoding="utf-8")
    ep.fetch()
    assert (root / "lib" / "old.so").exists(), "the same version is not unpacked again"
    ep.fetch(version="0.2.0")
    assert (root / "pgserver-version").read_text(encoding="utf-8") == "0.2.0\n" and not (root / "lib" / "old.so").exists()
    assert sorted(path.name for path in root.parent.iterdir()) == ["pginstall", "pginstall.lock"]

    mine = tmp_path / "mine" / "bin"
    ep.fetch(mine)
    before = _tree(mine.parent)
    with pytest.raises(RuntimeError, match=r"holds version 0\.1\.4, not 0\.2\.0"):
        ep.fetch(mine, version="0.2.0")
    assert _tree(mine.parent) == before


def test_binaries_in_use_are_replaced_as_a_whole_or_not_at_all(tmp_path, monkeypatch):
    """``postgres.exe`` of a running server cannot be deleted, and ``initdb`` beside it was gone already."""
    import py_ci_shared.embedded_postgres as ep

    _fake_wheels(monkeypatch, ep)
    monkeypatch.setenv("PY_CI_SHARED_CACHE", str(tmp_path / "cache"))
    ep.fetch()
    before = _tree(tmp_path / "cache" / "pginstall")

    def in_use(source, target):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(ep.os, "rename", in_use)
    with pytest.raises(RuntimeError, match="a server from there may be running"):
        ep.fetch(version="0.2.0")
    assert _tree(tmp_path / "cache" / "pginstall") == before


def test_two_fetches_at_once_unpack_the_binaries_once(tmp_path, monkeypatch):
    import threading

    import py_ci_shared.embedded_postgres as ep

    _fake_wheels(monkeypatch, ep)
    monkeypatch.setenv("PY_CI_SHARED_CACHE", str(tmp_path / "cache"))
    copies, copy = [], ep._copy_with_last
    started, second_waits = threading.Event(), threading.Event()

    def slow_copy(source, target, last):
        if "initdb" not in last:  # the time zones
            return copy(source, target, last)
        copies.append(target)
        started.set()
        assert second_waits.wait(30)
        return copy(source, target, last)

    monkeypatch.setattr(ep, "_copy_with_last", slow_copy)
    monkeypatch.setattr(ep.logger, "warning", lambda *args: second_waits.set() if "another process is unpacking" in args[0] else None)
    first = threading.Thread(target=ep.fetch)
    first.start()
    assert started.wait(30)
    assert ep.fetch() == tmp_path / "cache" / "pginstall" / "bin"
    first.join(30)
    assert len(copies) == 1


@pytest.mark.parametrize(
    "dsn",
    [
        "host=127.0.0.1 port=5432 user=postgres dbname=postgres",
        "postgresql://postgres@127.0.0.1:61784/postgres",
        "postgresql://postgres@127.0.0.1:61784/appdata?sslmode=disable",
        "postgresql://postgres@127.0.0.1:61784?dbname=appdata&sslmode=disable",
        "postgresql://127.0.0.1?dbname=appdata",
        "host=127.0.0.1 dbname=appdata",
        "host=127.0.0.1 dbname='postgres'",
        "host=127.0.0.1 dbname=postgres_test",
        "host=127.0.0.1",
    ],
)
def test_a_fresh_database_is_the_one_that_was_made(monkeypatch, dsn):
    """The name was put in by replacing the text ``dbname=postgres``: for every other form the DSN of the caller's own database came back, for tests that drop
    tables."""
    psycopg2 = pytest.importorskip("psycopg2")
    from psycopg2.extensions import parse_dsn

    from py_ci_shared.embedded_postgres import fresh_database

    said = []

    class _Fake:
        autocommit = False

        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def execute(self, statement):
            said.append(statement)

        def close(self):
            return None

    monkeypatch.setattr(psycopg2, "connect", lambda given, **_kwargs: _Fake() if given == dsn else None)
    made = fresh_database(dsn)
    assert made.startswith("postgresql://") is dsn.startswith("postgresql://"), "SQLAlchemy reads a URI only"
    parts = parse_dsn(made)
    assert said == [f'CREATE DATABASE "{parts["dbname"]}"'] and re.fullmatch("t_[0-9a-f]{12}", parts["dbname"])
    assert {k: v for k, v in parts.items() if k != "dbname"} == {k: v for k, v in parse_dsn(dsn).items() if k != "dbname"}


def _fake_pip(monkeypatch, ep, *, fail_tz: bool = False) -> list[list[str]]:
    """Replace the pip download with a fake that writes a tzdata wheel (or fails for it); the calls are recorded."""
    import zipfile

    calls: list[list[str]] = []

    def fake(cmd, check, **_kwargs):
        calls.append(list(cmd))
        if fail_tz:
            raise subprocess.CalledProcessError(1, cmd)
        out = Path(cmd[cmd.index("-d") + 1])
        with zipfile.ZipFile(out / "tzdata-2026.5-py2.py3-none-any.whl", "w") as zf:
            zf.writestr("tzdata/zoneinfo/UTC", "")
            zf.writestr("tzdata/zoneinfo/Europe/Moscow", "")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(ep.subprocess, "run", fake)
    return calls


def _unpacked_pginstall(root: Path) -> Path:
    exe = ".exe" if os.name == "nt" else ""
    (root / "bin").mkdir(parents=True)
    for name in ("initdb", "pg_ctl"):
        (root / "bin" / f"{name}{exe}").write_text("", encoding="utf-8")
    (root / "share" / "postgresql" / "timezonesets").mkdir(parents=True)
    return root / "bin"


def test_a_cache_unpacked_before_the_timezone_step_gets_the_zone_files(tmp_path, monkeypatch):
    """The pgserver build has no timezone/ directory, so SET TimeZone = 'UTC' failed on the embedded server; fetch adds it to an existing cache."""
    import py_ci_shared.embedded_postgres as ep

    monkeypatch.setattr(ep, "_verified_wheel", _unverified_wheel)
    bin_dir = _unpacked_pginstall(tmp_path / "pginstall")
    calls = _fake_pip(monkeypatch, ep)
    assert ep.fetch(bin_dir) == bin_dir
    zones = tmp_path / "pginstall" / "share" / "postgresql" / "timezone"
    assert (zones / "UTC").is_file() and (zones / "Europe" / "Moscow").is_file()
    assert len(calls) == 1 and "tzdata==2026.5" in calls[0]


def test_a_cache_that_has_its_zone_files_is_not_downloaded_again(tmp_path, monkeypatch):
    import py_ci_shared.embedded_postgres as ep

    bin_dir = _unpacked_pginstall(tmp_path / "pginstall")
    zones = tmp_path / "pginstall" / "share" / "postgresql" / "timezone"
    zones.mkdir()
    (zones / "UTC").write_text("", encoding="utf-8")
    calls = _fake_pip(monkeypatch, ep)
    assert ep.fetch(bin_dir) == bin_dir
    assert calls == []


def test_a_folder_of_half_the_zone_files_is_filled(tmp_path, monkeypatch):
    """An interrupted copy left the folder, and the folder alone was taken for the whole database."""
    import py_ci_shared.embedded_postgres as ep

    monkeypatch.setattr(ep, "_verified_wheel", _unverified_wheel)
    bin_dir = _unpacked_pginstall(tmp_path / "pginstall")
    zones = tmp_path / "pginstall" / "share" / "postgresql" / "timezone"
    (zones / "Europe").mkdir(parents=True)
    calls = _fake_pip(monkeypatch, ep)
    assert ep.fetch(bin_dir) == bin_dir
    assert len(calls) == 1 and (zones / "UTC").is_file() and (zones / "Europe" / "Moscow").is_file()


def test_a_failed_tzdata_download_is_reported_and_does_not_stop_the_server(tmp_path, monkeypatch, capsys):
    import py_ci_shared.embedded_postgres as ep

    bin_dir = _unpacked_pginstall(tmp_path / "pginstall")
    _fake_pip(monkeypatch, ep, fail_tz=True)
    assert ep.fetch(bin_dir) == bin_dir
    assert "no timezone database" in capsys.readouterr().err
    assert not (tmp_path / "pginstall" / "share" / "postgresql" / "timezone").exists()


def test_the_cli_keeps_a_double_dash_that_belongs_to_the_command(capsys, monkeypatch):
    import py_ci_shared.embedded_postgres as ep

    monkeypatch.setattr(ep, "find_pg_bin", lambda explicit=None: None)
    assert ep.main(["run", "--env", "X_DSN", "--missing-exit", "4", "--", "git", "log", "--", "path"]) == 4
    assert "git log -- path" in capsys.readouterr().err


def test_a_server_left_by_a_killed_process_is_reaped_and_a_live_one_is_kept(tmp_path):
    """A test worker killed mid-test never runs its cleanup, so its data directory and server outlive it. A new start removes the directory of a
    dead owner and leaves the directory of a live owner alone (another session or worker). No server is started here: the directories are the subject."""
    import os as _os

    pytest.importorskip("psutil")  # the reaper judges owners by pid; without psutil it is a no-op by design
    from py_ci_shared.embedded_postgres import _reap_orphans

    dead = tmp_path / "pg-embedded-dead"
    (dead / "db").mkdir(parents=True)
    (dead / "owner.pid").write_text("999999", encoding="ascii")  # no such process
    live = tmp_path / "pg-embedded-live"
    (live / "db").mkdir(parents=True)
    (live / "owner.pid").write_text(str(_os.getpid()), encoding="ascii")  # this process is alive
    _reap_orphans(Path(sys.executable), tmp_path)
    assert not dead.exists()
    assert live.is_dir()


@pytest.mark.parametrize("server", ["ours", "another process", "garbled"])
def test_only_a_server_that_still_runs_is_stopped(tmp_path, monkeypatch, server):
    """``pg_ctl stop`` signals the number in ``postmaster.pid``, whoever has it by now: after a restart of the machine that can be the PostgreSQL service."""
    psutil = pytest.importorskip("psutil")
    import py_ci_shared.embedded_postgres as ep

    started = int(psutil.Process().create_time())
    text = {"ours": f"{os.getpid()}\ndb\n{started + 1}\n5432\n", "another process": f"{os.getpid()}\ndb\n{started - 86400}\n5432\n", "garbled": "\n"}[server]
    left = tmp_path / "pg-embedded-left"
    (left / "db").mkdir(parents=True)
    (left / "db" / "postmaster.pid").write_text(text, encoding="utf-8")
    (left / "owner.pid").write_text("999999", encoding="ascii")  # no such process
    asked: "list[str]" = []
    monkeypatch.setattr(ep, "_quiet", lambda cmd, **_kwargs: asked.append(cmd[-1]))
    ep._reap_orphans(Path(sys.executable).parent, tmp_path)
    assert asked == (["stop"] if server == "ours" else []) and not left.exists()


def _unverified_wheel(directory, pattern, digest):
    """Stand-in for the digest check, for tests whose fake wheels have no pinned bytes; the check itself is tested below."""
    from pathlib import Path as _Path

    return next(_Path(directory).glob(pattern))


def test_a_wheel_with_its_pinned_digest_is_accepted(tmp_path):
    import hashlib

    import py_ci_shared.embedded_postgres as ep

    wheel = tmp_path / "tzdata-2026.5-py2.py3-none-any.whl"
    wheel.write_bytes(b"zone files")
    digest = hashlib.sha256(b"zone files").hexdigest()
    assert ep._verified_wheel(str(tmp_path), "tzdata-*.whl", digest) == wheel


def test_a_wheel_that_does_not_match_its_pin_is_refused(tmp_path):
    import py_ci_shared.embedded_postgres as ep

    (tmp_path / "tzdata-2026.5-py2.py3-none-any.whl").write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="does not match its pinned SHA-256"):
        ep._verified_wheel(str(tmp_path), "tzdata-*.whl", "0" * 64)


def test_fetch_refuses_a_platform_without_a_verified_digest_before_downloading(tmp_path, monkeypatch):
    import py_ci_shared.embedded_postgres as ep

    monkeypatch.setattr(ep, "wheel_platform", lambda *a, **k: "manylinux_2_17_aarch64")
    calls = _fake_pip(monkeypatch, ep)
    with pytest.raises(RuntimeError, match="verified digest"):
        ep.fetch(tmp_path / "pginstall" / "bin")
    # The fake sees every subprocess call in the process: on Windows the platform module runs `ver` through the same hook.
    # The claim is that no wheel was downloaded, so only pip calls count.
    assert [c for c in calls if "pip" in c] == []
