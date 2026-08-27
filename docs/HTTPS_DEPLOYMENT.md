# BambooChat Reversible LAN HTTPS Deployment Guide (with Traefik)

> [!NOTE]
> **현재 운영 상태 안내 (Current Operating Status)**
> - **기본/현재 교실 운영 모드**: `python run.py --http-lan` (안정적인 사설 LAN 평문 통신)
> - **HTTPS / Traefik 모드**: 기술적으로 완전 구현되어 보존되어 있으나, 현재 **보류(Deferred)** 상태입니다.
> - **알려진 환경 제약**: 일부 교실/연구실 사설망 환경에서 외부 DNS(포트 53) 직접 질의가 차단/타임아웃되어 DNS-01 검증 대기가 길어질 수 있습니다.
> - **향후 재검증 시 주의사항**:
>   1. 프로덕션 인증서 발급 실패/재시도로 인한 Let's Encrypt Rate Limit을 방지하기 위해, 반드시 `--acme-staging`으로 먼저 검증하세요. (Staging 인증서는 브라우저에서 신뢰되지 않는 가짜 인증서(Fake LE)로 표시되는 것이 정상입니다.)
>   2. 기존 데이터베이스(`chat.db`)와 업로드 파일은 HTTPS와 HTTP LAN 모드 간에 100% 동일하게 공유되므로, HTTP 롤백 시 데이터를 복제하거나 마이그레이션할 필요가 전혀 없습니다.

---

## 1. 아키텍처 개요

### HTTPS 모드 (`python run.py --https`)
```text
클라이언트 (교실 PC / 모바일)
  │
  ├─> https://chat.seanchoi.space:443 (Let's Encrypt via Vercel DNS-01)
  │     └─ Traefik 역방향 프록시 (포트 443 & 포트 80 HTTP 리다이렉트)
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

### 1) Vercel Personal Access Token 및 Team ID 설정
1. [Vercel Dashboard](https://vercel.com/account/tokens)에서 새 Personal Access Token을 생성합니다. (도메인 DNS 권한이 있는 Personal Access Token이어야 합니다.)
2. (선택사항) 도메인이 개인 계정이 아닌 **Vercel Team**에 속해 있는 경우, Team ID를 확인합니다:
   - **위치**: Vercel Dashboard $\to$ **Team Settings** $\to$ **General** $\to$ **Team ID** (형식: `team_...`)
3. 프로젝트 루트의 `.env.example`을 복사하여 `.env` 파일을 생성하고 인증 정보를 입력합니다:
   ```bash
   cp .env.example .env
   ```
   `.env` 내용:
   ```env
   VERCEL_API_TOKEN=your_vercel_personal_access_token_here
   # Vercel Team 소유 도메인인 경우에만 지정 (개인 계정은 생략 가능)
   VERCEL_TEAM_ID=team_xxx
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

## 3. 서버 실행 및 단계별 검증

### 1단계: Staging CA로 안전하게 사전 테스트 (`--acme-staging`)
Let's Encrypt Production Rate Limit을 피하기 위해 최초 검증 시에는 Staging 엔드포인트를 사용합니다:
```bash
python run.py --https --acme-staging
```
- 브라우저에서 인증서 발급(Fake LE Intermediate) 및 DNS-01 통신 성공 여부를 확인합니다.

### 2단계: Production HTTPS 모드로 운영 실행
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

## 4. 교실/네트워크 이동 및 인증서 취급 (Classroom Migration)

### 1) 전체 포터블 폴더 복사 이동 시
- 프로젝트 전체 디렉터리(`data/`, `traefik/data/acme.json` 포함)를 그대로 복사하여 이동한 경우:
  - 기존 발급된 인증서가 `traefik/data/acme.json`에 보존되어 있으므로 새 교실에서도 재발급 대기 없이 즉시 기동됩니다.
  - Vercel Dashboard에서 `chat.seanchoi.space` A 레코드의 IP만 새 교실의 LAN IP로 변경하면 됩니다.

### 2) 새 환경에서 신규 Git Clone / Setup 시
- `traefik/data/acme.json` 및 `.env`는 Git ignore 대상이므로 새 clone에는 존재하지 않습니다.
- 새 환경에서는 `.env`에 `VERCEL_API_TOKEN`을 입력하고 `python run.py --https`를 실행하면 Traefik이 Vercel DNS-01을 통해 인증서를 자동으로 새로 발급받습니다.

### 3) 보안 주의사항
- `traefik/data/acme.json`에는 발급된 SSL 인증서의 **Private Key(개인키)**가 평문/JSON으로 저장되어 있습니다. 외부 저장소나 Git에 절대 커밋되지 않도록 안전하게 관리하세요.

---

## 5. HTTP LAN 무손실 롤백 절차 (Rollback)

DNS 장애, 토큰 만료, 또는 오프라인 폐쇄망 환경 운영 시 언제든지 기존 데이터 손실 없이 즉시 평문 HTTP LAN 모드로 전환할 수 있습니다.

### 롤백 단계:
1. 실행 중인 BambooChat 프로세스를 중단 (`Ctrl + C`)
2. 명시적 HTTP LAN 플래그로 서버 실행:
   ```bash
   python run.py --http-lan
   ```
3. 브라우저에서 `http://192.168.3.133:8000` 접속
4. 상단에 `⚠️ HTTP LAN · 암호화되지 않음 · 민감정보 공유 금지` 경고 문구가 정상 표시되는지 확인
5. 기존의 `chat.db` 데이터, 업로드 파일, 계정 정보가 100% 온전하게 유지됨을 확인

---

## 6. 문제 해결 (Troubleshooting)

- **`포트 443/80이 이미 다른 프로세스에 의해 사용 중입니다.`**:
  IIS 또는 다른 웹서버가 포트를 점유하고 있는지 확인하세요 (`netstat -ano | findstr :443` 또는 `:80`).
- **`Traefik이 제한 시간(5초) 내에 포트 443을 개방하지 못했습니다.`**:
  Traefik 프로세스 구동 권한 또는 포트 바인딩 충돌을 확인하세요.
- **`DNS-01 챌린지 전파 지연 (외부 DNS 53 포트 차단 환경)`**:
  교실이나 연구실 사설망에서 외부 DNS 포트(`53`)로의 직접 아웃바운드 UDP/TCP 통신이 차단된 경우, Traefik 설정 템플릿에 `delayBeforeCheck: 60s`가 기본 설정되어 있어 Vercel TXT 레코드 생성 후 60초 대기 후 ACME 검증을 진행합니다.
  - 인증서 발급 테스트 시에는 반드시 `python run.py --https --acme-staging`으로 먼저 검증하여 Let's Encrypt Production Rate Limit을 방지하세요.
- **`HTTPS를 시작하지 못했습니다...` 에러 발생 시**:
  BambooChat은 보안을 위해 자동으로 HTTP로 다운그레이드하지 않습니다. 임시 운영이 급할 경우 `python run.py --http-lan`을 직접 지정하세요.
