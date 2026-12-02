# -*- coding: utf-8 -*-
"""
日文歌词假名注音工具 (Furigana Lyrics)
======================================
读取 txt 歌词，为所有日语汉字标注假名，输出排版好的 HTML / PDF。
可选：调用 AI（OpenAI 兼容接口）做两遍标注，与本地词典三方比对。

用法
----
1) 双击 启动.bat （图形界面）
2) 命令行：
   python furigana_lyrics.py -i 歌词.txt [-t 标题] [--pdf] [--ai]

依赖：janome（已放在 vendor/ 目录中，无需另装）
"""

import os
import sys
import re
import time
import html
import json
from difflib import SequenceMatcher
import argparse
import subprocess
import threading
import webbrowser
import traceback
import unicodedata

FROZEN = getattr(sys, "frozen", False)
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = (os.path.join(os.environ.get("APPDATA", os.path.dirname(sys.executable)), "假名歌词工具")
            if FROZEN else HERE)
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except Exception:
    pass
VENDOR = os.path.join(HERE, "vendor")
if os.path.isdir(VENDOR) and VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

try:
    from janome.tokenizer import Tokenizer
except Exception:  # pragma: no cover
    Tokenizer = None

try:
    import ai_annotate
except Exception:  # pragma: no cover
    ai_annotate = None

try:
    import ruby_site
except Exception:  # pragma: no cover
    ruby_site = None

try:
    import help_text
except Exception:  # pragma: no cover
    help_text = None

# --------------------------------------------------------------------------
# 文字判定
# --------------------------------------------------------------------------
RE_KANA = re.compile(r"[\u3040-\u309F\u30A0-\u30FF]")
RE_CJK = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\u3005]")
RE_KANA_CH = re.compile(r"^[\u3040-\u309F\u30A0-\u30FF]$")


def has_kana(s):
    return bool(RE_KANA.search(s))


def has_cjk(s):
    return bool(RE_CJK.search(s))


def is_kana_ch(ch):
    return bool(RE_KANA_CH.match(ch))


def kata_to_hira(s):
    out = []
    for ch in s:
        o = ord(ch)
        if 0x30A1 <= o <= 0x30F6:
            out.append(chr(o - 0x60))
        else:
            out.append(ch)
    return "".join(out)


def strip_okurigana(surface, reading):
    """返回 (去掉送假名后的词干, 对应的读音)"""
    s, r = surface, reading
    while s and r and is_kana_ch(s[0]) and kata_to_hira(s[0]) == r[0]:
        s, r = s[1:], r[1:]
    while s and r and is_kana_ch(s[-1]) and kata_to_hira(s[-1]) == r[-1]:
        s, r = s[:-1], r[:-1]
    return s, r


def norm_reading(surface, reading):
    """用于比对：平假名 + 去掉送假名"""
    rd = kata_to_hira(reading or "")
    if not rd or rd == "*":
        return ""
    return strip_okurigana(surface, rd)[1]


# --------------------------------------------------------------------------
# 文本读取
# --------------------------------------------------------------------------
ENCODINGS = ("utf-8-sig", "utf-8", "cp932", "shift_jis", "gb18030", "big5")


def read_text(path):
    with open(path, "rb") as f:
        data = f.read()
    for enc in ENCODINGS:
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8 (替换非法字节)"


# --------------------------------------------------------------------------
# 解析
# --------------------------------------------------------------------------
RE_INLINE_FURI = re.compile(
    r"([\u3400-\u9fff\u3005]+)[\uff08(]([\u3040-\u30ff\u30fc]+)[\uff09)]")


def split_inline_furigana(line):
    """把「漢字(かんじ)」拆成 漢字 + 读音；返回 (干净文本, [(汉字, 假名), ...])"""
    pairs = []

    def repl(m):
        kanji, kana = m.group(1), kata_to_hira(m.group(2))
        pairs.append((kanji, kana))
        return kanji

    return RE_INLINE_FURI.sub(repl, line), pairs


# 常见熟字訓（词典可能拆开或读错，这里兜底）
JUUKUJIKUN = {
    "二人": "ふたり", "一人": "ひとり", "今日": "きょう", "明日": "あした",
    "昨日": "きのう", "一昨日": "おととい", "今朝": "けさ", "今年": "ことし",
    "去年": "きょねん", "大人": "おとな", "田舎": "いなか", "眼鏡": "めがね",
    "上手": "じょうず", "下手": "へた", "相撲": "すもう", "土産": "みやげ",
    "従兄弟": "いとこ", "息子": "むすこ", "娘": "むすめ", "生憎": "あいにく",
    "久しぶり": "ひさしぶり", "今度": "こんど", "本当": "ほんとう", "一緒": "いっしょ",
    "僕等": "ぼくら", "僕達": "ぼくたち", "僕ら": "ぼくら", "君等": "きみら", "俺等": "おれら",
    "彼等": "かれら", "私達": "わたしたち", "俺達": "おれたち", "君達": "きみたち",
}


ROMAJI_MAP = {
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo",
    "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro",
    "わ": "wa", "を": "o", "ん": "n",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o",
    "ゃ": "ya", "ゅ": "yu", "ょ": "yo", "ゔ": "vu",
}
ROMAJI_DIGRAPH = {
    "きゃ": "kya", "きゅ": "kyu", "きょ": "kyo", "しゃ": "sha", "しゅ": "shu",
    "しょ": "sho", "ちゃ": "cha", "ちゅ": "chu", "ちょ": "cho", "にゃ": "nya",
    "にゅ": "nyu", "にょ": "nyo", "ひゃ": "hya", "ひゅ": "hyu", "ひょ": "hyo",
    "みゃ": "mya", "みゅ": "myu", "みょ": "myo", "りゃ": "rya", "りゅ": "ryu",
    "りょ": "ryo", "ぎゃ": "gya", "ぎゅ": "gyu", "ぎょ": "gyo", "じゃ": "ja",
    "じゅ": "ju", "じょ": "jo", "びゃ": "bya", "びゅ": "byu", "びょ": "byo",
    "ぴゃ": "pya", "ぴゅ": "pyu", "ぴょ": "pyo",
}


def kata_to_romaji(s):
    """片假名/平假名 → 罗马字（够用来判断重复即可）"""
    s = kata_to_hira(s or "")
    out, i = [], 0
    while i < len(s):
        two = s[i:i + 2]
        if two in ROMAJI_DIGRAPH:
            out.append(ROMAJI_DIGRAPH[two])
            i += 2
            continue
        ch = s[i]
        if ch == "っ":                       # 促音：双写后一个辅音
            nxt = ROMAJI_MAP.get(s[i + 1:i + 2], "") or ROMAJI_DIGRAPH.get(s[i + 1:i + 3], "")
            if nxt:
                out.append(nxt[0])
            i += 1
            continue
        if ch == "ー" or ch in "、。,.!?！？・…「」『』（）() ":
            i += 1
            continue
        out.append(ROMAJI_MAP.get(ch, ""))
        i += 1
    return "".join(out)


RE_LATIN_LINE = re.compile(r"^[A-Za-z0-9\s\.,!?\'\"\-&\(\)\[\]♪…~:;/]+$")


def is_latin_line(s):
    s = (s or "").strip()
    if not s or has_kana(s) or has_cjk(s):
        return False
    return bool(re.search(r"[A-Za-z]", s)) and bool(RE_LATIN_LINE.match(s))


def romanize_line(ann, text):
    parts = []
    for tok in ann.tk.tokenize(text):
        surf = tok.surface
        if not surf or surf.isspace():
            continue
        rd = tok.reading or ""
        if rd and rd != "*":
            parts.append(kata_to_romaji(rd))
        else:
            parts.append(kata_to_romaji(surf))
    return re.sub(r"[^a-z]", "", "".join(parts).lower())


def _norm_for_cmp(s):
    """比对罗马字用：只留 a-z，l/r 视为同一个音（日语罗马字两种写法都有）"""
    return re.sub(r"[^a-z]", "", (s or "").lower()).replace("l", "r")


def dedupe_latin_lines(blocks, ann):
    """删掉「日文行的英文罗马字重复行」，如 ぴぴぴぴぅ / PiPiPiPiPi"""
    jp_idx = [i for i, b in enumerate(blocks) if b["type"] == "jp"]
    if len(jp_idx) < 2:
        return blocks, 0
    drop = set()
    for pos, i in enumerate(jp_idx):
        b = blocks[i]
        if not is_latin_line(b["text"]):
            continue
        latin = _norm_for_cmp(b["text"])
        if len(latin) < 2:
            continue
        for nb in (jp_idx[pos - 1] if pos > 0 else None,
                   jp_idx[pos + 1] if pos + 1 < len(jp_idx) else None):
            if nb is None or nb in drop:
                continue
            other = blocks[nb]
            if not (has_kana(other["text"]) or has_cjk(other["text"])):
                continue
            roma = _norm_for_cmp(romanize_line(ann, other["text"]))
            if not roma or abs(len(roma) - len(latin)) > 3:
                continue
            if SequenceMatcher(None, latin, roma).ratio() >= 0.80:
                drop.add(i)
                if not other.get("zh") and b.get("zh"):
                    other["zh"] = b["zh"]        # 翻译行跟着留下
                break
    if not drop:
        return blocks, 0
    kept = [b for k, b in enumerate(blocks) if k not in drop]
    # 合并连续空行
    out = []
    for b in kept:
        if b["type"] == "blank" and out and out[-1]["type"] == "blank":
            continue
        out.append(b)
    return out, len(drop)


def parse_lines(text, mode="auto"):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = []

    def last_is_jp_open():
        return blocks and blocks[-1]["type"] == "jp" and len(blocks[-1]["zh"]) < 3

    for line in text.split("\n"):
        s = line.strip()
        if not s:
            if blocks and blocks[-1]["type"] != "blank":
                blocks.append({"type": "blank"})
            continue

        if mode == "jp":
            is_jp = True
        elif mode == "zh":
            is_jp = False
        else:
            if has_kana(s):
                is_jp = True
            elif has_cjk(s):
                is_jp = False
            else:
                is_jp = True

        if is_jp:
            blocks.append({"type": "jp", "text": s, "zh": []})
        else:
            if last_is_jp_open():
                blocks[-1]["zh"].append(s)
            else:
                blocks.append({"type": "zh", "text": s})

    while blocks and blocks[-1]["type"] == "blank":
        blocks.pop()
    while blocks and blocks[0]["type"] == "blank":
        blocks.pop(0)
    return blocks


