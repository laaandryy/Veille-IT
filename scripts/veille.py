#!/usr/bin/env python3
from __future__ import annotations

import csv
import gzip
import html
import http.client
import math
import threading
import json
import os
import re
import sys
from fnmatch import fnmatch
import unicodedata
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "technologies.csv"
SOURCES_PATH = ROOT / "scripts" / "sources.json"
TEMPLATE_PATH = ROOT / "scripts" / "template.html"
OUT_DIR = Path(os.environ.get("VEILLE_OUT_DIR") or ROOT)
DATA_PATH = OUT_DIR / "data" / "veille.json"
OUT_PATH = OUT_DIR / "index.html"
VERSION_PATH = OUT_DIR / "data" / "version.json"

NOW = datetime.now(timezone.utc)
NEWS_WINDOW_DAYS = 30
MAX_NEWS = 6
MAX_RELEASES = 3
HISTORY_DAYS = 120
CVE_WINDOW_DAYS = 30
MAX_CVES = 5
UA = "veille-bot/1.0 (+https://github.com/laaandryy/Veille)"
TIMEOUT = 20
FETCH_RETRIES = 2
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
MAX_RETRY_WAIT = 30


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _retry_wait(retry_after: str | None, attempt: int) -> float:
    if retry_after:
        try:
            return min(MAX_RETRY_WAIT, max(1.0, float(retry_after)))
        except ValueError:
            d = parse_date(retry_after)
            if d:
                return min(MAX_RETRY_WAIT, max(1.0, (d - datetime.now(timezone.utc)).total_seconds()))
    return min(MAX_RETRY_WAIT, 2.0 * (attempt + 1))


def fetch(url: str, headers: dict | None = None, retries: int = FETCH_RETRIES) -> bytes:
    hdrs = {"User-Agent": UA, "Accept-Encoding": "gzip", **(headers or {})}
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                body = resp.read()
                if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                    body = gzip.decompress(body)
                return body
        except urllib.error.HTTPError as e:
            if e.code not in RETRY_STATUS or attempt >= retries:
                raise
            wait = _retry_wait(e.headers.get("Retry-After") if e.headers else None, attempt)
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, OSError):
            if attempt >= retries:
                raise
            wait = _retry_wait(None, attempt)
        time.sleep(wait)
    raise RuntimeError(f"échec de récupération : {url}")


class Health:

    def __init__(self):
        self.lock = threading.Lock()
        self.entries: dict[str, dict] = {}

    def record(self, kind: str, name: str, ok: bool, items: int = 0, error: str | None = None,
               fallback: bool = False) -> None:
        with self.lock:
            e = self.entries.setdefault(f"{kind}:{name}", {"kind": kind, "name": name, "ok": 0, "errors": 0,
                                                            "items": 0, "last_error": None, "fallback": False})
            e["ok" if ok else "errors"] += 1
            e["items"] += items
            if error:
                e["last_error"] = clean_text(error, 160)
            e["fallback"] = e["fallback"] or fallback

    def summary(self) -> dict:
        with self.lock:
            entries = sorted(self.entries.values(), key=lambda e: (e["kind"], e["name"].lower()))
        failing = [e for e in entries if e["errors"] and not e["ok"]]
        return {"checked": len(entries), "failing": len(failing),
                "degraded": sum(1 for e in entries if e["errors"] and e["ok"]),
                "sources": entries}


HEALTH = Health()


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        d = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        d = None
    if d is None:
        try:
            d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def iso(d: datetime | None) -> str | None:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ") if d else None


def clean_text(s: str | None, limit: int = 220) -> str:
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(re.sub(r"\s+", " ", s)).strip()
    return s if len(s) <= limit else s[: limit - 1].rsplit(" ", 1)[0] + "…"


def read_technologies() -> list[dict]:
    raw = CSV_PATH.read_bytes().decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(raw.splitlines(), delimiter=";"))
    techs, by_key = [], {}
    for row in rows[1:]:
        row = [c.strip() for c in row]
        if not row or not row[0]:
            continue
        if "," in row[0] and not any(row[1:]):
            row = [c.strip() for c in row[0].split(",")]
        name = row[0]
        info = row[1] if len(row) > 1 else ""
        installed = row[2] if len(row) > 2 else ""
        if not installed and info and not info.startswith("http") and is_latest(info):
            info, installed = "", info
        key = tech_key(name)
        if key in by_key:
            t = by_key[key]
            t["info"] = t["info"] or info
            t["installed"] = t["installed"] or installed
            log(f"  doublon ignoré dans le CSV : {name} (déjà suivi sous « {t['name']} »)")
            continue
        by_key[key] = {"name": name, "info": info, "installed": installed}
        techs.append(by_key[key])
    return techs


LATEST_WORDS = {"latest", "lastest", "last", "derniere", "dernière", "derniere version", "dernière version",
                "current", "stable", "a jour", "à jour"}


def is_latest(s: str | None) -> bool:
    return (s or "").strip().lower() in LATEST_WORDS


def tech_key(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", s)


def load_sources() -> tuple[dict, dict]:
    data = json.loads(SOURCES_PATH.read_text(encoding="utf-8"))
    sources = {}
    for k, v in data.items():
        if k.startswith("_"):
            continue
        for alias in [k, *v.get("aliases", [])]:
            sources[tech_key(alias)] = v
    return sources, data.get("_filtres", {})


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return " " + re.sub(r"[^a-z0-9.+]+", " ", s).strip() + " "


TRACKING_PARAM_RE = re.compile(
    r"^(utm_\w*|fbclid|gclid|dclid|msclkid|mc_cid|mc_eid|igshid|yclid|_hsenc|_hsmi|mkt_tok|ref|ref_src|"
    r"referrer|source|cmpid|xtor|at_\w+|oc|ncid|ocid|spm|share|sharing|from|rss|feed|guccounter)$", re.I)


def clean_url(url: str) -> str:
    try:
        p = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return url
    if not p.netloc:
        return url
    query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
             if not TRACKING_PARAM_RE.match(k)]
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(query), ""))


def url_key(url: str) -> str:
    try:
        p = urllib.parse.urlsplit(clean_url(url))
    except ValueError:
        return url or ""
    if not p.netloc:
        return url or ""
    host = p.netloc.lower().split("@")[-1].split(":")[0].removeprefix("www.")
    path = re.sub(r"/(amp|amp\.html|index\.html?)$", "", p.path) or "/"
    path = path.rstrip("/") or "/"
    query = "&".join(sorted(p.query.split("&"))) if p.query else ""
    return f"{host}{path}" + (f"?{query}" if query else "")


def source_key(name: str | None) -> str:
    s = (name or "").strip().lower().removeprefix("www.")
    if re.fullmatch(r"[\w-]+(\.[\w-]+)*\.[a-z]{2,}", s):
        s = s.rsplit(".", 1)[0]
    return tech_key(s)


def title_key(title: str) -> str:
    return re.sub(r"\W+", "", re.sub(r"\s+[-–|]\s+[^-–|]{2,40}$", "", title or "").lower())[:80]


class TermMatcher:

    def __init__(self, terms: list[str]):
        self.terms = [t for t in (norm(x).strip() for x in terms) if t]
        parts = []
        for t in self.terms:
            tail = r"(?:s|x)?(?= )" if t[-1].isalnum() else ""
            parts.append(r"(?<= )" + re.escape(t) + tail)
        self.re = re.compile("|".join(parts)) if parts else None
        self.strong = [t for t in self.terms if " " in t or "." in t or "+" in t]

    def search(self, text: str) -> bool:
        return bool(self.re and self.re.search(norm(text)))

    def count(self, text: str) -> int:
        return len(self.re.findall(norm(text))) if self.re else 0

    def strong_in(self, text: str) -> bool:
        txt = norm(text)
        return any(f" {t}" in txt for t in self.strong)

    def __bool__(self) -> bool:
        return bool(self.terms)


