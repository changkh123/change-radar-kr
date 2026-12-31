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
        "deadline": None, "days_left": None, "published": "2026-12-28", "grade": "P1", "title_ko": "t", "id": "a",
        "severity": "breaking"}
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

# ── 11) 신규 출시(launch): 규칙 통과·가드·쿼터·순서 ───────────────────────────
def mk_item(sid, title, body, release_feed=False):
    return radar.Item(id=radar.make_id(sid, title), source_id=sid, source_name=sid, vendor="V",
                      title=title, url="https://e.x/1",
                      published=radar.datetime(2026, 12, 30, 0, 0, tzinfo=radar.UTC),
                      body=body, tags=[], extra={}, release_feed=release_feed)

check("severities include launch before noise", radar.SEVERITIES == ("breaking", "cost", "security", "feature", "launch", "noise"), radar.SEVERITIES)
it_l = mk_item("together-changelog", "New serverless models",
               "New model now available on serverless: deepseek-ai/DeepSeek-V4.1-Flash-1214. Pricing $0.24 input per 1M tokens.")
ev_l = radar.evaluate_rules(it_l, rules, TODAY)
check("launch: passes with concrete fact + strong source", ev_l["passed"] and ev_l["severity"] == "launch" and ev_l["grade"] == "P3",
      (ev_l["status"], ev_l["reason"], ev_l["severity"], ev_l["grade"]))
it_l_nofact = mk_item("together-changelog", "New model now available",
                      "We are launching a new model, now available to everyone! It is amazing.")
ev_nf = radar.evaluate_rules(it_l_nofact, rules, TODAY)
check("launch guard: no concrete fact rejected", (not ev_nf["passed"]) and "구체 사실" in ev_nf["reason"], ev_nf["reason"])
it_l_weak = mk_item("hada-news", "New model gpt-5.5 launched",
                    "We are launching gpt-5.5 (gpt-5.5) now available with $1 pricing.")
ev_wk = radar.evaluate_rules(it_l_weak, rules, TODAY)
check("launch guard: low source weight rejected", (not ev_wk["passed"]) and "source_weight" in ev_wk["reason"], ev_wk["reason"])
it_l_brk = mk_item("together-changelog", "New model launch with breaking change",
                   "Launching gpt-5.5 now available. This is a breaking change: gpt-4o is no longer supported.")
ev_brk = radar.evaluate_rules(it_l_brk, rules, TODAY)
check("launch + breaking => breaking wins (change category first)", ev_brk["passed"] and ev_brk["severity"] == "breaking" and ev_brk["grade"] == "P1",
      (ev_brk["severity"], ev_brk["grade"]))
it_l_boiler = mk_item("vercel-ai-sdk-releases", "@ai-sdk/x@2.1.0",
                      "Updated dependencies. New feature now available: streaming-utils 2.1", release_feed=True)
ev_bp = radar.evaluate_rules(it_l_boiler, rules, TODAY)
check("release feed boilerplate + launch only => noise", ev_bp["status"] == "noise", (ev_bp["status"], ev_bp["reason"]))
it_l_mkt = mk_item("together-changelog", "Webinar: launching gpt-5.5 today",
                   "Join our webinar about launching gpt-5.5, now available with $2 pricing.")
ev_mkt = radar.evaluate_rules(it_l_mkt, rules, TODAY)
check("hard noise (webinar) beats launch", ev_mkt["status"] == "noise", ev_mkt["reason"])

# launch 친화 키워드(now accepts)도 잡히는지
it_l_webrtc = mk_item("together-changelog", "WebRTC for realtime speech-to-text",
                      "Realtime transcription and text-to-speech now accept WebRTC connections; client secret for each session.")
cat_l = radar.evaluate_rules(it_l_webrtc, rules, TODAY)["categories"]
check("launch pattern: 'now accept' hits launch", "launch" in cat_l, cat_l)

# select_digest: 변경 5 + 신규 4, 변경 먼저·신규 마지막, 총 9건 상한
def mk_launch(i, **kw):
    d = mk(id=f"L{i}", grade="P3", severity="launch", published=f"2026-12-2{0 + i % 8}", rule={"source_weight": 2})
    d.update(kw)
    return d
mix = [mk(id=f"C{i}", grade="P1", published="2026-12-28", rule={"source_weight": 3}) for i in range(7)]
mix += [mk_launch(i) for i in range(6)]
sel_mix = radar.select_digest(mix, rules, "digest")
ids_mix = [s["id"] for s in sel_mix]
chg_n = sum(1 for s in sel_mix if s["severity"] != "launch")
lch_n = sum(1 for s in sel_mix if s["severity"] == "launch")
check("select launch: total <= 9", len(sel_mix) <= 9, ids_mix)
check("select launch: change cap 5, launch cap 4", chg_n == 5 and lch_n == 4, (chg_n, lch_n, ids_mix))
check("select launch: all change items before launch", ids_mix[:5] == [f"C{i}" for i in range(5)] and all(x.startswith("L") for x in ids_mix[5:]), ids_mix)
few_launch = radar.select_digest(mix[:2] + [mk_launch(i) for i in range(6)], rules, "digest")
check("select launch: 2 change + 4 launch = 6", len(few_launch) == 6 and sum(1 for s in few_launch if s["severity"] == "launch") == 4,
      [s["id"] for s in few_launch])
mix_u = mix + [mk_launch(99, grade="P0", deadline="2027-01-01", days_left=3, deadline_soon=True)]
sel_um = radar.select_digest(mix_u, rules, "urgent")
check("urgent: launch excluded", all(s["severity"] != "launch" for s in sel_um), [s["id"] for s in sel_um])

# apply_llm_output: launch => grade P3, action_required False (LLM이 true를 줘도)
cand_nondep = {**cand, "structured_deprecation": False}
raw_lch = {"id": "x1", "severity": "launch", "action_required": True, "deadline": None,
           "affected": ["deepseek-ai/DeepSeek-V4.1-Flash-1214"], "replacement": None,
           "title_ko": "Together AI: DeepSeek-V4.1-Flash-1214 서버리스 출시", "summary_kr_3lines": ["a", "b"],
           "impact_kr": "i", "action_kr": "a", "confidence": 0.9, "source_url": "x", "is_noise": False}
m_lch = radar.apply_llm_output(cand_nondep, dict(raw_lch, _provider="gemini"), rules, TODAY)
check("llm launch: grade P3", m_lch["grade"] == "P3", m_lch["grade"])
check("llm launch: action_required forced false", m_lch["action_required"] is False, m_lch["action_required"])
check("archive_data: launch label", ad._severity_label("launch") == "신규 출시", ad._severity_label("launch"))

# ── 12) 5분 대본: 턴 배분·outline 순서·TTS 분할 ─────────────────────────────
check("plan turns: 5 change + 1 launch => (4, 3) = 28턴", ag._plan_turns(5, 1) == (4, 3), ag._plan_turns(5, 1))
for c_n, l_n in ((5, 4), (7, 2), (1, 0), (2, 3), (9, 0)):
    pc_, pl_ = ag._plan_turns(c_n, l_n)
    tot_ = 2 + c_n * pc_ + ((1 + l_n * pl_) if l_n else 0) + 2
    check(f"plan turns ({c_n},{l_n}): <=28 (outline이 홀수면 +1)", tot_ <= 28 and (tot_ >= 22 or pc_ >= 6 or pl_ >= 5), (pc_, pl_, tot_))

digest_mix = (
    [{"severity": "breaking", "title_ko": f"변경{i} 종료", "summary_kr_3lines": ["s1", "s2", "s3"],
      "impact_kr": "영향", "action_kr": "할 일", "deadline": "2027-01-14", "days_left": 15} for i in range(5)]
    + [{"severity": "launch", "title_ko": "신규 모델 출시", "summary_kr_3lines": ["가격 $0.24"],
        "impact_kr": "영향", "action_kr": "써보세요", "deadline": None, "days_left": None}]
)
outline = ag.build_script_outline(digest_mix)
check("outline: 28 turns", len(outline) == 28, len(outline))
check("outline: starts 수진, ends 민재", outline[0].startswith("1. 수진:") and outline[-1].startswith("28. 민재:"), (outline[0][:12], outline[-1][:12]))
first_launch_idx = next(i for i, l in enumerate(outline) if "[신규 출시]" in l)
last_change_idx = max(i for i, l in enumerate(outline) if "[변경·종료]" in l)
check("outline: change items before launch items", last_change_idx < first_launch_idx, (last_change_idx, first_launch_idx))
check("outline: transition line exists before launch", any("전환 멘트" in l for l in outline[last_change_idx + 1:first_launch_idx + 1]), outline[first_launch_idx - 1])
check("outline: brand instruction present", "5분 브리핑" in outline[0] and "팟캐스트 오~이지" in outline[-1], outline[0][:60])
sp_out = ag.build_script_outline([d for d in digest_mix if d["severity"] == "breaking"])
check("outline: no launch => no transition/launch line", not any("[신규 출시]" in l for l in sp_out) and not any("전환 멘트" in l for l in sp_out), sp_out[-3:])

pl_json = json.loads(ag.build_script_payload(digest_mix, "2026-12-30", "수"))
check("script payload: outline attached & 28 lines", len(pl_json.get("outline") or []) == 28, len(pl_json.get("outline") or []))
check("script payload: section marks change/launch", pl_json["items"][0]["section"] == "변경·종료" and pl_json["items"][-1]["section"].startswith("신규 출시"),
      (pl_json["items"][0]["section"], pl_json["items"][-1]["section"]))
check("script prompt: 5분·순서 규칙 포함", "5분 브리핑" in ag.SCRIPT_SYSTEM_PROMPT and "outline" in ag.SCRIPT_SYSTEM_PROMPT and "launch" in ag.SCRIPT_SYSTEM_PROMPT)

