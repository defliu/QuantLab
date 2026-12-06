# engram 记忆写入规范

> 定位：engram（MCP 工具，项目作用域 `quantlab`，DB `~/.engram/engram.db`）的落库标题与检索口径，以及 2026-12-06 的本机复验记录。
> 任务：T-20261206-010（W62 / W65）。
> 关联：`docs/rules/项目治理与知识库.md`（分支 `docs/governance-20261206`）、W56 报告 `docs/reports/知识体系治理_规则硬化_20261206.md`。
> 边界：本文只写可执行口径，不新造封装工具。

### 一、落库：标题必须是「英文 ASCII 锚点 + 中文正文」

engram 底层是 SQLite FTS5，标题与正文一起进索引。标题里没有 ASCII 锚点，后续按英文词检索就召回不到。

- **标题**：至少一个 ASCII 英文词做锚点，可接英文短语与中文说明，例如 `Quark 50MB download limit — code 23018 只作用于 download`、`V13 ghost position fix ledger intersect counter`。
- **正文**：固定四段 `What / Why / Where / Learned`。`Where` 写文件:行号或路径，多条用分号隔开；`Learned` 写坑、边界与口径，没有可省略。
- **反例（禁止）**：`夸克下载上限排查记录`——纯中文标题无锚点，条目等于没存；标题堆英文但正文全空同样不合格。

### 二、检索：用单个英文锚点词，不要用多词长串

查询词按 AND 匹配，长串里只要一个 token 不命中就整条 0 结果。2026-12-06 本机 `engram.exe search <q> --project quantlab` 实测：

| 查询 | 结果 |
|---|---|
| `Quark` | 2 条 |
| `ghost` | 1 条 |
| `夸克` | 1 条 |
| `Quark 50MB download limit` | 0 条 |
| `夸克 下载` | 0 条 |

结论：检索时逐个单词试，中英皆可、英文更稳；不要拼「Quark 50MB download limit」这类长句。命中后要看全文用 `mem_get_observation(id)`，`mem_search` 只回 preview。

### 三、订正：旧口径「纯中文查询必然 miss」不成立

- 旧说法写在 `docs/rules/项目治理与知识库.md`（master 版）「中文检索硬约束」条与 `项目管理/控制台看板与研究流程.md` §六，均表述为「纯中文查询必然 miss」。`术语表.md` 只定义「跨会话记忆 MCP 工具」，未写检索口径，不在此列。
- 2026-12-06 实测证伪：`mem_search("夸克")` 命中 1 条（#86，标题是英文 `Quark backup schedule…`，正文含中文）。所以「中文词一定 0 命中」是错的。
- 真正 0 命中是**多词长串**：`夸克 下载`、`夸克 quark 下载 50MB 上限`、`Quark 50MB download limit` 全 0。
- 两条规则不冲突，也不互相替代：**落库标题必须含 ASCII 锚点**（决定未来能不能召回），**检索用单个词**（决定这次能不能命中）。两侧都做到才闭环。

### 四、存储与边界

- **必须经 MCP 工具落库**：MCP 进程带 `--project` 覆盖，条目正确绑定 `quantlab`。CLI 裸 `engram save` 不绑定项目，会落到 `project=""`，`quantlab` 作用域检索不到。
- **没有封装脚本**：全仓扫描 `mem_save(` / `engram save` 只命中文档，无可执行 wrapper。因此纯中文标题无法在写入前自动拦截，靠人工遵守本节模板。
- **旧卡未改**：`控制台看板与研究流程.md` §六（`docs/rules/项目治理与知识库.md` master 版同）仍写旧口径，本文只点名不改，避免与其他分支冲突；下次改这些卡时按本节订正。

<!-- prov
口径: 检索命中条数（整数计数），非收益口径数字
来源: W56 报告 `docs/reports/知识体系治理_规则硬化_20261206.md`（`docs/governance-20261206` @ `812ce49`）；2026-12-06 本机 `C:\Users\Administrator\bin\engram.exe`（v1.20.0）复验
复算: `engram search Quark --project quantlab` → Found 2；`ghost` → 1；`夸克` → 1；`Quark 50MB download limit` → No memories found；`夸克 下载` → No memories found
校验: VERIFIED
-->
