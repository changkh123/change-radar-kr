#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
팟캐스트 오이지 · Podcast Oh Easy — 매일 자동 2인 팟캐스트 오디오 생성.

흐름:
  1) 오늘 선별된 다이제스트 항목(변경·종료 먼저, 신규 출시 마지막) → Gemini Flash-Lite 로 수진·민재 2인 대본 생성(5분 분량)
  2) 대본 표기 오류 교정(gpt-opus-... → claude-opus-..., 인프런스 → 인퍼런스)
  3) 대본을 턴 경계에서 ~1,300자 조각으로 나눠 Gemini TTS(gemini-3.8-flash-tts / flash-lite) 멀티스피커 합성 → 조각을 이어 붙여 WAV
  4) ffmpeg 로 mono 24 kHz 48 kbps MP3 인코딩 → docs/audio/YYYY-MM-DD.mp3
  5) docs/audio/YYYY-MM-DD.txt 대본 + docs/audio/index.json 갱신

모든 실패는 예외로 올려서 호출자(run.py)가 try/except 로 감싸 다이제스트·알림은 절대
깨지지 않게 한다.
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

try:  # run.py 와 같은 폴더의 archive_data.py
    from archive_data import sanitize_typos, find_unknown_model_ids, update_audio_stats
except Exception:  # pragma: no cover
    def sanitize_typos(t: str) -> str:  # type: ignore
        return t

    def find_unknown_model_ids(t: str, ctx: str) -> list[str]:  # type: ignore
        return []

    def update_audio_stats(docs, date, diagnostics):  # type: ignore
        return None

WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]

PODCAST_NAME = "팟캐스트 오이지 · Podcast Oh Easy"
HOSTS = ("수진", "민재")
# (표시 이름, TTS speaker 키, voice id)
SPEAKERS = [
    {"name": "수진", "key": "Sujin", "voice": "ko-kr-podcaster-4", "style": "밝고 친근한 팟캐스트 진행 톤"},
    {"name": "민재", "key": "Minjae", "voice": "ko-kr-podcaster-9", "style": "친근하고 차분한 팟캐스트 진행 톤"},
]

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_TTS_MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]
DEFAULT_SCRIPT_MODELS = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-flash-lite-latest"]
TTS_MODEL = os.environ.get("GEMINI_TTS_MODEL", "").strip()

SCRIPT_SYSTEM_PROMPT = """너는 한국어 AI 개발 뉴스 팟캐스트 「팟캐스트 오이지 · Podcast Oh Easy」의 대본 작가다.
두 진행자 수진(여성)과 민재(남성)가 매일 아침 개발자 출근길용 '5분 브리핑'을 진행한다.

규칙:
- 출력은 오직 대본만. 제목·설명·마크다운·코드블록·번호를 붙이지 않는다.
- 각 줄은 `수진: ...` 또는 `민재: ...` 형식으로 시작하고, 두 사람이 번갈아 말한다(총 22~28턴).
- 입력 JSON의 `outline`은 이 대본의 턴별 골격이다(각 줄 `번호. 화자: 지시`). outline과 정확히 같은 수·순서·화자로, 각 줄의 지시 내용을 80~110자의 자연스러운 두세 문장으로 풀어 쓴다. outline에 없는 항목을 더하거나 순서·화자를 바꾸지 않는다.
  · outline이 비어 있을 때만 아래 턴 배분 공식을 따른다.
- 입력 JSON에 `reminders`가 있고 outline에 `[리마인드]` 줄이 있으면, 모든 항목을 다 말한 뒤 마무리 인사 직전에 outline의 `[리마인드]` 줄들을 그대로 따라 지난 방송 소식을 다시 짚는 짧은 리마인드 코너(1~3턴)를 말한다. `reminders`가 없으면 리마인드 코너를 만들지 않는다.
  · 리마인드에서는 각 항목의 제목·마감일·남은 일수(D-○)를 입력 값 그대로 말하고, 오늘 새 소식이 적어 지난 방송 것도 다시 챙긴다는 점을 짧게 알려 준다.
- 첫 줄(수진)은 인사와 함께 반드시 `5분 브리핑`과 `팟캐스트 오~이지`를 말한다.
  예: "좋은 아침이에요! 12월 30일 수요일, 개발자 출근길 5분 브리핑, 팟캐스트 오~이지입니다. 저는 수진이고요."
- 마지막 두 줄은 짧은 마무리 인사("내일 아침에 또 찾아오겠습니다" 등) 뒤에, 마지막 줄(민재)이 반드시 "이상, 팟캐스트 오~이지였습니다!"로 끝낸다.
  · 브랜드 마무리 문구는 오직 마지막 줄(민재)에서만 말하고, 그 뒤에 다른 줄을 덧붙이지 않는다.
- 분량은 사람이 말해서 약 4분 30초~5분 30초(한국어 2,100~2,500자, 절대 2,600자를 넘기지 않는다)에 맞춘다.
  · 항목이 6건 안팎이면 각 변경 항목은 수진·민재가 두 번씩 주고받는 4턴 내외, 각 신규 항목은 2~3턴으로 다뤄 전체 22~28턴을 채워 2,100자를 넘긴다.
  · 턴 배분 공식: 인사 2턴 + 변경·종료 항목당 3~4턴 + (신규 항목이 있으면) 전환 1턴 + 신규 항목당 2~3턴 + (리마인드가 있으면) 리마인드 2턴 + 마무리 2턴 = 22~28턴.
  · 한 턴은 두 문장 안팎, 70~100자로 충분히 풀어 말한다(너무 짧게 끊지 않는다). 짧으면 각 항목의 배경·영향·체크포인트를 보태서 채우고, 2,500자를 넘지 않게 한다.
- 순서 규칙(반드시 지킨다):
  ① 입력 items는 변경·종료 항목이 먼저, `category`가 `launch`(신규 출시)인 항목이 뒤에 온다. 입력 순서를 그대로 따라간다.
  ② 먼저 변경·종료·비용·보안·실무 변경 항목들을 등급·마감 순으로 다룬다. 각 항목의 핵심(무엇이 바뀌는지, 언제인지/며칠 남았는지, 지금 할 일)을 빠뜨리지 않는다.
  ③ 변경 항목을 다 말한 뒤, "이제 새로 나온 것도 볼게요" 같은 자연스러운 전환 멘트로 `category`가 `launch`(또는 `신규 출시`)인 항목들을 소개한다. 신규 항목은 무엇이 나왔는지, 가격·한도·컨텍스트·지원 범위 같은 구체 사실, 써볼지 판단할 포인트를 짧게 짚는다.
  ④ 신규 출시 항목이 없으면 전환 멘트 없이 변경 항목만으로 자연스럽게 마무리한다. 변경 항목이 없고 신규만 있으면 인사 뒤 바로 신규 항목 본론으로 간다.
  ⑤ [리마인드] 줄이 있으면 변경·신규 항목을 모두 말한 뒤, 마무리 인사 직전에 리마인드 코너를 말하고 자연스럽게 마무리로 넘어간다.
- 선별된 모든 항목을 한 번씩은 다룬다(빠뜨리지 않는다).
- 모델 ID·엔드포인트·파라미터·버전은 입력 데이터의 표기를 그대로 복사한다. 대소문자·하이픈·숫자를 바꾸지 말 것.
  (예: claude-opus-4-5-20251101, gpt-realtime-2.1, gpt-5.5-cyber-preview, GLM-5.3)
- 날짜·금액은 자연스럽게 풀어 말한다(2027-01-20 → 1월 20일, D-21 → 21일 뒤 / 21일 남음, $9 → 9달러).
  단, 모델 ID 안의 숫자는 절대 번역하지 않는다.
- 날짜는 입력의 `deadline`과 `summary`에 적힌 날짜를 그대로 옮겨 말하고, `days_left`와 날짜를 다시 계산하지 않는다.
  (예: deadline 2027-01-20, days_left 21 → "1월 20일, 21일 뒤")
- 개수·버전은 '13종', '총 8개'처럼 짧은 수 앞에서만 숫자로 쓰고, '열세 종'처럼 한글 수사로 풀어 쓰지 않는다.
  (예: "구형 음성·실시간 모델 13종" / X: "열세 종")
- 과장·광고성 형용사 금지. 사실만 간결하고 친근한 존댓말로 말한다.
- 필요할 때만 문장 중간에 `<short pause>` 또는 `<laugh>` 같은 꺾쇠 태그를 전체 1~2개만 넣는다.
"""


# ═══════════════════════════════════════════════════════════════════════════
# 대본 텍스트 유틸
# ═══════════════════════════════════════════════════════════════════════════

_TURN_RE = re.compile(r"^\s*(수진|민재)\s*[:：]\s*(.*)$")


