"""苏丹的游戏：读取存档 + 配置，查看当前局面。

只读工具：不会修改存档或游戏文件。
用法见 README.md，或运行 `python sultan.py -h`。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

GAME_DIR = Path(os.environ.get(
    "SULTAN_GAME_DIR", Path(os.environ.get("ProgramFiles(x86)", "Program Files (x86)")) / "Steam" / "steamapps" / "common" / "Sultan's Game"))
CONFIG_DIR = GAME_DIR / "Sultan's Game_Data" / "StreamingAssets" / "config"
SAVE_ROOT = Path(os.environ.get(
    "SULTAN_SAVE_ROOT",
    Path.home() / "AppData" / "LocalLow" / "DoubleCross" / "SultansGame" / "SAVEDATA"))
HERE = Path(__file__).resolve().parent

# 角色的主要数值属性（其余标签当作“特征”显示）
MAIN_ATTRS = ["体魄", "魅力", "智慧", "战斗", "社交", "隐匿", "魔力", "生存", "学识"]
HIDDEN_TAGS = {"adsorb_spec", "吸附特殊"}
# 显示特征时省略的内部/美术标签（不影响筛选和计算）
NOISE_TAGS = {"纯色材质", "pic", "描边", "已装备", "已拥有", "sudan_pool_index", "新剧情"}
NOISE_PREFIXES = ("lock_", "主角专属", "change_")
TYPE_NAMES = {"char": "角色", "item": "物品", "sudan": "苏丹卡"}
# 存档 difficulty 字段；3 = 困难已由 sudan_card_init_life=5 印证，1/2 按 Wiki 难度页推定
DIFFICULTY = {
    1: "简单（骰子成功率 60%，苏丹卡期限 7 天）",
    2: "普通（骰子成功率 50%，苏丹卡期限 7 天）",
    3: "困难（骰子成功率约 40%，苏丹卡期限 5 天，每周换卡 1 次，无默认倒回）",
}

_COMMENT_RE = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.S)
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")


def load_json(path: Path):
    """读游戏的 JSON：配置文件里有 // 注释和多余逗号，标准解析器读不了。"""
    text = path.read_text(encoding="utf-8-sig")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        text = _COMMENT_RE.sub(lambda m: m.group(1) or "", text)
        text = _TRAILING_COMMA_RE.sub(r"\1", text)
        return json.loads(text)


# ---------------------------------------------------------------- 配置

class Config:
    def __init__(self, root: Path = CONFIG_DIR):
        if not root.exists():
            sys.exit(f"找不到游戏配置目录：{root}\n可用环境变量 SULTAN_GAME_DIR 指定游戏目录。")
        self.root = root
        self.cards: dict[str, dict] = load_json(root / "cards.json")
        tags = load_json(root / "tag.json")
        self.player_names: dict[str, str] = {}  # 玩家给卡起的名字，读存档时填
        self.tag_name = {code: t.get("name", code) for code, t in tags.items()}
        self.tag_type = {t.get("name", code): t.get("type") for code, t in tags.items()}
        # 剧情改名用的是文本键（change_card_name_…），简体原文打包在游戏资源里，
        # 这里退而用繁体中文表翻译。
        zh = root.parent / "i18n" / "zhTW" / "config.json"
        self.text_keys: dict[str, str] = {}
        if zh.exists():
            self.text_keys = {k: v for k, v in load_json(zh).items()
                              if k.startswith("change_card_name")}
        self._rites: dict[str, dict | None] = {}
        self._rite_index: dict[str, str] | None = None

    def card(self, cid) -> dict:
        return self.cards.get(str(cid), {})

    def card_name(self, cid) -> str:
        return self.card(cid).get("name", str(cid))

    def rite(self, rid) -> dict | None:
        rid = str(rid)
        if rid not in self._rites:
            p = self.root / "rite" / f"{rid}.json"
            self._rites[rid] = load_json(p) if p.exists() else None
        return self._rites[rid]

    def rite_name(self, rid) -> str:
        r = self.rite(rid)
        return r.get("name", str(rid)) if r else str(rid)

    def rite_index(self) -> dict[str, str]:
        """仪式 id -> 名字（首次调用要读 1500 个文件，约一两秒）。"""
        if self._rite_index is None:
            self._rite_index = {}
            for p in (self.root / "rite").glob("*.json"):
                try:
                    self._rite_index[p.stem] = load_json(p).get("name", p.stem)
                except Exception:
                    pass
        return self._rite_index

    def tag_label(self, key: str) -> str:
        return self.tag_name.get(key, key)


