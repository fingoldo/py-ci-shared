"""What the effect parity gate avoids computing: modules nobody reaches, names nobody needs, the per-type node index."""

from __future__ import annotations

from pathlib import Path


def test_build_import_map_reads_a_source_module_only_when_a_test_reaches_it(tmp_path: Path, monkeypatch):
    """The own edges of a module (one level of transitivity) are needed only for the modules a test imports: the unreached ones are not read at all."""
    from py_ci_shared import effect_assertion_parity as eap

    pkg = tmp_path / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "a.py").write_text("from pkg import b\n", encoding="utf-8")
    (pkg / "b.py").write_text("X = 1\n", encoding="utf-8")
    (pkg / "c.py").write_text("from pkg import a\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("from pkg import a\n", encoding="utf-8")
    read: "list[str]" = []
    real = eap._import_records
    monkeypatch.setattr(eap, "_import_records", lambda path: read.append(path.name) or real(path))
    got = eap.build_import_map(tmp_path)
    assert got == {"src/pkg/__init__.py": ["tests/test_a.py"], "src/pkg/a.py": ["tests/test_a.py"], "src/pkg/b.py": ["tests/test_a.py"]}
    assert "c.py" not in read and "b.py" not in read


def test_inspection_helpers_and_local_module_names_are_only_computed_where_they_can_matter(tmp_path: Path, monkeypatch):
    """A module is searched for inspection helpers only when its text spells `assert_` or an inspection name, and its imports are resolved against the file system only when an effect call has a bare-name base."""
    from py_ci_shared import effect_assertion_parity as eap

    pkg = tmp_path / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "plain.py").write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
    (pkg / "writer.py").write_text("class W:\n    def save(self):\n        self.conn.commit()\n", encoding="utf-8")
    (pkg / "bare.py").write_text("def g(conn):\n    conn.commit()\n", encoding="utf-8")
    (pkg / "helper.py").write_text("def calls_of(mock):\n    return mock.commit.assert_called_once()\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_w.py").write_text("from pkg import writer, bare, plain\n", encoding="utf-8")
    looked_at: list[str] = []
    resolved: list[str] = []
    real_look, real_names = eap.Helpers.look, eap._local_module_names
    monkeypatch.setattr(eap.Helpers, "look", lambda self, tree, file, *a, **k: looked_at.append(file) or real_look(self, tree, file, *a, **k))
    monkeypatch.setattr(eap, "_local_module_names", lambda tree, path, root: resolved.append(path.name) or real_names(tree, path, root))
    found = eap.find_unasserted_effects(tmp_path, eap.build_import_map(tmp_path))
    assert sorted(found) == ["src/pkg/bare.py::commit", "src/pkg/writer.py::commit"]
    assert set(looked_at) == {"src/pkg/helper.py"}  # the only one that spells an inspection
    assert resolved == ["bare.py"]  # writer.py's call hangs off `self.conn`, not a bare name


def test_the_import_graph_reads_import_statements_without_the_per_type_node_index(tmp_path: Path, monkeypatch):
    """`_import_records` and `_local_module_names` need imports only: they no longer build the whole per-type index of every module (about half of `build_import_map`'s first call)."""
    from py_ci_shared import effect_assertion_parity as eap

    mod = tmp_path / "m.py"
    mod.write_text("import os\nfrom . import sibling\n\n\ndef f():\n    from pkg import thing as t\n    return os, sibling, t\n", encoding="utf-8")
    expected = eap._import_records(mod)

    def refuse(*args, **kwargs):
        raise AssertionError("per-type node index")

    monkeypatch.setattr(eap, "nodes_of", refuse)
    from py_ci_shared._core import parse_file

    assert sorted(eap._import_records(mod), key=repr) == sorted(expected, key=repr)
    assert eap._local_module_names(parse_file(mod), mod, None) >= {"sibling", "t"}
