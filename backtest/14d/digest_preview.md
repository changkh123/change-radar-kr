# 체인지레이더 KR — 2026-12-29 (화) 다이제스트

> 후보 22건 중 5건 선별 · 생성 2026-12-29 22:03 KST · 규칙 필터 프리뷰(LLM 키 없음)

## P1 · 브레이킹·디프리케이션 — Together AI Changelog

**Fine-tuning files are deleted after 90 days without use**

- 감지 신호: 브레이킹 — 'are deleted' 등
- 원문 발췌: Fine-tuning files are deleted after 90 days without use Fine-tuning and calibration files are now deleted 90 days after they were last used. A file counts as used when it…
- 출처 Together AI Changelog · 공지일 2026-12-29 · 규칙 점수 7
- **실무 영향**: 이 변경이 적용되는 시점부터 기존 코드·워크플로의 동작이 달라집니다. 해당 기능·모델·엔드포인트를 호출하는 경로가 있으면 영향을 받습니다.
- **지금 할 일**: 원문에서 대상 범위와 시행일을 확인하고, 영향받는 호출·설정을 찾아 수정한 뒤 회귀 테스트하세요.
- 원문: <https://docs.together.ai/docs/changelog#december-28-2026>

## P1 · 브레이킹·디프리케이션 — Anthropic Release Notes

**Claude Enterprise cost and usage reports can now have null in model, product, and context_window.**

- 감지 신호: 브레이킹 — 'update your integration' 등
- 원문 발췌: Claude Enterprise cost and usage reports can now have null in model, product, and context_window. This applies to data from November 1, 2026 (UTC), in the Usage and Cost …
- 출처 Anthropic Release Notes · 공지일 2026-12-22 · 규칙 점수 7
- **실무 영향**: 이 변경이 적용되는 시점부터 기존 코드·워크플로의 동작이 달라집니다. 해당 기능·모델·엔드포인트를 호출하는 경로가 있으면 영향을 받습니다.
- **지금 할 일**: 원문에서 대상 범위와 시행일을 확인하고, 영향받는 호출·설정을 찾아 수정한 뒤 회귀 테스트하세요.
- 원문: <https://platform.claude.com/docs/en/release-notes/overview#analytics-api-rows-without-model-or-product>

## P1 · 브레이킹·디프리케이션 — OpenAI API Deprecations · ⏳ 2027-01-06 (D-8)

**OpenAI: tts-1, tts-1-hd, gpt-4o-mini-tts, 2027-01-06 셧다운 (권장 대체 gpt-realtime-2.1-mini)**

- 셧다운일 2027-01-06 · D-8 (오늘 2026-12-29)
- 대상 모델 5개: tts-1, tts-1-hd, gpt-4o-mini-tts, gpt-4o-mini-tts-2025-03-20, gpt-4o-mini-tts-2025-12-15
- 권장 대체: gpt-realtime-2.1-mini · 공지일 2026-10-01 · 상태 Deprecated
- **실무 영향**: 이 모델 ID를 코드·설정에 하드코딩한 서비스는 2027-01-06부터 호출이 실패합니다. 폴백이 없으면 장애로 이어집니다. 이미 D-8입니다.
- **지금 할 일**: GET /v1/models로 shutdown_date를 확인하고 기본 모델을 gpt-realtime-2.1-mini로 바꾼 뒤 회귀 테스트하세요.
- 원문: <https://developers.openai.com/api/docs/deprecations#2026-10-01-text-to-speech-models>

## P1 · 브레이킹·디프리케이션 — OpenAI API Deprecations · ⏳ 2027-01-11 (D-13)

**OpenAI: GPT-5.2, GPT-5.4, and GPT-5.4 mini with EU data residency …, 2027-01-11 셧다운**

- 셧다운일 2027-01-11 · D-13 (오늘 2026-12-29)
- 대상 기능·엔드포인트: GPT-5.2, GPT-5.4, and GPT-5.4 mini with EU data residency and service_tier: fast or priority
- 권장 대체: The same models with EU data residency and Standard processing (service_tier: default), 또는 the GPT-6… · 공지일 2026-11-18 · 상태 Deprecated
- **실무 영향**: 이 기능·엔드포인트·조건을 쓰는 코드는 2027-01-11부터 호출이 실패하거나 동작이 달라집니다. 권장 대체안으로 옮기지 않으면 장애로 이어집니다. 이미 D-13입니다.
- **지금 할 일**: 이 기능·엔드포인트·조건을 쓰는 코드를 찾아 원문의 권장 대체안으로 전환하고 회귀 테스트하세요.
- 원문: <https://developers.openai.com/api/docs/deprecations>

## P1 · 브레이킹·디프리케이션 — OpenAI API Deprecations · ⏳ 2027-01-14 (D-16)

**OpenAI: gpt-4o, gpt-4o-mini, gpt-4.1 외 1개 계열, 2027-01-14 셧다운 (권장 대체 gpt-6-luna)**

- 셧다운일 2027-01-14 · D-16 (오늘 2026-12-29)
- 대상 모델 9개: gpt-4o, gpt-4o-2024-08-06, gpt-4o-2024-11-20, gpt-4o-mini, gpt-4o-mini-2024-07-18, gpt-4.1 …
- 권장 대체: gpt-6-luna · 공지일 2026-10-14 · 상태 Deprecated
- **실무 영향**: 이 모델 ID를 코드·설정에 하드코딩한 서비스는 2027-01-14부터 호출이 실패합니다. 폴백이 없으면 장애로 이어집니다.
- **지금 할 일**: GET /v1/models로 shutdown_date를 확인하고 기본 모델을 gpt-6-luna로 바꾼 뒤 회귀 테스트하세요.
- 원문: <https://developers.openai.com/api/docs/deprecations#2026-10-14-gpt-4-series-model-deprecations>