def context_re(words: list[str] | None) -> re.Pattern | None:
    words = [norm(w).strip() for w in words or [] if norm(w).strip()]
    return re.compile("|".join(r"(?<= )" + re.escape(w) for w in words)) if words else None


class NewsFilter:

    def __init__(self, cfg: dict):
        self.title_re = re.compile("|".join(cfg.get("titres_exclus", [])) or r"(?!x)x", re.I)
        self.sources = [norm(x) for x in cfg.get("sources_exclues", [])]
        self.lock = threading.Lock()
        self.dropped = 0
        self.reasons: dict[str, int] = {}

    def source_banned(self, item: dict) -> bool:
        src = norm(item.get("source") or "") + norm(urllib.parse.urlparse(item["url"]).netloc)
        return any(b in src for b in self.sources)

    def ok(self, item: dict, matcher: TermMatcher, context: re.Pattern | None = None,
           extra: re.Pattern | None = None) -> bool:
        title = item["title"]
        if self.title_re.search(title):
            return self.drop("titre exclu")
        if extra and extra.search(title):
            return self.drop("exclusion propre à la technologie")
        if self.source_banned(item):
            return self.drop("source exclue")
        if item.get("official"):
            return True
        text = f"{title} {item.get('summary') or ''}"
        in_title = matcher.search(title) if matcher else True
        if not in_title and (not item.get("reference") or not matcher.search(text)):
            return self.drop("technologie absente")
        if context and not matcher.strong_in(title) and not context.search(norm(text)):
            return self.drop("hors contexte")
        item["in_title"] = in_title
        return True

    def drop(self, reason: str) -> bool:
        self.drop_many(reason, 1)
        return False

    def drop_many(self, reason: str, count: int) -> None:
        if count <= 0:
            return
        with self.lock:
            self.dropped += count
            self.reasons[reason] = self.reasons.get(reason, 0) + count


NEWS_FILTER: NewsFilter | None = None
NEWS_FILTER_CFG: dict = {}
REFERENCE_ITEMS: list[dict] = []

REFERENCE_CACHE_MAX = 60


def fetch_references(refs: list[dict], cache: dict | None = None) -> tuple[list[dict], dict]:
    out = []
    cutoff = NOW - timedelta(days=NEWS_WINDOW_DAYS)
    seen: set[str] = set()
    cache = cache or {}
    new_cache: dict[str, list[dict]] = {}
    for ref in refs:
        got, fresh, error = [], 0, None
        for page in range(1, int(ref.get("pages", 1)) + 1):
            url = ref["url"] if page == 1 else f"{ref['url']}{'&' if '?' in ref['url'] else '?'}paged={page}"
            try:
                items = parse_feed(fetch(url), ref["name"])
            except Exception as e:
                log(f"  ! référence {ref['name']} ({url}): {e}")
                if page == 1:
                    error = str(e)
                break
            for i in items:
                d = parse_date(i["date"])
                k = url_key(i["url"])
                if (d and d < cutoff) or k in seen:
                    continue
                seen.add(k)
                i.update(url=clean_url(i["url"]), source=ref["name"], reference=True, ref_kind=ref.get("kind", "it"))
                got.append(i)
                fresh += 1
            if not items:
                break
        fallback = False
        if error and cache.get(ref["name"]):
            for i in cache[ref["name"]]:
                d = parse_date(i.get("date"))
                k = url_key(i["url"])
                if (d and d < cutoff) or k in seen:
                    continue
                seen.add(k)
                got.append(dict(i))
            fallback = bool(got)
            log(f"  référence {ref['name']} : injoignable, {len(got)} articles repris du passage précédent")
        else:
            log(f"  référence {ref['name']} : {fresh} articles")
        HEALTH.record("référence", ref["name"], error is None, len(got), error, fallback)
        out += got
        new_cache[ref["name"]] = sorted(got, key=lambda x: x["date"] or "", reverse=True)[:REFERENCE_CACHE_MAX]
    return out, new_cache


TUTORIAL_RE = re.compile(
    r"\b(comment (?:installer|configurer|faire|connaître|utiliser|activer|désactiver|savoir)|how to|tuto\w*|"
    r"guide (?:pas à pas|complet|ultime|du débutant)|step[- ]by[- ]step|beginner'?s guide|pas à pas)\b", re.I)
SEC_RE = re.compile(
    r"\b(cve-\d{4}|faille\w*|vuln\w*|exploit\w*|zero[- ]?day|0[- ]?day|ransomware|rançongiciel\w*|breach\w*|"
    r"fuite\w*|compromi\w*|malware|maliciel|backdoor|porte dérobée|piratage|piraté\w*|hack(?:ed|ers?)|"
    r"cyberattaque\w*|attaque\w*|attacks?|advisory|bulletin|alerte|correctif de sécurité|security (?:update|patch|fix)|"
    r"mise à jour de sécurité|rce|élévation de privilèges|privilege escalation|injection)\b", re.I)
EOL_RE = re.compile(
    r"\b(fin de (?:support|vie)|end[- ]of[- ](?:life|support)|eol|deprecat\w*|obsolète\w*|abandon\w*|"
    r"discontinu\w*|retir\w+|sunset\w*)\b", re.I)
REL_RE = re.compile(
    r"\b(releases?d?|sortie|sort|disponible|available|launch\w*|lance\w*|mise à jour|update[sd]?|upgrade\w*|"
    r"nouveaut\w*|changelog|lts|version \d[\w.]*|v?\d+\.\d+(?:\.\d+)*)\b", re.I)
CLICKBAIT_RE = re.compile(
    r"(\?\s*$|\b(you need to know|ce qu'il faut savoir|tout savoir|everything (?:we know|you need)|should you|"
    r"faut-il|must[- ]have|incroyable|amazing|shocking|won't believe|game[- ]changer|révolution\w*|"
    r"secret\w*|astuces?|tips?|tricks?|hacks? (?:for|pour))\b)", re.I)

RELEVANCE_DEFAULTS = {
    "seuil": 25,
    "officiel": 30,
    "reference": 15,
    "source_fiable": 10,
    "source_faible": -10,
    "titre": 25,
    "resume_seul": -5,
    "securite": 20,
    "fin_de_vie": 15,
    "version": 12,
    "signaux_max": 25,
    "recent_3j": 10,
    "recent_10j": 5,
    "racoleur": -10,
    "tutoriel": -10,
    "titre_court": -5,
    "par_source_en_plus": 5,
    "couverture_max": 15,
}