# --------------------------------------------------------------------------
# 注音
# --------------------------------------------------------------------------
class Annotator:
    def __init__(self):
        if Tokenizer is None:
            raise RuntimeError("未找到 janome，请确认 vendor 目录完整。")
        self.tk = Tokenizer()

    def token_html(self, surface, reading):
        esc = html.escape(surface)
        if not has_cjk(surface):
            return esc
        rd = kata_to_hira(reading or "")
        if not rd or rd == "*":
            return esc

        prefix, suffix = "", ""
        s, r = surface, rd
        while s and r and is_kana_ch(s[0]) and kata_to_hira(s[0]) == r[0]:
            prefix += s[0]
            s, r = s[1:], r[1:]
        while s and r and is_kana_ch(s[-1]) and kata_to_hira(s[-1]) == r[-1]:
            suffix = s[-1] + suffix
            s, r = s[:-1], r[:-1]

        if s and r and has_cjk(s):
            return "%s<ruby>%s<rt>%s</rt></ruby>%s" % (
                html.escape(prefix), html.escape(s), html.escape(r), html.escape(suffix))
        return esc

    def _tok_reading(self, tok, line_no, overrides, word_over):
        surf = tok.surface
        if word_over and surf in word_over:
            return word_over[surf]
        if overrides and line_no is not None:
            v = overrides.get((line_no, surf))
            if v:
                return v
        return tok.reading

    def _tok_reading(self, tok, line_no, overrides, word_over):
        surf = tok.surface
        if word_over and surf in word_over:
            return word_over[surf]
        if overrides and line_no is not None:
            v = overrides.get((line_no, surf))
            if v:
                return v
        return tok.reading

    def line_html(self, text, line_no=None, overrides=None, word_over=None):
        toks = [x for x in self.tk.tokenize(text) if x.surface]
        out = []
        i = 0
        while i < len(toks):
            tok = toks[i]
            surf = tok.surface
            if surf.isspace():
                out.append(html.escape(surf))
                i += 1
                continue
            rd = self._tok_reading(tok, line_no, overrides, word_over)

            # ① 熟字訓：相邻汉字 token 合起来是固定词时，用固定读音
            if all(has_cjk(c) for c in surf):
                acc, best = surf, None
                for k in range(i + 1, min(i + 3, len(toks))):
                    if not all(has_cjk(c) for c in toks[k].surface):
                        break
                    acc += toks[k].surface
                    if acc in JUUKUJIKUN:
                        best = (k, acc)
                if best:
                    k, acc = best
                    fixed = None
                    if overrides and line_no is not None:
                        fixed = overrides.get((line_no, acc))
                    if not fixed and word_over:
                        fixed = word_over.get(acc)
                    rd = fixed or JUUKUJIKUN[acc]
                    surf = acc
                    i = k
                else:
                    # ② 相邻汉字读音相同则合并（避免 二(ふたり)人(ふたり)）
                    k = i + 1
                    while k < len(toks) and all(has_cjk(c) for c in toks[k].surface):
                        rd2 = self._tok_reading(toks[k], line_no, overrides, word_over)
                        # 同音，或后词读音是「前词读音 + 送假名」式延伸（僕ぼく + 等ぼくら → 僕等ぼくら）
                        if rd2 == rd or (rd2 and rd and rd2.startswith(rd) and len(rd2) > len(rd)):
                            surf += toks[k].surface
                            if len(rd2 or "") > len(rd or ""):
                                rd = rd2
                            k += 1
                        else:
                            break
                    i = k - 1
            out.append(self.token_html(surf, rd))
            i += 1
        return "".join(out)

    def line_tokens(self, text):
        out = []
        for tok in self.tk.tokenize(text):
            if tok.surface and tok.surface.strip():
                out.append((tok.surface, has_cjk(tok.surface)))
        return out

    def line_pairs(self, lines):
        """{(行号, 词): 原读音}，行号从 1 开始"""
        out = {}
        for i, text in enumerate(lines, 1):
            for tok in self.tk.tokenize(text):
                if tok.surface and has_cjk(tok.surface):
                    out.setdefault((i, tok.surface), tok.reading)
        return out

    def plain_furigana(self, text, overrides=None, line_no=None):
        out = []
        for tok in self.tk.tokenize(text):
            surf = tok.surface
            if not surf:
                continue
            if surf.isspace():
                out.append(surf)
                continue
            rd = tok.reading
            if overrides and line_no is not None and (line_no, surf) in overrides:
                rd = overrides[(line_no, surf)]
            if has_cjk(surf):
                h = kata_to_hira(rd or "")
                if h and h != "*" and h != surf:
                    out.append("%s(%s)" % (surf, h))
                    continue
            out.append(surf)
        return "".join(out)


# --------------------------------------------------------------------------
# 三方比对：本地词典 / AI 初标 / AI 复核
# --------------------------------------------------------------------------
def _arbitrate_one_model(disputes, cfg):
    """同一模型跑两次：A/B 正序 + 倒序，两次结论一致才算数（消除选项位置偏置）"""
    d1 = ai_annotate.arbitrate(disputes, cfg)
    swapped = [{"line": d["line"], "word": d["word"], "context": d["context"],
                "A": d["B"], "B": d["A"]} for d in disputes]
    d2 = ai_annotate.arbitrate(swapped, cfg)
    out = {}
    for d in disputes:
        k = (d["line"], d["word"])
        a = d1.get(k, "")
        b = d2.get(k, "")
        if b == "A":
            b = "B"
        elif b == "B":
            b = "A"
        out[k] = a if (a and a == b) else "?"
    return out


def _arbitrate_robust(disputes, cfg, log=None):
    """两个模型 × 两种选项顺序，四方一致才采纳；否则标记待人工确认"""
    from concurrent.futures import ThreadPoolExecutor

    cfgs = [dict(cfg)]
    arb = (cfg.get("arbiter_model") or "").strip()
    if arb and arb != cfg.get("model"):
        c2 = dict(cfg)
        c2["model"] = arb
        cfgs.append(c2)

    with ThreadPoolExecutor(max_workers=len(cfgs)) as ex:
        outs = list(ex.map(lambda c: _arbitrate_one_model(disputes, c), cfgs))

    final = {}
    for d in disputes:
        k = (d["line"], d["word"])
        vals = [o.get(k, "?") for o in outs]
        if len(vals) == 1:
            final[k] = vals[0]
        else:
            final[k] = vals[0] if (vals[0] != "?" and len(set(vals)) == 1) else "?"
    if log:
        agree = sum(1 for v in final.values() if v in ("A", "B"))
        log("裁决完成：%d 处冲突，%d 处四方一致" % (len(disputes), agree))
    return final


def merge_readings(local, ai1, decisions, lines=None):
    """返回 (overrides, rows)

    local     本地词典读音（片假名）
    ai1       AI 初标读音
    decisions AI 对冲突项的裁决：{(行,词): "A"(本地) | "B"(AI)}

    规则：
      两边一致            → 高（不改）
      AI 未覆盖           → 本地（不改）
      冲突且裁决为 A      → 本地（不改）
      冲突且裁决为 B      → 采用 AI（改）
      冲突且未裁决        → 本地（不改，标“低”进报告）
    """
    overrides, rows = {}, []
    for key in sorted(local):
        surf = key[1]
        l_raw = local.get(key, "")
        a_raw = ai1.get(key, "")
        l = norm_reading(surf, l_raw)
        a = norm_reading(surf, a_raw)
        dec = decisions.get(key, "")

        if not l and a:
            # 词典没有读音（生僻/乱码词）→ 不自动采用，交人工确认
            chosen, conf = "", "未收录"
        elif not a:
            chosen, conf = l, ("本地" if l else "无")
        elif a == l:
            chosen, conf = l, "高"
        elif dec == "A":
            chosen, conf = l, "中"
        elif dec == "B":
            chosen, conf = a, "中"
        else:
            chosen, conf = l, "低"      # 两模型意见不一 / 未裁决 → 保留本地

        if not chosen and conf != "未收录":
            continue

        full = a_raw if (chosen == a and a_raw) else l_raw
        full_h = kata_to_hira(full) if full else chosen
        if chosen and l != chosen:
            overrides[key] = full_h

        ctx = ""
        if lines and 1 <= key[0] <= len(lines):
            ctx = lines[key[0] - 1]

        rows.append({
            "line": key[0], "word": surf,
            "local": l or "—", "ai": a or "—", "dec": dec or "—",
            "final": chosen or "—", "conf": conf,
            "changed": bool(chosen) and l != chosen,
            "ctx": ctx,
        })
    return overrides, rows


def write_override_template(path, lines, ann, local_pairs, word_over):
    """给本曲生成一个「读音覆盖」模板：多音字列成注释，方便人工指定"""
    seen = {}
    for (ln, w), rd in sorted(local_pairs.items()):
        if w in AMBIGUOUS and w not in seen:
            seen[w] = kata_to_hira(rd) if rd and rd != "*" else ""
    body = [
        "# 读音覆盖表（本曲）",
        "# 想让哪个词按你听到的读音标注：删掉行首的 #，把等号右边改成你要的读音，",
        "# 保存后重新生成即可。优先级最高，词典和 AI 都不会覆盖它。",
        "# 格式：词=读音（平假名）",
        "",
    ]
    if word_over:
        body.append("# 已生效的人工覆盖：")
        for w, r in word_over.items():
            body.append("#   %s=%s" % (w, r))
        body.append("")
    if seen:
        body.append("# 本曲检测到的常见多音字（括号内为当前读音）：")
        for w, cur in seen.items():
            body.append("# %s=%s    # 当前 %s ／ 常见：%s" %
                        (w, AMBIGUOUS[w][-1], cur or "—", " / ".join(AMBIGUOUS[w])))
    else:
        body.append("# （本曲没有检测到常见多音字）")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(body) + "\n")


