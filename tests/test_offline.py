#!/usr/bin/env python3
"""체인지레이더 KR 오프라인 경로 테스트(네트워크 없음)."""
import importlib.util, json, sys, tempfile, shutil
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("radar", ROOT / "run.py")
radar = importlib.util.module_from_spec(spec)
sys.modules["radar"] = radar
spec.loader.exec_module(radar)

OK = []
def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ((" — " + str(detail)) if detail and not cond else ""))
    if not cond: raise SystemExit(1)

sources_doc, rules, sources, prompt_text = radar.load_config(ROOT)
TODAY = date(2026, 12, 29)

# 1) msg escaping
r = {"grade": "P1", "severity": "breaking", "source_name": "X <Y> & Z", "deadline": "2027-01-06", "days_left": 8,
     "title_ko": "a <script>alert(1)</script> & b", "summary_kr_3lines": ["s1 <b>", "s2"], "impact_kr": "i & j",
     "action_kr": "a > b", "source_url": 'https://x.test/?a=1&b="2"', "confidence": 0.8, "rule": {"source_weight": 3}}
b = radar.render_item_block(r, rules)
check("html escape: no raw <script>", "<script>" not in b)
check("html escape: &amp; present", "a &lt;script&gt;" in b and "https://x.test/?a=1&amp;b=&quot;2&quot;" in b)
check("html escape: structural tags exist", "<b>P1 ·" in b and "<a href=" in b)

# 2) split when long
long_r = dict(r); long_r["title_ko"] = "가" * 200; long_r["impact_kr"] = "나" * 300; long_r["action_kr"] = "다" * 300
long_r["summary_kr_3lines"] = ["라" * 200] * 3
meta = {"now": radar.datetime(2026, 12, 30, 7, 30, tzinfo=radar.KST), "mode": "digest", "candidates_total": 20,
        "engine_note": "규칙 필터 프리뷰(LLM 키 없음)", "site_url": "https://example.pages.dev"}
msgs = radar.build_telegram_messages([long_r] * 8, meta, rules)
check("split: multiple messages", len(msgs) >= 2, len(msgs))
check("split: each <= limit", all(len(m) <= 3900 for m in msgs), [len(m) for m in msgs])
check("split: footer in last", "후보 20건 중 8건 선별" in msgs[-1])

# 3) urgent no items => no message
check("urgent empty => no message", radar.build_telegram_messages([], {**meta, "mode": "urgent"}, rules) == [])
d_empty = radar.build_telegram_messages([], meta, rules)
check("digest empty => 1 message", len(d_empty) == 1 and "기준을 넘는 변경이 없습니다" in d_empty[0])

# 4) select_digest: P0 urgent filter, deadline cap, confidence floor
base = {"passed": True, "is_noise": False, "confidence": 0.9, "rule": {"source_weight": 3}, "deadline_soon": False,
        "deadline": None, "days_left": None, "published": "2026-12-28", "grade": "P1", "title_ko": "t", "id": "a"}
def mk(**kw):
    d = dict(base); d.update(kw); return d
res = [
    mk(id="p0a", grade="P0", deadline="2027-01-02", days_left=4, deadline_soon=True),
    mk(id="p0b", grade="P0", deadline="2027-01-01", days_left=3, deadline_soon=True),
    mk(id="p1new1", published="2026-12-29"),
    mk(id="p1new2", published="2026-12-22"),
    mk(id="p1new3", published="2026-12-21"),
    mk(id="p1new4", published="2026-12-20"),
    mk(id="dl1", deadline="2027-01-06", days_left=8, deadline_soon=True, grade="P1"),
    mk(id="dl2", deadline="2027-01-07", days_left=9, deadline_soon=True, grade="P1"),
    mk(id="dl3", deadline="2027-01-08", days_left=10, deadline_soon=True, grade="P1"),
    mk(id="dl4", deadline="2027-01-09", days_left=11, deadline_soon=True, grade="P1"),
    mk(id="lowconf", confidence=0.59, published="2026-12-29"),
    mk(id="noise", is_noise=True, grade=""),
]
sel = radar.select_digest(res, rules, "digest")
ids = [s["id"] for s in sel]
check("select: p0 first sorted by deadline", ids[:2] == ["p0b", "p0a"], ids)
check("select: max 5 items", len(sel) == 5, ids)
check("select: deadline cap 3 (P0 제외)", sum(1 for s in sel if s.get("deadline_soon") and s["grade"] != "P0") <= 3, ids)
check("select: P0가 자리를 다 차지하면 새 P1 없음", "p1new1" not in ids, ids)
check("select: low confidence dropped", "lowconf" not in ids)
check("select: noise dropped", "noise" not in ids)
sel_u = radar.select_digest(res, rules, "urgent")
check("urgent: only P0", [s["id"] for s in sel_u] == ["p0b", "p0a"], [s["id"] for s in sel_u])

