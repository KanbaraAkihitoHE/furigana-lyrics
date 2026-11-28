# -*- coding: utf-8 -*-
"""
AI 辅助注音（可选）
==================
用任意 OpenAI 兼容接口（DeepSeek / OpenAI / Moonshot / 智谱 等）做两件事：

  1. annotate()   给每个含汉字的词标读音（AI 初标）
  2. arbitrate()  当 AI 与本地词典读音不一致时，把"二选一"交给 AI 结合上下文裁决

主程序再按"本地 + AI 初标 + AI 裁决"得到最终读音，并输出校对报告。
"""

import json
import os
import sys
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

FROZEN = getattr(sys, "frozen", False)
HERE = (os.path.join(os.environ.get("APPDATA", os.path.dirname(sys.executable)), "假名歌词工具")
        if FROZEN else os.path.dirname(os.path.abspath(__file__)))
try:
    os.makedirs(HERE, exist_ok=True)
except Exception:
    pass
CONFIG_PATH = os.path.join(HERE, "ai_config.json")

DEFAULT_CONFIG = {
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-flash",
    "arbiter_model": "deepseek-v4-pro",   # 第二个模型，用于冲突交叉裁决
    "thinking": "disabled",               # 关闭推理，速度提升 10 倍以上
    "api_key": "",
}


# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------
def load_config(path=None):
    path = path or CONFIG_PATH
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:
            pass
    return cfg


def save_config(cfg, path=None):
    path = path or CONFIG_PATH
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def is_ready(cfg):
    return bool(cfg.get("api_key") and cfg.get("base_url") and cfg.get("model"))


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
def chat(cfg, messages, timeout=30, retries=1):
    url = cfg["base_url"].rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    payload = {"model": cfg["model"], "messages": messages,
               "temperature": 0, "stream": False}
    if cfg.get("thinking") == "disabled":
        payload["thinking"] = {"type": "disabled"}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json",
               "Authorization": "Bearer " + cfg["api_key"]}
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            obj = json.loads(raw)
            return obj["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            last = "HTTP %s %s %s" % (e.code, e.reason, body)
            if e.code in (400, 401, 403, 404):
                break
        except Exception as e:
            last = str(e)
        time.sleep(1.5 * (i + 1))
    raise RuntimeError("调用 AI 失败：%s" % last)


def _extract_json(text):
    if not text:
        return []
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    starts = [i for i in (t.find("["), t.find("{")) if i >= 0]
    if not starts:
        return []
    start = min(starts)
    for end in range(len(t), start, -1):
        try:
            obj = json.loads(t[start:end])
        except Exception:
            continue
        if isinstance(obj, list):
            return obj
        if isinstance(obj, dict):
            for v in obj.values():
                if isinstance(v, list):
                    return v
            return [obj]
    return []


def _norm_items(items):
    out = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            line = int(it.get("line"))
        except Exception:
            continue
        word = str(it.get("word") or "").strip()
        rd = str(it.get("reading") or "").strip()
        if word and rd:
            out[(line, word)] = rd
    return out


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield i, seq[i:i + n]


def _fix_line_no(ln, start, size):
    if start < ln <= start + size:
        return ln
    if 1 <= ln <= size:
        return start + ln
    return None


# --------------------------------------------------------------------------
# 一、AI 初标
# --------------------------------------------------------------------------
SYS = ("你是日语歌词注音专家。严格遵守格式要求，只输出 JSON，不写解释。"
       "读音一律用平假名，不要片假名、不要罗马字。")

PROMPT_1 = """下面是日语歌词。每一行里，需要注音的**词已经分好并加了 #编号**，例如：

[1] 夜空#1 に 光る#2 星#3 を 数え#4 て

请为每一个带编号的词给出它在**这首歌词语境**下的平假名读音，要求：
1. 含送假名（例如 光る → ひかる），全部用平假名，不要片假名；
2. 结合上下文判断多音字、连浊、特殊读法、人名地名；
3. 每个编号都要给出，一个都不能漏，顺序不限。

只输出 JSON 数组，格式：
{"line": 1, "idx": 1, "reading": "よぞら"}

歌词：
%s"""


def _annotate_chunk(arg):
    lines, tokens_by_line, start, end, cfg = arg
    body = []
    for i in range(start, end):
        parts, k = [], 0
        for surf, is_cjk in tokens_by_line[i]:
            if is_cjk:
                k += 1
                parts.append("%s#%d" % (surf, k))
            else:
                parts.append(surf)
        body.append("[%d] %s" % (i + 1, " ".join(parts)))
    prompt = PROMPT_1 % "\n".join(body)
    text = chat(cfg, [{"role": "system", "content": SYS},
                      {"role": "user", "content": prompt}])
    got = {}
    for it in _extract_json(text):
        if not isinstance(it, dict):
            continue
        try:
            ln, idx = int(it["line"]), int(it["idx"])
            rd = str(it.get("reading") or "").strip()
        except Exception:
            continue
        if not (start < ln <= end and rd):
            continue
        cjk = [s for s, c in tokens_by_line[ln - 1] if c]
        if 1 <= idx <= len(cjk):
            got[(ln, cjk[idx - 1])] = rd
    return start, end, got


def annotate(lines, tokens_by_line, cfg, chunk=36, log=None, workers=4):
    """lines: 每行文本；tokens_by_line: [[(surface, 是否含汉字), ...], ...]
    多个分块并行请求（结果与串行完全一致，只是更快）"""
    n_all = len(lines)
    jobs = [(lines, tokens_by_line, s, min(s + chunk, n_all), cfg)
            for s in range(0, n_all, chunk)]
    result = {}
    if len(jobs) <= 1 or workers <= 1:
        outs = [_annotate_chunk(j) for j in jobs]
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(jobs))) as ex:
            outs = list(ex.map(_annotate_chunk, jobs))
    for start, end, got in sorted(outs, key=lambda x: x[0]):
        result.update(got)
        if log:
            log("AI 初标：第 %d-%d 行，回收 %d 条" % (start + 1, end, len(got)))
    return result


