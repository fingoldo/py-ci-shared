"""Tests for py_ci_shared.nginx_served_files."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.nginx_served_files import assert_nginx_served_files, find_nginx_serving_problems


def _found(tmp_path: Path, server: str, http: str = "", **options) -> list[tuple[int, str]]:
    conf = tmp_path / "nginx.conf"
    conf.write_text(f"http {{ {http}\nserver {{\n{server}\n}}\n}}\n", encoding="utf-8")
    return [(f.line, f.rule) for f in find_nginx_serving_problems([conf], **options)]


STATIC = "gzip_static on; brotli_static on;"


@pytest.mark.parametrize(
    ("server", "rule"),
    [
        ("location = /index.html { sub_filter A B; }", "stale-substitution"),
        ("sub_filter A B;\nlocation / { root /x; }", "stale-substitution"),
        ('location ^~ /kit/ { add_header Cache-Control "public, max-age=31536000"; }', "cached-without-hash"),
        ("location /kit/ { add_header Cache-Control immutable; }", "cached-without-hash"),
        ("location /kit/ { expires 30d; }", "cached-without-hash"),
        ("location ~* \\.(?:js|css)$ { expires 1h; }", "cached-entry-file"),
        ("location = /version.json { expires max; }", "cached-entry-file"),
    ],
)
def test_each_rule(tmp_path, server, rule):
    line = 3 + server.count("\n")
    assert _found(tmp_path, server, STATIC) == [(line, rule)]
    with pytest.raises(BaseException, match=rule):
        assert_nginx_served_files([tmp_path / "nginx.conf"])


@pytest.mark.parametrize(
    "server",
    [
        "location = /index.html { gzip_static off; brotli_static off; sub_filter A B; }",
        "sub_filter A B;\nlocation / { try_files $uri /index.html; }\nlocation = /index.html { gzip_static off; brotli_static off; }",
        "location = /healthz { sub_filter A B; }",
        'location ~ "\\.[0-9a-f]{8}\\.js$" { add_header Cache-Control "max-age=31536000, immutable"; }',
        "location /kit/ { expires 12h; }",
        'location = /index.html { add_header Cache-Control "no-cache, max-age=5"; }',
        "location = /flutter_bootstrap.js { expires -1; }\nlocation ~* \\.js$ { expires 1h; }\nlocation = /index.html { expires off; }",
    ],
)
def test_what_is_right(tmp_path, server):
    assert _found(tmp_path, server, STATIC) == []


def test_a_location_the_project_says_is_hashed(tmp_path):
    assert _found(tmp_path, "location /kit/ { expires 1y; }", hashed=["/kit/"]) == []


def test_the_address_of_the_visitor(tmp_path):
    formats = 'log_format main "$remote_addr - $request"; log_format bare "$request";'
    assert _found(tmp_path, "access_log /dev/stdout main;", formats) == [(3, "address-in-log")]
    assert _found(tmp_path, "access_log /dev/stdout;", formats) == [(3, "address-in-log")]
    assert _found(tmp_path, "access_log /dev/stdout bare;", formats) == []
    assert _found(tmp_path, "access_log off;", formats) == []
    assert _found(tmp_path, "access_log /dev/stdout main;", formats, address_disclosed="privacy text, part 4") == []


def test_a_config_that_cannot_be_read_is_a_finding(tmp_path):
    (tmp_path / "a.conf").write_text("http { server {\n", encoding="utf-8")
    assert [f.rule for f in find_nginx_serving_problems([tmp_path / "a.conf"])] == ["unparsed-file"]
