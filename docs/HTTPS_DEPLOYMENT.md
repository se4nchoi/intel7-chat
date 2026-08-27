# BambooChat Reversible LAN HTTPS Deployment Guide

이 문서는 BambooChat을 교실/연구실 사설 LAN 환경에서 **HTTPS (`https://chat.seanchoi.space`)**로 안전하게 배포하고, 필요 시 언제든지 **HTTP LAN (`--http-lan`)**으로 무손실 롤백하는 방법을 설명합니다.

---

## 1. 아키텍처 개요

### HTTPS 모드 (`python run.py --https`)
```text
클라이언트 (교실 PC / 모바일)
  │
  ├─> https://chat.seanchoi.space:443 (Let's Encrypt / ZeroSSL via Vercel DNS-01)
  │     └─ Caddy 역방향 프록시 (포트 443 & 포트 80 리다이렉트)
  │           └─ X-Forwarded-For / X-Forwarded-Proto 전달 (루프백 한정 신뢰)
  │
  └─> http://127.0.0.1:8000 (BambooChat FastAPI/Uvicorn - 루프백 전용 바인드)
```

### HTTP 롤백 모드 (`python run.py --http-lan`)
```text
클라이언트 (교실 PC)
  │
  └─> http://192.168.x.x:8000 (BambooChat 직접 바인드 · Caddy 불필요)
```

---

## 2. 사전 준비 (Prerequisites)

### 1) Vercel API Token 발급
1. [Vercel Dashboard](https://vercel.com/account/tokens)에 접속하여 새 API Token을 생성합니다.
2. 프로젝트 루트의 `.env.example`을 복사하여 `.env` 파일을 생성하고 토큰을 입력합니다:
   ```bash
   cp .env.example .env
   ```
   `.env` 내용:
   ```env
   VERCEL_API_TOKEN=your_actual_vercel_token_here
   ```
   *(주의: `.env` 파일과 인증서 개인키는 `.gitignore`에 등록되어 저장소에 커밋되지 않습니다.)*

### 2) Vercel DNS 모듈이 포함된 Caddy 바이너리 준비
표준 Caddy 바이너리에는 Vercel DNS-01 모듈이 포함되어 있지 않으므로, `xcaddy` 또는 [Caddy 다운로드 페이지](https://caddyserver.com/download)에서 `github.com/caddy-dns/vercel` 플러그인을 포함하여 빌드/다운로드합니다.

**xcaddy 빌드 명령:**
```bash
xcaddy build --with github.com/caddy-dns/vercel
```
생성된 `caddy.exe`를 PATH에 등록하거나 프로젝트의 `caddy/bin/caddy.exe` 경로에 배치합니다.

**모듈 확인:**
```bash
caddy list-modules
```
출력 목록에 `dns.providers.vercel`이 나타나는지 확인합니다.

### 3) Windows 방화벽 설정 (관리자 PowerShell)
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
`run.py`는 자동으로 Caddy 설정(`caddy/Caddyfile`) 및 모듈/포트 가용성을 검증한 후 Caddy를 자식 프로세스로 실행하고 Uvicorn을 `127.0.0.1:8000`에 바인드합니다.

### 검증 체크리스트 (2번 클라이언트 PC에서 테스트):
1. 웹 브라우저에서 `https://chat.seanchoi.space` 접속
2. 브라우저 주소창에 유효한 자물쇠(SSL 인증서) 표시 확인
3. `http://chat.seanchoi.space` 접속 시 `https://`로 자동 리다이렉트 확인
4. 로그인 후 개발자 도구 Application 탭에서 `session` 쿠키에 `Secure` 속성이 적용되었는지 확인
5. 관리자 페이지(`⚙️ 관리자`)에서 클라이언트의 실제 IP가 기록되는지 확인
6. 실시간 메시지 전송, 리액션(Reactions), 고정 메시지(Pins), 파일 업로드가 WSS(`wss://`)를 통해 정상 동작하는지 확인
7. 외부에서 `http://192.168.3.133:8000`으로의 직접 백엔드 접속이 차단되는지 확인

---

## 4. HTTP LAN 무손실 롤백 절차 (Rollback)

만약 DNS 장애, 인증서 만료, 또는 Caddy 프록시 문제 발생 시 기존 데이터 손실 없이 즉시 평문 HTTP LAN 모드로 전환할 수 있습니다.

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

## 5. 문제 해결 (Troubleshooting)

- **`포트 443이 이미 다른 프로세스에 의해 사용 중입니다.`**:
  IIS 또는 다른 웹서버가 443 포트를 점유하고 있는지 확인하세요 (`netstat -ano | findstr :443`).
- **`Caddy에 'dns.providers.vercel' 모듈이 포함되어 있지 않습니다.`**:
  표준 caddy 대신 `github.com/caddy-dns/vercel`이 포함된 커스텀 caddy 바이너리를 사용하세요.
- **`HTTPS를 시작하지 못했습니다...` 에러 발생 시**:
  BambooChat은 보안을 위해 자동으로 HTTP로 다운그레이드하지 않습니다. 임시 운영이 급할 경우 `python run.py --http-lan`을 직접 지정하세요.
