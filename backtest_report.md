# 체인지레이더 KR — 라이브 백테스트 리포트

- 실행일: **2026-12-29 (화) 22:03 KST** (환경 시각 기준)
- 환경: Python 3.12.16 · requests 2.34.2 · PyYAML 6.0.3 · lxml 6.1.3 · Linux
- LLM 키: `GEMINI_API_KEY`·`GROQ_API_KEY` **미설정** → 모든 결과는 **규칙 필터 기반 구조화 프리뷰(engine=rule)**. (LLM 경로는 모의 응답 테스트로 별도 검증 — §6)
- Telegram 자격증명: 미설정 · 모든 실행 `--dry-run` → **발송 0건, `state/seen.json` 미변경, `docs/` 미변경** (실행 후 원본 그대로 확인)
- 재현:
  ```bash
  cd change-radar-kr
  python3 run.py --backtest-days 3  --dry-run --out-preview backtest/3d
  python3 run.py --backtest-days 14 --dry-run --out-preview backtest/14d
  python3 run.py --mode urgent --dry-run --out-preview backtest/urgent
  ```
- 원자료: `backtest/3d/` · `backtest/14d/` · `backtest/urgent/` (각 `stats.json`, `preview.json`, `telegram_preview.html/.txt`, `digest_preview.md`)

## 0. 결론 요약

| 실행 | window | HTTP 성공 소스 | 평가 대상 | 규칙 통과 후보 | P0 | 선별 | 발송 |
|---|---|---|---|---|---|---|---|
| `--backtest-days 3 --dry-run` (원본 3일치) | 2026-12-26 ~ 12-29 | **10 / 10 (200)** | 18건 | 8건 | 0 | **4건** | 0 (dry-run) |
| `--backtest-days 14 --dry-run` (보조 14일치) | 2026-12-15 ~ 12-29 | **10 / 10 (200)** | 68건 | 22건 | 0 | **5건** | 0 (dry-run) |
| `--mode urgent --dry-run` (긴급 경로) | 최근 2일 + 디데이 45일 | 10 / 10 | 18건 | 8건 | **0** | 0 | **무발송(무음)** |

- **연말 공백 확인**: 12월 27~29일 사이에 새로 올라온 항목은 Together AI 1건(+ Vercel AI SDK 패치 릴리스 10건, 전부 노이즈)뿐이었다. Anthropic Release Notes 최신은 12-22, OpenAI Changelog 최신은 12-21, Cursor 12-07, OpenRouter 12-03, MCP 2026-07-28. 그래서 **3일치만으로는 빈 다이제스트가 되기 쉽다** → 설계에 넣은 **'디데이 임박(셧다운 45일 이내)' 보강**으로 OpenAI/Anthropic 디프리케이션 표의 임박 항목 7건이 후보에 합류해 3일치 다이제스트가 4건으로 채워졌다.
- 14일치에서는 새로 공지된 브레이킹 변경(예: Together 90일 후 파인튜닝 파일 삭제, Anthropic Analytics API null 필드, OpenAI self-serve fine-tuning API 종료)이 실제로 잡혔고, 신모델·베타·패치 릴리스는 노이즈/약신호로 컷됐다.

## 1. 소스 10개 백테스트 결과 표

> 상태=HTTP 코드 · 파싱=총 파싱 항목 수 · 3일치=공지일이 최근 3일 이내인 항목 수 · 14일치=최근 14일 이내 항목 수 · 디데이=셧다운 45일 이내 구조화 항목 수 · 필터 통과=규칙 통과 후보 수(3일치 run / 14일치 run)

