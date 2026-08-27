"""BambooChat first-run setup and hardened server entry point."""
from __future__ import annotations
import argparse
import getpass
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional, Tuple

import uvicorn
from app.auth import hash_secret, validate_password, validate_username
from app.config import GIB, RoomConfig, load_config, save_config

def detect_lan_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 80))
        return sock.getsockname()[0]
    except OSError:
        return "0.0.0.0"
    finally:
        sock.close()

def prompt(label: str, default: str) -> str:
    return input(f"{label} [{default}]: ").strip() or default

def is_port_in_use(port: int, host: str = "0.0.0.0") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
            return False
        except OSError:
            return True

def validate_hostname(hostname: str) -> str:
    """Validates that hostname is a syntactically valid public FQDN (at least 2 labels, e.g. chat.seanchoi.space)."""
    if not hostname:
        raise ValueError("호스트명이 비어 있습니다.")
    normalized = hostname.strip().rstrip(".").lower()
    if len(normalized) > 253:
        raise ValueError(f"유효하지 않은 호스트명 길이입니다: {hostname}")
    if normalized == "localhost" or "." not in normalized:
        raise ValueError(f"HTTPS public_hostname은 유효한 공개 FQDN이어야 합니다 (예: chat.seanchoi.space): {hostname}")
    label_regex = r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$"
    labels = normalized.split(".")
    if not all(re.match(label_regex, label) for label in labels):
        raise ValueError(f"유효하지 않은 호스트명 형식입니다: {hostname}")
    return normalized

def read_vercel_token() -> str:
    """Reads VERCEL_API_TOKEN from environment or .env without leaking."""
    token = os.getenv("VERCEL_API_TOKEN", "").strip()
    if not token or token.startswith("your_vercel_"):
        env_file = Path(".env")
        if env_file.is_file():
            try:
                for line in env_file.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" in line:
                        k, _, v = line.partition("=")
                        if k.strip() == "VERCEL_API_TOKEN":
                            token = v.strip().strip("'\"")
                            break
            except Exception as exc:
                raise RuntimeError(f".env 파일 읽기 중 오류 발생: {exc}") from exc

    if not token or token.startswith("your_vercel_") or token.startswith("your_actual_"):
        raise RuntimeError(
            "유효한 VERCEL_API_TOKEN이 필요합니다.\n"
            "'.env.example'을 '.env'로 복사하고 Vercel Personal Access Token을 설정하세요."
        )
    return token

def read_vercel_team_id() -> Optional[str]:
    """Reads optional VERCEL_TEAM_ID from environment or .env without leaking."""
    team_id = os.getenv("VERCEL_TEAM_ID", "").strip()
    if not team_id or team_id.startswith("team_xxx") or team_id.startswith("your_"):
        env_file = Path(".env")
        if env_file.is_file():
            try:
                for line in env_file.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" in line:
                        k, _, v = line.partition("=")
                        if k.strip() == "VERCEL_TEAM_ID":
                            val = v.strip().strip("'\"")
                            if val and not val.startswith("team_xxx") and not val.startswith("your_"):
                                team_id = val
                            break
            except Exception:
                pass

    if not team_id or team_id.startswith("team_xxx") or team_id.startswith("your_"):
        return None
    return team_id

def find_traefik_binary(config: RoomConfig) -> Optional[Path]:
    """Finds a valid Traefik executable file."""
    if getattr(config, "traefik_path", None):
        custom = Path(config.traefik_path)
        if custom.is_file():
            return custom.resolve()
        if custom.with_suffix(".exe").is_file():
            return custom.with_suffix(".exe").resolve()

    # Check local workspace paths (must be files, never directories)
    local_candidates = [
        Path("traefik/bin/traefik.exe"),
        Path("traefik/bin/traefik"),
        Path("traefik/traefik.exe"),
        Path("traefik/traefik"),
        Path("traefik.exe"),
    ]
    for cand in local_candidates:
        if cand.is_file():
            return cand.resolve()

    which = shutil.which("traefik")
    if which and Path(which).is_file():
        return Path(which).resolve()
    return None

