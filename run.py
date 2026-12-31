#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
체인지레이더 KR — 「LLM·에이전트 스택 체인지 레이더 (한국어판)」 0원 MVP 파이프라인

  수집(공개 GET) → 정규화 → seen 중복 제거 → 규칙 필터 → LLM 분류·요약(선택)
  → P0~P3 선별(최대 5건) → 발송(ntfy 푸시 기본 · Telegram 선택, 성공 시에만 state 갱신) → docs/ 아카이브

사용 예:
  python3 run.py --dry-run                          # 실시간 1회 건조 실행(발송·state 갱신 없음)
  python3 run.py --backtest-days 3 --dry-run --out-preview preview_3d
  python3 run.py --backtest-days 14 --dry-run --out-preview preview_14d
  python3 run.py --mode urgent --dry-run            # P0만(없으면 무발송) 경로 확인
  python3 run.py --mode digest                      # 실발송(환경변수 설정 시) + docs/ 아카이브

환경변수:
  GEMINI_API_KEY, GEMINI_MODEL(선택)  — Gemini Flash-Lite 무료 티어 REST
  GROQ_API_KEY, GROQ_MODEL(선택)      — Gemini 실패/미설정 시 Groq 폴백
  (둘 다 없으면 규칙 필터 기반 구조화 프리뷰로 동작 — 죽지 않는다)
  NTFY_TOPIC(권장)                     — ntfy.sh 주제 이름(폰 ntfy 앱에서 구독). 있으면 ntfy로 발송
  NTFY_SERVER(선택)                    — 기본 https://ntfy.sh
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID — Telegram 발송(ntfy 없이 이 값만 있을 때). 실발송은 dry-run 아니고 backtest-days=0 일 때만
  TELEGRAM_ADMIN_CHAT_ID(선택)         — 발송 실패 시 관리자 알림(Telegram)
  SITE_URL(선택)                       — docs/ 아카이브 공개 URL(푸터·RSS 링크)
"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import html as html_lib
import json
import os
import re
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

import requests
import yaml

# 같은 폴더의 모듈(구조화 아카이브 JSON · 2인 팟캐스트 오디오 생성)
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
try:
    import archive_data
    import audio_gen
except Exception as _mod_err:  # pragma: no cover - 모듈 파일이 없어도 기존 기능은 동작
    archive_data = None  # type: ignore
    audio_gen = None  # type: ignore
    print(f"[warn] archive_data/audio_gen import 실패: {_mod_err}", file=sys.stderr)

try:  # HTML 파싱은 lxml 사용(requirements.txt에 포함)
    from lxml import html as lxml_html
except Exception:  # pragma: no cover
    lxml_html = None

KST = timezone(timedelta(hours=9))
UTC = timezone.utc

WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})

SEVERITIES = ("breaking", "cost", "security", "feature", "launch", "noise")

NS_ATOM = "{http://www.w3.org/2005/Atom}"
NS_CONTENT = "{http://purl.org/rss/1.0/modules/content/}"
NS_DC = "{http://purl.org/dc/elements/1.1/}"

WS_RE = re.compile(r"\s+")
DATE_TITLE_RE = re.compile(r"^[A-Z][a-z]+ \d{1,2}, \d{4}$")


# ═══════════════════════════════════════════════════════════════════════════
# 공통 유틸
# ═══════════════════════════════════════════════════════════════════════════

def now_kst() -> datetime:
    return datetime.now(KST)


def log(msg: str) -> None:
    print(f"[{datetime.now(KST).strftime('%H:%M:%S')}] {msg}", flush=True)


def clean(s: Any) -> str:
    return WS_RE.sub(" ", str(s or "")).strip()


def make_id(source_id: str, key: str) -> str:
    return hashlib.sha1(f"{source_id}:{key}".encode("utf-8", errors="ignore")).hexdigest()[:16]


def date_to_dt(d: date) -> datetime:
    """날짜만 있는 항목은 UTC 자정으로 둔다(KST로는 같은 날 09:00)."""
    return datetime(d.year, d.month, d.day, tzinfo=UTC)


def parse_date_loose(text: str | None) -> date | None:
    """'Jan 14, 2027' / 'January 22, 2027' / '2027-01-14' 등을 날짜로."""
    if not text:
        return None
    t = clean(str(text).replace("\u00a0", " "))
    m = re.search(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})", t)
    if m:
        mon = MONTHS.get(m.group(1).lower())
        if mon:
            try:
                return date(int(m.group(3)), mon, int(m.group(2)))
            except ValueError:
                pass
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})", t)
    if m:
        mon = MONTHS.get(m.group(2).lower())
        if mon:
            try:
                return date(int(m.group(3)), mon, int(m.group(1)))
            except ValueError:
                pass
    return None


def parse_rss_date(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=UTC)
        return d.astimezone(UTC)
    except Exception:
        pass
    d = parse_date_loose(s)
    return date_to_dt(d) if d else None


def parse_iso_date(s: str | None) -> datetime | None:
    if not s:
        return None
    t = clean(s)
    try:
        if t.endswith("Z"):
            t = t[:-1] + "+00:00"
        d = datetime.fromisoformat(t)
        if d.tzinfo is None:
            d = d.replace(tzinfo=UTC)
        return d.astimezone(UTC)
    except Exception:
        d = parse_date_loose(t)
        return date_to_dt(d) if d else None


def strip_html(fragment: str | None) -> str:
    """HTML 조각 → 줄바꿈을 보존한 평문."""
    if not fragment:
        return ""
    text = ""
    if lxml_html is not None:
        try:
            frag = lxml_html.fragment_fromstring(fragment, create_parent="div")
            for br in frag.xpath(".//br"):
                br.tail = "\n" + (br.tail or "")
            for el in frag.xpath(".//li|.//p|.//h1|.//h2|.//h3|.//h4|.//h5|.//tr|.//pre"):
                el.tail = "\n" + (el.tail or "")
            text = frag.text_content()
        except Exception:
            text = re.sub(r"<[^>]+>", " ", fragment)
    else:
        text = re.sub(r"<[^>]+>", " ", fragment)
    text = html_lib.unescape(text).replace("\u00a0", " ")
    lines = [clean(l) for l in text.splitlines()]
    return "\n".join(l for l in lines if l).strip()


def collapse(s: str) -> str:
    return WS_RE.sub(" ", s or "").strip()


def esc(s: Any) -> str:
    return html_lib.escape(str(s or ""), quote=False)


def esc_attr(s: Any) -> str:
    return html_lib.escape(str(s or ""), quote=True)


def html_to_plain(s: str) -> str:
    return collapse(html_lib.unescape(re.sub(r"<[^>]+>", " ", s or "")))


def telegram_plain(msg: str) -> str:
    """Telegram HTML 메시지를 줄바꿈·링크를 살린 평문 미리보기로."""
    t = re.sub(r'<a href="([^"]+)">(.*?)</a>', lambda m: f"{m.group(2)} ({m.group(1)})", msg or "")
    t = re.sub(r"<[^>]+>", "", t)
    t = html_lib.unescape(t)
    return "\n".join(clean(l) for l in t.splitlines() if clean(l))


# ═══════════════════════════════════════════════════════════════════════════
# 데이터 모델
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class Source:
    id: str
    name: str
    vendor: str
    url: str
    parser: str
    handler: str | None = None
    enabled: bool = True
    release_feed: bool = False
    note: str = ""


@dataclass
class Item:
    id: str
    source_id: str
    source_name: str
    vendor: str
    title: str
    url: str
    published: datetime | None
    body: str
    tags: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)
    release_feed: bool = False

    def pub_kst_date(self) -> date | None:
        return self.published.astimezone(KST).date() if self.published else None


@dataclass
class FetchResult:
    status_code: int | None
    content: bytes
    content_type: str
    nbytes: int
    error: str | None
    elapsed_ms: int


# ═══════════════════════════════════════════════════════════════════════════
# 설정 로드
# ═══════════════════════════════════════════════════════════════════════════

def load_config(config_dir: Path) -> tuple[dict, dict, list[Source], str]:
    sources_doc = yaml.safe_load((config_dir / "sources.yaml").read_text(encoding="utf-8"))
    rules = yaml.safe_load((config_dir / "rules.yaml").read_text(encoding="utf-8"))
    prompt_path = config_dir / "prompt.md"
    prompt_text = prompt_path.read_text(encoding="utf-8") if prompt_path.exists() else ""
    sources: list[Source] = []
    for raw in sources_doc.get("sources", []):
        sources.append(Source(
            id=str(raw["id"]), name=str(raw.get("name", raw["id"])), vendor=str(raw.get("vendor", "")),
            url=str(raw["url"]), parser=str(raw.get("parser", "rss")), handler=raw.get("handler"),
            enabled=bool(raw.get("enabled", True)), release_feed=bool(raw.get("release_feed", False)),
            note=str(raw.get("note", "")),
        ))
    return sources_doc, rules, sources, prompt_text


# ═══════════════════════════════════════════════════════════════════════════
# 리마인드 설정 (rules.yaml `reminder:` 블록 — 없으면 이 기본값으로 동작)
# ═══════════════════════════════════════════════════════════════════════════

REMINDER_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "max_selected": 3,      # 오늘 선별(selected)이 이 수 이하일 때만 작동
    "lookback_days": 30,    # 지난 아카이브(docs/data/YYYY-MM-DD.json)를 훑는 범위
    "deadline_days": 45,    # 마감일이 오늘부터 이 일수 이내로 남은 것만
    "updated_days": 14,     # '바뀐 내용' 감지는 지난 방송에 실린 지 이 일수 이내인 항목만
    "max_items": 4,         # 리마인드 최대 건수
}


def reminder_config(rules: dict) -> dict:
    """rules.yaml 의 reminder 블록을 기본값과 합쳐 돌려준다."""
    cfg = dict(REMINDER_DEFAULTS)
    block = rules.get("reminder") if isinstance(rules, dict) else None
    if isinstance(block, dict):
        cfg.update(block)
    return cfg


# ═══════════════════════════════════════════════════════════════════════════
# HTTP
# ═══════════════════════════════════════════════════════════════════════════

ACCEPT_HEADER = ("application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, "
                 "text/html;q=0.8, application/json;q=0.7, */*;q=0.5")


def fetch_url(url: str, user_agent: str, timeout: int = 20, retries: int = 1) -> FetchResult:
    t0 = time.time()
    headers = {
        "User-Agent": user_agent,
        "Accept": ACCEPT_HEADER,
        "Accept-Language": "en-US,en;q=0.9",
    }
    last_err = None
    tried = 0
    while tried <= retries:
        tried += 1
        try:
            r = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
            if r.status_code >= 500 and tried <= retries:
                time.sleep(1.0)
                continue
            return FetchResult(r.status_code, r.content or b"", r.headers.get("content-type", ""),
                               len(r.content or b""), None, int((time.time() - t0) * 1000))
        except requests.RequestException as e:
            last_err = f"{type(e).__name__}: {e}"
            if tried <= retries:
                time.sleep(1.0)
    return FetchResult(None, b"", "", 0, last_err or "fetch failed", int((time.time() - t0) * 1000))


# ═══════════════════════════════════════════════════════════════════════════
# XML 피드 파서 (RSS 2.0 / Atom)
# ═══════════════════════════════════════════════════════════════════════════

def _xml_root(content: bytes):
    data = content.lstrip(b"\xef\xbb\xbf").strip()
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        cleaned = re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"", data)
        try:
            return ET.fromstring(cleaned)
        except ET.ParseError:
            # lxml 복구 파서(잘못된 엔티티·태그 허용)
            try:
                from lxml import etree
                parser = etree.XMLParser(recover=True, huge_tree=True)
                root = etree.fromstring(cleaned, parser=parser)
                if root is None:
                    raise ValueError("XML 복구 실패")
                return root
            except Exception as e:
                raise ValueError(f"XML 파싱 실패: {e}")


def _derive_title(title: str, body: str) -> str:
    """제목이 날짜뿐이거나(OpenRouter/Together) 문서 전체 제목(Anthropic RN)이면 본문에서 제목을 만든다."""
    if DATE_TITLE_RE.match(title or "") and body:
        first = body.splitlines()[0].strip()
        if first:
            return first[:160]
    if re.search(r"release notes\s+[—–-]\s+[A-Z]", title or "") and body:
        first = re.split(r"(?<=[.!?])\s", collapse(body), maxsplit=1)[0]
        if first:
            return clean(first)[:140]
    return title


def _parse_feed(content: bytes, src: Source) -> list[Item]:
    root = _xml_root(content)
    items: list[Item] = []
    tag = root.tag.split("}")[-1] if isinstance(root.tag, str) else ""
    is_rss = tag.lower() == "rss" or (root.find("channel") is not None)

    if is_rss:
        for it in root.iter("item"):
            title = clean(it.findtext("title") or "")
            link = clean(it.findtext("link") or "")
            guid = clean(it.findtext("guid") or "")
            pub_raw = it.findtext("pubDate") or it.findtext(NS_DC + "date") or ""
            published = parse_rss_date(pub_raw)
            desc = it.findtext("description") or ""
            body_html = it.findtext(NS_CONTENT + "encoded") or desc
            body = strip_html(body_html)
            cats = [clean(c.text) for c in it.findall("category") if c.text]
            title = _derive_title(title, body)
            key = guid or link or f"{title}|{pub_raw}"
            items.append(Item(
                id=make_id(src.id, key), source_id=src.id, source_name=src.name, vendor=src.vendor,
                title=title, url=link or src.url, published=published, body=body, tags=cats,
                extra={"kind": "feed"}, release_feed=src.release_feed,
            ))
    elif tag.lower() == "feed":
        for e in root.findall(NS_ATOM + "entry"):
            title = clean(e.findtext(NS_ATOM + "title") or "")
            link = ""
            for l in e.findall(NS_ATOM + "link"):
                if l.get("rel") in (None, "alternate") and l.get("href"):
                    link = l.get("href")
                    break
            if not link:
                l = e.find(NS_ATOM + "link")
                link = (l.get("href") if l is not None else "") or ""
            eid = clean(e.findtext(NS_ATOM + "id") or "")
            upd = e.findtext(NS_ATOM + "updated") or e.findtext(NS_ATOM + "published") or ""
            published = parse_iso_date(upd)
            content_raw = e.findtext(NS_ATOM + "content") or e.findtext(NS_ATOM + "summary") or ""
            body = strip_html(content_raw)
            cats = [c.get("term") for c in e.findall(NS_ATOM + "category") if c.get("term")]
            title = _derive_title(title, body)
            key = eid or link or title
            items.append(Item(
                id=make_id(src.id, key), source_id=src.id, source_name=src.name, vendor=src.vendor,
                title=title, url=link or src.url, published=published, body=body, tags=cats,
                extra={"kind": "release" if "releases" in (link or "") or src.release_feed else "feed"},
                release_feed=src.release_feed,
            ))
    return items


# ═══════════════════════════════════════════════════════════════════════════
# HTML 파서 — OpenAI API Deprecations
# ═══════════════════════════════════════════════════════════════════════════