def parse_script(text: str) -> list[dict]:
    """`수진: ...` / `민재: ...` 대본 텍스트를 turn 리스트로 파싱한다."""
    turns: list[dict] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _TURN_RE.match(line)
        if m:
            turns.append({"speaker": m.group(1), "text": m.group(2).strip()})
        elif turns:
            turns[-1]["text"] = (turns[-1]["text"] + " " + line).strip()
    return [t for t in turns if t["text"]]


def script_to_text(turns: list[dict]) -> str:
    return "\n".join(f"{t['speaker']}: {t['text']}" for t in turns)


BRAND_END = "이상, 팟캐스트 오~이지였습니다!"
_BRAND_RE = re.compile(r"이상,\s*팟캐스트\s*오~?이지였습니다!?")


def normalize_script_ending(turns: list[dict], log=print) -> list[dict]:
    """마지막 줄이 민재의 브랜드 마무리('이상, 팟캐스트 오~이지였습니다!')로 끝나도록 정리한다.

    모델이 브랜드 문구를 수진 등 앞 턴에서 말하거나 뒤에 다른 대사를 덧붙이는 경우를 고친다.
    """
    turns = [{"speaker": t.get("speaker") or "수진", "text": str(t.get("text") or "").strip()} for t in turns]
    turns = [t for t in turns if t["text"]]
    if not turns:
        return turns
    last = turns[-1]
    m = _BRAND_RE.search(last["text"])
    if last["speaker"] == "민재" and m:
        # 마지막 민재 줄에 브랜드 문구가 이미 있으면, 뒤에 붙은 군말만 잘라낸다.
        if last["text"][m.end():].strip():
            last["text"] = last["text"][:m.end()].strip()
        return turns
    had_brand = False
    cleaned: list[dict] = []
    for t in turns:
        if _BRAND_RE.search(t["text"]):
            had_brand = True
            txt = re.sub(r"\s{2,}", " ", _BRAND_RE.sub("", t["text"])).strip(" ,·")
            if txt:
                cleaned.append({"speaker": t["speaker"], "text": txt})
        else:
            cleaned.append(t)
    turns = cleaned
    if not turns:
        turns = [{"speaker": "민재", "text": BRAND_END}]
    elif turns[-1]["speaker"] == "민재":
        txt = turns[-1]["text"].rstrip()
        if not txt.endswith(("!", ".", "?")):
            txt += "."
        turns[-1]["text"] = (txt + " " + BRAND_END).strip()
    else:
        turns.append({"speaker": "민재", "text": BRAND_END})
    log("  대본 마무리 보정: 브랜드 문구를 마지막 민재 줄 끝으로 맞춤")
    return turns


def clean_script(turns: list[dict], context_text: str = "", log=print) -> list[dict]:
    """표기 오류 교정 + 원문 맥락에 없는 모델류 토큰 경고."""
    out = []
    for t in turns:
        txt = sanitize_typos(t["text"].strip())
        if txt:
            out.append({"speaker": t["speaker"], "text": txt})
    if context_text:
        unknown = find_unknown_model_ids(script_to_text(out), context_text)
        if unknown:
            log(f"  ! 대본에 원문 맥락에 없는 모델류 토큰: {', '.join(unknown[:6])}")
    return out


REMINDER_TURNS = 2  # 대본에 넣는 리마인드 코너 턴 수(짝수 — 마지막 턴이 민재가 되도록)


def _reminder_brief(reminders: list[dict] | None) -> list[dict]:
    """meta["reminders"] → 대본 페이로드용 짧은 목록(리마인드가 없으면 빈 리스트)."""
    out: list[dict] = []
    for rm in reminders or []:
        if not isinstance(rm, dict):
            continue
        out.append({
            "kind": str(rm.get("kind") or "deadline"),
            "title": sanitize_typos(str(rm.get("title") or "")),
            "deadline": rm.get("deadline"),
            "days_left": rm.get("days_left"),
            "note": sanitize_typos(str(rm.get("note") or "")) or None,
            "from_date": rm.get("from_date"),
        })
    return out


def _reminder_outline_specs(brief_rem: list[dict]) -> list[str]:
    """outline 의 [리마인드] 2턴 골격 — reminders 를 앞뒤 묶음으로 나눠 담는다."""
    def _one(rm: dict) -> str:
        title = sanitize_typos(str(rm.get("title") or ""))
        if str(rm.get("kind")) == "updated":
            note = str(rm.get("note") or "원문 내용이 바뀌었어요")
            s = f"내용이 바뀐 소식 — {title} ({note})"
        else:
            s = f"마감 임박 — {title} (마감 {rm.get('deadline') or ''}, D-{rm.get('days_left')})"
        if rm.get("from_date"):
            s += f" [지난 방송 {rm.get('from_date')}]"
        return s

    mid = (len(brief_rem) + 1) // 2
    first = " / ".join(_one(r) for r in brief_rem[:mid])
    second = " / ".join(_one(r) for r in brief_rem[mid:])
    specs = [
        '[리마인드] "마지막으로 지난 방송에서 챙겨 둔 마감·변경 소식이에요" 같은 전환으로 리마인드 코너를 열고 첫 묶음을 짚는다: '
        + first,
    ]
    if second:
        specs.append(f"[리마인드] 나머지 리마인드를 짚고 마무리로 넘어간다: {second}")
    else:
        specs.append("[리마인드] 이 내용이 아직 챙길 일로 남아 있음을 한 번 더 강조하고 마무리로 넘어간다.")
    return specs


def build_script_user_payload(items: list[dict], date_iso: str, weekday_ko: str,
                              reminders: list[dict] | None = None) -> str:
    brief = []
    for i, r in enumerate(items, 1):
        sev = str(r.get("severity") or "").lower()
        brief.append({
            "no": i,
            "section": "신규 출시(launch)" if sev == "launch" else "변경·종료",
            "priority": r.get("grade") or r.get("priority") or "",
            "category": sev,
            "source": r.get("source_name") or r.get("source") or "",
            "title": sanitize_typos(str(r.get("title_ko") or r.get("title") or "")),
            "summary": [sanitize_typos(str(s)) for s in (r.get("summary_kr_3lines") or r.get("summary") or [])],
            "impact": sanitize_typos(str(r.get("impact_kr") or r.get("why_it_matters") or "")),
            "action": sanitize_typos(str(r.get("action_kr") or r.get("action") or "")),
            "deadline": r.get("deadline"),
            "days_left": r.get("days_left"),
            "models": r.get("affected") or r.get("models") or [],
            "replacement": r.get("replacement"),
        })
    payload: dict[str, Any] = {
        "date": date_iso,
        "weekday": weekday_ko,
        "items": brief,
    }
    brief_rem = _reminder_brief(reminders)
    if brief_rem:  # 리마인드가 없으면 기존 페이로드와 100% 동일(키 자체를 넣지 않는다)
        payload["reminders"] = brief_rem
    return json.dumps(payload, ensure_ascii=False)