# ---------------------------------------------------------------- 存档

def find_save_dir() -> Path:
    if not SAVE_ROOT.exists():
        sys.exit(f"找不到存档目录：{SAVE_ROOT}")
    dirs = [d for d in SAVE_ROOT.iterdir() if d.is_dir()]
    if not dirs:
        sys.exit(f"{SAVE_ROOT} 下没有存档")
    # 多个 Steam 账号时取最近改过的
    return max(dirs, key=lambda d: (d / "auto_save.json").stat().st_mtime
               if (d / "auto_save.json").exists() else 0)


def game_start(save_dir: Path) -> float:
    """本局开始的大概时间。

    开新档时游戏只覆盖它写到的 round_N 文件，上一局更后面的回合文件会留着。
    新局一开始就会重写 round_1.json，所以它的修改时间（往前放 10 分钟，
    覆盖 round_0_end）之前的回合文件都算上一局的。
    """
    p = save_dir / "round_1.json"
    return p.stat().st_mtime - 600 if p.exists() else 0.0


def is_current_game(path: Path, save_dir: Path) -> bool:
    return path.exists() and path.stat().st_mtime >= game_start(save_dir)


def current_round(save_dir: Path) -> int:
    """当前回合：以 auto_save.json 里的 round 为准，不看文件名。"""
    try:
        return int(load_json(save_dir / "auto_save.json").get("round", 0))
    except Exception:
        return 0


def resolve_save(spec: str | None, save_dir: Path) -> Path:
    """auto / 52 / 52end / 文件路径 -> 存档文件。"""
    if not spec or spec == "auto":
        return save_dir / "auto_save.json"
    m = re.fullmatch(r"(\d+)(end|_end|e)?", spec)
    if m:
        name = f"round_{m.group(1)}{'_end' if m.group(2) else ''}.json"
        path = save_dir / name
        if path.exists() and not is_current_game(path, save_dir):
            print(f"注意：{name} 是上一局留下的旧存档（本局还没到这个回合）", file=sys.stderr)
        return path
    p = Path(spec)
    return p if p.is_absolute() else save_dir / p


class Card:
    __slots__ = ("raw", "cfg", "base", "uid", "id", "name", "type", "rare", "count",
                 "tags", "equips", "where")

    def __init__(self, raw: dict, cfg: Config, where: str = "桌面"):
        self.raw = raw
        self.cfg = cfg
        self.base = cfg.card(raw["id"])
        self.uid = raw["uid"]
        self.id = raw["id"]
        custom = raw.get("custom_name") or cfg.player_names.get(str(raw["id"]), "")
        custom = cfg.text_keys.get(custom, custom)
        self.name = custom or self.base.get("name", str(raw["id"]))
        self.type = self.base.get("type", "?")
        self.rare = self.base.get("rare", 0) + raw.get("rareup", 0)
        self.count = raw.get("count", 1)
        self.where = where
        self.equips = [Card(e, cfg, where) for e in raw.get("equips") or [] if e]
        # 实际标签 = 配置里的基础标签 + 存档里记录的增量（培养、事件获得的）
        tags: Counter = Counter()
        for k, v in self.base.get("tag", {}).items():
            tags[k] += v
        for k, v in (raw.get("tag") or {}).items():
            if k in HIDDEN_TAGS:
                continue
            tags[cfg.tag_label(k)] += v
        self.tags = tags

    def total(self, attr: str) -> int:
        """含装备的属性值。"""
        return self.tags.get(attr, 0) + sum(e.tags.get(attr, 0) for e in self.equips)

    def attrs(self, with_equips=True) -> dict[str, int]:
        out = {}
        for a in MAIN_ATTRS:
            v = self.total(a) if with_equips else self.tags.get(a, 0)
            if v:
                out[a] = v
        return out

    def traits(self) -> list[str]:
        return [k for k, v in self.tags.items()
                if v and k not in MAIN_ATTRS and k not in HIDDEN_TAGS
                and k not in NOISE_TAGS and not k.startswith(NOISE_PREFIXES)]