def _parse_openai_deprecations(doc, src: Source) -> list[Item]:
    items: list[Item] = []
    base = src.url
    for tbl in doc.xpath("//table"):
        trs = tbl.xpath(".//tr")
        if len(trs) < 2:
            continue
        headers = [clean(c.text_content()).lower() for c in trs[0].xpath("./th|./td")]
        head = " | ".join(headers)
        if "shutdown date" not in head:
            continue
        if "affected feature or endpoint" in head:
            kind = "feature_deprecation"
        elif "affected model or feature" in head and "status" not in head:
            kind = "past_deprecation"
        elif "affected model" in head:
            kind = "model_deprecation"
        else:
            continue

        groups: list[dict] = []
        cur: dict | None = None
        for tr in trs[1:]:
            tds = tr.xpath("./td")
            if len(tds) < 4:
                continue
            shutdown_raw = clean(tds[0].text_content())
            aff_td = tds[1]
            anchor_el = aff_td.xpath(".//span[@id]")
            anchor = anchor_el[0].get("id") if anchor_el else None
            if kind == "feature_deprecation":
                # 기능·엔드포인트 표는 <code> 조각이 아니라 셀 전체가 설명 문장이다
                ids = [clean(aff_td.text_content())]
            else:
                ids = [clean(c.text_content()) for c in aff_td.xpath(".//code")]
                if not ids:
                    ids = [clean(aff_td.text_content())]
            if kind == "past_deprecation" or len(tds) == 4:
                status = "Retired"
                replacement = clean(tds[2].text_content())
                notice_raw = clean(tds[3].text_content()) if len(tds) > 3 else ""
            else:
                status = clean(tds[2].text_content())
                replacement = clean(tds[3].text_content())
                notice_raw = clean(tds[4].text_content()) if len(tds) > 4 else ""
            sd = parse_date_loose(shutdown_raw)
            nd = parse_date_loose(notice_raw)
            gkey = (sd.isoformat() if sd else shutdown_raw, nd.isoformat() if nd else notice_raw)
            if cur is None or cur["gkey"] != gkey:
                cur = {"gkey": gkey, "kind": kind, "shutdown_raw": shutdown_raw, "shutdown": sd,
                       "notice": nd, "notice_raw": notice_raw, "statuses": [], "affected": [],
                       "replacements": [], "anchors": [], "rows": []}
                groups.append(cur)
            cur["rows"].append({"affected": ids, "replacement": replacement, "status": status, "anchor": anchor})
            for a in ids:
                if a and a not in cur["affected"]:
                    cur["affected"].append(a)
            if replacement and replacement not in cur["replacements"]:
                cur["replacements"].append(replacement)
            if status and status not in cur["statuses"]:
                cur["statuses"].append(status)
            if anchor:
                cur["anchors"].append(anchor)

        for g in groups:
            anchor = g["anchors"][0] if g["anchors"] else None
            url = f"{base}#{anchor}" if anchor else base
            affected = g["affected"]
            repl = " / ".join(r for r in g["replacements"] if r)
            state = g["statuses"][0] if g["statuses"] else ""
            aff_short = ", ".join(affected[:4]) + (" …" if len(affected) > 4 else "")
            title = f"OpenAI {('feature/endpoint' if kind == 'feature_deprecation' else 'model')} deprecation: {aff_short} — shutdown {g['shutdown_raw']}"
            if kind == "past_deprecation":
                title = f"OpenAI past deprecation: {aff_short} — shutdown {g['shutdown_raw']}"
            body_lines = [
                f"Shutdown date: {g['shutdown_raw']}",
                f"Affected: {'; '.join(affected)}",
                f"Status: {state}",
                f"Recommended replacement: {repl}",
                f"Notice date: {g['notice_raw']}",
            ]
            key = f"{kind}:{g['gkey'][0]}:{g['gkey'][1]}:{','.join(affected)[:160]}"
            items.append(Item(
                id=make_id(src.id, key), source_id=src.id, source_name=src.name, vendor=src.vendor,
                title=title, url=url, published=date_to_dt(g["notice"]) if g["notice"] else None,
                body="\n".join(body_lines), tags=[state] if state else [],
                extra={
                    "kind": kind, "page": "OpenAI API Deprecations",
                    "shutdown_date": g["shutdown"].isoformat() if g["shutdown"] else None,
                    "notice_date": g["notice"].isoformat() if g["notice"] else None,
                    "affected": affected, "replacement": repl, "status": state, "anchor": anchor,
                },
            ))
    return items


# ═══════════════════════════════════════════════════════════════════════════
# HTML 파서 — Anthropic Model Deprecations
# ═══════════════════════════════════════════════════════════════════════════

def _parse_anthropic_deprecations(doc, src: Source) -> list[Item]:
    items: list[Item] = []
    base = src.url
    history_models: set[str] = set()

    # 1) 'Deprecation history' 아래 h3#YYYY-MM-DD 절 + 표
    for h3 in doc.xpath("//h3[@id]"):
        hid = h3.get("id") or ""
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", hid)
        if not m:
            continue
        d = date.fromisoformat(m.group(1))
        heading = clean(h3.text_content())
        title_part = heading.split(":", 1)[1].strip() if ":" in heading else heading
        tbl = None
        node = h3
        for _ in range(8):
            node = node.getnext()
            if node is None or node.tag in ("h2", "h3"):
                break
            if node.tag == "table":
                tbl = node
                break
            if isinstance(node.tag, str) and node.xpath(".//table"):
                tbl = node.xpath(".//table")[0]
                break
        affected: list[str] = []
        replacement = ""
        shutdown: date | None = None
        shutdown_raw = ""
        if tbl is not None:
            for tr in tbl.xpath(".//tr")[1:]:
                tds = [clean(td.text_content()) for td in tr.xpath("./td")]
                if len(tds) >= 3:
                    rd = parse_date_loose(tds[0])
                    if rd and shutdown is None:
                        shutdown, shutdown_raw = rd, tds[0]
                    for a in re.split(r",\s*", tds[1]):
                        a = a.strip()
                        if a and a not in affected:
                            affected.append(a)
                    replacement = tds[2]
        # 절 본문 설명(첫 문단)
        desc = ""
        node = h3.getnext()
        steps = 0
        while node is not None and node.tag != "h3" and node.tag != "h2" and steps < 6:
            if node.tag == "p":
                desc = clean(node.text_content())
                break
            node = node.getnext()
            steps += 1
        history_models.update(affected)
        body_lines = [desc] if desc else []
        if affected:
            body_lines.append(f"Deprecated model(s): {', '.join(affected)}")
        if shutdown_raw:
            body_lines.append(f"Retirement date: {shutdown_raw}")
        if replacement:
            body_lines.append(f"Recommended replacement: {replacement}")
        items.append(Item(
            id=make_id(src.id, f"history:{hid}"), source_id=src.id, source_name=src.name, vendor=src.vendor,
            title=f"Anthropic deprecation: {title_part} — retirement {shutdown_raw or 'TBA'}",
            url=f"{base}#{hid}", published=date_to_dt(d), body="\n".join(body_lines),
            tags=["Deprecation history"],
            extra={"kind": "model_deprecation", "page": "Anthropic Model Deprecations",
                   "shutdown_date": shutdown.isoformat() if shutdown else None,
                   "notice_date": d.isoformat(), "affected": affected,
                   "replacement": replacement, "status": "Deprecated", "anchor": hid, "heading": title_part},
        ))

    # 2) 'Model status' 표 + 'API parameter deprecations' 표
    for tbl in doc.xpath("//table"):
        trs = tbl.xpath(".//tr")
        if not trs:
            continue
        hdr = [clean(c.text_content()).lower() for c in trs[0].xpath("./th|./td")]
        if "api model name" in hdr and "current state" in hdr:
            for tr in trs[1:]:
                tds = [clean(td.text_content()) for td in tr.xpath("./td")]
                if len(tds) < 4:
                    continue
                model, state, dep_raw, ret_raw = tds[0], tds[1], tds[2], tds[3]
                if state.lower() != "deprecated" or model in history_models:
                    continue
                dd = parse_date_loose(dep_raw)
                rd = parse_date_loose(ret_raw)
                body = f"Model: {model}\nCurrent state: {state}\nDeprecated: {dep_raw}\nTentative retirement date: {ret_raw}"
                items.append(Item(
                    id=make_id(src.id, f"status:{model}"), source_id=src.id, source_name=src.name, vendor=src.vendor,
                    title=f"Anthropic deprecation: {model} — tentative retirement {ret_raw}",
                    url=f"{base}#model-status", published=date_to_dt(dd) if dd else None, body=body,
                    tags=["Model status"],
                    extra={"kind": "model_deprecation", "page": "Anthropic Model Deprecations",
                           "shutdown_date": rd.isoformat() if rd else None,
                           "notice_date": dd.isoformat() if dd else None, "affected": [model],
                           "replacement": "", "status": state, "anchor": "model-status"},
                ))
        elif hdr[:1] == ["parameter"] and "status" in hdr and "recommended replacement" in hdr:
            for tr in trs[1:]:
                tds = [clean(td.text_content()) for td in tr.xpath("./td")]
                if len(tds) < 4:
                    continue
                param, status, behavior, repl = tds[0], tds[1], tds[2], tds[3]
                dm = re.search(r"(\d{4}-\d{2}-\d{2})", status)
                rd = date.fromisoformat(dm.group(1)) if dm else None
                body = f"Parameter: {param}\nStatus: {status}\nBehavior: {behavior}\nRecommended replacement: {repl}"
                items.append(Item(
                    id=make_id(src.id, f"param:{param}"), source_id=src.id, source_name=src.name, vendor=src.vendor,
                    title=f"Anthropic parameter deprecation: {param} — {status}",
                    url=f"{base}#api-parameter-deprecations", published=date_to_dt(rd) if rd else None,
                    body=body, tags=["API parameter deprecations"],
                    extra={"kind": "parameter_deprecation", "page": "Anthropic Model Deprecations",
                           "shutdown_date": rd.isoformat() if rd else None,
                           "notice_date": rd.isoformat() if rd else None,
                           "affected": [p.strip() for p in param.split(",") if p.strip()],
                           "replacement": repl, "status": status, "anchor": "api-parameter-deprecations"},
                ))
    return items


# ═══════════════════════════════════════════════════════════════════════════
# HTML 파서 — OpenAI API Changelog (astro-island SSR)
# ═══════════════════════════════════════════════════════════════════════════

def _parse_openai_changelog(doc, src: Source) -> list[Item]:
    items: list[Item] = []
    base = src.url
    islands = doc.xpath("//astro-island[.//h3[contains(@class,'ChangelogSectionTitle')]]")
    for island in islands:
        for block in island.xpath(".//div[contains(@class,'mb-12')]"):
            h3s = block.xpath("./h3[contains(@class,'ChangelogSectionTitle')]")
            if not h3s:
                continue
            title_txt = clean(h3s[0].text_content())
            mm = re.match(r"([A-Za-z]+),?\s+(\d{4})", title_txt)
            if not mm:
                continue
            year = int(mm.group(2))
            sec_month = MONTHS.get(mm.group(1).lower())
            if not sec_month:
                continue
            for grp in block.xpath(".//div[contains(@class,'grid-cols-[3rem_1fr]')]"):
                cols = grp.xpath("./div")
                if len(cols) < 2:
                    continue
                d_txt = clean(cols[0].text_content())
                dm = re.match(r"([A-Za-z]{3,9})\.?\s+(\d{1,2})", d_txt)
                if not dm:
                    continue
                mon = MONTHS.get(dm.group(1).lower(), sec_month)
                try:
                    d = date(year, mon, int(dm.group(2)))
                except ValueError:
                    continue
                body_col = cols[1]
                badges = [clean(b.text_content()) for b in body_col.xpath("./div[1]/div")]
                mdc = body_col.xpath("./div[contains(@class,'MarkdownContent')]")
                if not mdc:
                    mdc = body_col.xpath("./div[last()]")
                body_html = html_lib.unescape(lxml_html.tostring(mdc[0], encoding="unicode")) if mdc else ""
                body = strip_html(body_html)[:6000]
                etype = badges[0] if badges else ""
                tags = badges[1:] if len(badges) > 1 else []
                if not body:
                    continue
                sentence = re.split(r"(?<=[.!?])\s", body, maxsplit=1)[0]
                title = clean(sentence)[:140] or f"OpenAI changelog {d.isoformat()}"
                key = f"changelog:{d.isoformat()}:{hashlib.sha1(collapse(body)[:200].encode()).hexdigest()[:12]}"
                items.append(Item(
                    id=make_id(src.id, key), source_id=src.id, source_name=src.name, vendor=src.vendor,
                    title=title, url=base, published=date_to_dt(d), body=body,
                    tags=([etype] if etype else []) + tags,
                    extra={"kind": "changelog", "page": "OpenAI API Changelog", "type": etype,
                           "tag_list": tags, "date": d.isoformat()},
                ))
    return items


# ═══════════════════════════════════════════════════════════════════════════
# HTML 파서 — Gemini API (noscript 안 마크다운) · Statuspage JSON
# ═══════════════════════════════════════════════════════════════════════════

def _parse_gemini_markdown(doc, src: Source) -> list[Item]:
    items: list[Item] = []
    pres = doc.xpath("//noscript/pre")
    if not pres:
        return items
    md = html_lib.unescape(pres[0].text_content())
    parts = re.split(r"^##\s+(.+?)\s*(?:\{#([^}]+)\})?\s*$", md, flags=re.M)
    for i in range(1, len(parts), 3):
        head = parts[i].strip()
        anchor = (parts[i + 1] or "").strip()
        body_md = parts[i + 2].strip() if i + 2 < len(parts) else ""
        d = parse_date_loose(head)
        if not d:
            continue
        bm = re.search(r"\*\*(.+?)\*\*", body_md)
        if bm:
            title = clean(bm.group(1).replace("`", "").replace("\\", ""))
        else:
            title = clean(body_md.splitlines()[0] if body_md else head)[:140]
        body = re.sub(r"[*_`]", "", body_md)[:6000]
        url = f"https://ai.google.dev/gemini-api/docs/{'deprecations' if 'deprecations' in src.url else 'changelog'}"
        if anchor:
            url += f"#{anchor}"
        items.append(Item(
            id=make_id(src.id, f"md:{anchor or d.isoformat()}"), source_id=src.id, source_name=src.name,
            vendor=src.vendor, title=title, url=url, published=date_to_dt(d), body=body,
            tags=["Release notes"], extra={"kind": "changelog", "page": src.name,
                                            "anchor": anchor, "date": d.isoformat()},
        ))
    return items


def _parse_statuspage(content: bytes, src: Source) -> list[Item]:
    data = json.loads(content.decode("utf-8", errors="replace"))
    st = data.get("status") or {}
    indicator = str(st.get("indicator", "none"))
    if indicator == "none":
        return []
    desc = clean(st.get("description") or "Status update")
    comps = [clean(c.get("name")) for c in data.get("components", [])
             if c.get("status") not in ("operational", None)]
    body = f"Status: {desc}\nIndicator: {indicator}\nAffected components: {', '.join(comps) or 'unknown'}"
    now = now_kst()
    return [Item(
        id=make_id(src.id, f"status:{indicator}:{desc}:{now.strftime('%Y-%m-%d')}"), source_id=src.id,
        source_name=src.name, vendor=src.vendor, title=f"{src.name}: {desc}", url=src.url,
        published=now.astimezone(UTC), body=body, tags=["status"],
        extra={"kind": "status", "page": src.name, "status_indicator": indicator},
    )]


HTML_HANDLERS: dict[str, Callable] = {
    "openai_deprecations": _parse_openai_deprecations,
    "anthropic_deprecations": _parse_anthropic_deprecations,
    "openai_changelog": _parse_openai_changelog,
    "gemini_markdown": _parse_gemini_markdown,
}