def request_script(payload: str, api_key: str, models: list[str], timeout: int = 60) -> tuple[list[dict], str]:
    """Gemini 텍스트 모델로 2인 대본을 생성한다. (turns, model_used)"""
    last_err: Exception | None = None
    for model in models:
        url = f"{GEMINI_BASE}/{model}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": SCRIPT_SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": payload}]}],
            "generationConfig": {"temperature": 0.4, "maxOutputTokens": 8000},
        }
        try:
            r = requests.post(url, params={"key": api_key}, json=body, timeout=timeout)
        except requests.RequestException as e:
            last_err = e
            continue
        if r.status_code in (429, 500, 502, 503):
            # 무료 등급 일시 과부하 — 잠깐 쉬었다 같은 모델로 1회 더 시도
            last_err = RuntimeError(f"script HTTP {r.status_code}: {r.text[:200]}")
            time.sleep(2.0)
            try:
                r = requests.post(url, params={"key": api_key}, json=body, timeout=timeout)
            except requests.RequestException as e:
                last_err = e
                continue
        if r.status_code == 404:
            last_err = RuntimeError(f"script model not found: {model}")
            continue
        if r.status_code >= 400:
            last_err = RuntimeError(f"script HTTP {r.status_code}: {r.text[:200]}")
            continue
        data = r.json()
        cands = data.get("candidates") or []
        text = ""
        if cands:
            parts = (cands[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts)
        turns = parse_script(text)
        if len(turns) >= 4:
            return turns, model
        last_err = RuntimeError(f"script too short from {model}: {len(turns)} turns")
    raise RuntimeError(f"대본 생성 실패: {last_err}")


SCRIPT_MIN_CHARS = 2150   # 대본 목표 하한(발화 글자 수 기준 · 말로 약 4:30)
SCRIPT_MAX_CHARS = 2600   # 대본 절대 상한(말로 약 5:30)
SCRIPT_TARGET_CHARS = 2380
SCRIPT_LENGTH_RETRIES = 2 # 분량이 범위 밖이면 최대 2번 더 요청


def _turn_budget(payload: str) -> tuple[int, int, int, int]:
    """payload(JSON)의 항목 수로 22~28턴 대본의 턴 배분을 계산한다.

    반환: (변경 항목 수, 신규 항목 수, 변경 항목당 턴, 신규 항목당 턴). 총 턴 = 인사 2 + 변경×pc + (전환 1 + 신규×pl) + 마무리 2.
    """
    try:
        items = json.loads(payload).get("items") or []
    except Exception:
        items = []
    n_change = sum(1 for it in items if str(it.get("category") or "").lower() != "launch")
    n_launch = sum(1 for it in items if str(it.get("category") or "").lower() == "launch")
    if not items:
        return 4, 1, 4, 3
    base = 2 + 2 + (1 if n_launch else 0)
    budget = max(8, 28 - base)
    pc = 4 if n_change else 0
    pl = 3 if n_launch else 0
    while n_change * pc + n_launch * pl > budget:
        if pc > 2 and n_change:
            pc -= 1
        elif pl > 2 and n_launch:
            pl -= 1
        else:
            break
    return n_change, n_launch, pc, pl


def build_script_outline(items: list[dict], pc: int | None = None, pl: int | None = None,
                         reminders: list[dict] | None = None) -> list[str]:
    """대본 턴별 골격(`3. 수진: [변경·종료] ...`) — 모델이 턴 수·순서·분량을 지키도록 명시한다.

    항상 변경·종료 항목 먼저, 신규 출시(launch) 항목은 전환 멘트 뒤에 온다. 마지막 턴은 민재.
    reminders 가 있으면 항목 뒤·마무리 앞에 [리마인드] 2턴이 들어간다(없으면 기존과 100% 동일).
    """
    change = [r for r in items if str(r.get("severity") or "").lower() != "launch"]
    launch = [r for r in items if str(r.get("severity") or "").lower() == "launch"]
    brief_rem = _reminder_brief(reminders)
    if pc is None or pl is None:
        pc, pl = _plan_turns(len(change), len(launch))

    def _title(r: dict) -> str:
        return sanitize_typos(str(r.get("title_ko") or r.get("title") or ""))

    def _summ(r: dict) -> list[str]:
        return [sanitize_typos(str(s)) for s in (r.get("summary_kr_3lines") or r.get("summary") or []) if str(s).strip()]

    specs: list[str] = []
    specs.append("인사: 날짜·요일과 함께 '개발자 출근길 5분 브리핑, 팟캐스트 오~이지입니다. 저는 수진이고요.'를 말한다.")
    if not items and brief_rem:
        specs.append("오늘 안내: 오늘 새로 선별된 변경은 없고, 지난 방송에서 챙겨 둔 마감·변경 소식을 리마인드로 다시 짚는다는 흐름을 말한다.")
    else:
        toc = (f"오늘 목차: 변경·종료 {len(change)}건" + (f", 신규 출시 {len(launch)}건" if launch else "")
               + ". 변경·종료부터 먼저 보고 신규는 뒤에 소개한다는 흐름을 말한다.")
        if brief_rem:
            toc += " 마지막에 지난 방송에서 챙길 마감·바뀐 소식을 리마인드로 다시 짚는다고 덧붙인다."
        specs.append(toc)
    for r in change:
        t, summ = _title(r), _summ(r)
        impact = sanitize_typos(str(r.get("impact_kr") or ""))
        action = sanitize_typos(str(r.get("action_kr") or ""))
        detail = " / ".join(summ[:2]) if summ else t
        steps = [
            f"[변경·종료] 무엇이 바뀌는지·대상·시행일(남은 일수)을 소개: {t}",
            f"[변경·종료] 대상 범위·구체 수치·모델 ID(원문 표기 그대로): {detail}",
            f"[변경·종료] 실무 영향: {impact}",
            f"[변경·종료] 지금 할 일: {action}",
        ]
        if pc >= 5:
            extra = summ[2] if len(summ) > 2 else (summ[0] if summ else action)
            steps.insert(2, f"[변경·종료] 배경·맥락 보충: {extra}")
        if pc >= 6:
            steps.insert(4, "[변경·종료] 체크포인트: 시행일과 남은 일수(days_left)를 다시 짚어 주의를 환기한다.")
        if pc == 3:
            steps = [steps[0], f"{steps[1]} 실무 영향: {impact}", steps[-1]]
        elif pc <= 2:
            steps = [steps[0], f"실무 영향과 지금 할 일: {impact} {action}"]
        specs.extend(steps[:pc])
    if launch:
        specs.append("전환 멘트: '자, 이제 새로 나온 것도 볼게요' 같은 자연스러운 한 마디로 신규 출시로 넘어간다.")
        for r in launch:
            t, summ = _title(r), _summ(r)
            action = sanitize_typos(str(r.get("action_kr") or ""))
            impact = sanitize_typos(str(r.get("impact_kr") or ""))
            steps = [
                f"[신규 출시] 무엇이 나왔는지 소개: {t}",
                f"[신규 출시] 가격·한도·컨텍스트·지원 범위 같은 구체 사실: {' / '.join(summ[:2]) if summ else t}",
                f"[신규 출시] 써볼지 판단할 포인트(체크): {action}",
            ]
            if pl >= 4:
                steps.insert(2, f"[신규 출시] 실무 영향·기대 효과: {impact}")
            if pl >= 5:
                steps.append(f"[신규 출시] 남은 사실 보충: {summ[2] if len(summ) > 2 else action}")
            if pl <= 2:
                steps = [steps[0], f"가격·한도 같은 구체 사실과 써볼지 판단 포인트: {steps[1].split(': ', 1)[-1]} {action}"]
            specs.extend(steps[:pl])
    if brief_rem:
        specs.extend(_reminder_outline_specs(brief_rem))
    specs.append("마무리: 오늘 핵심을 한 줄로 정리하고 내일 아침에 다시 찾아오겠다는 인사를 한다.")
    specs.append("마지막 인사: '이상, 팟캐스트 오~이지였습니다!'")

    if len(specs) % 2 == 1:
        specs.append("짧은 여운 한 마디: 오늘 챙길 일을 다시 한 번 응원하며 마무리한다.")
    lines: list[str] = []
    for i, sp in enumerate(specs, 1):
        who = "수진" if i % 2 == 1 else "민재"
        lines.append(f"{i}. {who}: {sp}")
    # 마지막 턴은 반드시 민재
    if lines and not lines[-1].startswith(f"{len(lines)}. 민재:"):
        lines[-1] = lines[-1].replace(". 수진:", ". 민재:", 1)
        if len(lines) >= 2:
            lines[-2] = lines[-2].replace(". 민재:", ". 수진:", 1)
    return lines


def _plan_turns(n_change: int, n_launch: int) -> tuple[int, int]:
    """22~28턴에 들어가는 항목당 턴 수 (pc, pl). 홀수 턴이면 outline이 여운 한 마디를 더해 짝수(마지막=민재)로 맞춘다."""
    if n_change + n_launch == 0:
        return 0, 0
    pc = 4 if n_change else 0
    pl = 3 if n_launch else 0

    def total() -> int:
        return 2 + n_change * pc + ((1 + n_launch * pl) if n_launch else 0) + 2

    while total() > 28:
        if n_launch and pl > 2:
            pl -= 1
        elif n_change and pc > 2:
            pc -= 1
        else:
            break
    while total() < 22:
        if n_change and pc < 6:
            pc += 1
        elif n_launch and pl < 5:
            pl += 1
        else:
            break
    return pc, pl


# ═══════════════════════════════════════════════════════════════════════════
# 항목별 챕터 — 대본 turns를 항목 블록으로 나누고, 블록별 TTS 길이로 실제 시작 시각을 계산
# ═══════════════════════════════════════════════════════════════════════════

_MARKER_STOP = {"api", "apis", "model", "models", "the", "and", "for", "with", "from", "this", "that",
                "openai", "together"}  # 제공자 이름은 별도로 vendor로 확인


def chapter_label(title: str, vendor: str = "", max_len: int = 26) -> str:
    """항목 제목 → 챕터 칩에 쓸 짧은 라벨 (예: 'gpt-5.5-cyber-preview 종료')."""
    t = sanitize_typos(str(title or "")).strip()
    v = str(vendor or "").strip()
    if v and t.lower().startswith(v.lower()):
        rest = t[len(v):].lstrip(" :·—-—").strip()
        if rest:
            t = rest
    t = re.sub(r"\(retirement\)", "", t)
    t = re.sub(r",?\s*\d{4}-\d{2}-\d{2}\s*", " ", t)
    t = re.sub(r"\s*,\s*(종료|셧다운|은퇴)\s*$", r" \1", t)
    t = re.sub(r"\s*모델\s*(종료|셧다운|은퇴)\s*$", r" \1", t)
    t = re.sub(r"\s+", " ", t).strip(" ,·—-—")
    if len(t) > max_len:
        cut = t[: max_len - 1]
        for sep in (" ", "·", ","):
            idx = cut.rfind(sep)
            if idx >= max_len // 2:
                cut = cut[:idx]
                break
        t = cut.rstrip(" ,·—-—") + "…"
    return t or str(title or "").strip()[:max_len] or "항목"


def _item_markers(item: dict) -> list[str]:
    """항목의 대본 등장 여부를 확인할 표지 토큰(모델 ID·라틴 단어·벤더 이름)."""
    toks: list[str] = []
    for m in (item.get("affected") or item.get("models") or []):
        s = str(m).strip().lower()
        if len(s) >= 3 and " " not in s:
            toks.append(s)
    for key in ("title_ko", "title", "original_title"):
        for w in re.findall(r"[A-Za-z][A-Za-z0-9._\-]{2,}", sanitize_typos(str(item.get(key) or ""))):
            toks.append(w.lower())
    for s in (item.get("summary_kr_3lines") or item.get("summary") or []):
        for w in re.findall(r"[A-Za-z][A-Za-z0-9._\-]{3,}", str(s)):
            toks.append(w.lower())
    out: list[str] = []
    for t in toks:
        if len(t) >= 3 and t not in _MARKER_STOP and t not in out:
            out.append(t)
    v = str(item.get("vendor") or "").strip().lower()
    if v and v not in out:
        out.append(v)
    return out


def plan_chapter_blocks(turns: list[dict], items: list[dict], reminders: list[dict] | None = None) -> list[dict] | None:
    """대본 turns를 항목 블록으로 나눈다(인트로 2턴 → 변경 항목 × pc → 전환+신규 × pl → [리마인드] → 아웃트로).

    build_script_outline 과 같은 턴 배분을 쓰며, 생성된 대본이 그 구조와 맞고 각 블록에 그 항목의
    표지 토큰이 실제로 등장하는지 확인한다. 조금이라도 어긋나면 None(그날은 챕터 생략).
    reminders 가 있으면 마무리 앞에 kind="reminder" 블록(REMINDER_TURNS 턴)이 들어간다.
    반환 블록: {kind: intro|item|reminder|outro, item, item_index(1-based), turn_start, turn_end}
    """
    brief_rem = _reminder_brief(reminders)
    rem_turns = REMINDER_TURNS if brief_rem else 0
    if not turns or (not items and not rem_turns):
        return None
    change = [(i + 1, r) for i, r in enumerate(items) if str(r.get("severity") or "").lower() != "launch"]
    launch = [(i + 1, r) for i, r in enumerate(items) if str(r.get("severity") or "").lower() == "launch"]
    pc, pl = _plan_turns(len(change), len(launch))
    need = 2 + len(change) * pc + ((1 + len(launch) * pl) if launch else 0) + rem_turns
    n = len(turns)
    if n < need + 1:  # 최소한 아웃트로 한 턴은 있어야 한다
        return None
    blocks: list[dict] = [{"kind": "intro", "item": None, "item_index": None, "turn_start": 0, "turn_end": 2}]
    i = 2
    for idx, r in change:
        blocks.append({"kind": "item", "item": r, "item_index": idx, "turn_start": i, "turn_end": i + pc})
        i += pc
    if launch:
        trans_start = i
        i += 1
        for j, (idx, r) in enumerate(launch):
            start = trans_start if j == 0 else i
            end = (trans_start + 1 + pl) if j == 0 else i + pl
            blocks.append({"kind": "item", "item": r, "item_index": idx, "turn_start": start, "turn_end": end})
            i = end
    if rem_turns:
        blocks.append({"kind": "reminder", "item": None, "item_index": None,
                       "turn_start": i, "turn_end": i + rem_turns})
        i += rem_turns
    blocks.append({"kind": "outro", "item": None, "item_index": None, "turn_start": i, "turn_end": n})
    # 정합성 검증: 각 항목 블록에 그 항목의 표지 토큰이 등장해야 한다
    for b in blocks:
        if b["kind"] != "item":
            continue
        seg = " ".join(str(turns[k].get("text") or "") for k in range(b["turn_start"], b["turn_end"])).lower()
        markers = _item_markers(b["item"])
        if not markers or not any(m in seg for m in markers):
            return None
    return blocks


def build_script_payload(items: list[dict], date_iso: str, weekday_ko: str,
                         reminders: list[dict] | None = None) -> str:
    """generate_daily_audio용 payload(기본 payload + outline).

    reminders 가 없으면 기존과 100% 동일한 문자열을 만든다.
    """
    payload = build_script_user_payload(items, date_iso, weekday_ko, reminders)
    try:
        obj = json.loads(payload)
        obj["outline"] = build_script_outline(items, reminders=reminders)
        return json.dumps(obj, ensure_ascii=False)
    except Exception:
        return payload


def _payload_reminder_turns(payload: str) -> int:
    """payload(JSON)에 reminders 가 있으면 리마인드 코너 턴 수를 돌려준다(없으면 0)."""
    try:
        obj = json.loads(payload)
    except Exception:
        return 0
    return REMINDER_TURNS if obj.get("reminders") else 0


def request_script_with_length(payload: str, api_key: str, models: list[str], log=print) -> tuple[list[dict], str]:
    """5분 분량(2,100~2,500자)에 맞을 때까지 최대 1+SCRIPT_LENGTH_RETRIES 번 대본을 요청한다.

    범위 안이면 바로 반환, 끝까지 범위 밖이면 목표(2,380자)에 가장 가까운 초안을 쓴다.
    리마인드만 있는 날(선별 0건 + reminders)은 짧은 호흡의 리마인드 방송이므로 길이 재요청 없이 한 번에 쓴다.
    """
    n_change, n_launch, pc, pl = _turn_budget(payload)
    rem_turns = _payload_reminder_turns(payload)
    try:
        _obj = json.loads(payload)
    except Exception:
        _obj = {}
    reminder_only = bool(_obj.get("reminders")) and not (_obj.get("items") or [])
    total_turns = 2 + n_change * pc + ((1 + n_launch * pl) if n_launch else 0) + rem_turns + 2
    structure = (f"인사 2턴 + 변경·종료 {n_change}건 × {pc}턴 = {n_change * pc}턴"
                 + (f" + 전환 1턴 + 신규 출시 {n_launch}건 × {pl}턴 = {1 + n_launch * pl}턴" if n_launch else "")
                 + (f" + 리마인드 {rem_turns}턴" if rem_turns else "")
                 + " + 마무리 2턴")
    best: tuple[int, list[dict], str] | None = None
    extra = ""
    for attempt in range(1 + SCRIPT_LENGTH_RETRIES):
        turns, model = request_script(payload + extra, api_key, models)
        chars = sum(len(t["text"]) for t in turns)
        log(f"  대본 초안 {attempt + 1}: {len(turns)}턴 · {chars}자 · model={model}")
        if best is None or abs(chars - SCRIPT_TARGET_CHARS) < abs(best[0] - SCRIPT_TARGET_CHARS):
            best = (chars, turns, model)
        if reminder_only:
            return turns, model
        if SCRIPT_MIN_CHARS <= chars <= SCRIPT_MAX_CHARS and 22 <= len(turns) <= 30:
            return turns, model
        if chars < SCRIPT_MIN_CHARS or len(turns) < 22:
            extra = (f"\n\n[분량 보정] 앞 초안은 발화 기준 {chars}자·{len(turns)}턴으로 목표(발화 2,100~2,500자, 22~28턴)에 미달한다. "
                     f"턴 수를 정확히 {total_turns}턴으로 맞춰라: {structure}. "
                     "각 턴은 두 문장(80~100자)으로 길게 풀어 말하고, 항목은 하나도 빠뜨리지 마라. "
                     "발화 기준 2,200~2,450자로 다시 써라.")
        else:
            extra = (f"\n\n[분량 보정] 앞 초안은 발화 기준 {chars}자로 목표 2,100~2,500자를 넘긴다. 항목은 그대로 모두 다루되 "
                     "군말과 반복을 덜어 발화 기준 2,200~2,450자로 다시 써라.")
    assert best is not None
    return best[1], best[2]


# ═══════════════════════════════════════════════════════════════════════════
# Gemini TTS (멀티스피커)
# ═══════════════════════════════════════════════════════════════════════════

def build_tts_body(turns: list[dict], *, mp3_direct: bool = False) -> dict:
    key_by_name = {s["name"]: s for s in SPEAKERS}
    parts = []
    for t in turns:
        sp = key_by_name.get(t["speaker"]) or SPEAKERS[0]
        parts.append({
            "text": t["text"],
            "speechMetadata": {"speaker": sp["key"], "style": sp["style"]},
        })
    gen_cfg: dict[str, Any] = {
        "responseModalities": ["AUDIO"],
        "speechConfig": {
            "multiSpeakerVoiceConfig": {
                "speakerVoiceConfigs": [
                    {"speaker": s["key"], "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": s["voice"]}}}
                    for s in SPEAKERS
                ]
            }
        },
    }
    if mp3_direct:
        gen_cfg["responseFormat"] = {"audio": {"mimeType": "AUDIO_MP3", "sampleRate": 44100}}
    return {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": gen_cfg,
    }