class Save:
    def __init__(self, path: Path, cfg: Config):
        if not path.exists():
            sys.exit(f"找不到存档：{path}")
        self.path = path
        self.cfg = cfg
        self.data = load_json(path)
        cfg.player_names = self.data.get("player_card_name") or {}
        self.round = self.data.get("round")
        # bagpos > 0 是手牌里的位置；bagpos = 0 的卡不在手牌里（游戏预先放在场外、
        # 等剧情发放的卡，开了命运商店后会有很多），不能当成可用的卡。
        everything = [Card(c, cfg) for c in self.data.get("cards", []) if c]
        self.cards = [c for c in everything if c.raw.get("bagpos", 0) > 0]
        self.offhand = [c for c in everything if c.raw.get("bagpos", 0) <= 0]
        for c in self.offhand:
            c.where = "场外"
        self.rites = self.data.get("rites", [])
        # 已放进仪式的卡也算在内（它们不在 cards 列表里）
        self.rite_cards: list[Card] = []
        for r in self.rites:
            rname = cfg.rite_name(r["id"])
            for c in r.get("cards") or []:
                if c:
                    self.rite_cards.append(Card(c, cfg, where=f"仪式：{rname}"))

    def all_cards(self, include_rites=True) -> list[Card]:
        return self.cards + (self.rite_cards if include_rites else [])


# ---------------------------------------------------------------- 过滤

_COND_RE = re.compile(r"^(.+?)(>=|<=|!=|=|>|<)(-?\d+)$")


def parse_where(exprs: list[str]):
    conds = []
    for e in exprs or []:
        for part in re.split(r"[,，\s]+", e.strip()):
            if not part:
                continue
            m = _COND_RE.match(part)
            if not m:
                sys.exit(f"看不懂的条件：{part}（例：魅力>=5）")
            conds.append((m.group(1), m.group(2), int(m.group(3))))
    return conds


def match(card: Card, conds, has: list[str], name: str | None) -> bool:
    for attr, op, val in conds:
        v = card.total(attr)
        if not {">=": v >= val, "<=": v <= val, ">": v > val, "<": v < val,
                "=": v == val, "!=": v != val}[op]:
            return False
    for h in has or []:
        neg = h.startswith("!")
        h = h.lstrip("!")
        present = card.tags.get(h, 0) > 0 or any(e.tags.get(h, 0) > 0 for e in card.equips)
        if present == neg:
            return False
    if name and not any(name in x for x in (card.name, card.base.get("name", ""),
                                             card.base.get("title", ""), *card.tags)):
        return False
    return True


# ---------------------------------------------------------------- 输出

def fmt_attrs(d: dict[str, int]) -> str:
    return " ".join(f"{k}{v}" for k, v in d.items()) or "-"


def rare_label(r: int) -> str:
    # 配置里 rare 是 1–4（苏丹卡 2010005/2010006 注释为“稀有度≤2”，即石、铜）
    return {1: "石", 2: "铜", 3: "银", 4: "金"}.get(r, f"品{r}")


def print_card_line(c: Card, show_where=True):
    title = c.base.get("title", "")
    head = f"{c.name}" + (f"（{title}）" if title and title != c.name else "")
    eq = f"  装备:{'/'.join(e.name for e in c.equips)}" if c.equips else ""
    where = f"  [{c.where}]" if show_where and c.where != "桌面" else ""
    print(f"  {head}  {rare_label(c.rare)}  {fmt_attrs(c.attrs())}{eq}{where}")
    traits = c.traits()
    if traits:
        print(f"      特征: {' '.join(traits)}")


_CFG_FOR_NAMES: "Config | None" = None