def parse_source(content: bytes, src: Source) -> list[Item]:
    if src.handler == "statuspage":
        return _parse_statuspage(content, src)
    if src.parser in ("rss", "atom"):
        return _parse_feed(content, src)
    if src.parser == "html":
        if lxml_html is None:
            raise RuntimeError("lxml 이 설치되어 있지 않습니다 — pip install -r requirements.txt")
        doc = lxml_html.fromstring(content.decode("utf-8", errors="replace"))
        fn = HTML_HANDLERS.get(src.handler or "")
        if fn is None:
            raise RuntimeError(f"알 수 없는 html handler: {src.handler}")
        return fn(doc, src)
    raise RuntimeError(f"지원하지 않는 parser: {src.parser}")


# ═══════════════════════════════════════════════════════════════════════════
# 수집
# ═══════════════════════════════════════════════════════════════════════════

def collect(sources: list[Source], sources_doc: dict) -> tuple[list[Item], list[dict]]:
    settings = sources_doc.get("settings", {}) or {}
    ua = str(settings.get("user_agent") or "ChangeRadarKR/0.1")
    timeout = int(settings.get("timeout_seconds", 20))
    retries = int(settings.get("retries", 1))
    delay = float(settings.get("request_delay_seconds", 0.3))

    all_items: list[Item] = []
    stats: list[dict] = []
    for src in sources:
        st = {
            "id": src.id, "name": src.name, "url": src.url, "parser": src.parser,
            "handler": src.handler, "http_status": None, "bytes": 0, "elapsed_ms": 0,
            "parsed": 0, "recent_3d": 0, "recent_14d": 0, "deadline_soon": 0,
            "rule_passed": 0, "rule_noise": 0, "rule_weak": 0, "rule_below_threshold": 0,
            "candidates": 0, "error": None, "warning": None,
            "sample_parsed": [], "sample_passed": [],
        }
        t0 = time.time()
        try:
            res = fetch_url(src.url, ua, timeout, retries)
            st["http_status"] = res.status_code
            st["bytes"] = res.nbytes
            st["elapsed_ms"] = res.elapsed_ms
            if res.error:
                raise RuntimeError(res.error)
            if res.status_code != 200:
                raise RuntimeError(f"HTTP {res.status_code}")
            items = parse_source(res.content, src)
            st["parsed"] = len(items)
            if not items:
                st["warning"] = "파싱 0건 — 페이지 구조 변경 가능성"
            all_items.extend(items)
            log(f"  · {src.id:28} HTTP {res.status_code} · {res.nbytes:>7,}B · {len(items):>3}건 파싱 ({res.elapsed_ms}ms)")
        except Exception as e:  # 소스별 예외 격리 — 전체 중단 금지
            st["error"] = f"{type(e).__name__}: {e}"
            log(f"  ! {src.id:28} 실패 — {st['error']}")
        st["elapsed_ms"] = st["elapsed_ms"] or int((time.time() - t0) * 1000)
        stats.append(st)
        if delay > 0:
            time.sleep(delay)
    return all_items, stats


# ═══════════════════════════════════════════════════════════════════════════
# 규칙 필터
# ═══════════════════════════════════════════════════════════════════════════

def _match_patterns(patterns: list[str], text: str, limit: int = 3) -> list[str]:
    hits: list[str] = []
    for pat in patterns or []:
        try:
            m = re.search(pat, text, flags=re.I)
        except re.error:
            continue
        if m:
            hit = clean(m.group(0))
            if hit and hit not in hits:
                hits.append(hit[:80])
            if len(hits) >= limit:
                break
    return hits


def evaluate_rules(item: Item, rules: dict, today: date) -> dict:
    """항목 1건을 규칙으로 평가 → 통과/노이즈/약함/점수미달 + 등급·신뢰도."""
    cfg = rules
    weights = cfg.get("source_weights", {}) or {}
    w_source = int(weights.get(item.source_id, cfg.get("default_source_weight", 1)))
    text = collapse(f"{item.title}\n{item.body}").lower()
    # 오탐 방지: 면책·부정 문구는 키워드 매칭 전에 지운다 (예: "minor releases can include breaking changes")
    for pat in (cfg.get("ignore_phrases") or []):
        try:
            text = re.sub(pat, " ", text, flags=re.I)
        except re.error:
            continue

    cat_hits: dict[str, list[str]] = {}
    cat_weights: dict[str, int] = {}
    for cat, spec in (cfg.get("keywords", {}) or {}).items():
        hits = _match_patterns(spec.get("patterns", []), text)
        if hits:
            cat_hits[cat] = hits
            cat_weights[cat] = int(spec.get("weight", 0))

    weak_hits = _match_patterns((cfg.get("weak_signals", {}) or {}).get("patterns", []), text, limit=2)
    noise_cfg = cfg.get("noise", {}) or {}
    hard_noise = _match_patterns(noise_cfg.get("hard_patterns", []), text, limit=2)
    boilerplate = _match_patterns(noise_cfg.get("release_boilerplate_patterns", []), text, limit=2)

    cat_sev = cfg["grades"].get("category_severity", {}) or {}
    sev_rank = {"security": 0, "breaking": 1, "cost": 2, "feature": 3, "launch": 4}

    # 구조화된 디프리케이션(디프리케이션 표에서 직접 뽑은 항목)
    extra = item.extra or {}
    kind = extra.get("kind")
    structured_dep = kind in ("model_deprecation", "feature_deprecation", "parameter_deprecation")
    if structured_dep:
        # 표에서 직접 뽑은 사실이므로 카테고리 히트를 보장
        cat_hits.setdefault("deprecation", ["structured deprecation table"])
        cat_weights.setdefault("deprecation", int(cfg["keywords"]["deprecation"]["weight"]))

    # ── 신규 출시(launch) 단독 히트 판정 ──
    # 변경 카테고리(breaking·cost·security·feature 계열)가 하나도 없고 launch만 걸린 경우에는
    # ① source_weight >= launch_guard.min_source_weight ② 구체 사실(fact_patterns) 중 하나를 요구한다.
    # 점수는 약한 신호 페널티 없이 source_weight + launch 가중치로 계산하고 launch_min_score와 비교한다.
    only_launch = bool(cat_hits) and set(cat_hits.keys()) == {"launch"}
    strong_cats = [c for c in cat_hits if c != "launch"]

    # ── 판정 ──
    status = "passed"
    reason = ""
    if hard_noise and "security" not in cat_hits and "deprecation" not in cat_hits and "breaking" not in cat_hits:
        status, reason = "noise", f"하드 노이즈: {', '.join(hard_noise)}"
    elif item.release_feed and boilerplate and not strong_cats:
        status, reason = "noise", f"릴리스 보일러플레이트: {', '.join(boilerplate)}"
    elif not cat_hits:
        status, reason = "weak_only", (f"약한 신호만: {', '.join(weak_hits)}" if weak_hits else "강한 신호 없음")
    elif only_launch:
        guard = cfg.get("launch_guard", {}) or {}
        w_min = int(guard.get("min_source_weight", 2))
        fact_hits = _match_patterns(guard.get("fact_patterns", []), text, limit=2)
        score = w_source + cat_weights.get("launch", 0)
        min_score = int(cfg.get("limits", {}).get("launch_min_score", 5))
        if w_source < w_min:
            status, reason = "below_threshold", f"신규 출시 가드: source_weight {w_source} < {w_min}"
        elif not fact_hits:
            status, reason = "below_threshold", "신규 출시 가드: 구체 사실(모델 ID·버전·가격·날짜·파라미터) 없음"
        elif score < min_score:
            status, reason = "below_threshold", f"점수 {score} < {min_score} (launch_min_score)"
    else:
        score = w_source + sum(cat_weights.values()) + (int((cfg.get("weak_signals") or {}).get("weight", -1)) if weak_hits else 0)
        min_score = int(cfg.get("limits", {}).get("min_score", 5))
        if score < min_score:
            status, reason = "below_threshold", f"점수 {score} < {min_score}"

    if only_launch:
        score = w_source + cat_weights.get("launch", 0)
    else:
        score = w_source + sum(cat_weights.values()) + (int((cfg.get("weak_signals") or {}).get("weight", -1)) if weak_hits else 0)

    # severity
    if cat_hits:
        sev = min((cat_sev.get(c, "feature") for c in cat_hits), key=lambda s: sev_rank.get(s, 9))
    else:
        sev = "noise"

    # deadline: 구조화된 shutdown_date 우선, 없으면 본문의 '미래' 날짜(effective …) 추출
    deadline_d: date | None = None
    shutdown_iso = extra.get("shutdown_date")
    if shutdown_iso:
        try:
            deadline_d = date.fromisoformat(shutdown_iso)
        except ValueError:
            deadline_d = None
    if deadline_d is None and sev == "breaking":
        m = re.search(r"(?:effective|by|until|before|removed on|shutdown on)\s+((?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4})", text, flags=re.I)
        if m:
            cand = parse_date_loose(m.group(1))
            if cand and 0 <= (cand - today).days <= 365:
                deadline_d = cand

    days_left = (deadline_d - today).days if deadline_d else None
    if days_left is not None and days_left < 0:
        deadline_d, days_left = None, None  # 이미 지난 날짜는 마감으로 쓰지 않는다

    horizon = int(cfg.get("window", {}).get("deadline_horizon_days", 45))
    deadline_soon = bool(structured_dep and days_left is not None and 0 <= days_left <= horizon)

    # grade
    grades_cfg = cfg["grades"]
    p0_days = int(grades_cfg.get("shutdown_p0_days", 7))
    grade = grades_cfg.get("severity_to_grade", {}).get(sev, "P3") if sev != "noise" else ""
    if sev in ("security", "breaking") and days_left is not None and days_left <= p0_days:
        grade = "P0"

    # confidence (규칙 기반)
    if sev == "noise":
        conf = 0.0
    elif structured_dep and deadline_d:
        conf = 0.92
    elif len(cat_hits) >= 2 or deadline_d:
        conf = 0.82
    else:
        conf = 0.72

    shortcut = sev == "noise"
    return {
        "status": status if not shortcut else status,
        "reason": reason,
        "passed": status == "passed" and sev != "noise",
        "score": score,
        "source_weight": w_source,
        "categories": cat_hits,
        "category_weights": cat_weights,
        "weak_hits": weak_hits,
        "noise_hits": hard_noise,
        "severity": sev,
        "grade": grade,
        "deadline": deadline_d.isoformat() if deadline_d else None,
        "days_left": days_left,
        "deadline_soon": deadline_soon,
        "structured_deprecation": structured_dep,
        "confidence": round(conf, 2),
    }


# ═══════════════════════════════════════════════════════════════════════════
# 규칙 기반 프리뷰 (LLM 키가 없거나 LLM 실패 시)
# ═══════════════════════════════════════════════════════════════════════════

IMPACT_BY_SEV = {
    "breaking": "이 변경이 적용되는 시점부터 기존 코드·워크플로의 동작이 달라집니다. 해당 기능·모델·엔드포인트를 호출하는 경로가 있으면 영향을 받습니다.",
    "cost": "요금 계산·예산 알림·재시도 설정이 실제 과금·한도와 달라질 수 있습니다.",
    "feature": "기본값·권한·버전이 바뀌는 변경입니다. 사용 중인 SDK·CLI 버전에 따라 영향이 다릅니다.",
    "security": "보안 공지입니다. 영향 범위와 패치 버전을 바로 확인해야 합니다.",
    "launch": "지금 쓰는 스택에 바로 쓸 수 있는 신규 출시입니다. 직접 영향은 제한적일 수 있습니다.",
    "noise": "직접 영향은 제한적입니다.",
}
ACTION_BY_SEV = {
    "breaking": "원문에서 대상 범위와 시행일을 확인하고, 영향받는 호출·설정을 찾아 수정한 뒤 회귀 테스트하세요.",
    "cost": "요금·한도 계산 로직과 알림 임계값을 새 기준으로 갱신하세요.",
    "feature": "원문 변경 항목을 확인하고 필요하면 설정·버전을 고정하세요.",
    "security": "패치 버전으로 업데이트하고 영향받는 키·엔드포인트를 점검하세요.",
    "launch": "출시 내용·가격·한도를 원문에서 확인하고 써볼지 판단해 보세요.",
    "noise": "조치가 필요하지 않습니다.",
}


def _short_model_family(mid: str) -> str:
    """'gpt-4o-2024-08-06' → 'gpt-4o' 처럼 날짜 접미사를 떼어 계열명만."""
    return re.sub(r"-20\d{2}-?\d{2}-?\d{2}$", "", mid)


def _family_list(affected: list[str]) -> list[str]:
    fams: list[str] = []
    for a in affected:
        f = _short_model_family(a)
        if f and f not in fams:
            fams.append(f)
    return fams


def content_hash_for(item: Item) -> str:
    """원문 지문 — 원문 title + body + 마감일(shutdown_date)을 공백 정규화·소문자화한 sha1.

    아카이브 레코드에 실어 두고, 다음 실행에서 수집한 현재 원문의 해시와 달라지면
    '원문 내용이 바뀐 항목(리마인드 updated)'으로 본다.
    """
    extra = item.extra or {}
    parts = [str(item.title or ""), str(item.body or ""), str(extra.get("shutdown_date") or "")]
    norm = WS_RE.sub(" ", " ".join(p.strip() for p in parts)).strip().lower()
    return hashlib.sha1(norm.encode("utf-8", errors="ignore")).hexdigest()


