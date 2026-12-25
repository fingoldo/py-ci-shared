"""Tests for py_ci_shared.rendered_text."""

from __future__ import annotations

import pytest

from py_ci_shared.rendered_text import assert_rendered_text_is_readable, unreadable_texts

PAGE = """<html lang="ru"><head><title>Лист</title><style>.lower_dose {{}}</style></head><body>
<h1>Диагнозы</h1><table><tr><td>Грипп</td><td>{}</td></tr></table>
<p>Источник: <cite>influenza in adults</cite><br>см. https://example.com/a_b</p></body></html>"""


def _problems(cell: str, **kwargs) -> list[str]:
    return [p.problem for p in unreadable_texts(PAGE.format(cell), "ru", **kwargs)]


@pytest.mark.parametrize(
    ("cell", "problem"),
    [
        ("HP:0002027", "an identifier: HP:0002027"),
        ("доза lower_dose", "a word of the code: lower_dose"),
        ("предел RATE_LIMIT", "a word of the code: RATE_LIMIT"),
        ("None", "a value and not a text: None"),
        ("[]", "a value and not a text: []"),
        ("acute asthma", "not in 'ru': acute"),
    ],
)
def test_what_nobody_can_read(cell, problem):
    assert _problems(cell) == [problem]


def test_what_is_fine():
    for cell in ["да", "pH 7,4", "ИМТ 25", '<span lang="en">acute asthma</span>', "<code>lower_dose</code>", "Asthma (астма)", "COVID-19"]:
        assert _problems(cell) == [], cell
    assert _problems("acute asthma", foreign=["acute asthma"]) == []
    assert unreadable_texts("<p>acute asthma</p>", "en") == []


def test_words_of_a_screen_on_paper():
    assert _problems("Нажмите вкладку", screen_words=["вкладку"]) == ["a word of the screen on paper: вкладку"]


def test_the_language_of_the_page():
    page = '<html lang="en"><body><p>Диагнозы и лечение</p></body></html>'
    assert [p.text for p in unreadable_texts(page, "ru")] == ['lang="en"']
    assert unreadable_texts(page.replace('"en"', '"ru-RU"'), "ru") == []


def test_markdown():
    text = "# Лист\n\n- **Грипп** [источник](https://a.b/c_d)\n\n| Имя | acute asthma |\n|---|---|\n`lower_dose`\n"
    assert [(p.text, p.problem) for p in unreadable_texts(text, "ru")] == [("acute asthma", "not in 'ru': acute")]
    with pytest.raises(AssertionError, match="nobody can read"):
        assert_rendered_text_is_readable(text, "ru")
    with pytest.raises(AssertionError, match="nothing was read"):
        assert_rendered_text_is_readable("<p> </p>", "ru")