def compact(obj) -> str:
    """紧凑 JSON；条件里的卡牌 id（2xxxxxx）和仪式 id（5xxxxxx）后面注上名字。"""
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    cfg = _CFG_FOR_NAMES
    if cfg is None:
        return s

    def name(m):
        i = m.group(0)
        if i.startswith("2") and i in cfg.cards:
            return f"{i}({cfg.cards[i].get('name', '')})"
        if i.startswith("5") and cfg.rite(i):
            return f"{i}({cfg.rite_name(i)})"
        return i
    return re.sub(r"(?<![\d.])[25]\d{6}(?!\d)", name, s)


def rite_slots_text(cfg_rite: dict) -> list[str]:
    out = []
    for key, slot in (cfg_rite.get("cards_slot") or {}).items():
        cond = slot.get("condition") or {}
        flags = [n for n, f in (("必填", "is_key"), ("可空", "is_empty"), ("敌方", "is_enemy"))
                 if slot.get(f)]
        out.append(f"  {key}: {slot.get('text', '')}  条件 {compact(cond)}"
                   + (f"  ({'/'.join(flags)})" if flags else ""))
    return out


# ---------------------------------------------------------------- 命令

def cmd_status(save: Save, args):
    d = save.data
    diff = DIFFICULTY.get(d.get('difficulty'), str(d.get('difficulty')))
    print(f"{d.get('name', '')}  第 {save.round} 回合  难度 {diff}  "
          f"存档时间 {d.get('saveTime', '')[:19].replace('T', ' ')}")
    print(f"文件: {save.path}")
    hand = [c for c in save.cards if c.type != "sudan"]
    slots = {c.raw.get("bagpos") for c in hand}  # 同一格叠放的（如神的乙太）算一张
    chars = sum(1 for c in hand if c.type == "char")
    print(f"手牌 {len(slots)} 张：角色 {chars}，物品 {len(slots) - chars}"
          f"   （仪式里另有 {len(save.rite_cards)} 张；场外未发放 {len(save.offhand)} 张不计）")
    sudan = [c for c in save.all_cards() if c.type == "sudan"]
    if sudan:
        print("苏丹卡: " + "  ".join(
            f"{c.name}({rare_label(c.rare)}) life={c.raw.get('life')}（疑为剩余天数，未确认）"
            for c in sudan)
            + f"   （新苏丹卡初始期限 {d.get('sudan_card_init_life')} 天）")
    print(f"苏丹卡重抽: 剩 {d.get('sudan_redraw_count')} 次")
    print()
    cmd_rites(save, args)


def cmd_rites(save: Save, args):
    print(f"仪式 {len(save.rites)} 个（持续=配置的进行回合数；life=存档字段，含义未确认）:")
    rows = []
    for r in save.rites:
        cfg_r = save.cfg.rite(r["id"]) or {}
        filled = [Card(c, save.cfg).name for c in r.get("cards") or [] if c]
        slots = len(cfg_r.get("cards_slot") or {}) or len(r.get("cards") or [])
        rows.append((r.get("life", 0), cfg_r.get("name", r["id"]), filled, slots,
                     cfg_r.get("location", ""), cfg_r.get("round_number")))
    for life, name, filled, slots, loc, dur in sorted(rows, key=lambda x: (x[0] == 0, x[0])):
        loc = loc.split(":")[0]
        meta = f"持续{dur}" + (f" life={life}" if life else "")
        print(f"  {name}"
              + (f" @{loc}" if loc else "")
              + f"  {len(filled)}/{slots}格  ({meta})"
              + (f"  ← {'、'.join(filled)}" if filled else ""))


def cmd_chars(save: Save, args):
    conds = parse_where(args.where)
    cards = [c for c in save.all_cards(not args.desk)
             if c.type == "char" and match(c, conds, args.has, args.name)]
    if args.sort:
        cards.sort(key=lambda c: -c.total(args.sort))
    print(f"角色 {len(cards)} 个" + ("（只看桌面）" if args.desk else "（含仪式中的）") + ":")
    for c in cards[: args.limit or None]:
        print_card_line(c)