def build_rule_result(item: Item, ev: dict, rules: dict, today: date) -> dict:
    """규칙 필터 결과를 LLM 출력과 같은 모양의 구조화 프리뷰로 변환."""
    sev = ev["severity"]
    extra = item.extra or {}
    kind = extra.get("kind")
    vendor = item.vendor or item.source_name
    affected: list[str] = list(extra.get("affected") or [])
    replacement = extra.get("replacement") or ""
    deadline = ev.get("deadline")
    days_left = ev.get("days_left")
    published = item.pub_kst_date()
    pub_iso = published.isoformat() if published else None
    cats = ev.get("categories") or {}
    first_hits = []
    for c in cats:
        for h in cats[c][:1]:
            if h != "structured deprecation table":
                first_hits.append(h)

    if kind in ("model_deprecation", "feature_deprecation"):
        is_model = kind == "model_deprecation"
        if vendor == "Anthropic" or not is_model:
            fams = affected[:3]
        else:
            fams = _family_list(affected)
        if is_model:
            fam_txt = ", ".join(fams[:3]) + (f" 외 {len(fams) - 3}개 계열" if len(fams) > 3 else "")
        else:
            fam_txt = (" ".join(affected)[:58] + "…") if len(" ".join(affected)) > 58 else " ".join(affected)
        target_word = "모델" if is_model else "기능·엔드포인트"
        end_word = "셧다운" if vendor == "OpenAI" else "은퇴(retirement)"
        repl_disp = clean(replacement).replace(" or ", " 또는 ")
        title_ko = f"{vendor}: {fam_txt}, {deadline} {end_word}"
        if repl_disp and len(repl_disp) <= 48 and len(repl_disp.split()) <= 4:
            title_ko += f" (권장 대체 {repl_disp})"
        summary = []
        if deadline:
            summary.append(f"{end_word}일 {deadline} · D-{days_left} (오늘 {today.isoformat()})")
        if is_model:
            summary.append(f"대상 모델 {len(affected)}개: {', '.join(affected[:6])}{' …' if len(affected) > 6 else ''}")
        else:
            summary.append(f"대상 {target_word}: {', '.join(affected)[:140]}")
        notice = extra.get("notice_date") or "-"
        repl_sum = (repl_disp[:100] + "…") if len(repl_disp) > 100 else (repl_disp or "-")
        summary.append(f"권장 대체: {repl_sum} · 공지일 {notice} · 상태 {extra.get('status') or '-'}")
        if is_model:
            impact = (f"이 모델 ID를 코드·설정에 하드코딩한 서비스는 {deadline}부터 호출이 실패합니다. "
                      f"폴백이 없으면 장애로 이어집니다.")
        else:
            impact = (f"이 기능·엔드포인트·조건을 쓰는 코드는 {deadline}부터 호출이 실패하거나 동작이 달라집니다. "
                      f"권장 대체안으로 옮기지 않으면 장애로 이어집니다.")
        if days_left is not None and days_left <= 14:
            impact += f" 이미 D-{days_left}입니다."
        repl_short = repl_disp if (len(repl_disp) <= 48 and len(repl_disp.split()) <= 4) else ""
        if is_model:
            if vendor == "OpenAI":
                action = f"GET /v1/models로 shutdown_date를 확인하고 기본 모델을 {repl_short or '권장 대체 모델'}로 바꾼 뒤 회귀 테스트하세요."
            else:
                action = f"모델 ID를 {repl_short or '권장 대체 모델'}로 교체하고 마이그레이션 가이드를 확인하세요."
        else:
            action = "이 기능·엔드포인트·조건을 쓰는 코드를 찾아 원문의 권장 대체안으로 전환하고 회귀 테스트하세요."
    elif kind == "parameter_deprecation":
        title_ko = f"{vendor}: 파라미터 {', '.join(affected[:3])} 사용 중단 ({extra.get('status') or ''})"
        summary = [
            f"상태: {extra.get('status') or '-'}",
            f"대상 파라미터: {', '.join(affected)}",
            f"권장 대체: {replacement or '-'}",
        ]
        impact = "이 파라미터를 계속 보내면 새 API 버전·신모델에서 400 오류가 날 수 있습니다."
        action = f"요청에서 {', '.join(affected[:3])}를 빼고 {replacement or '권장 방식'}로 고치세요."
    else:
        # 피드·체인지로그 항목 — 규칙 기반 구조화 프리뷰(한국어 번역은 LLM 키 설정 시)
        title_ko = (f"{item.vendor} {item.title}" if item.release_feed and not item.title.lower().startswith(item.vendor.lower()) else item.title)[:120]
        signal_labels = [rules["keywords"][c].get("label", c) for c in cats]
        snippet = collapse(item.body)[:170]
        summary = []
        if first_hits:
            summary.append(f"감지 신호: {', '.join(signal_labels)} — '{first_hits[0]}' 등")
        else:
            summary.append(f"감지 신호: {', '.join(signal_labels)}")
        if snippet and snippet.lower() not in title_ko.lower():
            summary.append(f"원문 발췌: {snippet}{'…' if len(collapse(item.body)) > 170 else ''}")
        summary.append(f"출처 {item.source_name} · 공지일 {pub_iso or '-'} · 규칙 점수 {ev.get('score')}")
        impact = IMPACT_BY_SEV.get(sev, IMPACT_BY_SEV["feature"])
        if deadline:
            impact = f"시행일 {deadline}(D-{days_left}) 기준으로 " + impact
        action = ACTION_BY_SEV.get(sev, ACTION_BY_SEV["feature"])
        if kind == "status":
            title_ko = item.title[:120]
            impact = "상태 페이지에 장애가 표시됐습니다. 해당 API를 호출하는 경로의 장애 대응을 점검하세요."
            action = "장애 범위와 복구 예상 시간을 상태 페이지에서 확인하세요."

    return {
        "id": item.id,
        "source_id": item.source_id,
        "source_name": item.source_name,
        "vendor": vendor,
        "url": item.url,
        "published": pub_iso,
        "original_title": item.title,
        "severity": sev,
        "grade": ev["grade"],
        "action_required": sev in ("breaking", "security", "cost"),
        "deadline": deadline,
        "days_left": days_left,
        "deadline_soon": bool(ev.get("deadline_soon")),
        "affected": affected,
        "replacement": replacement or None,
        "title_ko": title_ko,
        "summary_kr_3lines": [s for s in summary if s][:3],
        "impact_kr": impact,
        "action_kr": action,
        "confidence": ev["confidence"],
        "source_url": item.url,
        "is_noise": False,
        "engine": "rule",
        "content_hash": content_hash_for(item),
        "rule": {"score": ev["score"], "source_weight": ev["source_weight"], "status": ev["status"],
                 "reason": ev["reason"], "categories": list(cats.keys()),
                 "hits": {k: v[:2] for k, v in cats.items()}, "weak_hits": ev.get("weak_hits", []),
                 "structured_deprecation": bool(ev.get("structured_deprecation"))},
    }


# ═══════════════════════════════════════════════════════════════════════════
# LLM 분류 (Gemini Flash-Lite → Groq → 규칙 프리뷰)
# ═══════════════════════════════════════════════════════════════════════════

def _gemini_response_schema() -> dict:
    item_schema = {
        "type": "OBJECT",
        "properties": {
            "id": {"type": "STRING"},
            "severity": {"type": "STRING", "enum": list(SEVERITIES)},
            "action_required": {"type": "BOOLEAN"},
            "deadline": {"type": "STRING", "nullable": True},
            "affected": {"type": "ARRAY", "items": {"type": "STRING"}},
            "replacement": {"type": "STRING", "nullable": True},
            "title_ko": {"type": "STRING"},
            "summary_kr_3lines": {"type": "ARRAY", "items": {"type": "STRING"}},
            "impact_kr": {"type": "STRING"},
            "action_kr": {"type": "STRING"},
            "confidence": {"type": "NUMBER"},
            "source_url": {"type": "STRING"},
            "is_noise": {"type": "BOOLEAN"},
        },
        "required": ["id", "severity", "title_ko", "summary_kr_3lines", "impact_kr", "action_kr",
                     "confidence", "source_url", "is_noise"],
    }
    return {"type": "OBJECT", "properties": {"items": {"type": "ARRAY", "items": item_schema}},
            "required": ["items"]}


def _parse_json_items(text: str) -> list[dict]:
    if not text or not text.strip():
        raise ValueError("빈 LLM 응답")
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    try:
        obj = json.loads(t)
    except json.JSONDecodeError:
        i, j = t.find("{"), t.rfind("}")
        if i < 0 or j <= i:
            raise ValueError("JSON 블록을 찾지 못함")
        obj = json.loads(t[i:j + 1])
    if isinstance(obj, dict):
        items = obj.get("items") or obj.get("results") or []
    elif isinstance(obj, list):
        items = obj
    else:
        items = []
    if not isinstance(items, list):
        raise ValueError("items 가 배열이 아님")
    return [x for x in items if isinstance(x, dict)]


class LLMClassifier:
    """Gemini Flash-Lite(무료) → Groq(gpt-oss-120b) 폴백. 키가 없으면 available()==False."""

    def __init__(self, rules: dict, prompt_text: str, env: dict | None = None):
        env = env if env is not None else os.environ
        self.rules = rules
        self.prompt = prompt_text
        llm_cfg = rules.get("llm", {}) or {}
        self.gemini_key = (env.get("GEMINI_API_KEY") or "").strip()
        self.groq_key = (env.get("GROQ_API_KEY") or "").strip()
        self.gemini_models = [m for m in ([env.get("GEMINI_MODEL", "").strip()] + list(llm_cfg.get("gemini_models", []))) if m]
        self.groq_models = [m for m in ([env.get("GROQ_MODEL", "").strip()] + list(llm_cfg.get("groq_models", []))) if m]
        self.temperature = float(llm_cfg.get("temperature", 0.1))
        self.timeout = int(llm_cfg.get("request_timeout_seconds", 60))
        self.max_calls = int((rules.get("limits", {}) or {}).get("llm_max_calls_per_run", 8))
        self.calls = 0
        self.provider_used = "none"
        self.last_errors: list[str] = []
        self._gemini_idx = 0
        self._gemini_dead = False
        self._groq_dead = False
        self._gemini_schema_mode = True

    def available(self) -> bool:
        return bool((self.gemini_key and not self._gemini_dead) or (self.groq_key and not self._groq_dead))

    def prefer_groq(self) -> bool:
        return (not self.gemini_key or self._gemini_dead) and bool(self.groq_key)

    def _budget_ok(self) -> bool:
        return self.calls < self.max_calls

    def _call_gemini(self, user_payload: str) -> list[dict]:
        last_err: Exception | None = None
        while self._gemini_idx < len(self.gemini_models) and self._budget_ok():
            model = self.gemini_models[self._gemini_idx]
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            gen_cfg: dict = {"temperature": self.temperature, "responseMimeType": "application/json",
                             "maxOutputTokens": 4096}
            if self._gemini_schema_mode:
                gen_cfg["responseSchema"] = _gemini_response_schema()
            body = {
                "systemInstruction": {"parts": [{"text": self.prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_payload}]}],
                "generationConfig": gen_cfg,
            }
            r = None
            for attempt in range(3):
                try:
                    r = requests.post(url, params={"key": self.gemini_key}, json=body, timeout=self.timeout)
                    self.calls += 1
                except requests.RequestException as e:
                    last_err = e
                    r = None
                    break
                if r.status_code in (500, 502, 503) and attempt < 2 and self._budget_ok():
                    # 일시적 과부하(무료 등급에서 잦음) — 잠깐 쉬었다 같은 모델로 재시도
                    last_err = RuntimeError(f"gemini HTTP {r.status_code}: {r.text[:200]}")
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            if r is None:
                break
            if r.status_code == 404:
                last_err = RuntimeError(f"gemini model not found: {model}")
                self._gemini_idx += 1
                continue
            if r.status_code == 400 and self._gemini_schema_mode:
                # responseSchema 미지원·형식 문제 → 스키마 없이 1회 재시도
                self._gemini_schema_mode = False
                last_err = RuntimeError(f"gemini 400(schema): {r.text[:200]}")
                continue
            if r.status_code in (401, 403):
                self._gemini_dead = True
                raise RuntimeError(f"gemini auth error HTTP {r.status_code}: {r.text[:200]}")
            if r.status_code == 429:
                raise RuntimeError("gemini 429 rate limited")
            if r.status_code >= 400:
                raise RuntimeError(f"gemini HTTP {r.status_code}: {r.text[:200]}")
            data = r.json()
            cands = data.get("candidates") or []
            text = ""
            if cands:
                parts = (cands[0].get("content") or {}).get("parts") or []
                text = "".join(p.get("text", "") for p in parts)
            out = _parse_json_items(text)
            self.provider_used = "gemini"
            return out
        if last_err:
            raise last_err
        raise RuntimeError("gemini 사용 불가 또는 호출 예산 소진")

    def _call_groq(self, user_payload: str) -> list[dict]:
        last_err: Exception | None = None
        for model in self.groq_models:
            if not self._budget_ok():
                break
            url = "https://api.groq.com/openai/v1/chat/completions"
            body = {
                "model": model, "temperature": self.temperature, "max_tokens": 4096,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": self.prompt},
                             {"role": "user", "content": user_payload}],
            }
            try:
                r = requests.post(url, headers={"Authorization": f"Bearer {self.groq_key}",
                                                "Content-Type": "application/json"},
                                  json=body, timeout=self.timeout)
                self.calls += 1
            except requests.RequestException as e:
                last_err = e
                break
            if r.status_code == 404:
                last_err = RuntimeError(f"groq model not found: {model}")
                continue
            if r.status_code in (401, 403):
                self._groq_dead = True
                raise RuntimeError(f"groq auth error HTTP {r.status_code}: {r.text[:200]}")
            if r.status_code == 429:
                raise RuntimeError("groq 429 rate limited")
            if r.status_code >= 400:
                raise RuntimeError(f"groq HTTP {r.status_code}: {r.text[:200]}")
            data = r.json()
            try:
                text = data["choices"][0]["message"]["content"]
            except Exception:
                text = ""
            out = _parse_json_items(text)
            self.provider_used = "groq"
            return out
        if last_err:
            raise last_err
        raise RuntimeError("groq 사용 불가 또는 호출 예산 소진")

    def classify_batch(self, user_payload: str) -> tuple[list[dict] | None, str | None]:
        """한 배치 분류. 성공 시 (결과 목록, provider), 실패 시 (None, 오류문)."""
        if not self._budget_ok():
            return None, "llm 호출 예산 소진"
        errs: list[str] = []
        if self.gemini_key and not self._gemini_dead and self._budget_ok():
            try:
                return self._call_gemini(user_payload), "gemini"
            except Exception as e:
                errs.append(f"gemini: {e}")
                self.last_errors.append(str(e))
        if self.groq_key and not self._groq_dead and self._budget_ok():
            try:
                return self._call_groq(user_payload), "groq"
            except Exception as e:
                errs.append(f"groq: {e}")
                self.last_errors.append(str(e))
        return None, "; ".join(errs) or "LLM 미설정"


def build_llm_payload(batch: list[dict], items_by_id: dict[str, Item], max_body_chars: int) -> str:
    arr = []
    for cand in batch:
        it = items_by_id[cand["id"]]
        arr.append({
            "id": cand["id"], "source": it.source_name, "title": it.title, "url": it.url,
            "published": cand.get("published"), "shutdown_date": (it.extra or {}).get("shutdown_date"),
            "days_left": cand.get("days_left"), "tags": (it.tags or [])[:6],
            "body": collapse(it.body)[:max_body_chars],
        })
    return json.dumps(arr, ensure_ascii=False)


def _normalize_migration(m: object) -> dict | None:
    """LLM 출력의 migration({before, after, note})을 검증한다. 비었으면 None."""
    if not isinstance(m, dict):
        return None
    before = clean(str(m.get("before") or ""))[:800]
    after = clean(str(m.get("after") or ""))[:800]
    note = clean(str(m.get("note") or ""))[:300]
    if not before and not after:
        return None
    return {"before": before, "after": after, "note": note}


def apply_llm_output(cand: dict, raw: dict, rules: dict, today: date) -> dict:
    """LLM 출력 1건을 검증·병합. 검증 실패 시 예외(→ 규칙 결과로 폴백)."""
    grades_cfg = rules["grades"]
    p0_days = int(grades_cfg.get("shutdown_p0_days", 7))
    sev = str(raw.get("severity") or "").strip().lower()
    if sev not in SEVERITIES:
        raise ValueError(f"severity 값이 이상함: {sev!r}")
    title_ko = clean(raw.get("title_ko"))
    summary = [clean(x) for x in (raw.get("summary_kr_3lines") or []) if clean(x)][:3]
    impact = clean(raw.get("impact_kr"))
    action = clean(raw.get("action_kr"))
    if not title_ko or not summary or not impact or not action:
        raise ValueError("한국어 필수 필드 누락")
    try:
        conf = float(raw.get("confidence"))
    except (TypeError, ValueError):
        raise ValueError("confidence 가 숫자가 아님")
    conf = max(0.0, min(1.0, conf))
    is_noise = bool(raw.get("is_noise")) or sev == "noise"
    if cand.get("structured_deprecation") and sev in ("noise", "feature", "launch"):
        # 디프리케이션 표에서 직접 뽑은 항목은 표가 근거이므로 breaking 으로 보정(노이즈 판정 무시)
        sev = "breaking"
        is_noise = False

    deadline_d = parse_date_loose(raw.get("deadline")) if raw.get("deadline") else None
    if deadline_d is None and cand.get("deadline"):
        deadline_d = date.fromisoformat(cand["deadline"])
    days_left = (deadline_d - today).days if deadline_d else None
    if days_left is not None and days_left < 0:
        deadline_d, days_left = None, None

    grade = ""
    if not is_noise:
        grade = grades_cfg.get("severity_to_grade", {}).get(sev, "P3")
        if sev in ("security", "breaking") and days_left is not None and days_left <= p0_days:
            grade = "P0"
    affected = raw.get("affected")
    if not isinstance(affected, list):
        affected = cand.get("affected") or []
    affected = [clean(a) for a in affected if clean(a)][:8]
    replacement = clean(raw.get("replacement")) or None
    migration = _normalize_migration(raw.get("migration"))
    if sev == "launch":
        migration = None  # 신규 출시는 마이그레이션 대상이 아니다

    # 신규 출시(launch)는 정보성 — action_required 기본 false(LLM이 true로 줘도 false로 둔다)
    action_required = False if sev == "launch" else bool(raw.get("action_required", sev in ("breaking", "security", "cost")))
    out = dict(cand)
    out.update({
        "severity": sev,
        "grade": grade,
        "action_required": action_required,
        "deadline": deadline_d.isoformat() if deadline_d else None,
        "days_left": days_left,
        "affected": affected,
        "replacement": replacement,
        "title_ko": title_ko[:160],
        "summary_kr_3lines": [s[:220] for s in summary],
        "impact_kr": impact[:400],
        "action_kr": action[:400],
        "confidence": round(conf, 2),
        "source_url": cand["url"],  # 환각 URL 방지 — 원문 URL 로 고정
        "is_noise": is_noise,
        "migration": migration,
        "engine": f"llm:{raw.get('_provider', '') or 'llm'}",
    })
    out.pop("_provider", None)
    return out


