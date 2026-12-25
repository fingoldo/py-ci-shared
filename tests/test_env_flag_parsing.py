"""``env_flag_parsing`` finds the hand-parsed boolean switches and leaves value reads alone."""

from __future__ import annotations

import pytest

from py_ci_shared.env_flag_parsing import (
    assert_env_flags_use_one_parser,
    assert_env_numbers_answer_a_typo,
    find_env_numbers_without_answer,
    find_hand_parsed_env_flags,
)


def _write(tmp_path, name, source):
    """Write ``source`` to ``tmp_path/name`` and return the path."""
    p = tmp_path / name
    p.write_text(source, encoding="utf-8")
    return p


def test_each_hand_parse_shape_is_reported(tmp_path):
    """The three spellings that disagree about "on": a truth test, a comparison and a literal membership."""
    p = _write(
        tmp_path,
        "m.py",
        "import os\n"
        "if not os.environ.get('P_A'):\n"
        "    pass\n"
        "b = os.environ.get('P_B', '').strip().lower() in ('1', 'true')\n"
        "if os.getenv('P_C') == '1':\n"
        "    pass\n"
        "if os.environ['P_D']:\n"
        "    pass\n",
    )
    found = [(r.var, r.shape) for r in find_hand_parsed_env_flags([p], tmp_path, ("P_",))]
    assert found == [
        ("P_A", "not <read>"),
        ("P_B", "membership in a literal collection"),
        ("P_C", "compared with '1'"),
        ("P_D", "truthiness in a condition"),
    ]


def test_value_reads_are_not_reported(tmp_path):
    """A number, a path or a backend name read from the environment is not a boolean flag."""
    p = _write(
        tmp_path,
        "m.py",
        "import os\n" "n = int(os.environ.get('P_ROWS', '5'))\n" "backend = os.environ.get('P_BACKEND', 'threading')\n" "path = os.getenv('P_DIR')\n",
    )
    assert find_hand_parsed_env_flags([p], tmp_path, ("P_",)) == []


def test_only_the_named_prefixes_count(tmp_path):
    """Another project's variables, and unprefixed ones, are somebody else's contract."""
    p = _write(tmp_path, "m.py", "import os\nif not os.environ.get('OTHER_FLAG'):\n    pass\nif not os.environ.get('HOME'):\n    pass\n")
    assert find_hand_parsed_env_flags([p], tmp_path, ("P_",)) == []


def test_a_read_through_the_shared_parser_is_not_reported(tmp_path):
    """The fix itself: the call the check asks for does not trip it."""
    p = _write(tmp_path, "m.py", "from proj.env import env_flag\nif env_flag('P_A'):\n    pass\n")
    assert find_hand_parsed_env_flags([p], tmp_path, ("P_",)) == []


def test_the_assert_names_the_variable_and_honours_the_allowlist(tmp_path):
    """The failure names the variable and the shape; an allowed one passes, and a reason is required."""
    p = _write(tmp_path, "m.py", "import os\nif not os.environ.get('P_A'):\n    pass\n")
    with pytest.raises(AssertionError, match="P_A"):
        assert_env_flags_use_one_parser([p], tmp_path, ("P_",))
    assert_env_flags_use_one_parser([p], tmp_path, ("P_",), allowed={"P_A": "a numeric override; the test is for presence"})
    with pytest.raises(AssertionError, match="need a reason"):
        assert_env_flags_use_one_parser([p], tmp_path, ("P_",), allowed={"P_A": " "})


def test_a_stale_allowlist_entry_and_an_empty_scan_are_rejected(tmp_path):
    """An allowed variable nobody parses by hand any more, and a scan that lost its files, both fail."""
    p = _write(tmp_path, "m.py", "from proj.env import env_flag\nx = env_flag('P_A')\n")
    with pytest.raises(AssertionError, match="no longer read by hand"):
        assert_env_flags_use_one_parser([p], tmp_path, ("P_",), allowed={"P_A": "was hand-parsed once"})
    with pytest.raises(AssertionError, match="lost its subject"):
        assert_env_flags_use_one_parser([], tmp_path, ("P_",), min_files=1)


