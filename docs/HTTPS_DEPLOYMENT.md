# BambooChat Reversible LAN HTTPS Deployment Guide (with Traefik)

이 문서는 BambooChat을 교실/연구실 사설 LAN 환경에서 **HTTPS (`https://chat.seanchoi.space`)**로 안전하게 배포하고, 필요 시 언제든지 **HTTP LAN (`--http-lan`)**으로 무손실 롤백하는 방법을 설명합니다.

---

## 1. 아키텍처 개요

### HTTPS 모드 (`python run.py --https`)
```text
클라이언트 (교실 PC / 모바일)
  │
  ├─> https://chat.seanchoi.space:443 (Let's Encrypt / ZeroSSL via Vercel DNS-01)
  │     └─ Traefik 역방향 프록시 (포트 443 & 포트 80 리다이렉트)
  │           └─ X-Forwarded-For / X-Forwarded-Proto 전달 (루프백 한정 신뢰)
  │
  └─> http://127.0.0.1:8000 (BambooChat FastAPI/Uvicorn - 루프백 전용 바인드)
```

### HTTP 롤백 모드 (`python run.py --http-lan`)
```text
클라이언트 (교실 PC)
  │
  └─> http://192.168.x.x:8000 (BambooChat 직접 바인드 · Traefik 불필요)
```

---

## 2. 사전 준비 (Prerequisites)

### 1) Vercel Personal Access Token 발급
1. [Vercel Dashboard](https://vercel.com/account/tokens)에서 새 Personal Access Token을 생성합니다. (AI Gateway 키가 아닌 도메인 DNS 권한이 있는 Personal Token이어야 합니다.)
2. 프로젝트 루트의 `.env.example`을 복사하여 `.env` 파일을 생성하고 토큰을 입력합니다:
   ```bash
   cp .env.example .env
   ```
   `.env` 내용:
   ```env
   VERCEL_API_TOKEN=your_vercel_personal_access_token_here
   ```
   *(주의: `.env` 파일과 `traefik/data/acme.json` 인증서는 `.gitignore`에 등록되어 저장소에 커밋되지 않습니다.)*

### 2) 표준 Traefik Windows amd64 바이너리 다운로드
Traefik 표준 바이너리는 Lego의 Vercel DNS-01 프로바이더를 기본 내장하고 있으므로 커스텀 빌드나 Go 설치가 전혀 필요하지 않습니다.

1. [Traefik 공식 Releases](https://github.com/traefik/traefik/releases)에서 `traefik_v*_windows_amd64.zip`을 다운로드합니다.
2. 압축을 풀어 `traefik.exe`를 `traefik/bin/traefik.exe`에 배치하거나 시스템 `PATH`에 등록합니다.
3. 버전 확인:
   ```powershell
   traefik version
   ```

### 3) Vercel DNS 도메인 A 레코드 설정
- Vercel DNS 설정에서 `chat.seanchoi.space` A 레코드가 BambooChat 서버가 실행 중인 현재 교실 LAN IP (예: `192.168.3.133`)를 가리키도록 설정합니다 (TTL: 60 권장).
- Traefik은 DNS-01 챌린지 시 `_acme-challenge.chat.seanchoi.space` TXT 레코드만 임시로 생성/삭제하며, A 레코드는 변경하지 않습니다.

### 4) Windows 방화벽 설정 (관리자 PowerShell)
개인(Private) 네트워크 프로필에서 인바운드 443 및 80 포트를 개방합니다:
```powershell
# PowerShell 관리자 권한 실행
.\scripts\configure_firewall.ps1 -Action Enable
```

---

## 3. 서버 실행 및 검증

### HTTPS 모드로 실행:
```bash
python run.py --https
```
`run.py`는 자동으로 Traefik 설정(`traefik/dynamic.yml`)에 호스트명을 반영하고, Traefik을 관리형 자식 프로세스로 실행한 후 Uvicorn을 `127.0.0.1:8000`에 바인드합니다.

### 검증 체크리스트 (2번 클라이언트 PC에서 테스트):
1. 웹 브라우저에서 `https://chat.seanchoi.space` 접속
2. 브라우저 주소창에 유효한 자물쇠(SSL 인증서) 표시 확인
3. `http://chat.seanchoi.space` 접속 시 `https://`로 자동 리다이렉트 확인
4. 로그인 후 개발자 도구 Application 탭에서 `bamboochat_session` 쿠키에 `Secure` 속성이 적용되었는지 확인
5. 관리자 페이지(`⚙️ 관리자`)에서 클라이언트의 실제 IP가 기록되는지 확인
6. 실시간 메시지 전송, 리액션(Reactions), 고정 메시지(Pins), 파일 업로드가 WSS(`wss://`)를 통해 정상 동작하는지 확인
7. 외부에서 `http://192.168.3.133:8000`으로의 직접 백엔드 접속이 차단되는지 확인

---

## 4. 교실/네트워크 이동 시 절차 (Moving Classroom)

다른 교실이나 새 IP 대역으로 이동할 때:
1. 표준 `traefik.exe` 바이너리는 재빌드할 필요 없이 그대로 재사용합니다.
2. Vercel Dashboard에서 `chat.seanchoi.space` A 레코드의 IP만 새 교실의 LAN IP로 변경합니다.
3. 발급된 인증서는 `traefik/data/acme.json`에 영구 보관되므로 도메인이 동일하면 즉시 재인증 없이 구동됩니다.

---

## 5. HTTP LAN 무손실 롤백 절차 (Rollback)

DNS 장애, 토큰 문제, 또는 오프라인 격리 환경 운영 시 언제든지 기존 데이터 손실 없이 즉시 평문 HTTP LAN 모드로 전환할 수 있습니다.

### 롤백 단계:
1. 실행 중인 BambooChat 프로세스를 중단 (`Ctrl + C`)
2. 명시적 HTTP LAN 플래그로 서버 실행:
   ```bash
   python run.py --http-lan
   ```
3. 브라우저에서 `http://192.168.3.133:8000` 접속
4. 상단에 `⚠️ HTTP LAN · 암호화되지 않음 · 민감정보 공유 금지` 경고 문구가 정상 표시되는지 확인
5. 기존의 `chat.db` 데이터, 업로드 파일, 계정 정보가 100% 온전하게 유지됨을 확인

*(참고: HTTPS와 HTTP는 서로 다른 오리진(Origin)이므로 클라이언트는 새 브라우저 탭에서 다시 로그인해야 할 수 있습니다.)*

---

## 6. 문제 해결 (Troubleshooting)

- **`포트 443이 이미 다른 프로세스에 의해 사용 중입니다.`**:
  IIS 또는 다른 웹서버가 443 포트를 점유하고 있는지 확인하세요 (`netstat -ano | findstr :443`).
- **`유효한 VERCEL_API_TOKEN이 필요합니다.`**:
  `.env` 파일에 유효한 Vercel Personal Access Token이 입력되어 있는지 확인하세요.
- **`HTTPS를 시작하지 못했습니다...` 에러 발생 시**:
  BambooChat은 보안을 위해 자동으로 HTTP로 다운그레이드하지 않습니다. 임시 운영이 급할 경우 `python run.py --http-lan`을 직접 지정하세요.