| # | 소스 (id) | 파서 | 상태 | 총 파싱 | 3일치 | 14일치 | 디데이 | 필터 통과 (3d / 14d) | 특이사항 |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Anthropic Release Notes (`anthropic-release-notes`) | rss | 200 | 238 | 0 | 27 | 0 | 0 / **7** | RSS 2.0 · 238 items · 최신 12-22(009:00 GMT). 14일치 27건 중 7건 통과(브레이킹/호환 변경), 20건 약신호 컷(신모델 출시·베타·문서성). 통과 예: Analytics API null 필드(12-22), structured outputs `schema_enforcement_failed`(12-21), TLS P-384 전환(12-18), Plugins API served version(12-18), Managed Agents 샌드박스 호출 거부(12-15), Terraform provider breaking changes(12-15), OTel compaction span 쿼리 변경(12-16) |
| 2 | Anthropic Model Deprecations (`anthropic-model-deprecations`) | html | 200 | 13 | 0 | 0 | 1 | **1 / 1** | HTML 파서: `Model status` 표(28행) + `Deprecation history` h3#YYYY-MM-DD 절 11개 + `API parameter deprecations` 표 1행 = 13항목. `claude-opus-4-5-20251101` 상태 Deprecated · 은퇴 **January 22, 2027** → 디데이 D-24로 후보. (최신 공지일 2026-11-23이라 3·14일 창에는 0건) |
| 3 | OpenAI API Deprecations (`openai-api-deprecations`) | html | 200 | 43 | 0 | 0 | 6 | **6 / 6** | HTML 표 5개 중 Shutdown 표 3개를 `(셧다운일, 공지일)` 그룹으로 묶어 43항목(Upcoming 모델 8그룹·기능 2그룹·Past 33그룹). 디데이 45일 이내 6그룹: **2027-01-06 tts-1·tts-1-hd·gpt-4o-mini-tts 5개 ID → gpt-realtime-2.1-mini**, **01-11 EU data residency + service_tier fast/priority**, **01-14 gpt-4o·gpt-4o-mini·gpt-4.1·gpt-4.1-mini 9개 ID → gpt-6-luna**, 01-20 gpt-realtime·gpt-audio 계열, 02-01 gpt-5.5-cyber-preview, 02-10 gpt-image-2. 모두 P1(D-7 이하이면 P0). 앵커 `#2026-10-14-gpt-4-series-model-deprecations` 추출 확인 |
| 4 | OpenAI API Changelog (`openai-api-changelog`) | html | 200 | 218 | 0 | 4 | 0 | 0 / **1** | HTML(astro-island SSR)에서 월별 섹션 38개·항목 218개 파싱(날짜 배지 'Dec 21' + 유형 Feature/Update/Fix/Announcement + 본문). 14일치 4건 중 **12-15 `Update`/`v1/fine_tuning` "The self-serve fine-tuning API shut down… no longer create jobs"** → P1 통과, 3건(12-21 gpt-6.2-cyber, 12-18 gpt-live-1.2, 12-15 webhook endpoints)은 Feature → 약신호 컷 |
| 5 | OpenRouter Changelog (`openrouter-changelog`) | rss | 200 | 15 | 0 | 0 | 0 | 0 / 0 | RSS 2.0 — 15 items, 최신 2026-12-03 (26일 전) → 최근 창 0건. 파싱은 정상(본문 h2 첫 줄을 제목으로 채택) |
| 6 | Together AI Changelog (`together-changelog`) | rss | 200 | 15 | **1** | 10 | 0 | **1 / 3** | 최신 12-28(pubDate 12-29 10:52 GMT) "Fine-tuning files are deleted after 90 days without use" → 브레이킹 P1(3일치 유일한 신규 통과 항목). 14일치 통과 3건: + 12-18 `Deprecations`(reflection/Beam-1.0-501B-A23B 서버리스 제거 → thinkingmachines/Inkling-2-Small), 12-18 LoRA 잡 merged model 미생성. 7건 약신호 컷(신모델·post-training 기능) |
| 7 | Vercel AI SDK Releases (`vercel-ai-sdk-releases`) | atom | 200 | 10 | 10 | 10 | 0 | 0 / 0 | Atom 10 entries — 전부 2026-12-29 패치 릴리스(`@ai-sdk/*@x.y.z`, "Patch Changes → Updated dependencies") → **10건 모두 노이즈 컷**(release_feed 보일러플레이트 규칙) |
| 8 | Claude Code Releases (`claude-code-releases`) | atom | 200 | 10 | 0 | 10 | 0 | 0 / **4** | Atom 10 entries(v2.1.349~358, 12-17~12-24). 통과 4건(v2.1.354·353·352·349)은 본문에 실제 "Changed (breaking) …" 항목 포함(자기호스팅 러너 등). v2.1.354는 기본 모델이 Opus/Sonnet 5.6으로 교체 + $4/$20 per Mtok. 노이즈 5건(v2.1.357·356·355·351·350 — "Bug fixes and reliability improvements") · 약신호 1건(v2.1.358 — Windows auto mode 개선) |
| 9 | Cursor Changelog (`cursor-changelog`) | rss | 200 | 50 | 0 | 0 | 0 | 0 / 0 | RSS 2.0 — 50 items, 최신 2026-12-07 (22일 전) → 최근 창 0건 |
| 10 | MCP Spec Releases (`mcp-releases`) | atom | 200 | 9 | 0 | 0 | 0 | 0 / 0 | Atom 9 entries, 최신 2026-07-28 스펙 리비전(153일 전) → 최근 창 0건 (저빈도·고중요) |