def _reads(tmp_path, body, prefixes=("MY_",)):
    f = tmp_path / "m.py"
    f.write_text(body, encoding="utf-8")
    return [(r.lineno, r.var, r.shape) for r in find_hand_parsed_env_flags([f], tmp_path, prefixes)]


def test_the_two_step_idiom_is_reported_at_the_use(tmp_path):
    body = 'import os\n\n\ndef f():\n    v = os.environ.get("MY_F")\n    if v == "1":\n        return 1\n'
    assert _reads(tmp_path, body) == [(6, "MY_F", "compared with '1'")]


def test_walrus_bool_and_environ_alias_and_constant_name_are_reported(tmp_path):
    body = (
        'import os\nN = "MY_F"\nenv = os.environ\n\n\ndef f():\n    a = bool(os.environ.get("MY_A"))\n    b = (v := os.environ.get("MY_B")) == "1"\n'
        '    c = env.get("MY_C") == "1"\n    d = os.environ.get(N) == "1"\n'
    )
    assert [(ln, var) for ln, var, _ in _reads(tmp_path, body)] == [(7, "MY_A"), (8, "MY_B"), (9, "MY_C"), (10, "MY_F")]


def test_prefix_match_is_case_insensitive(tmp_path):
    body = 'import os\n\nx = os.environ.get("my_flag") == "1"\n'
    assert _reads(tmp_path, body) == [(3, "my_flag", "compared with '1'")]


def test_a_backend_selector_and_a_default_string_are_not_flags(tmp_path):
    body = 'import os\n\na = os.environ.get("MY_DIR") in ("a", "b")\nb = os.environ.get("MY_DIR") or "a"\n'
    assert _reads(tmp_path, body) == []


def test_a_boolean_membership_and_a_reassigned_name_are_handled(tmp_path):
    body = 'import os\n\na = os.environ.get("MY_X", "") in ("1", "true")\nv = os.environ.get("MY_Y")\nv = "1"\nif v == "1":\n    pass\n'
    assert [(ln, var) for ln, var, _ in _reads(tmp_path, body)] == [(3, "MY_X")]


def test_only_boolean_flags_are_judged(tmp_path):
    """Paths, numbers, URLs, hosts, credentials and secrets read in a truth test or a comparison are not boolean flags (37-F8, 37-F32)."""
    p = _write(
        tmp_path,
        "m.py",
        "import os\n"
        "if not os.environ.get('P_MODEL_PATH'):\n"
        "    pass\n"
        "if os.getenv('P_DB_URL'):\n"
        "    pass\n"
        "if not os.environ.get('P_PROXY_USER'):\n"
        "    pass\n"
        "if os.environ.get('P_PROXY_USER') == '':\n"
        "    pass\n"
        "if os.environ.get('P_API_KEY'):\n"
        "    pass\n"
        "if os.environ.get('P_CREDENTIALS') == '':\n"
        "    pass\n"
        "if os.environ.get('P_WORKERS') == '4':\n"
        "    pass\n"
        "if os.environ.get('P_BACKEND') == 'gpu':\n"
        "    pass\n",
    )
    assert find_hand_parsed_env_flags([p], tmp_path, ("P_",)) == []


def test_a_negated_membership_in_boolean_words_is_judged_like_a_positive_one(tmp_path):
    """44-F1: the NotIn branch of the membership shape had no test, so mutating it survived."""
    body = "import os\nx = os.environ.get('MY_X', '') not in ('1', 'true')\n"
    assert _reads(tmp_path, body) == [(2, "MY_X", "membership in a literal collection")]


def test_an_upper_case_boolean_word_is_judged_case_insensitively(tmp_path):
    """44-F1: the comparison is case-insensitive; removing the lower() call let 'TRUE' through unjudged."""
    body = "import os\nif os.environ.get('MY_V') == 'TRUE':\n    pass\n"
    assert _reads(tmp_path, body) == [(2, "MY_V", "compared with 'TRUE'")]


