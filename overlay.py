"""苏丹的游戏 军师浮窗。

- 盯着存档目录，新回合开始（round_N.json 写出，即上回合结算完）时自动让 Claude 分析本回合。
- 浮窗里可以直接提问，同一回合内的问答共用一个 Claude 会话。
- 后台用 Claude Code 命令行（claude -p），走你的订阅额度；Claude 只能运行 sultan.py 和读文件。

运行：pythonw overlay.py（不带控制台窗口）或 python overlay.py
快捷键：Ctrl+Alt+S 显示/隐藏浮窗
"""
from __future__ import annotations

import contextlib
import ctypes
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path
from tkinter import font as tkfont

import sultan
import wiki

HERE = Path(__file__).resolve().parent
STATE = HERE / "state"
STATE.mkdir(exist_ok=True)
SESSION_FILE = STATE / "session.json"
NOTES_FILE = STATE / "notes.md"          # 旧版【备忘】，只用来给第一份计划打底
PLAN_FILE = STATE / "plan.md"            # 本局计划：军师每回合整份重写
PLAN_HISTORY = STATE / "plan_history"    # 每回合计划的存档，方便回看
KNOW_FILE = STATE / "knowledge.md"       # 跨局机制知识：只追加，超长时让军师压缩
LAST_ADVICE_FILE = STATE / "last_advice.md"
LOG_FILE = STATE / "log.md"
PROMPT_FILE = HERE / "advisor_prompt.md"
STRATEGY_FILE = HERE / "strategy.md"     # 策略手册：打法和取舍，每次都放进系统提示
SYSTEM_FILE = STATE / "system_prompt.md" # 运行时把上面两份拼起来交给 claude
PENDING_FILE = STATE / "pending_lessons.json"  # 军师提议、等用户采纳的经验
CORRECTION_HEAD = "## 用户纠正（优先级最高）"

MODEL = os.environ.get("SULTAN_ADVISOR_MODEL", "opus")
EFFORT = os.environ.get("SULTAN_ADVISOR_EFFORT", "high")
KNOW_MAX_LINES = 60   # 知识库超过这么多行，就请军师整理成精简版
POLL_SECONDS = 2.0
ROUND_RE = re.compile(r"^round_(\d+)\.json$")

# 配色
BG = "#1e1b18"
BG2 = "#2a2622"
FG = "#e8e0d0"
DIM = "#9a8f7e"
GOLD = "#d4a64a"
USER = "#8fb7d9"
WARN = "#e07a5f"


# ---------------------------------------------------------------- 存档/局面

def round_file(save_dir: Path, rnd: int) -> Path | None:
    """本局的 round_N.json；上一局留下的旧文件返回 None。"""
    p = save_dir / f"round_{rnd}.json"
    return p if sultan.is_current_game(p, save_dir) else None


def build_round_context(save_dir: Path, cfg: sultan.Config, rnd: int,
                        use_auto: bool = False) -> tuple[str, str]:
    """返回（上回合结算变化，当前局面文本），并刷新 state/current.md。

    回合刚开始时用 round_N.json；回合中途手动分析时用最新的 auto_save.json。
    """
    cur_path = None if use_auto else round_file(save_dir, rnd)
    if cur_path is None:
        cur_path = save_dir / "auto_save.json"
    cur = sultan.Save(cur_path, cfg)
    sultan.write_snapshot(cur, STATE / "current.md")
    snapshot = (STATE / "current.md").read_text(encoding="utf-8")
    diff = "（没有上回合的存档）"
    for old_name in (f"round_{rnd - 1}_end.json", f"round_{rnd - 1}.json"):
        old_path = save_dir / old_name
        if sultan.is_current_game(old_path, save_dir):
            lines = sultan.diff_saves(sultan.Save(old_path, cfg), cur)
            diff = f"{old_name} → {cur.path.name}\n" + ("\n".join(lines) or "没有变化")
            break
    return diff, snapshot


def read_text(p: Path, default: str = "") -> str:
    return p.read_text(encoding="utf-8").strip() if p.exists() else default


