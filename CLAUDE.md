# 苏丹的游戏 存档工具

这个目录是一个只读工具，用来读《苏丹的游戏》的存档和配置。浮窗军师（overlay.py）后台的 Claude 和平时在这里开的 Claude Code 会话都会读这份文件。

## 文件
- `sultan.py`：命令行工具。`python sultan.py -h` 看全部命令。
- `overlay.py`：游戏内浮窗。用 `claude -p` 调用军师，军师的角色和输出协议在 `advisor_prompt.md`。
- `strategy.md`：策略手册（打法判断，不是规则事实），浮窗每次调用时和 `advisor_prompt.md` 拼成系统提示。“用户纠正”一节由浮窗的“纠正：”和“采纳”写入，优先级最高。
- `state/`：运行时数据，不要手改格式。
  - `current.md`：局面快照
  - `plan.md`：本局计划，军师每回合整份重写
  - `knowledge.md`：跨局的机制知识
  - `last_advice.md`：上回合的建议
  - `log.md`：完整问答记录

## 数据事实（已核实）
- 存档目录：`%USERPROFILE%\AppData\LocalLow\DoubleCross\SultansGame\SAVEDATA\<SteamID>\`。
  - `auto_save.json` 是当前状态，回合中途也会写入。
  - `round_N.json` 在第 N 回合开始时写出（上回合已结算），`round_N_end.json` 在回合结束时写出。
- 开新档时，上一局后面回合的 `round_N` 文件会残留。所以当前回合要以 `auto_save.json` 的 `round` 为准；修改时间比本局 `round_1.json` 早 10 分钟以上的回合文件，属于上一局。
- 手牌：存档 `cards` 里 `bagpos > 0` 的才是手牌，值就是位置，同一格可以叠放多张。`bagpos = 0` 的是场外、还没发放的卡，开了命运商店后会有上百张，不能当成可用的卡。
- 放进仪式的卡在 `rites[].cards` 里，不在 `cards` 里。
- 角色属性 = `cards.json` 的基础标签 + 存档 `tag` 里的增量 + 装备的标签。存档增量用英文代码，名字对照在 `tag.json`。
- 难度：存档 `difficulty` 3 = 困难（与 `sudan_card_init_life`=5 吻合）。1/2 = 简单/普通是按 Wiki 推定的。
- 品级：`rare` 1/2/3/4 = 石/铜/银/金（Wiki 上黄金鸟 rare=4 标为金）。
- 仪式每回合会重新生成 uid，比较时要按 id。
- 配置 JSON 里有 `//` 注释和多余逗号，要用 `sultan.load_json` 读。
- 剧情改名的卡存的是 `change_card_name_…` 文本键，这里只能用繁体中文表翻译。

## 未确认
仪式和苏丹卡的 life 字段含义仍须对照游戏画面核实。

## 结算条件写法
- `s1`/`s2`… 是卡槽。`s2.is:2000461` 指定某张卡。`!s2` 表示卡槽空着。`s3.纵欲的痕迹:1` 表示带这个标签。
- `s3+标签:1` 加标签，`clean.s1` 移除卡槽里的卡，`card:ID` 获得卡，`coin:10` 获得金币，`rite:ID` 开新仪式。
- `counter.X>=n` / `counter+X:1` 是内部计数器。
- `f:s3.rare-s1.rare>=0` 是公式条件。
- `sultan.py rite` 会在 ID 后面标出名字。