# 5) seen.json save/load + TTL
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "seen.json"
    now = datetime(2026, 12, 30, 7, 30, tzinfo=radar.KST)
    radar.save_seen(p, {"items": {"old": {"seen_at": "2026-08-01T00:00:00+09:00"}}}, now, ["a", "b"], 90)
    data = radar.load_seen(p)
    check("seen: old pruned / new kept", set(data["items"]) == {"a", "b"}, data["items"].keys())
    check("seen: seen_at recorded", data["items"]["a"]["seen_at"].startswith("2026-12-30T07:30"))

# 6) LLM output parsing & merge
raw_ok = {
    "items": [{"id": "x1", "severity": "breaking", "action_required": True, "deadline": "2027-01-14",
               "affected": ["gpt-4o"], "replacement": "gpt-6-luna", "title_ko": "OpenAI: GPT-4o 종료",
               "summary_kr_3lines": ["셧다운 2027-01-14", "대상 gpt-4o", "공지 2026-10-14"],
               "impact_kr": "호출 실패", "action_kr": "교체", "confidence": 0.95,
               "source_url": "https://evil.example/x", "is_noise": False}]
}
outs = radar._parse_json_items("```json\n" + json.dumps(raw_ok, ensure_ascii=False) + "\n```")
check("llm: parse fenced json", len(outs) == 1 and outs[0]["id"] == "x1")
cand = {"id": "x1", "source_id": "openai-api-deprecations", "source_name": "OpenAI API Deprecations", "vendor": "OpenAI",
        "url": "https://developers.openai.com/api/docs/deprecations#x", "published": "2026-10-14", "original_title": "t",
        "severity": "breaking", "grade": "P1", "deadline": "2027-01-14", "days_left": 16, "deadline_soon": True,
        "confidence": 0.92, "passed": True, "rule": {"source_weight": 3}, "structured_deprecation": True,
        "source_url": "https://developers.openai.com/api/docs/deprecations#x", "action_required": True,
        "affected": [], "replacement": None, "title_ko": "t", "summary_kr_3lines": ["a"], "impact_kr": "i",
        "action_kr": "a", "is_noise": False, "engine": "rule", "vendor_label": "OpenAI API Deprecations"}
m = radar.apply_llm_output(cand, dict(outs[0], _provider="gemini"), rules, TODAY)
check("llm: source_url forced to item url", m["source_url"] == cand["url"], m["source_url"])
check("llm: grade P1 for deadline 16d", m["grade"] == "P1", m["grade"])
check("llm: days_left recomputed", m["days_left"] == 16, m["days_left"])
check("llm: engine marked", m["engine"] == "llm:gemini")
# deadline within 7 days -> P0
r2 = dict(outs[0]); r2["deadline"] = "2027-01-03"
m2 = radar.apply_llm_output(cand, r2, rules, TODAY)
check("llm: grade P0 when <=7d", m2["grade"] == "P0", m2["grade"])
# noise output
r3 = dict(outs[0]); r3["severity"] = "noise"; r3["is_noise"] = True; r3["confidence"] = 0.4
m3 = radar.apply_llm_output(cand, r3, rules, TODAY)
check("llm: structured deprecation not demoted to noise", m3["grade"] == "P1" and not m3["is_noise"], (m3["severity"], m3["is_noise"]))
# invalid output raises
try:
    radar.apply_llm_output(cand, {"id": "x1", "severity": "weird"}, rules, TODAY)
    check("llm: invalid severity rejected", False)
except Exception:
    check("llm: invalid severity rejected", True)

# 7) LLMClassifier fallback chain with mocked requests
class FakeResp:
    def __init__(self, status, data): self.status_code = status; self._d = data; self.text = json.dumps(data)
    def json(self): return self._d

calls = []
def fake_post_gemini(url, **kw):
    calls.append(("gemini", url))
    body = {"candidates": [{"content": {"parts": [{"text": json.dumps(raw_ok, ensure_ascii=False)}]}}]}
    return FakeResp(200, body)
