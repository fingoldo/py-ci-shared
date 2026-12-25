"""Which distribution an import name belongs to, for the gates that compare imports with what is installed.

The two names of a package often differ (``import yaml`` needs ``pyyaml``), and several distributions can bring the same import (``opencv-python`` and
``opencv-python-headless``). The tables here answer first, after what the caller maps by hand; a name that stands in none of them is taken for the name of its
distribution. What the running interpreter has installed is asked only where a caller says so, because a verdict must not depend on the machine.
"""

from __future__ import annotations

import fnmatch
import functools
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any, Union

from ._core.shared_helpers import normalize_distribution_name as norm

#: import name -> distribution name, for the common packages whose two names differ. The conftest gate reads this table only: a name that is added here
#: changes the keys of its findings, so new pairs go into ``MORE_ALIASES``.
BUILTIN_ALIASES: dict[str, str] = {
    "google.genai": "google-genai",
    "cpuinfo": "py-cpuinfo",
    "_pytest": "pytest",
    "attr": "attrs",
    "bs4": "beautifulsoup4",
    "cv2": "opencv-python",
    "dateutil": "python-dateutil",
    "dotenv": "python-dotenv",
    "fitz": "pymupdf",
    "google.protobuf": "protobuf",
    "jose": "python-jose",
    "jwt": "pyjwt",
    "magic": "python-magic",
    "multipart": "python-multipart",
    "OpenSSL": "pyopenssl",
    "PIL": "pillow",
    "pkg_resources": "setuptools",
    "psycopg2": "psycopg2-binary",
    "py_ci_shared": "py-ci-shared",
    "pytest_asyncio": "pytest-asyncio",
    "pywt": "pywavelets",
    "serial": "pyserial",
    "skimage": "scikit-image",
    "sklearn": "scikit-learn",
    "slugify": "python-slugify",
    "telegram": "python-telegram-bot",
    "win32api": "pywin32",
    "win32con": "pywin32",
    "yaml": "pyyaml",
    "zmq": "pyzmq",
}

#: distributions that provide one import name under several names (any one of them satisfies it).
_ALTERNATIVES: dict[str, tuple[str, ...]] = {
    "psycopg2-binary": ("psycopg2-binary", "psycopg2"),
    "opencv-python": ("opencv-python", "opencv-python-headless", "opencv-contrib-python", "opencv-contrib-python-headless"),
    "pillow": ("pillow", "pillow-simd"),
}

#: The distributions that provide the imports named beside them, any one of them; ``*`` stands for any ending.
_MORE = """
absl-py: absl
apache-airflow apache-airflow-core: airflow
biopython: Bio
cudf cudf-cu*: cudf
cuml cuml-cu*: cuml
cupy cupy-cuda* cupy-rocm*: cupy cupyx cupy_backends
cython: pyximport
dbt-core: dbt
discord-py py-cord discord: discord
djangorestframework: rest_framework
dnspython: dns
factory-boy: factory
faiss-cpu faiss-gpu* faiss: faiss
fasttext fasttext-wheel: fasttext
ffmpeg-python: ffmpeg
gdal: osgeo
gitpython: git
google-api-python-client: googleapiclient
google-auth: google.auth google.oauth2
graphql-core: graphql
grpcio: grpc
grpcio-health-checking: grpc_health
grpcio-reflection: grpc_reflection
grpcio-status: grpc_status
grpcio-tools: grpc_tools
igraph python-igraph: igraph
imbalanced-learn: imblearn
iterative-stratification: iterstrat
kafka-python kafka-python-ng: kafka
levenshtein python-levenshtein: Levenshtein
llama-cpp-python: llama_cpp
markdown-it-py: markdown_it
matplotlib: mpl_toolkits pylab
mkl-service: mkl
mysql-connector-python: mysql
mysqlclient: MySQLdb
nats-py: nats
nvidia-ml-py pynvml nvidia-ml-py3: pynvml
nvidia-ml-py3: nvidia_smi
onnxruntime onnxruntime-*: onnxruntime
openai-whisper: whisper
opentelemetry-api: opentelemetry
paho-mqtt: paho
pdfminer-six: pdfminer
progressbar2 progressbar: progressbar
py-cpuinfo: cpuinfo
pybluez: bluetooth
pycairo: cairo
pycryptodome pycrypto: Crypto
pycryptodomex: Cryptodome
pyenchant: enchant
pygithub: github
pygobject: gi
pymongo: bson gridfs
pynacl: nacl
pyopengl: OpenGL
pysocks: socks
pytest-xdist: xdist
python-box: box
python-consul: consul
python-crontab: crontab
python-daemon: daemon
python-decouple: decouple
python-docx: docx
python-engineio: engineio
python-gitlab: gitlab
python-json-logger: pythonjsonlogger
python-ldap: ldap
python-louvain: community
python-nmap: nmap
python-pptx: pptx
python-rapidjson: rapidjson
python-rtmidi: rtmidi
python-snappy: snappy
python-socketio: socketio
python-whois: whois
pyusb: usb
pywin32 pypiwin32: pythoncom pywintypes win32clipboard win32com win32event win32file win32gui win32job win32pdh win32pipe win32print win32process
pywin32 pypiwin32: win32security win32service win32serviceutil win32ui winerror
rdkit rdkit-pypi: rdkit
ruamel-yaml: ruamel
scikit-bio: skbio
scikit-learn-intelex: sklearnex
scikit-multilearn: skmultilearn
scikit-optimize: skopt
scikit-survival: sksurv
speechrecognition: speech_recognition
strawberry-graphql: strawberry
ta-lib: talib
tensorflow tensorflow-cpu tensorflow-gpu tensorflow-intel tensorflow-macos tf-nightly*: tensorflow
toolz: tlz
umap-learn: umap
vcrpy: vcr
websocket-client: websocket
wxpython: wx
xgboost xgboost-cpu: xgboost
"""
#: import name -> the distributions that provide it, for the packages that ``BUILTIN_ALIASES`` does not list.
MORE_ALIASES: dict[str, tuple[str, ...]] = {
    name: tuple(dists.split()) for dists, _, names in (line.partition(":") for line in _MORE.strip().splitlines()) for name in names.split()
}

