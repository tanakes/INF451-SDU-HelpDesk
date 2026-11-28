"""Static file endpoint must stay inside the application directory."""
import os
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

import main


def test_static_file_serves_allowed_file(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "allowed.txt").write_text("allowed content", encoding="utf-8")
    monkeypatch.setattr(main, "BASE_DIR", str(app_dir))

    response = TestClient(main.app).get("/static/allowed.txt")

    assert response.status_code == 200
    assert response.text == "allowed content"


def test_static_file_rejects_encoded_parent_traversal(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (tmp_path / "secret.txt").write_text("secret content", encoding="utf-8")
    monkeypatch.setattr(main, "BASE_DIR", str(app_dir))

    response = TestClient(main.app).get("/static/..%2fsecret.txt")

    assert response.status_code == 404
    assert "secret content" not in response.text


def test_static_file_rejects_symlink_outside_base(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("secret content", encoding="utf-8")
    try:
        os.symlink(secret, app_dir / "link.txt")
    except OSError as exc:
        pytest.skip(f"symlinks unavailable on this platform: {exc}")
    monkeypatch.setattr(main, "BASE_DIR", str(app_dir))

    response = TestClient(main.app).get("/static/link.txt")

    assert response.status_code == 404
    assert "secret content" not in response.text


def test_static_file_rejects_absolute_path(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("secret content", encoding="utf-8")
    monkeypatch.setattr(main, "BASE_DIR", str(app_dir))

    response = TestClient(main.app).get("/static/" + quote(str(secret), safe=""))

    assert response.status_code == 404
    assert "secret content" not in response.text


def test_static_file_rejects_nul_byte(tmp_path, monkeypatch):
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    monkeypatch.setattr(main, "BASE_DIR", str(app_dir))

    response = TestClient(main.app).get("/static/%00")

    assert response.status_code == 404
