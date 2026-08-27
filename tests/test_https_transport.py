"""Tests for Reversible LAN HTTPS Foundation with Traefik."""
import json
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
        assert loaded.traefik_path == ""

    def test_legacy_config_with_caddy_path_loads_cleanly(self, tmp_path):
        legacy_file = tmp_path / "caddy_bamboochat.json"
        legacy_data = {
            "server_name": "이전 채팅방",
            "caddy_path": "caddy/bin/caddy.exe",
            "transport_mode": "https"
        }
        legacy_file.write_text(json.dumps(legacy_data), encoding="utf-8")

        loaded = load_config(legacy_file)
        assert loaded.server_name == "이전 채팅방"
        assert loaded.transport_mode == "https"
        assert not hasattr(loaded, "caddy_path") or "caddy_path" not in RoomConfig.__dataclass_fields__

    def test_config_save_and_load_roundtrip(self, tmp_path):
        cfg_file = tmp_path / "custom_config.json"
        cfg = RoomConfig(
            server_name="테스트 방",
            transport_mode="https",
            public_hostname="chat.seanchoi.space",
            traefik_path="traefik/bin/traefik.exe",
            acme_ca="staging"
        )
        save_config(cfg, cfg_file)
        loaded = load_config(cfg_file)
        assert loaded.transport_mode == "https"
        assert loaded.public_hostname == "chat.seanchoi.space"
        assert loaded.traefik_path == "traefik/bin/traefik.exe"
        assert loaded.acme_ca == "staging"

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


