# repowiki 补卡：计划任务环境变量与渠道判定（DSH_HOME 锚点）

- 任务：W57（W52 遗留事项 1），YG 已批准补卡
- 日期：2026-12-06
- 分支：`docs/repowiki-dsh-anchor-20261206`（基于 `f62c33d`）
- worktree：`D:\QuantLab_wt\w57repowiki`
- 结论：**采用方案 B（新建卡），`check` 前后均为 9 项 MODIFIED、集合逐条相同，`lint --strict` rc=0。未修 9 个历史漂移，未动两个 quark ps1，未 push、未合 master。**

---

## 一、改前 / 改后 `[MODIFIED]` 计数

### 改前（`f62c33d`，worktree 建好、字节镜像恢复基线后）

```
[DRIFT] 共 9 项差异（modified=9 added=0 deleted=0）
CHECK_RC=1
```

9 项清单：

```
knowledge/zh/A股量化策略项目集（projects_）/Project_19 可转债双低（loose_call 模拟盘前向）/技术栈.md
knowledge/zh/A股量化策略项目集（projects_）/Project_19 可转债双低（loose_call 模拟盘前向）/架构设计.md
knowledge/zh/A股量化策略项目集（projects_）/Project_19 可转债双低（loose_call 模拟盘前向）/概述.md
knowledge/zh/A股量化策略项目集（projects_）/Project_19 可转债双低（loose_call 模拟盘前向）/特殊配置与命令.md
knowledge/zh/A股量化策略项目集（projects_）/Project_19 可转债双低（loose_call 模拟盘前向）/编码规范.md
knowledge/zh/QuantLab A股量化策略平台（根仓库）/A股量化策略项目集（projects_）/Project_16 LightGBM 股票大师（特征面板 + 双轨选股 + QMT执行）/特殊配置与命令.md
zh/content/术语表.md
zh/content/知识库导航.md
zh/content/部署与运维/环境搭建与部署配置.md
```

### 改后（补卡 + append 完成）

```
[DRIFT] 共 9 项差异（modified=9 added=0 deleted=0）
CHECK_RC=1
```

**计数不变、集合逐条相同、`added=0`**：新卡已被 `append` 写进 `lock.json` 指纹表（`count` 243 → 244），所以不以 `added` 形式出现；9 个历史漂移一个都没碰。

### lint

```
[OK] 244 篇卡片无证据缺口（cutoff=2026-11-20）
LINT_RC=0
```

---

## 二、方案选择：为什么是 B（新建卡）

### 方案 A（在原卡追加）实测否决

目标原卡 `zh/content/部署与运维/环境搭建与部署配置.md`：

```
len=89087 first3=35,32,231 CRLF=739 LF=739
```

否决理由有两条，都是实测出来的：

1. **行尾会被整体重写**。`repowiki_provenance.py::atomic_write` 用 `newline="\n"` 打开文件，`append` 会把整张卡从 739 行 CRLF 全部改写成 LF。git 上表现为 89 KB 全文件 diff，历史内容无法 review，违反「只追加不改写」的精神。
2. **会顺手「修掉」一个历史漂移**。该卡本来就在 9 个 MODIFIED 里；`append` 成功后会刷新它的 sha256 指纹，`check` 就不再报它 —— 9 项变 8 项。这等于未经批准修掉了 W57 红线明确要求「不修」的历史漂移。

同一个理由也适用于 `zh/content/知识库导航.md`（同在 9 项漂移名单里），所以导航登记这一动作本次也没做，见「五、遗留」。

### 封存机制确认

「封存」不是文件只读标记，而是 `lock.json` 的 sha256 指纹基线：`check` 比当前 sha 与基线，不一致报 `[MODIFIED]`；`append` 拒绝在 sha 不符时静默写入（无 `--allow-drift` 直接 `[CONFLICT]` rc=3）。所以「封存卡」= 基线已记录且当前内容与基线一致的卡，任何改写都要走 `append` 并刷新指纹。

### 方案 B 落地

新建 `zh/content/部署与运维/计划任务环境变量与渠道判定.md`，`append` 一次成型：

```
[APPEND] 已追加 4579 字符 -> zh/content/部署与运维/计划任务环境变量与渠道判定.md（指纹已刷新）
APPEND_RC=0
```

`lock.json` 变化（`git diff` 原文节选）：

```
-  "count": 243,
+  "count": 244,
+    "zh/content/部署与运维/计划任务环境变量与渠道判定.md": {
+      "mtime": 1796561796,
+      "sha256": "41ca794b3b93b42f61f1212f0561b078d8cc29b9473854ff086c2d926cfeb0bf",
+      "size": 7912
+    },
-    "at": "2026-12-02T00:30:00",
+    "at": "2026-12-06T20:56:36",
     "drift_forced": true,
```

（最终版 7,912 B，`sha256=41ca794b…b0bf`，`last_append.at=2026-12-06T20:56:36`。中途曾因修正三处事实错误重写一次，`count` 只加 1，未产生重复键。）