with mock.patch("radar.requests.post", side_effect=fake_post_gemini):
    llm = radar.LLMClassifier(rules, prompt_text, env={"GEMINI_API_KEY": "k"})
    outs, prov = llm.classify_batch('[{"id":"x1"}]')
    check("llm gemini: returns rows", prov == "gemini" and len(outs) == 1)
    check("llm gemini: url has model", "gemini-3.5-flash-lite:generateContent" in calls[0][1], calls[0][1])

def fake_post_fail_then_groq(url, **kw):
    calls.append(("post", url))
    if "googleapis" in url:
        return FakeResp(500, {"error": "boom"})
    return FakeResp(200, {"choices": [{"message": {"content": json.dumps(raw_ok, ensure_ascii=False)}}]})
calls.clear()
with mock.patch("radar.requests.post", side_effect=fake_post_fail_then_groq):
    llm = radar.LLMClassifier(rules, prompt_text, env={"GEMINI_API_KEY": "k", "GROQ_API_KEY": "g"})
    outs, prov = llm.classify_batch('[{"id":"x1"}]')
    check("llm fallback to groq", prov == "groq" and len(outs) == 1, (prov, llm.last_errors))

# 8) archive + index + feed in temp docs dir
with tempfile.TemporaryDirectory() as td:
    docs = Path(td) / "docs"
    sel_items = []
    for s in sel:
        full = dict(r); full.update(s); full["source_url"] = "https://example.com/a?x=1&y=2"; full["title_ko"] = "제목 <테스트>"
        sel_items.append(full)
    radar.write_archive(docs, sel_items, meta, rules, "https://radar.example.pages.dev")
    files = sorted(p.name for p in docs.iterdir())
    check("archive files", files == ["2026-12-30.html", "2026-12-30.md", "archive.html", "data", "feed.xml"], files)
    feed = (docs / "feed.xml").read_text(encoding="utf-8")
    check("feed: rss 2.0", '<rss version="2.0"' in feed and "<item>" in feed and "2026-12-30.html" in feed)
    import xml.etree.ElementTree as _ET
    check("feed: well-formed XML", _ET.fromstring(feed.encode()) is not None)
    check("archive html escapes", "제목 &lt;테스트&gt;" in (docs / "2026-12-30.html").read_text(encoding="utf-8"))
    radar.write_archive(docs, sel_items, {**meta, "now": radar.datetime(2026, 12, 31, 7, 30, tzinfo=radar.KST)}, rules, "https://radar.example.pages.dev")
    idx = (docs / "archive.html").read_text(encoding="utf-8")
    check("archive list lists 2 days newest first", idx.find("2026-12-31.html") < idx.find("2026-12-30.html"))

# 9) structured archive JSON writer + typo sanitizer + audio index updater
import archive_data as ad
import audio_gen as ag
check("typo fix: gpt-opus-5-6 → claude-opus-5-6", ad.sanitize_typos("gpt-opus-5-6 로 변경") == "claude-opus-5-6 로 변경")
check("typo fix: 인프런스 → 인퍼런스", ad.sanitize_typos("HIPAA 인프런스") == "HIPAA 인퍼런스")
check("typo fix: 정상 모델 ID 보존", ad.sanitize_typos("gpt-5.2, claude-opus-4-5-20251101") == "gpt-5.2, claude-opus-4-5-20251101")
check("typo fix: gpt-opus- 계열 일반형", ad.sanitize_typos("gpt-opus-5-5") == "claude-opus-5-5")