- 실패/주의 소스: **0건** — 10개 모두 HTTP 200, 파싱 0건 경고 없음, 수집 합계 약 1.5초(소스 간 0.3초 지연 포함 3~7초).
- 보너스 소스 7개(`enabled: false`)는 이번 실행에 포함되지 않음(URL 200만 별도 확인: OpenAI OpenAPI 커밋 Atom·GitHub Changelog RSS·Gemini Changelog/Deprecations HTML·Statuspage JSON 2개·GeekNews RSS).

## 2. 원본 3일치 결과 (`--backtest-days 3 --dry-run`)

- 창: 2026-12-26 ~ 12-29 (KST 날짜 기준) · 평가 대상 18건 → 후보 8건 → **선별 4건**
- 평가 대상 18건 = 3일 창 항목 11건(Together 1 + Vercel AI SDK 10) + 디데이 임박 7건(OpenAI Deprecations 6 + Anthropic Deprecations 1)
- 탈락 10건: Vercel AI SDK 패치 릴리스 10건 전부 `noise`(release boilerplate: "Patch Changes → Updated dependencies")
- 후보 8건 = 3일 창 통과 1건 + 디데이 임박 7건
- **선별 4건** (표시 순서):

| # | 등급 | 소스 | 제목(프리뷰) | 마감 |
|---|---|---|---|---|
| 1 | P1 | Together AI Changelog | Fine-tuning files are deleted after 90 days without use — 90일 미사용 파인튜닝·캘리브레이션 파일 자동 삭제 | — (즉시 적용) |
| 2 | P1 | OpenAI API Deprecations | OpenAI: tts-1, tts-1-hd, gpt-4o-mini-tts, 2027-01-06 셧다운 (권장 대체 gpt-realtime-2.1-mini) — 대상 5개 ID | D-8 |
| 3 | P1 | OpenAI API Deprecations | OpenAI: GPT-5.2·GPT-5.4·GPT-5.4 mini (EU data residency + service_tier fast/priority), 2027-01-11 셧다운 | D-13 |
| 4 | P1 | OpenAI API Deprecations | OpenAI: gpt-4o, gpt-4o-mini, gpt-4.1 외 1개 계열, 2027-01-14 셧다운 (권장 대체 gpt-6-luna) — 9개 ID | D-16 |

> 디데이 임박 상한이 3건이라 3일치 선별은 1(신규) + 3(디데이) = 4건. 나머지 디데이 후보 4건(01-20, 01-22, 02-01, 02-10)은 후보에 남아 다음 실행에서 이어진다.
> `sample_telegram.html`(및 `sample_telegram.txt`)은 아래 §3의 14일치 5건 선별 메시지 원문이다.

## 3. 보조 14일치 결과 (`--backtest-days 14 --dry-run`)

- 창: 2026-12-15 ~ 12-29 · 평가 대상 68건 → 후보 22건 → **선별 5건**
- 탈락 46건: Anthropic RN 약신호 20 · Vercel 노이즈 10 · Together 약신호 7 · Claude Code 노이즈 5 · OpenAI Changelog 약신호 3 · Claude Code 약신호 1. (`below_threshold`(점수 미달) 0건, `confidence < 0.6` 0건 — 규칙 프리뷰 신뢰도는 0.72~0.92)
- **선별 5건**:

