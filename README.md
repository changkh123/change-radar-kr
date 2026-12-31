# 🛰 체인지레이더 KR — LLM·에이전트 스택 체인지 레이더 (한국어판)

> 매일 아침 5분, **이번에 깨지거나 돈이 바뀌는 변경·종료**를 먼저, **새로 나온 신규 출시**는 뒤에 한국어로.
> OpenAI·Anthropic·OpenRouter·Together·Vercel AI SDK·Claude Code·Cursor·MCP·Gemini의 공개 릴리스 노트·체인지로그·디프리케이션 표를 매일 훑어
> **디프리케이션/셧다운 · 브레이킹 · 가격/레이트리밋 · 보안 · 기본값 변경**을 먼저, **구체 사실이 있는 신규 출시(launch)**를 뒤에 골라 폰 푸시(ntfy)로 보내고, `docs/`에 아카이브(RSS 포함)와 2인 팟캐스트(팟캐스트 오이지 · 5분 브리핑 MP3)를 남긴다.

- 실행: **GitHub Actions**(공개 레포 표준 러너 무료) · 저장: **레포 JSON/`docs/`** · LLM: **Gemini Flash-Lite 무료 티어 → Groq 폴백(선택)** · 발송: **ntfy 푸시(가입 없음, Telegram도 선택 지원)** · 아카이브: **Cloudflare Pages(무료)**
- 외부 쓰기 없음: 수집은 전부 **공개 GET** 만 한다(로그인·크롤링·SNS 수집 없음).

---

## 1. 폴더 구조

```
change-radar-kr/
├── run.py                         # 파이프라인 전체 (수집→필터→LLM→선별→발송→아카이브)
├── audio_gen.py                   # 팟캐스트 오이지 5분 브리핑: 대본(LLM) → TTS 분할 합성 → 48kbps MP3
├── archive_data.py                # 구조화 아카이브 JSON(docs/data/*.json) · 표기 교정
├── sources.yaml                   # 핵심 10개 + Gemini API Changelog(신규용, enabled:true) + 보너스 6개(enabled:false)
├── rules.yaml                     # 키워드·노이즈·소스 가중치·P0~P3 기준·상한·LLM 설정·리마인드(reminder)
├── prompt.md                      # LLM 배치 분류·한국어 요약 시스템 프롬프트
├── requirements.txt               # requests · PyYAML · lxml
├── .env.example                   # 환경변수 예시
├── .github/workflows/radar.yml    # 평일 07:43 다이제스트 + 12:43 긴급(P0) + workflow_dispatch
├── state/seen.json                # 중복 제거 상태(발송 성공 시에만 갱신 · 90일 TTL)
├── docs/                          # 아카이브 (YYYY-MM-DD.md/.html · index.html · feed.xml RSS 2.0)
├── backtest_report.md             # 2026-12-29 라이브 백테스트 결과(3일치·14일치·긴급 경로)
├── sample_telegram.html/.txt      # 실제 생성된 다이제스트 메시지 미리보기(Telegram HTML 14일치 5건)
├── backtest/{3d,14d,urgent}/      # 백테스트 원자료: stats.json · preview.json · telegram_preview.html/.txt · digest_preview.md
└── tests/                         # 오프라인 모의 테스트: python3 tests/test_offline.py · python3 tests/test_live_flow.py
```

## 2. 5분 세팅 가이드 (0원)

> 준비물: GitHub 계정, 폰의 **ntfy** 앱(무료, 가입 없음), (선택) Cloudflare 계정. LLM 키는 **없어도 동작**한다(§5 참고).

### ① GitHub 공개 레포 만들기 (1분)
1. github.com → **New repository** → 이름 `change-radar-kr` → **Public** → Create.
2. 이 폴더를 그대로 올린다:
   ```bash
   cd change-radar-kr
   git init -b main
   git add . && git commit -m "init: change-radar-kr MVP"
   git remote add origin https://github.com/<내계정>/change-radar-kr.git
   git push -u origin main
   ```
   `sources.yaml`의 `user_agent`에 본인 레포 주소를 넣어 두면 예의 있는 봇이 된다(선택).

