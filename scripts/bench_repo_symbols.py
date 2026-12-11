"""Benchmark ``meta_test_utils._repo_symbols`` and the candidate ways of making it cheaper, on a synthetic repository.

    python scripts/bench_repo_symbols.py --files 3000 --rounds 5

What it does:

1. Generates ``--files`` Python modules in a temporary directory (nested classes, decorated and async functions, constants, data-row keys, docstrings,
   comprehensions: the shapes ``_repo_symbols`` reads). Nothing depends on a real repository.
2. Checks the machine is quiet (busy processes, free RAM) and refuses to give a verdict when it is not.
3. Runs every variant in a FRESH interpreter (the production cost is the first call of a pytest worker), in interleaved rounds
   (A B C A B C ...), so drift of the machine hits every variant alike.
4. Reports per variant the median and the spread ``(max - min) / median``; a spread above 33% makes that variant's number VOID
   (no number is printed, only the verdict), as does a busy machine.
5. Checks that every variant that claims to be exact returns the set the reference returns.

Variants (``--variants`` picks a subset; ``--list`` prints them):

* ``old``            the code before the change: ``parse_source`` plus three ``nodes_of`` index passes
* ``parse_only``     ``parse_source`` for every file and nothing else (the floor for any variant that parses)
* ``walk``           ``parse_source`` plus one direct walk instead of three ``nodes_of`` lookups
* ``fastwalk``      ``parse_source`` plus one direct walk over ``_core.node_index._walk`` (the repo's own faster ``ast.walk``)
* ``astparse_fast``  read + ``ast.parse`` without the parse cache, ``_walk``
* ``astparse``       read + decode + ``ast.parse`` without the parse cache, one direct walk
* ``tokenize``       ``tokenize`` for def/class names only (NOT exact: reported with its set difference)
* ``regex``          a regex for def/class names only (NOT exact)
* ``new_cold``       the shipped implementation with an empty on-disk cache
* ``new_warm``       the shipped implementation with the on-disk cache a previous run wrote
* ``new_warm_edit``  as ``new_warm`` after 1% of the files were rewritten (the cache must notice them)
"""
# ruff: noqa: T201, PERF203, B007  (a command-line tool that prints its report; a failing file is skipped per iteration on purpose)

from __future__ import annotations

import argparse
import ast
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import tokenize
from pathlib import Path

SPREAD_LIMIT = 0.33
MAX_BUSY_PROCESSES = 4  # other processes using more than BUSY_CPU_PERCENT of a core during the probe
MAX_TOTAL_CPU_PERCENT = 35.0  # whole-machine CPU use over the probe window
BUSY_CPU_PERCENT = 15.0
MIN_FREE_RAM_GB = 6.0

VARIANTS = ("old", "parse_only", "walk", "fastwalk", "astparse", "astparse_fast", "tokenize", "regex", "new_cold", "new_warm", "new_warm_edit")
EXACT = frozenset({"old", "walk", "fastwalk", "astparse", "astparse_fast", "new_cold", "new_warm", "new_warm_edit"})

# --------------------------------------------------------------------------------------- corpus


def generate(root: Path, files: int, seed: int = 7) -> None:
    """Write *files* modules under *root* (packages of 25) with the shapes the scan reads."""
    rng = random.Random(seed)
    for i in range(files):
        pkg = root / f"pkg_{i // 25:03d}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / f"mod_{i:05d}.py").write_text(_module(i, rng), encoding="utf-8")
    (root / "latin1.py").write_bytes("# -*- coding: latin-1 -*-\nNAME = 'caf\xe9'\n".encode("latin-1"))


def _module(i: int, rng: random.Random) -> str:
    out = [f'"""Module {i}: synthetic."""', "from __future__ import annotations", "import os", "import functools", ""]
    for c in range(rng.randint(3, 7)):
        out += [f"CONST_{i}_{c} = {{'key_{i}_{c}': {c}, 'other_{c}': [1, 2, 3], 'label': 'value_{i}_{c}'}}", ""]
        out += [f"class Thing{i}_{c}(object):", f'    """Docstring of thing {c} with words."""', f"    attr_{c} = {c}", ""]
        for m in range(rng.randint(3, 8)):
            if m % 4 == 0:
                out += ["    @staticmethod"]
            elif m % 4 == 1:
                out += ["    @functools.lru_cache(maxsize=None)"]
            kind = "async def" if m % 5 == 0 else "def"
            out += [f"    {kind} method_{i}_{c}_{m}(self, a, b=None, *args, **kw):"]
            out += [f'        """Method {m}."""', "        total = 0", "        for idx, item in enumerate(args):", "            total += idx * (item or 0)"]
            out += ["        rows = [{'field_%d' % k: k, 'name': str(k)} for k in range(10) if k % 2]"]
            out += ["        if (n := len(rows)) > 3:", "            total += n", f"        return {{'result': total, 'tag': 'tag_{m}', 'src': os.sep}}", ""]
        out += [f"    class Inner{c}:", f"        inner_attr = 'inner_value_{c}'", "        def helper(self):", "            return lambda x, y=1: x + y", ""]
    for f in range(rng.randint(2, 6)):
        out += [
            f"def function_{i}_{f}(x, y):",
            "    with open(os.devnull) as handle:",
            "        data = handle.read()",
            f"    return x + y + len(data) + {f}",
            "",
        ]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------------- machine check


