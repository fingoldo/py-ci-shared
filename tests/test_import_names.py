"""_import_names: which distribution an import name belongs to."""

from __future__ import annotations

import pytest

from py_ci_shared._core.shared_helpers import normalize_distribution_name
from py_ci_shared._import_names import _ALTERNATIVES, _SHARED, BUILTIN_ALIASES, MORE_ALIASES, asked_for, distributions, imports_of, installed_top_levels, table_hit


@pytest.mark.parametrize(
    ("module", "known", "dists"),
    [
        ("numpy", (), ["numpy"]),
        ("numpy.linalg", (), ["numpy"]),
        ("some_pkg", (), ["some-pkg"]),
        ("yaml", (), ["pyyaml"]),
        ("cv2", (), ["opencv-python", "opencv-python-headless", "opencv-contrib-python", "opencv-contrib-python-headless"]),
        ("git", (), ["gitpython"]),
        ("cupy", ("cupy-cuda12x",), ["cupy", "cupy-cuda12x"]),
        ("cupy", (), ["cupy"]),
        ("google.cloud.storage", ("google-cloud-storage", "google-cloud-bigquery"), ["google-cloud-storage"]),
        ("google.cloud.storage.blob", ("google-cloud-storage",), ["google-cloud-storage"]),
        ("google.protobuf.message", ("google-cloud-storage",), ["protobuf"]),
        ("google.cloud.storage", (), ["google"]),
        ("ruamel.yaml", ("ruamel-yaml",), ["ruamel-yaml"]),
    ],
)
def test_the_distributions_that_bring_an_import(module: str, known: "tuple[str, ...]", dists: "list[str]") -> None:
    assert distributions(module, {}, known) == dists


#: Import name = the distribution that a project lists for it, gathered from the usual ones.
_LISTED_AS = dict(
    pair.split("=")
    for pair in """
    faiss=faiss-cpu skimage=scikit-image cv2=opencv-python-headless yaml=PyYAML ruamel.yaml=ruamel.yaml google.cloud.storage=google-cloud-storage
    google.protobuf=protobuf lxml=lxml MySQLdb=mysqlclient ldap=python-ldap snappy=python-snappy Levenshtein=python-Levenshtein socks=PySocks
    kafka=kafka-python confluent_kafka=confluent-kafka redis=redis discord=discord.py markdown=Markdown jinja2=Jinja2
    sentence_transformers=sentence-transformers pytorch_lightning=pytorch-lightning tabpfn=tabpfn dash_bootstrap_components=dash-bootstrap-components
    cupy=cupy-cuda12x onnxruntime=onnxruntime-gpu tensorflow=tensorflow-cpu psycopg=psycopg[binary] osgeo=GDAL wandb=wandb talib=TA-Lib
    hdbscan=hdbscan tlz=toolz ortools=ortools fasttext=fasttext-wheel Cryptodome=pycryptodomex pythoncom=pywin32 win32com.client=pywin32 dns=dnspython
    nvidia_smi=nvidia-ml-py3 pynvml=nvidia-ml-py xdist=pytest-xdist sqlalchemy=SQLAlchemy attrs=attrs jwt=PyJWT grpc=grpcio graphviz=graphviz
    pygit2=pygit2 github=PyGithub gitlab=python-gitlab jira=jira mdit_py_plugins=mdit-py-plugins editdistance=editdistance community=python-louvain
    igraph=python-igraph vtk=vtk sounddevice=sounddevice speech_recognition=SpeechRecognition unidecode=Unidecode websocket=websocket-client
    engineio=python-engineio socketio=python-socketio ujson=ujson cpuinfo=py-cpuinfo memory_profiler=memory-profiler dbt=dbt-core
    airflow=apache-airflow pyspark=pyspark tree_sitter_python=tree-sitter-python win32file=pywin32 pkg_resources=setuptools OpenGL=PyOpenGL
    nmap=python-nmap consul=python-consul rtmidi=python-rtmidi whois=python-whois pyximport=Cython Cython=Cython
    """.split()
)


def test_an_import_is_served_by_the_distribution_that_projects_list_for_it() -> None:
    names = {module: normalize_distribution_name(dist.partition("[")[0]) for module, dist in _LISTED_AS.items()}
    assert not [(module, dist) for module, dist in names.items() if dist not in distributions(module, {}, (dist,))]


def test_what_the_caller_maps_wins_and_a_longer_name_wins_over_a_shorter_one() -> None:
    assert distributions("yaml", {"yaml": "ruamel.yaml"}, ()) == ["ruamel-yaml"]
    assert distributions("pkg.sub.deep", {"pkg": "One", "pkg.sub": ["Two", "three_x"]}, ()) == ["two", "three-x"]


def test_a_shared_package_is_asked_for_by_the_names_that_are_taken_from_it() -> None:
    assert asked_for("google.cloud", ("storage", "bigquery")) == ["google.cloud.storage", "google.cloud.bigquery"]
    assert asked_for("google.cloud", ("*",)) == ["google.cloud"] and asked_for("google.cloud", ()) == ["google.cloud"]
    assert asked_for("numpy", ("array",)) == ["numpy"]


def test_a_star_in_the_table_is_looked_up_among_the_known_distributions() -> None:
    assert table_hit("cudf", [MORE_ALIASES], ("cudf-cu12", "cudfoo", "numpy")) == ["cudf", "cudf-cu12"]
    assert table_hit("never_there", [MORE_ALIASES], ("numpy",)) == []


def test_the_imports_of_a_distribution() -> None:
    tables = [BUILTIN_ALIASES, MORE_ALIASES]
    assert imports_of("pymongo", tables) == {"pymongo", "bson", "gridfs"}
    assert imports_of("cupy-cuda12x", tables) == {"cupy_cuda12x", "cupy", "cupyx", "cupy_backends"}
    assert imports_of("google-auth", tables) == {"google_auth"}  # a part of a shared package is no name of its own


def test_the_tables_name_distributions_by_their_normal_names_and_do_not_repeat_each_other() -> None:
    for dists in [*MORE_ALIASES.values(), *_ALTERNATIVES.values(), *((dist,) for dist in BUILTIN_ALIASES.values())]:
        assert all(normalize_distribution_name(dist.replace("*", "")) in (dist.replace("*", ""), dist.replace("*", "").rstrip("-")) for dist in dists), dists
    assert not set(MORE_ALIASES) & set(BUILTIN_ALIASES)
    assert set(_ALTERNATIVES) <= set(BUILTIN_ALIASES.values())
    # an import that is called like its distribution needs no row, unless other distributions bring it too
    # a part of a shared package does need its row: without one the import is looked for under the package's first name
    assert not [name for name, dists in MORE_ALIASES.items() if dists == (normalize_distribution_name(name),) and name.partition(".")[0] not in _SHARED]


def test_the_names_of_an_installed_distribution_are_importable_names() -> None:
    names = installed_top_levels(("pytest", "never-there"))
    assert names["pytest"] == names["_pytest"] == ("pytest",)
    assert all(name.isidentifier() for name in names)