def test_a_boolean_flag_compared_with_a_spelling_of_on_is_still_judged(tmp_path):
    p = _write(tmp_path, "m.py", "import os\nif os.environ.get('P_VERBOSE') == 'yes':\n    pass\n")
    assert [(r.var, r.shape) for r in find_hand_parsed_env_flags([p], tmp_path, ("P_",))] == [("P_VERBOSE", "compared with 'yes'")]


@pytest.mark.parametrize(
    "body",
    [
        "x = bool(int(os.environ.get('MY_FLAG', '0')))\n",
        "if 'MY_FLAG' in os.environ:\n    pass\n",
        "if 'MY_FLAG' not in os.environ:\n    pass\n",
        "if os.getenv(f'MY_{name}'):\n    pass\n",
    ],
)
def test_more_hand_parse_shapes_are_reported(tmp_path, body):
    assert len(_reads(tmp_path, "import os\nname = 'a'\n" + body)) == 1


def test_membership_of_a_foreign_variable_is_not_reported(tmp_path):
    assert _reads(tmp_path, "import os\nif 'HOME' in os.environ:\n    pass\nx = int(os.environ.get('MY_N', '1'))\n") == []


@pytest.mark.parametrize(
    "source, flagged",
    [
        ("import os\nn = os.environ.get('P_JOBS')\nif n:\n    jobs = int(n)\n", False),
        ("import os\nif os.environ.get('P_RETRIES') == '0':\n    pass\nr = int(os.environ.get('P_RETRIES', '3'))\n", False),
        ("import os\nfrom pathlib import Path\nif os.environ.get('P_CACHE'):\n    p = Path(os.environ['P_CACHE'])\n", False),
        ("import os\nif os.environ.get('P_DEVICE'):\n    d = os.environ['P_DEVICE'].split(',')\n", False),
        ("import os\nif os.environ.get('P_VERB'):\n    pass\nlevel = int(os.environ.get('P_OTHER', '1'))\n", True),
        ("import os\nif os.environ.get('P_FLAG'):\n    pass\n", True),
    ],
)
def test_a_variable_the_file_also_uses_as_a_number_or_path_is_not_a_switch(tmp_path, source, flagged):
    """Audit 41-F6: routing P_RETRIES=3 through a boolean parser would turn it into True."""
    p = _write(tmp_path, "m.py", source)
    assert bool(find_hand_parsed_env_flags([p], tmp_path, ["P_"])) is flagged


@pytest.mark.parametrize(
    "source",
    [
        # 40-T15: an import alias of os.environ or os.getenv is the same read
        "from os import environ as E\nif E.get('P_X') == '1':\n    pass\n",
        "from os import getenv as ge\nif ge('P_X') == '1':\n    pass\n",
        # an int(env) compared with a number is a flag read as well
        "import os\nif int(os.getenv('P_X', '0')) > 0:\n    pass\n",
        "import os\nok = int(os.getenv('P_X', '0')) == 1\n",
    ],
)
def test_aliased_environ_and_int_of_a_flag_compared_with_a_number_are_reported(tmp_path, source):
    assert [r.var for r in find_hand_parsed_env_flags([_write(tmp_path, "m.py", source)], tmp_path, ["P_"])] == ["P_X"]


def test_a_flag_whose_name_is_held_in_an_attribute_is_judged_when_compared_with_boolean_words(tmp_path):
    source = "import os\n\n\nclass C:\n    def offline(self):\n        return os.environ.get(self.name, '').strip().lower() in {'1', 'true', 'yes'}\n\n    def path(self):\n        return os.environ.get(self.name, '') == 'auto'\n"
    path = tmp_path / "m.py"
    path.write_text(source, encoding="utf-8")
    found = find_hand_parsed_env_flags([path], tmp_path, ["MY_"])
    assert [(r.var, r.function) for r in found] == [("<self.name>", "offline")]