# --------------------------------------------------------------------------
# 二、读音冲突裁决（A/B 二选一）
# --------------------------------------------------------------------------
PROMPT_ARB_HEAD = """下面是若干"读音二选一"的题目。每题给出一个词在当前歌词句子中的两种可能读音 A、B，
请结合上下文（歌词语境、固定搭配、人名地名）判断哪个正确。

"""

PROMPT_ARB_ITEM = """[%(n)d] 句子：%(ctx)s
     词：%(w)s      A：%(a)s      B：%(b)s

"""

PROMPT_ARB_TAIL = """只输出 JSON 数组，元素形如：
{"index": 1, "choose": "A"}
或
{"index": 1, "choose": "B"}
不要解释，不要遗漏任何一题。"""


def arbitrate(disputes, cfg, batch=15, log=None):
    """disputes: [{"line":..,"word":..,"context":..,"A":..,"B":..}]
    返回 {(line, word): "A"|"B"}"""
    decisions = {}
    for start, part in _chunks(disputes, batch):
        blocks = []
        for i, d in enumerate(part, 1):
            blocks.append(PROMPT_ARB_ITEM % {
                "n": i, "ctx": d["context"], "w": d["word"],
                "a": d["A"], "b": d["B"]})
        prompt = PROMPT_ARB_HEAD + "".join(blocks) + PROMPT_ARB_TAIL
        text = chat(cfg, [{"role": "system", "content": SYS},
                          {"role": "user", "content": prompt}])
        got = 0
        for it in _extract_json(text):
            if not isinstance(it, dict):
                continue
            try:
                idx = int(it.get("index"))
            except Exception:
                continue
            ch = str(it.get("choose") or "").strip().upper()[:1]
            if ch not in ("A", "B") or not (1 <= idx <= len(part)):
                continue
            d = part[idx - 1]
            decisions[(d["line"], d["word"])] = ch
            got += 1
        if log:
            log("AI 裁决：%d 题，回答 %d 题" % (len(part), got))
    return decisions


