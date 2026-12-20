# 저장소 거버넌스 최소 설정 가이드 (오너용 2분 체크리스트)

이 문서는 저장소 오너(`aieeiee`)가 GitHub 웹 UI에서 **2분 안에 클릭만으로** 적용할 수 있는 최소 설정 체크리스트입니다.
1인 메인테이너 + AI 에이전트 팀 + 외부 컨트리뷰터 조합에서 **실수는 막되 개발 속도는 떨어뜨리지 않는 선**만 담았습니다.

---

## ① 머지 후 브랜치 자동 정리 & Squash 머지

경로: **`Settings → General → Pull Requests`**

- [ ] **Automatically delete head branches** 체크 (켜기)
  - PR 머지 시 작업 브랜치를 자동 삭제합니다. (이미 머지된 브랜치가 쌓이는 현상 해소 — 기존 머지 완료 브랜치들도 `Branches` 탭에서 한 번 정리하면 깔끔합니다.)
- [ ] **Allow squash merging** 켜기 (권장)
  - 여러 실험 커밋이 섞인 PR도 `main`에는 깔끔한 1커밋으로 합쳐져 롤백과 변경 이력 추적이 쉬워집니다.

---

## ② `main` 브랜치 보호 Ruleset (셀프 승인 함정 회피)

경로: **`Settings → Rules → Rulesets → New ruleset → New branch ruleset`**

- **Ruleset Name**: `protect-main`
- **Enforcement status**: `Active`
- **Target branches**: `Include default branch` (`main`)
- **Rules**에서 아래 항목만 켭니다:
  - [ ] **Restrict deletions** (브랜치 삭제 차단)
  - [ ] **Block force pushes** (강제 푸시 차단)
  - [ ] **Require status checks to pass**
    - PR #11 CI 워크플로우(`.github/workflows/ci.yml`) 머지 후 체크 추가:
      - `test` (`Python 3.10`, `Python 3.12`, `Python 3.13` 중 최소 1개 또는 전체)
      - `docker` (`Docker build & runtime smoke`)

> **⚠️ 1인 메인테이너 셀프 승인 함정 회피 팁**
> GitHub은 **PR 작성자 본인의 Approve를 허용하지 않습니다.**
> `Require a pull request before merging`을 켤 때 `Required approvals`를 `1` 이상으로 두고 예외를 안 넣으면, 오너 본인이 올린 PR도 머지하지 못하는 데드락에 걸립니다.
> - **권장 A:** `Required approvals`를 **`0`**으로 두어 CI 통과만 강제합니다.
> - **권장 B:** 승인 수 `1`을 쓰고 싶다면 반드시 상단 **Bypass list**에 **`Repository admin`**을 추가하세요.

---

## ③ Discussions & 보안 비공개 제보 켜기

경로: **`Settings → General → Features`**

- [ ] **Discussions** 체크 (켜기, 권장)
  - 사용법 질문, 외부 감사 의견, 막연한 아이디어는 **Discussions**로 분리하고, **Issues**에는 실제 작업 단위(버그·기능)만 남깁니다.

경로: **`Settings → Code security` (또는 `Security → Code security and analysis`)**

- [ ] **Private vulnerability reporting** 켜기 (권장)
  - [SECURITY.md](../SECURITY.md)의 비공개 취약점 제보 경로가 저장소 `Security` 탭에서 바로 동작합니다.

---

## ④ (선택) 라벨 정리 팁

경로: **`Issues → Labels`**

- GitHub 기본 라벨(`bug`, `enhancement`, `documentation`, `good first issue`)만 그대로 써도 충분합니다.
- 에이전트가 참여한 PR/이슈만 따로 보고 싶다면 **`ai-assisted`** 라벨 **1개만** 추가해 두는 정도가 가장 관리하기 쉽습니다.