class Relevance:

    def __init__(self, cfg: dict | None = None):
        cfg = cfg or {}
        self.w = {**RELEVANCE_DEFAULTS, **{k: v for k, v in (cfg.get("poids") or {}).items() if k in RELEVANCE_DEFAULTS}}
        if "seuil" in cfg:
            self.w["seuil"] = cfg["seuil"]
        self.trusted = {source_key(x) for x in cfg.get("sources_fiables", [])}
        self.weak = {source_key(x) for x in cfg.get("sources_faibles", [])}

    def _src(self, n: dict) -> set[str]:
        host = urllib.parse.urlparse(n.get("url") or "").netloc
        return {source_key(n.get("source")), source_key(host)} - {""}

    def base(self, n: dict) -> tuple[int, list[str]]:
        w, why, sc = self.w, [], 0
        if n.get("official"):
            sc += w["officiel"]; why.append("source officielle")
        elif n.get("reference"):
            sc += w["reference"]; why.append("site de référence")
        srcs = self._src(n)
        if n.get("official") or n.get("reference"):
            pass
        elif srcs & self.trusted:
            sc += w["source_fiable"]; why.append("média reconnu")
        elif srcs & self.weak:
            sc += w["source_faible"]; why.append("source peu fiable")
        if n.get("official") or n.get("in_title", True):
            sc += w["titre"]
        else:
            sc += w["resume_seul"]; why.append("cité seulement dans le résumé")
        title = n["title"]
        text = f"{title} {n.get('summary') or ''}"
        signals = 0
        if SEC_RE.search(text):
            signals += w["securite"]; why.append("sécurité")
        if EOL_RE.search(title):
            signals += w["fin_de_vie"]; why.append("fin de vie")
        if REL_RE.search(title):
            signals += w["version"]; why.append("version")
        sc += min(signals, w["signaux_max"])
        d = parse_date(n.get("date"))
        if d and NOW - d < timedelta(days=3):
            sc += w["recent_3j"]
        elif d and NOW - d < timedelta(days=10):
            sc += w["recent_10j"]
        if CLICKBAIT_RE.search(title):
            sc += w["racoleur"]; why.append("titre racoleur")
        if TUTORIAL_RE.search(title):
            sc += w["tutoriel"]; why.append("tutoriel")
        if len(re.findall(r"\w+", title)) < 4:
            sc += w["titre_court"]
        return sc, why

    def score(self, n: dict) -> int:
        sc, why = self.base(n)
        others = {source_key(a.get("source")) for a in n.get("also", [])} - {source_key(n.get("source")), ""}
        if others:
            sc += min(self.w["couverture_max"], self.w["par_source_en_plus"] * len(others))
            why.append(f"{len(others) + 1} sources")
        n["relevance"] = max(0, min(100, sc))
        n["relevance_why"] = why
        return n["relevance"]

    def keep(self, n: dict) -> bool:
        return bool(n.get("official")) or n.get("relevance", 0) >= self.w["seuil"]


RELEVANCE = Relevance()


def score_news(n: dict) -> int:
    return n["relevance"] if "relevance" in n else RELEVANCE.base(n)[0]


_GENERIC = set("""
le la les un une des du de d l et ou en au aux a à sur pour par avec sans dans ce cet cette ces son sa ses
leur leurs qui que quoi dont est sont plus moins tres tout tous toute votre vos notre nos vous nous il elle
the an and or of to in on at for by with from into over your our its is are be has have can how what why
new now just more this that these those you we it will not all out up
nouvea nouvel nouvelle mise jour update updated releas sortie dispon availa versio securi linux
patch fix fixes corrig correc faille vulner flaw secu critiq critic alert warnin avis
apres after avant before deja already encore still selon according
""".split())
_NUM_RE = re.compile(r"\b(?:cve-\d{4}-\d+|\d+(?:\.\d+)+|\d{3,})\b", re.I)


def _story(n: dict, ignore: set[str]) -> dict:
    title = re.sub(r"\s+[-–|]\s+[^-–|]{2,40}$", "", n["title"])
    txt = norm(title)
    nums = {x.lower() for x in _NUM_RE.findall(txt) if not re.fullmatch(r"(19|20)\d\d", x)}
    words = {w[:6] for w in re.findall(r"[a-z][a-z0-9+]{2,}", txt)}
    words -= ignore
    grams = {txt[i:i + 4] for i in range(len(txt) - 3)}
    return {"nums": nums, "all": words, "key": words - _GENERIC, "grams": grams, "lang": n.get("lang"),
            "date": parse_date(n.get("date")), "source": source_key(n.get("source"))}


def _idf(fps: list[dict]) -> dict[str, float]:
    df: dict[str, int] = {}
    for f in fps:
        for w in f["key"]:
            df[w] = df.get(w, 0) + 1
    n = len(fps) or 1
    return {w: math.log(1 + n / c) for w, c in df.items()}


def story_similarity(a: dict, b: dict, idf: dict[str, float] | None = None) -> float:
    gap = abs(a["date"] - b["date"]) if a["date"] and b["date"] else timedelta(days=3)
    if gap > timedelta(days=21):
        return 0.0
    same_source = bool(a["source"]) and a["source"] == b["source"]
    if same_source and a["lang"] == b["lang"]:
        return 0.0
    cves_a = {x for x in a["nums"] if x.startswith("cve")}
    cves_b = {x for x in b["nums"] if x.startswith("cve")}
    if cves_a and cves_b:
        return 1.0 if cves_a & cves_b else 0.0
    vers_a, vers_b = a["nums"] - cves_a, b["nums"] - cves_b
    if vers_a & vers_b and gap <= timedelta(days=7):
        return 0.9
    if vers_a and vers_b:
        return 0.0
    idf = idf or {}
    common, union = a["key"] & b["key"], a["key"] | b["key"]
    weight = sum(idf.get(w, 1.0) for w in common)
    total = sum(idf.get(w, 1.0) for w in union) or 1.0
    words = weight / total
    grams_union = a["grams"] | b["grams"]
    chars = len(a["grams"] & b["grams"]) / len(grams_union) if grams_union else 0.0
    sim = max(words, chars)
    if len(common) >= 3 and gap <= timedelta(days=14):
        sim = max(sim, 0.6)
    if same_source and len(common) >= 2 and gap <= timedelta(days=2):
        sim = max(sim, 0.6)
    if gap > timedelta(days=7):
        sim *= 0.7
    return sim


SAME_STORY_THRESHOLD = 0.45


def same_story(a: dict, b: dict, idf: dict[str, float] | None = None) -> bool:
    return story_similarity(a, b, idf) >= SAME_STORY_THRESHOLD


def group_stories(items: list[dict], ignore_terms: list[str]) -> list[dict]:
    ignore = {w[:6] for t in ignore_terms for w in norm(t).split()}
    ranked = sorted(items, key=lambda x: (score_news(x), x["date"] or ""), reverse=True)
    fps = [_story(n, ignore) for n in ranked]
    idf = _idf(fps)
    clusters: list[tuple[int, dict]] = []
    for i, n in enumerate(ranked):
        best, best_sim = None, 0.0
        for head_idx, head in clusters:
            if n.get("official") and head.get("official"):
                continue
            sim = story_similarity(fps[i], fps[head_idx], idf)
            if sim > best_sim:
                best, best_sim = head, sim
        if best is not None and best_sim >= SAME_STORY_THRESHOLD:
            also = best.setdefault("also", [])
            if all(url_key(a["url"]) != url_key(n["url"]) for a in also):
                also.append({"source": n.get("source"), "url": n["url"]})
            for extra in n.get("also", []):
                if all(url_key(a["url"]) != url_key(extra["url"]) for a in also):
                    also.append(extra)
        else:
            clusters.append((i, n))
    return [head for _, head in clusters]


FR_RE = re.compile(r"(\.fr\b|\bfrance\b|\bfrench\b)", re.I)


def _ransomlook(cfg: dict) -> list[dict]:
    try:
        data = json.loads(fetch(cfg.get("api", "https://www.ransomlook.io/api/recent")))
    except Exception as e:
        log(f"  ! ransomlook: {e}")
        return []
    posts = []
    for p in data if isinstance(data, list) else []:
        if p.get("private"):
            continue
        d = parse_date((p.get("discovered") or "").replace(" ", "T").split(".")[0] + "Z")
        link = p.get("link") or ""
        if link.startswith("/"):
            link = "https://www.ransomlook.io" + link
        title = clean_text(p.get("post_title"), 120)
        posts.append({
            "title": title, "group": p.get("group_name"), "date": iso(d), "country": None, "sector": None,
            "url": link or f"https://www.ransomlook.io/group/{urllib.parse.quote(p.get('group_name') or '')}",
            "france": bool(FR_RE.search(title)), "source": "RansomLook",
        })
    log(f"  ransomlook : {len(posts)} revendications")
    return posts