def _extract_audio(data: dict) -> tuple[bytes, str]:
    cands = data.get("candidates") or []
    if not cands:
        fb = data.get("promptFeedback") or {}
        raise RuntimeError(f"TTS 후보 없음: {str(fb)[:200]}")
    parts = (cands[0].get("content") or {}).get("parts") or []
    chunks: list[bytes] = []
    mime = ""
    for p in parts:
        inline = p.get("inlineData") or p.get("inline_data") or {}
        b64 = inline.get("data")
        if not b64:
            continue
        chunks.append(base64.b64decode(b64))
        mime = inline.get("mimeType") or inline.get("mime_type") or mime
    if not chunks:
        raise RuntimeError("TTS 응답에 inlineData 오디오가 없음")
    return b"".join(chunks), mime or "audio/wav"


def _resolve_tts_models(models: list[str] | None) -> list[str]:
    """synthesize_turns 가 시도하는 모델 순서(요청 모델 먼저, 기본 폴백 포함)."""
    return [m for m in (models or ([TTS_MODEL] if TTS_MODEL else []) + DEFAULT_TTS_MODELS) if m]


def make_tts_chunk_record(chunk: int, chars: int, requested_model: str, used_model: str | None,
                          attempts: int, ms: int, ok: bool) -> dict:
    """TTS 조각(블록) 1회 합성 기록 — 진단용 기준선 계측(logging only).

    chunk(순번) · chars(글자 수) · requested_model(요청 모델) · used_model(성공 모델) ·
    fallback(requested != used) · attempts(시도 HTTP 횟수) · ms(소요 ms) · ok(성공 여부).
    실패한 조각은 ok=False · used_model=None · fallback=False 로 남긴다.
    """
    return {
        "chunk": int(chunk),
        "chars": int(chars),
        "requested_model": requested_model or "",
        "used_model": used_model if ok else None,
        "fallback": bool(ok and used_model is not None and used_model != requested_model),
        "attempts": int(attempts),
        "ms": max(0, int(ms)),
        "ok": bool(ok),
    }


