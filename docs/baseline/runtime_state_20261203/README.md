# 运行态状态文件审计基线（2026-12-03）

## 这是什么

本目录是 **运行态状态文件（runtime state）在某一个时刻的逐字节快照**，采集于 **2026-12-03 13:50**（T-20261203-003 / Work W22）。

**它不是运行时读取源。** 任何脚本都不应、也不会从这里读取状态。真正被程序读写的是 `projects/Project_16_LightGBM股票大师/data/` 与 `projects/Project_23_每日模拟盘/state/` 下的同名文件。

本目录唯一用途是**审计基线**：这些文件已在同一批次被 `git rm --cached` 摘出版本控制，从此不再进 git 历史。若日后需要回答「摘跟踪那一刻它到底是什么值」「某次状态异常是不是从这时开始漂移」，只有这里能给出可校验的原始字节。

## 为什么摘跟踪

2026-12-02 18:07:59 一次 `git reset --hard`（reflog：`144a3fc reset: moving to ORIG_HEAD`）把 `model_panel_binding.json` 连同 11-09~11-30 四次周更写入的 `gate_rejected` 全部回滚到 11-08 提交 `bb7c498` 那一版，导致 B2 卡片长期显示「上次门禁拒绝 2026-11-02」。

根因不是门禁坏了，是**运行态文件被 git 跟踪**：git 会把它们当代码一样回滚，而它们其实是程序每次运行都要改写的状态。摘跟踪 + 追加式门禁历史（`data/schedules/gate_history.jsonl`）一起解决这类复发。

## 文件清单与写入方

| 快照文件 | 源路径（运行时真实位置） | 写入方 |
|---|---|---|
| `P16_model_panel_binding.json` | `projects/Project_16_LightGBM股票大师/data/model_panel_binding.json` | `promote_model.py:181-182`（promote 成功，整份 dict 重写）；`run_scheduled.ps1:346`（策略层门禁 FAIL，`Add-Member gate_rejected` + `Set-Content`）；`run_scheduled.ps1:377`（模型层门禁 FAIL，同上） |
| `P16_g2_live_model.json` | `projects/Project_16_LightGBM股票大师/data/g2_live_model.json` | `train_g2.py:391-392`（仅 `--promote` 且 G1~G3 门禁通过时写 live 指针）；`run_scheduled.ps1:405-431` 只读+备份，不写 |
| `P16_strategy_capital.json` | `projects/Project_16_LightGBM股票大师/data/strategy_capital.json` | `strategy_capital.py:249-250`（每次重算资金池后写） |
| `P23_chain_g2_state.json` | `projects/Project_23_每日模拟盘/state/chain_g2_state.json` | `paper/engine.py:75-80` `save_state()`（tmp + `os.replace` 原子写），由 `run_paper.py` 以 `run_key=chain` 驱动 |
| `P23_chain_v13_state.json` | `projects/Project_23_每日模拟盘/state/chain_v13_state.json` | 同上（`run_key=chain`，name=`v13`） |
| `P23_g2_state.json` | `projects/Project_23_每日模拟盘/state/g2_state.json` | 同上（旧链，无 `run_key` 前缀；2026-11-05 起冻结为历史基线） |
| `P23_v13_state.json` | `projects/Project_23_每日模拟盘/state/v13_state.json` | 同上（旧链，同上） |

`paper/engine.py:44` 决定文件名：`base = ("%s_%s" % (run_key, name)) if run_key else name`，`state_path = os.path.join(STATE_DIR, "%s_state.json" % base)`。

## 采集方式与校验

逐字节复制（`Copy-Item`，非文本转换），7 个文件 sha256 与源文件逐一比对全部 MATCH：

| 文件 | 字节 | sha256（前 16 位） | 比对 |
|---|---|---|---|
| `P16_model_panel_binding.json` | 943 | `A8214B08CC8261FF` | MATCH |
| `P16_g2_live_model.json` | 1118 | `1CA3434A335C038A` | MATCH |
| `P16_strategy_capital.json` | 163 | `B009DF129111465F` | MATCH |
| `P23_chain_g2_state.json` | 182 | `431C722CF46A84FD` | MATCH |
| `P23_chain_v13_state.json` | 1068 | `8B63AF88DCB211DD` | MATCH |
| `P23_g2_state.json` | 727 | `DF5D4E160FA0AAEA` | MATCH |
| `P23_v13_state.json` | 1054 | `076178DC09A8A378` | MATCH |

注意：源文件在磁盘上是 CRLF（`core.autocrlf=true`），快照是同一份磁盘字节，因此快照同样是 CRLF。与 git blob 内的 LF 版本字节数不同是正常的，内容等价。

## 使用约定

- 这些快照**只读**。不要把它复制回运行时路径来「恢复状态」—— 运行态有它自己的语义（见 `docs/reports/运行态状态文件摘跟踪与门禁历史_20261203.md` 的自愈能力评估）。
- 新增运行态文件要摘跟踪时，按同一格式再开一个 `runtime_state_<YYYYMMDD>/` 目录，不要覆盖本目录。
- 本目录内的文件是证据，删除即破坏审计链。