PLAN_RE = re.compile(r"【计划】(.*?)(?:【/计划】|\Z)", re.S)
KNOW_RE = re.compile(r"【知识库】(.*?)(?:【/知识库】|\Z)", re.S)
HIDDEN_MARKERS = ("【计划】", "【知识库】", "【机制】", "【经验】")
CORRECT_RE = re.compile(r"^\s*纠正\s*[:：]\s*(.+)$", re.S)
ADOPT_RE = re.compile(r"^\s*采纳\s*([\d\s,，、]*)$")


def split_result(text: str) -> tuple[str, str | None, list[str], str | None, list[str]]:
    """把军师的回答拆成：给用户看的部分、新计划、新机制条目、整理后的知识库、提议的经验。"""
    plan = m.group(1).strip() if (m := PLAN_RE.search(text)) else None
    know = m.group(1).strip() if (m := KNOW_RE.search(text)) else None
    visible = KNOW_RE.sub("", PLAN_RE.sub("", text))
    mechs, lessons, keep = [], [], []
    for line in visible.splitlines():
        t = line.strip().lstrip("-* ")
        if t.startswith("【机制】"):
            mechs.append(t[len("【机制】"):].strip())
        elif t.startswith("【经验】"):
            lessons.append(t[len("【经验】"):].strip())
        else:
            keep.append(line)
    return "\n".join(keep).strip(), plan or None, mechs, know or None, [x for x in lessons if x]


# ---------------------------------------------------------------- 策略手册

def build_system_prompt() -> Path:
    """advisor_prompt.md + strategy.md → state/system_prompt.md（每次调用前重建，手册改了立刻生效）。"""
    parts = [read_text(PROMPT_FILE)]
    if STRATEGY_FILE.exists():
        parts.append("# 策略手册（strategy.md，每次都在你的上下文里，不用再去读文件）\n\n"
                     + read_text(STRATEGY_FILE))
    SYSTEM_FILE.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    return SYSTEM_FILE


def add_to_strategy(entries: list[str], tag: str) -> int:
    """把条目写进手册“用户纠正”一节，返回实际新增条数。"""
    text = read_text(STRATEGY_FILE)
    new = [e.strip() for e in entries if e.strip() and e.strip() not in text]
    if not new:
        return 0
    lines = [f"- {e} [{tag} {time.strftime('%Y-%m-%d')}]" for e in new]
    if CORRECTION_HEAD not in text:
        text = text.rstrip() + f"\n\n{CORRECTION_HEAD}\n"
    head, rest = text.split(CORRECTION_HEAD, 1)
    body, sep, tail = rest.partition("\n## ")
    body = body.replace("（暂无）", "").rstrip()
    body = body + "\n" + "\n".join(lines) + "\n"
    STRATEGY_FILE.write_text(head + CORRECTION_HEAD + body + ("\n" + sep.lstrip("\n") + tail if sep else ""),
                             encoding="utf-8")
    return len(new)