| # | 등급 | 소스 | 제목 | 마감 |
|---|---|---|---|---|
| 1 | P1 | Together AI Changelog | Fine-tuning files are deleted after 90 days without use | — |
| 2 | P1 | Anthropic Release Notes | Claude Enterprise cost and usage reports can now have null in model, product, and context_window — "Update your integration to accept these values" | — |
| 3 | P1 | OpenAI API Deprecations | OpenAI: tts-1·tts-1-hd·gpt-4o-mini-tts (5개 ID) → gpt-realtime-2.1-mini | D-8 (2027-01-06) |
| 4 | P1 | OpenAI API Deprecations | OpenAI: GPT-5.2·GPT-5.4·GPT-5.4 mini EU data residency + service_tier fast/priority | D-13 (2027-01-11) |
| 5 | P1 | OpenAI API Deprecations | OpenAI: gpt-4o·gpt-4o-mini·gpt-4.1·gpt-4.1-mini (9개 ID) → gpt-6-luna | D-16 (2027-01-14) |

- 후보 22건 구성(통과분 전체 — 등급 분포: **P0 0 · P1 22 · P2 0 · P3 0**):

| 소스 | 통과 | 항목 |
|---|---|---|
| Anthropic Release Notes | 7 | Analytics API null 필드(12-22) · structured outputs `schema_enforcement_failed`(12-21) · TLS P-384(12-18) · Plugins API served version(12-18) · OTel compaction span(12-16) · Managed Agents 샌드박스 호출 거부(12-15) · Terraform provider breaking changes(12-15) |
| Anthropic Model Deprecations | 1 | claude-opus-4-5-20251101 은퇴 2027-01-22 (D-24) |
| OpenAI API Deprecations | 6 | 01-06 tts(5 ID) · 01-11 EU/priority · 01-14 gpt-4o·4.1(9 ID) · 01-20 realtime/audio 계열 · 02-01 gpt-5.5-cyber-preview · 02-10 gpt-image-2 |
| OpenAI API Changelog | 1 | 12-15 self-serve fine-tuning API shut down (Update · v1/fine_tuning) |
| Together AI Changelog | 3 | 12-28 90일 후 파일 삭제 · 12-18 Model deprecations(Beam-1.0 → Inkling-2-Small) · 12-18 LoRA merged model 미생성 |
| Claude Code Releases | 4 | v2.1.354(Opus/Sonnet 5.6 기본 모델 + Changed (breaking)) · v2.1.353 · v2.1.352 · v2.1.349 — 모두 본문에 "Changed (breaking)" 포함 |

### 3-1. 실제 P0·P1 감지 예시 (원문 대조)

| 감지 | 등급 | 근거(원문 확인) |
|---|---|---|
| OpenAI TTS 3종 + 스냅샷 2종 **2027-01-06** 셧다운 → `gpt-realtime-2.1-mini` | P1 (D-8, 12-30에는 D-7 → P0) | deprecations 표 `Shutdown date Jan 6, 2027` / `Notice date Oct 1, 2026` / 앵커 `#2026-10-01-text-to-speech-models` |
| OpenAI GPT-4o·GPT-4o-mini·GPT-4.1·GPT-4.1-mini **9개 ID 2027-01-14** 셧다운 → `gpt-6-luna` | P1 (D-16) | 표 4행 그룹 → ID 9개로 펼침 · 앵커 `#2026-10-14-gpt-4-series-model-deprecations` |
| Anthropic `claude-opus-4-5-20251101` 은퇴 **2027-01-22** → `claude-opus-5-6` 또는 `claude-opus-5-5` | P1 (D-24) | `Deprecation history` h3 `2026-11-23: Claude Opus 4.5 model` + `Model status` 표(`Deprecated`) 교차 확인 |
| OpenAI self-serve fine-tuning API 종료 | P1 | Changelog 12-15 `Update` · `v1/fine_tuning`: "The self-serve fine-tuning API shut down. You can no longer create jobs…" |
| Together 파인튜닝 파일 90일 미사용 시 삭제 | P1 | Changelog 12-28: "Fine-tuning and calibration files are now deleted 90 days after they were last used" |
| Anthropic Analytics/Cost API null 필드 | P1 | Release notes 12-22: "…can now have null in model, product, and context_window … Update your integration to accept these values" |
| Anthropic TLS P-384 전환 | P1 | Release notes 12-18: "TLS certificates … changing to P-384 keys … The Claude API will require TLS 1.3 in the future" |
| Anthropic structured outputs 새 stop reason | P1 | Release notes 12-21: "…can stop with the new stop reason schema_enforcement_failed … handle this stop reason in your code, update your SDK" |

### 3-2. 오탐·누락 점검(반복 실행에서 찾아 고친 것)