def missing_kanji_tokens(ann, lines, overrides):
    """返回 [(行号, 词)]：这些含汉字的词渲染出来没有 ruby"""
    out = []
    for i, ln in enumerate(lines, 1):
        for tok in ann.tk.tokenize(ln):
            s = tok.surface
            if not s or not has_cjk(s):
                continue
            rd = overrides.get((i, s)) or tok.reading
            if "<ruby>" not in ann.token_html(s, rd):
                out.append((i, s))
    return out


def validate_readings(local_pairs, overrides, lines):
    """对最终读音做一轮体检，挑出明显不对劲的，写进报告"""
    issues = []
    for (ln, surf), base in local_pairs.items():
        rd = overrides.get((ln, surf)) or base
        if not rd:
            continue
        hira = kata_to_hira(rd)
        if not hira:
            continue
        n_k = sum(1 for c in surf if has_cjk(c))
        reason = ""
        if any(not (0x3041 <= ord(c) <= 0x3096 or c == "\u30fc") for c in hira):
            reason = "读音含非假名字符"
        elif n_k >= 2 and len(hira) < n_k:
            reason = "读音偏短"
        elif n_k == 1 and len(hira) >= 7:
            reason = "单字读音过长"
        if reason:
            issues.append({"line": ln, "word": surf, "reading": rd,
                           "local": kata_to_hira(base or ""), "reason": reason})
    return issues


def write_report(path, rows, stats, site_rows=None):
    changed = [r for r in rows if r["changed"]]
    low = [r for r in rows if r["conf"] == "低"]
    out = ["注音校对报告", "=" * 52, stats, "",
           "说明：本地=janome 词典；AI=大模型初标；裁决=A（本地）或 B（AI）。", ""]
    dec_txt = {"A": "双模型×双顺序一致选 A（本地）", "B": "双模型×双顺序一致选 B（AI）",
               "?": "四判未达成一致", "": "未裁决"}
    unk = [r for r in rows if r["conf"] == "未收录"]

    def line(r):
        c = (r.get("ctx") or "").strip()
        if len(c) > 34:
            c = c[:34] + "…"
        return c

    out.append("① AI 改写的读音（%d 处）" % len(changed))
    if changed:
        for r in changed:
            out.append("  第 %d 行  %s：本地 %s → AI %s（%s）" %
                       (r["line"], r["word"], r["local"], r["final"],
                        dec_txt.get(r["dec"], r["dec"])))
            if line(r):
                out.append("        句：%s" % line(r))
    else:
        out.append("  （无）")
    out.append("")
    out.append("② 未获一致裁决、保留本地读音（%d 处，建议人工确认）" % len(low))
    if low:
        for r in low:
            out.append("  第 %d 行  %s：本地 %s ／ AI %s（%s）" %
                       (r["line"], r["word"], r["local"], r["ai"],
                        dec_txt.get(r["dec"], "未裁决")))
            if line(r):
                out.append("        句：%s" % line(r))
    else:
        out.append("  （无）")
    out.append("")
    out.append("③ 词典未收录、未注音（%d 处，可信度低，建议人工看）" % len(unk))
    if unk:
        for r in unk:
            out.append("  第 %d 行  %s：AI 建议 %s" % (r["line"], r["word"], r["ai"]))
            if line(r):
                out.append("        句：%s" % line(r))
    else:
        out.append("  （无）")
    if site_rows:
        out.append("")
        out.append("④ 站点纠正的读音（%d 处，四判与站点不一致，裁决采纳站点）" % len(site_rows))
        for ln, w, a, b in site_rows:
            out.append("  第 %d 行  %s：AI/词典 %s → 站点 %s" % (ln, w, a, b))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------
CSS = """
:root{--ink:#1b1b1b;--sub:#8b8b8b;}
*{box-sizing:border-box;}
html{-webkit-print-color-adjust:exact;}
body{margin:0;background:#f2f1ee;color:var(--ink);
     -webkit-font-smoothing:antialiased;}
.sheet{max-width:740px;margin:44px auto 64px;background:#fff;
       padding:66px 74px 78px;box-shadow:0 8px 34px rgba(0,0,0,.09);}
h1.title{font-family:"Yu Mincho","YuMincho","MS Mincho","Noto Serif JP",serif;
         font-size:25px;font-weight:600;text-align:center;letter-spacing:.14em;
         margin:0 0 52px;color:#111;}
.stanza{margin:0 0 34px;}
.stanza:last-child{margin-bottom:0;}
.line{margin:0 0 15px;}
.jp{font-size:20.5px;line-height:2.42;margin:0;letter-spacing:.055em;
    word-break:normal;overflow-wrap:anywhere;white-space:pre-wrap;}
body.serif .jp{font-family:"Yu Mincho","YuMincho","MS Mincho","Noto Serif JP",serif;}
body.gothic .jp{font-family:"Yu Gothic","YuGothic","Meiryo","Noto Sans JP",sans-serif;
                letter-spacing:.035em;}
.zh{font-family:"Microsoft YaHei","PingFang SC","Noto Sans SC",sans-serif;
    font-size:13px;line-height:1.75;margin:.1em 0 0;color:var(--sub);
    letter-spacing:.03em;}
.only-zh{color:var(--sub);font-size:15px;}
ruby{ruby-position:over;}
rt{font-size:.52em;color:#3d3d3d;letter-spacing:0;font-weight:400;
   font-family:"Yu Gothic","Meiryo","Noto Sans JP",sans-serif;}
body.compact .sheet{padding:44px 52px;}
body.compact .jp{font-size:19px;line-height:2.02;}
body.compact .line{margin-bottom:8px;}
body.compact .stanza{margin-bottom:22px;}
body.compact h1.title{margin-bottom:34px;}
@page{size:A4;margin:22mm 20mm;}
@media print{
  body{background:#fff;}
  .sheet{box-shadow:none;margin:0;padding:0;max-width:none;}
  .line{break-inside:avoid;page-break-inside:avoid;}
}
"""


def build_html(blocks, annotator, title="", show_zh=False, gothic=False,
               compact=False, overrides=None, word_over=None):
    body, stanza, stanzas = [], [], []
    jp_no = 0

    def flush():
        nonlocal stanza
        if stanza:
            stanzas.append(stanza)
            stanza = []

    for b in blocks:
        if b["type"] == "blank":
            flush()
            continue
        if b["type"] == "jp":
            jp_no += 1
            parts = ['<div class="line">',
                     '<p class="jp">%s</p>' % annotator.line_html(
                         b["text"], jp_no, overrides, word_over)]
            if show_zh and b["zh"]:
                for z in b["zh"]:
                    parts.append('<p class="zh">%s</p>' % html.escape(z))
            parts.append("</div>")
            stanza.append("".join(parts))
        else:
            if show_zh:
                stanza.append('<div class="line"><p class="zh only-zh">%s</p></div>'
                              % html.escape(b["text"]))
    flush()

    for st in stanzas:
        body.append('<div class="stanza">%s</div>' % "\n".join(st))

    h1 = ('<h1 class="title">%s</h1>' % html.escape(title)) if title.strip() else ""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="ja">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>%s</title>\n<style>%s</style>\n</head>\n<body class=\"%s\">\n"
        '<div class="sheet">\n%s\n%s\n</div>\n</body>\n</html>\n'
    ) % (html.escape(title or "歌词"), CSS,
         ("gothic" if gothic else "serif") + (" compact" if compact else ""),
         h1, "\n".join(body))


# --------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------
BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def find_browser():
    for p in BROWSERS:
        if os.path.exists(p):
            return p
    return None


