"""Tests for py_ci_shared.container_builds_are_pinned."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.container_builds_are_pinned import assert_container_builds_are_pinned, find_unpinned_container_builds


def _corpus(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())
    return tmp_path


DIGEST = "@sha256:" + "0" * 64


def _found(tmp_path: Path, text: str, name: str = "Dockerfile") -> list[str]:
    return [f"{f.line}: {f.message}" for f in find_unpinned_container_builds(_corpus(tmp_path, {name: text}), use_git=False)]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("FROM a/b:1\n", "1: the image a/b:1 without a digest (@sha256:...)"),
        ("ARG V=1\nFROM a/b:${V}\n", "2: the image a/b:1 without a digest (@sha256:...)"),
        ("COPY --from=a/b:1 /x /x\n", "1: the image a/b:1 without a digest (@sha256:...)"),
        ("RUN apk add x \\\n  # a note\n  && wget https://x.test/a\n", "1: a download without a checksum in the same instruction"),
        ("ADD https://x.test/a /a\n", "1: ADD of an address without --checksum="),
        ("RUN git clone --depth 1 https://x.test/a.git\n", "1: a git repository without the 40 digits of a commit"),
        ("RUN flutter pub get\n", "1: pub get without --enforce-lockfile"),
        ("RUN npm i\n", "1: npm install, which moves the lock file: npm ci"),
        ("RUN yarn install && yarn build\n", "1: yarn install without --immutable"),
        ("RUN pip install --no-cache-dir requests\n", "1: pip install without hashes, a constraints file or exact versions"),
    ],
)
def test_every_kind_of_moving_input_is_found(tmp_path, text, said):
    assert _found(tmp_path, text) == [said]
    with pytest.raises(BaseException, match="unpinned-container-build"):
        assert_container_builds_are_pinned(tmp_path, use_git=False)


@pytest.mark.parametrize(
    "text",
    [
        f"FROM a/b:1{DIGEST} AS build\nFROM build AS last\nFROM scratch\nCOPY --from=build /x /x\nCOPY --from=0 /x /x\n",
        f"ARG IMAGE=a/b:1{DIGEST}\nFROM $IMAGE\n",
        "RUN curl -fsSLo a https://x.test/a \\\n  && echo '00  a' | sha256sum -c -\n",
        "RUN wget https://x.test/a && sha256sum --check sums\n",
        "HEALTHCHECK CMD wget -q -O /dev/null http://127.0.0.1/healthz\n",
        "ADD --checksum=sha256:00 https://x.test/a /a\n",
        "RUN git clone https://x.test/a.git && git -C a checkout " + "ab" * 20 + "\n",
        "RUN flutter pub get --enforce-lockfile && npm ci && yarn install --immutable && pnpm install --frozen-lockfile\n",
        "RUN pip install --require-hashes -r requirements.txt\nRUN pip install a==1.2 .\nRUN pip install -c pins.txt b\n",
        "RUN apk add --no-cache curl\n# FROM a/b:1\n",
    ],
)
def test_what_is_named_by_its_content_is_right(tmp_path, text):
    assert _found(tmp_path, text) == []
    assert_container_builds_are_pinned(tmp_path, use_git=False)


def test_a_script_that_waits_for_a_version_two_builds_can_share(tmp_path):
    waits = "#!/bin/sh\n# the commit\nwanted=$(sed -n 's/^version: //p' pubspec.yaml)\n"
    assert _found(tmp_path, waits, "deploy/wait-for-build.sh") == ["3: waits for a version that two builds in a row can share: compare the commit"]
    assert _found(tmp_path, waits + "commit=$(git rev-parse HEAD)\n", "deploy/wait-for-build.sh") == []


def test_the_version_file_of_a_commit_is_still_a_version(tmp_path):
    waits = '#!/bin/sh\nCOMMIT="${2:-HEAD}"\nLINE=$(git show "${COMMIT}:pubspec.yaml" | grep version)\n'
    assert len(_found(tmp_path, waits, "deploy/wait-for-build.sh")) == 1


def test_a_folder_without_a_dockerfile_proves_nothing(tmp_path):
    with pytest.raises(BaseException, match="container_builds_are_pinned"):
        assert_container_builds_are_pinned(_corpus(tmp_path, {"a.txt": "x"}), use_git=False)