| # | 1차 실행에서 발견 | 조치 |
|---|---|---|
| 1 | OpenAI **기능·엔드포인트** 표의 대상 셀이 `<code>` 조각만 뽑혀 `"service_tier: fast, priority"`로 잘림(원문: "GPT-5.2, GPT-5.4, and GPT-5.4 mini with EU data residency and service_tier: fast or priority") | 기능 표는 셀 전체 텍스트를 affected 로 사용하도록 파서 수정. 권장 대체가 문장인 경우 제목·할 일 문구가 어색해지지 않게 48자·4단어 이하일 때만 제목에 포함 |
| 2 | Anthropic Release Notes 제목이 전부 "Claude Platform release notes — December 22, 2026" | 제목이 문서 전체 제목이면 본문 첫 문장을 제목으로(`_derive_title`) |
| 3 | Rust SDK 베타 항목이 "minor releases can include breaking changes"(면책 문구)로 통과 | `rules.yaml ignore_phrases`로 면책·부정 문구("may include breaking changes" 등)를 매칭 전에 제거 → weak_only 로 컷 |
| 4 | Together "FP4 preparation…" 항목이 `"now returns"` 로 통과 | `now returns` 를 breaking 패턴에서 제거(`now requires|rejects|enforces` 만) → 약신호 컷 |
| 5 | Anthropic 12-16 "activity feed … now record only the scheme" 통과 | 같은 패턴 정리로 컷(경미한 문서성 변경) |
| 6 | 잠재 오탐: OpenAI Changelog 12-21 "investigate vulnerabilities in code…"(보안 기능 소개) | 보안 패턴을 `vulnerability affecting/found in/disclosed/patched` 와 `CVE-…`, `security advisory` 로 한정 — 기능 소개 문장은 매칭 안 됨(14일치에서 weak_only 확인) |
| 7 | Claude Code 패치 릴리스가 통과하는 것을 보았으나 원문에 실제 "Changed (breaking)" 항목이 있어 **진짜 브레이킹**(자기호스팅 러너 등)으로 판정 — 오탐 아님 | 유지. 단순 버그픽스 릴리스(v2.1.358·357·356·355·351)는 노이즈로 컷 확인 |

- **누락 점검**: 14일 창의 강한 신호 항목은 모두 후보에 포함됨. 45일 창의 OpenAI/Anthropic 디프리케이션 7건도 모두 포함. 14일 창에서 Anthropic RN 약신호 20건·Together 7건은 신모델 출시/베타/포스팅 기능이어서 의도대로 제외(예: Claude Opus 5.6·Sonnet 5.6 출시, Rust SDK 베타, Resumable Messages 베타, Together DeepSeek V4.1 post-training 등).
- **알려진 규칙 프리뷰 한계**: LLM 키가 없으면 제목을 원문 그대로 쓰고(한국어 번역 없음) 영향·할 일 문장이 카테고리 고정 템플릿이다. 예: Claude Code v2.1.354는 breaking 문구 때문에 P1로 분류(LLM이 있으면 맥락으로 P1/P3 재판정 가능). `default_change`(기본 모델 변경)만 걸린 항목은 P3 후보이나 이번 14일치에서는 상위 5건에 밀렸다.

## 4. 긴급(urgent) 경로 — `python3 run.py --mode urgent --dry-run`

- 창: 최근 2일(12-27~29) + 디데이 45일 이내 · 평가 18건 → 후보 8건 → **P0 0건** (P0 조건: `security` 또는 셧다운 D-7 이하; 이번 시점 최단 마감은 2027-01-06 = D-8)
- 결과: **발송할 메시지 없음 — 무발송(무음)**. `preview.json`의 `messages_html` = `[]`, `telegram_preview.html` = "(발송할 메시지 없음 — 무발송)", 종료 코드 0. 실시간 긴급 실행에서는 `state` 를 갱신하지 않는다(P1 항목은 다음 날 아침 다이제스트에서 그대로 다시 다뤄짐).
- 경계값 확인(모의 시계 `--now 2026-12-30T07:30+09:00`, `tests` 참고): 같은 데이터에서 2027-01-06 항목이 **D-7 → P0(🔴)** 로 승격되고, `--mode urgent --now 2026-12-30T12:30` 으로 새 P0(미열람)가 있으면 긴급 발송 경로를 타는 것을 확인했다.