# ═══════════════════════════════════════════════════════════════════════════
# 선별 — 변경·종료(최대 5건) 먼저 + 신규 출시(최대 4건) 마지막, 총 최대 9건
# ═══════════════════════════════════════════════════════════════════════════

def _pub_ord(r: dict) -> int:
    try:
        return date.fromisoformat(r["published"]).toordinal()
    except Exception:
        return 0


def _src_weight(r: dict) -> int:
    try:
        return int((r.get("rule") or {}).get("source_weight", 0))
    except Exception:
        return 0


def _is_launch(r: dict) -> bool:
    return str(r.get("severity") or "").lower() == "launch"


def select_digest(results: list[dict], rules: dict, mode: str) -> list[dict]:
    limits = rules["limits"]
    order = rules["grades"].get("order") or ["P0", "P1", "P2", "P3"]
    rank = {g: i for i, g in enumerate(order)}
    min_conf = float(limits.get("min_confidence", 0.6))
    max_items = int(limits.get("max_digest_items", 9))
    max_change = int(limits.get("max_change_items", 5))
    max_launch = int(limits.get("max_launch_items", 4))
    max_deadline = int(limits.get("max_deadline_items", 3))

    qual = [r for r in results
            if r.get("passed") and not r.get("is_noise") and float(r.get("confidence", 0)) >= min_conf
            and r.get("grade") in rank]
    if mode == "urgent":
        only = set((rules.get("delivery") or {}).get("urgent_only_grades") or ["P0"])
        qual = [r for r in qual if r.get("grade") in only and not _is_launch(r)]

    def dkey(r: dict) -> str:
        return r.get("deadline") or "9999-12-31"

    p0 = sorted([r for r in qual if r["grade"] == "P0" and not _is_launch(r)],
                key=lambda r: (dkey(r), -float(r["confidence"])))
    if mode == "urgent":
        return p0[:max_items]

    # ── 변경·종료 풀 (launch 제외) — 기존 로직 그대로, 상한 max_change(5) ──
    change_pool = [r for r in qual if not _is_launch(r)]
    rest = [r for r in change_pool if r["grade"] != "P0"]
    deadline_pool = sorted([r for r in rest if r.get("deadline_soon")],
                           key=lambda r: (dkey(r), -float(r["confidence"])))
    new_pool = [r for r in rest if not r.get("deadline_soon")]
    new_pool.sort(key=lambda r: (rank.get(r["grade"], 9), -_pub_ord(r), -_src_weight(r), -float(r["confidence"])))

    selected = list(p0[:max_change])
    remaining = max_change - len(selected)
    if remaining > 0:
        reserve = min(len(deadline_pool), min(max_deadline, remaining))
        new_take = new_pool[:max(0, remaining - reserve)]
        selected += new_take
        remaining = max_change - len(selected)
        deadline_take = deadline_pool[:min(max_deadline, remaining)]
        selected += deadline_take

    # ── 신규 출시 풀 — 최신 published → source_weight → confidence, 최대 max_launch(4) ──
    launch_pool = [r for r in qual if _is_launch(r)]
    launch_pool.sort(key=lambda r: (-_pub_ord(r), -_src_weight(r), -float(r["confidence"])))
    launch_take = launch_pool[:min(max_launch, max(0, max_items - len(selected)))]

    # 표시 순서: 변경·종료가 항상 먼저(등급 → 새 변경 먼저 → 마감 임박 → 최신순), 신규 출시는 마지막.
    def disp_key(r: dict):
        return (1 if _is_launch(r) else 0, rank.get(r["grade"], 9), 1 if r.get("deadline_soon") else 0,
                dkey(r), -_pub_ord(r), -_src_weight(r), -float(r["confidence"]))
    return sorted(selected + launch_take, key=disp_key)


# ═══════════════════════════════════════════════════════════════════════════
# 리마인드 — 오늘 선별이 적은 날, 지난 방송의 마감·바뀐 소식을 다시 챙긴다
# ═══════════════════════════════════════════════════════════════════════════

def _parse_iso_date(s: Any) -> date | None:
    try:
        return date.fromisoformat(str(s)[:10])
    except Exception:
        return None


def compute_reminders(today: date, selected: list[dict], items_by_id: dict[str, Item],
                      docs_dir: Path, rules: dict, mode: str = "digest") -> list[dict]:
    """리마인드 후보 목록을 계산한다(긴급 모드면 항상 []).

    - 오늘 선별(selected)이 reminder.max_selected 이하일 때만 작동.
    - 지난 레코드: docs/data/????-??-??.json 중 오늘 이전, lookback_days 이내(최신 방송부터).
    - deadline: 레코드에 deadline 이 있고 (deadline - today).days 가 0..deadline_days → days_left 오름차순.
    - updated : 현재 수집 항목의 content_hash 가 레코드의 content_hash 와 다름
                (지난 방송에 실린 지 updated_days 이내인 레코드만) → note 에 바뀐 점.
    - 중복 id 는 한 번만(deadline 우선), 마감 임박 먼저 그다음 바뀐 것, 최대 max_items 건.
    """
    if mode == "urgent":
        return []
    cfg = reminder_config(rules)
    if not bool(cfg.get("enabled", True)):
        return []
    try:
        max_selected = int(cfg.get("max_selected", 3))
        lookback_days = int(cfg.get("lookback_days", 30))
        deadline_days = int(cfg.get("deadline_days", 45))
        updated_days = int(cfg.get("updated_days", 14))
        max_items = int(cfg.get("max_items", 4))
    except (TypeError, ValueError):
        return []
    if max_items <= 0 or len(selected) > max_selected:
        return []

    selected_ids = {str(r.get("id") or "") for r in selected}
    data_dir = Path(docs_dir) / "data"
    if not data_dir.is_dir():
        return []
    earliest = today - timedelta(days=max(0, lookback_days))
    updated_since = today - timedelta(days=max(0, updated_days))

    day_files: list[tuple[date, Path]] = []
    for p in data_dir.glob("????-??-??.json"):
        d = _parse_iso_date(p.stem)
        if d is None or d >= today or d < earliest:
            continue
        day_files.append((d, p))
    day_files.sort(key=lambda x: x[0], reverse=True)  # 최신 방송부터 — 최근 방송의 from_date 를 쓴다

    deadline_cands: list[dict] = []
    updated_cands: list[dict] = []
    seen_ids: set[str] = set()
    for day_d, path in day_files:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(doc, dict):
            continue
        for rec in (doc.get("items") or []):
            if not isinstance(rec, dict):
                continue
            rid = str(rec.get("id") or "")
            if not rid or rid in selected_ids or rid in seen_ids:
                continue
            title = str(rec.get("title") or rec.get("original_title") or "").strip()
            vendor = str(rec.get("vendor") or rec.get("source") or "").strip()
            url = str(rec.get("url") or "").strip()
            priority = str(rec.get("priority") or rec.get("grade") or "").strip()
            base = {"id": rid, "title": title, "vendor": vendor, "url": url,
                    "priority": priority, "from_date": day_d.isoformat()}
            # ① 마감일이 아직 남아 있는 것
            dl = _parse_iso_date(rec.get("deadline")) if rec.get("deadline") else None
            if dl is not None:
                days_left = (dl - today).days
                if 0 <= days_left <= deadline_days:
                    seen_ids.add(rid)
                    deadline_cands.append({"kind": "deadline", **base,
                                           "deadline": dl.isoformat(), "days_left": days_left})
                    continue
            # ② 그 사이 원문 내용이 바뀐 것 — 해시가 있는 레코드 + 최근(updated_days) 방송분만
            old_hash = str(rec.get("content_hash") or "")
            it = items_by_id.get(rid) if items_by_id else None
            if not old_hash or it is None or day_d < updated_since:
                continue
            if content_hash_for(it) == old_hash:
                continue
            old_dl = dl
            new_dl = _parse_iso_date((it.extra or {}).get("shutdown_date")) if (it.extra or {}).get("shutdown_date") else None
            if new_dl != old_dl:
                note = f"마감일 {old_dl.isoformat() if old_dl else '미정'} → {new_dl.isoformat() if new_dl else '미정'}"
            else:
                note = "원문 내용이 바뀌었어요"
            days_left = (new_dl - today).days if new_dl else None
            if days_left is not None and days_left < 0:
                days_left = None
            seen_ids.add(rid)
            updated_cands.append({"kind": "updated", **base,
                                  "deadline": new_dl.isoformat() if new_dl else (rec.get("deadline") or None),
                                  "days_left": days_left, "note": note})

    deadline_cands.sort(key=lambda r: (r["days_left"], r.get("deadline") or "", r["id"]))
    updated_cands.sort(key=lambda r: (r.get("from_date") or "", r["id"]), reverse=True)
    out: list[dict] = []
    for c in deadline_cands + updated_cands:
        if len(out) >= max_items:
            break
        out.append(c)
    return out


# ═══════════════════════════════════════════════════════════════════════════
# Telegram HTML 메시지 · 아카이브 렌더링
# ═══════════════════════════════════════════════════════════════════════════

REMINDER_HEADING_MD = "⏰ 리마인드 — 오늘 새 소식이 적어 지난 방송 것도 다시 챙겨요"


def render_reminder_block(reminders: list[dict]) -> str:
    """Telegram HTML 리마인드 섹션(항목 블록 뒤·푸터 앞)."""
    lines = [f"⏰ <b>리마인드</b> — 오늘 새 소식이 적어 지난 방송 것도 다시 챙겨요"]
    for rm in reminders:
        title = esc(rm.get("title") or "")
        url = esc(rm.get("url") or "")
        if str(rm.get("kind")) == "deadline":
            line = f"• ⏰ D-{esc(rm.get('days_left'))} · {esc(rm.get('deadline') or '')} · {title}"
            if url:
                line += f" ({url})"
        else:
            line = f"• 🔄 내용이 바뀜 · {title}"
            if rm.get("note"):
                line += f" — {esc(rm['note'])}"
            if url:
                line += f" ({url})"
        lines.append(line)
    return "\n".join(lines)


def _reminder_md_lines(reminders: list[dict]) -> list[str]:
    out = [f"## {REMINDER_HEADING_MD}", ""]
    for rm in reminders:
        title = str(rm.get("title") or "")
        url = str(rm.get("url") or "")
        link = f"[{title}]({url})" if url else title
        from_d = f" (지난 방송 {rm.get('from_date')})" if rm.get("from_date") else ""
        if str(rm.get("kind")) == "deadline":
            out.append(f"- ⏰ **D-{rm.get('days_left')}** · {rm.get('deadline')} · {link}{from_d}")
        else:
            note = f" — {rm.get('note')}" if rm.get("note") else ""
            out.append(f"- 🔄 **내용이 바뀜** · {link}{note}{from_d}")
    out.append("")
    return out


def render_item_block(r: dict, rules: dict) -> str:
    grades_cfg = rules["grades"]
    p_emoji = grades_cfg.get("emoji", {})
    sev_ko = grades_cfg.get("severity_ko", {})
    grade = r.get("grade") or ""
    sev = r.get("severity") or "feature"
    emoji = p_emoji.get(grade, "•")
    head = f"{emoji} <b>{esc(grade)} · {esc(sev_ko.get(sev, sev))} — {esc(r.get('source_name'))}</b>"
    if r.get("deadline"):
        if r.get("days_left") is not None:
            head += f" · ⏳ <b>{esc(r['deadline'])}</b> (D-{r['days_left']})"
        else:
            head += f" · ⏳ <b>{esc(r['deadline'])}</b>"
    lines = [head, f"<b>{esc(r.get('title_ko'))}</b>"]
    for s in (r.get("summary_kr_3lines") or [])[:3]:
        lines.append(f"• {esc(s)}")
    lines.append(f"• <b>실무 영향</b>: {esc(r.get('impact_kr'))}")
    lines.append(f"• <b>지금 할 일</b>: {esc(r.get('action_kr'))}")
    lines.append(f'🔗 <a href="{esc_attr(r.get("source_url"))}">원문 · {esc(r.get("source_name"))}</a>')
    return "\n".join(lines)


def build_telegram_messages(selected: list[dict], meta: dict, rules: dict) -> list[str]:
    """Telegram HTML 메시지 목록(<= telegram_max_chars 로 분할).

    meta["reminders"] 가 있으면 항목 블록 뒤·푸터 앞에 리마인드 섹션을 붙인다.
    선별이 0건이어도 리마인드가 있으면 기존 안내 문구 뒤에 리마인드 섹션이 이어진다.
    """
    limit = int((rules.get("limits") or {}).get("telegram_max_chars", 3900))
    now: datetime = meta["now"]
    mode = meta["mode"]
    reminders = meta.get("reminders") or []
    header_line = "🛰 <b>체인지레이더 KR</b>"
    if mode == "urgent":
        header_line = "🚨 <b>체인지레이더 KR · 긴급(P0)</b>"
    header_line += f" · {now.strftime('%Y-%m-%d')} ({WEEKDAY_KO[now.weekday()]}) {now.strftime('%H:%M')}"

    foot_parts = [f"📊 후보 {meta['candidates_total']}건 중 {len(selected)}건 선별"]
    if meta.get("engine_note"):
        foot_parts.append(meta["engine_note"])
    if meta.get("site_url"):
        foot_parts.append(f'아카이브 <a href="{esc_attr(meta["site_url"])}">{esc(meta["site_url"].replace("https://", "").rstrip("/"))}</a>')
    footer = "<i>" + esc(" · ".join(foot_parts)) + "</i>"

    if not selected and mode == "urgent":
        return []  # 긴급은 P0 없으면 무발송(무음)

    blocks: list[str] = []
    if not selected:
        blocks.append("오늘은 기준을 넘는 변경이 없습니다. 후보를 확인했지만 P1~P3 조건에 맞는 항목이 없었습니다.")
    else:
        blocks = [render_item_block(r, rules) for r in selected]
    if reminders:
        blocks.append(render_reminder_block(reminders))

    chunks: list[str] = []
    cur = header_line
    for b in blocks:
        sep = "\n\n"
        if len(cur) + len(sep) + len(b) + len(sep) + len(footer) + 20 > limit and cur != header_line:
            chunks.append(cur + "\n\n" + footer)
            cur = header_line + " <i>(계속)</i>" + sep + b
        else:
            cur = cur + sep + b if cur != header_line else cur + sep + b
    chunks.append(cur + "\n\n" + footer)
    return chunks