long_turns = [{"speaker": "수진" if i % 2 == 0 else "민재", "text": "가" * 120} for i in range(28)]
chunks_t = ag.split_turns_for_tts(long_turns, 1300)
check("tts split: >1 chunk", len(chunks_t) == 3, [len(c) for c in chunks_t])
check("tts split: each <= 1300 chars", all(sum(len(t["text"]) for t in c) <= 1300 for c in chunks_t), [sum(len(t["text"]) for t in c) for c in chunks_t])
check("tts split: all turns preserved in order", [t["text"] for c in chunks_t for t in c] == [t["text"] for t in long_turns])
short_turns = [{"speaker": "수진", "text": "짧은 대본"}] * 3
check("tts split: short => 1 chunk", len(ag.split_turns_for_tts(short_turns, 1300)) == 1)
check("mp3 bitrate constant = 48k", ag.MP3_BITRATE == "48k", ag.MP3_BITRATE)

# ── 13) 대본 마무리 보정: 브랜드 문구는 마지막 민재 줄 ──────────────────────
t_end = ag.parse_script("수진: 안녕하세요\n민재: 본론입니다\n수진: 마무리입니다. 이상, 팟캐스트 오~이지였습니다!\n민재: 오늘도 좋은 하루 보내세요!\n")
t_fix = ag.normalize_script_ending([dict(x) for x in t_end], log=lambda *a: None)
check("ending: brand moved to last 민재 turn", t_fix[-1]["speaker"] == "민재" and t_fix[-1]["text"].endswith("이상, 팟캐스트 오~이지였습니다!"), t_fix[-1])
check("ending: earlier turn keeps content without brand", "팟캐스트 오~이지였습니다" not in t_fix[-2]["text"] and "마무리입니다" in t_fix[-2]["text"], t_fix[-2])
t_ok = [{"speaker": "수진", "text": "안녕"}, {"speaker": "민재", "text": "이상, 팟캐스트 오~이지였습니다!"}]
check("ending: already ok unchanged", ag.normalize_script_ending([dict(x) for x in t_ok], log=lambda *a: None) == t_ok)
t_none = [{"speaker": "수진", "text": "안녕"}, {"speaker": "민재", "text": "잘 들으세요"}]
t_n2 = ag.normalize_script_ending([dict(x) for x in t_none], log=lambda *a: None)
check("ending: appended to last 민재", len(t_n2) == 2 and t_n2[-1]["text"].endswith("이상, 팟캐스트 오~이지였습니다!"), t_n2)
t_last_sj = [{"speaker": "수진", "text": "오늘은 여기까지"}]
t_n3 = ag.normalize_script_ending([dict(x) for x in t_last_sj], log=lambda *a: None)
check("ending: adds 민재 turn when last is 수진", t_n3[-1] == {"speaker": "민재", "text": "이상, 팟캐스트 오~이지였습니다!"}, t_n3)
_pub = ROOT / "docs" / "audio" / "2026-12-30.txt"
if _pub.exists():
    _pt = ag.normalize_script_ending(ag.parse_script(_pub.read_text(encoding="utf-8")), log=lambda *a: None)
    check("ending: published 12-30 script normalized to 민재 brand end", _pt[-1]["speaker"] == "민재" and _pt[-1]["text"].endswith("이상, 팟캐스트 오~이지였습니다!"), _pt[-1])

# ── 14) 같은 날 재실행 병합 회귀: 지연 2회차가 기존 6건 아카이브를 1건으로 덮어쓰지 않는다 ──
def _mk_res(rid, grade, severity, **kw):
    d = {"id": rid, "grade": grade, "severity": severity, "source_name": "OpenAI API Deprecations",
         "title_ko": f"항목 제목 {rid}", "original_title": f"orig {rid}",
         "summary_kr_3lines": [f"요약 {rid} 1", f"요약 {rid} 2", f"요약 {rid} 3"],
         "impact_kr": f"영향 {rid}", "action_kr": f"할 일 {rid}", "deadline": None, "days_left": None,
         "published": "2026-12-30", "affected": ["gpt-image-2"], "replacement": None,
         "source_url": f"https://example.com/{rid}", "engine": "llm:gemini", "source_id": "openai-api-deprecations",
         "vendor": "OpenAI", "action_required": True, "confidence": 0.9, "rule": {"source_weight": 3}}
    d.update(kw)
    return d

with tempfile.TemporaryDirectory() as td:
    docs = Path(td) / "docs"
    t_am = radar.datetime(2026, 12, 30, 11, 8, tzinfo=radar.KST)
    m_am = {**meta, "now": t_am, "llm_used": "gemini", "candidates_total": 7,
            "engine_note": "Gemini Flash-Lite 요약"}
    first_six = [
        _mk_res("e1", "P1", "breaking", published="2026-12-30"),
        _mk_res("e2", "P1", "breaking", deadline="2027-01-20", days_left=21, published="2026-07-20"),
        _mk_res("e3", "P1", "breaking", deadline="2027-01-22", days_left=23, published="2026-11-23"),
        _mk_res("e4", "P1", "breaking", deadline="2027-02-01", days_left=33, published="2026-11-05"),
        _mk_res("l1", "P3", "launch", published="2026-12-30"),
        _mk_res("l2", "P3", "launch", published="2026-12-30"),
    ]
    radar.write_archive(docs, first_six, m_am, rules, "https://radar.example.pages.dev")
    # 기존 오디오 메타(298.1초 · 1,789,104 B · 6건)를 붙여 둔다
    audio_dir = docs / "audio"; audio_dir.mkdir(parents=True, exist_ok=True)
    (audio_dir / "2026-12-30.mp3").write_bytes(b"ID3" + b"\x00" * 64000)
    (audio_dir / "2026-12-30.txt").write_text("수진: 안녕하세요\n민재: 반갑습니다\n", encoding="utf-8")
    old_audio = {"audio": "audio/2026-12-30.mp3", "script": "audio/2026-12-30.txt", "duration_sec": 298.1,
                 "size_bytes": 1789104, "items_count": 6, "engine": "gemini-tts:gemini-3.8-flash-tts",
                 "hosts": ["수진", "민재"], "title": "2026-12-30 (수) 5분 브리핑"}
    ad.set_audio_meta(docs, "2026-12-30", old_audio)
    ag.update_audio_index(docs)
    day_json = docs / "data" / "2026-12-30.json"
    before_items = json.loads(day_json.read_text(encoding="utf-8"))["items"]
    check("merge setup: 6 items (4 change + 2 launch)", len(before_items) == 6
          and sum(1 for x in before_items if x["severity"] == "launch") == 2, [x["id"] for x in before_items])

    # 11:52 지연 2회차: seen 때문에 새 항목 1건만 선별돼 들어온다 → 덮어쓰지 말고 병합해야 한다
    t_pm = radar.datetime(2026, 12, 30, 11, 52, tzinfo=radar.KST)
    m_pm = {**meta, "now": t_pm, "llm_used": "gemini", "candidates_total": 1,
            "engine_note": "Gemini Flash-Lite 요약"}
    new_one = [_mk_res("n1", "P1", "breaking", deadline="2027-02-10", days_left=42, published="2026-11-10",
                       title_ko="OpenAI 이미지 모델 gpt-image-2 계열, 2027-02-10 종료")]
    written = radar.write_archive(docs, new_one, m_pm, rules, "https://radar.example.pages.dev")
    merged_doc = json.loads(day_json.read_text(encoding="utf-8"))
    merged_items = merged_doc["items"]
    merged_ids = [x["id"] for x in merged_items]
    check("merge: 6 + 1 = 7 (not overwritten to 1)", len(merged_items) == 7, merged_ids)
    check("merge: new item included", "n1" in merged_ids, merged_ids)
    check("merge: existing items unchanged (summary/meta)", all(
        next(x for x in merged_items if x["id"] == b["id"]) == b for b in before_items), merged_ids)
    check("merge: change before launch, grade order", merged_ids ==
          ["e1", "e2", "e3", "e4", "n1", "l1", "l2"], merged_ids)
    check("merge: selected_count updated", merged_doc["selected_count"] == 7, merged_doc["selected_count"])
    check("merge: data index count updated",
          json.loads((docs / "data" / "index.json").read_text(encoding="utf-8"))["digests"][0]["items_count"] == 7)
    check("merge: html has 7 items",
          (docs / "2026-12-30.html").read_text(encoding="utf-8").count('<article class="item') == 7)
    check("merge: md has 7 items", (docs / "2026-12-30.md").read_text(encoding="utf-8").count("\n## ") == 7)
    check("merge: feed includes new title", "gpt-image-2" in (docs / "feed.xml").read_text(encoding="utf-8"))
    check("merge: existing audio meta kept until regenerated",
          merged_doc.get("audio", {}).get("duration_sec") == 298.1)
    check("merge: written files returned", len(written) >= 6, written)

    # 같은 날 다시 실행됐는데 새 항목이 없으면(이미 있는 ID만) 어떤 파일도 바꾸지 않는다
    snap = {p: p.read_bytes() for p in [day_json, docs / "2026-12-30.html", docs / "2026-12-30.md",
                                        docs / "feed.xml", docs / "data" / "index.json"]}
    dup = [_mk_res("e2", "P1", "breaking", title_ko="바뀐 제목이면 안 된다", deadline="2027-01-20", days_left=21)]
    again = radar.write_archive(docs, dup, {**m_pm, "now": radar.datetime(2026, 12, 30, 13, 0, tzinfo=radar.KST)},
                                rules, "https://radar.example.pages.dev")
    check("merge: no new items => no writes", again == [], again)
    check("merge: no new items leaves files untouched",
          all(p.read_bytes() == b for p, b in snap.items()))

    # 긴급(P0) 모드 실행은 그날 다이제스트 파일을 건드리지 않는다
    urgent_sel = [_mk_res("p0urgent", "P0", "breaking", deadline="2027-01-02", days_left=3)]
    uw = radar.write_archive(docs, urgent_sel, {**m_pm, "mode": "urgent"}, rules, "https://radar.example.pages.dev")
    check("urgent: write_archive skipped", uw == [], uw)
    check("urgent: digest files untouched", all(p.read_bytes() == b for p, b in snap.items()))

    # 상한: 기존 5 변경 + 4 출시 = 9건에서 새 항목은 상한 때문에 추가되지 않는다
    docs2 = Path(td) / "docs2"
    full9 = ([_mk_res(f"c{i}", "P1", "breaking", published="2026-12-30") for i in range(5)]
             + [_mk_res(f"ll{i}", "P3", "launch", published="2026-12-30") for i in range(4)])
    radar.write_archive(docs2, full9, m_am, rules, "")
    extra = [_mk_res("x1", "P0", "breaking", deadline="2027-01-01", days_left=2),
             _mk_res("x2", "P3", "launch")]
    radar.write_archive(docs2, extra, m_pm, rules, "")
    d2 = json.loads((docs2 / "data" / "2026-12-30.json").read_text(encoding="utf-8"))
    check("merge cap: total stays 9 and existing kept",
          len(d2["items"]) == 9 and [x["id"] for x in d2["items"]] == [f"c{i}" for i in range(5)] + [f"ll{i}" for i in range(4)],
          [x["id"] for x in d2["items"]])
    # 변경 5 상한: 기존 변경 2 + 신규 변경 4 → 변경 5 + 기존 출시 2 = 7
    docs3 = Path(td) / "docs3"
    base4 = [_mk_res("a1", "P1", "breaking", published="2026-12-30"), _mk_res("a2", "P1", "breaking", published="2026-12-30"),
             _mk_res("k1", "P3", "launch", published="2026-12-30"), _mk_res("k2", "P3", "launch", published="2026-12-30")]
    radar.write_archive(docs3, base4, m_am, rules, "")
    more4 = [_mk_res(f"b{i}", "P1", "breaking", published="2026-12-29") for i in range(4)]
    radar.write_archive(docs3, more4, m_pm, rules, "")
    d3 = json.loads((docs3 / "data" / "2026-12-30.json").read_text(encoding="utf-8"))
    check("merge cap: change cap 5 respected (2 existing + 3 new)",
          len(d3["items"]) == 7 and sum(1 for x in d3["items"] if x["severity"] != "launch") == 5
          and [x["id"] for x in d3["items"][:2]] == ["a1", "a2"], [x["id"] for x in d3["items"]])
    # 병합 결과 레코드가 대본 페이로드로 변환 가능(병합 전체 목록으로 오디오 재생성 경로)
    conv = [radar.record_to_result(x) for x in merged_items]
    pay = json.loads(ag.build_script_payload(conv, "2026-12-30", "수"))
    check("merge: merged records convert for audio payload", len(pay["items"]) == 7 and bool(pay["outline"]),
          len(pay["items"]))