## 5. Telegram 샘플 프리뷰 (14일치, 실제 생성 원문 — `sample_telegram.html` / `.txt`)

Telegram `sendMessage` 로 나가는 HTML(`parse_mode=HTML`, **3,622자 · 1개 메시지** — 분할 기준 3,900자 이내):

```html
🛰 <b>체인지레이더 KR</b> · 2026-12-29 (화) 22:03

🟠 <b>P1 · 브레이킹·디프리케이션 — Together AI Changelog</b>
<b>Fine-tuning files are deleted after 90 days without use</b>
• 감지 신호: 브레이킹 — 'are deleted' 등
• 원문 발췌: Fine-tuning files are deleted after 90 days without use Fine-tuning and calibration files are now deleted 90 days after they were last used. A file counts as used when it…
• 출처 Together AI Changelog · 공지일 2026-12-29 · 규칙 점수 7
• <b>실무 영향</b>: 이 변경이 적용되는 시점부터 기존 코드·워크플로의 동작이 달라집니다. 해당 기능·모델·엔드포인트를 호출하는 경로가 있으면 영향을 받습니다.
• <b>지금 할 일</b>: 원문에서 대상 범위와 시행일을 확인하고, 영향받는 호출·설정을 찾아 수정한 뒤 회귀 테스트하세요.
🔗 <a href="https://docs.together.ai/docs/changelog#december-28-2026">원문 · Together AI Changelog</a>

🟠 <b>P1 · 브레이킹·디프리케이션 — Anthropic Release Notes</b>
<b>Claude Enterprise cost and usage reports can now have null in model, product, and context_window.</b>
• 감지 신호: 브레이킹 — 'update your integration' 등
• 원문 발췌: Claude Enterprise cost and usage reports can now have null in model, product, and context_window. This applies to data from November 1, 2026 (UTC), in the Usage and Cost …
• 출처 Anthropic Release Notes · 공지일 2026-12-22 · 규칙 점수 7
• <b>실무 영향</b>: 이 변경이 적용되는 시점부터 기존 코드·워크플로의 동작이 달라집니다. 해당 기능·모델·엔드포인트를 호출하는 경로가 있으면 영향을 받습니다.
• <b>지금 할 일</b>: 원문에서 대상 범위와 시행일을 확인하고, 영향받는 호출·설정을 찾아 수정한 뒤 회귀 테스트하세요.
🔗 <a href="https://platform.claude.com/docs/en/release-notes/overview#analytics-api-rows-without-model-or-product">원문 · Anthropic Release Notes</a>

🟠 <b>P1 · 브레이킹·디프리케이션 — OpenAI API Deprecations</b> · ⏳ <b>2027-01-06</b> (D-8)
<b>OpenAI: tts-1, tts-1-hd, gpt-4o-mini-tts, 2027-01-06 셧다운 (권장 대체 gpt-realtime-2.1-mini)</b>
• 셧다운일 2027-01-06 · D-8 (오늘 2026-12-29)
• 대상 모델 5개: tts-1, tts-1-hd, gpt-4o-mini-tts, gpt-4o-mini-tts-2025-03-20, gpt-4o-mini-tts-2025-12-15
• 권장 대체: gpt-realtime-2.1-mini · 공지일 2026-10-01 · 상태 Deprecated
• <b>실무 영향</b>: 이 모델 ID를 코드·설정에 하드코딩한 서비스는 2027-01-06부터 호출이 실패합니다. 폴백이 없으면 장애로 이어집니다. 이미 D-8입니다.
• <b>지금 할 일</b>: GET /v1/models로 shutdown_date를 확인하고 기본 모델을 gpt-realtime-2.1-mini로 바꾼 뒤 회귀 테스트하세요.
🔗 <a href="https://developers.openai.com/api/docs/deprecations#2026-10-01-text-to-speech-models">원문 · OpenAI API Deprecations</a>

🟠 <b>P1 · 브레이킹·디프리케이션 — OpenAI API Deprecations</b> · ⏳ <b>2027-01-11</b> (D-13)
<b>OpenAI: GPT-5.2, GPT-5.4, and GPT-5.4 mini with EU data residency …, 2027-01-11 셧다운</b>
• 셧다운일 2027-01-11 · D-13 (오늘 2026-12-29)
• 대상 기능·엔드포인트: GPT-5.2, GPT-5.4, and GPT-5.4 mini with EU data residency and service_tier: fast or priority
• 권장 대체: The same models with EU data residency and Standard processing (service_tier: default), 또는 the GPT-6… · 공지일 2026-11-18 · 상태 Deprecated
• <b>실무 영향</b>: 이 기능·엔드포인트·조건을 쓰는 코드는 2027-01-11부터 호출이 실패하거나 동작이 달라집니다. 권장 대체안으로 옮기지 않으면 장애로 이어집니다. 이미 D-13입니다.
• <b>지금 할 일</b>: 이 기능·엔드포인트·조건을 쓰는 코드를 찾아 원문의 권장 대체안으로 전환하고 회귀 테스트하세요.
🔗 <a href="https://developers.openai.com/api/docs/deprecations">원문 · OpenAI API Deprecations</a>

🟠 <b>P1 · 브레이킹·디프리케이션 — OpenAI API Deprecations</b> · ⏳ <b>2027-01-14</b> (D-16)
<b>OpenAI: gpt-4o, gpt-4o-mini, gpt-4.1 외 1개 계열, 2027-01-14 셧다운 (권장 대체 gpt-6-luna)</b>
• 셧다운일 2027-01-14 · D-16 (오늘 2026-12-29)
• 대상 모델 9개: gpt-4o, gpt-4o-2024-08-06, gpt-4o-2024-11-20, gpt-4o-mini, gpt-4o-mini-2024-07-18, gpt-4.1 …
• 권장 대체: gpt-6-luna · 공지일 2026-10-14 · 상태 Deprecated
• <b>실무 영향</b>: 이 모델 ID를 코드·설정에 하드코딩한 서비스는 2027-01-14부터 호출이 실패합니다. 폴백이 없으면 장애로 이어집니다.
• <b>지금 할 일</b>: GET /v1/models로 shutdown_date를 확인하고 기본 모델을 gpt-6-luna로 바꾼 뒤 회귀 테스트하세요.
🔗 <a href="https://developers.openai.com/api/docs/deprecations#2026-10-14-gpt-4-series-model-deprecations">원문 · OpenAI API Deprecations</a>

<i>📊 후보 22건 중 5건 선별 · 규칙 필터 프리뷰(LLM 키 없음)</i>
```