def cmd_items(save: Save, args):
    conds = parse_where(args.where)
    pool = [c for c in save.all_cards(not args.desk) if c.type != "char"]
    if not args.desk:
        for ch in save.all_cards():
            for e in ch.equips:
                e.where = f"装备于{ch.name}"
                pool.append(e)
    cards = [c for c in pool if match(c, conds, args.has, args.name)]
    groups: dict[str, list[Card]] = defaultdict(list)
    for c in cards:
        groups[c.name].append(c)
    print(f"物品 {sum(c.count for c in cards)} 件，{len(groups)} 种:")
    for name, cs in sorted(groups.items(), key=lambda kv: -sum(c.count for c in kv[1])):
        c = cs[0]
        n = sum(x.count for x in cs)
        tags = {k: v for k, v in c.tags.items()
                if v and k not in NOISE_TAGS and not k.startswith(NOISE_PREFIXES)
                and (save.cfg.tag_type.get(k) != "attribute" or k in MAIN_ATTRS)}
        places = Counter(x.where for x in cs)
        place = "" if set(places) == {"桌面"} else "  [" + "、".join(
            f"{p}×{k}" if k > 1 else p for p, k in places.items()) + "]"
        print(f"  {name} ×{n}  {rare_label(c.rare)}  {fmt_attrs(dict(tags)) if tags else ''}{place}")
        if args.verbose:
            print(f"      {c.base.get('text', '')}")


def find_card_ids(cfg: Config, query: str) -> list[str]:
    if query.isdigit():
        return [query] if query in cfg.cards else []
    exact = [k for k, v in cfg.cards.items() if v.get("name") == query]
    return exact or [k for k, v in cfg.cards.items() if query in v.get("name", "")]


def cmd_card(save: Save, args):
    ids = find_card_ids(save.cfg, args.query)
    if not ids:
        sys.exit(f"配置里没有叫“{args.query}”的卡")
    owned = {str(c.id) for c in save.all_cards()} | {
        str(e.id) for c in save.all_cards() for e in c.equips}
    ids.sort(key=lambda i: i not in owned)
    if not args.all and any(i in owned for i in ids) and len(ids) > 1:
        rest = [i for i in ids if i not in owned]
        ids = [i for i in ids if i in owned]
        if rest:
            print(f"（另有 {len(rest)} 张同名/相近的卡你没有，加 --all 查看）\n")
    if len(ids) > 8 and not args.all:
        print(f"匹配到 {len(ids)} 张，先列名字（加 --all 看全部详情）:")
        print("  " + "、".join(f"{save.cfg.card_name(i)}({i})" for i in ids))
        return
    for cid in ids:
        base = save.cfg.card(cid)
        print(f"■ {base.get('name')}（{base.get('title', '')}） id={cid}  "
              f"{TYPE_NAMES.get(base.get('type'), base.get('type'))}  品级 {rare_label(base.get('rare', 0))}")
        if base.get("text"):
            print(f"  {base['text']}")
        print(f"  基础标签: {compact(base.get('tag', {}))}")
        if base.get("equips"):
            print(f"  装备栏: {'/'.join(base['equips'])}")
        mine = [c for c in save.all_cards() if str(c.id) == cid]
        if mine:
            print(f"  你有 {sum(c.count for c in mine)} 张:")
            for c in mine:
                print_card_line(c)
        else:
            print("  你现在没有这张卡")
        print()


def find_rite_ids(save: Save, query: str) -> list[str]:
    if query.isdigit():
        return [query]
    active = {str(r["id"]): save.cfg.rite_name(r["id"]) for r in save.rites}
    hits = [rid for rid, n in active.items() if n == query] or \
           [rid for rid, n in active.items() if query in n]
    if hits:
        return hits
    idx = save.cfg.rite_index()
    return [rid for rid, n in idx.items() if n == query] or \
           [rid for rid, n in idx.items() if query in n]


BRANCH_LIMIT = 15
CLIP = 200


def _clip(s: str) -> str:
    return s if len(s) <= CLIP else s[:CLIP] + f"…(+{len(s) - CLIP}字)"


