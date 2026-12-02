# Quant_QMT_DownQueueRotate 从未运行诊断（2026-12-03）

> **2026-12-03 更新（YG 拍板）**：本任务已停用（`State=Disabled`）。原因：miniQMT 已永久停服，主号客户端不再产生新的 `down_queue` 下载缓冲；继续轮转没有对象，且 `--apply` 会真实删除 24 小时前文件，保留运行只有副作用没有收益。恢复需 YG 明确拍板并重新评估。

## 一句话结论

历史结论：不是触发器损坏，也不是设计成手工跑。任务在 **2026-12-02 21:20:16** 才注册，当天 20:00 的 `StartBoundary` 已经过去，注册后不存在“错过的运行”可补；触发器本身有效，`NextRunTime` 已正常排到 **2026-12-03 20:00:00**。当前结论：该任务已按 YG 指令停用，不再运行。

## 当前状态（2026-12-03 更新）

```text
State=Disabled
LastRunTime=1999-11-30 00:00:00
LastTaskResult=267011 (0x41303)
NextRunTime=2026-12-03 20:00:00
Action=D:\venvs\p16_chain\Scripts\python.exe "D:\QuantLab\scripts\qmt_down_queue_rotate.py" --apply
```

`NextRunTime` 仍显示 20:00，是禁用任务保留的触发器计算值，不代表会执行；任务已 `Disabled`，实际不会再被调度。停用原因见文首更新块。

## 证据

### 1. 任务运行态（2026-12-03 01:39 复核）

```text
State=Ready
LastRunTime=1999-11-30 00:00:00
LastTaskResult=267011 (0x41303)
NextRunTime=2026-12-03 20:00:00
NumberOfMissedRuns=0
Principal=Administrator LogonType=S4U RunLevel=Highest
Action=D:\venvs\p16_chain\Scripts\python.exe "D:\QuantLab\scripts\qmt_down_queue_rotate.py" --apply
WorkingDirectory=D:\QuantLab
```

- `1999-11-30 00:00:00` 是“从未运行”的哨兵值。
- `267011 = 0x41303 = SCHED_S_TASK_HAS_NOT_RUN`，语义是“任务尚未运行”，不是执行失败。

### 2. 任务文件时间戳

```text
C:\Windows\System32\Tasks\Quant_QMT_DownQueueRotate
CreationTime = 2026-12-02 21:20:16
LastWriteTime = 2026-12-02 21:20:16
```

同一时刻的 Git 记录：

```text
23ab019 2026-12-02 21:19:56 +0800 Merge pull request #36 from defliu/feat/qmt-down-queue-rotate
```

PR #36 合并后约 20 秒注册任务，创建时间晚于当天 20:00 触发点约 1 小时 20 分。

### 3. 触发器 XML 关键字段

```xml
<Triggers>
  <CalendarTrigger>
    <StartBoundary>2026-12-02T20:00:00+08:00</StartBoundary>
    <ScheduleByDay>
      <DaysInterval>1</DaysInterval>
    </ScheduleByDay>
  </CalendarTrigger>
</Triggers>
```

- 没有 `Enabled=false`。
- 没有 `Repetition`，不存在重复间隔与日触发器冲突。
- 没有 `EndBoundary`，触发规则未过期。
- `StartWhenAvailable=true` 只补“任务已存在但触发时机器不在线”的错过运行，不会把“任务创建前已过去的时间点”补成一次运行；这解释了 `NumberOfMissedRuns=0`。

完整 XML 存档：`docs/reports/Quant_QMT_DownQueueRotate_20261203.xml`。

### 4. 设计意图

`scripts/register_qmt_down_queue_rotate_task.ps1` 明确写的是每日 20:00：

```text
Quant_QMT_DownQueueRotate   daily 20:00 -> qmt_down_queue_rotate.py --apply
```

注册脚本默认 `-At "20:00"`，注释解释 20:00 位于收盘后、客户端 20:54/21:10 自重启之前，避免轮转与客户端重启或下单窗口相撞。`after the 20:54/21:10 client self-restarts` 的措辞容易被误读为“晚于当晚重启”，实际执行时点是当晚重启之前、前一晚重启之后；建议后续把注释改成 `before the 20:54/21:10 ...`，但不影响任务逻辑。

## 跑起来会做什么（副作用）

脚本：`scripts/qmt_down_queue_rotate.py`，任务参数 `--apply`。

- **路径硬约束**：只处理主号模拟端 `D:\国金QMT交易端模拟`；其他路径（含交易版、沙箱）返回 exit 5，不触碰。
- **扫描范围**：只扫 `<client>\userdata_mini` 一层，只匹配 `down_queue_<纯数字>` 普通文件；`down_queue_*__mutex` 等拿不准的文件不删。
- **删除方式**：`--apply` 且停机开关 `data\schedules\qmt_down_queue_rotate_off` 不存在时，先写清单 `data\schedules\qmt_down_queue_rotate_<ts>.txt`，再把超过 `--keep-hours`（默认 24 小时）的文件 rename 成 `.rotate_tmp_<ts>_<idx>` 后删除；rename 失败视为被占用，跳过该文件，不中断整轮。
- **不需要停客户端**：2026-12-02 实测这些缓冲文件未被锁定，rename 可在客户端运行时完成。
- **退出码**：0 正常（含停机开关命中）/ 3 参数错 / 5 路径越界。
- **真实副作用**：会删除 24 小时前的 QMT 下载缓冲文件。`down_queue_*` 不在“交易数据永久保存”清单内，但仍是不可逆删除，首次 `--apply` 前应人工确认候选清单。

## 修法（历史方案；任务已停用）

以下为停用前的诊断方案，仅作未来恢复时参考；当前任务已 `Disabled`，不再有首跑或补跑。触发器本身不需要修。可选动作按风险从低到高：

1. **只验证不删除**：手工跑默认 dry-run，不传 `--apply`：

   ```powershell
   D:\venvs\p16_chain\Scripts\python.exe D:\QuantLab\scripts\qmt_down_queue_rotate.py
   ```

2. **恢复后等下一个 20:00**：先由 YG 拍板恢复任务，再按触发器自然运行，不需要改任何字段。
3. **恢复后要补跑当天**：只能人工拍板后执行 `Start-ScheduledTask -TaskName Quant_QMT_DownQueueRotate`（会带 `--apply` 真删）。更稳妥的顺序是先 dry-run 看候选数量，再决定是否补跑。
4. **不建议**为了“让首日跑起来”把 `StartBoundary` 改成过去时间：过去时间不会补跑，只会继续保持下一次 20:00 触发，属于无效改动。
5. **可选文案加固**：给任务加 `Description` 说明“注册日晚于 20:00，首跑为次日”；把注册脚本里的 `after the 20:54/21:10` 改为 `before the 20:54/21:10`。二者都不改触发语义。

## 未改动线上

未修改任务触发器、开关、时间，未执行 `Start-ScheduledTask`，未运行 `--apply`；本轮只做只读查询、XML 导出和本报告落盘。任务当前 `State=Disabled` 是 YG 指令的结果，不是本报告操作。