# ── 15) 내 스택(providers) · 마이그레이션 · 챕터 ────────────────────────────
prov = ad.detect_providers({"vendor": "Together AI", "title": "Together AI: DeepSeek-V4.1-Flash 출시",
                            "summary": ["GLM-5.3 가격 인하"]})
check("providers: together+deepseek+zhipu", prov[:3] == ["together", "deepseek", "zhipu"], prov)
prov2 = ad.detect_providers({"vendor": "Anthropic", "title": "Anthropic: Claude Opus 4.5 모델 종료",
                             "models": ["claude-opus-4-5-20251101"]})
check("providers: anthropic", prov2 == ["anthropic"], prov2)

mig_raw = {"before": 'model: "gpt-realtime"', "after": 'model: "gpt-realtime-2.1"', "note": "2027-01-20 전까지"}
raw_mig = dict(outs[0]); raw_mig["migration"] = mig_raw; raw_mig["severity"] = "breaking"
m_mig = radar.apply_llm_output(cand, raw_mig, rules, TODAY)
check("llm: migration parsed", m_mig.get("migration") == mig_raw, m_mig.get("migration"))
raw_mig2 = dict(outs[0]); raw_mig2["migration"] = {"before": "", "after": "", "note": "x"}; raw_mig2["severity"] = "breaking"
check("llm: empty migration => None", radar.apply_llm_output(cand, raw_mig2, rules, TODAY).get("migration") is None)
raw_mig3 = dict(outs[0]); raw_mig3["migration"] = mig_raw; raw_mig3["severity"] = "launch"; raw_mig3["deadline"] = None
check("llm: launch migration forced None", radar.apply_llm_output(cand_nondep, raw_mig3, rules, TODAY).get("migration") is None)

rec_mig = ad.item_to_record(_mk_res("m1", "P1", "breaking", migration=mig_raw, affected=["gpt-realtime"]), "2026-12-30")
check("archive record: migration + providers kept",
      rec_mig.get("migration") == mig_raw and rec_mig.get("providers") == ["openai"],
      (rec_mig.get("migration"), rec_mig.get("providers")))
back_mig = radar.record_to_result(rec_mig)
check("record_to_result: migration/providers carried",
      back_mig.get("migration") == mig_raw and back_mig.get("providers") == ["openai"])

check("chapter label: model 종료",
      ag.chapter_label("OpenAI: gpt-5.5-cyber-preview 모델, 2027-02-01 종료", "OpenAI") == "gpt-5.5-cyber-preview 종료",
      ag.chapter_label("OpenAI: gpt-5.5-cyber-preview 모델, 2027-02-01 종료", "OpenAI"))
check("chapter label: 13종 종료",
      ag.chapter_label("OpenAI: 구형 음성·실시간 모델 13종, 2027-01-20 종료", "OpenAI") == "구형 음성·실시간 모델 13종 종료",
      ag.chapter_label("OpenAI: 구형 음성·실시간 모델 13종, 2027-01-20 종료", "OpenAI"))

ch_items = [
    _mk_res("c1", "P1", "breaking", title_ko="Together AI: 파인튜닝 리소스·세션 ID 포맷 변경",
            affected=["model resource IDs"], vendor="Together AI"),
    _mk_res("c2", "P1", "breaking", title_ko="OpenAI: 구형 음성·실시간 모델 13종, 2027-01-20 종료",
            affected=["gpt-realtime"], vendor="OpenAI"),
    _mk_res("c3", "P1", "breaking", title_ko="Anthropic: Claude Opus 4.5 모델, 2027-01-22 종료",
            affected=["claude-opus-4-5-20251101"], vendor="Anthropic"),
    _mk_res("c4", "P1", "breaking", title_ko="OpenAI: gpt-5.5-cyber-preview 모델, 2027-02-01 종료",
            affected=["gpt-5.5-cyber-preview"], vendor="OpenAI"),
    _mk_res("l1", "P3", "launch", title_ko="Together AI: DeepSeek-V4.1-Flash 서버리스 출시",
            affected=["deepseek-ai/DeepSeek-V4.1-Flash-1214"], vendor="Together AI"),
    _mk_res("l2", "P3", "launch", title_ko="Together AI: DeepSeek-V4.1-Flash 스팟 출시 및 GLM-5.3 인하",
            affected=["zai-org/GLM-5.3"], vendor="Together AI"),
]
_fake_texts = [
    "좋은 아침이에요 팟캐스트 오이지입니다", "오늘 목차입니다",
    "첫 번째 Together AI 파인튜닝 리소스 ID 소식", "ID 변경 설명", "영향", "할 일",
    "OpenAI 구형 음성 모델 13종 종료", "gpt-realtime 설명", "영향", "할 일",
    "Anthropic Claude Opus 4.5 종료", "claude-opus-4-5-20251101 설명", "영향", "할 일",
    "gpt-5.5-cyber-preview 종료", "설명", "영향", "할 일",
    "자, 이제 새로 나온 것도 볼게요", "Together AI DeepSeek-V4.1-Flash 서버리스 출시", "설명", "할 일",
    "DeepSeek-V4.1-Flash 스팟과 GLM-5.3 인하", "설명", "할 일",
    "오늘 정리", "내일 또 만나요 이상 팟캐스트 오이지였습니다",
]
fake_turns = [{"speaker": "수진" if i % 2 == 0 else "민재", "text": t} for i, t in enumerate(_fake_texts)]
blocks = ag.plan_chapter_blocks(fake_turns, ch_items)
check("chapter blocks: 27턴 → intro + 4 change + 2 launch + outro (8)", blocks is not None and len(blocks) == 8,
      blocks and len(blocks))
check("chapter blocks: launch1 includes transition turn",
      blocks[5]["turn_start"] == 18 and blocks[5]["turn_end"] == 22 and blocks[5]["item_index"] == 5, blocks[5])
check("chapter blocks: outro 2 turns",
      blocks[-1]["kind"] == "outro" and blocks[-1]["turn_start"] == 25 and blocks[-1]["turn_end"] == 27, blocks[-1])
blocks28 = ag.plan_chapter_blocks(fake_turns + [{"speaker": "민재", "text": "오늘도 화이팅"}], ch_items)
check("chapter blocks: 28턴(outro 3)도 허용", blocks28 is not None and blocks28[-1]["turn_end"] == 28,
      blocks28 and blocks28[-1])
check("chapter blocks: too few turns => None", ag.plan_chapter_blocks(fake_turns[:20], ch_items) is None)
bad_turns = [dict(t) for t in fake_turns]
for _k in range(14, 18):
    bad_turns[_k]["text"] = "아무 말"
check("chapter blocks: missing item markers => None", ag.plan_chapter_blocks(bad_turns, ch_items) is None)


def _pcm(sec):
    return b"\x01\x00" * int(ag.PCM_RATE * sec)


_ch_calls = []


def fake_synth(seg, api_key, models=None, timeout=300, log=print):
    _ch_calls.append(len(seg))
    m = (models or ag.DEFAULT_TTS_MODELS)[0] if len(_ch_calls) != 2 else "gemini-3.8-flash-lite-tts"
    return {"audio": b"WAV", "mime": "audio/wav", "model": m, "mp3_direct": False}


def fake_dec(audio, mime, mp3d, ffmpeg):
    return _pcm({1: 1.0, 2: 2.0, 3: 3.0, 4: 4.0, 5: 5.0, 6: 6.0, 7: 7.0, 8: 8.0}[len(_ch_calls)])


