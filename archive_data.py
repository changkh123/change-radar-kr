#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
팟캐스트 오이지 · Podcast Oh Easy — 구조화 아카이브 JSON 작성기.

매 다이제스트 실행마다:
  docs/data/YYYY-MM-DD.json  — 그 날 선별 항목 전체의 구조화 JSON
  docs/data/index.json       — 날짜별 요약 목록(최신순)

웹/PWA(docs/index.html)는 이 JSON 들과 docs/audio/index.json 만 읽어서 동작한다.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]

SEVERITY_KO = {
    "security": "보안",
    "breaking": "브레이킹·디프리케이션",
    "cost": "비용·한도",
    "feature": "실무 변경",
    "launch": "신규 출시",
}

# ── 제공자(provider) 판별 — '내 스택 맞춤' 기능의 기반 ────────────────────────
# 웹/미니앱의 PROVIDER_PATTERNS 와 같은 키·의미를 쓴다(과거 JSON 은 클라이언트가 같은
# 규칙으로 추정하므로 새 필드가 없어도 동작). 검색 대상: vendor/source/title/summary/models/url.
PROVIDER_CATALOG: list[tuple[str, str]] = [
    ("openai", "OpenAI"),
    ("anthropic", "Anthropic"),
    ("google", "Google / Gemini"),
    ("together", "Together AI"),
    ("deepseek", "DeepSeek"),
    ("xai", "xAI"),
    ("zhipu", "Z.ai (GLM)"),
    ("meta", "Meta (Llama)"),
    ("mistral", "Mistral"),
    ("qwen", "Qwen"),
    ("nvidia", "NVIDIA"),
    ("openrouter", "OpenRouter"),
    ("vercel", "Vercel AI SDK"),
    ("cursor", "Cursor"),
    ("mcp", "MCP"),
    ("github", "GitHub"),
    ("cohere", "Cohere"),
]

PROVIDER_PATTERNS: dict[str, re.Pattern] = {
    "openai": re.compile(r"\bopenai\b|\bgpt-[a-z0-9]|developers\.openai\.com|\bo[1-9]\b", re.I),
    "anthropic": re.compile(r"anthropic|claude", re.I),
    "google": re.compile(r"gemini|generativelanguage|\bgoogle\b", re.I),
    "together": re.compile(r"together\s*ai|together-changelog|docs\.together\.ai", re.I),
    "deepseek": re.compile(r"deepseek", re.I),
    "xai": re.compile(r"\bxai\b|\bgrok\b", re.I),
    "zhipu": re.compile(r"\bglm[\s.-]?\d|zai-org|\bz\.ai\b", re.I),
    "meta": re.compile(r"\bllama\b|meta-llama", re.I),
    "mistral": re.compile(r"mistral|codestral", re.I),
    "qwen": re.compile(r"\bqwen", re.I),
    "nvidia": re.compile(r"nvidia|nemotron", re.I),
    "openrouter": re.compile(r"openrouter", re.I),
    "vercel": re.compile(r"vercel", re.I),
    "cursor": re.compile(r"\bcursor\b", re.I),
    "mcp": re.compile(r"\bmcp\b|model\s+context\s+protocol", re.I),
    "github": re.compile(r"\bgithub\b", re.I),
    "cohere": re.compile(r"\bcohere\b", re.I),
}


def detect_providers(fields: dict) -> list[str]:
    """항목 필드에서 관련 제공자 키 목록을 카탈로그 순서로 뽑는다."""
    parts: list[str] = []
    for k in ("vendor", "source", "source_name", "source_id", "title", "title_ko", "original_title", "url",
              "replacement", "why_it_matters", "impact_kr", "action", "action_kr"):
        v = fields.get(k)
        if v:
            parts.append(str(v))
    for k in ("summary", "summary_kr_3lines", "models", "affected", "replacements"):
        v = fields.get(k)
        if isinstance(v, list):
            parts.extend(str(x) for x in v if x)
        elif v:
            parts.append(str(v))
    hay = " ".join(parts)
    out: list[str] = []
    for key, _label in PROVIDER_CATALOG:
        pat = PROVIDER_PATTERNS.get(key)
        if pat and pat.search(hay):
            out.append(key)
    return out