def summarize_tts_chunks(chunks: list[dict]) -> dict:
    """조각 기록 목록 → 요약 {chunks, fallbacks, failures, avg_ms, p95_ms}."""
    rows = [c for c in (chunks or []) if isinstance(c, dict)]
    n = len(rows)
    fallbacks = sum(1 for c in rows if c.get("fallback"))
    failures = sum(1 for c in rows if not c.get("ok", True))
    ms_values = sorted(max(0, int(c.get("ms") or 0)) for c in rows)
    if not n:
        return {"chunks": 0, "fallbacks": 0, "failures": 0, "avg_ms": 0, "p95_ms": 0}
    avg_ms = int(round(sum(ms_values) / n))
    rank = max(1, math.ceil(0.95 * n))  # nearest-rank p95
    p95_ms = ms_values[min(rank, n) - 1]
    return {"chunks": n, "fallbacks": fallbacks, "failures": failures,
            "avg_ms": avg_ms, "p95_ms": int(p95_ms)}


def max_tts_chunk_ms(chunks: list[dict]) -> int:
    return max((max(0, int(c.get("ms") or 0)) for c in (chunks or []) if isinstance(c, dict)), default=0)


def format_tts_chunk_summary_line(chunks: list[dict], summary: dict | None = None) -> str:
    """실행 로그용 한국어 한 줄 요약: `TTS 조각 8개 · 폴백 5 · 실패 0 · 평균 1.24s · 최대 2.8s`"""
    s = summary or summarize_tts_chunks(chunks)
    avg_s = float(s.get("avg_ms") or 0) / 1000.0
    max_s = max_tts_chunk_ms(chunks) / 1000.0
    return (f"TTS 조각 {int(s.get('chunks') or 0)}개 · 폴백 {int(s.get('fallbacks') or 0)} · "
            f"실패 {int(s.get('failures') or 0)} · 평균 {avg_s:.2f}s · 최대 {max_s:.1f}s")


def _with_chunk_diagnostics(diag: dict | None, chunks: list[dict]) -> dict:
    """기존 diagnostics 키를 유지한 채 chunks 목록과 summary 를 병합한다."""
    out = dict(diag or {})
    out["chunks"] = list(chunks or [])
    out["summary"] = summarize_tts_chunks(list(chunks or []))
    return out


def _renumber_chunks(chunks: list[dict]) -> list[dict]:
    """여러 합성 단계(챕터 블록 → 조각 폴백)를 합친 기록의 chunk 순번을 1..N 으로 맞춘다."""
    for i, c in enumerate(chunks, 1):
        c["chunk"] = i
    return chunks


def synthesize_turns(turns: list[dict], api_key: str, models: list[str] | None = None,
                     timeout: int = 300, log=print) -> dict:
    """2인 대화 turns → 오디오 바이트. {'audio': bytes, 'mime': str, 'model': str, 'mp3_direct': bool}

    로깅용으로 requested_model(첫 요청 모델) · attempts(HTTP 시도 횟수) · ms(소요 ms)도 함께 담는다.
    실패 예외에는 같은 값을 tts_attempts·tts_ms·requested_model 속성으로 붙인다.
    """
    mp3_direct = shutil.which("ffmpeg") is None
    models = _resolve_tts_models(models)
    requested_model = models[0] if models else ""
    last_err: Exception | None = None
    attempts = 0
    started = time.monotonic()
    for model in models:
        url = f"{GEMINI_BASE}/{model}:generateContent"
        body = build_tts_body(turns, mp3_direct=mp3_direct)
        try:
            attempts += 1
            r = requests.post(url, params={"key": api_key}, json=body, timeout=timeout)
        except requests.RequestException as e:
            last_err = e
            continue
        if r.status_code == 404:
            last_err = RuntimeError(f"TTS model not found: {model}")
            continue
        if r.status_code == 400 and mp3_direct:
            # responseFormat 형식이 다르면 기본 WAV 로 재시도
            body = build_tts_body(turns, mp3_direct=False)
            attempts += 1
            r = requests.post(url, params={"key": api_key}, json=body, timeout=timeout)
            if r.status_code < 400:
                mp3_direct = False
        if r.status_code >= 400:
            last_err = RuntimeError(f"TTS HTTP {r.status_code} ({model}): {r.text[:300]}")
            log(f"  ! TTS 실패 {model}: HTTP {r.status_code}")
            continue
        try:
            audio, mime = _extract_audio(r.json())
        except Exception as e:
            last_err = e
            continue
        log(f"  TTS 성공: model={model} · mime={mime} · {len(audio):,} bytes")
        return {"audio": audio, "mime": mime, "model": model, "mp3_direct": mp3_direct,
                "requested_model": requested_model, "attempts": attempts,
                "ms": int(round((time.monotonic() - started) * 1000))}
    err = RuntimeError(f"TTS 합성 실패: {last_err}")
    err.tts_attempts = attempts  # type: ignore[attr-defined]
    err.tts_ms = int(round((time.monotonic() - started) * 1000))  # type: ignore[attr-defined]
    err.requested_model = requested_model  # type: ignore[attr-defined]
    raise err


# ═══════════════════════════════════════════════════════════════════════════
# TTS 분할 합성 — 5분 대본은 한 번에 합성하면 잘림·타임아웃 위험이 있어
# 턴 경계에서 ~1,300자 조각으로 나눠 합성하고 ffmpeg으로 이어 붙인다.
# ═══════════════════════════════════════════════════════════════════════════

TTS_CHUNK_CHARS = 1300          # 조각 목표 글자 수 (5분 대본 ≈ 2,300자 → 2~3조각)
TTS_CHUNK_GAP_SEC = 0.15        # 조각 사이 무음 간격
MP3_BITRATE = "48k"             # mono 24 kHz 48 kbps (5분 ≈ 1.8 MB)