def _ransomware_live(cfg: dict) -> list[dict]:
    try:
        data = json.loads(fetch(cfg.get("api", "https://api.ransomware.live/v2/recentvictims")))
    except Exception as e:
        log(f"  ! ransomware.live: {e}")
        return []
    posts = []
    for p in data if isinstance(data, list) else []:
        raw = (p.get("discovered") or p.get("attackdate") or "").replace(" ", "T")
        d = parse_date(re.sub(r"\.\d+", "", raw)) if raw else None
        title = clean_text(p.get("victim") or p.get("domain"), 120)
        country = (p.get("country") or "").upper() or None
        posts.append({
            "title": title, "group": p.get("group"), "date": iso(d), "country": country,
            "sector": p.get("activity") or None, "domain": p.get("domain"),
            "url": p.get("url") or "https://www.ransomware.live",
            "france": country == "FR" or bool(FR_RE.search(f"{title} {p.get('domain') or ''}")),
            "source": "ransomware.live",
        })
    log(f"  ransomware.live : {len(posts)} revendications")
    return posts


def fetch_ransomware(cfg: dict) -> dict:
    if not cfg:
        return {}
    live = _ransomware_live(cfg.get("ransomware_live", {})) if cfg.get("ransomware_live", True) else []
    look = _ransomlook(cfg)
    seen, posts = set(), []
    for p in live + look:
        group = (p["group"] or "").lower()
        name = re.sub(r"^(https?://)?(www\.)?", "", (p["title"] or "").lower())
        name = re.sub(r"\.(com|net|org|fr|de|it|es|co\.uk|uk|io|eu|us|ca|au|br|in)(/.*)?$", "", name)
        keys = {(re.sub(r"[^a-z0-9]", "", name)[:40], group)}
        for dom in (p.get("domain"), p["title"]):
            if dom and re.fullmatch(r"(https?://)?[\w.-]+\.[a-z]{2,}/?", dom.strip().lower()):
                keys.add((re.sub(r"^(https?://)?(www\.)?", "", dom.strip().lower()).rstrip("/"), group))
        if keys & seen:
            continue
        seen |= keys
        posts.append(p)
    if not posts:
        return {}
    posts.sort(key=lambda x: x["date"] or "", reverse=True)
    week = [p for p in posts if (d := parse_date(p["date"])) and NOW - d < timedelta(days=7)]
    groups: dict[str, int] = {}
    for p in week:
        g = (p["group"] or "?").lower()
        groups[g] = groups.get(g, 0) + 1
    top = sorted(groups.items(), key=lambda kv: -kv[1])[:8]
    france = [p for p in posts if p["france"]]
    sectors: dict[str, int] = {}
    for p in france:
        if p.get("sector"):
            sectors[p["sector"]] = sectors.get(p["sector"], 0) + 1
    log(f"  rançongiciels : {len(posts)} revendications fusionnées, {len(week)} sur 7 jours, {len(france)} en France")
    capped = len(week) == len(posts) and len(posts) >= 100
    return {"posts": posts[: int(cfg.get("max", 30))], "week_total": len(week), "week_capped": capped,
            "sample": len(week), "groups": [{"name": g, "count": c} for g, c in top],
            "france": france[:12], "france_sectors": sorted(sectors.items(), key=lambda kv: -kv[1])[:5],
            "sources": sorted({p["source"] for p in posts})}


def github_repo_from(url: str) -> str | None:
    m = re.match(r"https?://github\.com/([^/\s]+)/([^/\s#?]+)", url or "")
    return f"{m.group(1)}/{m.group(2).removesuffix('.git')}" if m else None


PRERELEASE_RE = re.compile(r"\b(nightly|beta|alpha|dev|preview|canary|rc\d*|snapshot|insider)\b|-rc\.?\d", re.I)


def gh_releases(repo: str) -> tuple[list[dict], dict | None]:
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    releases: list[dict] = []
    try:
        data = json.loads(fetch(f"https://api.github.com/repos/{repo}/releases?per_page=30", headers))
        for r in data:
            if r.get("draft") or r.get("prerelease") or PRERELEASE_RE.search(
                    f"{r.get('name') or ''} {r.get('tag_name') or ''}"):
                continue
            releases.append({
                "version": r.get("name") or r.get("tag_name"),
                "tag": r.get("tag_name"),
                "date": iso(parse_date(r.get("published_at"))),
                "url": r.get("html_url"),
            })
            if len(releases) >= MAX_RELEASES:
                break
        if not releases:
            tags = json.loads(fetch(f"https://api.github.com/repos/{repo}/tags?per_page=3", headers))
            releases = [{"version": t["name"], "tag": t["name"], "date": None,
                         "url": f"https://github.com/{repo}/releases/tag/{urllib.parse.quote(t['name'])}"}
                        for t in tags[:MAX_RELEASES]]
    except Exception as e:
        log(f"  ! releases {repo}: {e}")
    repo_meta = None
    try:
        meta = json.loads(fetch(f"https://api.github.com/repos/{repo}", headers))
        repo_meta = {"stars": meta.get("stargazers_count"), "pushed": meta.get("pushed_at"),
                     "url": meta.get("html_url"), "description": meta.get("description")}
    except Exception as e:
        log(f"  ! repo {repo}: {e}")
    return releases, repo_meta


def kernel_releases() -> list[dict]:
    try:
        data = json.loads(fetch("https://www.kernel.org/releases.json"))
    except Exception as e:
        log(f"  ! kernel.org: {e}")
        return []
    out = []
    for r in data.get("releases", []):
        if r.get("moniker") not in ("mainline", "stable", "longterm"):
            continue
        ts = (r.get("released") or {}).get("timestamp")
        out.append({
            "version": f"{r['version']} ({r['moniker']})",
            "tag": r["version"],
            "date": iso(datetime.fromtimestamp(ts, timezone.utc)) if ts else None,
            "url": r.get("changelog") or "https://www.kernel.org",
        })
    out.sort(key=lambda x: x["date"] or "", reverse=True)
    return out[:MAX_RELEASES]


_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_XML_ENTITY_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)([a-zA-Z][a-zA-Z0-9]*;)?")


def _xml_root(data: bytes) -> ET.Element:
    data = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        pass
    head = data[:200].decode("ascii", "ignore")
    m = re.search(r"encoding=[\"']([\w.-]+)", head)
    try:
        text = data.decode(m.group(1) if m else "utf-8", errors="replace")
    except LookupError:
        text = data.decode("utf-8", errors="replace")
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)
    start = text.find("<")
    text = _XML_CTRL_RE.sub("", text[start:] if start > 0 else text)

    def entity(mo: re.Match) -> str:
        if mo.group(1):
            ch = html.unescape("&" + mo.group(1))
            return ch if not ch.startswith("&") else "&amp;" + mo.group(1)
        return "&amp;"
    return ET.fromstring(_XML_ENTITY_RE.sub(entity, text))


def parse_feed(xml_bytes: bytes, source_label: str | None = None) -> list[dict]:
    items = []
    root = _xml_root(xml_bytes)
    ns_atom = "{http://www.w3.org/2005/Atom}"
    for it in root.iter():
        tag = it.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        def get(*names, _it=it):
            for name in names:
                for c in _it:
                    if c.tag.split("}")[-1] == name:
                        return c
            return None
        title_el = get("title")
        title = clean_text(title_el.text if title_el is not None else "", 200)
        link = None
        link_el = get("link")
        if link_el is not None:
            link = link_el.get("href") or (link_el.text or "").strip()
        if tag == "entry":
            for l in it.findall(f"{ns_atom}link"):
                if l.get("rel", "alternate") == "alternate":
                    link = l.get("href")
                    break
        if not link:
            guid = get("guid", "id")
            if guid is not None and (guid.text or "").strip().startswith("http"):
                link = guid.text.strip()
        date_el = get("pubDate", "published", "updated", "date", "issued", "modified")
        desc_el = get("description", "summary", "content", "encoded")
        src_el = get("source")
        source = (src_el.text.strip() if src_el is not None and src_el.text else None) or source_label
        if title and source and tag == "item" and title.endswith(f" - {source}"):
            title = title[: -len(f" - {source}")]
        if not title or not link:
            continue
        items.append({
            "title": title,
            "url": link,
            "date": iso(parse_date(date_el.text if date_el is not None else None)),
            "source": source,
            "summary": "" if "news.google.com" in link else clean_text(desc_el.text if desc_el is not None else ""),
        })
    return items


