"""Tests for Reversible LAN HTTPS Foundation."""
import json
import socket
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import Request, Response
from fastapi.testclient import TestClient

from app import database, main
from app.config import RoomConfig, load_config, save_config
import run

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "chat.db")
    monkeypatch.setattr(main, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setenv("BAMBOOCHAT_CONFIG", str(tmp_path / "bamboochat.json"))
    monkeypatch.setattr(main.CONFIG, "registration_enabled", True)
    monkeypatch.setattr(main.CONFIG, "public_hostname", "chat.seanchoi.space")
    monkeypatch.setattr(main.CONFIG, "transport_mode", "https")
    main.connected_clients.clear()
    main.user_registry.clear()
    main.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    database.init_db()
    yield


class TestConfigAndCLI:
    def test_legacy_config_without_transport_mode_defaults_to_http(self, tmp_path):
        legacy_file = tmp_path / "legacy_bamboochat.json"
        legacy_data = {
            "server_name": "구버전 채팅방",
            "bind_host": "0.0.0.0",
            "port": 8000
        }
        legacy_file.write_text(json.dumps(legacy_data), encoding="utf-8")

        loaded = load_config(legacy_file)
        assert loaded.server_name == "구버전 채팅방"
        assert loaded.transport_mode == "http"
        assert loaded.public_hostname == "chat.seanchoi.space"

    def test_config_save_and_load_roundtrip(self, tmp_path):
        cfg_file = tmp_path / "custom_config.json"
        cfg = RoomConfig(
            server_name="테스트 방",
            transport_mode="https",
            public_hostname="chat.seanchoi.space",
            caddy_path="caddy/bin/caddy.exe"
        )
        save_config(cfg, cfg_file)
        loaded = load_config(cfg_file)
        assert loaded.transport_mode == "https"
        assert loaded.public_hostname == "chat.seanchoi.space"
        assert loaded.caddy_path == "caddy/bin/caddy.exe"

    def test_cli_flags_mutually_exclusive(self):
        with pytest.raises(SystemExit):
            with patch("sys.argv", ["run.py", "--https", "--http-lan"]):
                run.main()


class TestHostAndProxySecurity:
    def test_host_is_allowed_accepts_public_hostname(self, monkeypatch):
        monkeypatch.setattr(main.CONFIG, "public_hostname", "chat.seanchoi.space")
        assert main.host_is_allowed("chat.seanchoi.space")
        assert main.host_is_allowed("chat.seanchoi.space:443")
        assert main.host_is_allowed("localhost")
        assert main.host_is_allowed("192.168.3.133")
        assert main.host_is_allowed("127.0.0.1:8000")
        assert not main.host_is_allowed("malicious.attacker.com")

    def test_secure_cookie_on_https_scheme(self):
        resp = Response()
        req_https = Request({"type": "http", "scheme": "https", "server": ("chat.seanchoi.space", 443), "path": "/", "headers": [(b"host", b"chat.seanchoi.space")]})
        main.set_session_cookie(resp, "test-token-123", req_https)
        cookie_header = resp.headers.get("set-cookie", "")
        assert "Secure" in cookie_header
        assert "HttpOnly" in cookie_header
        assert "SameSite=strict" in cookie_header

    def test_non_secure_cookie_on_http_scheme(self):
        resp = Response()
        req_http = Request({"type": "http", "scheme": "http", "server": ("192.168.3.133", 8000), "path": "/", "headers": [(b"host", b"192.168.3.133:8000")]})
        main.set_session_cookie(resp, "test-token-123", req_http)
        cookie_header = resp.headers.get("set-cookie", "")
        assert "Secure" not in cookie_header
        assert "HttpOnly" in cookie_header
        assert "SameSite=strict" in cookie_header


class TestUIAndTemplateRendering:
    def test_index_template_renders_https_status(self):
        client = TestClient(main.app, base_url="https://chat.seanchoi.space")
        resp = client.get("/", headers={"host": "chat.seanchoi.space"})
        assert resp.status_code == 200
        html = resp.text
        assert '<span id="retention-note" class="retention-note">🔒 HTTPS LAN · 암호화된 연결</span>' in html

    def test_index_template_renders_http_fallback_status(self):
        client = TestClient(main.app, base_url="http://192.168.3.133:8000")
        resp = client.get("/", headers={"host": "192.168.3.133:8000"})
        assert resp.status_code == 200
        html = resp.text
        assert '<span id="retention-note" class="retention-note">⚠️ HTTP LAN · 암호화되지 않음 · 민감정보 공유 금지</span>' in html


class TestCaddyValidationAndFailSafe:
    def test_caddy_validation_fails_without_vercel_module(self, tmp_path):
        caddy_bin = tmp_path / "mock_caddy.exe"
        caddy_bin.touch()
        config = RoomConfig(transport_mode="https")

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="standard.modules.only\n")
            with pytest.raises(RuntimeError) as exc_info:
                run.validate_caddy_environment(caddy_bin, config)
            assert "dns.providers.vercel" in str(exc_info.value)

    def test_https_mode_fails_hard_without_caddy_binary(self, monkeypatch):
        monkeypatch.setattr(run, "find_caddy_binary", lambda cfg: None)
        with pytest.raises(SystemExit) as exc_info:
            with patch("sys.argv", ["run.py", "--https"]):
                run.main()
        assert exc_info.value.code == 1

    def test_find_caddy_binary_ignores_directories(self, tmp_path, monkeypatch):
        # Create a directory named 'caddy'
        dir_caddy = tmp_path / "caddy"
        dir_caddy.mkdir()
        cfg = RoomConfig(caddy_path=str(dir_caddy))
        monkeypatch.setattr("shutil.which", lambda cmd: None)

        found = run.find_caddy_binary(cfg)
        assert found is None or found.is_file()
        if found:
            assert not found.is_dir()

    def test_dynamic_hostname_rendered_in_caddyfile(self, tmp_path, monkeypatch):
        caddy_bin = tmp_path / "caddy.exe"
        caddy_bin.touch()
        caddy_dir = tmp_path / "caddy"
        caddy_dir.mkdir()
        template = caddy_dir / "Caddyfile.template"
        template.write_text("{hostname} {\n  reverse_proxy 127.0.0.1:8000\n}\n", encoding="utf-8")

        cfg = RoomConfig(public_hostname="custom.domain.test")
        monkeypatch.setattr(run, "Path", lambda *args: (tmp_path / args[0]) if args and args[0] in ("caddy", ".env") else Path(*args))
        monkeypatch.setattr(run, "is_port_in_use", lambda port, host="0.0.0.0": False)
        monkeypatch.setenv("VERCEL_API_TOKEN", "mock_token")

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="dns.providers.vercel\n")
            caddyfile_path, _ = run.validate_caddy_environment(caddy_bin, cfg)
            content = caddyfile_path.read_text(encoding="utf-8")
            assert "custom.domain.test" in content
            assert "{hostname}" not in content

    def test_data_integrity_preserved_across_transport_modes(self):
        # Create user and message in HTTPS mode
        u = database.create_user("student1", "hash123")
        msg = database.save_message("student1", "안녕하세요", user_id=u["id"], channel_id=1)
        assert msg["content"] == "안녕하세요"

        # Read back database unchanged
        with database.get_connection() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id=?", (int(msg["message_id"].replace("public:", "")),)).fetchone()
            assert row["content"] == "안녕하세요"