with mock.patch.object(ag, "synthesize_turns", side_effect=fake_synth), \
     mock.patch.object(ag, "_decode_to_pcm", side_effect=fake_dec), \
     mock.patch.object(ag.shutil, "which", return_value="/usr/bin/ffmpeg"):
    ch_synth = ag.synthesize_chaptered_audio(fake_turns, blocks, "k", log=lambda *a: None)
exp_starts = [0.0, 1.15, 3.3, 6.45, 10.6, 15.75, 21.9, 29.05]
check("chaptered tts: starts from real PCM lengths + 0.15s gaps",
      [c["start_sec"] for c in ch_synth["chapters"]] == [round(x, 2) for x in exp_starts],
      [c["start_sec"] for c in ch_synth["chapters"]])
check("chaptered tts: 8 chapters, item id/turn ranges mapped, label",
      len(ch_synth["chapters"]) == 8 and ch_synth["chapters"][1]["item_id"] == "c1"
      and ch_synth["chapters"][1]["turn_start"] == 2 and ch_synth["chapters"][1]["label"] == "파인튜닝 리소스·세션 ID 포맷 변경"
      and ch_synth["chapters"][-1]["kind"] == "outro", ch_synth["chapters"][1])
check("chaptered tts: fallback flag recorded (block 2 flash-lite)",
      ch_synth["diagnostics"]["blocks"][1]["fallback"] is True and ch_synth["diagnostics"]["blocks"][0]["fallback"] is False,
      ch_synth["diagnostics"]["blocks"][:2])
check("chaptered tts: mode per-block, chapter_fallback False",
      ch_synth["diagnostics"]["chapter_mode"] == "per-block" and ch_synth["diagnostics"]["chapter_fallback"] is False)
with mock.patch.object(ag, "synthesize_turns", side_effect=RuntimeError("HTTP 429")), \
     mock.patch.object(ag.time, "sleep", lambda *a: None), \
     mock.patch.object(ag.shutil, "which", return_value="/usr/bin/ffmpeg"):
    try:
        ag.synthesize_chaptered_audio(fake_turns, blocks, "k", log=lambda *a: None)
        check("chaptered tts: failure raises ChapterSynthesisError", False)
    except ag.ChapterSynthesisError:
        check("chaptered tts: failure raises ChapterSynthesisError", True)

# ── 16) TTS 조각별 폴백 로깅 · 하루 요약 집계(audio_stats.json) ────────────────
import base64 as _b64


class _TTSFakeResp:
    def __init__(self, status, data):
        self.status_code = status
        self._d = data
        self.text = json.dumps(data)

    def json(self):
        return self._d


def _tts_ok_resp(audio=b"WAV-AUDIO"):
    return _TTSFakeResp(200, {"candidates": [{"content": {"parts": [
        {"inlineData": {"data": _b64.b64encode(audio).decode("ascii"), "mimeType": "audio/wav"}}]}}]})


def _tts_err_resp(status):
    return _TTSFakeResp(status, {"error": {"code": status, "message": "quota"}})


_small_turns = [{"speaker": "수진", "text": "안녕하세요 반갑습니다"},
                {"speaker": "민재", "text": "오늘 소식 시작합니다"}]

# 16-1) synthesize_turns: 429 → flash-lite 폴백 시 requested/attempts/ms가 남는다
_tts_urls = []


def _post_tts_fallback(url, **kw):
    _tts_urls.append(url)
    if "/gemini-3.8-flash-tts:" in url:
        return _tts_err_resp(429)
    return _tts_ok_resp()


_tts_urls.clear()
with mock.patch.object(ag.requests, "post", side_effect=_post_tts_fallback), \
     mock.patch.object(ag.shutil, "which", return_value="/usr/bin/ffmpeg"):
    t_res = ag.synthesize_turns(_small_turns, "k", models=None, log=lambda *a: None)
check("tts log: falls back to flash-lite after 429",
      t_res["model"] == "gemini-3.8-flash-lite-tts" and t_res["requested_model"] == "gemini-3.8-flash-tts"
      and t_res["attempts"] == 2 and isinstance(t_res["ms"], int) and t_res["ms"] >= 0, t_res)
rec_fb = ag.make_tts_chunk_record(1, 30, t_res["requested_model"], t_res["model"],
                                  t_res["attempts"], t_res["ms"], True)
check("tts log: fallback record fields",
      rec_fb == {"chunk": 1, "chars": 30, "requested_model": "gemini-3.8-flash-tts",
                 "used_model": "gemini-3.8-flash-lite-tts", "fallback": True, "attempts": 2,
                 "ms": t_res["ms"], "ok": True}, rec_fb)

# 16-2) 요청 모델이 바로 성공하면 fallback=false · attempts=1
_tts_urls.clear()
with mock.patch.object(ag.requests, "post", side_effect=lambda url, **kw: (_tts_urls.append(url), _tts_ok_resp())[1]), \
     mock.patch.object(ag.shutil, "which", return_value="/usr/bin/ffmpeg"):
    t_ok = ag.synthesize_turns(_small_turns, "k", models=None, log=lambda *a: None)
rec_ok = ag.make_tts_chunk_record(1, 30, t_ok["requested_model"], t_ok["model"],
                                  t_ok["attempts"], t_ok["ms"], True)
check("tts log: success first model → fallback False, attempts 1",
      t_ok["model"] == "gemini-3.8-flash-tts" and t_ok["attempts"] == 1 and rec_ok["fallback"] is False, t_ok)

# 16-3) 전부 429 면 예외에 시도 횟수·소요 ms 가 붙고, 실패 기록은 ok=false·used_model=None
try:
    with mock.patch.object(ag.requests, "post", side_effect=lambda url, **kw: _tts_err_resp(429)), \
         mock.patch.object(ag.shutil, "which", return_value="/usr/bin/ffmpeg"):
        ag.synthesize_turns(_small_turns, "k", models=None, log=lambda *a: None)
    check("tts log: all 429 raises", False)
except RuntimeError as e:
    rec_fail = ag.make_tts_chunk_record(1, 30, getattr(e, "requested_model", ""), None,
                                        getattr(e, "tts_attempts", 0), getattr(e, "tts_ms", 0), False)
    check("tts log: failed call keeps ok False, used_model None, attempts 2",
          rec_fail["ok"] is False and rec_fail["used_model"] is None and rec_fail["fallback"] is False
          and rec_fail["attempts"] == 2, rec_fail)

# 16-4) 요약 계산(avg_ms · p95_ms)과 한국어 한 줄 로그 형식
_ms8 = [800, 900, 1000, 1100, 1200, 1240, 1500, 2800]
_chunks8 = [ag.make_tts_chunk_record(i, 100 + i, "gemini-3.8-flash-tts",
                                     "gemini-3.8-flash-lite-tts" if i <= 5 else "gemini-3.8-flash-tts",
                                     2 if i <= 5 else 1, ms, True)
            for i, ms in enumerate(_ms8, 1)]
_sum8 = ag.summarize_tts_chunks(_chunks8)
check("tts summary: chunks/fallbacks/failures/avg_ms/p95_ms",
      _sum8 == {"chunks": 8, "fallbacks": 5, "failures": 0, "avg_ms": int(round(sum(_ms8) / 8)),
                "p95_ms": 2800}, _sum8)
line8 = ag.format_tts_chunk_summary_line(_chunks8, {"chunks": 8, "fallbacks": 5, "failures": 0,
                                                    "avg_ms": 1240, "p95_ms": 2800})
check("tts summary: Korean one-line log format",
      line8 == "TTS 조각 8개 · 폴백 5 · 실패 0 · 평균 1.24s · 최대 2.8s", line8)
_sum_fail = ag.summarize_tts_chunks(_chunks8[:7] + [ag.make_tts_chunk_record(8, 100, "gemini-3.8-flash-tts", None, 4, 5000, False)])
check("tts summary: failed chunk counted in failures, not fallback",
      _sum_fail["failures"] == 1 and _sum_fail["fallbacks"] == 5, _sum_fail)

# 16-5) 챕터별 합성: diagnostics 에 기존 키 유지 + chunks·summary 추가
_c2 = []


def _fake_synth_b(seg, api_key, models=None, timeout=300, log=print):
    _c2.append(len(seg))
    i = len(_c2)
    m_list = models or ag.DEFAULT_TTS_MODELS
    m = m_list[0] if i % 2 == 1 else "gemini-3.8-flash-lite-tts"
    return {"audio": b"WAV", "mime": "audio/wav", "model": m, "mp3_direct": False,
            "requested_model": m_list[0], "attempts": 1 if i % 2 == 1 else 2, "ms": 1000 + i * 100}


with mock.patch.object(ag, "synthesize_turns", side_effect=_fake_synth_b), \
     mock.patch.object(ag, "_decode_to_pcm", side_effect=lambda *a: _pcm(1.0)), \
     mock.patch.object(ag.shutil, "which", return_value="/usr/bin/ffmpeg"):
    ch_logged = ag.synthesize_chaptered_audio(fake_turns, blocks, "k", log=lambda *a: None)
dlog = ch_logged["diagnostics"]
check("chaptered log: chunks list 8 + existing blocks key kept",
      len(dlog["chunks"]) == 8 and len(dlog["blocks"]) == 8 and dlog["chapter_mode"] == "per-block", list(dlog))
check("chaptered log: chunk record fields (block 2 fallback)",
      dlog["chunks"][1] == {"chunk": 2,
                            "chars": sum(len(t["text"]) for t in fake_turns[blocks[1]["turn_start"]:blocks[1]["turn_end"]]),
                            "requested_model": "gemini-3.8-flash-tts", "used_model": "gemini-3.8-flash-lite-tts",
                            "fallback": True, "attempts": 2, "ms": 1200, "ok": True}, dlog["chunks"][1])