- LLM 키를 넣으면 같은 항목이 `severity/deadline/affected/replacement/title_ko/summary_kr_3lines/impact_kr/action_kr/confidence` 스키마의 한국어 요약으로 바뀐다(예시 문구는 `prompt.md` 하단 스키마 참고 — 실제 출력은 키를 넣고 확인 필요).
- 3일치 메시지 원문은 `backtest/3d/telegram_preview.html`(4건, 1개 메시지), 긴급은 "(발송할 메시지 없음 — 무발송)"로 저장.

## 6. 코드 경로 검증 (오프라인 모의 테스트 — 통과)

실제 네트워크·계정 없이 돌린 모의 테스트(`tests/test_offline.py`, `tests/test_live_flow.py`)로 아래 경로를 확인했다:

| 경로 | 확인 내용 |
|---|---|
| Telegram HTML 이스케이프 | 제목·요약의 `<script>`·`&`·`"` 가 escape 되고 `<b>`·`<code>`·`<a href>` 만 남음 |
| 4,096자 대응 | 항목 블록이 길 때 3,900자 이하 여러 메시지로 분할, 각 청크 ≤ 3,900자, 마지막에 푸터 |
| 빈 결과 | digest 0건 → "기준을 넘는 변경 없음" 1메시지 / urgent 0건 → **메시지 0개(무음)** |
| 선별 | P0 우선·마감 빠른 순, 최대 5건, 디데이 임박 최대 3건(P0 제외), confidence 0.6 미만·noise 제외, urgent=P0만 |
| seen.json | 저장 시 90일 TTL 정리, `seen_at` 기록, 재실행 시 이미 본 항목 제외(모의 실발송 2회에서 Together 항목 재발송 안 됨, 다음 디데이 항목이 이어서 선별됨) |
| LLM 분류 | Gemini REST 요청 형식(모델 `gemini-3.5-flash-lite:generateContent`, systemInstruction+responseSchema) 모의 200 → 파싱. Gemini 500 → **Groq 폴백** 모의 200 → `provider=groq`. `source_url` 은 입력 URL 로 강제(환각 차단), D-7 이내 deadline → P0 승격, 구조화 디프리케이션은 noise 판정 무시, 잘못된 severity 거부(→ 규칙 프리뷰 유지) |
| 실발송 성공 경로 | Telegram POST 를 모의 200 `{ok:true}` 로 대체 → 메시지 1건 전송(`parse_mode=HTML`, `chat_id`, `disable_web_page_preview`), `state/seen.json` 15건 기록, `docs/2026-12-30.md/.html + index.html + feed.xml` 생성 |
| 실발송 실패 경로 | 모의 400 `{ok:false}` → 종료 코드 1, `TELEGRAM_ADMIN_CHAT_ID` 로 경보 1건 추가 전송, **state·docs 미변경**(다음 실행 재시도) |
| dry-run | 발송 0건·state·docs 변경 없음 |
| 자격증명 누락 | 실발송 모드(`--dry-run` 없음)인데 `TELEGRAM_*` 미설정 → 발송 건너뜀·**종료 코드 3**·state·docs 미변경 (실제 실행으로 확인) |
| 아카이브 | `docs/YYYY-MM-DD.md/.html`, `index.html`(최신순), `feed.xml`(RSS 2.0, well-formed XML) 생성, HTML 이스케이프 확인 |