def html_to_pdf(html_path, pdf_path):
    exe = find_browser()
    if not exe:
        return False, "未找到 Edge / Chrome，无法导出 PDF（HTML 已生成）。"
    url = "file:///" + os.path.abspath(html_path).replace("\\", "/")
    cmd = [exe, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
           "--virtual-time-budget=3000", "--print-to-pdf=" + os.path.abspath(pdf_path), url]
    try:
        subprocess.run(cmd, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        return False, "调用浏览器失败：%s" % e
    if os.path.exists(pdf_path) and os.path.getsize(pdf_path) > 0:
        return True, "PDF 已生成。"
    return False, "PDF 生成失败（HTML 已生成）。"


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def _capped(fn, seconds, log=None, label="步骤"):
    """在 daemon 线程里跑 fn，超时就放弃（防止网络卡死整个界面）"""
    import queue as _q
    import threading as _th
    box = _q.Queue()

    def run():
        try:
            box.put((True, fn()))
        except Exception as e:                       # noqa: BLE001
            box.put((False, e))

    th = _th.Thread(target=run, daemon=True)
    th.start()
    th.join(seconds)
    if th.is_alive():
        if log:
            log("%s超时（%d 秒），已跳过" % (label, seconds))
        return False, None
    ok, val = box.get()
    if not ok:
        raise val
    return True, val


def convert(txt_path=None, title="", show_zh=False, make_pdf=True,
            out_dir=None, mode="auto", verbose=False, gothic=False,
            compact=False, use_ai=False, ai_cfg=None, log=None, use_site=None,
            text=None, stem=None):
    if text is None:
        text, enc = read_text(txt_path)
        src_name = os.path.basename(txt_path)
    else:
        enc, src_name = "剪贴板", (stem or "粘贴歌词") + ".txt"
    if use_site is None:
        use_site = bool(load_settings().get("site", False))
    if log:
        log("解析歌词…")
    ai_ready0 = bool(use_ai and ai_annotate is not None and ai_cfg and ai_annotate.is_ready(ai_cfg))
    text = normalize_japanese(text)
    blocks = parse_lines(text, mode)

    # 只在「会被保留的日文行」里找非日文字符（中文翻译行里的简体字不用管）
    jp_only = "".join(b["text"] for b in blocks if b["type"] == "jp")
    bad_chars = sorted({ch for ch in jp_only if not ch.isspace() and not _jp_char_ok(ch)})
    if bad_chars and ai_ready0:
        if log:
            log("识别非日文字符 %d 个…" % len(bad_chars))
        learned = {}
        try:
            ok, learned = _capped(
                lambda: ai_annotate.learn_kanji_map(bad_chars[:20], ai_cfg),
                25, log, "识别非日文字符")
            if not ok:
                learned = {}
        except Exception:
            learned = {}
        learned = {k: v for k, v in (learned or {}).items()
                   if not _jp_char_ok(k) and _jp_char_ok(v)}
        if learned:
            S2JP.update(learned)
            cm = load_char_map()
            cm.update(learned)
            save_char_map(cm)
            text = normalize_japanese(text)
            blocks = parse_lines(text, mode)
            notes.append("自动识别简体字 %d 个" % len(learned))
    ann = Annotator()
    blocks, dropped = dedupe_latin_lines(blocks, ann)

    inline = {}
    jp_no = 0
    for b in blocks:
        if b["type"] == "jp":
            jp_no += 1
            b["text"], pairs = split_inline_furigana(b["text"])
            for k, r in pairs:
                inline[(jp_no, k)] = r

    lines = [b["text"] for b in blocks if b["type"] == "jp"]
    tokens_by_line = [ann.line_tokens(l) for l in lines]
    local_pairs = ann.line_pairs(lines)

    inline_over = {}
    by_line = {}
    for (ln, kanji), kana in inline.items():
        by_line.setdefault(ln, {})[kanji] = kana
    for ln, imap in by_line.items():
        for surf, is_cjk in tokens_by_line[ln - 1]:
            if not is_cjk:
                continue
            # 按字符拼：命中的汉字段用行内假名，其余（送假名）原样保留
            out, i, hit = [], 0, False
            while i < len(surf):
                matched = False
                for L in range(min(4, len(surf) - i), 0, -1):
                    seg = surf[i:i + L]
                    if seg in imap and all(has_cjk(c) for c in seg):
                        out.append(imap[seg])
                        i += L
                        matched = hit = True
                        break
                if not matched:
                    out.append(surf[i])
                    i += 1
            rd = "".join(out)
            if hit and rd and not any(has_cjk(c) for c in rd):
                inline_over[(ln, surf)] = rd

    base = stem or os.path.splitext(os.path.basename(txt_path or "lyrics"))[0]
    if not (title or "").strip():
        title = base                      # 没填标题时，默认用歌名
    if out_dir is None:
        out_dir = output_dir_for(txt_path) if txt_path else os.path.join(default_out_root(), base)
    os.makedirs(out_dir, exist_ok=True)

    overrides, rows, notes = {}, [], []
    ai_keys, site_keys = set(), set()
    site_info = None
    ai_ready = bool(use_ai and ai_annotate is not None and ai_cfg and ai_annotate.is_ready(ai_cfg))

    # ---------- ① 词典 + AI 四判（主流程） ----------
    if ai_ready:
        try:
            if log:
                log("AI 初标中…")
            ok, ai1 = _capped(
                lambda: ai_annotate.annotate(lines, tokens_by_line, ai_cfg, log=log),
                120, log, "AI 初标")
            if not ok:
                raise RuntimeError("AI 初标超时")
            disputes = []
            for key in sorted(local_pairs):
                surf = key[1]
                l = norm_reading(surf, local_pairs[key])
                a = norm_reading(surf, ai1.get(key, ""))
                if a and l and a != l:
                    disputes.append({
                        "line": key[0], "word": surf,
                        "context": lines[key[0] - 1],
                        "A": kata_to_hira(local_pairs[key]),
                        "B": ai1[key],
                    })
            decisions = {}
            if disputes:
                if log:
                    log("AI 裁决冲突 %d 处（双模型 × 双顺序）…" % len(disputes))
                decisions = _arbitrate_robust(disputes, ai_cfg, log=log)
            overrides, rows = merge_readings(local_pairs, ai1, decisions, lines)
            ai_keys = set(overrides)
            notes.append("AI 校注：%d 个词，冲突 %d 处，改写 %d 处" % (
                len(rows), len(disputes), sum(1 for r in rows if r["changed"])))
        except Exception as e:
            notes.append("AI 校对失败，改用本地词典：%s" % e)
            if log:
                log(str(e))

    # ---------- ② 站点读音交叉验证 ----------
    if use_site and ruby_site is not None:
        try:
            if log:
                log("站点交叉验证…")
            ok, site = _capped(
                lambda: ruby_site.match_song(base, lines, tokens_by_line, log=log),
                45, log, "站点交叉验证")
            if not ok:
                site = None
        except Exception as e:
            site = None
            if log:
                log("站点匹配失败：%s" % e)
        if site:
            site_info = site
            same, conflicts = 0, []
            for k, rd in site["readings"].items():
                ln_s, w = k.split("\x1f")
                key = (int(ln_s), w)
                cur = overrides.get(key)
                if not cur:
                    cur = kata_to_hira(local_pairs.get(key, "") or "")
                if not cur:
                    continue
                na, nb = norm_reading(w, cur), norm_reading(w, rd)
                # 站点按「汉字」给读音，我们按「词」给（可能多带送假名），前缀相同就算一致
                if na == nb or (na and nb and (na.startswith(nb) or nb.startswith(na))):
                    same += 1
                else:
                    conflicts.append({
                        "line": key[0], "word": w,
                        "context": lines[key[0] - 1],
                        "A": cur, "B": rd, "key": key,
                    })
            adopted = 0
            adopted_rows = []
            if conflicts and ai_ready:
                if log:
                    log("站点与 AI 不一致 %d 处，交裁决…" % len(conflicts))
                dec = _arbitrate_robust(
                    [{k: v for k, v in c.items() if k != "key"} for c in conflicts],
                    ai_cfg, log=None)
                for c in conflicts:
                    d = dec.get((c["line"], c["word"]), "?")
                    if d == "B":                     # 站点胜出
                        overrides[c["key"]] = c["B"]
                        site_keys.add(c["key"])
                        adopted += 1
                        adopted_rows.append((c["line"], c["word"], c["A"], c["B"]))
            elif conflicts:
                for c in conflicts:                  # 没有 AI 时以站点为准
                    overrides[c["key"]] = c["B"]
                    site_keys.add(c["key"])
                    adopted += 1
                    adopted_rows.append((c["line"], c["word"], c["A"], c["B"]))
            notes.append("站点交叉验证：一致 %d 处，冲突 %d 处，采纳站点 %d 处（相似度 %.2f）" % (
                same, len(conflicts), adopted, site["similarity"]))

    # ---------- ③ 歌词自带假名（优先于站点/AI） ----------
    if inline_over:
        overrides.update(inline_over)
        notes.append("歌词自带假名 %d 处" % len(inline_over))

    # ---------- ③ 人工修订（最高优先级） ----------
    man_path = os.path.join(out_dir, base + ".标注.json")
    manual = load_manual(man_path)
    if manual:
        overrides.update(manual)
        notes.append("人工修订 %d 处" % len(manual))

    # 漏标兜底：渲染前先找没有 ruby 的汉字，能补就补
    missing = missing_kanji_tokens(ann, lines, overrides)
    if missing and ai_ready:
        if log:
            log("补标未注音的词 %d 个…" % len(missing))
        try:
            ok, filled = _capped(
                lambda: ai_annotate.fill_readings(lines, missing, ai_cfg),
                60, log, "补标未注音")
            applied = 0
            for ln, w, rd in (filled or []):
                if (ln, w) in [(m[0], m[1]) for m in missing]:
                    overrides[(ln, w)] = rd
                    applied += 1
            if applied:
                notes.append("自动补标 %d 处" % applied)
                for r in rows:
                    if r.get("conf") == "未收录" and (r["line"], r["word"]) in overrides:
                        r["conf"] = "AI补标"
        except Exception:
            pass
        missing = missing_kanji_tokens(ann, lines, overrides)
    if missing:
        notes.append("未注音汉字 %d 处（见报告）" % len(missing))

    suspicious = validate_readings(local_pairs, overrides, lines)
    if suspicious:
        notes.append("自动校验：%d 处可疑（见报告）" % len(suspicious))

    if log:
        log("排版生成 HTML…")
    html_path = os.path.join(out_dir, base + ".假名.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(build_html(blocks, ann, title, show_zh, gothic, compact, overrides))

    try:
        save_manual(man_path, local_pairs, overrides, manual, site_keys, ai_keys, lines)
    except Exception as e:
        if log:
            log("标注表写入失败：%s" % e)

    msgs = ["已读取 %s（编码 %s）" % (src_name, enc)]
    if dropped:
        msgs.append("去掉重复的罗马字行 %d 行" % dropped)
    msgs += ["HTML → %s" % html_path] + notes

    rp = os.path.join(out_dir, base + ".注音校对.txt")
    if rows or (site_info and site_keys) or suspicious:
        stats = "含汉字的词 %d 个；AI 改写 %d 处；站点采纳 %d 处" % (
            len(rows), sum(1 for r in rows if r["changed"]), len(site_keys))
        write_report(rp, rows, stats, adopted_rows if site_info else None)
        if suspicious:
            with open(rp, "a", encoding="utf-8") as f:
                f.write("\n⑤ 自动校验可疑项（%d 处，建议人工过一眼）\n" % len(suspicious))
                for s in suspicious:
                    f.write("  第 %d 行  %s：%s（%s；词典 %s）\n" % (
                        s["line"], s["word"], s["reading"], s["reason"], s["local"]))
        if missing:
            with open(rp, "a", encoding="utf-8") as f:
                f.write("\n⑥ 未注音的词（%d 处，建议人工补）\n" % len(missing))
                for ln, w in missing[:40]:
                    f.write("  第 %d 行  %s\n" % (ln, w))
        msgs.append("校对报告 → %s" % rp)
    elif os.path.exists(rp):
        try:
            os.remove(rp)
        except Exception:
            pass

    pdf_path = None
    if make_pdf:
        pdf_path = os.path.join(out_dir, base + ".假名.pdf")
        if log:
            log("打印 PDF…")
        ok, m = html_to_pdf(html_path, pdf_path)
        msgs.append(("PDF → %s" % pdf_path) if ok else m)

    if verbose:
        for i, ln in enumerate(lines, 1):
            print(ann.plain_furigana(ln, overrides, i))

    return html_path, pdf_path, msgs


def load_manual(path):
    """读取人工修订表：{"entries":[{"line","word","reading","source"}]} → {(行,词): 读音}"""
    out = {}
    if not path or not os.path.exists(path):
        return out
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        for e in data.get("entries", []):
            if e.get("source") == "manual" and e.get("reading"):
                out[(int(e["line"]), e["word"])] = e["reading"]
    except Exception:
        pass
    return out


def save_manual(path, local_pairs, overrides, manual, site_keys, ai_keys, lines):
    """把每个词的最终读音写成可编辑的标注表（保留人工修订值）"""
    entries = []
    for key in sorted(local_pairs):
        ln, w = key
        if key in manual:
            rd, src = manual[key], "manual"
        elif key in overrides:
            rd = overrides[key]
            src = "site" if key in site_keys else ("ai" if key in ai_keys else "dict")
        else:
            rd = kata_to_hira(local_pairs[key] or "")
            src = "dict"
        if not rd or rd == "*":
            continue
        entries.append({
            "line": ln, "word": w, "reading": rd, "source": src,
            "context": lines[ln - 1] if 1 <= ln <= len(lines) else "",
        })
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "entries": entries}, f, ensure_ascii=False, indent=1)