check("chaptered log: summary computed",
      dlog["summary"] == {"chunks": 8, "fallbacks": 4, "failures": 0, "avg_ms": 1450, "p95_ms": 1800}, dlog["summary"])

# 16-6) 조각 합성(synthesize_script_audio): 조각별 기록 + 실패 조각 ok:false
_long_turns = [{"speaker": "수진", "text": "가" * 600},
               {"speaker": "민재", "text": "나" * 600},
               {"speaker": "수진", "text": "다" * 600}]
_chunk_out = [
    {"audio": b"WAV", "mime": "audio/wav", "model": "gemini-3.8-flash-tts", "mp3_direct": False,
     "requested_model": "gemini-3.8-flash-tts", "attempts": 1, "ms": 200},
    {"audio": b"WAV", "mime": "audio/wav", "model": "gemini-3.8-flash-lite-tts", "mp3_direct": False,
     "requested_model": "gemini-3.8-flash-tts", "attempts": 2, "ms": 400},
]
with mock.patch.object(ag, "synthesize_turns", side_effect=lambda *a, **k: _chunk_out.pop(0)), \
     mock.patch.object(ag, "_decode_to_pcm", side_effect=lambda *a: _pcm(1.0)), \
     mock.patch.object(ag.shutil, "which", return_value="/usr/bin/ffmpeg"):
    ch_script = ag.synthesize_script_audio(_long_turns, "k", log=lambda *a: None)
slog = ch_script["diagnostics"]
check("chunked log: 2 chunks with chars and fallback",
      len(slog["chunks"]) == 2 and slog["chunks"][0]["chars"] == 1200 and slog["chunks"][1]["chars"] == 600
      and slog["chunks"][1]["fallback"] is True and slog["chunks"][1]["attempts"] == 2, slog["chunks"])
check("chunked log: summary",
      slog["summary"] == {"chunks": 2, "fallbacks": 1, "failures": 0, "avg_ms": 300, "p95_ms": 400}, slog["summary"])

_err_src = RuntimeError("HTTP 429")
_err_src.tts_attempts = 2
_err_src.tts_ms = 50
with mock.patch.object(ag, "synthesize_turns", side_effect=_err_src), \
     mock.patch.object(ag.shutil, "which", return_value="/usr/bin/ffmpeg"):
    try:
        ag.synthesize_script_audio(_long_turns, "k", log=lambda *a: None)
        check("chunked log: failure raises RuntimeError w/ chunk_logs", False)
    except RuntimeError as e:
        fl = getattr(e, "chunk_logs", [])
        check("chunked log: failed chunk kept ok False (2 retries × 2 models)",
              len(fl) == 1 and fl[0]["ok"] is False and fl[0]["attempts"] == 4 and fl[0]["ms"] == 100
              and fl[0]["used_model"] is None and fl[0]["chunk"] == 1, fl)

# 16-7) audio_stats.json: 생성 · 다른 날 보존 · 같은 날 덮어쓰기
with tempfile.TemporaryDirectory() as td:
    docs_s = Path(td) / "docs"
    diag_a = {"chunks": _chunks8, "summary": _sum8}
    ad.update_audio_stats(docs_s, "2026-12-30", diag_a)
    stats_path = docs_s / "data" / "audio_stats.json"
    saved = json.loads(stats_path.read_text(encoding="utf-8"))
    check("audio_stats: file created with day entry",
          set(saved.keys()) == {"days", "updated_at"}
          and saved["days"]["2026-12-30"] == {"chunks": 8, "fallbacks": 5, "failures": 0,
                                                "avg_ms": 1318, "max_ms": 2800}
          and isinstance(saved["updated_at"], str), saved)
    diag_b = {"chunks": [ag.make_tts_chunk_record(1, 50, "gemini-3.8-flash-tts", None, 2, 300, False)],
              "summary": {"chunks": 1, "fallbacks": 0, "failures": 1, "avg_ms": 300, "p95_ms": 300}}
    ad.update_audio_stats(docs_s, "2026-12-29", diag_b)
    saved2 = json.loads(stats_path.read_text(encoding="utf-8"))
    check("audio_stats: other day preserved",
          saved2["days"]["2026-12-29"] == {"chunks": 1, "fallbacks": 0, "failures": 1, "avg_ms": 300, "max_ms": 300}
          and saved2["days"]["2026-12-30"] == saved["days"]["2026-12-30"], saved2["days"])
    diag_c = {"chunks": [ag.make_tts_chunk_record(1, 10, "gemini-3.8-flash-tts", "gemini-3.8-flash-tts", 1, 700, True)],
              "summary": {"chunks": 1, "fallbacks": 0, "failures": 0, "avg_ms": 700, "p95_ms": 700}}
    ad.update_audio_stats(docs_s, "2026-12-30", diag_c)
    saved3 = json.loads(stats_path.read_text(encoding="utf-8"))
    check("audio_stats: same day overwritten, other day kept",
          saved3["days"]["2026-12-30"] == {"chunks": 1, "fallbacks": 0, "failures": 0, "avg_ms": 700, "max_ms": 700}
          and saved3["days"]["2026-12-29"]["failures"] == 1, saved3["days"])
    before = stats_path.read_text(encoding="utf-8")
    check("audio_stats: diagnostics without chunks → no-op",
          ad.update_audio_stats(docs_s, "2026-12-30", {}) is None
          and stats_path.read_text(encoding="utf-8") == before)

# 16-8) generate_daily_audio: 챕터 실패 → 조각 폴백 시 실패 블록 + 조각 기록 병합 · 한 줄 로그 · audio_stats · data JSON
with tempfile.TemporaryDirectory() as td:
    docs_g = Path(td) / "docs"
    now_g = radar.datetime(2026, 12, 30, 7, 43, tzinfo=radar.KST)
    meta_g = {"now": now_g, "mode": "digest", "candidates_total": 6, "llm_used": "gemini", "engine_note": "x"}
    ad.write_daily_data(docs_g, ch_items, meta_g)
    failed3 = [
        ag.make_tts_chunk_record(1, 147, "gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", 2, 800, True),
        ag.make_tts_chunk_record(2, 348, "gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", 2, 900, True),
        ag.make_tts_chunk_record(3, 384, "gemini-3.8-flash-tts", None, 4, 1200, False),
    ]
    chunk_retry = [
        ag.make_tts_chunk_record(1, 900, "gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", 2, 1000, True),
        ag.make_tts_chunk_record(2, 800, "gemini-3.8-flash-tts", "gemini-3.8-flash-tts", 1, 600, True),
        ag.make_tts_chunk_record(3, 600, "gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", 2, 1100, True),
    ]
    e_ch = ag.ChapterSynthesisError("TTS 블록 3/8 합성 실패: HTTP 429")
    e_ch.chunk_logs = failed3

    def _fake_script_audio(turns, api_key, models=None, timeout=300, log=print):
        return {"audio": ag._wav_bytes_from_raw(_pcm(1.0)), "mime": "audio/wav",
                "model": "gemini-3.8-flash-tts,gemini-3.8-flash-lite-tts", "mp3_direct": False,
                "chunks": 3, "models": ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"],
                "chunk_logs": [dict(c) for c in chunk_retry],
                "diagnostics": ag._with_chunk_diagnostics({"chapter_mode": "chunked"}, [dict(c) for c in chunk_retry])}

    log_lines = []
    with mock.patch.object(ag, "request_script_with_length", return_value=(fake_turns, "gemini-3.5-flash-lite")), \
         mock.patch.object(ag, "normalize_script_ending", side_effect=lambda turns, log=print: turns), \
         mock.patch.object(ag, "synthesize_chaptered_audio", side_effect=e_ch), \
         mock.patch.object(ag, "synthesize_script_audio", side_effect=_fake_script_audio), \
         mock.patch.object(ag, "encode_to_mp3",
                           side_effect=lambda audio, mime, out, **kw: (Path(out).write_bytes(b"ID3" + b"\x00" * 600), Path(out))[1]), \
         mock.patch.object(ag, "probe_duration", return_value=12.3):
        am = ag.generate_daily_audio(docs_g, ch_items, meta_g, api_key="k", log=log_lines.append)
    dg = am["diagnostics"]
    check("generate: chunk_fallback keeps failed block + chunk logs renumbered 1..6",
          dg["chapter_mode"] == "chunk_fallback" and [c["chunk"] for c in dg["chunks"]] == [1, 2, 3, 4, 5, 6]
          and dg["summary"]["chunks"] == 6 and dg["summary"]["failures"] == 1
          and dg["summary"]["fallbacks"] == 4, dg)
    check("generate: summary numbers",
          dg["summary"] == {"chunks": 6, "fallbacks": 4, "failures": 1, "avg_ms": 933, "p95_ms": 1200}, dg["summary"])
    stats_g = json.loads((docs_g / "data" / "audio_stats.json").read_text(encoding="utf-8"))
    check("generate: audio_stats day entry written",
          stats_g["days"]["2026-12-30"] == {"chunks": 6, "fallbacks": 4, "failures": 1, "avg_ms": 933, "max_ms": 1200},
          stats_g)
    summary_lines = [ln for ln in log_lines if "TTS 조각" in ln]
    check("generate: Korean one-line summary logged",
          any(ln.strip() == "TTS 조각 6개 · 폴백 4 · 실패 1 · 평균 0.93s · 최대 1.2s" for ln in summary_lines),
          summary_lines)
    check("generate: docs/data json keeps diagnostics as-is",
          ad.set_audio_meta(docs_g, "2026-12-30", am) is True
          and json.loads((docs_g / "data" / "2026-12-30.json").read_text(encoding="utf-8"))["audio"]["diagnostics"] == dg)
    didx_g = json.loads((docs_g / "data" / "index.json").read_text(encoding="utf-8"))
    check("generate: audio_stats.json not listed as a digest",
          [x["date"] for x in didx_g["digests"]] == ["2026-12-30"], [x["date"] for x in didx_g["digests"]])

