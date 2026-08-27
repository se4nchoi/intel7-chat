"""BambooChat first-run setup and hardened server entry point."""
from __future__ import annotations
import argparse
import getpass
import os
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

def find_caddy_binary(config: RoomConfig) -> Optional[Path]:
    if getattr(config, "caddy_path", None):
        custom = Path(config.caddy_path)
        if custom.is_file():
            return custom.resolve()
        if custom.with_suffix(".exe").is_file():
            return custom.with_suffix(".exe").resolve()

    # Check local workspace paths (must be files, never directories)
    local_candidates = [
        Path("caddy/bin/caddy.exe"),
        Path("caddy/bin/caddy"),
        Path("caddy/caddy.exe"),
        Path("caddy/caddy"),
        Path("caddy.exe"),
    ]
    for cand in local_candidates:
        if cand.is_file():
            return cand.resolve()

    which = shutil.which("caddy")
    if which and Path(which).is_file():
        return Path(which).resolve()
    return None

def validate_caddy_environment(caddy_bin: Path, config: RoomConfig) -> Tuple[Path, Path]:
    """Validates Caddy binary, Vercel DNS-01 module, Caddyfile, and environment."""
    # 1. Module verification
    try:
        mod_check = subprocess.run(
            [str(caddy_bin), "list-modules"],
            capture_output=True,
            text=True,
            check=True
        )
        if "dns.providers.vercel" not in mod_check.stdout:
            raise RuntimeError(
                "Caddy에 'dns.providers.vercel' 모듈이 포함되어 있지 않습니다.\n"
                "다음 명령으로 Vercel DNS 모듈이 포함된 Caddy를 빌드하세요:\n"
                "  xcaddy build --with github.com/caddy-dns/vercel\n"
                "빌드된 바이너리를 PATH 또는 caddy/bin/caddy.exe 에 배치하세요."
            )
    except subprocess.SubprocessError as exc:
        raise RuntimeError(f"Caddy 모듈 확인 중 오류가 발생했습니다: {exc}") from exc

    # 2. .env file verification
    env_path = Path(".env").resolve()
    if not env_path.exists():
        if not os.getenv("VERCEL_API_TOKEN"):
            raise RuntimeError(
                "HTTPS 모드 시작을 위해 '.env' 파일 또는 VERCEL_API_TOKEN 환경 변수가 필요합니다.\n"
                "'.env.example'을 '.env'로 복사하고 VERCEL_API_TOKEN을 입력하세요."
            )
        # Create minimal .env from current environment if absent
        token = os.getenv("VERCEL_API_TOKEN", "")
        env_path.write_text(f"VERCEL_API_TOKEN={token}\n", encoding="utf-8")

    # 3. Caddyfile verification & dynamic hostname rendering
    caddy_dir = Path("caddy").resolve()
    caddy_dir.mkdir(parents=True, exist_ok=True)
    caddyfile_path = caddy_dir / "Caddyfile"
    template_path = caddy_dir / "Caddyfile.template"

    if template_path.is_file():
        content = template_path.read_text(encoding="utf-8").replace("{hostname}", config.public_hostname)
        caddyfile_path.write_text(content, encoding="utf-8")
    elif not caddyfile_path.is_file():
        raise RuntimeError(f"Caddyfile 템플릿을 찾을 수 없습니다: {template_path}")

    # 4. Config syntax validation with --envfile
    try:
        val_check = subprocess.run(
            [str(caddy_bin), "validate", "--config", str(caddyfile_path), "--envfile", str(env_path)],
            capture_output=True,
            text=True
        )
        if val_check.returncode != 0:
            raise RuntimeError(f"Caddyfile 유효성 검증 실패:\n{val_check.stderr or val_check.stdout}")
    except subprocess.SubprocessError as exc:
        raise RuntimeError(f"Caddy 설정 유효성 검증 실행 실패: {exc}") from exc

    # 5. Port availability checks
    if is_port_in_use(443):
        raise RuntimeError("HTTPS 포트 443이 이미 다른 프로세스에 의해 사용 중입니다.")
    if is_port_in_use(8000, "127.0.0.1"):
        raise RuntimeError("백엔드 포트 8000 (127.0.0.1)이 이미 사용 중입니다.")
    if is_port_in_use(80):
        print("⚠️ 경고: 포트 80이 이미 사용 중입니다. HTTP -> HTTPS 자동 리다이렉트가 제한될 수 있습니다.")

    return caddyfile_path, env_path