### ② ntfy 푸시 받기 (1분)
1. 폰에 **ntfy** 앱 설치(Play Store / App Store) → **+ (구독 추가)** → 주제(topic)에 아래 `NTFY_TOPIC` 이름을 그대로 입력.
2. GitHub 레포 → **Settings → Secrets and variables → Actions → New repository secret**:
   | Name | 값 |
   |---|---|
   | `NTFY_TOPIC` | 아무 주제 이름(예: `crkr-kh-8k2n4x`). 영문 소문자·숫자·`-` 만. 추측하기 어렵게 |
   | `NTFY_SERVER` *(선택·Variable)* | 기본 `https://ntfy.sh` |
3. 주제 이름을 아는 사람은 누구나 그 주제를 구독·게시할 수 있다(ntfy 기본 서버는 인증 없음) → 비밀번호처럼 랜덤한 이름을 쓰고 공유하지 않는다.

> Telegram을 쓸 수도 있다: `TELEGRAM_BOT_TOKEN`(BotFather) + `TELEGRAM_CHAT_ID`(채널 id, 봇을 관리자로 추가)를 Secrets에 넣으면 `NTFY_TOPIC`이 없을 때 Telegram으로 보낸다.

### ③ (선택) LLM 키 — 없으면 건너뛰어도 됩니다
- **Secrets**: `GEMINI_API_KEY` (https://aistudio.google.com/apikey, 무료 티어) — 기본.
- **Secrets**: `GROQ_API_KEY` (https://console.groq.com/keys, 무료 100 req/일) — Gemini 실패·한도 시 폴백.
- **Variables** *(선택)*: `GEMINI_MODEL`(기본 `gemini-3.5-flash-lite` → 없으면 다음 후보 자동 시도), `GROQ_MODEL`(기본 `openai/gpt-oss-120b`), `SITE_URL`(Cloudflare Pages 주소).
- 무료 티어는 모델·한도가 자주 바뀐다 → 모델 ID는 `rules.yaml`의 `llm.gemini_models`/`groq_models`와 Variables로 바꿀 수 있다.

### ④ Cloudflare Pages 아카이브 연결 (1분, 선택)
1. dash.cloudflare.com → **Workers & Pages → Create → Pages → Connect to Git** → 이 레포 선택.
2. 빌드 명령 **비움**, 출력 디렉터리 **`docs`** → Save and Deploy.
3. `https://<프로젝트>.pages.dev` 가 발급되면 GitHub → **Variables** → `SITE_URL` 에 그 주소를 넣는다(푸터·RSS 링크에 사용).
4. 이제 매 발행마다 `docs/YYYY-MM-DD.html` · `index.html` · `feed.xml` 이 자동 배포된다.

### ⑤ 첫 실행 확인 (30초)
- GitHub → **Actions → change-radar-kr → Run workflow** → `mode=digest`, **`dry_run=true`** 로 한 번 돌려 로그만 확인.
- 이상 없으면 같은 화면에서 `dry_run=false` 로 한 번 더 → 채널에 실제 메시지가 도착하면 끝.
- 이후는 cron이 알아서 돈다: **평일 07:43 KST 다이제스트**, **평일 12:43 KST 긴급(P0만, 없으면 무음)**.

## 3. 로컬 실행 (드라이런)

```bash
cd change-radar-kr
python3 -m pip install -r requirements.txt     # Python 3.11+ (3.12 권장)

# 1) 실시간 1회 건조 실행 — 발송·state·docs 갱신 없음
python3 run.py --dry-run

# 2) 라이브 백테스트: 최근 3일 / 14일 항목을 지금 다시 평가 (seen 무시, state 미갱신)
python3 run.py --backtest-days 3  --dry-run --out-preview /tmp/radar_3d
python3 run.py --backtest-days 14 --dry-run --out-preview /tmp/radar_14d

# 3) 긴급(P0) 경로 확인 — P0가 없으면 "무발송"으로 끝난다
python3 run.py --mode urgent --dry-run

# 4) 실제 발송 테스트(로컬) — .env 값을 export 한 뒤
set -a; source .env; set +a
python3 run.py --mode digest
```

| CLI 옵션 | 설명 |
|---|---|
| `--mode digest\|urgent` | `digest`=다이제스트(변경·종료 최대 5건 먼저 + 신규 출시 최대 4건 = 최대 9건), `urgent`=P0만(없으면 무발송, launch 제외) |
| `--dry-run` | 발송·`state/seen.json`·`docs/` 갱신을 모두 건너뛴다(미리보기만) |
| `--backtest-days N` | N일 전까지의 항목을 재평가(기본 0=실시간). seen 무시, state 미갱신 |
| `--out-preview DIR` | 미리보기 파일 저장: `preview.json`·`stats.json`·`telegram_preview.html/.txt`·`digest_preview.md` |
| `--config-dir DIR` | `sources.yaml`·`rules.yaml`·`prompt.md`·`state/` 위치(기본: `run.py` 옆) |
| `--now ISO` | (테스트용) 현재 시각 고정 |

`--out-preview` 디렉터리의 `telegram_preview.html`은 Telegram 말풍선 모양으로 렌더되고, 접어 두면 실제로 나가는 `sendMessage.text` 원문 HTML을 볼 수 있다.

## 4. 동작 방식

```
① 수집(공개 GET, User-Agent 명시·20초 타임아웃·소스별 예외 격리)
   ├ RSS/Atom 7개 — xml.etree (RSS 2.0 · Atom · content:encoded · category)
   └ HTML 3개 — lxml
       · OpenAI API Deprecations : 표 5개(Shutdown date·Affected·Status·Recommended replacement·Notice date)를
         (셧다운일, 공지일) 그룹으로 묶어 1항목으로 — 예: "GPT-4o·GPT-4.1 계열 9개 ID, 2027-01-14"
       · Anthropic Model Deprecations : 'Model status' 표 + 'Deprecation history' h3#YYYY-MM-DD 절 + 'API parameter deprecations'
       · OpenAI API Changelog : astro-island 월별 섹션 → 날짜 배지('Dec 21')+유형(Feature/Update/…)+본문
② 기간 창: 실시간은 최근 2일(live_lookback_days) · 백테스트는 N일
   + 디프리케이션 표 항목은 '셧다운까지 45일 이내'면 공지일과 무관하게 후보(디데이 임박)
③ 중복 제거: state/seen.json (실시간만. 발송 성공 시에만 갱신 · 90일 TTL)
④ 규칙 필터: 강한 신호 키워드(디프리케이션·브레이킹·가격·레이트리밋·보안·기본값/권한/SDK 메이저·신규 출시 launch)
   × 소스 가중치(공식 3 > SDK 릴리스 2 > 커뮤니티 1) ≥ 5점. 약한 신호(신모델·베타·프리뷰)만 있으면 제외.
   **launch 단독 히트**는 `launch_guard`(source_weight ≥ 2 + 구체 사실: 버전 붙은 모델 ID·x.y 버전·$ 가격·날짜·파라미터/엔드포인트명)를 통과해야 후보.
   노이즈(채용·웨비나·팟캐스트)와 릴리스 보일러플레이트('Updated dependencies', 'Bug fixes…')는 컷. 후보 상한 25건.
⑤ LLM 분류·한국어 요약: prompt.md 시스템 프롬프트 + 후보 4건씩 배치 JSON →
   Gemini 3.5 Flash-Lite(무료) → 실패/429/키없음 시 Groq gpt-oss-120b → 둘 다 없으면 규칙 프리뷰.
   호출 상한 8회/런. JSON 스키마 강제, source_url 은 원문 URL 로 고정(환각 차단), confidence < 0.6 버림.
⑥ 선별: 변경·종료 풀 — P0(보안·D-7 이내 셧다운) → P1(브레이킹·디프리케이션) → P2(가격·한도) → P3(실무 영향 큰 기본값·권한 변경),
   최대 5건(max_change_items), 그중 '디데이 임박'은 최대 3건. 그 뒤 **신규 출시(launch) 풀** — 최신 published → source_weight → confidence,
   최대 4건(max_launch_items). 표시·발송·아카이브·대본 순서는 항상 변경·종료 먼저, 신규 출시 마지막(총 최대 9건). urgent 모드는 P0만(launch 제외).
⑥-2 **리마인드**(digest만): 오늘 선별이 `reminder.max_selected`(기본 3) 이하이면 지난 아카이브에서 ① 마감일이 `deadline_days`(45) 이내로 남은 항목 ② 원문 지문(`content_hash`)이 바뀐 항목을 다시 챙겨 메시지·아카이브·대본에 `리마인드` 섹션/코너로 싣는다(최대 `max_items`=4건, 마감 임박 먼저).
⑦ 발송: ntfy 푸시(POST https://ntfy.sh, 우선순위 3 — P0 포함·긴급이면 5, 4 KiB 한도로 항목 경계에서 분할) · ntfy 주제가 없으면 Telegram sendMessage(parse_mode=HTML, <=3900자 분할, HTML 이스케이프) — dry-run 아니고 자격증명 있을 때만.
   ok=true 확인 후에만 state·docs 갱신. 실패 시 state 유지 → 다음 런에서 재시도.
⑧ 아카이브: docs/YYYY-MM-DD.md/.html + index.html + feed.xml(RSS 2.0) → Cloudflare Pages 자동 배포
```

### P0~P3 등급 기준 (rules.yaml `grades`)
| 등급 | 기준 |
|---|---|
| **P0** | 보안 공지·취약점(CVE) 또는 셧다운까지 **7일 이하** — 긴급 스캔에서도 발송 |
| **P1** | 브레이킹·디프리케이션(마감일 명시, 디데이 8~45일 이내 포함) |
| **P2** | 가격·무료 티어·레이트리밋 변경 |
| **P3** | 실무 영향이 큰 신기능·기본값 변경(SDK 메이저, 권한·기본 모델 변경)과 구체 사실이 있는 **신규 출시(launch)** |

### 리마인드 (rules.yaml `reminder`) — 오늘 선별이 적은 날
오늘 선별(selected)이 적어 다이제스트가 비거나 짧은 날, 지난 방송에서 이미 다룬 뉴스 중 **아직 챙길 것**을 한 번 더 알린다.

| 키 | 기본값 | 의미 |
|---|---|---|
| `enabled` | `true` | 리마인드 사용 여부 |
| `max_selected` | `3` | 오늘 선별이 이 수 **이하**일 때만 작동 |
| `lookback_days` | `30` | 지난 `docs/data/YYYY-MM-DD.json`을 훑는 범위(오늘 이전만) |
| `deadline_days` | `45` | 마감일이 오늘부터 이 일수 이내로 남은 항목만 |
| `updated_days` | `14` | '바뀐 내용' 감지는 지난 방송에 실린 지 이 일수 이내인 항목만 |
| `max_items` | `4` | 리마인드 최대 건수(마감 임박 먼저, 그다음 바뀐 것) |

- **deadline**: 아카이브 레코드의 `deadline`이 오늘부터 `0..deadline_days`일 남았으면 `{"kind":"deadline", "id", "title", "vendor", "deadline", "days_left", "url", "priority", "from_date"}`. `days_left` 오름차순.
- **updated**: 각 항목은 `build_rule_result`가 원문 `title + body + shutdown_date`를 공백 정규화·소문자화한 sha1 `content_hash`를 계산해 결과 dict와 아카이브 레코드(`item_to_record`)에 저장한다. 다음 실행에서 수집한 항목의 해시와 달라지면 `{"kind":"updated", …, "note"}`로 뽑는다 — 마감일이 바뀌었으면 `마감일 2027-01-20 → 2027-01-25`, 그 외 `원문 내용이 바뀌었어요`. 해시가 없는 옛 레코드는 비교하지 않는다.
- 중복 id는 한 번만(deadline 우선), 오늘 선별된 id는 제외. 긴급(urgent) 모드에서는 계산하지 않는다.
- **출력**: Telegram `build_telegram_messages`는 항목 블록 뒤·푸터 앞에 `⏰ 리마인드` 섹션(`• ⏰ D-20 · 2027-01-20 · <제목> (<url>)`, `• 🔄 내용이 바뀜 · <제목> — <note> (<url>)`)을 붙이고, 선별 0건이어도 기존 안내 문구 뒤에 이어 붙인다(`telegram_max_chars` 분할·HTML 이스케이프 유지). `render_digest_markdown`·`render_archive_html`도 같은 섹션을 넣고, `docs/data/YYYY-MM-DD.json` 최상위에 `"reminders": [...]`가 실린다(웹은 모르는 필드라 무시).
- **오디오**: `generate_daily_audio`는 `meta["reminders"]`가 있으면 대본에 `[리마인드]` 2턴 코너를 넣고(항목 뒤·마무리 앞, 챕터 `kind:"reminder"` · 라벨 `리마인드`), 선별 0건이어도 리마인드가 있으면 아카이브·오디오를 발행한다. 리마인드가 없으면 메시지·대본·챕터는 기존과 동일하게 동작한다.

### 팟캐스트 오이지 · 5분 브리핑 (audio_gen.py)
- 선별 항목 순서(변경·종료 먼저 → 전환 멘트 → 신규 출시)로 Gemini Flash-Lite가 2인 대본(수진·민재)을 만든다. `outline` 골격으로 22~28턴, 발화 2,100~2,500자(절대 2,600자 이하, 사람이 말해 4분 30초~5분 30초). 분량이 범위 밖이면 최대 2번 다시 요청.
- TTS는 턴 경계에서 ~1,300자 조각으로 나눠 `gemini-3.8-flash-tts`(→ flash-lite 폴백)로 합성하고 ffmpeg으로 이어 붙여 **mono 24 kHz 48 kbps MP3**(5분 ≈ 1.8 MB)로 인코딩한다(`docs/audio/YYYY-MM-DD.mp3`·`.txt`·`index.json`).
- 오디오 생성 실패는 다이제스트·알림을 깨지 않는다(발송·아카이브 뒤 try/except).
- **항목별 챕터**: 대본을 항목 블록(인트로 → 변경 항목 ×pc → 전환+신규 항목 ×pl → 아웃트로)으로 나눠 블록별로 TTS를 합성하고, 실제 PCM 길이 + 0.15초 간격으로 `audio.chapters`의 `start_sec`를 계산한다(`{kind, item_id, item_index, label, start_sec, turn_start, turn_end}`). 블록 합성이 실패하면 기존 조각 합성으로 폴백하고 그날은 챕터를 생략한다 — `audio.diagnostics`에 `chapter_mode`(`per-block`/`chunk_fallback`/`no_chapters`)와 블록별 모델·폴백 여부가 남는다.
- **조각별 폴백 로깅**: TTS 합성 호출(챕터 블록·조각)마다 `audio.diagnostics.chunks`에 `{chunk, chars, requested_model, used_model, fallback, attempts, ms, ok}`를 남기고(실패 조각도 `ok:false`), 같은 진단에 `summary`(`{chunks, fallbacks, failures, avg_ms, p95_ms}`)를 병합한다. 실행 로그에는 `TTS 조각 8개 · 폴백 5 · 실패 0 · 평균 1.24s · 최대 2.8s` 한 줄이 찍히고, 하루 집계는 `docs/data/audio_stats.json`(`days[YYYY-MM-DD] = {chunks, fallbacks, failures, avg_ms, max_ms}` — 같은 날 재생성 시 덮어쓰기, 다른 날 보존)에 쌓인다. 계측만 하고 재시도·백오프·모델 선택 로직은 바꾸지 않는다.

### 개발자 기능 3종 (웹 `docs/index.html` · 개인 미니앱)
- **내 스택 맞춤**: 아카이브 레코드 `providers`(제공자 키 배열 — 예 `["openai"]`, `["together","deepseek"]`)를 `archive_data.detect_providers`가 vendor·제목·요약·모델·URL에서 판별한다. 웹은 `localStorage` `poe:stack`, 미니앱은 `stack` 키에 `{providers, keywords}`를 저장하고, 카드 배지·`내 스택만` 필터·설정 시트를 제공한다(과거 JSON은 클라이언트가 같은 패턴으로 추정).
- **마이그레이션 키트**: LLM 스키마의 `migration: {before, after, note} | null`(원문 근거가 있을 때만, `launch`는 null)을 `apply_llm_output`이 검증하고 `archive_data.item_to_record`가 레코드에 싣는다. 상세 시트에서 Before/After 코드 블록·복사·공식 문서 링크를 보여 주고, 종료일이 있는 항목은 클라이언트에서 종료일 종일 일정(.ics, KST, D-7·D-1 09:00 `VALARM`)을 만들어 내려받는다.
- **챕터 점프·대본 하이라이트**: 플레이어의 챕터 칩을 누르면 해당 `start_sec`로 이동하고, 재생 위치의 챕터를 강조한다. 대본 시트는 `turn_start~turn_end`와 글자 수 비례로 현재 재생 줄을 하이라이트한다(챕터 없는 옛 날짜는 그대로 동작).

## 5. LLM 키 없이 도는 범위 vs 키를 넣으면 달라지는 점

| | LLM 키 없음 (0원 기본) | `GEMINI_API_KEY` (무료) / `GROQ_API_KEY` |
|---|---|---|
| 수집·파싱·중복제거 | ✅ 전체 10개 소스 | ✅ 동일 |
| 규칙 필터·P등급·선별 | ✅ 동일 | ✅ 동일(선별 전 LLM 판정 반영) |
| 다이제스트 문구 | 원문 제목 + 규칙 템플릿(한국어 신호·영향·할 일 문장은 고정 템플릿, 원문 발췌 포함) | ✅ **한국어 제목·2~3줄 요약·실무 영향·지금 할 일을 항목별로 새로 작성** |
| 하입 제거·문맥 판단 | 키워드 규칙(오탐 가능) | LLM이 문맥으로 `noise`/`feature` 강등, confidence 산정 |
| HTML 발송·아카이브 | ✅ | ✅ |
| 비용 | 0원 | 무료 티어 내 0원(일 2~4회 호출) |

> 무료 티어 주의: Gemini 무료 티어는 입력이 제품 개선에 쓰일 수 있다. **공개 공지 원문만** 넣고 사내 비밀·고객 데이터는 넣지 않는다.

## 6. 비용

- GitHub Actions: **공개 레포 표준 러너 무료(분 제한 없음)**. 이 워크플로는 1회 1~2분, 하루 2회.
- 상태·아카이브: 레포 파일(0원). Cloudflare Pages: 무료(500 빌드/월, 대역폭 무제한).
- LLM: Gemini Flash-Lite 무료 티어(또는 Groq 무료 100 req/일). ntfy.sh 푸시 무료.
- **총 월 0원.**
- 운영 팁: 공개 레포의 scheduled workflow는 **60일간 레포 활동이 없으면 자동 비활성화**된다 → 이 워크플로는 실행 후 `state/seen.json`·`docs/`를 커밋해 활동을 유지한다.

## 7. 주의사항 (운영·판매 전에 확인)

- **원문 복제 금지**: 요약은 2~3줄 + 원문 링크만. 숫자·모델 ID·날짜는 그대로 쓰되 문장을 통째로 번역·전재하지 않는다. 아카이브 푸터에 "AI 요약, 원문 확인" 고지를 둔다.
- **수집 예절**: 공개 RSS/Atom·공개 문서만, `User-Agent` 명시, 하루 1~2회, 과도 호출 금지. X/Reddit 등 SNS 직접 수집은 하지 않는다(약관·유료).
- **아카이브 호스팅**: GitHub Pages 약관은 상업적 용도 호스팅을 제한하므로 **Cloudflare Pages**를 쓴다.
- **판매·수익화를 시작하기 전에**: ① 사업자등록·통신판매업 신고 여부(직전 연도 거래 50회 미만 등 면제 요건 확인) ② 현 직장의 **겸업·이해충돌 규정** ③ 제휴·광고가 들어가면 공정위 지침에 맞는 **경제적 이해관계 표시**(‘광고’, ‘수수료를 받았음’ 등 명확한 문구) ④ 이메일 뉴스레터로 확장 시 정보통신망법(사전 수신동의·수신거부) 확인.
- `docs/feed.xml`·`docs/index.html`은 발행할 때마다 자동으로 다시 만들어진다.

## 8. 알려진 한계

- **HTML 페이지는 구조가 바뀌면 깨진다**: OpenRouter·Together·OpenAI changelog 등은 공식 피드가 아니라 HTML이다. 파서가 0건을 내면 소스별 통계에 `파싱 0건 — 페이지 구조 변경 가능성` 경고가 뜬다. 그때 `run.py`의 해당 `_parse_*` 함수만 고치면 된다(소스별 예외 격리라 전체는 계속 돈다).
- **seen 중복 제거와 9건 상한**: 다이제스트 성공 시 그 런에서 평가한 기간 내 항목을 seen에 기록한다. 9건 상한(변경 5 + 신규 4)을 넘긴 항목은 그날 다이제스트에 못 들어가고 다음 실행에서도 다시 올라오지 않는다(디데이 임박 항목만 다음 실행으로 이어진다).
- **디데이 임박 항목은 한 번만 발송**된다(D-7 재알림·D-1 재알림은 2주차 옵션).
- **LLM 없는 규칙 프리뷰**는 원문 제목을 그대로 쓰고 한국어 요약이 템플릿 문장이다(오탐은 LLM 대비 많을 수 있다).
- 시간 비교는 KST 날짜 기준(일 단위). cron 지연은 `live_lookback_days: 2`로 흡수한다.
- 보너스 소스 6개(`sources.yaml`에서 `enabled: false`)는 켜야 동작한다: OpenAI OpenAPI 커밋, GitHub Changelog, Gemini API Deprecations, Statuspage 2개, GeekNews. (Gemini API Changelog는 신규 출시 소스로 켜져 있다.)

## 9. 자주 막히는 곳

| 증상 | 해결 |
|---|---|
| 폰에 푸시가 안 옴 | ntfy 앱 구독 주제가 `NTFY_TOPIC`과 같은지(대소문자·하이픈) 확인. urgent 모드는 P0가 없으면 원래 무음이다. |
| `Python lxml` 오류 | `pip install -r requirements.txt` (Actions는 자동). |
| 곧바로 죽음(exit 4) | 모든 소스 수집 실패 — 네트워크/프록시 확인. 일부만 실패하면 그 소스만 건너뛰고 계속 돈다. |
| Actions 로그 끝에 `NTFY_TOPIC … 미설정` + **종료 코드 3** | 실발송 모드인데 Secrets가 비어 있음. Secrets 등록 후 재실행(발송 건너뜀·state 미변경). |
| GitHub Actions가 멈춤 | 공개 레포 60일 무활동 비활성화 → Actions 탭에서 워크플로를 다시 활성화하고 수동 실행 1회. |