# 16-9) 정상 per-block 경로: diagnostics.chunks·summary 가 audio_meta 로 그대로 전달
with tempfile.TemporaryDirectory() as td:
    docs_p = Path(td) / "docs"
    with mock.patch.object(ag, "request_script_with_length", return_value=(fake_turns, "gemini-3.5-flash-lite")), \
         mock.patch.object(ag, "normalize_script_ending", side_effect=lambda turns, log=print: turns), \
         mock.patch.object(ag, "synthesize_chaptered_audio", return_value=ch_logged), \
         mock.patch.object(ag, "encode_to_mp3",
                           side_effect=lambda audio, mime, out, **kw: (Path(out).write_bytes(b"ID3" + b"\x00" * 600), Path(out))[1]), \
         mock.patch.object(ag, "probe_duration", return_value=12.3):
        am_p = ag.generate_daily_audio(docs_p, ch_items, meta_g, api_key="k", log=lambda *a: None)
    check("generate: per-block diagnostics chunks/summary carried",
          am_p["diagnostics"]["chunks"] == ch_logged["diagnostics"]["chunks"]
          and am_p["diagnostics"]["summary"]["chunks"] == 8
          and am_p["diagnostics"]["chapter_mode"] == "per-block", am_p.get("diagnostics"))

# ── 17) 리마인드: 선별이 적은 날 지난 방송의 마감·바뀐 소식을 다시 챙긴다 ──────────
def _mk_rem_doc(rid, title, deadline=None, priority="P1", content_hash=None, vendor="OpenAI",
                url="https://example.com/r", published="2026-07-20"):
    return {"id": rid, "date": "2026-12-30", "priority": priority, "severity": "breaking",
            "source": f"{vendor} API Deprecations", "source_id": "src", "vendor": vendor,
            "title": title, "summary": ["s"], "why_it_matters": "i", "action": "a",
            "deadline": deadline, "days_left": None, "published": published, "models": [],
            "url": url, "engine": "llm:gemini", "confidence": 0.9, "content_hash": content_hash}


