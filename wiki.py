"""B 站《苏丹的游戏》Wiki：本地缓存、摘要、按当前局面建索引。

目的：少联网、少占上下文。
- 每个页面第一次查询后存进 wiki_cache/，之后直接读本地（默认 30 天内不重新下载）。
- 每回合为手牌和进行中的仪式各提取一两行摘要，组成索引放进军师的提示；
  需要细节时再用 `python sultan.py wiki page 名字 --find 关键词` 读本地缓存里的相关段落。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://wiki.biligame.com/sultansgame/api.php"
CACHE = Path(__file__).resolve().parent / "wiki_cache"
PAGES = CACHE / "pages"
MISSING_FILE = CACHE / "missing.json"
SEARCH_FILE = CACHE / "search.json"
PAGE_TTL = 30 * 86400      # 页面缓存有效期
MISSING_TTL = 7 * 86400    # 查无此页的记录多久后重试
SEARCH_TTL = 7 * 86400
UA = {"User-Agent": "Mozilla/5.0 (wiki-reader)"}


def _call(params: dict) -> dict:
    url = API + "?" + urllib.parse.urlencode({**params, "format": "json", "formatversion": 2})
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
        return json.load(r)


def _load(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(p: Path, data: dict):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _page_path(title: str) -> Path:
    safe = re.sub(r'[\\/:*?"<>|\s]', "_", title)[:60]
    return PAGES / f"{safe}_{hashlib.md5(title.encode()).hexdigest()[:6]}.json"


def clean(text: str) -> str:
    """去掉 HTML、注释和空行（保留模板参数，里面有数据）。"""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"</?(div|span|center|br|noinclude|includeonly|small|big|p)[^>]*>", "", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def get_page(title: str, refresh: bool = False, offline: bool = False) -> dict | None:
    """返回 {"title", "text", "fetched", "cached"}；没有这个页面返回 None。"""
    p = _page_path(title)
    hit = _load(p)
    now = time.time()
    if hit and not refresh and (offline or now - hit.get("fetched", 0) < PAGE_TTL):
        return {**hit, "cached": True}
    missing = _load(MISSING_FILE)
    if not refresh and title in missing and (offline or now - missing[title] < MISSING_TTL):
        return None
    if offline:
        return None
    data = _call({"action": "parse", "page": title, "prop": "wikitext", "redirects": 1})
    if "error" in data:
        missing[title] = now
        _save(MISSING_FILE, missing)
        return None
    page = {"title": data["parse"]["title"], "text": clean(data["parse"]["wikitext"]),
            "fetched": now}
    _save(p, page)
    if page["title"] != title:  # 重定向：真实标题也存一份
        _save(_page_path(page["title"]), page)
    if title in missing:
        missing.pop(title)
        _save(MISSING_FILE, missing)
    return {**page, "cached": False}


def search(query: str, limit: int = 8, refresh: bool = False) -> dict:
    cache = _load(SEARCH_FILE)
    key = f"{query}|{limit}"
    hit = cache.get(key)
    if hit and not refresh and time.time() - hit["fetched"] < SEARCH_TTL:
        return {**hit, "cached": True}
    data = _call({"action": "query", "list": "search", "srsearch": query, "srlimit": limit})
    q = data.get("query", {})
    res = {"total": q.get("searchinfo", {}).get("totalhits", 0), "fetched": time.time(),
           "hits": [{"title": h["title"], "snippet": re.sub(r"<[^>]+>", "", h.get("snippet", ""))}
                    for h in q.get("search", [])]}
    cache[key] = res
    _save(SEARCH_FILE, cache)
    return {**res, "cached": False}


# ---------------------------------------------------------------- 摘要

def _plain(s: str) -> str:
    """wiki 标记 → 纯文本。"""
    s = re.sub(r"\[\[(?:file|File|文件):[^\]]*\]\]", "", s)
    s = re.sub(r"\[\[[^\]|]*\|([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"\[\[([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"\{\{(?:颜色|黑幕|color)\|(?:[^|}]*\|)?([^}]*)\}\}", r"\1", s)
    s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = s.replace("'''", "").replace("''", "")
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


_PARAM_RE = re.compile(r"^\|([^=|{}\n]{1,12})=(.*)$")


def gist(text: str, limit: int = 220) -> str:
    """从页面里挑最有用的几项拼成一两行：提示、宣传语、检定、各分支结果。"""
    tips, check, outcomes, intro = [], [], [], []
    cur_case = None
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = _PARAM_RE.match(line.strip())
        if not m:
            continue
        key, val = m.group(1), _plain(m.group(2))
        if key.startswith("提示") and val:
            tips.append(val)
        elif key in ("宣传语", "介绍") and not intro:
            # 宣传语常常跨多行：一直取到下一个参数
            buf = [val] if val else []
            for nxt in lines[i + 1:i + 8]:
                if nxt.startswith("|") or nxt.startswith("}}"):
                    break
                buf.append(_plain(nxt))
            intro.append(" ".join(b for b in buf if b and "点击查看" not in b))
        elif key == "检定需求" and val:
            check.append(val)
        elif key == "折叠id":
            cur_case = val
        elif key == "结果" and val:
            outcomes.append(f"{cur_case}→{val}" if cur_case else val)
    parts = []
    if tips:
        parts.append("提示:" + "；".join(tips))
    if intro and intro[0]:
        parts.append(intro[0])
    if check:
        parts.append("检定:" + "；".join(dict.fromkeys(check)))
    if outcomes:
        parts.append("结果:" + "；".join(outcomes))
    if not parts:  # 没有模板参数：取正文句子（跳过模板、参数、标题、列表符号行）
        body = [_plain(l) for l in lines
                if l.strip() and "mw-" not in l
                and not l.lstrip().startswith(("{", "|", "}", "=", ".", "[[file", "[[File"))]
        parts = [" ".join(b.lstrip("*#: ") for b in body if len(b) > 6)]
    out = " | ".join(parts)
    return out if len(out) <= limit else out[:limit] + "…"


def find(text: str, keyword: str, context: int = 2, max_hits: int = 8) -> str:
    lines = text.splitlines()
    idx = [i for i, l in enumerate(lines) if keyword in l]
    if not idx:
        return f"（页面里没有“{keyword}”）"
    shown, out = set(), []
    for i in idx[:max_hits]:
        rng = [j for j in range(max(0, i - context), min(len(lines), i + context + 1))
               if j not in shown]
        if rng and out:
            out.append("…")
        for j in rng:
            shown.add(j)
            out.append(lines[j])
    more = f"\n（共 {len(idx)} 处，只显示前 {max_hits} 处）" if len(idx) > max_hits else ""
    return "\n".join(out) + more


# ---------------------------------------------------------------- 按局面建索引

def build_index(entries: list[tuple[str, str]], prefetch: bool = True,
                budget: int = 6000, progress=None) -> str:
    """entries = [(名字, 类别)]。先把缺的页面下载进缓存，再输出索引文本（总长受 budget 限制）。"""
    lines, used, fetched, missing = [], 0, 0, []
    for name, kind in entries:
        try:
            page = get_page(name, offline=not prefetch)
            if page and not page.get("cached"):
                fetched += 1
                if progress:
                    progress(f"预取 Wiki：{name}")
                time.sleep(0.3)  # 对 Wiki 客气一点
        except Exception:  # 网络问题就跳过，下回合再试
            page = None
        if not page:
            missing.append(name)
            continue
        per = 220 if kind in ("仪式", "苏丹卡") else 150
        line = f"· {name}（{kind}，{len(page['text'])}字）：{gist(page['text'], per)}"
        if used + len(line) > budget:
            lines.append(f"……（还有 {len(entries) - len(lines) - len(missing)} 项超出索引长度，"
                         f"需要时用 wiki page 查）")
            break
        lines.append(line)
        used += len(line)
    if missing:
        lines.append("· Wiki 上没有单独页面：" + "、".join(missing))
    head = (f"（本地缓存 {len(lines)} 项，本回合新下载 {fetched} 页。"
            f"细节用 `python sultan.py wiki page 名字 --find 关键词` 读缓存，不用联网。）")
    return head + "\n" + "\n".join(lines)


def entries_for_save(save) -> list[tuple[str, str]]:
    """当前局面里值得建索引的名字：苏丹卡、进行中的仪式、手牌角色、手牌物品。"""
    seen, out = set(), []

    def add(name, kind):
        if name and name not in seen:
            seen.add(name)
            out.append((name, kind))
    for c in save.cards:
        if c.type == "sudan":
            add(c.name, "苏丹卡")
    for r in save.rites:
        add(save.cfg.rite_name(r["id"]), "仪式")
    for c in save.cards:
        if c.type == "char":
            add(c.base.get("name", c.name), "角色")
    for c in save.cards:
        if c.type not in ("char", "sudan") and c.base.get("name") != "金币":
            add(c.base.get("name", c.name), "物品")
    return out