def load_pending() -> list[str]:
    try:
        return json.loads(PENDING_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def apply_memory(rnd: int, plan: str | None, mechs: list[str], know: str | None) -> list[str]:
    """把计划和知识写回文件，返回给用户看的变更说明。"""
    changes = []
    if plan:
        PLAN_FILE.write_text(plan + "\n", encoding="utf-8")
        PLAN_HISTORY.mkdir(exist_ok=True)
        (PLAN_HISTORY / f"round_{rnd:03d}.md").write_text(plan + "\n", encoding="utf-8")
        if NOTES_FILE.exists():  # 旧备忘已并入计划
            NOTES_FILE.rename(NOTES_FILE.with_name(f"notes_merged_{time.strftime('%Y%m%d_%H%M%S')}.md"))
        changes.append("计划已更新")
    if know:
        KNOW_FILE.write_text(know + "\n", encoding="utf-8")
        changes.append("知识库已整理")
    elif mechs:
        existing = read_text(KNOW_FILE)
        new = [m for m in mechs if m and m not in existing]
        if new:
            with KNOW_FILE.open("a", encoding="utf-8") as f:
                for m in new:
                    f.write(f"- {m}\n")
            changes.append(f"机制 +{len(new)}")
    return changes


def load_session() -> dict:
    try:
        return json.loads(SESSION_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_session(rnd: int, sid: str):
    SESSION_FILE.write_text(json.dumps({"round": rnd, "session_id": sid}), encoding="utf-8")


def append_log(text: str):
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(text + "\n")


# ---------------------------------------------------------------- Claude

# 军师只能跑 sultan.py：相对路径和绝对路径的写法都放行，别的命令一律拒绝
_ABS = [str(HERE / "sultan.py"), (HERE / "sultan.py").as_posix(),
        "/" + (HERE / "sultan.py").as_posix().replace(":", "", 1).lower()[0] +
        (HERE / "sultan.py").as_posix()[2:]]
ALLOWED_BASH = [f"Bash(python{flag} {path}:*)"
                for path in ["sultan.py", *_ABS] for flag in ("", " -I")]

class Advisor:
    """在后台线程里跑 claude -p，把流式事件放进队列。"""

    def __init__(self, events: queue.Queue):
        self.events = events
        self.claude = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude.exe")
        self.proc: subprocess.Popen | None = None
        self.tasks: queue.Queue = queue.Queue()
        threading.Thread(target=self._worker, daemon=True).start()

    def submit(self, kind: str, prompt: str, rnd: int, resume: str | None):
        self.tasks.put((kind, prompt, rnd, resume))
        if self.proc is not None or self.tasks.qsize() > 1:
            self.events.put(("status", f"排队中（前面还有 {self.tasks.qsize()} 个）"))

    def stop(self):
        while not self.tasks.empty():
            with contextlib.suppress(queue.Empty):
                self.tasks.get_nowait()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def _worker(self):
        while True:
            kind, prompt, rnd, resume = self.tasks.get()
            try:
                if callable(prompt):
                    self.events.put(("begin_prep", None))
                    prompt = prompt(lambda msg: self.events.put(("status", msg)))
                self._run(kind, prompt, rnd, resume)
            except Exception as e:  # noqa: BLE001
                self.events.put(("error", f"{type(e).__name__}: {e}"))
            finally:
                self.proc = None

    def _run(self, kind, prompt, rnd, resume):
        cmd = [self.claude, "-p", "--model", MODEL,
               "--effort", EFFORT,
               "--output-format", "stream-json", "--verbose", "--include-partial-messages",
               "--append-system-prompt-file", str(build_system_prompt()),
               "--tools", "Bash,Read,Grep,Glob",
               "--allowedTools", *ALLOWED_BASH,
               "Read", "Grep", "Glob"]
        if resume:
            cmd += ["--resume", resume]
        env = os.environ.copy()
        env.pop("CLAUDECODE", None)  # 从 Claude Code 里启动时也能跑
        env["PYTHONIOENCODING"] = "utf-8"
        self.events.put(("begin", kind))
        t0 = time.time()
        self.proc = subprocess.Popen(
            cmd, cwd=HERE, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.proc.stdin.write(prompt.encode("utf-8"))
        self.proc.stdin.close()
        streamed = False
        result_text, sid = "", resume
        for raw in self.proc.stdout:
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue
            typ = ev.get("type")
            if ev.get("session_id"):
                sid = ev["session_id"]
            if typ == "stream_event":
                e = ev.get("event", {})
                if e.get("type") == "content_block_delta" and e.get("delta", {}).get("type") == "text_delta":
                    streamed = True
                    self.events.put(("text", e["delta"]["text"]))
            elif typ == "assistant":
                for block in ev.get("message", {}).get("content", []):
                    if block.get("type") == "tool_use":
                        inp = block.get("input", {})
                        what = inp.get("command") or inp.get("file_path") or inp.get("pattern") or ""
                        what = what.replace("python -I sultan.py", "").replace("python sultan.py", "").strip()
                        self.events.put(("tool", f"{block.get('name')}: {what[:60]}"))
                        self.events.put(("text", "\n"))  # 工具调用前后的文字分段
            elif typ == "result":
                result_text = ev.get("result") or ""
                if ev.get("is_error"):
                    self.events.put(("error", result_text or "Claude 返回错误"))
        self.proc.wait()
        err = self.proc.stderr.read().decode("utf-8", "replace").strip()
        if self.proc.returncode not in (0, None) and not result_text:
            self.events.put(("error", err[-500:] or f"claude 退出码 {self.proc.returncode}"))
            return
        if sid:
            save_session(rnd, sid)
        self.events.put(("done", result_text, streamed, time.time() - t0, kind, rnd))


# ---------------------------------------------------------------- 全局快捷键

def start_hotkey(callback, events: queue.Queue):
    """Ctrl+Alt+S 显示/隐藏。注册失败（被占用）就算了。"""
    def run():
        user32 = ctypes.windll.user32
        MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000
        if not user32.RegisterHotKey(None, 1, MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, ord("S")):
            events.put(("status", "快捷键 Ctrl+Alt+S 被占用，无法注册"))
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == 0x0312:  # WM_HOTKEY
                callback()
    if sys.platform == "win32":
        threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------- 界面

class Overlay:
    def __init__(self):
        self.events: queue.Queue = queue.Queue()
        self.cfg = sultan.Config()
        self.save_dir = sultan.find_save_dir()
        self.round = sultan.current_round(self.save_dir)
        self.advisor = Advisor(self.events)
        self.busy = False
        self.busy_since = 0.0
        self.stream_buf, self.stream_shown, self.stream_hidden = "", 0, False
        self.last_tool = ""
        self.answer_start = None
        self.collapsed = False
        self.hidden = False

        r = self.root = tk.Tk()
        r.title("苏丹军师")
        r.overrideredirect(True)
        r.attributes("-topmost", True)
        r.attributes("-alpha", 0.93)
        r.configure(bg=BG)
        sw = r.winfo_screenwidth()
        self.full_geom = (440, 600)
        r.geometry(f"{self.full_geom[0]}x{self.full_geom[1]}+{sw - 470}+80")

        base = "Microsoft YaHei UI"
        self.f_body = tkfont.Font(family=base, size=10)
        self.f_bold = tkfont.Font(family=base, size=10, weight="bold")
        self.f_small = tkfont.Font(family=base, size=9)
        self.f_title = tkfont.Font(family=base, size=10, weight="bold")

        # 标题栏（可拖动）
        bar = self.bar = tk.Frame(r, bg=BG2, height=30)
        bar.pack(fill="x")
        self.title_lbl = tk.Label(bar, text="", bg=BG2, fg=GOLD, font=self.f_title, padx=8)
        self.title_lbl.pack(side="left")
        for txt, cmd in (("×", self.quit), ("—", self.toggle_collapse)):
            b = tk.Label(bar, text=txt, bg=BG2, fg=DIM, font=self.f_title, padx=8, cursor="hand2")
            b.pack(side="right")
            b.bind("<Button-1>", lambda e, c=cmd: c())
        for txt, cmd in (("手册", lambda: os.startfile(STRATEGY_FILE)),  # noqa: S606
                         ("计划", self.open_plan)):
            b = tk.Label(bar, text=txt, bg=BG2, fg=DIM, font=self.f_small, padx=6, cursor="hand2")
            b.pack(side="right")
            b.bind("<Button-1>", lambda e, c=cmd: c())
        self.analyze_btn = tk.Label(bar, text="分析本回合", bg=BG2, fg=FG, font=self.f_small,
                                    padx=8, cursor="hand2")
        self.analyze_btn.pack(side="right")
        self.analyze_btn.bind("<Button-1>", lambda e: self.on_analyze_btn())
        for w in (bar, self.title_lbl):
            w.bind("<ButtonPress-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)

        self.body = tk.Frame(r, bg=BG)
        self.body.pack(fill="both", expand=True)
        self.status_lbl = tk.Label(self.body, text="", bg=BG, fg=DIM, font=self.f_small,
                                   anchor="w", padx=8)
        self.status_lbl.pack(fill="x")

        inp_frame = tk.Frame(self.body, bg=BG2)
        inp_frame.pack(side="bottom", fill="x", padx=6, pady=(4, 14))
        self.input = tk.Text(inp_frame, height=2, bg=BG2, fg=FG, font=self.f_body, relief="flat",
                             wrap="char", insertbackground=FG, padx=6, pady=4)
        self.input.pack(side="left", fill="x", expand=True)
        self.input.bind("<Return>", self._on_enter)
        send = tk.Label(inp_frame, text="发送", bg=GOLD, fg=BG, font=self.f_bold, padx=10,
                        cursor="hand2")
        send.pack(side="right", fill="y")
        send.bind("<Button-1>", lambda e: self.ask())

        txt_frame = tk.Frame(self.body, bg=BG)
        txt_frame.pack(fill="both", expand=True, padx=6)
        sb = tk.Scrollbar(txt_frame, width=10)
        sb.pack(side="right", fill="y")
        self.text = tk.Text(txt_frame, bg=BG, fg=FG, font=self.f_body, wrap="char",
                            relief="flat", padx=6, pady=4, yscrollcommand=sb.set, height=1,
                            insertbackground=FG, spacing1=2, spacing3=2)
        self.text.pack(fill="both", expand=True)
        sb.config(command=self.text.yview)
        self.text.tag_config("bold", font=self.f_bold, foreground=GOLD)
        self.text.tag_config("user", foreground=USER)
        self.text.tag_config("dim", foreground=DIM, font=self.f_small)
        self.text.tag_config("warn", foreground=WARN, font=self.f_bold)
        self.text.tag_config("note", foreground=DIM, font=self.f_small)
        self.text.config(state="disabled")

        grip = tk.Label(self.body, text="◢", bg=BG, fg=DIM, cursor="size_nw_se")
        grip.place(relx=1.0, rely=1.0, anchor="se")
        grip.bind("<ButtonPress-1>", self._resize_start)
        grip.bind("<B1-Motion>", self._resize_move)

        self.update_title()
        self.write_line(f"军师已就位（模型：{MODEL}）。新回合开始时会自动给建议；"
                        f"也可以点“分析本回合”，或在下面直接提问。Ctrl+Alt+S 显示/隐藏。", "dim")
        self.set_status("待命")

        start_hotkey(lambda: self.events.put(("toggle", None)), self.events)
        threading.Thread(target=self._watch_rounds, daemon=True).start()
        r.after(50, self._pump)
        r.after(2000, self._keep_on_top)

    # ---------- 窗口行为
    def _drag_start(self, e):
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def _drag_move(self, e):
        self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    def _resize_start(self, e):
        self._rs = (e.x_root, e.y_root, self.root.winfo_width(), self.root.winfo_height())

    def _resize_move(self, e):
        x0, y0, w0, h0 = self._rs
        w, h = max(300, w0 + e.x_root - x0), max(200, h0 + e.y_root - y0)
        self.full_geom = (w, h)
        self.root.geometry(f"{w}x{h}")

    def _keep_on_top(self):
        if not self.hidden:
            self.root.attributes("-topmost", True)
        self.root.after(2000, self._keep_on_top)

    def toggle_collapse(self):
        self.collapsed = not self.collapsed
        if self.collapsed:
            self.body.pack_forget()
            self.root.geometry(f"{self.full_geom[0]}x30")
        else:
            self.body.pack(fill="both", expand=True)
            self.root.geometry(f"{self.full_geom[0]}x{self.full_geom[1]}")

    def toggle_hidden(self):
        self.hidden = not self.hidden
        if self.hidden:
            self.root.withdraw()
        else:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.input.focus_force()

    def quit(self):
        self.advisor.stop()
        self.root.destroy()

    # ---------- 文本区
    def write_line(self, s: str, tag: str | None = None):
        self.text.config(state="normal")
        self.text.insert("end", s + "\n", tag or ())
        self.text.config(state="disabled")
        self.text.see("end")

    def write_raw(self, s: str):
        self.text.config(state="normal")
        self.text.insert("end", s)
        self.text.config(state="disabled")
        self.text.see("end")

    def render_answer(self, answer: str):
        """回答结束后，把流式插入的原文替换成带格式的版本。"""
        self.text.config(state="normal")
        if self.answer_start:
            self.text.delete(self.answer_start, "end")
        if self.text.get("end-2c") != "\n":
            self.text.insert("end", "\n")
        for line in answer.strip().splitlines():
            s = line.rstrip()
            if re.match(r"^#{1,6}\s", s):
                self.text.insert("end", re.sub(r"^#+\s*", "", s) + "\n", "bold")
                continue
            tag_all = "warn" if s.lstrip("*").startswith("⚠") else None
            parts = re.split(r"(\*\*[^*]+\*\*)", s)
            for p in parts:
                if p.startswith("**") and p.endswith("**") and len(p) > 4:
                    self.text.insert("end", p[2:-2], tag_all or "bold")
                elif p:
                    self.text.insert("end", p, tag_all or ())
            self.text.insert("end", "\n")
        self.text.insert("end", "\n")
        self.text.config(state="disabled")
        self.text.see("end")

    def set_status(self, s: str):
        self.status_lbl.config(text=s)

    def update_title(self):
        self.title_lbl.config(text=f"苏丹军师 · 第 {self.round} 回合")

    # ---------- 动作
    def on_analyze_btn(self):
        if self.busy:
            self.advisor.stop()
            self.set_status("已停止")
        else:
            self.analyze_round(self.round, auto=False)

    def analyze_round(self, rnd: int, auto: bool):
        self.write_line(f"━━ 第 {rnd} 回合{'开始' if auto else ''} · 分析中 ━━", "bold")
        append_log(f"\n## 第 {rnd} 回合 分析\n")
        save_dir, cfg = self.save_dir, self.cfg

        def make_prompt(progress) -> str:  # 在后台线程里跑
            progress("读取存档…")
            diff, snapshot = build_round_context(save_dir, cfg, rnd, use_auto=not auto)
            progress("整理 Wiki 索引…")
            cur = sultan.Save(save_dir / "auto_save.json", cfg)
            index = wiki.build_index(wiki.entries_for_save(cur), prefetch=True, progress=progress)
            when = "开始了（上回合已结算）" if auto else "进行中（下面是最新存档）"
            plan = read_text(PLAN_FILE)
            legacy = read_text(NOTES_FILE)
            know = read_text(KNOW_FILE)
            parts = [f"第 {rnd} 回合{when}。请按 advisor_prompt 的结构给出本回合建议，并输出更新后的【计划】。"]
            parts.append("## 本局计划（你上回合写的）\n" + (
                plan or "（还没有计划：这是本局第一次分析，请建立计划。）"))
            if legacy and not plan:
                parts.append("## 之前零散记下的备忘（并入计划后会归档）\n" + legacy)
            parts.append("## 机制知识（state/knowledge.md）\n" + (know or "（暂无）"))
            if len(know.splitlines()) > KNOW_MAX_LINES:
                parts.append(f"（知识库已超过 {KNOW_MAX_LINES} 行：请在回答最后用【知识库】…【/知识库】"
                             f"输出合并去重后的完整版，不超过 40 行。）")
            parts.append("## 上回合你给的建议\n" + read_text(LAST_ADVICE_FILE, "（无）"))
            parts.append(f"## 上回合结算带来的变化\n{diff}")
            parts.append(f"## 当前局面\n{snapshot}")
            parts.append(f"## Wiki 索引（当前卡牌和仪式，玩家写的，以配置为准）\n{index}")
            return "\n\n".join(parts)

        self.advisor.submit("analyze", make_prompt, rnd, None)  # 每回合开新会话

    def start_new_game(self):
        """回合数变小 = 开了新档：本局计划、建议、计划历史归档；机制知识保留。"""
        stamp = time.strftime("%Y%m%d_%H%M%S")
        archive = STATE / f"game_{stamp}"
        moved = False
        for p in (PLAN_FILE, LAST_ADVICE_FILE, NOTES_FILE, PLAN_HISTORY):
            if p.exists():
                archive.mkdir(exist_ok=True)
                p.rename(archive / p.name)
                moved = True
        SESSION_FILE.unlink(missing_ok=True)
        if moved:
            self.write_line(f"检测到新的一局：上一局的计划已归档到 state/{archive.name}，机制知识保留。", "dim")

    def open_plan(self):
        if PLAN_FILE.exists():
            os.startfile(PLAN_FILE)  # noqa: S606  用默认编辑器打开
        else:
            self.set_status("还没有计划：等第一次回合分析")

    def _on_enter(self, e):
        if e.state & 0x1:  # Shift+Enter 换行
            return None
        self.ask()
        return "break"

    def ask(self):
        q = self.input.get("1.0", "end").strip()
        if not q:
            return
        self.input.delete("1.0", "end")
        self.write_line(f"你：{q}", "user")
        append_log(f"\n**你**：{q}\n")
        if self.handle_manual(q):
            return
        sess = load_session()
        if sess.get("round") == self.round and sess.get("session_id"):
            prompt = (f"{q}\n\n（存档可能在你上次回答后变了；需要时先跑 "
                      f"`python sultan.py diff` 或相关命令确认。）")
            self.advisor.submit("ask", prompt, self.round, sess["session_id"])
        else:
            try:
                build_round_context(self.save_dir, self.cfg, self.round, use_auto=True)
            except Exception:  # noqa: BLE001
                pass
            prompt = (f"现在是第 {self.round} 回合。用户问：{q}\n\n"
                      f"## 本局计划\n{read_text(PLAN_FILE, '（还没有）')}\n\n"
                      f"当前局面在 state/current.md，机制知识在 state/knowledge.md，需要时再读。"
                      f"简洁回答；如果计划因此要变，最后附上完整【计划】。")
            self.advisor.submit("ask", prompt, self.round, None)

    def handle_manual(self, q: str) -> bool:
        """“纠正：…”直接写进手册；“采纳 [编号]”把军师提议的经验写进手册。都不调用模型。"""
        if m := CORRECT_RE.match(q):
            try:
                n = add_to_strategy([" ".join(m.group(1).split())], "用户")
            except OSError as e:
                self.write_line(f"写入手册失败：{e}", "warn")
                return True
            self.write_line("已写进策略手册“用户纠正”一节，下次提问起生效。" if n
                            else "手册里已经有这一条了。", "dim")
            return True
        if m := ADOPT_RE.match(q):
            pending = load_pending()
            if not pending:
                self.write_line("现在没有待采纳的经验。", "dim")
                return True
            nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
            picked = [pending[i - 1] for i in nums if 1 <= i <= len(pending)] if nums else pending
            if not picked:
                self.write_line(f"编号不对：现在有 1–{len(pending)} 条。", "warn")
                return True
            try:
                n = add_to_strategy(picked, "复盘")
                PENDING_FILE.unlink(missing_ok=True)
            except OSError as e:
                self.write_line(f"写入手册失败：{e}", "warn")
                return True
            self.write_line(f"已采纳 {n} 条，写进策略手册。没选的已丢弃。", "dim")
            return True
        return False

    def show_lessons(self, lessons: list[str]):
        PENDING_FILE.write_text(json.dumps(lessons, ensure_ascii=False), encoding="utf-8")
        self.write_line("军师提议写进策略手册：", "bold")
        for i, s in enumerate(lessons, 1):
            self.write_line(f"  {i}. {s}")
        self.write_line("输入“采纳”全部写入，“采纳 1 3”只写入部分；不理会就不写。", "dim")

    # ---------- 后台
    def _watch_rounds(self):
        """auto_save.json 的回合变了，并且本局的 round_N.json 已写出 → 新回合开始。"""
        auto = self.save_dir / "auto_save.json"
        seen_round = self.round
        seen_mtime = 0.0
        while True:
            time.sleep(POLL_SECONDS)
            try:
                m = auto.stat().st_mtime
                if m == seen_mtime:
                    continue
                seen_mtime = m
                n = sultan.current_round(self.save_dir)
            except OSError:
                continue
            if n and n != seen_round and round_file(self.save_dir, n):
                new_game = n < seen_round
                seen_round = n
                time.sleep(1.5)  # 等游戏把文件写完
                self.events.put(("new_round", n, new_game))

    def _pump(self):
        try:
            while True:
                kind, *data = self.events.get_nowait()
                self._handle(kind, data)
        except queue.Empty:
            pass
        if self.busy:
            extra = f" · {self.last_tool}" if self.last_tool else ""
            self.set_status(f"{MODEL} 思考中 {int(time.time() - self.busy_since)}s{extra}")
        self.root.after(100, self._pump)

    def _handle(self, kind, data):
        if kind == "toggle":
            self.toggle_hidden()
        elif kind == "status":
            self.set_status(data[0])
        elif kind == "new_round":
            self.round, new_game = data
            if new_game:
                self.start_new_game()
            self.update_title()
            if self.hidden:
                self.toggle_hidden()
            self.analyze_round(self.round, auto=True)
        elif kind == "begin_prep":
            self.busy, self.busy_since, self.last_tool = True, time.time(), ""
            self.analyze_btn.config(text="停止", fg=WARN)
        elif kind == "begin":
            self.busy, self.busy_since, self.last_tool = True, time.time(), ""
            self.stream_buf, self.stream_shown, self.stream_hidden = "", 0, False
            self.analyze_btn.config(text="停止", fg=WARN)
            self.text.config(state="normal")
            self.answer_start = self.text.index("end-1c")
            self.text.mark_set("answer_start", self.answer_start)
            self.text.mark_gravity("answer_start", "left")
            self.text.config(state="disabled")
        elif kind == "text":
            self.stream_buf += data[0]
            if self.stream_hidden:
                return
            cut = [i for m in HIDDEN_MARKERS if (i := self.stream_buf.find(m)) >= 0]
            end = min(cut) if cut else len(self.stream_buf)
            if end > self.stream_shown:
                self.write_raw(self.stream_buf[self.stream_shown:end])
                self.stream_shown = end
            if cut:
                self.stream_hidden = True
                self.set_status("正在更新计划…")
        elif kind == "tool":
            self.last_tool = data[0]
        elif kind == "done":
            result, streamed, secs, task, rnd = data
            visible, plan, mechs, know, lessons = split_result(result)
            self.answer_start = self.text.index("answer_start")
            self.render_answer(visible)
            append_log(result)
            if task == "analyze":
                LAST_ADVICE_FILE.write_text(f"（第 {rnd} 回合）\n{visible}\n", encoding="utf-8")
                if not plan:
                    self.write_line("（这次没有输出计划，计划沿用上一版）", "dim")
            try:
                changes = apply_memory(rnd, plan, mechs, know)
            except OSError as e:  # 写文件失败也不能让浮窗卡在“思考中”
                changes = []
                self.write_line(f"保存计划失败：{e}", "warn")
            if changes:
                self.write_line("（" + "，".join(changes) + "；点标题栏“计划”查看）", "dim")
            if lessons:
                try:
                    self.show_lessons(lessons)
                except OSError as e:
                    self.write_line(f"保存提议失败：{e}", "warn")
            self._idle(f"完成，用时 {secs:.0f}s")
        elif kind == "error":
            self.write_line(f"出错：{data[0]}", "warn")
            self._idle("出错")

    def _idle(self, msg):
        self.busy = False
        self.analyze_btn.config(text="分析本回合", fg=FG)
        self.set_status(msg)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    Overlay().run()