> LLM 실제 호출은 키가 없어 실행하지 못했다(미검증). `rules.yaml llm.gemini_models` 는 404(모델명 변경) 시 다음 후보로 자동 이동하고, 400(schema) 시 responseSchema 없이 1회 재시도하도록 되어 있다.

## 7. 한계 및 남은 확인

1. **LLM 실호출 미검증** — 키 미설정 환경이라 Gemini/Groq 실제 응답·무료 한도(RPM/RPD)는 키를 넣은 뒤 첫 실행에서 확인 필요. `gemini-3.5-flash-lite` 가 없으면 다음 후보(`gemini-2.5-flash-lite`, `gemini-flash-lite-latest`)로 넘어가게 해 두었다.
2. **HTML 파서는 페이지 개편에 취약** — OpenAI Deprecations(표 5개)·Anthropic Deprecations(h3 절+표)·OpenAI Changelog(astro-island) 구조에 맞춰져 있다. 파싱 0건이면 통계에 경고가 뜨고 해당 소스만 건너뛴다.
3. **연말·주말 공백** — 이 시기 신규 항목이 적어 3일치 신규 통과는 1건뿐이었다. 실운영에서는 2일 창 + seen + 디데이 보강으로 채운다.
4. **디데이 임박 항목은 1회만 발송** — D-7/D-1 재알림은 2주차 옵션(현재 미구현).
5. **디데이 임박 상한 3건** — 새 변경이 밀리지 않게 한 설계. 45일 창 8건 중 나머지 5건은 다음 실행에 이어진다.
6. **보너스 소스 7개 비활성** — Gemini Changelog/Deprecations 파서(`gemini_markdown`)는 정적 `<noscript>` 마크다운 구조라 켜기 전 1회 드라이런 권장. Statuspage JSON 핸들러는 indicator≠none 일 때만 1건 생성.
7. **Telegram 실제 발송** — 토큰이 없어 실제 `sendMessage` 호출은 하지 않았다(모의 응답으로만 검증). @BotFather 토큰·채널 id를 Secrets에 넣으면 `--dry-run` 없이 동작한다.

## 8. 파일 목록

```
change-radar-kr/
├── run.py · sources.yaml · rules.yaml · prompt.md · requirements.txt · .env.example · .gitignore · README.md
├── .github/workflows/radar.yml
├── state/seen.json                (초기 빈 JSON — 이번 백테스트로 변경되지 않음)
├── docs/index.html · docs/feed.xml (첫 발행 전 플레이스홀더)
├── backtest_report.md             (이 문서)
├── sample_telegram.html · sample_telegram.txt   (14일치 5건 선별 메시지)
├── backtest/{3d,14d,urgent}/       stats.json · preview.json · telegram_preview.html/.txt · digest_preview.md
└── tests/test_offline.py · tests/test_live_flow.py  (오프라인 모의 테스트 — 모두 통과)
```