def generate_traefik_configuration(config: RoomConfig, acme_staging: bool = False) -> Tuple[Path, Path]:
    """Validates hostname and renders Traefik static and dynamic configuration."""
    norm_hostname = validate_hostname(config.public_hostname)

    traefik_dir = Path("traefik").resolve()
    data_dir = traefik_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    traefik_yml = traefik_dir / "traefik.yml"
    dynamic_yml = traefik_dir / "dynamic.yml"
    traefik_tpl = traefik_dir / "traefik.yml.template"
    dynamic_tpl = traefik_dir / "dynamic.yml.template"

    if not traefik_tpl.is_file():
        raise RuntimeError(f"Traefik 정적 설정 템플릿을 찾을 수 없습니다: {traefik_tpl}")
    if not dynamic_tpl.is_file():
        raise RuntimeError(f"Traefik 동적 설정 템플릿을 찾을 수 없습니다: {dynamic_tpl}")

    # Render static traefik.yml with ACME CA server and storage configuration
    is_staging = acme_staging or getattr(config, "acme_ca", "production").lower() == "staging"
    if is_staging:
        ca_server_line = 'caServer: "https://acme-staging-v02.api.letsencrypt.org/directory"\n      '
        acme_storage = "traefik/data/acme-staging.json"
    else:
        ca_server_line = ""
        acme_storage = "traefik/data/acme.json"

    static_content = (
        traefik_tpl.read_text(encoding="utf-8")
        .replace("{ca_server_line}", ca_server_line)
        .replace("{acme_storage}", acme_storage)
    )
    traefik_yml.write_text(static_content, encoding="utf-8")

    # Render dynamic.yml with normalized public_hostname substituted
    dynamic_content = dynamic_tpl.read_text(encoding="utf-8").replace("{hostname}", norm_hostname)
    dynamic_yml.write_text(dynamic_content, encoding="utf-8")

    return traefik_yml, dynamic_yml

def first_run(config_path: Path) -> RoomConfig:
    from app.database import configure_storage, create_user, init_db
    print("\nBambooChat 최초 설정")
    print("설정 파일에는 비밀번호 원문이 저장되지 않습니다.\n")
    room_name = prompt("채팅방 이름", "인텔7기 대나무숲")
    data_dir = Path(prompt("데이터 저장 폴더", str(Path.home() / "BambooChatData"))).expanduser().resolve()

    print("\n운영 모드 선택:")
    print("  1: HTTPS (권장 - chat.seanchoi.space / Traefik 역방향 프록시)")
    print("  2: HTTP LAN (암호화되지 않은 직접 LAN 접속)")
    mode_choice = prompt("선택 (1 또는 2)", "1")
    transport_mode = "https" if mode_choice in ("1", "https", "HTTPS") else "http"
    public_hostname = prompt("도메인 호스트명", "chat.seanchoi.space") if transport_mode == "https" else "chat.seanchoi.space"
    bind_host = "127.0.0.1" if transport_mode == "https" else prompt("교실 LAN IP (0.0.0.0 = 모든 로컬 인터페이스)", detect_lan_ip())

    while True:
        try:
            admin_name = validate_username(prompt("관리자 아이디", "admin"))
            break
        except ValueError as exc:
            print(exc)
    while True:
        password = getpass.getpass("관리자 비밀번호 (5자 이상): ")
        confirmation = getpass.getpass("관리자 비밀번호 확인: ")
        try:
            validate_password(password)
            if password != confirmation:
                raise ValueError("비밀번호가 일치하지 않습니다.")
            break
        except ValueError as exc:
            print(exc)
    while True:
        enrollment_code = getpass.getpass("학생 가입 코드 (5자 이상): ")
        try:
            validate_password(enrollment_code)
            break
        except ValueError as exc:
            print(exc)

    config = RoomConfig(
        server_name=room_name,
        data_dir=str(data_dir),
        bind_host=bind_host,
        transport_mode=transport_mode,
        public_hostname=public_hostname,
        attachment_limit_bytes=10 * GIB,
        database_limit_bytes=3 * GIB,
        per_user_attachment_limit_bytes=2 * GIB,
        enrollment_code_hash=hash_secret(enrollment_code)
    )
    data_dir.mkdir(parents=True, exist_ok=True)
    save_config(config, config_path)
    configure_storage(data_dir, config.database_limit_bytes)
    init_db()
    create_user(admin_name, hash_secret(password), role="admin")
    print(f"\n설정 저장: {config_path}")
    print(f"데이터 저장: {data_dir}")
    return config