def split_turns_for_tts(turns: list[dict], max_chars: int = TTS_CHUNK_CHARS) -> list[list[dict]]:
    """대본 turns를 턴 경계에서 max_chars 안팠의 조각으로 나눈다. 한 조각도 max_chars를 넘지 않게 한다."""
    chunks: list[list[dict]] = []
    cur: list[dict] = []
    n = 0
    for t in turns:
        L = len(t.get("text") or "")
        if cur and n + L > max_chars:
            chunks.append(cur)
            cur, n = [], 0
        cur.append(t)
        n += L
    if cur:
        chunks.append(cur)
    return chunks


def _decode_to_pcm(audio: bytes, mime: str, mp3_direct: bool, ffmpeg: str) -> bytes:
    """TTS 오디오 조각을 mono 24 kHz 16-bit LE PCM 으로 디코딩한다."""
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "chunk_in"
        if mp3_direct or _looks_like_mp3(audio):
            src = Path(td) / "chunk_in.mp3"
            src.write_bytes(audio)
        elif audio[:4] == b"RIFF" or (mime or "").lower().startswith("audio/wav"):
            src = Path(td) / "chunk_in.wav"
            src.write_bytes(audio)
        else:
            src = Path(td) / "chunk_in.wav"
            src.write_bytes(_wav_bytes_from_raw(audio))
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(src),
               "-ac", "1", "-ar", "24000", "-f", "s16le", "-acodec", "pcm_s16le", "-"]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg 조각 디코딩 실패: {proc.stderr.decode('utf-8', 'ignore').strip()[:200]}")
        return proc.stdout


def synthesize_script_audio(turns: list[dict], api_key: str, models: list[str] | None = None,
                            timeout: int = 300, log=print) -> dict:
    """5분 대본 turns → 하나의 오디오.

    턴 경계에서 TTS_CHUNK_CHARS 조각으로 나눠 합성(조각마다 flash-tts → flash-lite 폴백, 1회 재시도)하고
    ffmpeg으로 PCM을 이어 붙여 하나의 WAV 바이트로 돌려준다(이후 encode_to_mp3 가 48 kbps MP3 인코딩).

    조각별 성공/폴백 기록(chunk_logs)과 요약을 함께 돌려주고, 반환 diagnostics 에
    chunks·summary 를 담는다. 실패 예외에는 chunk_logs·diagnostics 를 속성으로 붙인다.
    """
    chunks = split_turns_for_tts(turns)
    ffmpeg = shutil.which("ffmpeg")
    model_list = _resolve_tts_models(models)
    requested_model = model_list[0] if model_list else ""
    if len(chunks) <= 1 or ffmpeg is None:
        chars = sum(len(t.get("text") or "") for t in turns)
        started = time.monotonic()
        try:
            synth = synthesize_turns(turns, api_key, models=models, timeout=timeout, log=log)
        except Exception as e:
            ms = int(getattr(e, "tts_ms", int(round((time.monotonic() - started) * 1000))))
            logs = [make_tts_chunk_record(1, chars, getattr(e, "requested_model", requested_model),
                                          None, int(getattr(e, "tts_attempts", 1)), ms, False)]
            try:
                e.chunk_logs = logs  # type: ignore[attr-defined]
                e.diagnostics = _with_chunk_diagnostics(
                    {"chapter_mode": "chunked", "models_requested": model_list}, logs)  # type: ignore[attr-defined]
            except Exception:
                pass
            raise
        ms = int(synth.get("ms", int(round((time.monotonic() - started) * 1000))))
        logs = [make_tts_chunk_record(1, chars, synth.get("requested_model") or requested_model,
                                      synth["model"], int(synth.get("attempts", 1)), ms, True)]
        synth["chunks"] = 1
        synth["models"] = [synth["model"]]
        synth["chunk_logs"] = logs
        synth["diagnostics"] = _with_chunk_diagnostics(
            {"chapter_mode": "chunked", "models_requested": model_list}, logs)
        return synth
    log(f"  TTS 분할 합성: {len(turns)}턴 → {len(chunks)}조각 "
        f"({', '.join(str(sum(len(t['text']) for t in c)) for c in chunks)}자)")
    results: list[dict] = []
    chunk_logs: list[dict] = []
    for i, ch in enumerate(chunks, 1):
        chars = sum(len(t.get("text") or "") for t in ch)
        got = None
        last_err: Exception | None = None
        total_attempts = 0
        total_ms = 0
        for attempt in (1, 2):
            started = time.monotonic()
            try:
                got = synthesize_turns(ch, api_key, models=models, timeout=timeout, log=log)
                total_attempts += int(got.get("attempts", 1))
                total_ms += int(got.get("ms", int(round((time.monotonic() - started) * 1000))))
                break
            except Exception as e:  # 조각 하나 실패 시 1회 재시도, 그래도 안 되면 전체 실패
                last_err = e
                total_attempts += int(getattr(e, "tts_attempts", 1))
                total_ms += int(getattr(e, "tts_ms", int(round((time.monotonic() - started) * 1000))))
                log(f"  ! TTS 조각 {i}/{len(chunks)} 실패(시도 {attempt}/2): {e}")
        if got is None:
            chunk_logs.append(make_tts_chunk_record(i, chars, requested_model, None,
                                                    total_attempts, total_ms, False))
            err = RuntimeError(f"TTS 조각 {i}/{len(chunks)} 합성 실패: {last_err}")
            try:
                err.chunk_logs = chunk_logs  # type: ignore[attr-defined]
                err.diagnostics = _with_chunk_diagnostics(
                    {"chapter_mode": "chunked", "models_requested": model_list}, chunk_logs)  # type: ignore[attr-defined]
            except Exception:
                pass
            raise err
        results.append(got)
        chunk_logs.append(make_tts_chunk_record(i, chars, got.get("requested_model") or requested_model,
                                                got["model"], total_attempts, total_ms, True))
    gap = b"\x00\x00" * int(24000 * TTS_CHUNK_GAP_SEC)
    pcm = gap.join(_decode_to_pcm(r["audio"], r["mime"], bool(r.get("mp3_direct")), ffmpeg) for r in results)
    wav = _wav_bytes_from_raw(pcm, rate=24000, channels=1)
    models_used: list[str] = []
    for r in results:
        if r["model"] not in models_used:
            models_used.append(r["model"])
    log(f"  TTS 조각 합침: {len(results)}조각 · {len(pcm):,} bytes PCM · models={','.join(models_used)}")
    return {"audio": wav, "mime": "audio/wav", "model": ",".join(models_used), "mp3_direct": False,
            "chunks": len(chunks), "models": models_used, "chunk_logs": chunk_logs,
            "diagnostics": _with_chunk_diagnostics(
                {"chapter_mode": "chunked", "models_requested": model_list}, chunk_logs)}


class ChapterSynthesisError(RuntimeError):
    """항목 블록별 TTS 합성이 실패했을 때(→ 기존 조각 합성으로 폴백)."""


PCM_RATE = 24000
PCM_BYTES_PER_SEC = PCM_RATE * 2  # mono 16-bit LE
_BLOCK_LABELS = {"intro": "오프닝", "outro": "마무리", "reminder": "리마인드"}


def _block_label(kind: str) -> str:
    return _BLOCK_LABELS.get(str(kind or "")) or str(kind or "블록")


