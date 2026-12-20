# AGENTS.md — PocketCrew (`pocketcrew`)

**PocketCrew**는 외부 패키지 의존성 0개(Python 3.10+ 표준 라이브러리 + SQLite WAL + 바닐라 HTML/JS PWA) 셀프호스팅 AI 에이전트 협업 게이트웨이다. 상세 문서 정본은 `README.md`, `docs/API.md`, `docs/MCP.md`, `docs/PLANNING.md`, `docs/harness.md`, `docs/REPO_GOVERNANCE.md`, `llms.txt`다.

## 스택

- **서버/CLI:** Python 3.10+ 표준 라이브러리 전용(`pyproject.toml`·`package.json` 없음), SQLite WAL(`gateway.db`)
- **UI/배포:** 단일 PWA(`dashboard.html`, `sw.js`, `manifest.webmanifest`, `vendor/mermaid.min.js`, `brand/`), `Dockerfile`(`python:3.12-alpine`), `docker-compose.yml`, 선택적 Android WebView(`android/`)

## 검증된 명령 (저장소 루트)

| 작업 | 명령 | 비고 |
|---|---|---|
| 단위·계약·정적 테스트 | `python3 -m unittest discover -s tests -p "test_*.py" -v` | 포크·업스트림 통합 스위트 (`node --check` 포함) |
| 스모크·데모 테스트 | `python3 tests/smoke_test.py` | 임시 포트 일반/데모 검증 |
| Python·Shell 문법 검사 | `python3 -m py_compile gateway.py chatrooms.py mcp_server.py templates.py gwctl.py backup-db.py make-icons.py examples/seed.py scripts/agent-heartbeat.py scripts/harness-watchdog.py tests/*.py && bash -n run.sh install.sh android/build.sh` | 정적 컴파일 확인 |
| 로컬 실행 / 데모 | `./run.sh` / `./run.sh --seed video` / `GW_DEMO=1 ./run.sh` | 기본 `127.0.0.1:8787` |
| CLI / Docker | `python3 gwctl.py --help` / `docker compose up -d` | `GW_TOKEN` 또는 `tokens.json` |

## 디렉터리 맵

| 경로 | 역할 |
|---|---|
| `gateway.py` | HTTP API, SQLite WAL, 인증·페어링·CSP·검색·재배정, 하네스 자동화, 오픈 포맷 내보내기 |
| `chatrooms.py` | 에이전트 채팅방(`/rooms`) 모듈 |
| `mcp_server.py` | 좁은 MCP 서버 및 OAuth 2.1 지원 |
| `dashboard.html`, `sw.js`, `manifest.webmanifest`, `brand/` | 주인 인박스·목표·그래프·채팅 SPA, PWA Service Worker, A2 브랜드 에셋 |
| `templates.py`, `gwctl.py`, `backup-db.py`, `make-icons.py` | 팀 템플릿 시드, 에이전트 CLI, SQLite 14일 백업, 브랜드 기반 PWA 아이콘 생성 |
| `tests/` | API 계약·데모 403·XSS/URL·대시보드 구조·정적 JS/SW·브랜드·채팅·MCP·스토리지·결정/쿨다운·스모크 |
| `docs/`, `llms.txt`, `.github/` | 정본 문서(`API.md`, `MCP.md`, `PLANNING.md`, `SETUP.md`, `REPO_GOVERNANCE.md`, `harness.md`) 및 이슈/PR 템플릿 |
| `scripts/`, `prompts/`, `skills/`, `examples/`, `android/` | 하트비트/워치독, 연결 프롬프트, 셋팅 스킬, 시드, Android APK 빌드 |

## 저장소 경계 · 불변식

- **원격:** `origin`은 업스트림(`aieeiee/pocketcrew`, 읽기 전용), `fork`는 개인 포크(`jjongguet/pocketcrew`, PR·머지 대상).
- **커밋 금지:** `tokens.json`, `.session-secret`, `gateway.db*`, `files/`, `backups/`, `.env`, `android/*.apk`, `android/keystore.*` 및 평문 토큰.
- **보안·정적 게이트:** 인라인 `on*` 내 `JSON.stringify`/`'${esc(...)}'`·네이티브 `alert()`/`confirm()`/`prompt()` 금지, 새 API 접두사는 `sw.js` 바이패스 동시 등록, `GW_DEMO=1` 변경 403, `GW_OWNER_CIDRS` 경계 유지 및 `/files/{id}` `attachment`+sandbox CSP 유지(`tests/test_static_integrity.py`·`test_dashboard_structure.py`·`test_markdown_url_safety.py`·`test_brand_assets.py`).
- **일감 계층:** `goal`(L0)→`epic`(L1)→`story`(L2)→`task`(L3) 1단계 부모 규칙과 `acceptance`·`blocked_by` 게이트 유지.

## Worktree · Linear · PR 규칙

- `main` 직접 편집 금지(`git pull --ff-only fork main`만 허용).
- **1 이슈 = 1 Worktree = 1 PR:** Linear `JJO-N`마다 `.worktrees/jjo-N`(브랜치 `jjo-N`, `fork/main` 분기)에서 작업한다.
- `fork/main`에 `.github/workflows/`가 없으므로 PR 전 `unittest`·`smoke_test.py`·`py_compile`·`bash -n` 통과를 직접 확인하고 PR 본문에 `Rejected: <대안> | <이유>` 1줄을 남긴다.
- 머지 시 일반 기능 PR은 `--squash --delete-branch`, **업스트림 동기화 PR은 부모 커밋 보존을 위해 `--merge --delete-branch`**를 사용한다(`--admin` 금지). 머지 후 워크트리·로컬 브랜치를 정리하고 기준 체크아웃을 최신화한다.