class TestTraefikValidationAndFailSafe:
    def test_find_traefik_binary_ignores_directories(self, tmp_path, monkeypatch):
        dir_traefik = tmp_path / "traefik"
        dir_traefik.mkdir()
        cfg = RoomConfig(traefik_path=str(dir_traefik))
        monkeypatch.setattr("shutil.which", lambda cmd: None)

        found = run.find_traefik_binary(cfg)
        assert found is None or found.is_file()
        if found:
            assert not found.is_dir()

    def test_https_mode_fails_hard_without_traefik_binary(self, monkeypatch):
        monkeypatch.setattr(run, "find_traefik_binary", lambda cfg: None)
        with pytest.raises(SystemExit) as exc_info:
            with patch("sys.argv", ["run.py", "--https"]):
                run.main()
        assert exc_info.value.code == 1

    def test_read_vercel_token_from_env_file_without_leak(self, tmp_path, monkeypatch):
        env_file = tmp_path / ".env"
        env_file.write_text("# Comment line\n\nVERCEL_API_TOKEN=secret_token_12345\n", encoding="utf-8")
        monkeypatch.delenv("VERCEL_API_TOKEN", raising=False)
        monkeypatch.setattr(run, "Path", lambda *args: (tmp_path / args[0]) if args and args[0] in (".env", "traefik") else Path(*args))

        token = run.read_vercel_token()
        assert token == "secret_token_12345"

    def test_read_vercel_token_rejects_missing_or_placeholder(self, tmp_path, monkeypatch):
        env_file = tmp_path / ".env"
        env_file.write_text("VERCEL_API_TOKEN=your_vercel_personal_access_token_here\n", encoding="utf-8")
        monkeypatch.delenv("VERCEL_API_TOKEN", raising=False)
        monkeypatch.setattr(run, "Path", lambda *args: (tmp_path / args[0]) if args and args[0] in (".env", "traefik") else Path(*args))

        with pytest.raises(RuntimeError) as exc_info:
            run.read_vercel_token()
        assert "유효한 VERCEL_API_TOKEN이 필요합니다" in str(exc_info.value)

    def test_read_vercel_team_id_precedence_and_fallback(self, tmp_path, monkeypatch):
        env_file = tmp_path / ".env"
        env_file.write_text("VERCEL_API_TOKEN=tok123\nVERCEL_TEAM_ID=team_env_file_123\n", encoding="utf-8")
        monkeypatch.setattr(run, "Path", lambda *args: (tmp_path / args[0]) if args and args[0] in (".env", "traefik") else Path(*args))

        # 1. Fallback to .env file when environment variable is not set
        monkeypatch.delenv("VERCEL_TEAM_ID", raising=False)
        assert run.read_vercel_team_id() == "team_env_file_123"

        # 2. Environment variable takes precedence over .env file
        monkeypatch.setenv("VERCEL_TEAM_ID", "team_override_456")
        assert run.read_vercel_team_id() == "team_override_456"

    def test_read_vercel_team_id_optional_absence(self, tmp_path, monkeypatch):
        # Absent in both env and .env
        env_file = tmp_path / ".env"
        env_file.write_text("VERCEL_API_TOKEN=tok123\n", encoding="utf-8")
        monkeypatch.delenv("VERCEL_TEAM_ID", raising=False)
        monkeypatch.setattr(run, "Path", lambda *args: (tmp_path / args[0]) if args and args[0] in (".env", "traefik") else Path(*args))
        assert run.read_vercel_team_id() is None

        # Placeholder in .env is treated as absent
        env_file.write_text("VERCEL_API_TOKEN=tok123\nVERCEL_TEAM_ID=team_xxx\n", encoding="utf-8")
        assert run.read_vercel_team_id() is None

    def test_traefik_child_process_receives_team_id(self, tmp_path, monkeypatch):
        fake_bin = Path("fake_traefik.exe")
        monkeypatch.setattr(run, "find_traefik_binary", lambda cfg: fake_bin)
        monkeypatch.setattr(run, "read_vercel_token", lambda: "mock_tok")
        monkeypatch.setattr(run, "read_vercel_team_id", lambda: "team_test_999")
        monkeypatch.setattr(run, "generate_traefik_configuration", lambda cfg, acme_staging=False: (Path("traefik.yml"), Path("dynamic.yml")))
        monkeypatch.setattr(run, "is_port_in_use", lambda port, host="0.0.0.0": False)

        captured_env = {}

        def mock_popen(cmd, env=None, **kwargs):
            nonlocal captured_env
            captured_env = env or {}
            mock_proc = MagicMock()
            mock_proc.poll.return_value = None
            return mock_proc

        monkeypatch.setattr("subprocess.Popen", mock_popen)
        monkeypatch.setattr("socket.create_connection", MagicMock())
        monkeypatch.setattr("uvicorn.run", lambda *args, **kwargs: None)

        with patch("sys.argv", ["run.py", "--https"]):
            run.main()

        assert captured_env.get("VERCEL_API_TOKEN") == "mock_tok"
        assert captured_env.get("VERCEL_TEAM_ID") == "team_test_999"

    def test_validate_hostname_syntax(self):
        assert run.validate_hostname("chat.seanchoi.space") == "chat.seanchoi.space"
        assert run.validate_hostname("sub-domain.example.com") == "sub-domain.example.com"
        assert run.validate_hostname("chat.seanchoi.space.") == "chat.seanchoi.space"

        # Reject non-FQDNs and invalid chars
        with pytest.raises(ValueError) as exc:
            run.validate_hostname("localhost")
        assert "FQDN" in str(exc.value)

        with pytest.raises(ValueError) as exc:
            run.validate_hostname("singlename")
        assert "FQDN" in str(exc.value)

        with pytest.raises(ValueError):
            run.validate_hostname("chat.seanchoi.space; injection")
        with pytest.raises(ValueError):
            run.validate_hostname("host`with`backticks")
        with pytest.raises(ValueError):
            run.validate_hostname("")

    def test_real_traefik_template_contains_delay_before_check(self):
        tpl_path = Path("traefik/traefik.yml.template")
        assert tpl_path.is_file()
        content = tpl_path.read_text(encoding="utf-8")
        assert "delayBeforeCheck: 60s" in content
        assert "provider: vercel" in content
        assert "1.1.1.1" not in content

    def test_dynamic_hostname_and_production_acme_rendered(self, tmp_path, monkeypatch):
        traefik_dir = tmp_path / "traefik"
        traefik_dir.mkdir()
        tpl_static = traefik_dir / "traefik.yml.template"
        tpl_static.write_text("global:\n  checkNewVersion: false\n{ca_server_line}storage: \"{acme_storage}\"\ndelayBeforeCheck: 60s\n", encoding="utf-8")
        tpl_dynamic = traefik_dir / "dynamic.yml.template"
        tpl_dynamic.write_text('http:\n  routers:\n    bamboochat:\n      rule: "Host(`{hostname}`)"\n', encoding="utf-8")

        cfg = RoomConfig(public_hostname="custom.domain.test", acme_ca="production")
        monkeypatch.setattr(run, "Path", lambda *args: (tmp_path / args[0]) if args and args[0] in ("traefik", ".env") else Path(*args))

        traefik_yml, dynamic_yml = run.generate_traefik_configuration(cfg, acme_staging=False)
        dynamic_content = dynamic_yml.read_text(encoding="utf-8")
        static_content = traefik_yml.read_text(encoding="utf-8")

        assert "Host(`custom.domain.test`)" in dynamic_content
        assert "{hostname}" not in dynamic_content
        assert "storage: \"traefik/data/acme.json\"" in static_content
        assert "delayBeforeCheck: 60s" in static_content
        assert "acme-staging" not in static_content
        # Generated configs must NEVER contain secrets
        assert "VERCEL_API_TOKEN" not in dynamic_content
        assert "VERCEL_API_TOKEN" not in static_content

    def test_acme_staging_configuration_rendering(self, tmp_path, monkeypatch):
        traefik_dir = tmp_path / "traefik"
        traefik_dir.mkdir()
        tpl_static = traefik_dir / "traefik.yml.template"
        tpl_static.write_text("acme:\n  {ca_server_line}storage: \"{acme_storage}\"\ndelayBeforeCheck: 60s\n", encoding="utf-8")
        tpl_dynamic = traefik_dir / "dynamic.yml.template"
        tpl_dynamic.write_text('Host(`{hostname}`)', encoding="utf-8")

        cfg = RoomConfig(public_hostname="custom.domain.test", acme_ca="staging")
        monkeypatch.setattr(run, "Path", lambda *args: (tmp_path / args[0]) if args and args[0] in ("traefik", ".env") else Path(*args))

        traefik_yml, _ = run.generate_traefik_configuration(cfg, acme_staging=True)
        static_content = traefik_yml.read_text(encoding="utf-8")
        assert "acme-staging-v02.api.letsencrypt.org" in static_content
        assert "storage: \"traefik/data/acme-staging.json\"" in static_content
        assert "delayBeforeCheck: 60s" in static_content

    def test_port_conflicts_fail_preflight(self, monkeypatch):
        fake_bin = Path("fake_traefik.exe")
        monkeypatch.setattr(run, "find_traefik_binary", lambda cfg: fake_bin)
        monkeypatch.setattr(run, "read_vercel_token", lambda: "mock_tok")
        monkeypatch.setattr(run, "generate_traefik_configuration", lambda cfg, acme_staging=False: (Path("traefik.yml"), Path("dynamic.yml")))

        # Test Port 443 in use
        monkeypatch.setattr(run, "is_port_in_use", lambda port, host="0.0.0.0": port == 443)
        with pytest.raises(SystemExit) as exc:
            with patch("sys.argv", ["run.py", "--https"]):
                run.main()
        assert exc.value.code == 1

        # Test Port 80 in use
        monkeypatch.setattr(run, "is_port_in_use", lambda port, host="0.0.0.0": port == 80)
        with pytest.raises(SystemExit) as exc:
            with patch("sys.argv", ["run.py", "--https"]):
                run.main()
        assert exc.value.code == 1

        # Test Port 8000 in use
        monkeypatch.setattr(run, "is_port_in_use", lambda port, host="0.0.0.0": port == 8000)
        with pytest.raises(SystemExit) as exc:
            with patch("sys.argv", ["run.py", "--https"]):
                run.main()
        assert exc.value.code == 1

    def test_live_but_unready_traefik_fails_and_terminates(self, monkeypatch):
        fake_bin = Path("fake_traefik.exe")
        monkeypatch.setattr(run, "find_traefik_binary", lambda cfg: fake_bin)
        monkeypatch.setattr(run, "read_vercel_token", lambda: "mock_tok")
        monkeypatch.setattr(run, "generate_traefik_configuration", lambda cfg, acme_staging=False: (Path("traefik.yml"), Path("dynamic.yml")))
        monkeypatch.setattr(run, "is_port_in_use", lambda port, host="0.0.0.0": False)

        # Mock Traefik process as alive (poll() returns None)
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_proc.returncode = None
        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: mock_proc)

        # Mock socket connection to always fail (port 443 never ready)
        monkeypatch.setattr("socket.create_connection", MagicMock(side_effect=OSError("Port not open")))

        with pytest.raises(SystemExit) as exc:
            with patch("sys.argv", ["run.py", "--https"]):
                run.main()

        assert exc.value.code == 1
        # Child process MUST be terminated
        mock_proc.terminate.assert_called()

    def test_uvicorn_runtime_arguments_https_vs_http(self, monkeypatch):
        fake_bin = Path("fake_traefik.exe")
        monkeypatch.setattr(run, "find_traefik_binary", lambda cfg: fake_bin)
        monkeypatch.setattr(run, "read_vercel_token", lambda: "mock_tok")
        monkeypatch.setattr(run, "generate_traefik_configuration", lambda cfg, acme_staging=False: (Path("traefik.yml"), Path("dynamic.yml")))
        monkeypatch.setattr(run, "is_port_in_use", lambda port, host="0.0.0.0": False)

        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: mock_proc)
        monkeypatch.setattr("socket.create_connection", MagicMock())

        uvicorn_calls = []

        def mock_uvicorn_run(*args, **kwargs):
            uvicorn_calls.append(kwargs)

        monkeypatch.setattr("uvicorn.run", mock_uvicorn_run)

        # Test HTTPS run
        with patch("sys.argv", ["run.py", "--https"]):
            run.main()

        assert len(uvicorn_calls) == 1
        https_kw = uvicorn_calls[0]
        assert https_kw["host"] == "127.0.0.1"
        assert https_kw["port"] == 8000
        assert https_kw["proxy_headers"] is True
        assert https_kw["forwarded_allow_ips"] == "127.0.0.1,::1"

        # Test HTTP fallback run
        uvicorn_calls.clear()
        with patch("sys.argv", ["run.py", "--http-lan"]):
            run.main()

        assert len(uvicorn_calls) == 1
        http_kw = uvicorn_calls[0]
        assert http_kw["proxy_headers"] is False
        assert http_kw["forwarded_allow_ips"] == ""

    def test_data_integrity_preserved_across_transport_modes(self):
        u = database.create_user("student1", "hash123")
        msg = database.save_message("student1", "안녕하세요", user_id=u["id"], channel_id=1)
        assert msg["content"] == "안녕하세요"

        with database.get_connection() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id=?", (int(msg["message_id"].replace("public:", "")),)).fetchone()
            assert row["content"] == "안녕하세요"