with tempfile.TemporaryDirectory() as td:
    docs_r = Path(td) / "docs"
    data_r = docs_r / "data"
    data_r.mkdir(parents=True)
    (data_r / "2026-12-30.json").write_text(json.dumps({"date": "2026-12-30", "items": [
        _mk_rem_doc("r1", "OpenAI: 구형 음성 모델 13종, 2027-01-20 종료", "2027-01-20"),
        _mk_rem_doc("r2", "Anthropic: Claude Opus 4.5, 2027-01-22 종료", "2027-01-22", vendor="Anthropic"),
        _mk_rem_doc("r3", "OpenAI: gpt-5.5-cyber-preview, 2027-02-01 종료", "2027-02-01"),
        _mk_rem_doc("r4", "Together AI: 파인튜닝 ID 포맷 변경", None, vendor="Together AI"),
        _mk_rem_doc("r5", "OpenAI: 먼 마감", "2027-06-30"),  # deadline_days(45) 밖
    ]}, ensure_ascii=False), encoding="utf-8")

    T_RM = date(2026, 12, 31)
    sel3 = [_mk_res("n1", "P1", "breaking", deadline="2027-01-03", days_left=3),
            _mk_res("n2", "P1", "breaking", deadline="2027-01-04", days_left=4),
            _mk_res("n3", "P1", "breaking", deadline="2027-01-05", days_left=5)]

    # (a) selected 3건 이하 + 지난 날 마감 항목 → 리마인드 3건, D-20/D-22/D-32 순
    rem3 = radar.compute_reminders(T_RM, sel3, {}, docs_r, rules)
    check("reminder: selected 3 => 3 deadline reminders sorted by days_left",
          [r["id"] for r in rem3] == ["r1", "r2", "r3"] and [r["days_left"] for r in rem3] == [20, 22, 32],
          [(r["id"], r["days_left"]) for r in rem3])
    check("reminder: deadline item fields",
          all(all(k in r for k in ("kind", "id", "title", "vendor", "deadline", "days_left",
                                    "url", "priority", "from_date")) for r in rem3)
          and rem3[0]["kind"] == "deadline" and rem3[0]["from_date"] == "2026-12-30"
          and rem3[0]["priority"] == "P1" and rem3[0]["url"] == "https://example.com/r", rem3[0])
    check("reminder: non-deadline / out-of-horizon records excluded",
          "r4" not in [r["id"] for r in rem3] and "r5" not in [r["id"] for r in rem3], rem3)
    check("reminder: config defaults when rules has no reminder block",
          radar.reminder_config({}) == radar.REMINDER_DEFAULTS
          and rules.get("reminder", {}).get("max_selected") == 3 and rules["reminder"]["max_items"] == 4)
    check("reminder: disabled flag => none",
          radar.compute_reminders(T_RM, sel3, {}, docs_r, {**rules, "reminder": {"enabled": False}}) == [])

    # (a2) selected 0건 + 리마인드 → 메시지·MD·HTML·data JSON 에 리마인드가 들어간다
    meta_r = {**meta, "now": radar.datetime(2026, 12, 31, 9, 47, tzinfo=radar.KST), "candidates_total": 0,
              "engine_note": "규칙 필터 프리뷰(LLM 키 없음)", "site_url": "", "reminders": rem3}
    m_empty = radar.build_telegram_messages([], meta_r, rules)
    check("reminder msg: empty digest keeps base guide then reminder section before footer",
          len(m_empty) == 1 and "기준을 넘는 변경이 없습니다" in m_empty[0] and "리마인드" in m_empty[0]
          and "• ⏰ D-20 · 2027-01-20 · OpenAI: 구형 음성 모델 13종, 2027-01-20 종료 (https://example.com/r)" in m_empty[0]
          and "• ⏰ D-32 · 2027-02-01" in m_empty[0]
          and m_empty[0].index("기준을 넘는") < m_empty[0].index("⏰ <b>리마인드</b>")
          and m_empty[0].index("⏰ <b>리마인드</b>") < m_empty[0].index("📊 후보 0건 중 0건 선별")
          and m_empty[0].rstrip().endswith("</i>"), m_empty)
    md_r = radar.render_digest_markdown([], meta_r, rules)
    check("reminder md: section after empty guide",
          "해당 변경이 없습니다." in md_r and "## ⏰ 리마인드" in md_r and "D-20" in md_r
          and md_r.index("해당 변경이 없습니다.") < md_r.index("리마인드")
          and "[OpenAI: 구형 음성 모델 13종, 2027-01-20 종료](https://example.com/r)" in md_r, md_r)
    html_r = radar.render_archive_html([], meta_r, rules)
    check("reminder html: section added with link",
          '<section class="reminders">' in html_r and "D-20" in html_r and 'href="https://example.com/r"' in html_r
          and html_r.index("해당 변경이 없습니다.") < html_r.index('<section class="reminders">'), html_r[:300])

    # 선별 0건이어도 reminders 가 있으면 새 날 아카이브·data JSON 이 발행된다
    docs_r2 = Path(td) / "docs2"
    w_r = radar.write_archive(docs_r2, [], meta_r, rules, "")
    doc31 = json.loads((docs_r2 / "data" / "2026-12-31.json").read_text(encoding="utf-8"))
    check("reminder archive: empty selected + reminders => files written",
          len(w_r) in (5, 6) and doc31["items"] == [] and len(doc31["reminders"]) == 3
          and doc31["reminders"][0]["days_left"] == 20 and doc31["selected_count"] == 0,
          (w_r, doc31.get("reminders")))
    check("reminder archive: md/html carry reminder section",
          "리마인드" in (docs_r2 / "2026-12-31.md").read_text(encoding="utf-8")
          and "리마인드" in (docs_r2 / "2026-12-31.html").read_text(encoding="utf-8"))

    # (b) selected 4건이면 리마인드 미생성 · urgent 미생성 · 오늘 선별 id 제외
    sel4 = sel3 + [_mk_res("n4", "P1", "breaking", deadline="2027-01-06", days_left=6)]
    check("reminder: selected 4 => no reminders", radar.compute_reminders(T_RM, sel4, {}, docs_r, rules) == [])
    check("reminder: urgent mode => no reminders",
          radar.compute_reminders(T_RM, sel3, {}, docs_r, rules, mode="urgent") == [])
    sel_with_r1 = [_mk_res("r1", "P1", "breaking", deadline="2027-01-20", days_left=20, title_ko="오늘의 r1")]
    rem_excl = radar.compute_reminders(T_RM, sel_with_r1, {}, docs_r, rules)
    check("reminder: today's selected id excluded", [r["id"] for r in rem_excl] == ["r2", "r3"], rem_excl)

    # (c) content_hash: 레코드 저장 · 마감일/본문 변경 감지
    rec_h = ad.item_to_record(_mk_res("h1", "P1", "breaking", content_hash="abc123"), "2026-12-31")
    check("content_hash: item_to_record stores hash", rec_h.get("content_hash") == "abc123", rec_h.get("content_hash"))
    check("content_hash: record_to_result carries hash", radar.record_to_result(rec_h).get("content_hash") == "abc123")
    it_ch = mk_item("openai-api-deprecations", "Model shutdown", "Legacy model shuts down Jan 20, 2027")
    it_ch.extra["shutdown_date"] = "2027-01-20"
    res_ch = radar.build_rule_result(it_ch, radar.evaluate_rules(it_ch, rules, T_RM), rules, T_RM)
    it_same = mk_item("openai-api-deprecations", "Model shutdown", "  legacy  MODEL shuts down\nJan 20, 2027 ")
    it_same.extra["shutdown_date"] = "2027-01-20"
    it_diff = mk_item("openai-api-deprecations", "Model shutdown", "Legacy model shuts down Jan 20, 2027")
    it_diff.extra["shutdown_date"] = "2027-01-25"
    check("content_hash: build_rule_result sha1 normalizes title+body+deadline",
          len(res_ch.get("content_hash") or "") == 40
          and res_ch["content_hash"] == radar.content_hash_for(it_same)
          and res_ch["content_hash"] != radar.content_hash_for(it_diff), res_ch.get("content_hash"))

    docs_c = Path(td) / "docs_c"
    data_c = docs_c / "data"
    data_c.mkdir(parents=True)
    it_old = mk_item("openai-api-deprecations", "Model shutdown", "Legacy model shuts down Jan 20, 2027")
    it_old.extra["shutdown_date"] = "2027-01-20"
    h_old = radar.content_hash_for(it_old)
    it_new3 = mk_item("openai-api-deprecations", "Model shutdown", "unchanged body")
    it_new3.id = "u3"
    it_new4 = mk_item("openai-api-deprecations", "Model shutdown", "whatever")
    it_new4.id = "u4"
    (data_c / "2026-12-30.json").write_text(json.dumps({"date": "2026-12-30", "items": [
        _mk_rem_doc("u1", "OpenAI: 종료일 바뀐 모델", "2027-06-30", content_hash=h_old),  # 예전 마감일(45일 밖)
        _mk_rem_doc("u2", "OpenAI: 본문 바뀐 모델", None, content_hash=h_old),
        _mk_rem_doc("u3", "OpenAI: 안 바뀐 모델", None, content_hash=radar.content_hash_for(it_new3)),
        _mk_rem_doc("u4", "OpenAI: 해시 없던 옛 레코드", None, content_hash=None),
    ]}, ensure_ascii=False), encoding="utf-8")
    it_new1 = mk_item("openai-api-deprecations", "Model shutdown", "Legacy model shuts down Jan 20, 2027")
    it_new1.extra["shutdown_date"] = "2027-01-25"
    it_new1.id = "u1"
    it_new2 = mk_item("openai-api-deprecations", "Model shutdown", "Legacy model shuts down — added migration note")
    it_new2.extra["shutdown_date"] = None
    it_new2.id = "u2"
    rem_u = radar.compute_reminders(date(2026, 12, 31), [], {"u1": it_new1, "u2": it_new2,
                                                             "u3": it_new3, "u4": it_new4}, docs_c, rules)
    by_u = {r["id"]: r for r in rem_u}
    check("reminder updated: deadline change detected with note",
          by_u.get("u1", {}).get("kind") == "updated"
          and by_u["u1"]["note"] == "마감일 2027-06-30 → 2027-01-25"
          and by_u["u1"]["deadline"] == "2027-01-25" and by_u["u1"]["days_left"] == 25, by_u)
    check("reminder updated: body change detected with generic note",
          by_u.get("u2", {}).get("kind") == "updated" and by_u["u2"]["note"] == "원문 내용이 바뀌었어요"
          and by_u["u2"]["from_date"] == "2026-12-30" and by_u["u2"]["deadline"] is None, by_u.get("u2"))
    check("reminder updated: unchanged hash / legacy record without hash ignored",
          set(by_u) == {"u1", "u2"}, by_u)
    # updated 는 지난 방송에 실린 지 updated_days 이내인 레코드만
    data_c2 = docs_c / "data"
    (data_c2 / "2026-12-10.json").write_text(json.dumps({"date": "2026-12-10", "items": [
        _mk_rem_doc("old1", "OpenAI: 오래된 방송의 바뀐 모델", None, content_hash="oldhash")]},
        ensure_ascii=False), encoding="utf-8")
    it_old1 = mk_item("openai-api-deprecations", "Model shutdown", "changed text")
    it_old1.id = "old1"
    rem_old = radar.compute_reminders(date(2026, 12, 31), [], {"old1": it_old1}, docs_c, rules)
    check("reminder updated: record older than updated_days ignored",
          "old1" not in [r["id"] for r in rem_old], rem_old)
    # 마감 먼저 → 바뀐 것, 같은 id 중복은 최신 방송 한 번만
    data_c3 = docs_c / "data"
    (data_c3 / "2026-12-29.json").write_text(json.dumps({"date": "2026-12-29", "items": [
        _mk_rem_doc("d1", "OpenAI: 2027-01-05 마감", "2027-01-05"),
        _mk_rem_doc("u1", "OpenAI: 종료일 바뀐 모델(이전 방송)", None, content_hash="older-hash")]},
        ensure_ascii=False), encoding="utf-8")
    rem_order = radar.compute_reminders(date(2026, 12, 31), [], {"u1": it_new1, "u2": it_new2}, docs_c, rules)
    check("reminder order: deadlines by days_left first, then updated, capped at max_items",
          [r["id"] for r in rem_order] == ["d1", "u2", "u1"]
          and [r["kind"] for r in rem_order] == ["deadline", "updated", "updated"], rem_order)
    check("reminder dedupe: same id on 12-29+12-30 appears once with newest from_date",
          sum(1 for r in rem_order if r["id"] == "u1") == 1 and rem_order[2]["from_date"] == "2026-12-30"
          and rem_order[2]["title"] == "OpenAI: 종료일 바뀐 모델", rem_order)

    # (d) 리마인드가 없을 때 기존 메시지·MD·대본은 그대로
    expect_empty = ("🛰 <b>체인지레이더 KR</b> · 2026-12-30 (수) 07:30\n\n"
                    "오늘은 기준을 넘는 변경이 없습니다. 후보를 확인했지만 P1~P3 조건에 맞는 항목이 없었습니다.\n\n"
                    "<i>📊 후보 20건 중 0건 선별 · 규칙 필터 프리뷰(LLM 키 없음) · "
                    "아카이브 &lt;a href=\"https://example.pages.dev\"&gt;example.pages.dev&lt;/a&gt;</i>")
    check("no reminders: empty digest message byte-identical to before",
          d_empty == [expect_empty], d_empty)
    check("no reminders: md has no reminder section",
          "리마인드" not in radar.render_digest_markdown([], meta, rules)
          and "리마인드" not in radar.render_digest_markdown(sel2, m30, rules))
    check("no reminders: html has no reminder section",
          '<section class="reminders">' not in radar.render_archive_html(sel2, m30, rules)
          and "리마인드" not in radar.render_archive_html(sel2, m30, rules))
    p_plain = ag.build_script_payload(digest_mix, "2026-12-30", "수")
    p_none = ag.build_script_payload(digest_mix, "2026-12-30", "수", reminders=None)
    p_empty_rem = ag.build_script_payload(digest_mix, "2026-12-30", "수", reminders=[])
    check("no reminders: script payload identical (no reminders key, same outline)",
          p_plain == p_none == p_empty_rem and "reminders" not in json.loads(p_plain)
          and not any("[리마인드]" in l for l in json.loads(p_plain)["outline"]),
          list(json.loads(p_plain).keys()))
    check("no reminders: outline unchanged (28 lines ending 민재)",
          len(json.loads(p_plain)["outline"]) == 28
          and json.loads(p_plain)["outline"][-1].startswith("28. 민재:"), json.loads(p_plain)["outline"][-1][:30])

    # (e) 리마인드가 있으면 대본 경로: [리마인드] 코너 2턴 · 예산 유지 · 챕터 계획
    rem_for_audio = [
        {"kind": "deadline", "id": "r1", "title": "OpenAI: 구형 음성·실시간 모델 13종, 2027-01-20 종료",
         "vendor": "OpenAI", "deadline": "2027-01-20", "days_left": 20, "url": "https://example.com/r1",
         "priority": "P1", "from_date": "2026-12-30"},
        {"kind": "updated", "id": "u1", "title": "OpenAI: 종료일 바뀐 모델", "vendor": "OpenAI",
         "deadline": "2027-01-25", "days_left": 25, "url": "https://example.com/u1", "priority": "P1",
         "from_date": "2026-12-30", "note": "마감일 2027-06-30 → 2027-01-25"},
    ]
    three_change = [{"severity": "breaking", "title_ko": f"변경{i} 종료", "summary_kr_3lines": ["s1", "s2"],
                     "impact_kr": "영향", "action_kr": "할 일", "deadline": "2027-01-14", "days_left": 14}
                    for i in range(3)]
    out_rem = ag.build_script_outline(three_change, reminders=rem_for_audio)
    out_plain3 = ag.build_script_outline(three_change)
    check("reminder outline: +2 reminder turns within 28 (3 change: 22 -> 24)",
          len(out_rem) == len(out_plain3) + 2 and len(out_rem) <= 28 and len(out_rem) % 2 == 0,
          (len(out_plain3), len(out_rem)))
    check("reminder outline: 2 [리마인드] turns after items, before 마무리, ends 민재 brand",
          sum(1 for l in out_rem if "[리마인드]" in l) == 2
          and out_rem[0].startswith("1. 수진:") and out_rem[-1].startswith(f"{len(out_rem)}. 민재:")
          and "마지막 인사" in out_rem[-1]
          and max(i for i, l in enumerate(out_rem) if "[변경·종료]" in l)
              < min(i for i, l in enumerate(out_rem) if "[리마인드]" in l)
              < [i for i, l in enumerate(out_rem) if l.split(": ", 1)[-1].startswith("마무리")][0]
          and "D-20" in out_rem[-4] and "마감일 2027-06-30 → 2027-01-25" in out_rem[-3], out_rem[-4:])
    pay_rem = json.loads(ag.build_script_payload(three_change, "2026-12-31", "목", reminders=rem_for_audio))
    check("reminder payload: reminders attached with kind/title/deadline/days_left/note",
          len(pay_rem.get("reminders") or []) == 2
          and pay_rem["reminders"][0]["days_left"] == 20 and pay_rem["reminders"][1]["kind"] == "updated"
          and pay_rem["reminders"][1]["note"] == "마감일 2027-06-30 → 2027-01-25"
          and len(pay_rem["outline"]) == len(out_rem), pay_rem.get("reminders"))
    check("reminder prompt: system prompt mentions reminders/[리마인드] corner",
          "reminders" in ag.SCRIPT_SYSTEM_PROMPT and "[리마인드]" in ag.SCRIPT_SYSTEM_PROMPT)

    # 리마인드만 있는 날(선별 0건): 6턴 outline → 인트로2 + 리마인드2 + 아웃트로2 챕터
    out_only = ag.build_script_outline([], reminders=rem_for_audio)
    check("reminder-only outline: 6 turns, 2 [리마인드], ends 민재",
          len(out_only) == 6 and sum(1 for l in out_only if "[리마인드]" in l) == 2
          and out_only[0].startswith("1. 수진:") and out_only[-1].startswith("6. 민재:")
          and "오늘 목차" not in "".join(out_only), out_only)
    only_turns = [{"speaker": "수진" if i % 2 == 0 else "민재", "text": t} for i, t in enumerate(
        ["좋은 아침이에요 12월 31일 5분 브리핑 팟캐스트 오이지입니다", "오늘은 새 소식이 적어 지난 방송을 다시 챙겨요",
         "마지막으로 지난 방송에서 챙겨 둔 마감 소식이에요 D-20", "내용이 바뀐 소식도 있어요",
         "오늘 챙길 일 정리하고 내일 또 만나요", "이상 팟캐스트 오이지였습니다"])]
    blk_only = ag.plan_chapter_blocks(only_turns, [], reminders=rem_for_audio)
    check("reminder-only chapters: intro 0-2, reminder 2-4, outro 4-6",
          blk_only is not None and [b["kind"] for b in blk_only] == ["intro", "reminder", "outro"]
          and blk_only[1]["turn_start"] == 2 and blk_only[1]["turn_end"] == 4
          and blk_only[2]["turn_start"] == 4 and blk_only[2]["turn_end"] == 6, blk_only)
    check("reminder-only chapters: none without reminders", ag.plan_chapter_blocks(only_turns, []) is None)

    # 아이템 1건 + 리마인드: pc=6 → need = 2+6+2 = 10, 12턴이면 item(2,8) reminder(8,10) outro(10,12)
    one_item = [{"severity": "breaking", "title_ko": "OpenAI: gpt-rem-1 모델 종료", "summary_kr_3lines": ["s"],
                 "impact_kr": "영향", "action_kr": "할 일", "deadline": "2027-01-14", "days_left": 14,
                 "affected": ["gpt-rem-1"]}]
    one_turns = [{"speaker": "수진" if i % 2 == 0 else "민재", "text": t} for i, t in enumerate(
        ["인사", "목차", "gpt-rem-1 소개", "gpt-rem-1 영향", "할 일", "gpt-rem-1 체크", "다시 강조", "정리",
         "리마인드 열기 D-20", "리마인드 마무리", "마무리 인사", "이상 팟캐스트 오이지였습니다"])]
    blk_one = ag.plan_chapter_blocks(one_turns, one_item, reminders=rem_for_audio)
    check("reminder chapters: item block keeps turns, reminder block before outro",
          blk_one is not None and [b["kind"] for b in blk_one] == ["intro", "item", "reminder", "outro"]
          and blk_one[1]["turn_start"] == 2 and blk_one[1]["turn_end"] == 8
          and blk_one[2]["turn_start"] == 8 and blk_one[2]["turn_end"] == 10
          and blk_one[3]["turn_start"] == 10 and blk_one[3]["turn_end"] == 12, blk_one)
    check("chapters without reminders: same 1 item, outro starts at 8 (unchanged)",
          ag.plan_chapter_blocks(one_turns, one_item) is not None
          and [b["kind"] for b in ag.plan_chapter_blocks(one_turns, one_item)] == ["intro", "item", "outro"]
          and ag.plan_chapter_blocks(one_turns, one_item)[2]["turn_start"] == 8)

    # 챕터 합성: reminder 블록 라벨은 '리마인드' (item=None 이어도 깨지지 않는다)
    rem_blocks_calls = []
    def _fake_synth_r(seg, api_key, models=None, timeout=300, log=print):
        rem_blocks_calls.append(len(seg))
        return {"audio": b"WAV", "mime": "audio/wav", "model": (models or ag.DEFAULT_TTS_MODELS)[0],
                "mp3_direct": False, "requested_model": (models or ag.DEFAULT_TTS_MODELS)[0],
                "attempts": 1, "ms": 500}
    with mock.patch.object(ag, "synthesize_turns", side_effect=_fake_synth_r), \
         mock.patch.object(ag, "_decode_to_pcm", side_effect=lambda *a: _pcm(1.0)), \
         mock.patch.object(ag.shutil, "which", return_value="/usr/bin/ffmpeg"):
        ch_rem = ag.synthesize_chaptered_audio(only_turns, blk_only, "k", log=lambda *a: None)
    check("reminder chapters: synth labels reminder block '리마인드' with no item_id",
          [c["kind"] for c in ch_rem["chapters"]] == ["intro", "reminder", "outro"]
          and ch_rem["chapters"][1]["label"] == "리마인드" and ch_rem["chapters"][1]["item_id"] is None
          and rem_blocks_calls == [2, 2, 2], (ch_rem["chapters"], rem_blocks_calls))

    # request_script_with_length: 리마인드만 있는 payload 는 길이 재요청 없이 한 번에
    rs_calls = []
    def _fake_req_script(payload, api_key, models, timeout=60):
        rs_calls.append(payload)
        return [{"speaker": t["speaker"], "text": t["text"]} for t in only_turns], "gemini-3.5-flash-lite"
    with mock.patch.object(ag, "request_script", side_effect=_fake_req_script):
        got_turns, got_model = ag.request_script_with_length(
            ag.build_script_payload([], "2026-12-31", "목", reminders=rem_for_audio), "k", ["m"], log=lambda *a: None)
    check("reminder-only request: single call, no length retries",
          len(rs_calls) == 1 and len(got_turns) == 6 and got_model == "gemini-3.5-flash-lite",
          (len(rs_calls), len(got_turns)))

    # generate_daily_audio: 선별 0건 + 리마인드면 오디오를 만든다(리마인드 없으면 기존처럼 건너뜀)
    docs_a = Path(td) / "docs_a"
    (docs_a / "data").mkdir(parents=True)
    meta_a = {"now": radar.datetime(2026, 12, 31, 9, 47, tzinfo=radar.KST), "mode": "digest",
              "candidates_total": 0, "llm_used": "none", "engine_note": "x", "reminders": rem_for_audio}
    check("audio: 0 selected + no reminders => skip (unchanged)",
          ag.generate_daily_audio(docs_a, [], {**meta_a, "reminders": []}, api_key="k", log=lambda *a: None) is None)
    seen_payloads = []
    def _fake_req_len(payload, api_key, models, log=print):
        seen_payloads.append(payload)
        return [dict(t) for t in only_turns], "gemini-3.5-flash-lite"
    def _fake_chaptered(turns, blocks, api_key, models=None, timeout=300, log=print):
        return {"audio": ag._wav_bytes_from_raw(_pcm(1.0)), "mime": "audio/wav", "model": "gemini-3.8-flash-tts",
                "mp3_direct": False, "chunks": len(blocks), "models": ["gemini-3.8-flash-tts"],
                "chapters": [{"kind": b["kind"], "item_id": None, "item_index": None,
                              "label": ag._block_label(b["kind"]), "start_sec": 0.0,
                              "turn_start": b["turn_start"], "turn_end": b["turn_end"]} for b in blocks],
                "chunk_logs": [], "diagnostics": {"chapter_mode": "per-block", "chapter_fallback": False}}
    with mock.patch.object(ag, "request_script_with_length", side_effect=_fake_req_len), \
         mock.patch.object(ag, "normalize_script_ending", side_effect=lambda turns, log=print: turns), \
         mock.patch.object(ag, "synthesize_chaptered_audio", side_effect=_fake_chaptered), \
         mock.patch.object(ag, "encode_to_mp3",
                           side_effect=lambda audio, mime, out, **kw: (Path(out).write_bytes(b"ID3" + b"\x00" * 600), Path(out))[1]), \
         mock.patch.object(ag, "probe_duration", return_value=5.0):
        am_rem = ag.generate_daily_audio(docs_a, [], meta_a, api_key="k", log=lambda *a: None)
    check("audio: 0 selected + reminders => generated with reminder chapters",
          isinstance(am_rem, dict) and am_rem["items_count"] == 0 and am_rem.get("reminders_count") == 2
          and [c["kind"] for c in am_rem.get("chapters", [])] == ["intro", "reminder", "outro"], am_rem)
    check("audio: payload sent to script model carried reminders",
          len(seen_payloads) == 1 and len(json.loads(seen_payloads[0]).get("reminders") or []) == 2,
          seen_payloads and list(json.loads(seen_payloads[0]).keys()))
    check("audio: transcript saved", (docs_a / "audio" / "2026-12-31.txt").exists()
          and "D-20" in (docs_a / "audio" / "2026-12-31.txt").read_text(encoding="utf-8"))