def cmd_rite(save: Save, args):
    ids = find_rite_ids(save, args.query)
    if not ids:
        sys.exit(f"找不到仪式“{args.query}”")
    if len(ids) > 5 and not args.all:
        print(f"匹配到 {len(ids)} 个仪式（加 --all 看全部详情）:")
        print("  " + "、".join(f"{save.cfg.rite_name(i)}({i})" for i in ids))
        return
    for rid in ids:
        r = save.cfg.rite(rid)
        if not r:
            print(f"没有仪式 {rid} 的配置文件")
            continue
        live = next((x for x in save.rites if str(x["id"]) == rid), None)
        print(f"■ {r.get('name')}  id={rid}  地点 {r.get('location', '-')}  "
              f"持续 {r.get('round_number')} 回合" + ("  【进行中】" if live else ""))
        print(f"  {r.get('text', '')}")
        for t in r.get("tips_text") or []:
            print(f"  · {t}")
        print("卡槽:")
        for line in rite_slots_text(r):
            print(line)
        if live:
            print("  已放入: " + ("、".join(Card(c, save.cfg).name for c in live.get("cards") or [] if c) or "无"))
        if r.get("open_conditions"):
            print("开始条件:")
            for oc in r["open_conditions"]:
                print(f"  {oc.get('tips', '')}  {compact(oc.get('condition', {}))}")
        for section, label in (("settlement_prior", "优先结算"), ("settlement", "结算分支"),
                               ("settlement_extre", "额外结算")):
            branches = r.get(section) or []
            if not branches:
                continue
            print(f"{label}（{len(branches)} 条，按配置顺序；一般从上往下匹配）:")
            limit = None if args.full else BRANCH_LIMIT
            cut = (lambda x: x) if args.full else _clip
            for i, b in enumerate(branches[:limit], 1):
                title = b.get("result_title") or "(无标题)"
                print(f"  {i}. {title}")
                print(f"     条件 {cut(compact(b.get('condition') or {})) if b.get('condition') else '{}（兜底）'}")
                if b.get("result"):
                    print(f"     结果 {cut(compact(b['result']))}")
                if b.get("action"):
                    print(f"     动作 {cut(compact(b['action']))}")
                if args.text and b.get("result_text"):
                    print(f"     文本 {cut(b['result_text'])}")
            if limit and len(branches) > limit:
                print(f"  ……还有 {len(branches) - limit} 条没显示（加 --full 看全部）")
        print()


def _inventory(save: Save) -> Counter:
    """按名字统计非角色卡数量（含仪式里和装备着的）。"""
    inv: Counter = Counter()
    for c in save.all_cards():
        if c.type != "char":
            inv[c.name] += c.count
        for e in c.equips:
            inv[e.name] += e.count
    return inv


def diff_saves(a: Save, b: Save) -> list[str]:
    out = []
    if a.round != b.round:
        out.append(f"回合 {a.round} → {b.round}")
    ia, ib = _inventory(a), _inventory(b)
    up = [f"{k}+{ib[k] - ia[k]}" for k in sorted(ib) if ib[k] > ia[k]]
    down = [f"{k}-{ia[k] - ib[k]}" for k in sorted(ia) if ia[k] > ib[k]]
    if up:
        out.append("物品增加: " + "、".join(up))
    if down:
        out.append("物品减少: " + "、".join(down))
    ca = {c.uid: c for c in a.all_cards() if c.type == "char"}
    cb = {c.uid: c for c in b.all_cards() if c.type == "char"}
    for u in cb.keys() - ca.keys():
        out.append(f"新出现的角色: {cb[u].name}（{cb[u].base.get('title', '')}）")
    for u in ca.keys() - cb.keys():
        out.append(f"角色离开: {ca[u].name}")
    for u in sorted(ca.keys() & cb.keys()):
        x, y = ca[u], cb[u]
        changes = []
        for k in sorted(set(x.tags) | set(y.tags)):
            dv = y.tags.get(k, 0) - x.tags.get(k, 0)
            if dv:
                changes.append(f"{k}{dv:+d}")
        if x.rare != y.rare:
            changes.append(f"品级 {rare_label(x.rare)}→{rare_label(y.rare)}")
        ex, ey = [e.name for e in x.equips], [e.name for e in y.equips]
        if ex != ey:
            changes.append(f"装备 {'/'.join(ex) or '无'}→{'/'.join(ey) or '无'}")
        if x.where != y.where:
            changes.append(f"{x.where}→{y.where}")
        if changes:
            out.append(f"{y.name}: {' '.join(changes)}")
    # 仪式每回合会换 uid，按 id 比较
    ra = Counter(r["id"] for r in a.rites)
    rb = Counter(r["id"] for r in b.rites)
    new = [b.cfg.rite_name(i) for i in rb if rb[i] > ra[i]]
    gone = [a.cfg.rite_name(i) for i in ra if ra[i] > rb[i]]
    if new:
        out.append("新仪式: " + "、".join(new))
    if gone:
        out.append("仪式结束: " + "、".join(gone))
    return out