def main() -> None:
    parser = argparse.ArgumentParser(description="BambooChat classroom LAN server")
    parser.add_argument("--config", type=Path, default=Path("bamboochat.json"))

    transport_group = parser.add_mutually_exclusive_group()
    transport_group.add_argument("--https", action="store_true",
                                help="HTTPS 보안 모드로 서버를 시작합니다 (Traefik 프록시 및 포트 443 필수).")
    transport_group.add_argument("--http-lan", action="store_true",
                                help="암호화되지 않은 HTTP LAN 모드로 서버를 시작합니다.")

    parser.add_argument("--acme-staging", action="store_true",
                        help="Let's Encrypt Staging CA를 사용하여 인증서 발급 테스트를 수행합니다 (Rate Limit 방지).")

    registration = parser.add_mutually_exclusive_group()
    registration.add_argument("--open-registration", action="store_true",
                              help="학생 계정 신규 가입을 허용합니다.")
    registration.add_argument("--close-registration", action="store_true",
                              help="학생 계정 신규 가입을 닫습니다.")
    parser.add_argument("--reset-user-password", metavar="USER",
                        help="서버를 시작하지 않고 지정 사용자의 비밀번호를 재설정합니다.")
    args = parser.parse_args()
    config_path = args.config.resolve()
    config = load_config(config_path) if config_path.exists() else first_run(config_path)

    if args.open_registration or args.close_registration:
        config.registration_enabled = args.open_registration
        save_config(config, config_path)
        state = "열림" if config.registration_enabled else "닫힘"
        print(f"학생 신규 가입: {state}")
    os.environ["BAMBOOCHAT_CONFIG"] = str(config_path)

    if args.reset_user_password:
        from app.database import (configure_storage, delete_user_sessions,
                                  get_user_by_username, init_db, update_password_hash)
        configure_storage(config.data_path, config.database_limit_bytes)
        init_db()
        user = get_user_by_username(args.reset_user_password)
        if not user:
            parser.error(f"사용자를 찾을 수 없습니다: {args.reset_user_password}")
        while True:
            password = getpass.getpass(f"{user['username']} 새 비밀번호 (5자 이상): ")
            confirmation = getpass.getpass("새 비밀번호 확인: ")
            try:
                validate_password(password)
                if password != confirmation:
                    raise ValueError("비밀번호가 일치하지 않습니다.")
                break
            except ValueError as exc:
                print(exc)
        update_password_hash(user["id"], hash_secret(password))
        delete_user_sessions(user["id"])
        print(f"{user['username']} 비밀번호를 재설정했습니다. 기존 세션은 종료되었습니다.")
        return

    # Determine runtime transport mode
    if args.https:
        selected_mode = "https"
    elif args.http_lan:
        selected_mode = "http"
    else:
        selected_mode = getattr(config, "transport_mode", "http")

    traefik_proc: Optional[subprocess.Popen] = None

    if selected_mode == "https":
        traefik_bin = find_traefik_binary(config)
        if not traefik_bin:
            print("\n❌ HTTPS를 시작하지 못했습니다: Traefik 실행 파일을 찾을 수 없습니다.")
            print("  - Traefik을 PATH에 설치하거나 'traefik/bin/traefik.exe'에 배치하세요.")
            print("  - 암호화되지 않은 LAN 모드가 필요한 경우 --http-lan을 명시적으로 사용하세요.\n")
            sys.exit(1)

        try:
            token = read_vercel_token()
            team_id = read_vercel_team_id()
            traefik_yml, _ = generate_traefik_configuration(config, acme_staging=args.acme_staging)
        except Exception as exc:
            print(f"\n❌ HTTPS를 시작하지 못했습니다: {exc}")
            print("  - 암호화되지 않은 LAN 모드가 필요한 경우 --http-lan을 명시적으로 사용하세요.\n")
            sys.exit(1)

        # Port availability preflight checks (hard failure on conflict)
        if is_port_in_use(443):
            print("\n❌ HTTPS를 시작하지 못했습니다: HTTPS 포트 443이 이미 다른 프로세스에 의해 사용 중입니다.")
            print("  - 암호화되지 않은 LAN 모드가 필요한 경우 --http-lan을 명시적으로 사용하세요.\n")
            sys.exit(1)
        if is_port_in_use(80):
            print("\n❌ HTTPS를 시작하지 못했습니다: HTTP 리다이렉트 포트 80이 이미 다른 프로세스에 의해 사용 중입니다.")
            print("  - 암호화되지 않은 LAN 모드가 필요한 경우 --http-lan을 명시적으로 사용하세요.\n")
            sys.exit(1)
        if is_port_in_use(8000, "127.0.0.1"):
            print("\n❌ HTTPS를 시작하지 못했습니다: 백엔드 포트 8000 (127.0.0.1)이 이미 사용 중입니다.")
            print("  - 암호화되지 않은 LAN 모드가 필요한 경우 --http-lan을 명시적으로 사용하세요.\n")
            sys.exit(1)

        ca_mode = "Let's Encrypt Staging (테스트용)" if (args.acme_staging or getattr(config, "acme_ca", "") == "staging") else "Let's Encrypt Production"
        print("\n===========================================================")
        print(f"BambooChat 서버 시작 [{config.server_name} · 🔒 HTTPS 보안 모드]")
        print(f"클라이언트 접속 주소: https://{config.public_hostname}")
        print("백엔드 바인드: 127.0.0.1:8000 (루프백 전용)")
        print(f"리버스 프록시: Traefik ({traefik_bin})")
        print(f"인증서 발급 환경: {ca_mode}")
        print(f"데이터 저장: {config.data_path}")
        print("===========================================================\n")

        # Start Traefik as managed child process
        try:
            proxy_env = os.environ.copy()
            proxy_env["VERCEL_API_TOKEN"] = token
            if team_id:
                proxy_env["VERCEL_TEAM_ID"] = team_id
            traefik_proc = subprocess.Popen(
                [str(traefik_bin), f"--configFile={traefik_yml}"],
                env=proxy_env
            )

            # Bounded readiness check for Traefik (check loopback 443 / process health)
            ready = False
            start_time = time.monotonic()
            while time.monotonic() - start_time < 5.0:
                if traefik_proc.poll() is not None:
                    print(f"❌ Traefik 프로세스가 비정상 종료되었습니다 (종료 코드: {traefik_proc.returncode}).")
                    sys.exit(1)
                try:
                    with socket.create_connection(("127.0.0.1", 443), timeout=0.2):
                        ready = True
                        break
                except OSError:
                    time.sleep(0.3)

            # If readiness timeout reached without ready, fail hard and terminate child
            if not ready:
                print("\n❌ HTTPS를 시작하지 못했습니다: Traefik이 제한 시간(5초) 내에 포트 443을 개방하지 못했습니다.")
                if traefik_proc and traefik_proc.poll() is None:
                    traefik_proc.terminate()
                    try:
                        traefik_proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        traefik_proc.kill()
                sys.exit(1)
        except Exception as exc:
            print(f"❌ Traefik 실행 실패: {exc}")
            if traefik_proc and traefik_proc.poll() is None:
                traefik_proc.terminate()
            sys.exit(1)

        try:
            uvicorn.run(
                "app.main:app",
                host="127.0.0.1",
                port=8000,
                proxy_headers=True,
                forwarded_allow_ips="127.0.0.1,::1",
                ws_max_size=8192,
                ws_max_queue=16,
                ws_per_message_deflate=False,
                limit_concurrency=60,
                server_header=False,
            )
        finally:
            if traefik_proc and traefik_proc.poll() is None:
                print("\nTraefik 역방향 프록시를 종료합니다...")
                traefik_proc.terminate()
                try:
                    traefik_proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    traefik_proc.kill()

    else:
        lan_ip = detect_lan_ip() if config.bind_host == "0.0.0.0" else config.bind_host
        print("\n===========================================================")
        print(f"BambooChat 서버 시작 [{config.server_name} · ⚠️ HTTP LAN 모드]")
        print(f"클라이언트 접속 주소: http://{lan_ip}:{config.port}")
        print(f"백엔드 바인드: {config.bind_host}:{config.port}")
        print(f"데이터 저장: {config.data_path}")
        print("경고: HTTP LAN 모드는 평문 통신입니다. 민감한 정보 공유를 삼가세요.")
        print("===========================================================\n")

        uvicorn.run(
            "app.main:app",
            host=config.bind_host,
            port=config.port,
            proxy_headers=False,
            forwarded_allow_ips="",
            ws_max_size=8192,
            ws_max_queue=16,
            ws_per_message_deflate=False,
            limit_concurrency=60,
            server_header=False,
        )

if __name__ == "__main__":
    main()