#: Top-level names that many distributions share, each called like the part of the package that it brings: ``google.cloud.storage`` is ``google-cloud-storage``.
_SHARED = frozenset({"azure", "backports", "google", "jaraco", "opentelemetry", "ruamel", "sphinxcontrib", "zope"})

Table = Mapping[str, Union[str, Iterable[str]]]


def asked_for(module: str, names: Sequence[str]) -> list[str]:
    """The dotted names that decide which distribution an import needs: ``from google.cloud import storage, bigquery`` asks for two of them."""
    parts = [name for name in names if name != "*"] if module.partition(".")[0] in _SHARED else []
    return [f"{module}.{part}" for part in parts] or [module]


def table_hit(module: str, tables: Iterable[Table], known: Collection[str] = ()) -> list[str]:
    """The distributions that the first table with an entry for *module* (or for a package around it) names, those with a ``*`` looked up among *known*."""
    dotted = module.split(".")
    keys = [".".join(dotted[:depth]) for depth in range(len(dotted), 0, -1)]
    for table in tables:
        hit = next((table[key] for key in keys if key in table), None)
        if hit is not None:
            return _spelled([hit] if isinstance(hit, str) else list(hit), known)
    return []


def _spelled(names: Sequence[str], known: Collection[str]) -> list[str]:
    found: list[str] = []
    for name in names:
        found += sorted(fnmatch.filter(known, norm(name))) if "*" in name else (norm(one) for one in _ALTERNATIVES.get(norm(name), (name,)))
    return list(dict.fromkeys(found)) or [norm(name).strip("-*") for name in names[:1]]


def distributions(module: str, name_map: Table, known: Collection[str]) -> list[str]:
    """The distributions any one of which provides the import *module*: as *name_map* says, else one of *known* that is called like a part of a shared
    package, else as the built-in tables say, else the one that is called like the import."""
    dotted = module.split(".")
    parts = ["-".join(dotted[:depth]) for depth in range(len(dotted), 1, -1)] if dotted[0] in _SHARED else []
    shared = next((norm(part) for part in parts if norm(part) in known), None)
    return table_hit(module, [name_map], known) or ([shared] if shared else table_hit(module, [BUILTIN_ALIASES, MORE_ALIASES], known)) or [norm(dotted[0])]


def imports_of(dist: str, tables: Iterable[Table]) -> set[str]:
    """The top-level import names that *tables* give to the distribution *dist*, and the one that it is called like."""
    found = {re.sub(r"[-.]+", "_", dist)}
    for table in tables:
        for name, value in table.items():
            if "." not in name and any(fnmatch.fnmatchcase(dist, norm(one)) for one in ([value] if isinstance(value, str) else value)):
                found.add(name)
    return found


@functools.lru_cache(maxsize=8)
def installed_top_levels(dists: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    """Import name -> the distributions among *dists* that provide it, from the metadata of the running interpreter.

    Only *dists* are read (``importlib.metadata.packages_distributions`` walks every installed one and takes half a minute on a large environment)."""
    from importlib import metadata

    out: dict[str, set[str]] = {}
    for name in dists:
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        for top in _top_levels(dist):
            out.setdefault(top, set()).add(name)
    return {k: tuple(sorted(v)) for k, v in out.items()}


def _top_levels(dist: Any) -> set[str]:
    listed = (str(file) for file in (dist.files or []))
    names = (dist.read_text("top_level.txt") or "").split() or [
        re.split(r"[\\/]", file)[0].removesuffix(".py") for file in listed if re.search(r"[\\/]", file) or file.endswith(".py")
    ]
    return {name for name in names if name.isidentifier()}  # no ``name-1.0.dist-info``, no ``..`` of a script