def normalize_migration(m: Any) -> dict | None:
    """LLM/데이터의 migration({before, after, note})을 검증·정리한다. 해당 없으면 None."""
    if not isinstance(m, dict):
        return None
    before = sanitize_typos(str(m.get("before") or "").strip())[:800]
    after = sanitize_typos(str(m.get("after") or "").strip())[:800]
    note = sanitize_typos(str(m.get("note") or "").strip())[:300]
    if not before and not after:
        return None
    return {"before": before, "after": after, "note": note}

# LLM 출력에서 자주 나오는 표기 오류 교정(대본·데이터 공용).
TYPO_FIXES: list[tuple[str, str]] = [
    ("gpt-opus-5-6", "claude-opus-5-6"),
    ("gpt-opus-5-5", "claude-opus-5-5"),
    ("인프런스", "인퍼런스"),
]

_MODEL_LIKE_RE = re.compile(
    r"\b(?:gpt|claude|gemini|deepseek|glm|qwen|llama|mistral|o[1-9]|grok|command|sonar|tts|whisper)"
    r"[A-Za-z0-9._\-]*[A-Za-z0-9]\b"
)


def sanitize_typos(text: str) -> str:
    """알려진 표기 오류를 교정한다(모델 ID·용어)."""
    if not text:
        return text
    out = text
    for wrong, right in TYPO_FIXES:
        out = out.replace(wrong, right)
    # 'gpt-opus-...' 라는 조합은 존재하지 않는다 — Anthropic 모델 ID 로 교정
    out = re.sub(r"\bgpt-(opus-[A-Za-z0-9._\-]+)", r"claude-\1", out)
    return out


def find_unknown_model_ids(text: str, context: str) -> list[str]:
    """텍스트에 등장하는 모델류 토큰 중 원문 맥락에 없는 것을 찾아 반환(로그용)."""
    if not text:
        return []
    ctx = (context or "").lower()
    unknown: list[str] = []
    for m in _MODEL_LIKE_RE.finditer(text):
        tok = m.group(0)
        if tok.lower() not in ctx and tok not in unknown:
            unknown.append(tok)
    return unknown


def _severity_label(sev: str | None) -> str:
    return SEVERITY_KO.get((sev or "").lower(), sev or "")


def _split_replacements(replacement: Any) -> list[str]:
    if not replacement:
        return []
    if isinstance(replacement, list):
        raw = [str(x) for x in replacement]
    else:
        raw = re.split(r",|또는|\bor\b|/", str(replacement))
    out: list[str] = []
    for x in raw:
        x = x.strip(" .·")
        if x and x not in out:
            out.append(x)
    return out


def _extract_excerpt(r: dict) -> str | None:
    """규칙 프리뷰의 '원문 발췌:' 줄이나 원문 제목에서 발췌를 꺼낸다."""
    for line in r.get("summary_kr_3lines") or []:
        s = str(line)
        if s.startswith("원문 발췌:"):
            return s.split(":", 1)[1].strip() or None
    return None


