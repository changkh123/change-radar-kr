#!/usr/bin/env python3
"""실발송 경로(Telegram POST 만 목으로 대체) — state 갱신·아카이브·중복 제거·긴급 모드 확인."""
import importlib.util, json, os, shutil, sys, tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("radar", ROOT / "run.py")
radar = importlib.util.module_from_spec(spec); sys.modules["radar"] = radar; spec.loader.exec_module(radar)

sent = []
class FakeResp:
    status_code = 200; ok = True; text = '{"ok": true}'
    def __init__(self, payload): self._p = payload
    def json(self): return {"ok": True, "result": {"message_id": len(sent)}}

def fake_post(url, **kw):
    assert "api.telegram.org" in url, url
    sent.append({"url": url, "json": kw.get("json")})
    return FakeResp(kw.get("json"))

tmp = Path(tempfile.mkdtemp(prefix="radar-live-"))
cfg = tmp / "cfg"; cfg.mkdir()
for f in ["sources.yaml", "rules.yaml", "prompt.md"]:
    shutil.copy(ROOT / f, cfg / f)
(cfg / "state").mkdir(); (cfg / "docs").mkdir()
shutil.copy(ROOT / "state/seen.json", cfg / "state/seen.json")

env = {"TELEGRAM_BOT_TOKEN": "123:TEST", "TELEGRAM_CHAT_ID": "-100123", "SITE_URL": "https://radar.example.pages.dev",
       "GEMINI_API_KEY": "", "GROQ_API_KEY": ""}
with mock.patch.dict(os.environ, env, clear=False), mock.patch("radar.requests.post", side_effect=fake_post):
    rc1 = radar.main(["--config-dir", str(cfg), "--now", "2026-12-30T07:30:00+09:00"])
print("run1 rc =", rc1, "sent =", len(sent))
print("tg payload keys:", sorted(sent[0]["json"].keys()), "parse_mode:", sent[0]["json"]["parse_mode"], "chat:", sent[0]["json"]["chat_id"])
seen = json.loads((cfg / "state/seen.json").read_text())
print("seen items after run1:", len(seen["items"]), "updated_at:", seen["updated_at"])
print("docs after run1:", sorted(p.name for p in (cfg / "docs").iterdir()))
msg1 = sent[0]["json"]["text"]
assert rc1 == 0 and len(sent) == 1
assert len(seen["items"]) > 0 and seen["updated_at"].startswith("2026-12-30T07:30")
assert (cfg / "docs/2026-12-30.md").exists() and (cfg / "docs/feed.xml").exists()

# run2 같은 날 같은 시각 — seen 중복 제거로 새 후보가 줄어야 한다
sent.clear()
with mock.patch.dict(os.environ, env, clear=False), mock.patch("radar.requests.post", side_effect=fake_post):
    rc2 = radar.main(["--config-dir", str(cfg), "--now", "2026-12-30T07:30:00+09:00"])
print("run2 rc =", rc2, "sent =", len(sent))
msg2 = sent[0]["json"]["text"] if sent else ""
print("run2 text head:", msg2.replace("\n", " | ")[:260])
assert "Fine-tuning files are deleted" not in msg2, "run2 에서 이미 본 항목이 다시 나오면 안 됨"
assert "2027-01-20" in msg2 or "2027-01-22" in msg2, "다음 디데이 임박 항목이 이어서 나와야 함"

# 긴급 모드: P0 없음 → 무발송, state 변경 없음
before = (cfg / "state/seen.json").read_text()
sent.clear()
with mock.patch.dict(os.environ, env, clear=False), mock.patch("radar.requests.post", side_effect=fake_post):
    rc3 = radar.main(["--config-dir", str(cfg), "--mode", "urgent", "--now", "2026-12-30T12:30:00+09:00"])
print("run3(urgent) rc =", rc3, "sent =", len(sent))
assert rc3 == 0 and len(sent) == 0 and (cfg / "state/seen.json").read_text() == before

# dry-run: 발송·state 변경 없음
sent.clear()
with mock.patch.dict(os.environ, env, clear=False), mock.patch("radar.requests.post", side_effect=fake_post):
    rc4 = radar.main(["--config-dir", str(cfg), "--dry-run", "--now", "2026-12-31T07:30:00+09:00"])
print("run4(dry) rc =", rc4, "sent =", len(sent))
assert rc4 == 0 and len(sent) == 0 and (cfg / "state/seen.json").read_text() == before
assert not (cfg / "docs/2026-12-31.md").exists()

# 발송 실패 → rc=1, state 변경 없음(성공 시에만 갱신)
sent.clear()
def fail_post(url, **kw):
    sent.append(kw.get("json"))
    class R: status_code = 400; text = '{"ok": false, "description": "Bad Request: chat not found"}'
    R.ok = False
    return R()
with mock.patch.dict(os.environ, {**env, "TELEGRAM_ADMIN_CHAT_ID": "999"}, clear=False), mock.patch("radar.requests.post", side_effect=fail_post):
    rc5 = radar.main(["--config-dir", str(cfg), "--now", "2027-01-01T07:30:00+09:00"])
print("run5(fail) rc =", rc5, "posts =", len(sent), "(메시지 + 관리자 경보)")
assert rc5 == 1 and len(sent) == 2 and sent[1]["chat_id"] == "999"
assert (cfg / "state/seen.json").read_text() == before
assert not (cfg / "docs/2027-01-01.md").exists()
print("\nLIVE FLOW TESTS PASSED")
shutil.rmtree(tmp, ignore_errors=True)