# --------------------------------------------------------------------------
# 批量
# --------------------------------------------------------------------------
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")


def load_settings():
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(d):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def desktop_dir():
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        # CSIDL_DESKTOP = 0
        ctypes.windll.shell32.SHGetFolderPathW(None, 0, None, 0, buf)
        if buf.value:
            return buf.value
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def paste_out_root():
    s = (load_settings().get("out_root") or "").strip()
    if s and os.path.isdir(s):
        return s
    cand = os.path.join(desktop_dir(), "歌词", "标注版")
    if os.path.isdir(cand):
        return cand
    return os.path.join(desktop_dir(), "歌词库")


RE_KANA = re.compile(r"[\u3040-\u30FF]")
CREDIT_RE = re.compile(
    r"^\s*(作词|作詞|作曲|编曲|編曲|制作人|製作人|混音|母带|母帶|原唱|演唱|歌手|"
    r"词|曲|录音|錄音|和声|和聲|监制|監製|出品|发行|發行|OP|SP)\s*[:：]")


def _has_kana(s):
    return bool(RE_KANA.search(s))


def _split_paren(s):
    m = re.match(r"^(.*?)[（(](.*?)[）)]\s*$", s.strip())
    if m:
        return [m.group(1).strip(), m.group(2).strip()]
    return [s.strip()]


def _pick_jp_title(cands):
    best, best_score = "", -1
    for c in cands:
        for part in _split_paren(c):
            if not part:
                continue
            score = 0
            if _has_kana(part):
                score = 2
            elif any("\u4e00" <= ch <= "\u9fff" for ch in part):
                score = 1
            if score > best_score:
                best, best_score = part, score
    return best or (cands[0] if cands else "")


# 简体 → 日文新字体（只收与日文写法不同的常用字；相同的不必列）
S2JP = {
    "间": "間", "终": "終", "见": "見", "识": "識", "说": "説", "语": "語", "门": "門",
    "关": "関", "广": "広", "变": "変", "单": "単", "对": "対", "发": "発", "总": "総",
    "经": "経", "续": "続", "龙": "竜", "颜": "顔", "让": "譲", "读": "読", "听": "聴",
    "铁": "鉄", "驿": "駅", "价": "価", "县": "県", "岁": "歳", "归": "帰", "齿": "歯",
    "儿": "児", "处": "処", "图": "図", "噓": "嘘", "默": "黙", "鬪": "闘", "襯": "襯", "团": "団", "圆": "円", "产": "産", "验": "験",
    "权": "権", "观": "観", "欢": "歓", "转": "転", "轻": "軽", "卖": "売", "带": "帯",
    "证": "証", "译": "訳", "释": "釈", "据": "拠", "举": "挙", "择": "択", "扩": "拡",
    "摄": "摂", "样": "様", "检": "検", "显": "顕", "弹": "弾", "从": "従", "征": "徴",
    "德": "徳", "惠": "恵", "恶": "悪", "恼": "悩", "脑": "脳", "脏": "臓", "泪": "涙",
    "满": "満", "济": "済", "烧": "焼", "营": "営", "牺": "犠", "奖": "奨", "叠": "畳",
    "稳": "穏", "纵": "縦", "继": "継", "肃": "粛", "艺": "芸", "药": "薬", "丰": "豊",
    "赞": "賛", "录": "録", "铸": "鋳", "险": "険", "隐": "隠", "杂": "雑", "灵": "霊",
    "头": "頭", "风": "風", "飞": "飛", "马": "馬", "惊": "驚", "鱼": "魚", "鸟": "鳥",
    "鸣": "鳴", "丽": "麗", "龟": "亀", "为": "為", "应": "応", "战": "戦", "圣": "聖",
    "几": "幾", "亚": "亜", "压": "圧", "现": "現", "环": "環", "画": "画", "称": "称",
    "时": "時", "实": "実", "际": "際", "无": "無", "开": "開", "问": "問", "闻": "聞",
    "场": "場", "爱": "愛", "梦": "夢", "觉": "覚", "记": "記", "话": "話", "过": "過",
    "还": "還", "这": "這", "备": "備", "极": "極", "机": "機", "电": "電", "东": "東",
    "车": "車", "长": "長", "复": "復", "导": "導", "岁": "歳", "师": "師", "战": "戦",
    "远": "遠", "强": "強", "银": "銀", "钱": "銭", "张": "張", "岛": "島", "响": "響",
    "园": "園", "业": "業", "树": "樹", "旧": "旧", "归": "帰", "兰": "蘭",
    "给": "給", "络": "絡", "统": "統", "绝": "絶", "绩": "績", "绪": "緒", "维": "維",
    "绿": "緑", "缓": "緩", "编": "編", "缘": "縁", "网": "網", "罗": "羅", "罚": "罰",
    "义": "義", "习": "習", "书": "書", "买": "買", "亲": "親", "亿": "億", "仅": "僅",
    "仓": "倉", "仪": "儀", "众": "衆", "优": "優", "伟": "偉", "传": "伝", "伤": "傷",
    "伪": "偽", "伦": "倫", "侧": "側", "侨": "僑", "偿": "償", "储": "儲", "兰": "蘭",
    "兴": "興", "兽": "獣", "冈": "岡", "册": "冊", "军": "軍", "农": "農", "冯": "馮",
    "冲": "衝", "决": "決", "况": "況", "冻": "凍", "净": "浄", "准": "準", "凉": "涼",
    "减": "減", "凑": "湊", "凤": "鳳", "凭": "憑", "凯": "凱", "击": "撃", "划": "劃",
    "刘": "劉", "则": "則", "刚": "剛", "创": "創", "删": "削", "别": "別", "剂": "剤",
    "剐": "剮", "剑": "剣", "剧": "劇", "剩": "剰", "劝": "勧", "办": "弁", "务": "務",
    "动": "動", "励": "励", "劲": "勁", "劳": "労", "势": "勢", "勋": "勲", "匀": "均",
    "匮": "匱", "华": "華", "协": "協", "单": "単", "卢": "盧", "卫": "衛", "却": "却",
    "厂": "廠", "厅": "庁", "历": "歴", "厉": "厲", "厌": "厭", "厕": "厠", "县": "県",
    "发": "発", "双": "双", "变": "変", "叙": "叙", "叶": "葉", "号": "号", "叹": "嘆",
    "叼": "叼", "叽": "嘰", "吁": "吁", "吃": "吃", "各": "各", "合": "合", "吉": "吉",
    "吊": "吊", "同": "同", "名": "名", "后": "後", "吐": "吐", "向": "向", "吓": "嚇",
    "吕": "呂", "吗": "嗎", "君": "君", "吝": "吝", "吞": "呑", "吟": "吟", "吠": "吠",
    "否": "否", "吧": "吧", "吨": "噸", "吩": "吩", "含": "含", "听": "聴", "启": "啓",
    "吱": "吱", "吴": "呉", "吵": "吵", "吸": "吸", "吹": "吹", "吻": "吻", "吼": "吼",
    "吾": "吾", "呀": "呀", "呃": "呃", "呆": "呆", "呈": "呈", "告": "告", "呕": "嘔",
    "员": "員", "呜": "鳴", "呢": "呢", "周": "周", "味": "味", "呵": "呵", "呶": "呶",
    "呷": "呷", "呸": "呸", "呻": "呻", "呼": "呼", "命": "命", "咀": "咀", "咄": "咄",
    "咆": "咆", "咛": "嚀", "咝": "噝", "咣": "咣", "咤": "咤", "咦": "咦", "咧": "咧",
    "咨": "咨", "咩": "咩", "咪": "咪", "咫": "咫", "咬": "咬", "咯": "咯", "咱": "咱",
}