def item_to_record(r: dict, day: str) -> dict:
    """선별 항목(result dict) 1건 → 웹 아카이브용 구조화 레코드."""
    title = sanitize_typos(str(r.get("title_ko") or r.get("original_title") or "")).strip()
    summary = [sanitize_typos(str(s)) for s in (r.get("summary_kr_3lines") or []) if str(s).strip()]
    impact = sanitize_typos(str(r.get("impact_kr") or ""))
    action = sanitize_typos(str(r.get("action_kr") or ""))
    affected = [sanitize_typos(str(a)) for a in (r.get("affected") or []) if str(a).strip()]
    replacement = r.get("replacement")
    replacements = _split_replacements(sanitize_typos(str(replacement)) if replacement else None)
    url = str(r.get("source_url") or r.get("url") or "")
    rec = {
        "id": str(r.get("id") or ""),
        "date": day,
        "priority": str(r.get("grade") or ""),
        "severity": str(r.get("severity") or ""),
        "category": _severity_label(r.get("severity")),
        "source": str(r.get("source_name") or r.get("vendor") or ""),
        "source_id": str(r.get("source_id") or ""),
        "vendor": str(r.get("vendor") or ""),
        "title": title,
        "original_title": str(r.get("original_title") or ""),
        "summary": summary,
        "why_it_matters": impact,
        "action": action,
        "action_required": bool(r.get("action_required")),
        "deadline": r.get("deadline") or None,
        "days_left": r.get("days_left"),
        "published": r.get("published") or None,
        "models": affected,
        "replacement": replacement or None,
        "replacements": replacements,
        "excerpt": _extract_excerpt(r),
        "url": url,
        "engine": str(r.get("engine") or "rule"),
        "confidence": r.get("confidence"),
        "content_hash": r.get("content_hash") or None,
    }
    rec["providers"] = detect_providers(rec)
    mig = normalize_migration(r.get("migration"))
    if mig:
        rec["migration"] = mig
    return rec


def build_day_payload(selected: list[dict], meta: dict) -> dict:
    now: datetime = meta["now"]
    day = now.strftime("%Y-%m-%d")
    weekday = WEEKDAY_KO[now.weekday()]
    items = [item_to_record(r, day) for r in selected]
    return {
        "date": day,
        "weekday": weekday,
        "title": f"체인지레이더 KR — {day} ({weekday})",
        "podcast": "팟캐스트 오이지",
        "mode": meta.get("mode", "digest"),
        "generated_at": f"{now.strftime('%Y-%m-%d %H:%M')} KST",
        "generated_at_iso": now.isoformat(timespec="seconds"),
        "candidates_total": meta.get("candidates_total", 0),
        "selected_count": len(items),
        "engine": meta.get("llm_used", "none"),
        "engine_note": meta.get("engine_note", ""),
        "meta": (f"후보 {meta.get('candidates_total', 0)}건 중 {len(items)}건 선별 · "
                 f"생성 {now.strftime('%Y-%m-%d %H:%M')} KST"
                 + (f" · {meta.get('engine_note')}" if meta.get("engine_note") else "")),
        "items": items,
        "reminders": meta.get("reminders") or [],
        "audio": None,
    }


def _rel(path: Path, docs: Path) -> str:
    try:
        return path.relative_to(docs).as_posix()
    except ValueError:
        return path.as_posix()


def write_daily_data(docs: Path, selected: list[dict], meta: dict) -> list[str]:
    """docs/data/YYYY-MM-DD.json 과 docs/data/index.json 을 갱신한다."""
    data_dir = docs / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    payload = build_day_payload(selected, meta)
    day_path = data_dir / f"{payload['date']}.json"
    # 기존 파일에 audio 메타가 이미 있으면 보존
    if day_path.exists():
        try:
            prev = json.loads(day_path.read_text(encoding="utf-8"))
            if isinstance(prev, dict) and prev.get("audio"):
                payload["audio"] = prev["audio"]
        except Exception:
            pass
    day_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    rebuild_data_index(docs)
    return [str(day_path), str(data_dir / "index.json")]


def write_day_payload(docs: Path, payload: dict) -> list[str]:
    """이미 완성된 하루 payload(dict)를 그대로 docs/data/YYYY-MM-DD.json 에 쓰고 index.json 을 갱신한다.

    같은 날 재실행 병합(기존 항목 + 신규 항목) 결과를 저장할 때 쓴다.
    """
    data_dir = docs / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    day_path = data_dir / f"{payload['date']}.json"
    day_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    rebuild_data_index(docs)
    return [str(day_path), str(data_dir / "index.json")]