def test_a_name_is_followed_in_the_function_that_binds_it(tmp_path):
    """Two functions with a local `v` each: the name used to count as reassigned, and neither read was reported."""
    one = 'def {0}():\n    v = os.environ.get("MY_{1}")\n    return v == "1"\n\n\n'
    assert [var for _, var, _ in _reads(tmp_path, "import os\n\n\n" + one.format("f", "F") + one.format("g", "G"))] == ["MY_F", "MY_G"]
    assert _reads(tmp_path, 'import os\n\n\ndef f(v):\n    return v == "1"\n\n\ndef g():\n    v = os.environ.get("MY_G")\n    return v\n') == []


@pytest.mark.parametrize(
    "body, flags",
    [
        ("x = given or os.environ.get('MY_X')\n", []),
        ("x = os.environ.get('MY_X') or given\n", ["MY_X"]),
        ("x = given and os.environ.get('MY_X')\n", []),
        ("if given or os.environ.get('MY_X'):\n    pass\n", ["MY_X"]),
        ("if given and (other or os.environ.get('MY_X')):\n    pass\n", ["MY_X"]),
        ("x = not (given or os.environ.get('MY_X'))\n", ["MY_X"]),
        ("x = bool(given or os.environ.get('MY_X'))\n", ["MY_X"]),
        ("if os.environ.get('MY_X') or os.environ.get('MY_Y'):\n    pass\n", ["MY_X", "MY_Y"]),
        ("from pathlib import Path\nx = Path(os.environ.get('MY_X') or Path.home() / 'x')\n", []),
    ],
)
def test_the_last_operand_is_tested_only_where_the_whole_is(tmp_path, body: str, flags: list):
    """`options.whitelist or os.environ.get("X_WHITELIST")` hands the text on; nothing asks whether it is empty."""
    assert sorted(var for _, var, _ in _reads(tmp_path, "import os\n" + body)) == flags


_BOTH_ANSWERED_BELOW = """
    try:
        n = int(raw)
    except ValueError:
        n = -1
    if n > 0:
        return n
    logger.warning('MY_N=%r is no count', raw)
    return 4"""


def _numbers(tmp_path, body, prefixes=("MY_",)):
    f = _write(tmp_path, "m.py", f"import logging\nimport os\nimport re\nfrom contextlib import suppress\n\nlogger = logging.getLogger(__name__)\n\n\n{body}\n")
    return [(r.var, r.function, r.shape) for r in find_env_numbers_without_answer([f], tmp_path, prefixes)]


_CRASH = "int() ends in a ValueError that does not name the variable"
_HANDLER = "the handler takes another value without a word"
_TEST = "the test of the text drops a typo without a word"
_RAW = "def f():\n    raw = os.environ.get('MY_N', '').strip()\n"


@pytest.mark.parametrize(
    "body, what",
    [
        ("N = int(os.environ.get('MY_N', '4'))", _CRASH),
        ("N = int(os.environ['MY_N'])", _CRASH),
        ("N = int(os.getenv('MY_N') or 4)", _CRASH),
        ("N = float(os.environ.get('MY_N', '4'))", _CRASH.replace("int", "float")),
        ("NAME = 'MY_N'\nN = int(os.environ.get(key=NAME, default='4'))", _CRASH),
        (_RAW + "    return int(raw) if raw else 4", _CRASH),
        # an answer to another question: the variable is missing
        (_RAW + "    if not raw:\n        raise SystemExit('MY_N is not set')\n    return int(raw)", _CRASH),
        (_RAW + "    try:\n        return int(raw)\n    except KeyError:\n        return 4", _CRASH),
        (_RAW + "    try:\n        pass\n    finally:\n        return int(raw)", _CRASH),
        (_RAW + "    try:\n        return int(raw)\n    except ValueError:\n        return 4", _HANDLER),
        (_RAW + "    try:\n        return int(raw)\n    except (TypeError, ValueError):\n        logger.debug('no number')\n        return 4", _HANDLER),
        ("ERRORS = (TypeError, ValueError)\n\n\n" + _RAW + "    try:\n        return int(raw)\n    except ERRORS:\n        return 4", _HANDLER),
        (_RAW + "    with suppress(ValueError):\n        return int(raw)\n    return 4", "suppress() drops the value without a word"),
        (_RAW + "    return int(raw) if raw.isdigit() else 4", _TEST),
        (_RAW + "    return 4 if not raw.isdigit() else int(raw)", _TEST),
        (_RAW + "    if raw.isdigit():\n        return int(raw)\n    return 4", _TEST),
        (_RAW + "    if raw.isdigit() and int(raw) > 0:\n        return int(raw)\n    return 4", _TEST),
        (_RAW + "    if not raw or not raw.isdigit():\n        return 4\n    logger.warning('%s workers', raw)\n    return int(raw)", _TEST),
        (_RAW + "    n = 4\n    if re.fullmatch(r'[0-9]+', raw):\n        n = int(raw)\n    logger.warning('%s workers', n)\n    return n", _TEST),
        (_RAW + "    if raw not in ('1', '2'):\n        return 4\n    return int(raw)", _TEST),
    ],
)
def test_a_number_that_gives_a_typo_no_answer_is_reported(tmp_path, body: str, what: str):
    """`WORKERS=one` limited nothing, and `PORT=80a` ended in a traceback without the name PORT."""
    assert [(var, shape) for var, _, shape in _numbers(tmp_path, body)][:1] == [("MY_N", what)]