新卡放进 `部署与运维/` 而不是 `knowledge/zh/`：`iter_cards()` 扫描 `knowledge/zh` 与 `zh/content` 两个根，后者是「按主题的体系化文档」，本卡讲的是运维机制而非某个代码模块，归 `部署与运维/` 与既有 `环境搭建与部署配置.md` 同层最自然。

---

## 三、新卡路径

```
D:\QuantLab\.qoder\repowiki\zh\content\部署与运维\计划任务环境变量与渠道判定.md
```

相对 repowiki 根：`zh/content/部署与运维/计划任务环境变量与渠道判定.md`

文件属性：

```
len=7912 first3=35,32,232 CRLF=0 LF=102
```

UTF-8 无 BOM（首 3 字节 `# 计` 的 UTF-8 编码），LF-only —— 与 `append` 的 `newline="\n"` 行为一致，也与 repowiki 其余新卡一致。

---

## 四、卡片正文摘要

标题：`# 计划任务环境变量与渠道判定`

定位段：记录「外部 CLI 靠环境变量存在性做渠道/身份分支」这一类机制，以及 Windows 计划任务以 S4U 身份运行时的运维处置口径；适用于所有由计划任务非交互调用的 CLI 包装脚本，不限于夸克。

更新节：`## 2026-12-06 更新：S4U 计划任务下的夸克 CLI 渠道判定与 DSH_HOME 锚点（T-20261206-008 / W52）`

| 小节 | 内容 |
| --- | --- |
| 现象 | S4U 下 CLI 返回 `{"code":-103,"msg":"未登录，请先执行 login 命令完成登录授权",...}`；两任务长期 `LastTaskResult=2`；同机同账号交互式手工跑却正常 → 运行环境差异，不是授权丢失。并明确 `-103` 只是链上最后一环，11-28～12-05 的 `Result=2` 另有更早原因。 |
| 判据 | `quark-drive.cjs:45` 的 `Lw(s)` 只看 `DSH_SESSION_ID` / `DSH_HOME` 是否 `!== void 0`；`wI` 首项 `["deepseek",Lw]` 命中即短路。配置路径 `si(s)=path.join(lt,s,"config.json")`。本机：`deepseek/config.json` 存在 1,211 B；`openclaw` / `codex` 的 config 均不存在；`~/.quark-drive` 目录不存在。 |
| 修法 | 两包装脚本 `$OutputEncoding` 之后、调 python 之前插入 `if (-not $env:DSH_HOME) { $env:DSH_HOME = "<项目>\.channel-anchor" }`；落点 `run_quark_share_update.ps1` 61/67 行、`run_quark_backup.ps1` 65/71 行。锚点路径刻意不建（两处实测 `EXISTS=False`）；用 `-not` 判空避免覆盖交互会话真实值；只补 `DSH_HOME` 即可（`Lw()` 是「或」）。 |
| 验证方法 | ① `resolve-agent` 两次对照（清空 → 非 deepseek；补锚点 → `QK_AGENT_ID=deepseek`）。② `-103` 三段口径：改前计划任务侧两个日志 `-103`/`未登录` 全文 0 命中（backup：`解释器不存在`×2 → `SKIP：夸克 CLI 未找到`×6；share_update：`解释器不存在`×1 → `前置/CLI 失败`×1）；`-103` 与 `code:0` 手工对照见 W52 报告 §3.4；改后 `scheduler.log` 出现 `上传成功：code=0 msg=成功 耗时=274s`、`exit=0`。并写明交互式 Codex 会话清空变量会落到 `codex` 渠道、**不能冒充 `-103` 证据**。③ 升级后复核 `Lw()` 是否仍是存在性判定。 |
| 影响范围 | 所有 S4U / 非交互调用 `quark-drive.cjs` 的计划任务（现役两个 + 今后新增）；交互式 TRAE/客户端自带 `DSH_*` 不受影响；这是渠道选择问题不是鉴权问题（账号仍是「夸父8457」）；可推广到任何「靠环境变量存在性做分支」的 CLI。 |
| prov | `口径` / `来源` / `复算` / `校验: VERIFIED`（2026-12-06，W52/T-20261206-008 实测）四字段齐全。 |

### 本次修正的三处事实错误

初稿有三处口径与实测不符，已在 `append` 前改掉：

| 初稿 | 实测 | 修正后 |
| --- | --- | --- |
| 「W52 实测原文（`data\quark_backup\scheduler.log`）即为该对照：改前 `code=-103`」 | 两个 scheduler.log 全文 `-103` / `未登录` 均 **0 命中**；改前实际是 `解释器不存在`（11-28/11-29）与 `SKIP：夸克 CLI 未找到`（11-30～12-05） | 改前/`-103` 手工对照/改后三段分开写，`-103` 明确指向 W52 报告 §3.4 |
| prov 块「-103 与 code=0 以计划任务 scheduler.log 原文为准」 | 同上 | 改为「`-103` 与 `code=0` 的手工对照以 W52 报告 §3.4 为准，计划任务侧成功回执以 `scheduler.log` 原文为准」 |
| 「必须在 S4U / 计划任务侧做」 | 判定条件是「无 `DSH_*`」，S4U 只是其中一种 | 改为「必须在无 `DSH_*` 的干净环境做：S4U 任务，或清空变量的独立 shell」 |

