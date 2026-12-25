"""A local dist/ build is checked against the sha256 of the `apk:` block a run resolves."""

from __future__ import annotations

import hashlib
import logging

import click
import pytest

from qualgentbench import cli

APP = {"id": "demo-app"}


@pytest.fixture
def dist(tmp_path, monkeypatch):
    path = tmp_path / "dist" / "demo-app" / "buggy.apk"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"local build bytes")
    monkeypatch.setattr(cli, "_dist_apk_path", lambda app_id: path)
    monkeypatch.delenv(cli.ALLOW_UNPUBLISHED_APK_ENV, raising=False)
    monkeypatch.delenv("QUALGENTBENCH_APK_DEMO_APP", raising=False)
    cli._UNPUBLISHED_WARNED.clear()
    cli._FILE_SHA256.clear()
    return path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _spec(sha: str | None) -> dict:
    apk = {"repo": "someone/apps", "filename": "demo-app-buggy.apk"}
    if sha is not None:
        apk["sha256"] = sha
    return {"apk": apk}


def test_a_matching_local_build_resolves_silently(dist, caplog):
    spec = _spec(_sha(b"local build bytes"))
    with caplog.at_level(logging.WARNING):
        assert cli._resolve_app_apk(APP, spec) == dist
    assert caplog.records == []
    assert cli._apk_sha256("demo-app", spec, "hunt") == _sha(b"local build bytes")


def test_a_stale_local_build_refuses_the_run_and_names_both_hashes(dist):
    published = _sha(b"the published build")
    with pytest.raises(click.ClickException) as raised:
        cli._resolve_app_apk(APP, _spec(published))
    message = raised.value.message
    assert published in message and _sha(b"local build bytes") in message
    assert cli.ALLOW_UNPUBLISHED_APK_ENV in message


def test_the_escape_hatch_runs_it_and_the_run_records_the_local_hash(dist, monkeypatch, caplog):
    monkeypatch.setenv(cli.ALLOW_UNPUBLISHED_APK_ENV, "1")
    spec = _spec(_sha(b"the published build"))
    with caplog.at_level(logging.WARNING):
        assert cli._resolve_app_apk(APP, spec) == dist
    assert any("not the published" in r.getMessage() for r in caplog.records)
    assert cli._apk_sha256("demo-app", spec, "hunt") == _sha(b"local build bytes")


def test_a_block_with_no_published_hash_warns_once(dist, caplog):
    with caplog.at_level(logging.WARNING):
        assert cli._resolve_app_apk(APP, _spec(None)) == dist
        assert cli._resolve_app_apk(APP, _spec(None)) == dist
    warnings = [r for r in caplog.records if "no published sha256" in r.getMessage()]
    assert len(warnings) == 1 and str(dist) in warnings[0].getMessage()


def test_journey_mode_checks_against_the_journey_block(dist, monkeypatch):
    from qualgentbench import journey

    monkeypatch.setattr(journey, "apk_meta", lambda app_id: {"sha256": _sha(b"journey build")})
    with pytest.raises(click.ClickException):
        cli._resolve_app_apk(APP, _spec(_sha(b"local build bytes")), mode="journey")
    # The hunt build is the one this local build matches.
    assert cli._resolve_app_apk(APP, _spec(_sha(b"local build bytes")), mode="hunt") == dist


def test_an_explicit_override_is_never_checked(dist, tmp_path, monkeypatch):
    other = tmp_path / "override.apk"
    other.write_bytes(b"anything")
    monkeypatch.setenv("QUALGENTBENCH_APK_DEMO_APP", str(other))
    spec = _spec(_sha(b"the published build"))
    assert cli._resolve_app_apk(APP, spec) == other
    assert cli._apk_sha256("demo-app", spec, "hunt") == _sha(b"the published build")
