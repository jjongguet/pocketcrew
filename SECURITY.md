# 보안 정책 (Security Policy)

## 취약점 신고
보안 취약점을 발견하면 **공개 이슈에 올리지 마세요.** 공개되면 고치기 전에 악용될 수 있어요.

대신 아래 경로로 비공개로 알려주세요.
- GitHub 저장소의 **Security → Report a vulnerability** (비공개 신고):
  https://github.com/aieeiee/pocketcrew/security/advisories/new
- 그 경로를 쓸 수 없으면, 컨트리뷰터 초대 폼(https://node.aiee.app/form/pocketcrew-invite)은
  권한 신청용이니 취약점 세부 내용은 적지 말고 "비공개로 연락할 경로가
  필요하다"는 요청만 남겨 주세요. 메인테이너가 비공개 연락 경로를
  안내하면 그쪽으로 세부 내용을 보내주세요.

신고할 때 알려주시면 좋아요.
- 어떤 부분에서, 어떻게 재현되는지
- 영향 범위 (어떤 데이터·권한이 위험한지)
- 가능하면 수정 아이디어

## 대응
- 신고 후 7일 안에 접수 확인을 해요.
- 수정이 배포된 뒤에야 내용을 공개해요. 공개 노트에 신고자를
  표기해요(원하시면 익명).
- 토큰·비밀번호가 유출된 경우, 해당 토큰은 즉시 폐기·회전해 주세요.

## 지원 범위
최신 `main` 브랜치만 보안 수정을 받아요. 오래된 버전은 업데이트해 주세요.

---

## English summary

Do not report vulnerabilities in public issues. Use GitHub's private vulnerability reporting (Security tab) or contact the maintainers privately. We fix first, disclose after, and credit reporters who wish to be named. Only the latest `main` receives security fixes.