def synthesize_chaptered_audio(turns: list[dict], blocks: list[dict], api_key: str,
                               models: list[str] | None = None, timeout: int = 300,
                               log=print) -> dict:
    """항목 블록별로 TTS를 따로 합성하고, 실제 PCM 길이 + 무음 간격으로 챕터 시작 시각을 계산한다.

    챕터 시각은 추정 비율이 아니라 그 블록의 실제 합성 오디오 길이에서 나온다.
    블록 하나라도 합성에 실패하면 ChapterSynthesisError → 호출자가 기존 조각 합성으로 폴백(챕터 없음).
    """
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None or not blocks:
        raise ChapterSynthesisError("ffmpeg 없음 또는 블록 없음")
    model_list = [m for m in ([TTS_MODEL] if TTS_MODEL else []) + (models or DEFAULT_TTS_MODELS) if m]
    # 중복 모델 제거(순서 유지)
    seen: set[str] = set()
    model_list = [m for m in model_list if not (m in seen or seen.add(m))]
    log(f"  TTS 챕터별 합성: {len(blocks)}블록 · models={','.join(model_list)}")
    requested_model = model_list[0] if model_list else ""
    results: list[dict] = []
    chunk_logs: list[dict] = []
    for bi, b in enumerate(blocks, 1):
        seg = turns[b["turn_start"]:b["turn_end"]]
        chars = sum(len(t.get("text") or "") for t in seg)
        got = None
        last_err: Exception | None = None
        total_attempts = 0
        total_ms = 0
        for attempt in (1, 2):
            started = time.monotonic()
            try:
                got = synthesize_turns(seg, api_key, models=model_list, timeout=timeout, log=log)
                total_attempts += int(got.get("attempts", 1))
                total_ms += int(got.get("ms", int(round((time.monotonic() - started) * 1000))))
                break
            except Exception as e:  # noqa: BLE001 — 블록 실패 → 1회 재시도, 그래도 실패하면 폴백
                last_err = e
                total_attempts += int(getattr(e, "tts_attempts", 1))
                total_ms += int(getattr(e, "tts_ms", int(round((time.monotonic() - started) * 1000))))
                log(f"  ! TTS 블록 {bi}/{len(blocks)} 실패(시도 {attempt}/2): {e}")
                if attempt == 1:
                    time.sleep(1.5)
        if got is None:
            chunk_logs.append(make_tts_chunk_record(bi, chars, requested_model, None,
                                                    total_attempts, total_ms, False))
            err = ChapterSynthesisError(f"TTS 블록 {bi}/{len(blocks)} 합성 실패: {last_err}")
            try:
                err.chunk_logs = chunk_logs  # type: ignore[attr-defined]
                err.diagnostics = _with_chunk_diagnostics(
                    {"chapter_mode": "per-block", "chapter_fallback": True,
                     "models_requested": model_list}, chunk_logs)  # type: ignore[attr-defined]
            except Exception:
                pass
            raise err
        pcm = _decode_to_pcm(got["audio"], got["mime"], bool(got.get("mp3_direct")), ffmpeg)
        sec = len(pcm) / float(PCM_BYTES_PER_SEC)
        results.append({"block": b, "pcm": pcm, "sec": sec, "model": got["model"],
                        "fallback": got["model"] != model_list[0],
                        "chars": chars})
        chunk_logs.append(make_tts_chunk_record(bi, chars, got.get("requested_model") or requested_model,
                                                got["model"], total_attempts, total_ms, True))
        log(f"  TTS 블록 {bi}/{len(blocks)}: {b['kind']} · "
            f"{chapter_label(b['item'].get('title_ko') or b['item'].get('title'), b['item'].get('vendor', '')) if b['item'] else _block_label(b['kind'])} · "
            f"{sec:.2f}s · model={got['model']} · {results[-1]['chars']}자")
    gap = b"\x00\x00" * int(PCM_RATE * TTS_CHUNK_GAP_SEC)
    starts: list[float] = []
    cur = 0.0
    for idx, r in enumerate(results):
        if idx > 0:
            cur += TTS_CHUNK_GAP_SEC
        starts.append(round(cur, 2))
        cur += r["sec"]
    pcm_all = gap.join(r["pcm"] for r in results)
    wav = _wav_bytes_from_raw(pcm_all, rate=PCM_RATE, channels=1)
    total_sec = round(len(pcm_all) / float(PCM_BYTES_PER_SEC), 2)
    chapters: list[dict] = []
    diag_blocks: list[dict] = []
    for idx, r in enumerate(results):
        b = r["block"]
        item = b.get("item")
        if b["kind"] == "intro":
            label = "오프닝"
        elif b["kind"] == "outro":
            label = "마무리"
        elif b["kind"] == "reminder":
            label = "리마인드"
        else:
            label = chapter_label(item.get("title_ko") or item.get("title"), item.get("vendor", ""))
        chapters.append({
            "kind": b["kind"],
            "item_id": (str(item.get("id") or "") or None) if item else None,
            "item_index": b.get("item_index"),
            "label": label,
            "start_sec": starts[idx],
            "turn_start": b["turn_start"],
            "turn_end": b["turn_end"],
        })
        diag_blocks.append({"kind": b["kind"], "label": label, "model": r["model"],
                            "fallback": bool(r["fallback"]), "chars": r["chars"],
                            "sec": round(r["sec"], 2), "start_sec": starts[idx]})
    models_used: list[str] = []
    for r in results:
        if r["model"] not in models_used:
            models_used.append(r["model"])
    log(f"  TTS 챕터 합침: {len(results)}블록 · {total_sec}s · models={','.join(models_used)}")
    diagnostics = _with_chunk_diagnostics(
        {"chapter_mode": "per-block", "chapter_fallback": False,
         "models_requested": model_list, "blocks": diag_blocks}, chunk_logs)
    return {"audio": wav, "mime": "audio/wav", "model": ",".join(models_used), "mp3_direct": False,
            "chunks": len(results), "models": models_used, "chapters": chapters, "total_sec": total_sec,
            "chunk_logs": chunk_logs, "diagnostics": diagnostics}


# ═══════════════════════════════════════════════════════════════════════════
# 오디오 인코딩 · 길이 측정
# ═══════════════════════════════════════════════════════════════════════

def _looks_like_mp3(b: bytes) -> bool:
    return b[:3] == b"ID3" or (len(b) > 1 and b[0] == 0xFF and (b[1] & 0xE0) == 0xE0)