def official_feed(url: str) -> list[dict] | None:
    host = urllib.parse.urlparse(url).netloc.removeprefix("www.")
    try:
        items = [dict(i, official=True, url=clean_url(i["url"])) for i in parse_feed(fetch(url), host)]
    except Exception as e:
        log(f"  ! flux {url}: {e}")
        HEALTH.record("flux officiel", url, False, error=str(e))
        return None
    HEALTH.record("flux officiel", url, True, len(items))
    return items


def google_news(query: str, lang: str, negative: str = "") -> list[dict] | None:
    params = {"fr": "hl=fr&gl=FR&ceid=FR:fr", "en": "hl=en-US&gl=US&ceid=US:en"}[lang]
    q = " ".join(x for x in (query, negative, "when:30d") if x)
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&{params}"
    try:
        items = [dict(i, lang=lang, url=clean_url(i["url"])) for i in parse_feed(fetch(url))]
    except Exception as e:
        log(f"  ! news {lang} '{query}': {e}")
        HEALTH.record("Google Actualités", lang, False, error=str(e))
        return None
    HEALTH.record("Google Actualités", lang, True, len(items))
    return items


def eol_cycles(product: str) -> list[dict]:
    def as_eol(v):
        return v if isinstance(v, (bool, str)) or v is None else None
    try:
        data = json.loads(fetch(f"https://endoflife.date/api/v1/products/{product}"))
        out = []
        for r in (data.get("result") or {}).get("releases", []):
            latest = r.get("latest") or {}
            eol = r.get("eolFrom") or r.get("isEol")
            out.append({"cycle": str(r.get("name")), "codename": r.get("codename"),
                        "release": r.get("releaseDate"), "eol": as_eol(eol),
                        "lts": bool(r.get("isLts")), "latest": latest.get("name"),
                        "latest_date": latest.get("date"), "link": latest.get("link")})
        if out:
            return out
    except Exception as e:
        log(f"  ! endoflife v1 {product}: {e}")
    try:
        data = json.loads(fetch(f"https://endoflife.date/api/{product}.json"))
        return [{"cycle": str(r.get("cycle")), "codename": r.get("codename"), "release": r.get("releaseDate"), "eol": as_eol(r.get("eol")),
                 "lts": bool(r.get("lts")), "latest": r.get("latest"),
                 "latest_date": r.get("latestReleaseDate"), "link": r.get("link")} for r in data]
    except Exception as e:
        log(f"  ! endoflife {product}: {e}")
        return []


def eol_status(cycle: dict) -> tuple[bool, str | None]:
    eol = cycle.get("eol")
    if isinstance(eol, str):
        d = parse_date(eol + "T00:00:00Z") if len(eol) == 10 else parse_date(eol)
        return (bool(d and d <= NOW), eol[:10])
    return (bool(eol), None)


CODENAMES = {
    "buster": "10", "bullseye": "11", "bookworm": "12", "trixie": "13", "forky": "14", "duke": "15",
    "focal": "20.04", "jammy": "22.04", "noble": "24.04", "plucky": "25.04", "questing": "25.10",
    "resolute": "26.04",
}


def eol_by_codename(cycles: list[dict], text: str) -> dict | None:
    word = (text or "").strip().lower()
    if not word:
        return None
    for c in cycles:
        if (c.get("codename") or "").lower().split(" ")[0] == word.split(" ")[0]:
            return c
    cycle = CODENAMES.get(word.split(" ")[0])
    return next((c for c in cycles if c["cycle"] == cycle), None)


def eol_match(cycles: list[dict], installed: tuple | None) -> dict | None:
    if not installed:
        return None
    best = None
    for c in cycles:
        cv = parse_version(c["cycle"])
        if cv and installed[: len(cv)] == cv and (best is None or len(cv) > len(parse_version(best["cycle"]))):
            best = c
    return best


def parse_version(s: str | None) -> tuple[int, ...] | None:
    m = re.search(r"\d+(?:\.\d+)*", s or "")
    return tuple(int(x) for x in m.group(0).split(".")) if m else None


def vcmp(a: tuple, b: tuple) -> int:
    n = max(len(a), len(b))
    a, b = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
    return (a > b) - (a < b)


def cpe_affects(match: dict, version: tuple) -> bool:
    exact = match["criteria"].split(":")[5]
    if exact not in ("*", "-"):
        v = parse_version(exact)
        return bool(v) and vcmp(version, v) == 0
    bounds = (("versionStartIncluding", lambda c: c >= 0), ("versionStartExcluding", lambda c: c > 0),
              ("versionEndIncluding", lambda c: c <= 0), ("versionEndExcluding", lambda c: c < 0))
    for key, ok in bounds:
        if match.get(key):
            b = parse_version(match[key])
            if b and not ok(vcmp(version, b)):
                return False
    return True


def cpe_check(cve: dict, patterns: list[str], installed: tuple | None) -> tuple[str, bool | None]:
    matches = [m for conf in cve.get("configurations", []) for node in conf.get("nodes", [])
               for m in node.get("cpeMatch", []) if m.get("vulnerable")]
    if not matches:
        return "pending", None
    mine = []
    for m in matches:
        parts = m.get("criteria", "").split(":")
        if len(parts) > 5 and any(fnmatch(f"{parts[3]}:{parts[4]}", p) for p in patterns):
            mine.append(m)
    if not mine:
        return "other", None
    if not installed:
        return "confirmed", None
    return "confirmed", any(cpe_affects(m, installed) for m in mine)