def machine_check() -> "tuple[bool, dict]":
    """(quiet, details): count other processes busy over a 1.5 s probe and the free RAM."""
    import psutil

    me = os.getpid()
    psutil.cpu_percent(None)
    procs = [p for p in psutil.process_iter() if p.pid != me]
    for p in procs:
        try:
            p.cpu_percent(None)
        except psutil.Error:
            pass
    time.sleep(1.5)  # a measurement window for cpu_percent, not a wait on a condition
    busy = []
    for p in procs:
        try:
            if p.pid != 0 and p.name() != "System Idle Process" and p.cpu_percent(None) > BUSY_CPU_PERCENT:
                busy.append(p.name())
        except psutil.Error:
            pass
    free_gb = psutil.virtual_memory().available / 2**30
    total = psutil.cpu_percent(None)
    details = {"processes": len(procs), "busy": busy, "free_ram_gb": round(free_gb, 1), "cpu_total_percent": total}
    return (len(busy) <= MAX_BUSY_PROCESSES and free_gb >= MIN_FREE_RAM_GB and total <= MAX_TOTAL_CPU_PERCENT), details


# --------------------------------------------------------------------------------------- variants


def _py_files(root: Path) -> "list[Path]":
    skip = {".git", "__pycache__", ".mypy_cache", ".pytest_cache", "node_modules", ".venv", ".claude"}
    out = []
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip]
        out += [Path(base, n) for n in names if n.endswith(".py")]
    return sorted(out)


def _direct_walk(tree: ast.AST, names: "set[str]", walker=ast.walk) -> None:
    defs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    for node in walker(tree):
        if isinstance(node, defs):
            names.add(node.name)
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Store):
                names.add(node.id)
        elif isinstance(node, ast.Constant):
            if isinstance(node.value, str) and node.value.isidentifier():
                names.add(node.value)


def run_variant(variant: str, root: Path, cache_dir: Path) -> "frozenset[str]":
    from py_ci_shared import meta_test_utils as mtu
    from py_ci_shared._core.node_index import nodes_of
    from py_ci_shared._core.source import parse_source

    files = _py_files(root)
    names: "set[str]" = set()
    if variant == "old":
        for py in files:
            try:
                tree = parse_source(py)[1]
            except (SyntaxError, ValueError, OSError):
                continue
            names.update(
                n.name
                for n in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            )
            names.update(n.id for n in nodes_of(tree, ast.Name) if isinstance(n.ctx, ast.Store))
            names.update(n.value for n in nodes_of(tree, ast.Constant) if isinstance(n.value, str) and n.value.isidentifier())
    elif variant == "parse_only":
        for py in files:
            try:
                parse_source(py)
            except (SyntaxError, ValueError, OSError):
                continue
    elif variant == "walk":
        for py in files:
            try:
                tree = parse_source(py)[1]
            except (SyntaxError, ValueError, OSError):
                continue
            _direct_walk(tree, names)
    elif variant == "fastwalk":
        from py_ci_shared._core.node_index import _walk

        for py in files:
            try:
                tree = parse_source(py)[1]
            except (SyntaxError, ValueError, OSError):
                continue
            _direct_walk(tree, names, _walk)
    elif variant == "astparse_fast":
        from py_ci_shared._core.node_index import _walk

        for py in files:
            try:
                tree = ast.parse(py.read_bytes())
            except (SyntaxError, ValueError, OSError):
                continue
            _direct_walk(tree, names, _walk)
    elif variant == "astparse":
        for py in files:
            try:
                tree = ast.parse(py.read_bytes())
            except (SyntaxError, ValueError, OSError):
                continue
            _direct_walk(tree, names)
    elif variant == "tokenize":
        for py in files:
            try:
                with tokenize.open(py) as handle:
                    prev = None
                    for tok in tokenize.generate_tokens(handle.readline):
                        if prev == "def" or prev == "class":
                            names.add(tok.string)
                        prev = tok.string
            except (SyntaxError, ValueError, OSError, tokenize.TokenError):
                continue
    elif variant == "regex":
        pattern = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+(\w+)", re.M)
        for py in files:
            try:
                names.update(pattern.findall(py.read_text(encoding="utf-8")))
            except (ValueError, OSError):
                continue
    elif variant.startswith("new"):
        os.environ["PY_CI_SHARED_SYMBOL_CACHE_DIR"] = str(cache_dir)
        mtu.clear_repo_scan_caches()
        return mtu._repo_symbols(root)
    else:
        raise SystemExit(f"unknown variant {variant}")
    return frozenset(names)


def child(variant: str, root: Path, cache_dir: Path) -> None:
    import py_ci_shared.meta_test_utils  # imports are not part of the measured cost
    import py_ci_shared._core.node_index  # noqa: F401

    t0 = time.perf_counter()
    got = run_variant(variant, root, cache_dir)
    elapsed = time.perf_counter() - t0
    print(json.dumps({"variant": variant, "seconds": elapsed, "n": len(got), "digest": hash_names(got)}))