def cmd_diff(save_dir: Path, cfg: Config, args):
    cur = Save(resolve_save(args.new, save_dir), cfg)
    old_spec = args.old or str(cur.round)  # 默认：本回合开始时 vs 现在
    old = Save(resolve_save(old_spec, save_dir), cfg)
    print(f"{old.path.name} → {cur.path.name}")
    lines = diff_saves(old, cur)
    print("\n".join("  " + l for l in lines) if lines else "  没有变化")


def write_snapshot(save: Save, path: Path):
    """把当前局面写成 Markdown，方便 Claude 一次读完。"""
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ns = argparse.Namespace(where=None, has=None, name=None, sort=None, desk=False,
                                limit=0, verbose=False)
        print("# 苏丹的游戏 当前局面\n\n```")
        cmd_status(save, ns)
        print()
        cmd_chars(save, ns)
        print()
        cmd_items(save, ns)
        print("```")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(buf.getvalue(), encoding="utf-8")


def cmd_watch(save_dir: Path, cfg: Config, args):
    target = save_dir / "auto_save.json"
    snap = HERE / "state" / "current.md"
    print(f"监视 {target}（Ctrl+C 停止），每次更新写入 {snap}")
    last_mtime = 0.0
    prev: Save | None = None
    while True:
        try:
            m = target.stat().st_mtime
            if m != last_mtime:
                time.sleep(0.5)  # 等游戏写完
                try:
                    cur = Save(target, cfg)
                except (json.JSONDecodeError, OSError):
                    time.sleep(1)
                    continue
                last_mtime = m
                stamp = time.strftime("%H:%M:%S")
                print(f"\n[{stamp}] 第 {cur.round} 回合  手牌 {len(cur.cards)}  仪式 {len(cur.rites)}")
                if prev:
                    for line in diff_saves(prev, cur) or ["（存档重写了，但内容没变）"]:
                        print("  " + line)
                write_snapshot(cur, snap)
                prev = cur
            time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\n停止监视")
            return


def cmd_wiki(args, save_dir: Path | None = None, cfg: "Config | None" = None):
    """查 B 站 Wiki（带本地缓存，见 wiki.py）。"""
    if str(HERE) not in sys.path:  # python -I 不会自动把脚本目录加进来
        sys.path.insert(0, str(HERE))
    import wiki
    if args.action == "search":
        res = wiki.search(args.query, args.limit, refresh=args.refresh)
        src = "本地缓存" if res["cached"] else "联网"
        print(f"Wiki 搜索“{args.query}”（{src}）: 共 {res['total']} 条")
        for h in res["hits"]:
            print(f"  · {h['title']}  — {h['snippet'][:120]}")
    elif args.action == "page":
        page = wiki.get_page(args.query, refresh=args.refresh)
        if not page:
            sys.exit(f"Wiki 没有页面“{args.query}”（可以先 wiki search）")
        text = page["text"]
        src = "本地缓存" if page["cached"] else "联网"
        print(f"■ {page['title']}（{src}，{len(text)} 字）")
        if args.find:
            print(wiki.find(text, args.find))
        elif args.gist:
            print(wiki.gist(text, 400))
        else:
            print(text[: args.max] + (f"\n……（截断，共 {len(text)} 字；加 --max 看更多，"
                                      f"或用 --find 关键词 只看相关段落）"
                                      if len(text) > args.max else ""))
    else:  # index：按当前局面预取并输出索引
        save = Save(resolve_save(None, save_dir), cfg)
        print(wiki.build_index(wiki.entries_for_save(save), prefetch=not args.offline))


# ---------------------------------------------------------------- 入口

