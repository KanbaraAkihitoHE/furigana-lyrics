# -*- coding: utf-8 -*-
"""
从歌词站抓取带振り仮名的歌词（当前实现：UtaTen）
=================================================
- 按歌名搜索候选页
- 用歌词文本相似度挑出同一首歌（≥0.85）
- 解析 <span class="ruby"><span class="rb">漢</span><span class="rt">かん</span></span>
- 与本地分词结果做字符级对齐，产出 {(行号, 词): 读音}

命中就用站点读音（人工标注，最可靠）；没命中返回 None，走原流程。
"""

import html as H
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from difflib import SequenceMatcher

FROZEN = getattr(sys, "frozen", False)
HERE = (os.path.join(os.environ.get("APPDATA", os.path.dirname(sys.executable)), "假名歌词工具")
        if FROZEN else os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(HERE, "cache")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"}
MIN_SIM = 0.85
MAX_CANDIDATES = 3


def _get(url, timeout=10):
    req = urllib.request.Request(url, headers=UA)
    return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace")


def _no_space(s):
    return re.sub(r"\s+", "", s or "")


# --------------------------------------------------------------------------
# 搜索 / 抓取
# --------------------------------------------------------------------------
def _search_links(query, kind, limit=MAX_CANDIDATES):
    url = ("https://utaten.com/lyric/search?layout_search_text=%s&layout_search_type=%s"
           % (urllib.parse.quote(query), kind))
    html = _get(url)
    links = []
    for m in re.finditer(r'href="(/lyric/[a-z]{2}\d+/)"', html):
        if m.group(1) not in links:
            links.append(m.group(1))
    return ["https://utaten.com" + x for x in links[:limit]]


def search_utaten(title, sample_line=None, limit=MAX_CANDIDATES):
    """先用歌词首句做「歌詞本文」搜索（最准），没有再用歌名搜"""
    if sample_line:
        try:
            urls = _search_links(sample_line, "body", limit)
            if urls:
                return urls
        except Exception:
            pass
    try:
        return _search_links(title, "title", limit)
    except Exception:
        return []


def fetch_utaten(url):
    """返回 (纯文本, [(起始位置, 汉字, 读音)])"""
    html = _get(url)
    m = (re.search(r'<div class="hiragana"[^>]*>(.*?)</div>', html, re.S)
         or re.search(r'<div class="lyricBody"[^>]*>(.*?)</div>\s*</div>', html, re.S))
    if not m:
        return None, None
    body = m.group(1)
    toks, pos = [], 0
    pat = re.compile(r'<span class="ruby"><span class="rb">(.*?)</span>'
                     r'<span class="rt">(.*?)</span></span>')
    for mm in pat.finditer(body):
        if body[pos:mm.start()]:
            toks.append(("t", body[pos:mm.start()]))
        toks.append(("r", mm.group(1), mm.group(2)))
        pos = mm.end()
    if body[pos:]:
        toks.append(("t", body[pos:]))

    parts, spans = [], []
    for t in toks:
        if t[0] == "t":
            s = re.sub(r"<br\s*/?>", "\n", t[1])
            s = re.sub(r"<[^>]+>", "", s)
            parts.append(H.unescape(s))
        else:
            spans.append((len("".join(parts)), H.unescape(t[1]), H.unescape(t[2])))
            parts.append(H.unescape(t[1]))
    return "".join(parts), spans


# --------------------------------------------------------------------------
# 缓存
# --------------------------------------------------------------------------
def _cache_path(key):
    os.makedirs(CACHE_DIR, exist_ok=True)
    h = hashlib.md5(key.encode("utf-8")).hexdigest()[:20]
    return os.path.join(CACHE_DIR, h + ".json")


def load_cache(key):
    p = _cache_path(key)
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def save_cache(key, data):
    try:
        with open(_cache_path(key), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass


# --------------------------------------------------------------------------
# 对齐：站点读音 → (行号, 词)
# --------------------------------------------------------------------------
def align_readings(lines, tokens_by_line, site_text, spans):
    site_nb = _no_space(site_text)
    pos2nb, k = {}, 0
    for i, ch in enumerate(site_text):
        if not ch.isspace():
            pos2nb[i] = k
            k += 1
    char2span = {}
    for s, base, rt in spans:
        if s not in pos2nb:
            continue
        start = pos2nb[s]
        for i in range(len(base)):
            char2span[start + i] = (base, rt, start, i)

    user_nb = "".join(_no_space(l) for l in lines)
    sm = SequenceMatcher(None, user_nb, site_nb, autojunk=False)
    ratio = sm.ratio()
    u2s = {}
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for d in range(i2 - i1):
                u2s[i1 + d] = j1 + d

    readings, matched, total = {}, 0, 0
    base_off = 0
    for li, toks in enumerate(tokens_by_line, 1):
        off = base_off
        for surf, is_cjk in toks:
            n = _no_space(surf)
            if is_cjk:
                total += 1
                j = u2s.get(off)
                if j is not None:
                    rt = _reading_for(surf, j, char2span)
                    if rt:
                        readings[(li, surf)] = rt
                        matched += 1
            off += len(n)
        base_off += len(_no_space(lines[li - 1]))
    return readings, matched, total, ratio


RE_CJK = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\u3005]")


def _reading_for(surf, start, char2span):
    """先试整词命中；不行就逐字拼（思(おも)+い+出(で) → おもいで）"""
    if start in char2span:
        base, rt, s, idx = char2span[start]
        if s == start and base == surf:
            return rt
    out = []
    for k, ch in enumerate(surf):
        j = start + k
        if not RE_CJK.match(ch):
            out.append(ch)
            continue
        if j in char2span:
            base, rt, s, idx = char2span[j]
            if base == ch and idx == 0:
                out.append(rt)
                continue
        return None
    return "".join(out) if out else None


# --------------------------------------------------------------------------
# 对外接口
# --------------------------------------------------------------------------
def match_song(title, lines, tokens_by_line, log=None):
    """命中返回 dict(url, similarity, readings, matched, total)，否则 None"""
    title = (title or "").strip()
    if not title or not lines:
        return None
    sample = next((l.strip() for l in lines if l.strip()), "")
    cache_key = "v2|utaten|" + title + "|" + sample[:30] + "|" + _no_space("".join(lines))[:160]
    cached = load_cache(cache_key)
    if cached:
        return None if cached.get("none") else cached

    user_nb = _no_space("".join(lines))
    best = None
    try:
        urls = search_utaten(title, sample)
    except Exception as e:
        if log:
            log("UtaTen 搜索失败：%s" % e)
        return None
    if log:
        log("UtaTen 候选 %d 个" % len(urls))

    for u in urls:
        try:
            text, spans = fetch_utaten(u)
        except Exception:
            continue
        if not text or not spans:
            continue
        sim = SequenceMatcher(None, user_nb, _no_space(text), autojunk=False).ratio()
        if best is None or sim > best["similarity"]:
            best = {"url": u, "similarity": round(sim, 4),
                    "site_text": text, "spans": spans}
        if sim >= 0.95:
            break

    if not best or best["similarity"] < MIN_SIM:
        if log:
            log("UtaTen 未匹配到（最高相似度 %.2f）" %
                (best["similarity"] if best else 0))
        save_cache(cache_key, {"none": True})
        return None

    readings, matched, total, _ = align_readings(
        lines, tokens_by_line, best["site_text"], best["spans"])
    result = {"url": best["url"], "similarity": best["similarity"],
              "readings": {"%d\x1f%s" % k: v for k, v in readings.items()},
              "matched": matched, "total": total}
    save_cache(cache_key, result)
    if log:
        log("UtaTen 命中：相似度 %.3f，可覆盖 %d/%d 个词" %
            (best["similarity"], matched, total))
    return result


# --------------------------------------------------------------------------
# ikuina.com 歌词抓取（按链接）
# --------------------------------------------------------------------------
def fetch_lyrics(url, timeout=15):
    """抓取 ikuina 歌词页：返回 {"title","artist","text"}"""
    html = _get(url, timeout=timeout)
    m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
    head = H.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
    title, artist = head, ""
    for sep in ("\u2013", " - ", "\u2014"):
        if sep in head:
            a, b = head.split(sep, 1)
            title, artist = a.strip(), b.strip()
            break
    start = html.find("<h1")
    end = html.find("\u4eba\u6c17\u306e\u65b0\u7740\u6b4c\u8a5e", start)
    seg = html[start:end if end > start else len(html)]
    parts = []
    for p_ in re.findall(r"<p[^>]*>(.*?)</p>", seg, re.S):
        s = re.sub(r"<br\s*/?>", "\n", p_)
        s = re.sub(r"<[^>]+>", "", s)
        s = H.unescape(s).strip()
        if s:
            parts.append(s)
    if not artist:
        m2 = re.search(r"/lyrics/([^/]+)/", url)
        if m2:
            artist = m2.group(1)
    return {"title": title, "artist": artist, "text": "\n".join(parts)}