# 繁体 → 日文新字体（只收「和日文写法不同」的常用字）
T2JP = {
    "當": "当", "獨": "独", "體": "体", "內": "内", "步": "歩", "每": "毎", "黑": "黒",
    "聲": "声", "萬": "万", "覺": "覚", "專": "専", "傳": "伝", "兩": "両", "壞": "壊",
    "壯": "壮", "壽": "寿", "奧": "奥", "姬": "姫", "實": "実", "廳": "庁", "斷": "断",
    "淺": "浅", "淨": "浄", "爭": "争", "眞": "真", "莊": "荘", "號": "号", "覽": "覧",
    "讚": "賛", "與": "与", "戶": "戸", "亞": "亜", "寬": "寛", "郞": "郎", "卽": "即",
    "說": "説", "説": "説", "戰": "戦", "關": "関", "廣": "広", "變": "変", "單": "単",
    "對": "対", "發": "発", "總": "総", "經": "経", "續": "続", "龍": "竜", "顏": "顔",
    "讓": "譲", "讀": "読", "寫": "写", "聽": "聴", "鐵": "鉄", "驛": "駅", "價": "価",
    "畫": "画", "區": "区", "醫": "医", "會": "会", "學": "学", "樂": "楽", "氣": "気",
    "縣": "県", "歲": "歳", "歸": "帰", "齒": "歯", "兒": "児", "處": "処", "圖": "図",
    "團": "団", "圓": "円", "國": "国", "參": "参", "產": "産", "驗": "験", "權": "権",
    "觀": "観", "歡": "歓", "轉": "転", "輕": "軽", "數": "数", "點": "点", "黨": "党",
    "燈": "灯", "賣": "売", "屆": "届", "帶": "帯", "滯": "滞", "稱": "称", "證": "証",
    "譽": "誉", "譯": "訳", "釋": "釈", "據": "拠", "擧": "挙", "擔": "担", "拜": "拝",
    "擇": "択", "擴": "拡", "攝": "摂", "敎": "教", "晝": "昼", "條": "条", "樣": "様",
    "橫": "横", "檢": "検", "歐": "欧", "殘": "残", "顯": "顕", "彈": "弾", "從": "従",
    "徵": "徴", "德": "徳", "惠": "恵", "惡": "悪", "惱": "悩", "腦": "脳", "臟": "臓",
    "膽": "胆", "屬": "属", "淚": "涙", "溫": "温", "滿": "満", "濕": "湿", "濟": "済",
    "灣": "湾", "燒": "焼", "煙": "煙", "營": "営", "犧": "犠", "狀": "状", "獻": "献",
    "獎": "奨", "疊": "畳", "盜": "盗", "祕": "秘", "穩": "穏", "縱": "縦", "繼": "継",
    "肅": "粛", "臺": "台", "舊": "旧", "藝": "芸", "藥": "薬", "蟲": "虫", "裝": "装",
    "觸": "触", "詞": "詞", "認": "認", "語": "語", "請": "請", "論": "論", "諸": "諸",
    "講": "講", "謝": "謝", "識": "識", "議": "議", "護": "護", "豐": "豊", "賓": "賓",
    "賞": "賞", "賢": "賢", "質": "質", "購": "購", "贊": "賛", "軟": "軟", "較": "較",
    "載": "載", "輪": "輪", "輸": "輸", "辭": "辞", "農": "農", "邊": "辺", "鄉": "郷",
    "錄": "録", "鑄": "鋳", "開": "開", "陰": "陰", "陽": "陽", "隊": "隊", "階": "階",
    "險": "険", "隱": "隠", "雜": "雑", "離": "離", "難": "難", "雲": "雲", "電": "電",
    "靈": "霊", "靜": "静", "頂": "頂", "項": "項", "順": "順", "須": "須", "預": "預",
    "領": "領", "頭": "頭", "頻": "頻", "題": "題", "額": "額", "願": "願", "類": "類",
    "顧": "顧", "風": "風", "飛": "飛", "飲": "飲", "飯": "飯", "飼": "飼", "飽": "飽",
    "飾": "飾", "養": "養", "餘": "余", "館": "館", "馬": "馬", "驚": "驚", "魚": "魚",
    "鳥": "鳥", "鳴": "鳴", "麗": "麗", "龜": "亀", "聖": "聖", "與": "与", "爲": "為",
    "爲": "為", "屆": "届", "幾": "幾", "廣": "広", "應": "応", "戀": "恋", "戰": "戦",
}


CHAR_MAP_PATH = os.path.join(DATA_DIR, "char_map.json")