def nvd_cves(keyword: str, patterns: list[str] | None = None, installed: str = "") -> list[dict] | None:
    start = (NOW - timedelta(days=CVE_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    end = NOW.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    params = urllib.parse.urlencode({
        "keywordSearch": keyword, "keywordExactMatch": "",
        "pubStartDate": start, "pubEndDate": end, "resultsPerPage": 2000,
        "noRejected": "",
    }).replace("keywordExactMatch=&", "keywordExactMatch&").replace("&noRejected=", "&noRejected")
    url = f"https://services.nvd.nist.gov/rest/json/cves/2.0?{params}"
    headers = {"apiKey": os.environ["NVD_API_KEY"]} if os.environ.get("NVD_API_KEY") else {}
    data = None
    for attempt in range(3):
        try:
            data = json.loads(fetch(url, headers, retries=0))
            break
        except Exception as e:
            log(f"  ! nvd '{keyword}' (essai {attempt + 1}): {e}")
            time.sleep(12 * (attempt + 1))
    if data is None:
        return None
    out = []
    for v in data.get("vulnerabilities", []):
        c = v.get("cve", {})
        if c.get("vulnStatus") == "Rejected":
            continue
        desc = next((d["value"] for d in c.get("descriptions", []) if d.get("lang") == "en"), "")
        sev, score = None, None
        metrics = c.get("metrics", {})
        for k in ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30", "cvssMetricV2"):
            if metrics.get(k):
                m = metrics[k][0]
                cd = m.get("cvssData", {})
                score = cd.get("baseScore")
                sev = cd.get("baseSeverity") or m.get("baseSeverity")
                break
        status, affects = ("keyword", None)
        if patterns:
            status, affects = cpe_check(c, patterns, parse_version(installed) if installed else None)
            if status == "other":
                continue
        out.append({
            "status": status,
            "affects": affects,
            "id": c.get("id"),
            "url": f"https://nvd.nist.gov/vuln/detail/{c.get('id')}",
            "date": iso(parse_date(c.get("published"))),
            "severity": (sev or "").upper() or None,
            "score": score,
            "exploited": bool(c.get("cisaExploitAdd")),
            "summary": clean_text(desc, 260),
        })
    out.sort(key=lambda x: x["date"] or "", reverse=True)
    for c in out:
        d = parse_date(c["date"])
        c["new"] = bool(d and NOW - d < timedelta(hours=48))
    return out


CVEORG_MAX_PER_TECH = 150


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9*]+", "_", (s or "").lower()).strip("_")


def _le_wild(v: tuple, bound: str) -> bool:
    if bound.strip() == "*":
        return True
    if bound.endswith("*"):
        p = parse_version(bound)
        return bool(p) and v[: len(p)] <= p
    b = parse_version(bound)
    return bool(b) and vcmp(v, b) <= 0


def cna_affects(entry: dict, installed: tuple) -> bool | None:
    hits = []
    for ver in entry.get("versions", []):
        if ver.get("versionType") == "git":
            continue
        start = parse_version(ver.get("version")) if ver.get("version") not in (None, "*", "n/a") else (0,)
        if start is None:
            continue
        lt, le = ver.get("lessThan"), ver.get("lessThanOrEqual")
        if lt or le:
            inside = vcmp(installed, start) >= 0
            if le:
                inside = inside and _le_wild(installed, le)
            if lt and lt.strip() != "*":
                if lt.endswith("*"):
                    inside = inside and _le_wild(installed, lt)
                else:
                    b = parse_version(lt)
                    inside = inside and bool(b) and vcmp(installed, b) < 0
        else:
            inside = vcmp(installed, start) == 0
        if inside:
            hits.append(ver.get("status"))
    if "unaffected" in hits:
        return False
    if "affected" in hits:
        return True
    default = entry.get("defaultStatus")
    return True if default == "affected" else False if default == "unaffected" else None


def cveorg_check(cve_id: str, patterns: list[str], name: str, installed: tuple | None):
    try:
        rec = json.loads(fetch(f"https://cveawg.mitre.org/api/cve/{cve_id}"))
    except Exception as e:
        log(f"  ! cve.org {cve_id}: {e}")
        return None
    cont = rec.get("containers", {})
    entries = list(cont.get("cna", {}).get("affected", []))
    for adp in cont.get("adp", []):
        entries += adp.get("affected", [])
    entries = [e for e in entries if e.get("product") or e.get("vendor")]
    if not entries:
        return ("pending", None)
    key = _slug(name)
    mine = [e for e in entries
            if any(fnmatch(f"{_slug(e.get('vendor'))}:{_slug(e.get('product'))}", p) for p in patterns)
            or (key and key in _slug(e.get("product")))]
    if not mine:
        return ("other", None)
    if not installed:
        return ("cna", None)
    verdicts = [cna_affects(e, installed) for e in mine]
    return ("cna", True if True in verdicts else False if False in verdicts else None)


KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
KEV_WINDOW_DAYS = 90
EPSS_URL = "https://api.first.org/data/v1/epss"


def fetch_kev() -> list[dict]:
    try:
        data = json.loads(fetch(KEV_URL))
    except Exception as e:
        log(f"  ! CISA KEV: {e}")
        return []
    out = []
    for v in data.get("vulnerabilities", []):
        out.append({
            "id": v.get("cveID"), "vendor": v.get("vendorProject"), "product": v.get("product"),
            "name": v.get("vulnerabilityName"), "summary": clean_text(v.get("shortDescription"), 240),
            "added": v.get("dateAdded"), "due": v.get("dueDate"),
            "ransomware": (v.get("knownRansomwareCampaignUse") or "").lower() == "known",
            "url": f"https://nvd.nist.gov/vuln/detail/{v.get('cveID')}",
        })
    out.sort(key=lambda x: x["added"] or "", reverse=True)
    log(f"  CISA KEV : {len(out)} vulnérabilités au catalogue")
    return out


def kev_for(kev: list[dict], matcher: TermMatcher) -> list[dict]:
    limit = (NOW - timedelta(days=KEV_WINDOW_DAYS)).strftime("%Y-%m-%d")
    out = []
    for k in kev:
        if (k["added"] or "") < limit:
            break
        if matcher.search(f"{k['vendor']} {k['product']} {k['name']} {k['summary']}"):
            out.append(k)
    return out


def fetch_epss(ids: list[str]) -> dict[str, dict]:
    scores: dict[str, dict] = {}
    ids = sorted({i for i in ids if i})
    for start in range(0, len(ids), 80):
        chunk = ids[start:start + 80]
        try:
            data = json.loads(fetch(f"{EPSS_URL}?cve={','.join(chunk)}"))
        except Exception as e:
            log(f"  ! EPSS: {e}")
            continue
        for d in data.get("data", []):
            try:
                scores[d["cve"]] = {"epss": float(d["epss"]), "percentile": float(d["percentile"])}
            except (KeyError, TypeError, ValueError):
                pass
    log(f"  EPSS : {len(scores)}/{len(ids)} scores")
    return scores


def enrich_exploitation(results: list[dict], kev: list[dict], sources: dict, threats: dict) -> None:
    kev_ids = {k["id"] for k in kev}
    for r in results:
        cfg = sources.get(tech_key(r["name"]), {})
        r["kev"] = kev_for(kev, TermMatcher(cfg.get("match", [r["name"]])))[:5]
        for c in r["cves"]:
            if c["id"] in kev_ids:
                c["exploited"] = True
    ids = [c["id"] for r in results for c in r["cves"]] + [k["id"] for r in results for k in r["kev"]]
    ids += [k["id"] for k in kev[:15]]
    scores = fetch_epss(ids)
    for r in results:
        for c in r["cves"] + r["kev"]:
            if c["id"] in scores:
                c.update(scores[c["id"]])
    tracked = {k["id"]: r["name"] for r in results for k in r["kev"]}
    threats["kev"] = [dict(k, **scores.get(k["id"], {}), tech=tracked.get(k["id"])) for k in kev[:15]]


def collect_cves(results: list[dict], sources: dict, previous: dict) -> None:
    prev = {r["name"]: r.get("cves", []) for r in previous.get("results", [])}
    pause = 0.8 if os.environ.get("NVD_API_KEY") else 6.5
    for i, r in enumerate(results):
        cfg = sources.get(tech_key(r["name"]), {})
        keyword = cfg.get("cve", r["name"])
        if not keyword:
            r["cves"], r["cve_total"] = [], 0
            continue
        if i:
            time.sleep(pause)
        found = nvd_cves(keyword, cfg.get("cpe"), r.get("effective_version") or "")
        if found and cfg.get("cpe"):
            pending = [c for c in found if c["status"] == "pending"][:CVEORG_MAX_PER_TECH]
            iv = parse_version(r.get("effective_version") or "")
            with ThreadPoolExecutor(max_workers=8) as pool:
                checks = list(pool.map(lambda c: cveorg_check(c["id"], cfg["cpe"], r["name"], iv), pending))
            for c, res in zip(pending, checks):
                if res:
                    c["status"], c["affects"] = res
            found = [c for c in found if c["status"] != "other"]
        if found is None:
            r["cves"] = prev.get(r["name"], [])
            r["cve_total"] = len(r["cves"])
            r["cve_stale"] = True
        else:
            mine = [c for c in found if c.get("affects")]
            rest = [c for c in found if not c.get("affects")]
            r["cves"] = sorted(mine[:MAX_CVES] + rest[: max(0, MAX_CVES - len(mine))],
                               key=lambda c: c["date"] or "", reverse=True)
            r["cve_total"] = len(found)
            r["cves_affecting"] = len(mine)
            r["cves_pending"] = sum(1 for c in found if c["status"] == "pending")
            r["cves_cna"] = sum(1 for c in found if c["status"] == "cna")
        log(f"- CVE {r['name']} ({keyword}) : {r['cve_total']} "
            f"(CVE.org {r.get('cves_cna', 0)}, à confirmer {r.get('cves_pending', 0)}, "
            f"version installée {r.get('cves_affecting', 0)})")


def collect(tech: dict, cfg: dict) -> dict:
    name = tech["name"]
    log(f"- {name}")
    info = tech["info"]
    repo = github_repo_from(info) or cfg.get("github")
    releases, repo_meta = ([], None)
    if cfg.get("kernel"):
        releases = kernel_releases()
    elif repo:
        releases, repo_meta = gh_releases(repo)

    query = cfg.get("query") or f'"{name}"'
    news: list[dict] = []
    failed: set[str] = set()
    for f in cfg.get("feeds", []):
        got = official_feed(f)
        if got is None:
            failed.add("official")
        news += got or []
    negative = " ".join(f"-{w}" for w in NEWS_FILTER_CFG.get("mots_exclus_recherche", []))
    for lang in ("fr", "en"):
        got = google_news(query, lang, negative)
        if got is None:
            failed.add("news")
        news += got or []
    matcher = TermMatcher(cfg.get("match", [name]))
    extra = re.compile("|".join(cfg["exclure"]), re.I) if cfg.get("exclure") else None
    context = context_re(cfg.get("contexte"))
    news = [n for n in news if NEWS_FILTER.ok(n, matcher, context, extra)]
    for n in REFERENCE_ITEMS:
        n = dict(n)
        if NEWS_FILTER.ok(n, matcher, context, extra):
            news.append(n)

    cutoff = NOW - timedelta(days=NEWS_WINDOW_DAYS)
    seen_urls, seen_titles, kept = set(), set(), []
    for n in sorted(news, key=lambda x: (bool(x.get("official")), bool(x.get("reference")), x["date"] or ""),
                    reverse=True):
        d = parse_date(n["date"])
        if d and d < cutoff:
            continue
        if d and d > NOW + timedelta(days=1):
            n["date"] = iso(NOW)
        key_u, key_t = url_key(n["url"]), title_key(n["title"])
        if key_u in seen_urls or key_t in seen_titles:
            continue
        seen_urls.add(key_u); seen_titles.add(key_t)
        RELEVANCE.score(n)
        kept.append(n)
    kept = group_stories(kept, cfg.get("match", []) + [name])
    for n in kept:
        RELEVANCE.score(n)
    relevant = [n for n in kept if RELEVANCE.keep(n)]
    NEWS_FILTER.drop_many("pertinence insuffisante", len(kept) - len(relevant))
    relevant.sort(key=lambda x: (x["relevance"], x["date"] or ""), reverse=True)
    per_source: dict[str, int] = {}
    per_day: set[tuple] = set()
    final = []
    for n in relevant:
        src = source_key(n.get("source"))
        day = (src, (n.get("date") or "")[:10])
        if not n.get("official") and (per_source.get(src, 0) >= 2 or day in per_day):
            continue
        per_source[src] = per_source.get(src, 0) + 1
        per_day.add(day)
        final.append(n)
        if len(final) >= MAX_NEWS:
            break
    for n in final:
        n.pop("in_title", None)
    final.sort(key=lambda x: x["date"] or "", reverse=True)

    seen_rel, uniq = set(), []
    for x in releases:
        k = norm(x.get("tag") or x.get("version") or "").strip().lstrip("v")
        if k and k in seen_rel:
            continue
        seen_rel.add(k)
        uniq.append(x)
    releases = uniq

    links = []
    if cfg.get("site"):
        links.append({"label": "Site officiel", "url": cfg["site"]})
    if repo:
        links.append({"label": "GitHub", "url": f"https://github.com/{repo}"})
    if info and not info.startswith("http"):
        links.append({"label": f"Note : {info}", "url": None})

    installed = tech.get("installed", "")
    latest, status = None, None
    track_latest = is_latest(installed)
    iv = None if track_latest else parse_version(installed)
    effective = None

    eol = None
    if cfg.get("eol"):
        cycles = eol_cycles(cfg["eol"])
        if cycles:
            current = cycles[0]
            if not releases and current.get("latest"):
                releases = [{"version": f"{current['latest']}", "tag": current["latest"],
                             "date": iso(parse_date((current.get("latest_date") or "") + "T00:00:00Z"))
                             if current.get("latest_date") else None,
                             "url": current.get("link") or f"https://endoflife.date/{cfg['eol']}"}]
            if track_latest:
                mine = current
            elif iv:
                mine = eol_match(cycles, iv)
            else:
                mine = eol_by_codename(cycles, installed)
                if mine and mine.get("latest"):
                    effective = mine["latest"]
            eol = {"product": cfg["eol"], "url": f"https://endoflife.date/{cfg['eol']}",
                   "current": current["cycle"]}
            if mine:
                ended, until = eol_status(mine)
                eol.update(cycle=mine["cycle"], ended=ended, until=until, lts=mine.get("lts"),
                           codename=mine.get("codename"), cycle_latest=mine.get("latest"))
                if effective and not iv:
                    latest, status = mine["latest"], "branch"
                elif iv and mine.get("latest") and parse_version(mine["latest"]):
                    latest = mine["latest"]
                    status = "update" if vcmp(iv, parse_version(latest)) < 0 else "ok"

    if track_latest:
        cands = [(parse_version(x["tag"] or x["version"]), x) for x in releases]
        cands = [(v, x) for v, x in cands if v]
        if cands:
            v, x = max(cands, key=lambda t: t[0] + (0,) * (6 - len(t[0])))
            latest = effective = x["tag"] or x["version"]
        status = "latest"
    elif iv:
        effective = installed

    if iv and releases and status is None:
        cands = [(parse_version(x["tag"] or x["version"]), x) for x in releases]
        cands = [(v, x) for v, x in cands if v]
        if cfg.get("kernel"):
            same = [(v, x) for v, x in cands if v[:2] == iv[:2]]
            cands = same or cands
        if cands:
            v, x = max(cands, key=lambda t: t[0] + (0,) * (6 - len(t[0])))
            latest = x["tag"] or x["version"]
            status = "update" if vcmp(iv, v) < 0 else "ok"

    return {
        "name": name,
        "installed": installed,
        "latest_version": latest,
        "version_status": status,
        "effective_version": effective,
        "eol": eol,
        "category": cfg.get("category", "Autres"),
        "repo": repo,
        "repo_meta": repo_meta,
        "releases": releases,
        "news": final,
        "news_count": len(relevant),
        "news_failed": sorted(failed),
        "links": links,
    }


def dedupe_across(results: list[dict], sources: dict) -> None:
    def where(r: dict, title: str) -> int:
        cfg = sources.get(tech_key(r["name"]), {})
        t = norm(title)
        return max((t.rfind(" " + norm(m).strip()) for m in cfg.get("match", []) + [r["name"]]), default=-1)

    owners: dict[str, list[dict]] = {}
    for r in results:
        for n in r["news"]:
            for k in {url_key(n["url"]), title_key(n["title"])} | {url_key(a["url"]) for a in n.get("also", [])}:
                owners.setdefault(k, [])
                if r not in owners[k]:
                    owners[k].append(r)
    removed = 0
    stories = [(r, n, _story(n, set())) for r in results for n in r["news"] if not n.get("official")]
    idf = _idf([f for _, _, f in stories])
    dropped_ids: set[int] = set()
    for i, (ra, na, fa) in enumerate(stories):
        if id(na) in dropped_ids:
            continue
        for rb, nb, fb in stories[i + 1:]:
            if rb is ra or id(nb) in dropped_ids:
                continue
            if (where(rb, na["title"]) >= 0 or where(ra, nb["title"]) >= 0) and story_similarity(fa, fb, idf) >= 0.7:
                loser = nb if (where(ra, na["title"]), na.get("relevance", 0)) >= \
                    (where(rb, nb["title"]), nb.get("relevance", 0)) else na
                winner = na if loser is nb else nb
                winner.setdefault("also", []).append({"source": loser.get("source"), "url": loser["url"]})
                dropped_ids.add(id(loser))
                if loser is na:
                    break
    for r in results:
        before = len(r["news"])
        r["news"] = [n for n in r["news"] if id(n) not in dropped_ids]
        removed += before - len(r["news"])
    for r in results:
        keep = []
        for n in r["news"]:
            keys = {url_key(n["url"]), title_key(n["title"])} | {url_key(a["url"]) for a in n.get("also", [])}
            rivals = list({id(o): o for k in keys for o in owners.get(k, [])}.values())
            if len(rivals) > 1:
                best = max(rivals, key=lambda o: (where(o, n["title"]), -len(o["news"]), -results.index(o)))
                if best is not r:
                    removed += 1
                    continue
            keep.append(n)
        r["news"] = keep
    owner: dict[str, dict] = {}
    for r in results:
        for c in r.get("cves", []):
            cur = owner.get(c["id"])
            if cur is None or (c.get("affects") and not any(
                    x.get("affects") for x in cur.get("cves", []) if x["id"] == c["id"])):
                owner[c["id"]] = r
    for r in results:
        before = len(r.get("cves", []))
        r["cves"] = [c for c in r.get("cves", []) if owner.get(c["id"]) is r]
        removed += before - len(r["cves"])
    shown = set(owner)
    for r in results:
        before = len(r.get("kev", []))
        r["kev"] = [k for k in r.get("kev", []) if k["id"] not in shown]
        shown |= {k["id"] for k in r["kev"]}
        removed += before - len(r["kev"])
    for r in results:
        r["new_count"] = sum(1 for i in r["news"] + r["releases"] if i.get("new"))
    log(f"Doublons entre technologies écartés : {removed}")


def threat_news(items: list[dict], limit: int = 15) -> list[dict]:
    cyber = [dict(i, in_title=True) for i in items if i.get("ref_kind") == "cyber"]
    for n in cyber:
        RELEVANCE.score(n)
    grouped = group_stories(cyber, [])
    for n in grouped:
        n.pop("in_title", None)
    return sorted(grouped, key=lambda x: x["date"] or "", reverse=True)[:limit]


def reuse_previous_news(results: list[dict], previous: dict) -> None:
    prev = {r["name"]: r.get("news", []) for r in previous.get("results", [])}
    cutoff = NOW - timedelta(days=NEWS_WINDOW_DAYS)
    for r in results:
        failed = set(r.pop("news_failed", []))
        if not failed:
            continue
        have = {url_key(n["url"]) for n in r["news"]} | {title_key(n["title"]) for n in r["news"]}
        back = []
        for n in prev.get(r["name"], []):
            kind = "official" if n.get("official") else "reference" if n.get("reference") else "news"
            d = parse_date(n.get("date"))
            if kind not in failed or (d and d < cutoff) or url_key(n["url"]) in have or title_key(n["title"]) in have:
                continue
            back.append(dict(n, new=False))
        if not back:
            continue
        merged = sorted(r["news"] + back, key=lambda x: (bool(x.get("official")), x.get("relevance", 0),
                                                          x["date"] or ""), reverse=True)[:MAX_NEWS]
        r["news"] = sorted(merged, key=lambda x: x["date"] or "", reverse=True)
        reused = sum(1 for n in r["news"] if n in back)
        if reused:
            r["news_stale"] = True
            log(f"  {r['name']} : source(s) injoignable(s), {reused} article(s) repris du passage précédent")


def mark_new(results: list[dict], history: dict) -> dict:
    today = NOW.strftime("%Y-%m-%d")
    first_run = not history
    for k in [k for k in history if k.startswith(("http://", "https://"))]:
        d = history.pop(k)
        nk = url_key(k)
        history[nk] = min(d, history.get(nk, d))
    for r in results:
        for is_news, item in [(True, n) for n in r["news"]] + [(False, x) for x in r["releases"]]:
            url = item.get("url")
            if not url:
                continue
            keys = {url_key(url)} | {url_key(a["url"]) for a in item.get("also", []) if a.get("url")}
            if is_news:
                keys.add("t:" + title_key(item["title"]))
            known = [history[k] for k in keys if k in history]
            first = min(known) if known else today
            for k in keys:
                history.setdefault(k, first)
            item["new"] = (first == today) and not first_run
            if first_run:
                d = parse_date(item.get("date"))
                item["new"] = bool(d and NOW - d < timedelta(hours=48))
        r["new_count"] = sum(1 for i in r["news"] + r["releases"] if i.get("new"))
    limit = (NOW - timedelta(days=HISTORY_DAYS)).strftime("%Y-%m-%d")
    return {u: d for u, d in history.items() if d >= limit}


def render(payload: dict) -> str:
    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    blob = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return tpl.replace("/*__DATA__*/null", blob)


def main() -> int:
    global NEWS_FILTER, NEWS_FILTER_CFG, RELEVANCE
    techs = read_technologies()
    sources, NEWS_FILTER_CFG = load_sources()
    NEWS_FILTER = NewsFilter(NEWS_FILTER_CFG)
    raw_sources = json.loads(SOURCES_PATH.read_text(encoding="utf-8"))
    RELEVANCE = Relevance(raw_sources.get("_pertinence", {}))
    previous = {}
    if DATA_PATH.exists():
        try:
            previous = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            previous = {}
    refs, ref_cache = fetch_references(raw_sources.get("_references", []),
                                       (previous.get("cache") or {}).get("references"))
    REFERENCE_ITEMS.extend(refs)
    threats = fetch_ransomware(raw_sources.get("_ransomware", {}))
    threats["news"] = threat_news(REFERENCE_ITEMS)
    log(f"{len(techs)} technologies à suivre")
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda t: collect(t, sources.get(tech_key(t["name"]), {})), techs))
    reuse_previous_news(results, previous)
    detail = ", ".join(f"{k} {v}" for k, v in sorted(NEWS_FILTER.reasons.items(), key=lambda kv: -kv[1]))
    log(f"Filtre actualités : {NEWS_FILTER.dropped} articles écartés" + (f" ({detail})" if detail else ""))
    history = mark_new(results, previous.get("history", {}))
    collect_cves(results, sources, previous)
    enrich_exploitation(results, fetch_kev(), sources, threats)
    dedupe_across(results, sources)

    total_items = sum(len(r["news"]) + len(r["releases"]) for r in results)
    if total_items == 0 and previous.get("results"):
        log("Aucune donnée collectée (réseau ?) : on conserve la version précédente.")
        return 1

    health = HEALTH.summary()
    for e in health["sources"]:
        if e["errors"]:
            log(f"  source en échec : {e['kind']} {e['name']} ({e['errors']} erreur(s), {e['last_error']})")
    log(f"Santé des sources : {health['checked']} suivies, {health['failing']} en échec, {health['degraded']} instables")
    payload = {
        "generated_at": iso(NOW),
        "health": {k: v for k, v in health.items() if k != "sources"},
        "threats": threats,
        "results": results,
        "stats": {
            "technologies": len(results),
            "cves": sum(len(r["cves"]) for r in results),
            "to_update": sum(1 for r in results if r.get("version_status") == "update"),
            "eol_ended": sum(1 for r in results if (r.get("eol") or {}).get("ended")),
            "cves_affecting": sum(r.get("cves_affecting", 0) for r in results),
            "exploited": len({c["id"] for r in results for c in r["cves"] if c.get("exploited")}
                             | {k["id"] for r in results for k in r.get("kev", [])}),
            "cves_critical": sum(1 for r in results for c in r["cves"] if c["severity"] in ("CRITICAL", "HIGH")),
            "news": sum(len(r["news"]) for r in results),
            "new": sum(r["new_count"] for r in results),
            "releases_week": sum(
                1 for r in results for rel in r["releases"][:1]
                if (d := parse_date(rel.get("date"))) and NOW - d < timedelta(days=7)
            ),
        },
    }
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    stored = {**payload, "health": health, "history": history, "cache": {"references": ref_cache}}
    for path, text in ((DATA_PATH, json.dumps(stored, ensure_ascii=False, indent=1)),
                       (OUT_PATH, render(payload)),
                       (VERSION_PATH, json.dumps({"generated_at": payload["generated_at"]}))):
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    log(f"OK : {payload['stats']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