另外把初稿里「两个日志只有 `解释器不存在` 与 `SKIP：夸克 CLI 未找到`」按日志分开写实：`quark_share_update/scheduler.log` 的文案是 `前置/CLI 失败：夸克 CLI 不存在`，不是 `SKIP：夸克 CLI 未找到`。

---

## 五、最终 `check` 输出

```
[MODIFIED] knowledge/zh/A股量化策略项目集（projects_）/Project_19 可转债双低（loose_call 模拟盘前向）/技术栈.md
[MODIFIED] knowledge/zh/A股量化策略项目集（projects_）/Project_19 可转债双低（loose_call 模拟盘前向）/架构设计.md
[MODIFIED] knowledge/zh/A股量化策略项目集（projects_）/Project_19 可转债双低（loose_call 模拟盘前向）/概述.md
[MODIFIED] knowledge/zh/A股量化策略项目集（projects_）/Project_19 可转债双低（loose_call 模拟盘前向）/特殊配置与命令.md
[MODIFIED] knowledge/zh/A股量化策略项目集（projects_）/Project_19 可转债双低（loose_call 模拟盘前向）/编码规范.md
[MODIFIED] knowledge/zh/QuantLab A股量化策略平台（根仓库）/A股量化策略项目集（projects_）/Project_16 LightGBM 股票大师（特征面板 + 双轨选股 + QMT执行）/特殊配置与命令.md
[MODIFIED] zh/content/术语表.md
[MODIFIED] zh/content/知识库导航.md
[MODIFIED] zh/content/部署与运维/环境搭建与部署配置.md
[DRIFT] 共 9 项差异（modified=9 added=0 deleted=0）
CHECK_RC=1
```

与改前逐条相同，**没有新增 `[MODIFIED]`**。

---

## 六、遗留与风险

1. **新卡 LF-only，与仓库 `core.autocrlf=true` 冲突**。本次 worktree 就是活例子：首次 checkout 时 `.qoder` 下 131 篇被转成 CRLF，`check` 报 131 MODIFIED；用 `robocopy /MIR` 按字节镜像才恢复到 9 项基线。新卡提交后，下一次全新 checkout 会同样被转 CRLF → sha 变 → 变成第 10 个 MODIFIED（与现存 9 个同类，`术语表.md` 就是 CRLF=11/LF=99 的 MIXED 态）。**本次不修**，建议另立任务：要么让 `sha256_file()` 做行尾归一化，要么加 `.gitattributes` 固定 `.qoder/repowiki/**` 为 `-text`。
2. **`知识库导航.md` 未登记新卡**。该文件在 9 个漂移名单里，改它等于顺手修漂移，违反 W57 红线。建议随漂移清理任务一起做。
3. **`lock.json` 的 `drift_forced=true`**。新建卡不在基线里，`append` 必须带 `--allow-drift`，这是预期行为，但会在 lock 里留痕。若将来审计要求 `drift_forced` 全为 false，需要一次 `seal` 重建基线（会把 9 个漂移一并洗掉，须先获批）。
4. **9 个历史漂移仍未处理**，本次一项未动，清单见「一」。
5. **worktree 内 `.qoder` 有 159 个 CRLF 噪声 ` M`**（镜像恢复的副作用）。提交时**显式列路径**，禁止 `git add .qoder`。

---

## 七、红线核对

| 红线 | 状态 |
| --- | --- |
| 不修 9 个历史漂移 | ✅ `check` 前后均 9 项，集合逐条相同 |
| 不动 `run_quark_share_update.ps1` / `run_quark_backup.ps1` | ✅ 主树两个 ` M` 原样保留，本 worktree 未触碰 |
| 不 push、不合 master | ✅ 仅在本地分支提交 |
| 分支 `docs/repowiki-dsh-anchor-20261206` | ✅ |
| 用 `repowiki_provenance.py append` 改卡，不手写 provenance | ✅ `append` rc=0，指纹由工具刷新 |

---

## 八、提交

- 分支：`docs/repowiki-dsh-anchor-20261206`（基于 `f62c33d`）
- 主提交：`2a51df9` `docs(repowiki): 补卡 计划任务环境变量与渠道判定（DSH_HOME 锚点，W57）`（本报告补记单独提交，最终头以 `git log -1` 为准）
- 文件（4 个，+301/−3）：新卡 102 行、`lock.json`（`count` 243→244 + 新卡指纹 + `last_append`）、本报告 190 行、看板 1 行（`T-20261206-006`）。
- 提交后 `check` 仍为 9 项 `[MODIFIED]`（RC=1，`added=0`），`lint --cutoff 2026-11-20 --strict` → `[OK] 244 篇卡片无证据缺口` RC=0。
- 未 push、未合 master；主树 `f62c33d` 上两个 quark `.ps1` 的 ` M` 原样保留。