def render_digest_markdown(selected: list[dict], meta: dict, rules: dict) -> str:
    now: datetime = meta["now"]
    grades_cfg = rules["grades"]
    sev_ko = grades_cfg.get("severity_ko", {})
    out = [f"# 체인지레이더 KR — {now.strftime('%Y-%m-%d')} ({WEEKDAY_KO[now.weekday()]}) {'긴급' if meta['mode'] == 'urgent' else '다이제스트'}", ""]
    out.append(f"> 후보 {meta['candidates_total']}건 중 {len(selected)}건 선별 · 생성 {now.strftime('%Y-%m-%d %H:%M')} KST"
               + (f" · {meta['engine_note']}" if meta.get("engine_note") else ""))
    out.append("")
    reminders = meta.get("reminders") or []
    if not selected:
        out.append("해당 변경이 없습니다.")
        out.append("")
    for r in selected:
        grade = r.get("grade") or ""
        sev = sev_ko.get(r.get("severity"), r.get("severity"))
        dline = f" · ⏳ {r['deadline']} (D-{r.get('days_left')})" if r.get("deadline") else ""
        out.append(f"## {grade} · {sev} — {r.get('source_name')}{dline}")
        out.append("")
        out.append(f"**{r.get('title_ko')}**")
        out.append("")
        for s in (r.get("summary_kr_3lines") or [])[:3]:
            out.append(f"- {s}")
        out.append(f"- **실무 영향**: {r.get('impact_kr')}")
        out.append(f"- **지금 할 일**: {r.get('action_kr')}")
        out.append(f"- 원문: <{r.get('source_url')}>")
        out.append("")
    if reminders:
        out.extend(_reminder_md_lines(reminders))
    return "\n".join(out).rstrip() + "\n"


ARCHIVE_CSS = """
:root{color-scheme:light dark}
body{font-family:-apple-system,BlinkMacSystemFont,'Apple SD Gothic Neo','Noto Sans KR',sans-serif;max-width:760px;margin:0 auto;padding:24px 16px;line-height:1.6;color:#1a1a1a;background:#fafafa}
@media (prefers-color-scheme:dark){body{color:#e6e6e6;background:#111}a{color:#8ab4f8}.item{background:#1c1c1c;border-color:#333}}
h1{font-size:1.35rem;margin:0 0 4px}
h2{font-size:1.05rem;margin:0 0 6px}
.meta{color:#777;font-size:.86rem;margin:0 0 20px}
.item{background:#fff;border:1px solid #e3e3e3;border-radius:10px;padding:14px 16px;margin:0 0 14px}
.item ul{margin:6px 0 0;padding-left:18px}
.item li{margin:2px 0}
.tag{font-size:.85rem;font-weight:700}
.p0 .tag{color:#d93025}.p1 .tag{color:#e37400}.p2 .tag{color:#b08d00}.p3 .tag{color:#1a73e8}
.dl{font-size:.85rem;color:#c5221f;font-weight:600}
.reminders{background:#fff7e6;border:1px solid #f0d9a8;border-radius:10px;padding:14px 16px;margin:0 0 14px}
.reminders h2{font-size:1rem;margin:0 0 6px}
.reminders ul{margin:6px 0 0;padding-left:18px}
@media (prefers-color-scheme:dark){.reminders{background:#2a2313;border-color:#5a4a1f}}
em{color:#777}
a{color:#1a73e8}
footer{margin-top:24px;color:#888;font-size:.82rem}
"""


def render_archive_html(selected: list[dict], meta: dict, rules: dict) -> str:
    now: datetime = meta["now"]
    grades_cfg = rules["grades"]
    sev_ko = grades_cfg.get("severity_ko", {})
    day = now.strftime("%Y-%m-%d")
    wd = WEEKDAY_KO[now.weekday()]
    title = f"체인지레이더 KR — {day} ({wd})"
    parts = [
        "<!doctype html>", '<html lang="ko"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{esc(title)}</title>",
        f"<style>{ARCHIVE_CSS}</style></head><body><main id=\"digest\">",
        f"<h1>🛰 {esc(title)}</h1>",
        f'<p class="meta">후보 {meta["candidates_total"]}건 중 {len(selected)}건 선별 · 생성 {now.strftime("%Y-%m-%d %H:%M")} KST'
        + (f" · {esc(meta['engine_note'])}" if meta.get("engine_note") else "") + "</p>",
    ]
    if not selected:
        parts.append("<p>해당 변경이 없습니다.</p>")
    for r in selected:
        grade = (r.get("grade") or "").lower()
        sev = sev_ko.get(r.get("severity"), r.get("severity"))
        dl = f' <span class="dl">⏳ {esc(r["deadline"])} (D-{r.get("days_left")})</span>' if r.get("deadline") else ""
        parts.append(f'<article class="item {esc(grade)}">')
        parts.append(f'<div class="tag">{esc((r.get("grade") or "").upper())} · {esc(sev)} — {esc(r.get("source_name"))}{dl}</div>')
        parts.append(f"<h2>{esc(r.get('title_ko'))}</h2><ul>")
        for s in (r.get("summary_kr_3lines") or [])[:3]:
            parts.append(f"<li>{esc(s)}</li>")
        parts.append(f"<li><b>실무 영향</b>: {esc(r.get('impact_kr'))}</li>")
        parts.append(f"<li><b>지금 할 일</b>: {esc(r.get('action_kr'))}</li>")
        parts.append(f'<li>🔗 <a href="{esc_attr(r.get("source_url"))}">원문 · {esc(r.get("source_name"))}</a></li>')
        parts.append("</ul></article>")
    reminders = meta.get("reminders") or []
    if reminders:
        parts.append('<section class="reminders">')
        parts.append(f"<h2>{esc(REMINDER_HEADING_MD)}</h2><ul>")
        for rm in reminders:
            url = str(rm.get("url") or "")
            title = esc(rm.get("title") or "")
            link = f'<a href="{esc_attr(url)}">{title}</a>' if url else title
            from_d = f' <em>(지난 방송 {esc(rm.get("from_date") or "")})</em>' if rm.get("from_date") else ""
            if str(rm.get("kind")) == "deadline":
                parts.append(f'<li>⏰ <b>D-{esc(rm.get("days_left"))}</b> · {esc(rm.get("deadline") or "")} · {link}{from_d}</li>')
            else:
                note = f" — {esc(rm.get('note'))}" if rm.get("note") else ""
                parts.append(f'<li>🔄 <b>내용이 바뀜</b> · {link}{note}{from_d}</li>')
        parts.append("</ul></section>")
    parts.append('<footer>AI 요약입니다. 숫자·모델 ID·날짜는 원문 링크에서 꼭 확인하세요.<br>'
                 '<a href="index.html">아카이브 목록</a> · <a href="feed.xml">RSS</a></footer>')
    parts.append("</main></body></html>")
    return "\n".join(parts)


def rebuild_index_and_feed(docs: Path, site_url: str, now: datetime) -> None:
    """docs/*.html 을 훑어 index.html 과 feed.xml(RSS 2.0)을 다시 만든다."""
    site = (site_url or "").rstrip("/")
    dates = sorted([p.stem for p in docs.glob("????-??-??.html")], reverse=True)
    # archive.html — 예전의 단순 목록 페이지(웹 앱은 index.html이 담당하므로 덮어쓰지 않는다)
    rows = []
    for d in dates:
        rows.append(f'<li><a href="{d}.html">{d}</a></li>')
    index_html = (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>체인지레이더 KR 아카이브</title><style>{ARCHIVE_CSS}</style></head><body><main>"
        "<h1>🛰 체인지레이더 KR 아카이브</h1>"
        '<p class="meta">매일 아침 3분, 이번에 깨지거나 돈이 바뀌는 LLM·에이전트 스택 변경만 한국어로.</p>'
        "<ul>" + "\n".join(rows) + "</ul>"
        '<footer><a href="index.html">팟캐스트 오이지 홈</a> · <a href="feed.xml">RSS 2.0</a></footer></main></body></html>'
    )
    (docs / "archive.html").write_text(index_html, encoding="utf-8")

    # feed.xml (RSS 2.0, 최근 30일)
    def rfc822(d: str) -> str:
        dt = datetime.strptime(d, "%Y-%m-%d").replace(hour=7, minute=30, tzinfo=KST)
        return dt.strftime("%a, %d %b %Y %H:%M:%S %z")

    items_xml = []
    for d in dates[:30]:
        html_file = docs / f"{d}.html"
        try:
            content = html_file.read_text(encoding="utf-8")
            m = re.search(r'<main id="digest">(.*?)</main>', content, flags=re.S)
            desc = (m.group(1) if m else content).replace("]]>", "]]&gt;")
        except Exception:
            desc = ""
        link = f"{site}/{d}.html" if site else f"{d}.html"
        items_xml.append(
            "<item>"
            f"<title>체인지레이더 KR — {d}</title>"
            f"<link>{esc(link)}</link>"
            f'<guid isPermaLink="true">{esc(link)}</guid>'
            f"<pubDate>{rfc822(d)}</pubDate>"
            f"<description><![CDATA[{desc}]]></description>"
            "</item>"
        )
    feed = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel>'
        "<title>체인지레이더 KR</title>"
        f"<link>{esc(site or 'index.html')}</link>"
        "<description>LLM·에이전트 스택 체인지 레이더 (한국어판) — 매일 아침 다이제스트</description>"
        "<language>ko</language>"
        f'<atom:link href="{esc((site or "") + "/feed.xml")}" rel="self" type="application/rss+xml"/>'
        + "".join(items_xml) + "</channel></rss>\n"
    )
    (docs / "feed.xml").write_text(feed, encoding="utf-8")


# ═══════════════════════════════════════════════════════════════════════════
# 같은 날 재실행 병합 — 지연 실행이 이미 나간 다이제스트를 덮어쓰지 않게
# ═══════════════════════════════════════════════════════════════════════════

def _record_is_launch(rec: dict) -> bool:
    return str(rec.get("severity") or "").lower() == "launch"


def _record_disp_key(rec: dict, rules: dict, horizon: int) -> tuple:
    """아카이브 레코드 표시 순서 키: 변경·종료 먼저 → 신규 출시 뒤, 등급 → 마감 임박 → 마감일 → 최신 게시."""
    order = (rules.get("grades") or {}).get("order") or ["P0", "P1", "P2", "P3"]
    rank = {g: i for i, g in enumerate(order)}
    grade = str(rec.get("priority") or rec.get("grade") or "")
    deadline = rec.get("deadline") or None
    days_left = rec.get("days_left")
    try:
        deadline_soon = bool(deadline and days_left is not None and 0 <= int(days_left) <= horizon)
    except Exception:
        deadline_soon = False
    try:
        pub_ord = date.fromisoformat(str(rec.get("published") or "")).toordinal()
    except Exception:
        pub_ord = 0
    try:
        conf = float(rec.get("confidence") or 0)
    except Exception:
        conf = 0.0
    return (1 if _record_is_launch(rec) else 0, rank.get(grade, 9), 1 if deadline_soon else 0,
            deadline or "9999-12-31", -pub_ord, -conf)


def record_to_result(rec: dict) -> dict:
    """docs/data/YYYY-MM-DD.json 레코드 → 렌더러·오디오 생성기가 쓰는 result dict."""
    return {
        "id": str(rec.get("id") or ""),
        "grade": rec.get("priority") or rec.get("grade") or "",
        "severity": rec.get("severity") or "",
        "source_name": rec.get("source") or rec.get("source_name") or "",
        "source_id": rec.get("source_id") or "",
        "vendor": rec.get("vendor") or "",
        "title_ko": rec.get("title") or "",
        "original_title": rec.get("original_title") or "",
        "summary_kr_3lines": list(rec.get("summary") or []),
        "impact_kr": rec.get("why_it_matters") or "",
        "action_kr": rec.get("action") or "",
        "deadline": rec.get("deadline") or None,
        "days_left": rec.get("days_left"),
        "published": rec.get("published") or "",
        "affected": list(rec.get("models") or []),
        "replacement": rec.get("replacement"),
        "action_required": bool(rec.get("action_required")),
        "source_url": rec.get("url") or "",
        "engine": rec.get("engine") or "rule",
        "confidence": rec.get("confidence"),
        "content_hash": rec.get("content_hash") or None,
        "providers": list(rec.get("providers") or []),
        "migration": rec.get("migration") or None,
    }


def _insert_by_key(ordered: list[dict], item: dict, keyfn: Callable[[dict], tuple]) -> None:
    """기존 항목의 상대 순서를 유지한 채 새 항목을 키 순서 자리에 끼워 넣는다."""
    k = keyfn(item)
    for i, cur in enumerate(ordered):
        if keyfn(cur) > k:
            ordered.insert(i, item)
            return
    ordered.append(item)


def merge_day_records(existing: list[dict], new_records: list[dict], rules: dict,
                      horizon: int) -> tuple[list[dict], list[dict]]:
    """기존 레코드 + 이번 실행 레코드를 ID 기준 중복 제거·상한 적용해 병합한다.

    기존 항목의 요약·메타·상대 순서는 그대로 두고 새 항목만 등급 순서 자리에 넣는다.
    변경·종료가 항상 먼저, 신규 출시(launch)는 뒤. 상한은 rules.limits
    (max_digest_items 9 · max_change_items 5 · max_launch_items 4)을 넘지 않는다.
    반환: (병합 목록, 실제로 추가된 새 항목 목록)
    """
    existing_ids = {str(r.get("id") or "") for r in existing}
    fresh: list[dict] = []
    for r in new_records:
        rid = str(r.get("id") or "")
        if not rid or rid in existing_ids:
            continue
        existing_ids.add(rid)
        fresh.append(r)
    if not fresh:
        return list(existing), []

    limits = rules.get("limits") or {}
    max_items = int(limits.get("max_digest_items", 9))
    max_change = int(limits.get("max_change_items", 5))
    max_launch = int(limits.get("max_launch_items", 4))

    change_kept = [r for r in existing if not _record_is_launch(r)][:max_change]
    launch_kept = [r for r in existing if _record_is_launch(r)][:max_launch]
    if len(change_kept) + len(launch_kept) > max_items:
        launch_kept = launch_kept[:max(0, max_items - len(change_kept))]

    keyfn = lambda r: _record_disp_key(r, rules, horizon)  # noqa: E731
    added: list[dict] = []
    for r in sorted(fresh, key=keyfn):
        if len(change_kept) + len(launch_kept) >= max_items:
            log(f"  아카이브 병합: 전체 상한 {max_items}건 도달 — 신규 항목 제외: {str(r.get('title') or '')[:40]}")
            continue
        if _record_is_launch(r):
            if len(launch_kept) >= max_launch:
                log(f"  아카이브 병합: 신규 출시 상한 {max_launch}건 도달 — 제외: {str(r.get('title') or '')[:40]}")
                continue
            _insert_by_key(launch_kept, r, keyfn)
        else:
            if len(change_kept) >= max_change:
                log(f"  아카이브 병합: 변경·종료 상한 {max_change}건 도달 — 제외: {str(r.get('title') or '')[:40]}")
                continue
            _insert_by_key(change_kept, r, keyfn)
        added.append(r)

    return change_kept + launch_kept, added


