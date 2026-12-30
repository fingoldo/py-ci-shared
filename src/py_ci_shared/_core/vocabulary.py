"""The words that more than one rule looks for. A rule that needs more than the shared set adds its own words to it where it is defined, so what two rules
agree on is written once and where they differ is visible."""

from __future__ import annotations

__all__ = ["BENCHMARK_AND_LEGACY_DIRS", "BROAD_EXCEPTIONS", "COLLECTION_ADDERS", "CONTAINER_CONSTRUCTORS", "CONTAINER_TYPE_NAMES", "CUPY_NAMES", "EXIT_BUILTINS", "FILE_LISTERS", "HASH_COMMENT_SUFFIXES", "IMPORT_ERRORS", "MAPPING_CONSTRUCTORS", "MAPPING_MUTATORS", "NUMBA_JIT_NAMES", "OPEN_SPELLINGS", "OUTPUT_STREAMS", "SEED_KEYWORDS", "SERIOUS_LOG_METHODS", "TEST_DIR_NAMES", "VCS_AND_ENVIRONMENT_DIRS"]

BENCHMARK_AND_LEGACY_DIRS: frozenset[str] = frozenset({"_benchmarks", "benchmarks", "legacy", "profiling"})
BROAD_EXCEPTIONS: frozenset[str] = frozenset({"BaseException", "Exception"})
COLLECTION_ADDERS: frozenset[str] = frozenset({"add", "append", "appendleft", "extend"})
CONTAINER_CONSTRUCTORS: frozenset[str] = frozenset({"Counter", "OrderedDict", "defaultdict", "deque", "dict", "list", "set"})
CONTAINER_TYPE_NAMES: frozenset[str] = frozenset({"Dict", "FrozenSet", "List", "Mapping", "Sequence", "Set", "Tuple", "dict", "frozenset", "list", "set", "tuple"})
CUPY_NAMES: frozenset[str] = frozenset({"cp", "cupy"})
EXIT_BUILTINS: frozenset[str] = frozenset({"exit", "quit"})
FILE_LISTERS: frozenset[str] = frozenset(
    {"git_listing", "glob", "iter_files", "iter_files_pruned", "iter_test_modules", "rglob", "scandir", "tracked_markdown_files"}
)
HASH_COMMENT_SUFFIXES: frozenset[str] = frozenset({".sh", ".yaml", ".yml"})
IMPORT_ERRORS: frozenset[str] = frozenset({"ImportError", "ModuleNotFoundError"})
MAPPING_CONSTRUCTORS: frozenset[str] = frozenset({"OrderedDict", "WeakKeyDictionary", "WeakValueDictionary", "defaultdict", "dict"})
MAPPING_MUTATORS: frozenset[str] = frozenset({"pop", "popitem", "update"})
NUMBA_JIT_NAMES: frozenset[str] = frozenset({"jit", "njit"})
OPEN_SPELLINGS: frozenset[str] = frozenset({"builtins.open", "codecs.open", "io.open", "open"})
OUTPUT_STREAMS: tuple[str, ...] = ("stdout", "stderr")
SEED_KEYWORDS: frozenset[str] = frozenset({"random_seed", "random_state", "rng_seed", "seed"})
SERIOUS_LOG_METHODS: frozenset[str] = frozenset({"critical", "error", "exception", "warning"})
TEST_DIR_NAMES: frozenset[str] = frozenset({"test", "tests"})
VCS_AND_ENVIRONMENT_DIRS: frozenset[str] = frozenset({".git", ".venv", "__pycache__", "node_modules", "venv"})
