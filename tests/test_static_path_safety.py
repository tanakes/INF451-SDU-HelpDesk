"""Static file endpoint must stay inside the application directory."""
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