def _wav_bytes_from_raw(pcm: bytes, rate: int = 24000, channels: int = 1) -> bytes:
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def encode_to_mp3(audio: bytes, mime: str, out_path: Path, *, mp3_direct: bool = False,
                  bitrate: str = MP3_BITRATE) -> Path:
    """TTS 오디오(WAV/raw PCM/MP3)를 mono 24 kHz 48 kbps MP3 로 저장한다."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if mp3_direct or _looks_like_mp3(audio):
        out_path.write_bytes(audio)
        return out_path
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        # ffmpeg 없이 WAV 를 그대로 MP3 로 부를 수 없음 — 원본 그대로 저장하지 않고 실패 처리
        raise RuntimeError("ffmpeg 없음 — MP3 인코딩 불가")
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "tts_in"
        if audio[:4] == b"RIFF":
            src = Path(td) / "tts_in.wav"
            src.write_bytes(audio)
        elif (mime or "").lower().startswith("audio/wav") or audio[:2] == b"\xff\xfb":
            src = Path(td) / "tts_in.wav"
            src.write_bytes(audio)
        else:
            # 헤더 없는 raw 16-bit LE PCM (24 kHz mono) 로 간주
            src = Path(td) / "tts_in.wav"
            src.write_bytes(_wav_bytes_from_raw(audio))
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(src),
               "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", bitrate,
               "-map_metadata", "-1", "-id3v2_version", "0", str(out_path)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg 실패: {proc.stderr.strip()[:300]}")
    return out_path


def probe_duration(path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if ffprobe and path.exists():
        try:
            proc = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                                   "-of", "default=nw=1:nk=1", str(path)],
                                  capture_output=True, text=True)
            if proc.returncode == 0 and proc.stdout.strip():
                return round(float(proc.stdout.strip()), 1)
        except Exception:
            pass
    if path.exists():
        # 48 kbps CBR 가정 추정치
        return round(path.stat().st_size * 8 / 48000, 1)
    return None


# ═══════════════════════════════════════════════════════════════════════════
# docs/audio/index.json
# ═══════════════════════════════════════════════════════════════════════════

def load_audio_index(docs: Path) -> dict:
    p = docs / "audio" / "index.json"
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("episodes"), list):
                return d
            if isinstance(d, list):
                return {"episodes": d}
        except Exception:
            pass
    return {"site": PODCAST_NAME, "episodes": []}


def update_audio_index(docs: Path, new_entries: dict[str, dict] | None = None) -> dict:
    """docs/audio/YYYY-MM-DD.mp3 를 훑어 최신순 episodes 목록을 만든다."""
    audio_dir = docs / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    prev = load_audio_index(docs)
    prev_by_date = {e.get("date"): e for e in prev.get("episodes", []) if isinstance(e, dict)}
    if new_entries:
        prev_by_date.update(new_entries)

    episodes: list[dict] = []
    for mp3 in sorted(audio_dir.glob("????-??-??.mp3"), reverse=True):
        day = mp3.stem
        old = prev_by_date.get(day, {})
        data_day = docs / "data" / f"{day}.json"
        data_audio: dict = {}
        data_items_count = None
        if data_day.exists():
            try:
                dj = json.loads(data_day.read_text(encoding="utf-8"))
                data_items_count = len(dj.get("items") or [])
                if isinstance(dj.get("audio"), dict):
                    data_audio = dj["audio"]
            except Exception:
                pass
        items_count = old.get("items_count")
        if items_count is None:
            items_count = data_audio.get("items_count", data_items_count)
        duration = old.get("duration_sec")
        if duration is None:
            duration = data_audio.get("duration_sec")
        if duration is None:
            duration = probe_duration(mp3)
        txt = audio_dir / f"{day}.txt"
        try:
            wd = WEEKDAY_KO[datetime.strptime(day, "%Y-%m-%d").weekday()]
        except Exception:
            wd = ""
        title = old.get("title") or data_audio.get("title") or f"{day} ({wd}) 5분 브리핑"
        ep = {
            "date": day,
            "title": title,
            "audio": f"audio/{day}.mp3",
            "script": f"audio/{day}.txt" if txt.exists() else None,
            "duration_sec": duration,
            "size_bytes": mp3.stat().st_size,
            "items_count": items_count,
            "engine": data_audio.get("engine") or old.get("engine") or "gemini-tts",
        }
        chapters = data_audio.get("chapters") or old.get("chapters")
        if chapters:
            ep["chapters"] = chapters
        episodes.append(ep)
    episodes.sort(key=lambda e: e["date"], reverse=True)
    index = {
        "site": PODCAST_NAME,
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "hosts": list(HOSTS),
        "episodes": episodes,
    }
    (audio_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")
    return index


# ═══════════════════════════════════════════════════════════════════════════
# 일일 오디오 생성 오케스트레이터
# ═══════════════════════════════════════════════════════════════════════════

def _audio_enabled(enabled: bool | None) -> bool:
    if enabled is not None:
        return bool(enabled)
    val = os.environ.get("AUDIO_ENABLED", "true").strip().lower()
    return val not in ("0", "false", "no", "off", "")


def _write_audio_stats_safe(docs: Path, day: str, diagnostics: dict | None, log=print) -> None:
    """docs/data/audio_stats.json 하루 집계를 갱신한다(실패해도 오디오 생성은 계속)."""
    if not isinstance(diagnostics, dict) or not isinstance(diagnostics.get("chunks"), list):
        return
    try:
        update_audio_stats(Path(docs), day, diagnostics)
    except Exception as e:
        log(f"  ! audio_stats 갱신 실패(계속): {e}")


def generate_daily_audio(docs: Path, selected: list[dict], meta: dict, *,
                         api_key: str | None = None,
                         script_models: list[str] | None = None,
                         tts_models: list[str] | None = None,
                         enabled: bool | None = None,
                         dry_run: bool = False,
                         log=print) -> dict | None:
    """오늘의 2인 팟캐스트를 만들어 docs/audio/ 에 저장하고 메타를 돌려준다.

    실패 시 예외를 올린다(호출자가 try/except 로 다이제스트를 보호).
    """
    if dry_run:
        log("  오디오: dry-run — 생성 건너뜀")
        return None
    if not _audio_enabled(enabled):
        log("  오디오: AUDIO_ENABLED=false — 생성 건너뜀")
        return None
    api_key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
    if not api_key:
        log("  오디오: GEMINI_API_KEY 없음 — 생성 건너뜀")
        return None
    reminders = _reminder_brief(meta.get("reminders") or [])
    if not selected and not reminders:
        log("  오디오: 선별 항목 0건 — 생성 건너뜀")
        return None
    if meta.get("mode", "digest") != "digest":
        log("  오디오: 긴급 모드 — 생성 건너뜀")
        return None

    now: datetime = meta["now"]
    day = now.strftime("%Y-%m-%d")
    weekday_ko = WEEKDAY_KO[now.weekday()]
    docs = Path(docs)
    audio_dir = docs / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    # A) 대본 (리마인드가 있으면 짧은 리마인드 코너를 대본에 포함)
    payload = build_script_payload(selected, day, weekday_ko, reminders=reminders or None)
    context_text = json.dumps(selected, ensure_ascii=False)
    if reminders:
        context_text += json.dumps(reminders, ensure_ascii=False)
    turns, script_model = request_script_with_length(payload, api_key, script_models or DEFAULT_SCRIPT_MODELS, log=log)
    turns = clean_script(turns, context_text, log=log)
    turns = normalize_script_ending(turns, log=log)
    transcript = script_to_text(turns)
    log(f"  대본 생성: {len(turns)}턴 · {len(transcript)}자 · model={script_model}")

    # B) TTS 합성 — 항목 블록별 합성으로 실제 챕터 시각을 얻고, 실패하면 기존 조각 합성으로 폴백(챕터 없음)
    blocks = plan_chapter_blocks(turns, selected, reminders=reminders or None)
    models_requested = _resolve_tts_models(tts_models)
    synth: dict
    if blocks:
        try:
            synth = synthesize_chaptered_audio(turns, blocks, api_key, models=tts_models, log=log)
        except ChapterSynthesisError as e:
            log(f"  ! 챕터별 TTS 실패 → 기존 조각 합성으로 폴백(챕터 생략): {e}")
            failed_logs = list(getattr(e, "chunk_logs", []) or [])
            base_diag = {"chapter_mode": "chunk_fallback", "chapter_fallback": True,
                         "fallback_reason": str(e)[:200], "models_requested": models_requested}
            try:
                synth = synthesize_script_audio(turns, api_key, models=tts_models, log=log)
            except Exception as e2:
                logs = _renumber_chunks(failed_logs + list(getattr(e2, "chunk_logs", []) or []))
                diag = _with_chunk_diagnostics(base_diag, logs)
                log("  " + format_tts_chunk_summary_line(logs, diag["summary"]))
                _write_audio_stats_safe(docs, day, diag, log)
                try:
                    e2.chunk_logs = logs  # type: ignore[attr-defined]
                    e2.diagnostics = diag  # type: ignore[attr-defined]
                except Exception:
                    pass
                raise
            logs = _renumber_chunks(failed_logs + list(synth.get("chunk_logs") or []))
            synth["diagnostics"] = _with_chunk_diagnostics(base_diag, logs)
    else:
        log("  챕터: 대본 구조가 항목 블록과 맞지 않아 챕터 생략(기존 조각 합성)")
        base_diag = {"chapter_mode": "no_chapters", "chapter_fallback": False,
                     "fallback_reason": "script_structure_mismatch", "models_requested": models_requested}
        try:
            synth = synthesize_script_audio(turns, api_key, models=tts_models, log=log)
        except Exception as e:
            logs = list(getattr(e, "chunk_logs", []) or [])
            diag = _with_chunk_diagnostics(base_diag, logs)
            log("  " + format_tts_chunk_summary_line(logs, diag["summary"]))
            _write_audio_stats_safe(docs, day, diag, log)
            try:
                e.chunk_logs = logs  # type: ignore[attr-defined]
                e.diagnostics = diag  # type: ignore[attr-defined]
            except Exception:
                pass
            raise
        synth["diagnostics"] = _with_chunk_diagnostics(base_diag, list(synth.get("chunk_logs") or []))
    diag = synth.get("diagnostics") or {}
    if not isinstance(diag.get("chunks"), list):
        diag = _with_chunk_diagnostics(diag, list(synth.get("chunk_logs") or []))
        synth["diagnostics"] = diag
    log("  " + format_tts_chunk_summary_line(diag.get("chunks") or [], diag.get("summary")))
    mp3_path = audio_dir / f"{day}.mp3"
    tmp_mp3 = audio_dir / f".{day}.tmp.mp3"
    encode_to_mp3(synth["audio"], synth["mime"], tmp_mp3, mp3_direct=synth["mp3_direct"])
    tmp_mp3.replace(mp3_path)

    # C) 대본 저장
    txt_path = audio_dir / f"{day}.txt"
    txt_path.write_text(transcript + "\n", encoding="utf-8")

    # D) 메타 · 인덱스
    duration = probe_duration(mp3_path)
    engine = f"gemini-tts:{synth['model']}"
    audio_meta = {
        "audio": f"audio/{day}.mp3",
        "script": f"audio/{day}.txt",
        "duration_sec": duration,
        "size_bytes": mp3_path.stat().st_size,
        "items_count": len(selected),
        "engine": engine,
        "script_engine": f"gemini:{script_model}",
        "tts_chunks": int(synth.get("chunks", 1)),
        "hosts": list(HOSTS),
        "title": f"{day} ({weekday_ko}) 5분 브리핑",
    }
    if synth.get("chapters"):
        audio_meta["chapters"] = synth["chapters"]
    if reminders:
        audio_meta["reminders_count"] = len(reminders)
    if synth.get("diagnostics"):
        audio_meta["diagnostics"] = synth["diagnostics"]
    update_audio_index(docs, {day: audio_meta})
    _write_audio_stats_safe(docs, day, audio_meta.get("diagnostics"), log)
    log(f"  오디오 저장: audio/{day}.mp3 ({mp3_path.stat().st_size:,} B, {duration}s) · "
        f"engine={engine}")
    return audio_meta
