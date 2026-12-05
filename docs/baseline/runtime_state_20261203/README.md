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
| `P16_qmt_trade_log.csv` | `projects/Project_16_LightGBM股票大师/data/qmt_trade_log.csv` | `qmt_signal_hub.py::append_ledger()`（执行壳 `/report/v13` 成交回写，读全量字节 → tmp + `os.replace`，写前 `copy2` 出 `.bak_hub_<date>` 且存在则不覆盖）；`qmt_config.py:134 append_trade_rows()`（外部腿追加，miniQMT 停用后不再触发）。**只增不删的审计凭据。** |

`paper/engine.py:44` 决定文件名：`base = ("%s_%s" % (run_key, name)) if run_key else name`，`state_path = os.path.join(STATE_DIR, "%s_state.json" % base)`。

## 采集方式与校验

逐字节复制（`Copy-Item`，非文本转换），8 个文件 sha256 与源文件逐一比对全部 MATCH：

| 文件 | 字节 | sha256（前 16 位） | 比对 |
|---|---|---|---|
| `P16_model_panel_binding.json` | 943 | `A8214B08CC8261FF` | MATCH |
| `P16_g2_live_model.json` | 1118 | `1CA3434A335C038A` | MATCH |
| `P16_strategy_capital.json` | 163 | `B009DF129111465F` | MATCH |
| `P23_chain_g2_state.json` | 182 | `431C722CF46A84FD` | MATCH |
| `P23_chain_v13_state.json` | 1068 | `8B63AF88DCB211DD` | MATCH |
| `P23_g2_state.json` | 727 | `DF5D4E160FA0AAEA` | MATCH |
| `P23_v13_state.json` | 1054 | `076178DC09A8A378` | MATCH |
| `P16_qmt_trade_log.csv` | 15540 | `B1825D008961C8E6` | MATCH（2026-12-05 补账后重新采集，见下） |

### 2026-12-05 追加：账本快照

`P16_qmt_trade_log.csv` 于 **2026-12-05 16:44** 追加采集（T-20261205-002 / Work W33），与其余 7 个文件不同批。

原因：账本在 2026-12-02 18:07:59 那次 `git reset --hard` 里被从 195 行回滚到 145 行，丢了 2026-11-09 ~ 2026-12-01 共 50 笔真实成交。2026-12-05 经 YG 批准，以 `qmt_trade_log.csv.bak_hub_20261201`（194 行完整态）为基底，并入当前文件独有的 2026-12-03 那 7 行，再补回 2026-12-01 11:12:11 的 1 笔（`301129.SZ SELL 700@18.93`），恢复为 **202 行**（201 条数据 + 表头），SHA256 `B1825D008961C8E636BAD63C49BCA831F3655E3F203B39C39A12CC96E283D4A6`，随后与其余 7 个文件一样被 `git rm --cached` 摘出跟踪。

因此本文件记录的是**补账完成后**的状态，不是 2026-12-03 13:50 的原始残缺态（后者留在 `D:\QuantLab_bak\qmt_trade_log_pre_restore_20261205_155854\qmt_trade_log.csv.current`，SHA256 `BEA63B530DCC2934B0BBE574683259246CE75F24426B8203086082F9C956E69E`，152 行）。

注意：源文件在磁盘上是 CRLF（`core.autocrlf=true`），快照是同一份磁盘字节，因此快照同样是 CRLF。与 git blob 内的 LF 版本字节数不同是正常的，内容等价。

## 使用约定

- 这些快照**只读**。不要把它复制回运行时路径来「恢复状态」—— 运行态有它自己的语义（见 `docs/reports/运行态状态文件摘跟踪与门禁历史_20261203.md` 的自愈能力评估）。
- 新增运行态文件要摘跟踪时，按同一格式再开一个 `runtime_state_<YYYYMMDD>/` 目录，不要覆盖本目录。
- 本目录内的文件是证据，删除即破坏审计链。
