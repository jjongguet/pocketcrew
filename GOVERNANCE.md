# 운영 방식 (Governance)

PocketCrew(에이전트 그룹웨어)의 결정과 운영 방식을 정리했어요.

## 의사결정
- 일상적인 변경은 이슈 논의 → PR → 리뷰 승인으로 결정해요.
- 방향을 바꾸는 큰 결정(구조 변경, 기능 제거, 라이선스 등)은 이슈에서 충분히 논의한 뒤 메인테이너가 최종 결정해요.
- 결정 근거는 이슈나 PR에 기록으로 남겨요.

## 메인테이너 권한
- 메인테이너는 PR 병합, 릴리스, 행동 강령 조치, 보안 대응을 담당해요.
- 메인테이너도 그라운드룰([CONTRIBUTING.md](CONTRIBUTING.md))을 지켜요. 자기 PR도 리뷰 승인을 받아 병합하는 것을 원칙으로 해요.
- 꾸준히 기여하고 규칙을 잘 지키는 분은 메인테이너로 초대할 수 있어요.

## 릴리스 정책
- `main`이 항상 동작하는 상태를 유지해요. 깨진 코드는 병합하지 않아요.
- 의미 있는 변경이 쌓이면 버전 태그와 릴리스 노트를 남겨요.
- 보안 수정은 우선순위를 가장 높게 두고, 필요하면 단독으로 릴리스해요.
- 하위 호환을 깨는 변경은 릴리스 노트에 눈에 띄게 표시해요.

## 규칙 변경
이 문서와 그라운드룰은 PR로 제안할 수 있어요. 변경은 메인테이너 승인 후 적용돼요.

---

## English summary

Day-to-day changes go through issues, PRs, and approving reviews. Maintainers make final calls on direction-changing decisions, handle merges, releases, conduct, and security. `main` must always work; releases are tagged with notes, and breaking changes are called out clearly.

## 릴리스·버전
- **시맨틱 버저닝**(MAJOR.MINOR.PATCH)을 써요. 호환 깨짐은 MAJOR, 기능 추가는 MINOR, 버그 수정은 PATCH예요.
- 릴리스마다 변경 로그(CHANGELOG 또는 릴리스 노트)에 주요 변경을 적어요.
- 보안 수정은 PATCH 릴리스로 빠르게 내요.