def hash_names(names: "frozenset[str]") -> str:
    import hashlib

    return hashlib.blake2b("\n".join(sorted(names)).encode("utf-8", "surrogatepass"), digest_size=8).hexdigest()


# ------------------------------------------------------------------------------------------ driver


def spawn(variant: str, root: Path, cache_dir: Path, env: "dict[str, str]") -> dict:
    cmd = [sys.executable, __file__, "--child", variant, "--root", str(root), "--cache", str(cache_dir)]
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env, timeout=1800)
    if done.returncode != 0:
        raise SystemExit(f"{variant} failed:\n{done.stderr}")
    return json.loads(done.stdout.strip().splitlines()[-1])


def edit_one_percent(root: Path) -> None:
    files = [f for f in _py_files(root) if f.name.startswith("mod_")]
    for py in files[:: max(1, len(files) // max(1, len(files) // 100))][: max(1, len(files) // 100)]:
        py.write_text(py.read_text(encoding="utf-8") + "\ndef edited_after_cache():\n    return 1\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--files", type=int, default=3000)
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--variants", default=",".join(VARIANTS))
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--child")
    ap.add_argument("--root")
    ap.add_argument("--cache")
    ap.add_argument("--keep", action="store_true", help="keep the generated corpus")
    args = ap.parse_args()
    if args.list:
        print("\n".join(VARIANTS))
        return 0
    if args.child:
        child(args.child, Path(args.root), Path(args.cache))
        return 0

    src = str(Path(__file__).resolve().parent.parent / "src")
    env = dict(os.environ, PYTHONPATH=src + os.pathsep + os.environ.get("PYTHONPATH", ""), PYTHONHASHSEED="0")
    chosen = [v for v in args.variants.split(",") if v]
    work = Path(tempfile.mkdtemp(prefix="repo_symbols_bench_"))
    try:
        root = work / "repo"
        root.mkdir()
        t0 = time.perf_counter()
        generate(root, args.files)
        size_mb = sum(p.stat().st_size for p in root.rglob("*.py")) / 2**20
        print(f"corpus: {args.files + 2} files, {size_mb:.1f} MiB, generated in {time.perf_counter() - t0:.1f}s at {root}")
        # Let the freshly written files settle: the cache trusts an entry only for a file older than 3 s.
        time.sleep(4)

        quiet, details = machine_check()
        print("machine:", json.dumps(details), "-> quiet" if quiet else "-> NOT QUIET")
        times: "dict[str, list[float]]" = {v: [] for v in chosen}
        digests: "dict[str, set[str]]" = {v: set() for v in chosen}
        sizes: "dict[str, int]" = {}
        cache_dir = work / "cache"
        for rnd in range(args.rounds):
            for variant in chosen:  # interleaved: A B C, A B C, ...
                if variant == "new_cold":
                    shutil.rmtree(cache_dir, ignore_errors=True)
                if variant == "new_warm_edit":
                    # a warm cache, then 1% of the files rewritten, then the scan; the edit is undone by regenerating a copy
                    edited = work / "repo_edited"
                    shutil.rmtree(edited, ignore_errors=True)
                    shutil.copytree(root, edited)
                    spawn("new_warm", edited, cache_dir, env)
                    time.sleep(4)
                    edit_one_percent(edited)
                    r = spawn(variant, edited, cache_dir, env)
                else:
                    r = spawn(variant, root, cache_dir, env)
                times[variant].append(r["seconds"])
                digests[variant].add(r["digest"])
                sizes[variant] = r["n"]
        quiet_after, details_after = machine_check()
        print("machine after:", json.dumps(details_after), "-> quiet" if quiet_after else "-> NOT QUIET")

        print(f"\n{'variant':<15}{'median s':>10}{'min':>8}{'max':>8}{'spread':>8}  verdict")
        for v in chosen:
            ts = times[v]
            med = statistics.median(ts)
            spread = (max(ts) - min(ts)) / med if med else float("inf")
            void = (not quiet) or (not quiet_after) or spread > SPREAD_LIMIT
            verdict = "VOID (spread above 33% or machine not quiet)" if void else "ok"
            shown = "-" if void else f"{med:.2f}"
            print(f"{v:<15}{shown:>10}{min(ts):>8.2f}{max(ts):>8.2f}{spread:>7.0%}  {verdict}")
        ref = digests.get("old")
        print()
        for v in chosen:
            if len(digests[v]) != 1:
                print(f"{v}: result differs between rounds {digests[v]}")
            elif ref and v != "old" and v != "new_warm_edit":
                same = digests[v] == ref
                print(
                    f"{v}: {sizes[v]} names, {'IDENTICAL to old' if same else 'DIFFERENT from old (' + str(sizes[v] - sizes['old']) + ' names)'}{'' if same or v not in EXACT else '  <-- BUG'}"
                )
        print("\nraw seconds:", json.dumps({v: [round(t, 2) for t in ts] for v, ts in times.items()}))
    finally:
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