def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    p = argparse.ArgumentParser(description="苏丹的游戏 存档查看工具（只读）")
    p.add_argument("--save", help="存档：auto（默认）、回合号如 52、52end，或文件路径")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("status", help="总览：回合、卡牌数、仪式")
    sub.add_parser("rites", help="进行中的仪式和已放入的卡")

    def add_filters(sp):
        sp.add_argument("-w", "--where", action="append", help="数值条件，如 魅力>=5 或 '体魄>=3,战斗>=2'")
        sp.add_argument("--has", action="append", help="必须有的标签，如 女性；前面加 ! 表示没有")
        sp.add_argument("-n", "--name", help="名字或头衔包含")
        sp.add_argument("--desk", action="store_true", help="只看桌面上的，不含仪式里和装备着的")

    sp = sub.add_parser("chars", help="列角色，可筛选排序")
    add_filters(sp)
    sp.add_argument("-s", "--sort", help="按某属性从高到低排")
    sp.add_argument("-l", "--limit", type=int, default=0)

    sp = sub.add_parser("items", help="列物品（同名合并）")
    add_filters(sp)
    sp.add_argument("-v", "--verbose", action="store_true", help="显示描述")

    sp = sub.add_parser("card", help="查一张卡的配置和你手上的实例")
    sp.add_argument("query", help="卡名（可部分匹配）或 id")
    sp.add_argument("--all", action="store_true")

    sp = sub.add_parser("rite", help="查仪式：卡槽要求和全部结算分支")
    sp.add_argument("query", help="仪式名（优先匹配进行中的）或 id")
    sp.add_argument("-t", "--text", action="store_true", help="附带结算剧情文本")
    sp.add_argument("-f", "--full", action="store_true",
                    help=f"不省略：默认每段最多 {BRANCH_LIMIT} 条分支、每项 {CLIP} 字")
    sp.add_argument("--all", action="store_true")

    sp = sub.add_parser("diff", help="比较两个存档，默认本回合开始 vs 现在")
    sp.add_argument("old", nargs="?", help="旧存档（默认当前回合号）")
    sp.add_argument("new", nargs="?", help="新存档（默认 auto）")

    sp = sub.add_parser("watch", help="监视自动存档，变化时打印差异并写 state/current.md")
    sp.add_argument("-i", "--interval", type=float, default=1.0)

    sub.add_parser("snapshot", help="把当前局面写到 state/current.md")

    sp = sub.add_parser("wiki", help="查 Wiki（本地缓存）：search 关键词 / page 页面名 / index")
    sp.add_argument("action", choices=["search", "page", "index"])
    sp.add_argument("query", nargs="?", default="")
    sp.add_argument("--find", help="page：只显示含这个关键词的段落")
    sp.add_argument("--gist", action="store_true", help="page：只显示摘要")
    sp.add_argument("--refresh", action="store_true", help="忽略缓存重新下载")
    sp.add_argument("--offline", action="store_true", help="index：只用已缓存的页面")
    sp.add_argument("-l", "--limit", type=int, default=8)
    sp.add_argument("--max", type=int, default=3000, help="page 最多显示多少字")

    args = p.parse_args(argv)
    if args.cmd == "wiki" and args.action != "index":
        if not args.query:
            p.error("wiki search/page 需要关键词或页面名")
        return cmd_wiki(args)
    global _CFG_FOR_NAMES
    cfg = _CFG_FOR_NAMES = Config()
    save_dir = find_save_dir()
    cmd = args.cmd or "status"
    if cmd == "wiki":
        return cmd_wiki(args, save_dir, cfg)
    if cmd == "diff":
        return cmd_diff(save_dir, cfg, args)
    if cmd == "watch":
        return cmd_watch(save_dir, cfg, args)
    save = Save(resolve_save(args.save, save_dir), cfg)
    if cmd == "snapshot":
        out = HERE / "state" / "current.md"
        write_snapshot(save, out)
        print(f"已写入 {out}")
        return
    {"status": cmd_status, "rites": cmd_rites, "chars": cmd_chars, "items": cmd_items,
     "card": cmd_card, "rite": cmd_rite}[cmd](save, args)


if __name__ == "__main__":
    main()