with tempfile.TemporaryDirectory() as td:
    docs = Path(td) / "docs"
    docs.mkdir(parents=True)
    now30 = radar.datetime(2026, 12, 30, 7, 30, tzinfo=radar.KST)
    m30 = {**meta, "now": now30, "llm_used": "gemini", "candidates_total": 6}
    sel2 = [{"id": "a1", "grade": "P1", "severity": "breaking", "source_name": "OpenAI API Deprecations",
             "title_ko": "OpenAI: gpt-opus-5-6 권장", "original_title": "t", "summary_kr_3lines": ["s1", "s2"],
             "impact_kr": "i", "action_kr": "gpt-opus-5-6로 변경", "deadline": "2027-01-20", "days_left": 21,
             "affected": ["gpt-realtime", "gpt-audio"], "replacement": "gpt-realtime-2.1, gpt-audio-1.5",
             "source_url": "https://example.com/x", "engine": "llm:gemini", "source_id": "src1",
             "vendor": "OpenAI", "published": "2026-12-20", "action_required": True, "confidence": 0.9,
             "rule": {"source_weight": 3}}]
    radar.write_archive(docs, sel2, m30, rules, "")
    dpath = docs / "data" / "2026-12-30.json"
    check("data json written", dpath.exists() and (docs / "data" / "index.json").exists())
    dd = json.loads(dpath.read_text(encoding="utf-8"))
    it = dd["items"][0]
    for k in ("id", "date", "priority", "category", "source", "title", "summary", "why_it_matters", "action",
              "deadline", "models", "replacements", "excerpt", "url", "engine"):
        check(f"data item field: {k}", k in it, it.keys())
    check("data item typo sanitized in title", "gpt-opus" not in it["title"] and "claude-opus-5-6" in it["title"], it["title"])
    check("data item typo sanitized in action", "claude-opus-5-6" in it["action"], it["action"])
    check("data item replacements split", it["replacements"] == ["gpt-realtime-2.1", "gpt-audio-1.5"], it["replacements"])
    check("data day audio empty", dd.get("audio") is None)
    didx = json.loads((docs / "data" / "index.json").read_text(encoding="utf-8"))
    check("data index lists day", didx["digests"][0]["date"] == "2026-12-30" and didx["latest"] == "2026-12-30")

    # audio index updater (실제 mp3 없이 더미 바이트)
    audio_dir = docs / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    (audio_dir / "2026-12-30.mp3").write_bytes(b"ID3" + b"\x00" * 64000)
    (audio_dir / "2026-12-30.txt").write_text("수진: 안녕하세요\n민재: 반갑습니다\n", encoding="utf-8")
    aidx = ag.update_audio_index(docs)
    ep = aidx["episodes"][0]
    check("audio index: episode listed", ep["date"] == "2026-12-30" and ep["audio"] == "audio/2026-12-30.mp3")
    check("audio index: script path", ep["script"] == "audio/2026-12-30.txt")
    check("audio index: duration number", isinstance(ep["duration_sec"], (int, float)) and ep["duration_sec"] > 0, ep["duration_sec"])
    check("audio index: items_count from data json", ep["items_count"] == 1, ep["items_count"])
    meta_audio = {"audio": "audio/2026-12-30.mp3", "script": "audio/2026-12-30.txt", "duration_sec": 135.1,
                  "items_count": 1, "engine": "gemini-tts:gemini-3.8-flash-tts", "hosts": ["수진", "민재"]}
    check("set_audio_meta ok", ad.set_audio_meta(docs, "2026-12-30", meta_audio) is True)
    dd2 = json.loads(dpath.read_text(encoding="utf-8"))
    check("data day audio meta attached", dd2["audio"]["audio"] == "audio/2026-12-30.mp3")
    didx2 = json.loads((docs / "data" / "index.json").read_text(encoding="utf-8"))
    check("data index audio meta", didx2["digests"][0]["audio"]["duration_sec"] == 135.1)
    aidx2 = ag.update_audio_index(docs)
    check("audio index keeps engine from entry", aidx2["episodes"][0]["engine"] == "gemini-tts:gemini-3.8-flash-tts", aidx2["episodes"][0]["engine"])

# 10) script parse / clean / TTS body shape (no network)
turns = ag.parse_script("수진: 좋은 아침! gpt-opus-5-6 안내\n민재: 인프런스 소식이에요\n이어서 말합니다\n")
check("script parse: 2 turns w/ continuation", len(turns) == 2 and "이어서 말합니다" in turns[1]["text"], turns)
ct = ag.clean_script(turns)
check("script clean: typos fixed", "claude-opus-5-6" in ct[0]["text"] and "인퍼런스" in ct[1]["text"], ct)
body = ag.build_tts_body(ct)
parts = body["contents"][0]["parts"]
check("tts body: one part per turn with speaker", len(parts) == 2 and parts[0]["speechMetadata"]["speaker"] == "Sujin" and parts[1]["speechMetadata"]["speaker"] == "Minjae")
svc = body["generationConfig"]["speechConfig"]["multiSpeakerVoiceConfig"]["speakerVoiceConfigs"]
check("tts body: ko voices", svc[0]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "ko-kr-podcaster-4" and svc[1]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "ko-kr-podcaster-9")
check("tts body: AUDIO modality", body["generationConfig"]["responseModalities"] == ["AUDIO"])
check("audio disabled skip", ag.generate_daily_audio(Path(tempfile.gettempdir()), sel2, m30, api_key="", enabled=False, log=lambda *a: None) is None)
check("audio dry-run skip", ag.generate_daily_audio(Path(tempfile.gettempdir()), sel2, m30, api_key="k", dry_run=True, log=lambda *a: None) is None)

print("\nALL TESTS PASSED")