def first_run(config_path: Path) -> RoomConfig:
    from app.database import configure_storage, create_user, init_db
    print("\nBambooChat 최초 설정")
    print("설정 파일에는 비밀번호 원문이 저장되지 않습니다.\n")
    room_name = prompt("채팅방 이름", "인텔7기 대나무숲")
    data_dir = Path(prompt("데이터 저장 폴더", str(Path.home() / "BambooChatData"))).expanduser().resolve()

    print("\n운영 모드 선택:")
    print("  1: HTTPS (권장 - chat.seanchoi.space / Caddy 역방향 프록시)")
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
                                help="HTTPS 보안 모드로 서버를 시작합니다 (Caddy 프록시 및 포트 443 필수).")
    transport_group.add_argument("--http-lan", action="store_true",
                                help="암호화되지 않은 HTTP LAN 모드로 서버를 시작합니다.")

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

    caddy_proc: Optional[subprocess.Popen] = None

    if selected_mode == "https":
        caddy_bin = find_caddy_binary(config)
        if not caddy_bin:
            print("\n❌ HTTPS를 시작하지 못했습니다: Caddy 실행 파일을 찾을 수 없습니다.")
            print("  - Caddy를 PATH에 설치하거나 'caddy/bin/caddy.exe'에 배치하세요.")
            print("  - 암호화되지 않은 LAN 모드가 필요한 경우 --http-lan을 명시적으로 사용하세요.\n")
            sys.exit(1)

        try:
            caddyfile_path, env_path = validate_caddy_environment(caddy_bin, config)
        except Exception as exc:
            print(f"\n❌ HTTPS를 시작하지 못했습니다: {exc}")
            print("  - 암호화되지 않은 LAN 모드가 필요한 경우 --http-lan을 명시적으로 사용하세요.\n")
            sys.exit(1)

        print("\n===========================================================")
        print(f"BambooChat 서버 시작 [{config.server_name} · 🔒 HTTPS 보안 모드]")
        print(f"클라이언트 접속 주소: https://{config.public_hostname}")
        print("백엔드 바인드: 127.0.0.1:8000 (루프백 전용)")
        print(f"리버스 프록시: Caddy ({caddy_bin})")
        print(f"데이터 저장: {config.data_path}")
        print("===========================================================\n")

        # Start Caddy as managed child process
        try:
            caddy_proc = subprocess.Popen(
                [str(caddy_bin), "run", "--config", str(caddyfile_path), "--envfile", str(env_path)]
            )
            # Bounded readiness check for Caddy
            ready = False
            start_time = time.monotonic()
            while time.monotonic() - start_time < 5.0:
                if caddy_proc.poll() is not None:
                    print(f"❌ Caddy 프로세스가 즉시 종료되었습니다 (종료 코드: {caddy_proc.returncode}).")
                    sys.exit(1)
                try:
                    with socket.create_connection(("127.0.0.1", 2019), timeout=0.2):
                        ready = True
                        break
                except OSError:
                    time.sleep(0.3)

            if not ready and caddy_proc.poll() is not None:
                print(f"❌ Caddy 프로세스가 시작되지 못했습니다 (종료 코드: {caddy_proc.returncode}).")
                sys.exit(1)
        except Exception as exc:
            print(f"❌ Caddy 실행 실패: {exc}")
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
            if caddy_proc and caddy_proc.poll() is None:
                print("\nCaddy 역방향 프록시를 종료합니다...")
                caddy_proc.terminate()
                try:
                    caddy_proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    caddy_proc.kill()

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
