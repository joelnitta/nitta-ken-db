"""Pieces used only by the server set-up (compose.prod.yaml, deploy/)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_media_auth_lets_logged_in_users_through(client, student):
    client.force_login(student)
    assert client.get("/media-auth/", HTTP_X_FORWARDED_URI="/media/photos/1/a.jpg").status_code == 204


def test_media_auth_sends_others_to_login_and_back(client, db):
    r = client.get("/media-auth/", HTTP_X_FORWARDED_URI="/media/photos/1/a.jpg")
    assert r.status_code == 302
    assert r["Location"] == "/accounts/login/?next=/media/photos/1/a.jpg"


def test_caddy_checks_login_before_serving_media():
    caddyfile = (ROOT / "deploy" / "Caddyfile").read_text()
    media = caddyfile.split("handle /media/*", 1)[1].split("handle {", 1)[0]
    assert "forward_auth web:8000" in media
    assert "uri /media-auth/" in media
    assert media.index("forward_auth") < media.index("file_server")