def _merged_payload_and_meta(prev: dict, merged: list[dict], meta: dict) -> tuple[dict, dict]:
    """기존 하루 JSON 헤더(생성 시각·엔진 등)는 유지하고 항목·건수만 병합 결과로 갱신한다."""
    prev_candidates = int(prev.get("candidates_total") or 0)
    new_candidates = int(meta.get("candidates_total") or 0)
    candidates_total = prev_candidates + new_candidates
    generated_at = prev.get("generated_at") or f"{meta['now'].strftime('%Y-%m-%d %H:%M')} KST"
    engine_note = prev.get("engine_note") if prev.get("engine_note") is not None else meta.get("engine_note", "")
    payload = dict(prev)
    payload["items"] = merged
    payload["reminders"] = meta.get("reminders") or prev.get("reminders") or []
    payload["selected_count"] = len(merged)
    payload["candidates_total"] = candidates_total
    payload["meta"] = (f"후보 {candidates_total}건 중 {len(merged)}건 선별 · 생성 {generated_at}"
                       + (f" · {engine_note}" if engine_note else ""))
    render_meta = dict(meta)
    try:
        render_meta["now"] = datetime.fromisoformat(str(prev.get("generated_at_iso"))).astimezone(KST)
    except Exception:
        pass
    render_meta["mode"] = "digest"
    render_meta["candidates_total"] = candidates_total
    render_meta["engine_note"] = engine_note
    return payload, render_meta


def write_archive(docs: Path, selected: list[dict], meta: dict, rules: dict, site_url: str) -> list[str]:
    docs.mkdir(parents=True, exist_ok=True)
    day = meta["now"].strftime("%Y-%m-%d")
    # 긴급(P0) 스캔은 그날의 다이제스트 아카이브를 건드리지 않는다.
    if str(meta.get("mode") or "digest") == "urgent":
        log("  아카이브: 긴급 모드 — 다이제스트 파일은 건드리지 않음")
        return []
    # 같은 날 기존 다이제스트가 있으면 덮어쓰지 않고 ID 기준 병합한다.
    day_json = docs / "data" / f"{day}.json"
    prev = None
    if archive_data is not None and day_json.exists():
        try:
            prev = json.loads(day_json.read_text(encoding="utf-8"))
        except Exception:
            prev = None
    if isinstance(prev, dict) and prev.get("items") and archive_data is not None:
        new_records = [archive_data.item_to_record(r, day) for r in selected]
        horizon = int((rules.get("window") or {}).get("deadline_horizon_days", 45))
        merged, added = merge_day_records(prev.get("items") or [], new_records, rules, horizon)
        if not added:
            log(f"  아카이브: {day} 기존 {len(prev.get('items') or [])}건 유지 — 새 항목 없음(파일·오디오·HTML 미변경)")
            return []
        payload, render_meta = _merged_payload_and_meta(prev, merged, meta)
        results = [record_to_result(r) for r in merged]
        written = []
        md_path = docs / f"{day}.md"
        md_path.write_text(render_digest_markdown(results, render_meta, rules), encoding="utf-8")
        written.append(str(md_path))
        html_path = docs / f"{day}.html"
        html_path.write_text(render_archive_html(results, render_meta, rules), encoding="utf-8")
        written.append(str(html_path))
        rebuild_index_and_feed(docs, site_url, render_meta["now"])
        written += [str(docs / "archive.html"), str(docs / "feed.xml")]
        try:
            written += archive_data.write_day_payload(docs, payload)
        except Exception as e:
            log(f"  ! data JSON 작성 실패(계속): {e}")
        log(f"  아카이브 병합: {day} 기존 {len(prev.get('items') or [])}건 + 신규 {len(added)}건 → {len(merged)}건")
        return written
    # 새 날짜(또는 기존 파일이 비어 있음) — 기존처럼 처음부터 쓴다.
    written = []
    md_path = docs / f"{day}.md"
    md_path.write_text(render_digest_markdown(selected, meta, rules), encoding="utf-8")
    written.append(str(md_path))
    html_path = docs / f"{day}.html"
    html_path.write_text(render_archive_html(selected, meta, rules), encoding="utf-8")
    written.append(str(html_path))
    rebuild_index_and_feed(docs, site_url, meta["now"])
    written += [str(docs / "archive.html"), str(docs / "feed.xml")]
    # 구조화 아카이브 JSON (docs/data/YYYY-MM-DD.json · docs/data/index.json)
    if archive_data is not None:
        try:
            written += archive_data.write_daily_data(docs, selected, meta)
        except Exception as e:
            log(f"  ! data JSON 작성 실패(계속): {e}")
    return written


# ═══════════════════════════════════════════════════════════════════════════
# Telegram 발송
# ═══════════════════════════════════════════════════════════════════════════

def telegram_send(token: str, chat_id: str, text: str, timeout: int = 30) -> tuple[bool, str]:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    try:
        r = requests.post(url, json=payload, timeout=timeout)
    except requests.RequestException as e:
        return False, f"요청 실패: {e}"
    if r.status_code == 429:
        try:
            retry_after = int(r.json().get("parameters", {}).get("retry_after", 5))
        except Exception:
            retry_after = 5
        time.sleep(min(max(retry_after, 1), 30))
        try:
            r = requests.post(url, json=payload, timeout=timeout)
        except requests.RequestException as e:
            return False, f"재시도 실패: {e}"
    try:
        data = r.json()
    except Exception:
        return False, f"HTTP {r.status_code}: {r.text[:200]}"
    if r.status_code == 200 and data.get("ok") is True:
        return True, "ok"
    return False, f"HTTP {r.status_code}: {str(data)[:300]}"


# ═══════════════════════════════════════════════════════════════════════════
# ntfy 발송 (https://ntfy.sh — 가입 없음, 폰 ntfy 앱에서 주제 구독)
# ═══════════════════════════════════════════════════════════════════════════

def ntfy_chunks(text: str, limit_bytes: int = 3500) -> list[str]:
    """ntfy 메시지 한도(4 KiB)에 맞춰 항목 단위로 나누고, 너무 큰 항목은 줄 단위로 자른다."""
    def size(s: str) -> int:
        return len(s.encode("utf-8"))
    if size(text) <= limit_bytes:
        return [text]
    item_head = re.compile(r"^\S{1,3}\s?P[0-3]\b")
    blocks: list[list[str]] = []
    cur: list[str] = []
    for line in text.split("\n"):
        if item_head.match(line) and cur:
            blocks.append(cur)
            cur = [line]
        else:
            cur.append(line)
    if cur:
        blocks.append(cur)
    out: list[str] = []
    buf = ""
    for b in blocks:
        cand = "\n".join(b)
        if size(cand) > limit_bytes:
            if buf:
                out.append(buf)
                buf = ""
            part = ""
            for line in b:
                c2 = line if not part else part + "\n" + line
                if size(c2) > limit_bytes and part:
                    out.append(part)
                    part = line
                else:
                    part = c2
            if part:
                out.append(part)
            continue
        joined = cand if not buf else buf + "\n" + cand
        if size(joined) > limit_bytes and buf:
            out.append(buf)
            buf = cand
        else:
            buf = joined
    if buf:
        out.append(buf)
    return out


def ntfy_send(server: str, topic: str, title: str, message: str, priority: int = 3,
              click: str | None = None, timeout: int = 30) -> tuple[bool, str]:
    base = (server or "https://ntfy.sh").rstrip("/")
    payload = {"topic": topic, "title": title, "message": message, "priority": priority,
               "tags": ["satellite"]}
    if click:
        payload["click"] = click
    try:
        r = requests.post(f"{base}/", json=payload, timeout=timeout)
    except requests.RequestException as e:
        return False, f"요청 실패: {e}"
    if 200 <= r.status_code < 300:
        try:
            data = r.json()
            if data.get("id"):
                return True, str(data.get("id"))
        except Exception:
            pass
        return True, "ok"
    return False, f"HTTP {r.status_code}: {r.text[:200]}"


# ═══════════════════════════════════════════════════════════════════════════
# state/seen.json
# ═══════════════════════════════════════════════════════════════════════════

def load_seen(path: Path) -> dict:
    if not path.exists():
        return {"version": 1, "updated_at": None, "items": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"version": 1, "updated_at": None, "items": {}}
        data.setdefault("items", {})
        return data
    except Exception:
        return {"version": 1, "updated_at": None, "items": {}}


def save_seen(path: Path, seen: dict, now: datetime, new_ids: list[str], ttl_days: int) -> None:
    items: dict = dict(seen.get("items") or {})
    ts = now.isoformat(timespec="seconds")
    for i in new_ids:
        items[i] = {"seen_at": ts}
    cutoff = now - timedelta(days=ttl_days)
    for k in list(items):
        try:
            t = datetime.fromisoformat(items[k].get("seen_at"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=KST)
        except Exception:
            del items[k]
            continue
        if t < cutoff:
            del items[k]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "updated_at": ts, "items": items},
                               ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ═══════════════════════════════════════════════════════════════════════════
# 미리보기 저장 · 통계 출력
# ═══════════════════════════════════════════════════════════════════════════

PREVIEW_CSS = """
body{font-family:-apple-system,BlinkMacSystemFont,'Apple SD Gothic Neo','Noto Sans KR',sans-serif;background:#0e1621;color:#e9edf2;margin:0;padding:24px 14px;line-height:1.55}
main{max-width:560px;margin:0 auto}
h1{font-size:1.1rem;margin:0 0 4px}
.meta{color:#8b9bb0;font-size:.82rem;margin:0 0 18px}
.tg-bubble{background:#182533;border-radius:12px;padding:12px 14px;margin:0 0 14px;font-size:.92rem;white-space:pre-wrap;word-break:break-word}
.tg-bubble b{color:#fff}
.tg-bubble a{color:#64b5ef;text-decoration:none}
.tg-bubble code{background:#0e1621;border-radius:4px;padding:0 4px;font-size:.88em}
details{margin-top:18px;color:#8b9bb0;font-size:.8rem}
pre{white-space:pre-wrap;word-break:break-word;background:#0b1118;border-radius:8px;padding:10px;color:#c9d6e3}
"""


def render_preview_html(messages: list[str], meta: dict) -> str:
    """dry-run/백테스트용 — Telegram 말풍선처럼 렌더되는 완결 HTML 문서(원문 HTML 소스 포함)."""
    title = f"Telegram 미리보기 — {meta.get('mode')} · {str(meta.get('now'))[:16].replace('T', ' ')}"
    esc_meta = esc(f"mode={meta.get('mode')} · now={meta.get('now')} · dry_run={meta.get('dry_run')} · "
                   f"backtest_days={meta.get('backtest_days')} · window={meta.get('window_days')}일 · "
                   f"후보 {meta.get('candidates_total')}건 중 {meta.get('selected_total')}건 선별 · "
                   f"{meta.get('engine_note') or ''}")
    parts = ["<!doctype html>", '<html lang="ko"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             f"<title>{esc(title)}</title><style>{PREVIEW_CSS}</style></head><body><main>",
             f"<h1>🛰 체인지레이더 KR · Telegram 발송 미리보기</h1>",
             f'<p class="meta">{esc_meta}</p>']
    if messages:
        for m in messages:
            parts.append(f'<div class="tg-bubble">{m}</div>')
        raw = "\n\n<!-- ===== 다음 메시지 ===== -->\n\n".join(messages)
        parts.append("<details><summary>Telegram sendMessage.text 로 나가는 원문 HTML 보기</summary>"
                     f"<pre>{esc(raw)}</pre></details>")
    else:
        parts.append('<div class="tg-bubble">(발송할 메시지 없음 — 무발송)</div>')
    parts.append("</main></body></html>")
    return "\n".join(parts)


def write_preview(out_dir: Path, payload: dict, messages: list[str], digest_md: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "preview.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "stats.json").write_text(json.dumps(
        {"generated_at": payload["meta"]["now"], "mode": payload["meta"]["mode"],
         "backtest_days": payload["meta"]["backtest_days"], "window_days": payload["meta"]["window_days"],
         "sources": payload["sources"]}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "telegram_preview.html").write_text(render_preview_html(messages, payload["meta"]), encoding="utf-8")
    (out_dir / "telegram_preview.txt").write_text(
        "\n\n===== 다음 메시지 =====\n\n".join(telegram_plain(m) for m in messages) if messages else "(발송할 메시지 없음 — 무발송)",
        encoding="utf-8")
    (out_dir / "digest_preview.md").write_text(digest_md, encoding="utf-8")


def print_stats_table(stats: list[dict], title: str) -> None:
    print()
    print(title)
    hdr = f"{'source':28} {'http':>5} {'parsed':>6} {'3d':>4} {'14d':>4} {'dlsoon':>6} {'pass':>5} {'noise':>5} {'weak':>5} {'low':>4}  note"
    print(hdr)
    print("-" * len(hdr))
    for s in stats:
        note = s.get("error") or s.get("warning") or ""
        print(f"{s['id']:28} {str(s.get('http_status')):>5} {s['parsed']:>6} {s['recent_3d']:>4} {s['recent_14d']:>4} "
              f"{s['deadline_soon']:>6} {s['rule_passed']:>5} {s['rule_noise']:>5} {s['rule_weak']:>5} "
              f"{s['rule_below_threshold']:>4}  {note}")
    print()


# ═══════════════════════════════════════════════════════════════════════════
# 메인 파이프라인
# ═══════════════════════════════════════════════════════════════════════════