def rebuild_data_index(docs: Path) -> None:
    """docs/data/????-??-??.json 을 훑어 최신순 index.json 을 다시 쓴다."""
    data_dir = docs / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    digests: list[dict] = []
    for p in sorted(data_dir.glob("????-??-??.json"), reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        digests.append({
            "date": d.get("date") or p.stem,
            "weekday": d.get("weekday", ""),
            "title": d.get("title", ""),
            "meta": d.get("meta", ""),
            "generated_at": d.get("generated_at", ""),
            "engine": d.get("engine", ""),
            "engine_note": d.get("engine_note", ""),
            "candidates_total": d.get("candidates_total", 0),
            "selected_count": d.get("selected_count", len(d.get("items") or [])),
            "items_count": len(d.get("items") or []),
            "audio": d.get("audio"),
            "data": f"data/{p.stem}.json",
        })
    digests.sort(key=lambda x: x["date"], reverse=True)
    index = {
        "site": "팟캐스트 오이지 · Podcast Oh Easy",
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "latest": digests[0]["date"] if digests else None,
        "digests": digests,
    }
    (data_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")


def set_audio_meta(docs: Path, date: str, audio_meta: dict | None) -> bool:
    """docs/data/YYYY-MM-DD.json 의 audio 필드를 갱신한다."""
    day_path = docs / "data" / f"{date}.json"
    if not day_path.exists() or not isinstance(audio_meta, dict):
        return False
    try:
        d = json.loads(day_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    d["audio"] = audio_meta
    day_path.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    rebuild_data_index(docs)
    return True


# ── TTS 조각별 폴백 집계 — docs/data/audio_stats.json (사람·에이전트가 보는 용도) ──
# 웹/미니앱은 읽지 않는다. 실행 로그·진단(diagnostics.chunks)을 하루 단위로 요약해 쌓는다.

def audio_stats_path(docs: Path) -> Path:
    return Path(docs) / "data" / "audio_stats.json"


def read_audio_stats(docs: Path) -> dict:
    """docs/data/audio_stats.json 을 읽는다(없으면 빈 days)."""
    p = audio_stats_path(docs)
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("days"), dict):
                return {"days": dict(d["days"]), "updated_at": d.get("updated_at")}
        except Exception:
            pass
    return {"days": {}, "updated_at": None}


def audio_stats_day_entry(diagnostics: dict | None) -> dict | None:
    """diagnostics(chunks·summary) → 하루 집계 {chunks, fallbacks, failures, avg_ms, max_ms}."""
    if not isinstance(diagnostics, dict):
        return None
    chunks = diagnostics.get("chunks")
    if not isinstance(chunks, list):
        return None
    rows = [c for c in chunks if isinstance(c, dict)]
    summary = diagnostics.get("summary") if isinstance(diagnostics.get("summary"), dict) else {}
    n = len(rows)
    if not n and not summary.get("chunks"):
        return None
    ms_vals = [max(0, int(c.get("ms") or 0)) for c in rows]
    return {
        "chunks": int(summary.get("chunks", n)),
        "fallbacks": int(summary.get("fallbacks", sum(1 for c in rows if c.get("fallback")))),
        "failures": int(summary.get("failures", sum(1 for c in rows if not c.get("ok", True)))),
        "avg_ms": int(summary.get("avg_ms", int(round(sum(ms_vals) / n)) if n else 0)),
        "max_ms": int(max(ms_vals, default=0)),
    }


def update_audio_stats(docs: Path, date: str, diagnostics: dict | None) -> dict | None:
    """docs/data/audio_stats.json 에 그 날 집계를 최신 실행 기준으로 덮어쓴다.

    다른 날 키는 보존하고, 파일이 없으면 새로 만든다. diagnostics 에 chunks 가 없으면 아무것도 하지 않는다.
    """
    entry = audio_stats_day_entry(diagnostics)
    if entry is None:
        return None
    stats = read_audio_stats(docs)
    stats["days"][date] = entry
    stats["days"] = {k: stats["days"][k] for k in sorted(stats["days"])}
    stats["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    out = {"days": stats["days"], "updated_at": stats["updated_at"]}
    data_dir = Path(docs) / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    audio_stats_path(docs).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out