def load_char_map():
    try:
        with open(CHAR_MAP_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        return {k: v for k, v in d.items() if isinstance(k, str) and isinstance(v, str)}
    except Exception:
        return {}


def save_char_map(d):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(CHAR_MAP_PATH, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _jp_char_ok(ch):
    try:
        ch.encode("cp932")
        return True
    except Exception:
        return False


try:
    S2JP.update(load_char_map())
except Exception:
    pass


def _fold_compat(text):
    """康熙部首/兼容汉字（⼆⼈）折成普通汉字（二人）"""
    if not any(0x2E80 <= ord(c) <= 0x2FDF or 0xF900 <= ord(c) <= 0xFAFF for c in text):
        return text
    out = []
    for c in text:
        o = ord(c)
        if 0x2E80 <= o <= 0x2FDF or 0xF900 <= o <= 0xFAFF:
            out.append(unicodedata.normalize("NFKC", c))
        else:
            out.append(c)
    return "".join(out)


def normalize_japanese(text):
    """把混进来的简体/繁体字换成日文写法（T2JP 无条件查，S2JP 只查非日文字符）"""
    if not text:
        return text
    text = _fold_compat(text)
    out = []
    for ch in text:
        if not _jp_char_ok(ch):
            ch = S2JP.get(ch, ch)
        ch = T2JP.get(ch, ch)
        out.append(ch)
    return "".join(out)


def parse_pasted(text):
    """解析网易云等复制的歌词：返回 (标题, 正文)"""
    text = normalize_japanese(text)
    lines = [l.rstrip() for l in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    head_last = -1
    for i, l in enumerate(lines[:12]):
        if CREDIT_RE.match(l):
            head_last = i
    if head_last >= 0:
        head = [l.strip() for l in lines[:head_last + 1]
                if l.strip() and not CREDIT_RE.match(l)]
        body = lines[head_last + 1:]
    else:
        nonempty = [i for i, l in enumerate(lines) if l.strip()]
        if not nonempty:
            return "", ""
        first = nonempty[0]
        head = [lines[first].strip()]
        start = first + 1
        if len(nonempty) > 1:
            second = nonempty[1]
            if (not _has_kana(lines[first])) and _has_kana(lines[second]) \
                    and len(lines[second].strip()) <= 30:
                head.append(lines[second].strip())
                start = second + 1
        body = lines[start:]
    title = _pick_jp_title([h for h in head if h])
    body = [l for l in body if not CREDIT_RE.match(l)]      # 正文里残留的 作词/作曲 也去掉
    return title, "\n".join(body).strip()


SOURCE_DIR_NAMES = ("原文件", "原稿", "源文件", "歌词原文")


def output_dir_for(txt_path):
    """单首转换时的落盘位置：始终进「标注版/<歌名>/」，不再丢在歌词旁边"""
    txt_path = os.path.abspath(txt_path)
    stem = os.path.splitext(os.path.basename(txt_path))[0]
    d = os.path.dirname(txt_path)
    base = os.path.basename(d)
    parent = os.path.dirname(d)

    if base in SOURCE_DIR_NAMES:                      # 歌词/原文件/x.txt
        return os.path.join(parent, "标注版", stem)
    if base == "标注版":                              # 已经在标注版里，就地
        return d
    if os.path.isdir(os.path.join(parent, "标注版")):  # 同级有标注版
        return os.path.join(parent, "标注版", stem)
    return os.path.join(d, "标注版", stem)             # 兜底：旁边建一个标注版


def default_out_root(src):
    """原文件/xxx.txt → 同级 标注版/"""
    src = os.path.abspath(src)
    parent = os.path.dirname(src)
    cand = os.path.join(parent, "标注版")
    if os.path.abspath(cand) == src:
        cand = src + "_标注版"
    return cand


def convert_batch(src_root, out_root=None, workers=3, log=None, **kw):
    """遍历 src_root 下所有 .txt，逐个输出到 out_root/<相对路径>/<歌名>/"""
    from concurrent.futures import ThreadPoolExecutor

    src_root = os.path.abspath(src_root)
    out_root = os.path.abspath(out_root or default_out_root(src_root))
    files = []
    for dirpath, _, names in os.walk(src_root):
        for n in sorted(names):
            if n.lower().endswith(".txt"):
                files.append(os.path.join(dirpath, n))
    files.sort()

    results = []

    def one(path):
        rel = os.path.relpath(os.path.dirname(path), src_root)
        stem = os.path.splitext(os.path.basename(path))[0]
        dest = os.path.join(out_root, "" if rel == "." else rel, stem)
        os.makedirs(dest, exist_ok=True)
        try:
            hp, pdf, msgs = convert(path, out_dir=dest, log=None, **kw)
            return {"src": path, "dir": dest, "ok": True, "msg": msgs[-1] if msgs else ""}
        except Exception as e:
            return {"src": path, "dir": dest, "ok": False, "msg": str(e)}

    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for r in ex.map(one, files):
            done += 1
            results.append(r)
            if log:
                log("(%d/%d) %s %s" % (done, len(files),
                                       "[OK]" if r["ok"] else "[FAIL]",
                                       os.path.basename(r["src"])))
    return results, out_root


# --------------------------------------------------------------------------
# 图形界面
# --------------------------------------------------------------------------
LAST = {"txt": None}


def run_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    cfg = ai_annotate.load_config() if ai_annotate else {}

    root = tk.Tk()
    root.title("日文歌词假名注音工具")
    root.geometry("760x360")
    try:
        root.tk.call("tk", "scaling", 1.25)
    except Exception:
        pass

    frm = ttk.Frame(root, padding=16)
    frm.pack(fill="both", expand=True)

    v_file = tk.StringVar()
    v_title = tk.StringVar()
    v_pdf = tk.BooleanVar(value=True)
    v_mode = tk.StringVar(value="自动识别（按假名判断）")
    v_font = tk.StringVar(value="明朝体（推荐）")
    v_compact = tk.BooleanVar(value=False)
    v_ai = tk.BooleanVar(value=bool(cfg.get("api_key")))
    v_status = tk.StringVar(value="选择一个 .txt 歌词文件开始。")

    ttk.Label(frm, text="歌词文件").grid(row=0, column=0, sticky="w", pady=4)
    ttk.Entry(frm, textvariable=v_file, width=60).grid(row=0, column=1, columnspan=3, sticky="we", padx=6)

    def choose():
        p = filedialog.askopenfilename(title="选择歌词文件",
                                       filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")])
        if p:
            v_file.set(p)
            v_status.set("已选择：" + os.path.basename(p))

    ttk.Button(frm, text="浏览…", command=choose, width=8).grid(row=0, column=4)

    ttk.Label(frm, text="标题（可选）").grid(row=1, column=0, sticky="w", pady=4)
    ttk.Entry(frm, textvariable=v_title, width=60).grid(row=1, column=1, columnspan=3, sticky="we", padx=6)

    ttk.Label(frm, text="对照方式").grid(row=2, column=0, sticky="w", pady=4)
    ttk.Combobox(frm, textvariable=v_mode, width=24, state="readonly",
                 values=["自动识别（按假名判断）", "全部按日文"]).grid(
        row=2, column=1, sticky="w", padx=6)
    ttk.Label(frm, text="字体").grid(row=2, column=2, sticky="e", padx=(10, 0))
    ttk.Combobox(frm, textvariable=v_font, width=12, state="readonly",
                 values=["明朝体（推荐）", "黑体"]).grid(row=2, column=3, sticky="w", padx=4)

    ttk.Checkbutton(frm, text="AI 双重校注", variable=v_ai).grid(
        row=3, column=1, sticky="w", padx=6, pady=2)
    ttk.Checkbutton(frm, text="导出 PDF", variable=v_pdf).grid(row=3, column=2, sticky="w", pady=2)
    ttk.Checkbutton(frm, text="紧凑排版", variable=v_compact).grid(row=3, column=3, sticky="w", pady=2)

    def open_settings():
        win = tk.Toplevel(root)
        win.title("AI 设置")
        win.geometry("560x260")
        win.transient(root)
        v_base = tk.StringVar(value=cfg.get("base_url", "https://api.deepseek.com/v1"))
        v_model = tk.StringVar(value=cfg.get("model", "deepseek-chat"))
        v_key = tk.StringVar(value=cfg.get("api_key", ""))
        f = ttk.Frame(win, padding=14)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="接口地址（OpenAI 兼容）").grid(row=0, column=0, sticky="w", pady=6)
        ttk.Entry(f, textvariable=v_base, width=52).grid(row=0, column=1, sticky="we", padx=6)
        ttk.Label(f, text="模型名").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(f, textvariable=v_model, width=52).grid(row=1, column=1, sticky="we", padx=6)
        ttk.Label(f, text="API Key").grid(row=2, column=0, sticky="w", pady=6)
        ttk.Entry(f, textvariable=v_key, width=52, show="•").grid(row=2, column=1, sticky="we", padx=6)
        msg = tk.StringVar(value="密钥只保存在本机 ai_config.json 中。")
        ttk.Label(f, textvariable=msg, foreground="#666").grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 8))

        def save():
            cfg["base_url"] = v_base.get().strip()
            cfg["model"] = v_model.get().strip()
            cfg["api_key"] = v_key.get().strip()
            if ai_annotate:
                ai_annotate.save_config(cfg)
            v_ai.set(bool(cfg["api_key"]))
            msg.set("已保存。")
            win.after(600, win.destroy)

        def test():
            if not ai_annotate:
                msg.set("ai_annotate.py 缺失。")
                return
            c2 = {"base_url": v_base.get().strip(), "model": v_model.get().strip(),
                  "api_key": v_key.get().strip()}
            msg.set("测试中…")
            win.update_idletasks()
            try:
                r = ai_annotate.chat(c2, [{"role": "user", "content": "只回复两个字：正常"}])
                msg.set("连接成功：" + r.strip()[:40])
            except Exception as e:
                msg.set("失败：" + str(e)[:120])

        bf = ttk.Frame(f)
        bf.grid(row=4, column=0, columnspan=2, sticky="w", pady=8)
        ttk.Button(bf, text="保存", command=save, width=10).pack(side="left", padx=(0, 8))
        ttk.Button(bf, text="测试连接", command=test, width=12).pack(side="left")
        f.columnconfigure(1, weight=1)

    ttk.Button(frm, text="AI 设置…", command=open_settings, width=10).grid(
        row=3, column=0, sticky="w", padx=(0, 2))

    btns = ttk.Frame(frm)
    btns.grid(row=5, column=0, columnspan=5, sticky="w", pady=(14, 6))

    def set_status(s):
        v_status.set(s)
        try:
            root.update_idletasks()
        except Exception:
            pass

    def worker(path, title, pdf, mode, gothic, compact, use_ai):
        LAST["txt"] = path
        try:
            html_path, pdf_path, msgs = convert(
                path, title, False, pdf, None, mode, gothic=gothic,
                compact=compact, use_ai=use_ai, ai_cfg=cfg, log=set_status)
        except Exception as e:
            root.after(0, lambda: messagebox.showerror("出错", str(e)))
            traceback.print_exc()
            return
        def done():
            v_status.set(" | ".join(os.path.basename(m) for m in msgs))
            if messagebox.askyesno("完成", "\n".join(msgs) + "\n\n现在打开结果吗？"):
                target = pdf_path if (pdf_path and os.path.exists(pdf_path)) else html_path
                os.startfile(target)
        root.after(0, done)

    def do_convert():
        p = v_file.get().strip()
        if not p or not os.path.exists(p):
            messagebox.showwarning("提示", "请先选择歌词文件。")
            return
        mode = {"自动识别（按假名判断）": "auto", "全部按日文": "jp"}[v_mode.get()]
        if v_ai.get() and not (cfg.get("api_key")):
            messagebox.showinfo("提示", "还没有填写 API Key，请先在「AI 设置」里配置。")
            return
        v_status.set("处理中…")
        t = threading.Thread(target=worker, args=(
            p, v_title.get().strip(), v_pdf.get(), mode,
            v_font.get().startswith("黑体"), v_compact.get(),
            v_ai.get() and bool(cfg.get("api_key"))), daemon=True)
        t.start()

    def do_preview():
        p = v_file.get().strip()
        if not p or not os.path.exists(p):
            messagebox.showwarning("提示", "请先选择歌词文件。")
            return
        mode = {"自动识别（按假名判断）": "auto", "全部按日文": "jp"}[v_mode.get()]
        html_path, _, _ = convert(p, v_title.get().strip(), False, False, None, mode,
                                  gothic=v_font.get().startswith("黑体"),
                                  compact=v_compact.get())
        webbrowser.open("file:///" + os.path.abspath(html_path).replace("\\", "/"))

    def do_batch():
        d = filedialog.askdirectory(title="选择歌词文件夹（含 .txt，可含子文件夹）")
        if not d:
            return
        out = default_out_root(d)
        if not messagebox.askyesno(
                "批量转换",
                "源目录：%s\n\n输出到：%s\n（每首歌一个同名文件夹）\n\n开始？" % (d, out)):
            return
        mode = {"自动识别（按假名判断）": "auto", "全部按日文": "jp"}[v_mode.get()]
        gothic = v_font.get().startswith("黑体")
        use_ai = v_ai.get() and bool(cfg.get("api_key"))

        def run():
            res, out_root = convert_batch(
                d, out, 3, title="", show_zh=False, make_pdf=v_pdf.get(),
                mode=mode, gothic=gothic, compact=v_compact.get(),
                use_ai=use_ai, ai_cfg=cfg, log=set_status)
            ok = sum(1 for r in res if r["ok"])

            def done():
                v_status.set("批量完成 %d/%d → %s" % (ok, len(res), out_root))
                messagebox.showinfo("批量完成", "完成 %d/%d 首\n输出：%s" % (ok, len(res), out_root))
                try:
                    os.startfile(out_root)
                except Exception:
                    pass
            root.after(0, done)

        threading.Thread(target=run, daemon=True).start()

    def do_edit():
        p0 = LAST.get("txt") or v_file.get().strip()
        if not p0 or not os.path.exists(p0):
            messagebox.showwarning("提示", "请先生成一次，再来修订。")
            return
        stem = os.path.splitext(os.path.basename(p0))[0]
        jp = os.path.join(output_dir_for(p0), stem + ".标注.json")
        if not os.path.exists(jp):
            messagebox.showwarning("提示", "找不到标注表，请先点「生成」一次。")
            return
        win = tk.Toplevel(root)
        win.title("手动修订读音 — " + stem)
        win.geometry("780x560")
        ttk.Label(win, text="格式：行号 <Tab> 词 <Tab> 读音；只改第三列，保存后自动重新生成",
                  foreground="#666").pack(anchor="w", padx=12, pady=(10, 4))
        box = tk.Text(win, font=("Consolas", 11), undo=True, wrap="none")
        box.pack(fill="both", expand=True, padx=12, pady=4)
        data = json.load(open(jp, encoding="utf-8"))
        for e in data.get("entries", []):
            box.insert("end", "%d\t%s\t%s\n" % (e["line"], e["word"], e["reading"]))

        def save():
            m = {}
            for ln in box.get("1.0", "end").splitlines():
                parts = ln.split("\t")
                if len(parts) >= 3 and parts[2].strip():
                    m[(parts[0].strip(), parts[1].strip())] = parts[2].strip()
            n = 0
            for e in data.get("entries", []):
                k = (str(e["line"]), e["word"])
                if k in m and m[k] != e["reading"]:
                    e["reading"] = m[k]
                    e["source"] = "manual"
                    n += 1
            with open(jp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            win.destroy()
            v_status.set("已保存 %d 处修订，正在重新生成…" % n)
            threading.Thread(target=worker, args=(
                p0, v_title.get().strip(), v_pdf.get(), "auto", False,
                v_compact.get(), False), daemon=True).start()

        ttk.Button(win, text="保存并重新生成", command=save).pack(pady=8)

    def do_paste():
        win = tk.Toplevel(root)
        win.title("粘贴生成 — 从网易云等直接粘贴")
        win.geometry("820x720")

        top = ttk.Frame(win, padding=(12, 10, 12, 4))
        top.pack(fill="x")
        v_title2 = tk.StringVar()
        v_root = tk.StringVar(value=paste_out_root())
        ttk.Label(top, text="标题").grid(row=0, column=0, sticky="w")
        title_entry = ttk.Entry(top, textvariable=v_title2, width=34)
        title_entry.grid(row=0, column=1, sticky="w", padx=6)
        ttk.Label(top, text="保存到").grid(row=0, column=2, sticky="w", padx=(12, 0))
        ttk.Entry(top, textvariable=v_root, width=40).grid(row=0, column=3, sticky="we", padx=6)

        def pick_root():
            d = filedialog.askdirectory(title="选择输出根目录（每首歌一个同名子文件夹）")
            if d:
                v_root.set(d)

        ttk.Button(top, text="浏览…", command=pick_root, width=7).grid(row=0, column=4)
        top.columnconfigure(3, weight=1)

        ttk.Label(win, text="把网易云「复制歌词」的内容整段粘进来（标题、作词作曲会自动去掉，只取日文歌词）",
                  foreground="#666").pack(anchor="w", padx=14, pady=(2, 4))

        frame = ttk.Frame(win)
        frame.pack(fill="both", expand=True, padx=12)
        box = tk.Text(frame, wrap="word", font=("Microsoft YaHei", 10), undo=True)
        sb = ttk.Scrollbar(frame, command=box.yview)
        box.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        box.pack(side="left", fill="both", expand=True)

        state = {"touched": False, "seq": 0}

        def looks_like_lyrics(s):
            ls = [l for l in s.splitlines() if l.strip()]
            if len(ls) < 3:
                return False
            return sum(1 for ch in s if "\u3040" <= ch <= "\u30ff") >= 5

        try:
            clip = root.clipboard_get()
        except Exception:
            clip = ""
        if clip and looks_like_lyrics(clip):        # 剪贴板里是歌词才自动填入
            box.insert("end", clip)

        def ai_title_check():
            if not (ai_annotate and cfg and ai_annotate.is_ready(cfg)):
                return
            head = [l.strip() for l in box.get("1.0", "end").splitlines() if l.strip()][:6]
            if not head:
                return
            state["seq"] += 1
            token = state["seq"]

            def work():
                got = ai_annotate.pick_title(head, cfg)
                if got:
                    got = _pick_jp_title([got]) or got          # 「英（日）」只留日文
                    norm = lambda s: re.sub(r"[\s\W_]+", "", s or "")
                    if not (norm(got) and norm(got) in norm("".join(head))):
                        got = ""                                 # 不在原文里就不采纳
                def apply():
                    if token == state["seq"] and got and not state["touched"]:
                        v_title2.set(got)
                root.after(0, apply)
            threading.Thread(target=work, daemon=True).start()

        def is_url(s):
            s = (s or "").strip()
            return s.startswith("http://") or s.startswith("https://")

        def fill_from_url(url):
            v_status.set("从链接抓取歌词…")

            def work():
                try:
                    got = ruby_site.fetch_lyrics(url.strip().split()[0])
                except Exception as e:
                    root.after(0, lambda: v_status.set("抓取失败：%s" % e))
                    return

                def apply():
                    box.delete("1.0", "end")
                    box.insert("end", got.get("text", ""))
                    if got.get("title") and not state["touched"]:
                        v_title2.set(got["title"])
                    v_status.set("已抓取：%s" % (got.get("title") or url))
                root.after(0, apply)
            threading.Thread(target=work, daemon=True).start()

        def refresh_title(event=None):
            raw = box.get("1.0", "end")
            if ruby_site is not None and is_url(raw):
                fill_from_url(raw)
                return
            try:
                ttl, _ = parse_pasted(raw)
            except Exception:
                ttl = ""
            if ttl and not state["touched"]:
                v_title2.set(ttl)
            ai_title_check()

        box.bind("<<Paste>>", lambda e: win.after(60, refresh_title))
        title_entry.bind("<Key>", lambda e: state.__setitem__("touched", True))
        refresh_title()

        def go():
            raw = box.get("1.0", "end")
            if ruby_site is not None and is_url(raw):
                try:
                    got = ruby_site.fetch_lyrics(raw.strip().split()[0])
                except Exception as e:
                    messagebox.showerror("抓取失败", str(e))
                    return
                raw = got.get("text", "")
                box.delete("1.0", "end")
                box.insert("end", raw)
                if got.get("title") and not state["touched"]:
                    v_title2.set(got["title"])
            ttl, body = parse_pasted(raw)
            ttl = v_title2.get().strip() or ttl
            if not ttl:
                messagebox.showwarning("提示", "没有识别到标题，请手动填写。")
                return
            if not body.strip():
                messagebox.showwarning("提示", "没有识别到歌词正文。")
                return
            root_dir = v_root.get().strip() or paste_out_root()
            out_dir = os.path.join(root_dir, ttl)
            save_settings({"out_root": root_dir})
            win.destroy()
            v_status.set("生成中…")

            def run():
                try:
                    hp, pdf, msgs = convert(
                        text=body, stem=ttl, title=ttl, out_dir=out_dir,
                        make_pdf=True, use_ai=v_ai.get() and bool(cfg.get("api_key")),
                        ai_cfg=cfg, log=set_status)
                except Exception as e:
                    root.after(0, lambda: messagebox.showerror("出错", str(e)))
                    return

                def done():
                    v_status.set(" | ".join(os.path.basename(m) for m in msgs))
                    if messagebox.askyesno("完成", "\n".join(msgs) + "\n\n现在打开 PDF 吗？"):
                        target = pdf if (pdf and os.path.exists(pdf)) else hp
                        os.startfile(target)
                root.after(0, done)

            threading.Thread(target=run, daemon=True).start()

        bar = ttk.Frame(win)
        bar.pack(fill="x", pady=10)
        ttk.Button(bar, text="生成", command=go, width=12).pack(side="left", padx=14)
        ttk.Button(bar, text="取消", command=win.destroy, width=10).pack(side="left")

    def do_help():
        win = tk.Toplevel(root)
        win.title("使用说明")
        win.geometry("820x640")
        frame = ttk.Frame(win)
        frame.pack(fill="both", expand=True)
        txt = tk.Text(frame, wrap="word", font=("Microsoft YaHei", 10),
                      padx=14, pady=12, relief="flat")
        sb = ttk.Scrollbar(frame, command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        body = help_text.HELP if help_text else "使用说明缺失。"
        txt.insert("end", body)
        txt.configure(state="disabled")

    ttk.Button(btns, text="粘贴生成…", command=do_paste, width=14).pack(side="left", padx=(0, 8))
    ttk.Button(btns, text="使用说明", command=do_help, width=12).pack(side="left", padx=(0, 8))
    ttk.Button(btns, text="生成", command=do_convert, width=12).pack(side="left", padx=(0, 8))
    ttk.Button(btns, text="仅预览", command=do_preview, width=12).pack(side="left", padx=(0, 8))
    ttk.Button(btns, text="批量转换…", command=do_batch, width=14).pack(side="left", padx=(0, 8))
    ttk.Button(btns, text="修订读音…", command=do_edit, width=14).pack(side="left")

    ttk.Label(frm, textvariable=v_status, foreground="#555").grid(
        row=6, column=0, columnspan=5, sticky="w", pady=(8, 0))
    ttk.Label(frm, foreground="#888",
              text="空行=段落；中文行会被忽略；产出统一写到「标注版/歌名/」；AI 校注需先在「AI 设置」填 Key。").grid(
        row=7, column=0, columnspan=5, sticky="w", pady=(10, 0))

    frm.columnconfigure(1, weight=1)
    frm.columnconfigure(2, weight=1)
    root.mainloop()


def main():
    ap = argparse.ArgumentParser(description="日文歌词假名注音工具")
    ap.add_argument("-i", "--input", help="歌词 txt 文件")
    ap.add_argument("-t", "--title", default="", help="标题（可选）")
    ap.add_argument("--with-zh", action="store_true", help="保留中文翻译行（默认丢弃）")
    ap.add_argument("--pdf", action="store_true", help="同时导出 PDF")
    ap.add_argument("-o", "--out", default=None, help="输出目录")
    ap.add_argument("--mode", default="auto", choices=["auto", "jp", "zh"], help="解析模式")
    ap.add_argument("--print", action="store_true", help="在终端打印带读法的歌词")
    ap.add_argument("--gothic", action="store_true", help="使用黑体（默认明朝体）")
    ap.add_argument("--compact", action="store_true", help="紧凑排版")
    ap.add_argument("--ai", action="store_true", help="启用 AI 双重校注")
    ap.add_argument("--site", action="store_true", help="联网查 UtaTen 歌词站做交叉验证（默认关闭）")
    ap.add_argument("--no-site", action="store_true", help="(兼容旧参数) 不查歌词站")
    ap.add_argument("--api-base", default=None, help="接口地址，如 https://api.deepseek.com/v1")
    ap.add_argument("--api-model", default=None, help="模型名，如 deepseek-flash")
    ap.add_argument("--api-key", default=None, help="API Key（也可写在 ai_config.json）")
    ap.add_argument("--out-root", default=None, help="批量：输出根目录（默认同级「标注版」）")
    ap.add_argument("--workers", type=int, default=3, help="批量：同时处理几个文件")
    ap.add_argument("--no-pdf", action="store_true", help="批量：不生成 PDF")
    args = ap.parse_args()

    if not args.input:
        run_gui()
        return

    cfg = ai_annotate.load_config() if ai_annotate else {}
    if args.api_base:
        cfg["base_url"] = args.api_base
    if args.api_model:
        cfg["model"] = args.api_model
    if args.api_key:
        cfg["api_key"] = args.api_key

    # ---- 批量：目录 ----
    if args.input.startswith("http://") or args.input.startswith("https://"):
        if ruby_site is None:
            print("缺少 ruby_site.py，无法抓取链接。")
            return
        got = ruby_site.fetch_lyrics(args.input)
        title = args.title or got.get("title") or "lyrics"
        print("已抓取：%s（%s）" % (title, got.get("artist", "")))
        html_path, pdf_path, msgs = convert(
            text=got.get("text", ""), stem=title, title=title, out_dir=args.out,
            mode=args.mode, verbose=args.print, gothic=args.gothic,
            compact=args.compact, make_pdf=not args.no_pdf,
            use_ai=args.ai, ai_cfg=cfg, log=print,
            use_site=True if args.site else (False if args.no_site else None))
        for m in msgs:
            print(m)
        return

    if os.path.isdir(args.input):
        t0 = time.time()
        res, out_root = convert_batch(
            args.input, args.out_root, args.workers,
            title="", show_zh=args.with_zh, make_pdf=not args.no_pdf,
            mode=args.mode, gothic=args.gothic, compact=args.compact,
            use_ai=args.ai, ai_cfg=cfg, log=print,
        use_site=True if args.site else (False if args.no_site else None))
        ok = sum(1 for r in res if r["ok"])
        print("\n完成 %d/%d 首，用时 %.1fs" % (ok, len(res), time.time() - t0))
        print("输出目录：%s" % out_root)
        for r in res:
            if not r["ok"]:
                print("  失败：%s → %s" % (os.path.basename(r["src"]), r["msg"]))
        return

    html_path, pdf_path, msgs = convert(
        args.input, args.title, args.with_zh, args.pdf, args.out, args.mode,
        verbose=args.print, gothic=args.gothic, compact=args.compact,
        use_ai=args.ai, ai_cfg=cfg, log=print,
        use_site=True if args.site else (False if args.no_site else None))
    for m in msgs:
        print(m)


if __name__ == "__main__":
    main()
