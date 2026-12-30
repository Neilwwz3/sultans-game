# 苏丹的游戏 存档查看工具

只读工具：读游戏的自动存档和配置文件，把卡牌、仪式、属性整理成看得懂的文字。
**不修改存档，也不碰游戏文件。** 只用 Python 标准库，不用装依赖。

```powershell
cd sultans-game
python sultan.py status
```

## 命令

| 命令 | 作用 |
|---|---|
| `status` | 总览：回合、卡牌数量、苏丹卡、全部仪式（默认命令） |
| `rites` | 进行中的仪式、地点、已放入的卡 |
| `chars` | 列角色，可筛选、排序 |
| `items` | 列物品，同名合并，标出在仪式里或装备在谁身上 |
| `card 名字` | 一张卡的配置（基础标签、描述）和你手上的实例 |
| `rite 名字` | 仪式的卡槽要求、开始条件和全部结算分支 |
| `diff [旧] [新]` | 比较两个存档；默认是“本回合开始”对比“现在” |
| `watch` | 盯着自动存档，一有变化就打印差异，并更新 `state/current.md` |
| `snapshot` | 把当前局面写到 `state/current.md` |
| `wiki search/page/index` | 查 Wiki（本地缓存）；`page 名字 --find 关键词` 只看相关段落；`index` 为当前局面建摘要索引 |

全局选项 `--save` 选存档：`auto`（默认，自动存档）、`52`（第 52 回合开始）、`52end`（第 52 回合结束），或文件路径。

## 例子

```powershell
python sultan.py chars -w "魅力>=10" --has 女性 -s 魅力   # 魅力 ≥10 的女性，按魅力排
python sultan.py chars -w "体魄>=5,战斗>=5" --desk        # 只看桌面上空闲的
python sultan.py chars -n 小筹                            # 名字、头衔、标签里含“小筹”
python sultan.py items -n 宝石 -v                         # 带描述
python sultan.py rite 黄金鸟屋 -t                         # 带结算剧情文本
python sultan.py diff 50 53                               # 第 50 回合开始 → 第 53 回合开始
python sultan.py --save 40 status                         # 看旧回合
python sultan.py watch                                    # 边玩边看
```

## 数据说明

- 存档：`%USERPROFILE%\AppData\LocalLow\DoubleCross\SultansGame\SAVEDATA\<SteamID>\`
  - `auto_save.json` 是当前状态，回合中途也会写入；`round_N.json` / `round_N_end.json` 是每回合开始和结束时的快照。
- 配置：`<游戏目录>\Sultan's Game_Data\StreamingAssets\config\`（`cards.json`、`tag.json`、`rite\*.json`）。文件里有 `//` 注释和多余逗号，工具会先清理再解析。
- 只算手牌：存档 `cards` 里 `bagpos > 0` 的是手牌位置；`bagpos = 0` 的是场外未发放的卡（开命运商店后很多），不计入。仪式里的卡单独算。
- 角色属性 = 配置里的基础标签 + 存档里记录的增量（培养、事件获得的），再加上装备的标签。
- 品级：配置里的 `rare` 1–4 对应 石/铜/银/金。
- 剧情改名的卡（存档里是 `change_card_name_…` 文本键）用繁体中文表翻译，所以会显示成繁体，如“鏡中的生靈”。
- 仪式列表方括号里的数字是存档的 `life` 字段，推测是剩余回合，未完全确认。
- 结算分支照配置原样列出条件和结果（如 `s2.is`、`counter+7000201`），具体含义还要对照游戏理解。

路径不同时用环境变量 `SULTAN_GAME_DIR`（游戏目录）和 `SULTAN_SAVE_ROOT`（`SAVEDATA` 目录）指定。

## 游戏内军师浮窗

这是旧版可选功能，会调用外部 CLI 并发送游戏局面。只查看存档时运行上面的本地命令即可。归档不含存档、局面、问答记录、个人纠正和 Wiki 缓存。

```powershell
pythonw overlay.py
```

或双击 `启动军师浮窗.cmd`。

- 置顶的半透明小窗口：拖标题栏移动，拖右下角 ◢ 调大小，“—”折叠成一条，Ctrl+Alt+S 显示/隐藏。
- **新回合开始时自动分析**：检测到新的 `round_N.json`（上回合结算完、新回合开始）就把局面、上回合结算变化和备忘发给 Claude，建议直接写在浮窗里。
- “分析本回合”按钮：回合中途手动再分析一次（用最新的 `auto_save.json`）；分析时这个按钮会变成“停止”。
- 底部输入框直接提问（Enter 发送，Shift+Enter 换行）。同一回合的问答共用一个会话，Claude 记得前面说过什么；新回合开新会话。
- **长线一致性**：每回合开一个新会话，靠下面这些文件衔接，而不是靠越拉越长的对话：
  - `state/plan.md`：本局计划。军师每回合整份重写，不超过 30 行，过时的内容会删掉；每回合的版本存在 `state/plan_history/`。点标题栏的“计划”可以打开。
  - `state/knowledge.md`：跨局的机制知识，军师用【机制】行追加；超过 60 行时会让它合并成 40 行以内。
  - `state/last_advice.md`：上回合的建议。下回合军师会对照结算变化复盘。
  - 开新档时，计划和上回合建议会归档到 `state/game_时间/`，机制知识保留。
- **Wiki 本地缓存**：页面存在 `wiki_cache/`，30 天内不重新下载。每回合为苏丹卡、仪式、手牌建一份摘要索引（约 4000 字）放进提示；要细节时军师用 `wiki page 名字 --find 关键词` 读本地缓存里的相关段落。
- **策略手册** `strategy.md`：打法上的判断和取舍（每回合例行、分工、苏丹卡怎么分配、声望、避坑、困难难度骰子概率表），每次调用都完整放进系统提示。每条都标了来源：[用户]/[算]/[指南]/[TapTap]。点标题栏的“手册”可以打开，直接改也行。
  - 输入框里打 `纠正：……`：这句话直接写进手册的“用户纠正”一节，不调用模型，下次提问起生效。这一节优先于其他所有内容。
  - 军师复盘时可能会提议 1–2 条经验。打 `采纳` 全部写入，打 `采纳 1` 只写入第 1 条；不理会就不写。
- 完整问答记在 `state/log.md`。

后台调用的是 Claude Code 命令行（`claude -p`，走订阅额度），默认 Opus、思考力度 high；用环境变量 `SULTAN_ADVISOR_MODEL`、`SULTAN_ADVISOR_EFFORT` 可以改。
项目知识（存档字段含义、哪些还没确认）在 `CLAUDE.md`，军师每次都会读。
浮窗里的 Claude 只能运行 `python sultan.py …` 和读文件，别的命令都会被拒绝。它的角色说明在 `advisor_prompt.md`，可以按需要修改。

游戏要用**窗口化或无边框全屏**模式，独占全屏时浮窗会被游戏盖住。