# --------------------------------------------------------------------------
# 从复制内容里判断真正的歌名
# --------------------------------------------------------------------------
PROMPT_TITLE = """下面是从音乐平台复制的一段歌词开头，每行前是编号。

请判断哪一行是这首歌的**日文标题**：
- 标题一般是日文（可能带英文副标题）；不是歌手名、不是作词/作曲/编曲、不是歌词正文；
- 如果标题写成「日文（英文）」或「英文（日文）」，只取日文部分；
- 如果整段只有英文标题，就输出英文原文。

只输出标题文字本身，不要编号、不要引号、不要解释。

%s"""


def pick_title(head_lines, cfg):
    """让模型从开头的几行里挑出歌名；失败返回空串"""
    if not head_lines:
        return ""
    text = "\n".join("%d: %s" % (i + 1, l) for i, l in enumerate(head_lines))
    try:
        ans = chat(cfg, [{"role": "system", "content": SYS},
                         {"role": "user", "content": PROMPT_TITLE % text}]).strip()
    except Exception:
        return ""
    ans = ans.strip().strip("「」『』\"'\u3000 \n\t")
    if not ans or len(ans) > 40:
        return ""
    return ans


# --------------------------------------------------------------------------
# 简体字 → 日文写法（遇到表里没有的字时问模型）
# --------------------------------------------------------------------------
PROMPT_KANJI = """下面这些是简体中文汉字。请给出它们在日文里的标准写法（日文新字体）。

要求：
- 每行只输出「简体=日文」，例如 时=時；
- 如果日文里也用同样的字，就输出「简体=简体」；
- 不要编号、不要解释、不要多余的空行。

%s"""


def learn_kanji_map(chars, cfg):
    if not chars:
        return {}
    try:
        ans = chat(cfg, [{"role": "system", "content": SYS},
                         {"role": "user", "content": PROMPT_KANJI % " ".join(chars)}])
    except Exception:
        return {}
    out = {}
    for line in (ans or "").splitlines():
        line = line.strip()
        if "=" in line:
            k, v = [x.strip() for x in line.split("=", 1)]
            if len(k) == 1 and len(v) == 1 and v != k:
                out[k] = v
    return out


PROMPT_FILL = """下面每行是「行号. 句子」和「需要注音的词语」。请给出这些词在该句语境中的假名读音（平假名）。

只输出 JSON 数组，例如：
[{"i": 1, "word": "髙", "reading": "たか"}]

不要解释、不要代码块标记。

%s"""


def fill_readings(lines, items, cfg):
    """给未注音的词语补读音：返回 [(行号, 词, 读音)]"""
    if not items:
        return []
    rows = []
    for ln, w in items:
        rows.append("%d. %s\n   ← %s" % (ln, lines[ln - 1], w))
    try:
        ans = chat(cfg, [{"role": "system", "content": SYS},
                         {"role": "user", "content": PROMPT_FILL % "\n".join(rows)}])
    except Exception:
        return []
    txt = (ans or "").strip()
    if txt.startswith("```"):
        txt = txt.strip("`")
        txt = txt[txt.find("["):]
    i, j = txt.find("["), txt.rfind("]")
    if i < 0 or j < 0:
        return []
    try:
        arr = json.loads(txt[i:j + 1])
    except Exception:
        return []
    out = []
    for it in arr:
        try:
            ln = int(it.get("i"))
            w = str(it.get("word", "")).strip()
            rd = str(it.get("reading", "")).strip()
        except Exception:
            continue
        if not w or not rd:
            continue
        if any(not (0x3041 <= ord(c) <= 0x3096 or c == "\u30fc") for c in rd):
            continue
        out.append((ln, w, rd))
    return out
