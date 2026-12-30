#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
팟캣 오이지 · Podcat Oh Easy — 매일 자동 2인 팟캐스트 오디오 생성.

흐름:
  1) 오늘 선별된 다이제스트 항목 → Gemini Flash-Lite 로 수진·민재 2인 대본 생성
  2) 대본 표기 오류 교정(gpt-opus-... → claude-opus-..., 인프런스 → 인퍼런스)
  3) Gemini TTS(gemini-3.8-flash-tts / flash-lite) 멀티스피커 합성 → WAV
  4) ffmpeg 로 mono 24 kHz 64 kbps MP3 인코딩 → docs/audio/YYYY-MM-DD.mp3
  5) docs/audio/YYYY-MM-DD.txt 대본 + docs/audio/index.json 갱신

모든 실패는 예외로 올려서 호출자(run.py)가 try/except 로 감싸 다이제스트·알림은 절대
깨지지 않게 한다.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

try:  # run.py 와 같은 폴더의 archive_data.py
    from archive_data import sanitize_typos, find_unknown_model_ids
except Exception:  # pragma: no cover
    def sanitize_typos(t: str) -> str:  # type: ignore
        return t

    def find_unknown_model_ids(t: str, ctx: str) -> list[str]:  # type: ignore
        return []

WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]

PODCAST_NAME = "팟캣 오이지 · Podcat Oh Easy"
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

SCRIPT_SYSTEM_PROMPT = """너는 한국어 AI 개발 뉴스 팟캐스트 「팟캣 오이지 · Podcat Oh Easy」의 대본 작가다.
두 진행자 수진(여성)과 민재(남성)가 매일 아침 개발자 출근길용 '2분 브리핑'을 진행한다.

규칙:
- 출력은 오직 대본만. 제목·설명·마크다운·코드블록·번호를 붙이지 않는다.
- 각 줄은 `수진: ...` 또는 `민재: ...` 형식으로 시작하고, 두 사람이 번갈아 말한다(총 10~12턴).
- 첫 줄(수진)은 인사와 함께 반드시 `2분 브리핑`과 `팟캣 오~이지`를 말한다.
  예: "좋은 아침이에요! 12월 30일 수요일, 개발자 출근길 2분 브리핑, 팟캣 오~이지입니다. 저는 수진이고요."
- 마지막 줄(민재)은 반드시 "이상, 팟캣 오~이지였습니다!"로 끝낸다.
- 분량은 사람이 말해서 약 120~150초(한국어 900~1,050자, 절대 1,100자를 넘기지 않는다)에 맞춘다.
- 선별된 모든 항목을 다루되, 각 항목의 핵심(무엇이 바뀌는지, 언제인지/며칠 남았는지, 지금 할 일)을 빠뜨리지 않는다.
- 모델 ID·엔드포인트·파라미터·버전은 입력 데이터의 표기를 그대로 복사한다. 대소문자·하이픈·숫자를 바꾸지 말 것.
  (예: claude-opus-4-5-20251101, gpt-realtime-2.1, gpt-5.5-cyber-preview, GLM-5.3)
- 날짜·금액은 자연스럽게 풀어 말한다(2027-01-20 → 1월 20일, D-21 → 21일 뒤 / 21일 남음, $9 → 9달러).
  단, 모델 ID 안의 숫자는 절대 번역하지 않는다.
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


def build_script_user_payload(items: list[dict], date_iso: str, weekday_ko: str) -> str:
    brief = []
    for i, r in enumerate(items, 1):
        brief.append({
            "no": i,
            "priority": r.get("grade") or r.get("priority") or "",
            "category": r.get("severity") or "",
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
    return json.dumps({
        "date": date_iso,
        "weekday": weekday_ko,
        "items": brief,
    }, ensure_ascii=False)


def request_script(payload: str, api_key: str, models: list[str], timeout: int = 60) -> tuple[list[dict], str]:
    """Gemini 텍스트 모델로 2인 대본을 생성한다. (turns, model_used)"""
    last_err: Exception | None = None
    for model in models:
        url = f"{GEMINI_BASE}/{model}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": SCRIPT_SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": payload}]}],
            "generationConfig": {"temperature": 0.4, "maxOutputTokens": 2400},
        }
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
            if r.status_code in (429, 500, 502, 503):
                continue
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


def synthesize_turns(turns: list[dict], api_key: str, models: list[str] | None = None,
                     timeout: int = 300, log=print) -> dict:
    """2인 대화 turns → 오디오 바이트. {'audio': bytes, 'mime': str, 'model': str, 'mp3_direct': bool}"""
    mp3_direct = shutil.which("ffmpeg") is None
    models = [m for m in (models or ([TTS_MODEL] if TTS_MODEL else []) + DEFAULT_TTS_MODELS) if m]
    last_err: Exception | None = None
    for model in models:
        url = f"{GEMINI_BASE}/{model}:generateContent"
        body = build_tts_body(turns, mp3_direct=mp3_direct)
        try:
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
        return {"audio": audio, "mime": mime, "model": model, "mp3_direct": mp3_direct}
    raise RuntimeError(f"TTS 합성 실패: {last_err}")


# ═══════════════════════════════════════════════════════════════════════════
# 오디오 인코딩 · 길이 측정
# ═══════════════════════════════════════════════════════════════════════════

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


def encode_to_mp3(audio: bytes, mime: str, out_path: Path, *, mp3_direct: bool = False) -> Path:
    """TTS 오디오(WAV/raw PCM/MP3)를 mono 24 kHz 64 kbps MP3 로 저장한다."""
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
               "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "64k",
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
        # 64 kbps CBR 가정 추정치
        return round(path.stat().st_size * 8 / 64000, 1)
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
        title = old.get("title") or data_audio.get("title") or f"{day} ({wd}) 2분 브리핑"
        episodes.append({
            "date": day,
            "title": title,
            "audio": f"audio/{day}.mp3",
            "script": f"audio/{day}.txt" if txt.exists() else None,
            "duration_sec": duration,
            "size_bytes": mp3.stat().st_size,
            "items_count": items_count,
            "engine": data_audio.get("engine") or old.get("engine") or "gemini-tts",
        })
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
    if not selected:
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

    # A) 대본
    payload = build_script_user_payload(selected, day, weekday_ko)
    context_text = json.dumps(selected, ensure_ascii=False)
    turns, script_model = request_script(payload, api_key, script_models or DEFAULT_SCRIPT_MODELS)
    turns = clean_script(turns, context_text, log=log)
    transcript = script_to_text(turns)
    log(f"  대본 생성: {len(turns)}턴 · {len(transcript)}자 · model={script_model}")

    # B) TTS 합성 → MP3
    synth = synthesize_turns(turns, api_key, models=tts_models, log=log)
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
        "hosts": list(HOSTS),
        "title": f"{day} ({weekday_ko}) 2분 브리핑",
    }
    update_audio_index(docs, {day: audio_meta})
    log(f"  오디오 저장: audio/{day}.mp3 ({mp3_path.stat().st_size:,} B, {duration}s) · "
        f"engine={engine}")
    return audio_meta