# (f) 라이브 데이터 사본 검증: 2026-12-30.json + 2026-12-31.json, today=2026-12-31, selected=[]
_live30 = ROOT / "docs" / "data" / "2026-12-30.json"
_live31 = ROOT / "docs" / "data" / "2026-12-31.json"
if _live30.exists() and _live31.exists():
    with tempfile.TemporaryDirectory() as td:
        docs_l = Path(td) / "docs"
        (docs_l / "data").mkdir(parents=True)
        for src in (_live30, _live31):
            shutil.copy(src, docs_l / "data" / src.name)
        rem_l = radar.compute_reminders(date(2026, 12, 31), [], {}, docs_l, rules)
        check("live copy 2026-12-30/31: 3 reminders D-20/D-22/D-32",
              [r["days_left"] for r in rem_l] == [20, 22, 32]
              and [r["deadline"] for r in rem_l] == ["2027-01-20", "2027-01-22", "2027-02-01"]
              and all(r["kind"] == "deadline" and r["from_date"] == "2026-12-30" for r in rem_l),
              [(r["days_left"], r["deadline"]) for r in rem_l])
        check("live copy: titles include OpenAI/Anthropic/OpenAI",
              [r["vendor"] for r in rem_l] == ["OpenAI", "Anthropic", "OpenAI"],
              [r["vendor"] for r in rem_l])

print("\nALL TESTS PASSED")