@pytest.mark.parametrize(
    "body",
    [
        _RAW + "    try:\n        return int(raw)\n    except ValueError:\n        logger.warning('MY_N=%r is no number', raw)\n        return 4",
        _RAW + "    try:\n        return int(raw)\n    except ValueError as exc:\n        raise SystemExit(f'MY_N: {exc}') from None",
        _RAW + "    try:\n        return int(raw)\n    except ValueError:\n        problem = f'MY_N={raw!r}'\n        return problem",
        _RAW + "    try:\n        return int(raw)\n    except Exception:\n        _say_so(raw)\n        return 4",
        _RAW + "    if not raw.isdigit():\n        raise SystemExit('MY_N is no number')\n    return int(raw)",
        _RAW + "    if raw.isdigit():\n        return int(raw)\n    logger.warning('MY_N is no number')\n    return 4",
        _RAW + "    if raw.isdigit():\n        n = int(raw)\n    else:\n        print('MY_N is no number')\n        n = 4\n    return n",
        _RAW + "    assert raw.isdigit(), 'MY_N is no number'\n    return int(raw)",
        # the handler makes the value unusable, and the range check below it answers both
        _RAW + _BOTH_ANSWERED_BELOW,
        _RAW + "    if raw not in ('1', '2'):\n        raise ValueError(raw)\n    return int(raw)",
        "N = int(os.environ.get('OTHER_N', '4'))",
        "def f(row):\n    return int(row.get('MY_N', '4'))",
        "def f(raw):\n    return int(raw)",
    ],
)
def test_a_number_that_answers_a_typo_is_left_alone(tmp_path, body: str):
    assert _numbers(tmp_path, body) == []


def test_the_assert_for_numbers_names_the_place_and_honours_the_allowlist(tmp_path):
    p = _write(tmp_path, "m.py", "import os\n\n\ndef port():\n    return int(os.environ['P_PORT'])\n")
    with pytest.raises(AssertionError, match=r"m\.py:5 P_PORT \(int\(\) ends in a ValueError"):
        assert_env_numbers_answer_a_typo([p], tmp_path, ("P_",))
    assert_env_numbers_answer_a_typo([p], tmp_path, ("P_",), allowed={"P_PORT": "written by the launcher, never by hand"})
    with pytest.raises(AssertionError, match="answer a typo now"):
        assert_env_numbers_answer_a_typo([p], tmp_path, ("P_",), allowed={"P_PORT": "written by the launcher", "P_GONE": "read once"})
    broken = _write(tmp_path, "b.py", "def (:\n")
    with pytest.raises(AssertionError, match="could not be read or parsed"):
        assert_env_numbers_answer_a_typo([p, broken], tmp_path, ("X_",))