def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="체인지레이더 KR — LLM·에이전트 스택 체인지 레이더 (한국어판) MVP")
    p.add_argument("--mode", choices=["digest", "urgent"], default="digest",
                   help="digest(평일 07:43 다이제스트) | urgent(평일 12:43 P0만, 없으면 무발송)")
    p.add_argument("--dry-run", action="store_true", help="발송·state·docs 갱신 없이 미리보기만")
    p.add_argument("--backtest-days", type=int, default=0,
                   help="N일 전 항목까지 재처리하는 라이브 백테스트(기본 0=실시간). seen 무시·state 미갱신")
    p.add_argument("--out-preview", default=None, help="미리보기 파일을 저장할 디렉터리")
    p.add_argument("--config-dir", default=str(Path(__file__).resolve().parent),
                   help="sources.yaml·rules.yaml·prompt.md·state/ 가 있는 디렉터리(기본: run.py 위치)")
    p.add_argument("--now", default=None, help="(테스트용) 현재 시각을 ISO 형식으로 고정")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    config_dir = Path(args.config_dir).resolve()
    mode = args.mode
    backtest_days = max(0, int(args.backtest_days))
    dry_run = bool(args.dry_run) or backtest_days > 0
    now = datetime.fromisoformat(args.now).astimezone(KST) if args.now else now_kst()
    today = now.date()

    sources_doc, rules, sources, prompt_text = load_config(config_dir)
    enabled_sources = [s for s in sources if s.enabled]
    window_cfg = rules.get("window", {}) or {}
    limits = rules.get("limits", {}) or {}
    horizon = int(window_cfg.get("deadline_horizon_days", 45))
    window_days = backtest_days if backtest_days > 0 else int(window_cfg.get("live_lookback_days", 2))
    cutoff_date = today - timedelta(days=window_days)
    future_tol = int(window_cfg.get("future_tolerance_days", 1))

    log(f"체인지레이더 KR 시작 · mode={mode} · dry_run={dry_run} · backtest_days={backtest_days} · "
        f"window={window_days}일({cutoff_date}~{today}) · sources={len(enabled_sources)}개 · now={now.isoformat()}")

    # ① 수집
    log("① 수집")
    items, stats = collect(enabled_sources, sources_doc)
    stat_by_id = {s["id"]: s for s in stats}
    items_by_id = {it.id: it for it in items}

    # ② 기간·마감일 주석 + per-source 카운트
    for it in items:
        d = it.pub_kst_date()
        it.extra["_recent_3d"] = bool(d and (today - timedelta(days=3)) <= d <= today + timedelta(days=future_tol))
        it.extra["_recent_14d"] = bool(d and (today - timedelta(days=14)) <= d <= today + timedelta(days=future_tol))
        sd = (it.extra or {}).get("shutdown_date")
        dl = None
        if sd:
            try:
                dl = (date.fromisoformat(sd) - today).days
            except ValueError:
                dl = None
        it.extra["_days_left"] = dl
        kind = (it.extra or {}).get("kind")
        it.extra["_deadline_soon"] = bool(dl is not None and 0 <= dl <= horizon and
                                          kind in ("model_deprecation", "feature_deprecation", "parameter_deprecation"))

    for s in stats:
        sid = s["id"]
        src_items = [it for it in items if it.source_id == sid]
        s["recent_3d"] = sum(1 for it in src_items if it.extra.get("_recent_3d"))
        s["recent_14d"] = sum(1 for it in src_items if it.extra.get("_recent_14d"))
        s["deadline_soon"] = sum(1 for it in src_items if it.extra.get("_deadline_soon"))
        s["sample_parsed"] = [
            {"published": (it.pub_kst_date().isoformat() if it.pub_kst_date() else None), "title": it.title[:140],
             "deadline": (it.extra or {}).get("shutdown_date")}
            for it in src_items[:3]
        ]

    if not any(s["http_status"] == 200 and not s["error"] for s in stats):
        log("모든 소스 수집 실패 — 중단")
        print_stats_table(stats, "=== 소스 상태 ===")
        return 4

    # ③ 중복 제거(state/seen.json) — 실시간 실행에서만
    seen_path = config_dir / "state" / "seen.json"
    seen = load_seen(seen_path)
    seen_ids = set((seen.get("items") or {}).keys())
    ttl_days = int(window_cfg.get("seen_ttl_days", 90))

    # ④ 규칙 필터
    log("② 규칙 필터")
    eval_map: dict[str, dict] = {}       # id -> rule eval
    results: list[dict] = []              # evaluated candidates (passed + dropped) — preview 용
    cand_results: list[dict] = []         # passed candidates (rule-based result objects)

    for it in items:
        d = it.pub_kst_date()
        in_window = bool(d and cutoff_date <= d <= today + timedelta(days=future_tol))
        deadline_soon = bool(it.extra.get("_deadline_soon"))
        if not in_window and not deadline_soon:
            continue
        if backtest_days == 0 and it.id in seen_ids:
            continue
        ev = evaluate_rules(it, rules, today)
        ev["in_window"] = in_window
        ev["deadline_soon"] = ev["deadline_soon"] or deadline_soon
        eval_map[it.id] = ev
        st = stat_by_id.get(it.source_id)
        if st is not None:
            if ev["passed"]:
                st["rule_passed"] += 1
            elif ev["status"] == "noise":
                st["rule_noise"] += 1
            elif ev["status"] == "weak_only":
                st["rule_weak"] += 1
            elif ev["status"] == "below_threshold":
                st["rule_below_threshold"] += 1
        res = build_rule_result(it, ev, rules, today)
        res["passed"] = ev["passed"]
        res["in_window"] = in_window
        res["rule_status"] = ev["status"]
        res["rule_reason"] = ev["reason"]
        results.append(res)
        if ev["passed"]:
            cand_results.append(res)

    for s in stats:
        s["candidates"] = sum(1 for r in cand_results if r["source_id"] == s["id"])
        s["sample_passed"] = [{"id": r["id"], "title": r["original_title"][:140], "grade": r["grade"]}
                              for r in cand_results if r["source_id"] == s["id"]][:4]

    # 후보 상한(점수 → 최신순)
    max_cands = int(limits.get("max_candidates_per_run", 25))
    cand_results.sort(key=lambda r: (-float(r.get("rule", {}).get("score", 0)), -_pub_ord(r), r["id"]))
    if len(cand_results) > max_cands:
        log(f"  후보 {len(cand_results)}건 → 상한 {max_cands}건으로 컷")
        for r in cand_results[max_cands:]:
            r["passed"] = False
            r["rule_status"] = "over_candidate_cap"
        cand_results = cand_results[:max_cands]
    log(f"  평가 대상 {len(results)}건 · 규칙 통과 후보 {len(cand_results)}건")

    # ⑤ LLM 분류(키 있을 때만) — 실패 배치는 규칙 결과 유지
    llm = LLMClassifier(rules, prompt_text)
    engine_note = ""
    llm_used = "none"
    llm_errors: list[str] = []
    if cand_results and llm.available():
        log(f"③ LLM 분류 (provider={'gemini' if llm.gemini_key else 'groq'})")
        batch_size = int(limits.get("llm_batch_size", 4))
        max_body = int(limits.get("max_body_chars_llm_groq" if llm.prefer_groq() else "max_body_chars_llm", 1200))
        ok_batches = 0
        for i in range(0, len(cand_results), batch_size):
            batch = cand_results[i:i + batch_size]
            payload = build_llm_payload(batch, items_by_id, max_body)
            outs, prov = llm.classify_batch(payload)
            if not outs:
                llm_errors.append(prov or "unknown")
                log(f"  ! LLM 배치 실패 — 규칙 프리뷰 유지: {prov}")
                if llm.calls >= llm.max_calls:
                    break
                continue
            ok_batches += 1
            by_id = {str(o.get("id")): o for o in outs}
            for r in batch:
                raw = by_id.get(r["id"])
                if raw is None:
                    continue
                raw = dict(raw)
                raw["_provider"] = prov
                try:
                    merged = apply_llm_output(r, raw, rules, today)
                    r.update(merged)
                    r["passed"] = not r.get("is_noise") and bool(r.get("grade"))
                except Exception as e:
                    log(f"  ! LLM 출력 검증 실패({r['id']}): {e} — 규칙 프리뷰 유지")
        if ok_batches:
            llm_used = llm.provider_used
        log(f"  LLM 호출 {llm.calls}회 · 성공 배치 {ok_batches} · provider={llm_used}")
    elif cand_results:
        log("③ LLM 키 미설정 — 규칙 필터 기반 구조화 프리뷰로 진행")

    if llm_used == "gemini":
        engine_note = "Gemini Flash-Lite 요약"
    elif llm_used == "groq":
        engine_note = "Groq 요약"
    else:
        engine_note = "규칙 필터 프리뷰(LLM 키 없음)"

    # ⑥ 선별
    selected = select_digest(results, rules, mode)
    selected_ids = {r["id"] for r in selected}
    for r in results:
        r["selected"] = r["id"] in selected_ids
    log(f"④ 선별: {len(selected)}건 " + ", ".join(f"{r['grade']}:{r['title_ko'][:40]}" for r in selected))

    # ⑥-2 리마인드 — 오늘 선별이 적으면 지난 방송의 마감·바뀐 소식을 다시 챙긴다(digest만)
    reminders: list[dict] = []
    if mode != "urgent":
        try:
            reminders = compute_reminders(today, selected, items_by_id, config_dir / "docs", rules, mode=mode)
        except Exception as e:
            log(f"  ! 리마인드 계산 실패(계속): {e}")
            reminders = []
        if reminders:
            log(f"  리마인드 {len(reminders)}건: " + ", ".join(
                (f"D-{r.get('days_left')}" if r.get("kind") == "deadline" else "바뀜") +
                f":{str(r.get('title') or '')[:32]}" for r in reminders))

    # ⑦ 메시지 · 아카이브
    site_url = os.environ.get("SITE_URL", "").strip()
    meta = {
        "now": now, "mode": mode, "dry_run": dry_run, "backtest_days": backtest_days,
        "window_days": window_days, "cutoff": cutoff_date.isoformat(),
        "candidates_total": len(cand_results), "selected_total": len(selected),
        "engine_note": engine_note, "llm_used": llm_used, "llm_calls": llm.calls,
        "llm_errors": llm_errors[:5], "site_url": site_url, "today": today.isoformat(),
        "reminders": reminders,
    }
    messages = build_telegram_messages(selected, meta, rules)
    digest_md = render_digest_markdown(selected, meta, rules)

    # ⑧ 출력
    print_stats_table(stats, f"=== 소스별 백테스트 통계 (기준일 {today} KST · window={window_days}일 · cutoff={cutoff_date}) ===")
    if cand_results:
        print("=== 규칙 통과 후보 ===")
        for r in sorted(cand_results, key=lambda x: (x.get("grade") or "Z", x.get("deadline") or "9999", x["id"])):
            dl = f" D-{r.get('days_left')}" if r.get("deadline") else ""
            print(f"  [{r.get('grade')}] {r.get('source_id'):26} {r.get('severity'):8} {r.get('title_ko')[:70]}{dl}")
        print()
    print("=== Telegram 미리보기 (HTML) ===")
    print("\n\n<!-- ===== 다음 메시지 ===== -->\n\n".join(messages) if messages else "(발송할 메시지 없음 — 무발송)")
    print()

    if args.out_preview:
        payload = {
            "meta": {**{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in meta.items()}},
            "sources": stats,
            "candidates": [r for r in results if r.get("passed")],
            "dropped": [
                {"id": r["id"], "source_id": r["source_id"], "title": r["original_title"][:120],
                 "published": r.get("published"), "status": r.get("rule_status"), "reason": r.get("rule_reason"),
                 "categories": (r.get("rule") or {}).get("categories"), "score": (r.get("rule") or {}).get("score")}
                for r in results if not r.get("passed")
            ],
            "digest": selected,
            "reminders": reminders,
            "messages_html": messages,
            "messages_plain": [telegram_plain(m) for m in messages],
        }
        write_preview(Path(args.out_preview), payload, messages, digest_md)
        log(f"미리보기 저장: {Path(args.out_preview).resolve()}")

    # ⑨ 발송(실시간 + not dry-run + 자격증명 있을 때만) — ntfy 우선, 없으면 Telegram
    ntfy_topic = os.environ.get("NTFY_TOPIC", "").strip()
    ntfy_server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").strip() or "https://ntfy.sh"
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    admin_chat = os.environ.get("TELEGRAM_ADMIN_CHAT_ID", "").strip()
    channel = "ntfy" if ntfy_topic else ("telegram" if (token and chat_id) else "")
    sent_ok = False
    send_failed = False
    send_attempted = False
    missing_creds = False

    if dry_run:
        log("⑤ 발송 건너뜀 (dry-run/backtest — state·docs 갱신 없음)")
    elif not messages:
        log("⑤ 발송할 메시지 없음 (긴급 P0 0건 → 무발송) — state 갱신 없음")
    elif not channel:
        missing_creds = True
        log("⑤ NTFY_TOPIC(또는 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) 미설정 — 발송 건너뜀(미리보기만 출력). state 갱신 없음")
    elif channel == "ntfy":
        send_attempted = True
        all_ok = True
        priority = 5 if (mode == "urgent" or any(r.get("grade") == "P0" for r in selected)) else 3
        title = f"🛰 체인지레이더 KR · {now.strftime('%m/%d')} ({WEEKDAY_KO[now.weekday()]}) " + (
            "긴급(P0)" if mode == "urgent" else "다이제스트")
        chunks: list[str] = []
        for msg in messages:
            chunks += ntfy_chunks(telegram_plain(msg))
        total = len(chunks)
        for idx, chunk in enumerate(chunks):
            t = title if total == 1 else f"{title} ({idx + 1}/{total})"
            ok, info = ntfy_send(ntfy_server, ntfy_topic, t, chunk, priority=priority,
                                 click=(site_url or None))
            if ok:
                log(f"⑤ ntfy 발송 성공 ({idx + 1}/{total}, {len(chunk.encode('utf-8'))} bytes, id={info})")
            else:
                all_ok = False
                send_failed = True
                log(f"⑤ ntfy 발송 실패 ({idx + 1}/{total}): {info}")
                break
            if idx + 1 < total:
                time.sleep(0.6)
        sent_ok = all_ok
        if not all_ok and admin_chat and token:
            telegram_send(token, admin_chat, f"⚠️ 체인지레이더 KR ntfy 발송 실패 · mode={mode} · {now.isoformat()}\n"
                                             f"state 는 갱신하지 않았습니다. 다음 실행에서 재시도됩니다.")
    else:
        send_attempted = True
        all_ok = True
        for idx, msg in enumerate(messages):
            ok, info = telegram_send(token, chat_id, msg)
            if ok:
                log(f"⑤ Telegram 발송 성공 ({idx + 1}/{len(messages)}, {len(msg)}자)")
            else:
                all_ok = False
                send_failed = True
                log(f"⑤ Telegram 발송 실패 ({idx + 1}/{len(messages)}): {info}")
                break
            if idx + 1 < len(messages):
                time.sleep(1.1)  # 같은 채팅 1 msg/초 제한
        sent_ok = all_ok
        if not all_ok and admin_chat:
            telegram_send(token, admin_chat, f"⚠️ 체인지레이더 KR 발송 실패 · mode={mode} · {now.isoformat()}\n"
                                             f"state 는 갱신하지 않았습니다. 다음 실행에서 재시도됩니다.")

    # ⑩ 성공 시에만 state·docs 갱신
    if sent_ok:
        if mode == "urgent":
            new_ids = [r["id"] for r in selected]
        else:
            new_ids = [r["id"] for r in results if r.get("in_window")] + [r["id"] for r in selected]
        new_ids = sorted(set(new_ids))
        save_seen(seen_path, seen, now, new_ids, ttl_days)
        log(f"⑥ state/seen.json 갱신: +{len(new_ids)}건")
        docs_dir = config_dir / "docs"
        if mode == "urgent":
            # 긴급 스캔은 P0 알림만 — 그날의 다이제스트 아카이브/오디오는 건드리지 않는다.
            log("⑥ 긴급 모드 — 다이제스트 아카이브·오디오는 갱신하지 않음")
        else:
            written = write_archive(docs_dir, selected, meta, rules, site_url)
            if not written:
                log("⑥ 아카이브: 새 항목 없음 — 기존 아카이브·오디오 유지")
            else:
                log(f"⑥ 아카이브 갱신: {', '.join(Path(w).name for w in written)}")
                # 오디오는 병합된 전체 목록으로 생성한다(첫 실행은 이번 선별 목록 그대로).
                audio_selected = selected
                try:
                    if archive_data is not None:
                        day_doc = json.loads((docs_dir / "data" / f"{now.strftime('%Y-%m-%d')}.json")
                                             .read_text(encoding="utf-8"))
                        if isinstance(day_doc, dict) and day_doc.get("items"):
                            audio_selected = [record_to_result(r) for r in day_doc["items"]]
                except Exception as e:
                    log(f"  ! 병합 아카이브 재로드 실패 — 이번 선별 목록으로 오디오 진행: {e}")
                # 2인 팟캐스트 오디오(실패해도 다이제스트·알림은 이미 끝났으므로 치명적이지 않음 · 기존 오디오 유지)
                if audio_gen is not None:
                    try:
                        audio_meta = audio_gen.generate_daily_audio(docs_dir, audio_selected, meta, log=log)
                        if audio_meta and archive_data is not None:
                            archive_data.set_audio_meta(docs_dir, now.strftime("%Y-%m-%d"), audio_meta)
                    except Exception as e:
                        log(f"  ! 오디오 생성 실패(기존 오디오 유지 · 다이제스트는 정상 갱신됨): {e}")

    # 종료 코드
    if send_failed:
        return 1
    if missing_creds:
        return 3   # 실발송 모드인데 발송 자격증명이 없음 — Actions 에서 눈에 띄게 실패
    if len(messages) > 0 and not dry_run and channel and not sent_ok:
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception:
        traceback.print_exc()
        sys.exit(2)
