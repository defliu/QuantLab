# WorkBuddy 账号池 / 积分池轮换方案调研

> 调研日期：2026-10-27　环境：Windows，WorkBuddy **国内版**（`C:\Users\Administrator\.workbuddy`，trusted origins = `www.workbuddy.cn` / `copilot.tencent.com` / `wb.tencentbuddy.com`）
> 方法：GitHub REST API 实拉（仓库元数据 + release 产物清单 + README 原文）+ 全网检索。**本文未安装运行任何第三方工具**，功能描述来自各仓库 README 自述，落地前需按 §七 实测。

---

## 一、结论速览

「账号池 + 轮换积分池」在 WorkBuddy 生态里已经是成熟品类，共四类方案，**按侵入性和风险从低到高排**：

| 路线 | 代表项目 | 一句话 | 适合谁 |
|---|---|---|---|
| **A 官方免费底盘**（不算方案，但必须先算） | — | 每月 500 + 每日活跃 100 + 连签 1000 + 教育版 2000 + 限免模型 | 所有人在动手前先吃满 |
| **B 桌面切号器**（改登录态，不碰协议） | `changexbc/workbuddy-switch`、`babygoton/WorkDaddy` | 多账号一键切、积分到期监控、会话跨号迁移 | **本机这类「agent 跑在 WorkBuddy 客户端里」的场景** |
| **C 账号池 → OpenAI 兼容网关**（真轮换引擎） | `linguo2625469/workbuddy2api-panel`、`ardeyouxipianyi/workbuddy2api-hub`、`ithtelab/workbuddy-manager` | 池化选号 + 熔断冷却 + 会话粘性 + 定时签到保活，对外一个 base_url | 要把额度喂给 Claude Code / Codex / 本地脚本 / 任意 SDK |
| **D 单点自动化**（只解决「进账」） | `88lin/workbuddy-auto-signin`、`dingminhua/dsh-connect-workbuddy` | 自动签到领积分 / DSH 插件里的账号池自动换号 | 只想零 Token 静默攒积分，或已在用 DeepSeek Harness |

**推荐组合（针对 QuantLab 本机）**：**A 吃满 + B 作主力**，C 只在「确实要把 WorkBuddy 额度接到外部工具」时上。理由：本机的 39 个 `Quant*` 计划任务里，**核心业务动作（换仓 / 对账 / 刷新 / 候选生成）全部下沉为纯 Python 脚本，agent 只做调用+核对+报告**（AGENTS.md「定时任务模型降级条款」）——积分见底只影响报告层，不影响交易动作。为这个损失去养一套网关+一堆小号，性价比不成立，而且引入协议对抗风险。真正需要池化的是「外部 harness 复用 WorkBuddy 额度」那类需求。

---

## 二、先算账：官方免费积分底盘（2026-10 现状）

池化前先确认单号能拿多少，避免为「本来就能免费拿到的额度」去冒险。

| 渠道 | 额度 | 规则要点 |
|---|---|---|
| 月度基础积分 | **500/月**（国内免费版） | 每月 1 日自动到账，**不累积，月底清零**；国际版仅 100/月 |
| 每日签到（Buddy 加油站） | 100/天，连签满 7 天额外 **1000** | ⚠️ **手动打卡入口已于 10 月下旬下线**，改为「**有效活跃自动发放**」：必须在**客户端**发起一次真实对话/任务，网页端浏览不算 |
| 官方补偿 | 额外 500（10 月一次性） | 10-16 公告，需 10-22 24:00 前在「用量管理」手动领取 |
| 教育公益版 | **2000/月**，连续 12 个月 | 教师身份审核（微信公众号「腾讯SSV」/WorkBuddy 教育公益入口），客户端 ≥5.8；积分与个人版独立；2026 年 10–12 月试点期全模型可用，之后拆成 Hy4 1600 / 其他 400，Hy3 不限量 |
| 邀请好友 | 50/新用户 | 需新用户 + 电脑客户端完成一次对话，积分 6 个月有效；活动截止 10-31 23:59 |
| 成长计划任务 | 多档，奖励可观 | 网页个人中心「成长计划」，任务简单 |
| 限免模型 | Hy3 限免；Hy4 preview 夜间 23:00–次日 8:00 限免 | **均延期至 10-31**（本档写成时仅剩 4 天）；注意 Hy4 无多模态，跑图/视频会自动切多模态模型并**正常扣积分** |
| 自定义模型 | 不扣 WorkBuddy 积分 | 积分紧张时填自己的 MiniMax/GLM/Kimi API Key 走自定义模型 |

单号理论月上限 ≈ 500（基础）+ 3000（活跃/签到）+ 1000（连签周奖）+ 教育版 2000 = **5000–6500 分/月**；再乘以账号数才是池化收益。**先看教育版/夜间档/自定义模型这条零风险路径能不能覆盖需求。**

---

## 三、方案地图（硬指标实拉）

星数 / 许可证 / 语言 / 最近发版 / Windows 产物均来自 GitHub API 于 2026-10-27 的实时返回。

### C 类：账号池 → OpenAI 兼容网关（轮换引擎最完整）

| 仓库 | ★ | 许可 | 语言 | 最新 release | Windows 产物 | 定位 |
|---|---|---|---|---|---|---|
| [linguo2625469/workbuddy2api-panel](https://github.com/linguo2625469/workbuddy2api-panel) | **4564** | MIT | Go | v1.13.0（10-08） | ✅ `wb2api-panel-v1.13.0-windows-amd64.zip` + **GHCR 镜像** + Docker Compose | 池化调度最完整，Web 面板，**本机可直接跑单文件 exe** |
| [ardeyouxipianyi/workbuddy2api-hub](https://github.com/ardeyouxipianyi/workbuddy2api-hub) | **3073** | MIT | Python | v1.8.0（10-24） | ❌ 无 release 产物（走源码 / intl 分支） | **国内版+国际版双栈**，反代网关，支持 Codex/Claude Code/DSH |
| [ithtelab/workbuddy-manager](https://github.com/ithtelab/workbuddy-manager) | 1953 | NOASSERTION | Python | v2.11.1（10-27） | ✅ `WorkBuddyManagerSetup.exe` + sha256 | workbuddy2api 的**管理控制台**（扫码纳管/分组/密钥分发/IP 白名单/用量） |
| [aimod-cc/Agent2API](https://github.com/aimod-cc/Agent2API) | 1495 | NOASSERTION | Rust | 10-26 | 见 release | 十余家客户端登录态统一网关（WorkBuddy / Trae / Qoder / CatPaw / Cline…） |
| [yetone/magpie](https://github.com/yetone/magpie) | **23321** | MIT | Go | v0.1.1734（10-27） | ✅ `magpie-cli-windows-amd64.exe`（GUI 主要 darwin 包） | 通用本地网关 + 多账号故障转移（媒体报道覆盖 WorkBuddy，README 中文关键词未直接命中，**待核**） |

**关键事实：上游 `Sliverkiss/workbuddy2api` 已删除、停止公开维护**（GitHub API 返回 404；panel README 原话「上游仓库已删除、停止公开维护——我们无法断定具体原因」）。这条是整个 C 类路线最重要的风险信号：**协议对抗在被收紧**。

### B 类：桌面切号器（不碰协议，只换登录态）

| 仓库 | ★ | 许可 | 语言 | 最新 release | Windows 产物 | 亮点 |
|---|---|---|---|---|---|---|
| [babygoton/WorkDaddy](https://github.com/babygoton/WorkDaddy) | 2328 | NOASSERTION | JS | 1.2.18（10-24） | ✅ 4 个 exe（含 `WorkDaddy-Setup` / `CodeDaddy-Setup`） | 多账号独立备份、点切即用、**跨账号会话迁移**、免打扰长任务、异常中断自动续接 |
| [changexbc/workbuddy-switch](https://github.com/changexbc/workbuddy-switch) | 1562 | MIT | Rust(Tauri) | v0.1.62（10-12） | ✅ `workbuddy-switch-windows-x86_64-setup.exe`（带 `.sig` 签名校验） | 覆盖 WorkBuddy 桌面 / CodeBuddy IDE / CodeBuddy CLI / VS Code 插件 / JetBrains 插件五端；积分到期监控 + 临期高亮 + 紧迫度排序；会话复制与跨号关联同步；Agent 状态悬浮窗；npm/webui 版 |

⚠️ **切号器最容易被误解的一点（README 支持矩阵原文）**：**「自动轮换」只作用于 CodeBuddy CLI**（后台把积分最紧迫的账号设为 CLI 后续启动账号，检测到 CLI 会话在跑就跳过）；**WorkBuddy 桌面端和 CodeBuddy IDE 只有「一键切换」，没有自动轮换**。所以「桌面 agent 跑到一半积分见底自动换号」这个期望，B 类工具**默认做不到**——那是 C 类网关的能力。另注：CodeBuddy CLI 切换会先杀掉正在运行的 CLI，当前会话中断且不会自动重开。

### D 类：单点自动化

| 仓库 | ★ | 许可 | 语言 | 说明 |
|---|---|---|---|---|
| [88lin/workbuddy-auto-signin](https://github.com/88lin/workbuddy-auto-signin) | 1675 | MIT | Python | 自动领 WorkBuddy / **Qoder CN** 每日签到与成长中心全部奖励（旅行礼物、派 Buddy、开盲盒、领任务、连登兑换、断登补签），零依赖、零 Token，AI 一句话配好 Windows/macOS 定时任务。release assets=0（源码分发） |
| [dingminhua/dsh-connect-workbuddy](https://github.com/dingminhua/dsh-connect-workbuddy) | 693 | MIT | TS | DSH（DeepSeek Harness）bundle 插件：本机登录态接入 + **账号池自动换号** + 逐模型积分倍率 + 只读积分概览 + 国内/国际双区独立池 |
| Cockpit Tools | — | 闭源桌面 App | — | B 站多篇演示（账号视览/浏览器或 Token 添加/一键签到/应用多开/任务空间跨号同步）。**GitHub 与许可证未核实**，谨慎对待 |

---

## 四、轮换/池化的技术要点（可移植的判据）

这部分是从 README 抠出来的**真实调度规则**，无论选哪个工具、甚至自建，都该照这套判据设计。

**1）选号键（workbuddy2api-panel）**：快过期积分加权 + 成本分层 + 加权随机选号，Top-5 候选 + 防惊群。即**优先烧「最快到期的积分」**（因为月度/赠送积分会清零），其次按成本分层，最后加权随机避免全部请求压到同一个号。

**2）熔断与冷却分级（同一项目）**：

- `429` → 软冷却 600s 起指数退避，封顶 `soft_rate_max`
- `404` → 固定 60s 短冷却
- `402`（余额类）→ **硬冷却至次日 04:00**（对齐上游积分/日包重置时刻）
- 连续失败 → 熔断；**在途租约 + 并发上限**防单号被压垮

**3）出池 / 回池规则（dsh-connect-workbuddy 写得最清楚）**：探测结果「可用」才可入选；**被限流 → 出池，按上游给出的重置时间自动回池，上游没给就按 30 分钟兜底（不编造倒计时）**；**积分耗尽 → 出池，按月周期包刷新时间回池**；连不上上游/失败 → 出池 30 分钟后回池（这类往往是一次网络抖动，不是账号问题）。

**4）排队 ≠ 换号**：上游用 `6020`（等待）/ `6021`（队列满）/ `6022`（已达上限）三个业务码表达排队，**撞队时不换账号**——队伍跟的是模型与平台级位次，换个号拿到的还是同一个位次。这条能省掉大量无效换号抖动。

**5）会话粘性**：同一 `conversation_id` 尽量绑定同一账号，TTL 滚动续期，失败自动解绑，可镜像 Redis 防重启丢粘性。没有这条，多轮上下文会跳号导致记忆断裂。

**6）保留积分阈值（workbuddy2api-hub）**：账号余额低于设定值就**不再接单**，避免余额被用到彻底耗尽后触发上游的提醒短信（也避免下一个请求直接 402 硬冷却）。

**7）设备指纹与账号防关联（workbuddy2api-hub）**：以**账号 UID + 固定业务盐值单向哈希**派生机器码与会话标识 → 同一账号每次出站来自同一台「虚拟设备」（不随机漂移），不同账号彼此独立（**阻断跨账号关联风控**）。反过来看：这正是平台识别「一机多号」的对抗面，也是批量小号真正的风险来源。

**8）凭证形态**：网关的 `auths/` 目录存的是**明文 accessToken / refreshToken**。任何「收费版/卡密版/公益中转版」都等于把账号交给陌生人——panel 作者已就此明确警告。

**9）状态持久化**：池状态本地原子落盘 + 可选 Upstash Redis 异步镜像，重启择新恢复（否则重启后熔断水位全丢，会对着已知冷却的号反复撞）。

**10）进账侧自动化排程（成熟项目的四件套，各自独立开关）**：签到 09:00 & 21:00（末尾挂**连登管家**：档位解锁当天自动兑换、有抽奖次数自动抽完）+ 活跃上报 10:00（点亮连登/streak 自检）+ 猫猫旅行 09:00/21:00 独立排程 + token 保活 22:00；hub 另加 01:00 夜猫子任务、国际版每日活跃打卡（真跑完网页会话，领 Bonus Pack 30/50）。

---

## 五、风险与合规边界（务必先读）

**作者们的一致声明**（不是我的猜测，是各仓库 README 原文）：

- workbuddy2api-panel：**仅限自用账号**，「不支持也是禁止批量小号分发额度的二次打包或收费售卖」；「**批量注册与转售接口配额违反目标平台服务条款**」；作者保留随时停维/删库的权利；「上游的今天可能就是本项目的明天」。
- workbuddy2api-hub：「仅用于协议学习、研究与个人自用。请优先使用官方客户端，**不要使用主账号**，不要共享账号，也不要用于商业转售」；使用非官方客户端造成的风控/限流/封禁由使用者自行承担。
- workbuddy-manager：「只用于管理**本人及亲属自愿授权**的账号；禁止批量注册、账号交易、代注册、接码、盗号、绕过平台风控，以及任何商业转售或盈利性用途」。
- dsh-connect-workbuddy：「**WorkBuddy 已开始限制非官方客户端请求**，本项目不保证相关接口长期可用」。
- 媒体/社区口径：批量注册亲朋好友手机号轮流领新手积分属高风险行为；安全边界是「本人及家人自愿、一机一号、不同网络环境、人工操作、不高频切换登录、少量账号轮换」。

**归纳成三条硬风险**：

1. **协议随时收紧**：上游删库 + 官方限制非官方客户端 + 手动签到入口下线（改为「真实活跃才发」，本身就是冲着脚本打卡和批量小号来的）→ 网关路线有**整体失效**的可能，不能作为长期依赖。
2. **关联风控**：一机多号、同 IP 高频切换是主要暴露面。多号务必分 IP/分设备，且**不要用主账号池化**。
3. **凭证外泄**：明文 token 落盘 + 来路不明的「加强版/安装包」= 账号被接管。只用官方 GitHub Releases，校验 `.sig` / sha256，管理面**只绑 127.0.0.1**（公网暴露务必反代 + 访问控制，且别用 `?pwd=` 进面板）。

---

## 六、针对本机的落地建议

**分层，先零风险再上工具：**

1. **L0 免费底盘吃满（今天就做，零风险）**：客户端 ≥5.8；确认每月 1 日 500 到账；每日至少发起一次真实任务点亮「活跃奖励」（本机的 `Quant*` 计划任务本身天天在跑，顺带满足）；有教师身份走**教育公益版 2000/月**（收益最大、完全合规）；10-31 前把 **Hy3 限免 / Hy4 夜间限免**用完（夜间 23:00–8:00 跑批正好契合本项目的夜间任务，如 20:05 候选、盘后复盘之后的批次）；重活优先用免费/低倍率模型；积分紧张时填自定义模型 API Key（不扣 WorkBuddy 积分）。
2. **L1 少量本人账号 + 切号器（风险最低的真实池化）**：`workbuddy-switch`（MIT、签名校验、覆盖五端、积分到期紧迫度排序）或 `WorkDaddy`（会话跨号迁移更强）。注意其「自动轮换」只覆盖 CodeBuddy CLI，桌面端仍是点切。配合 `88lin/workbuddy-auto-signin` 做进账自动化。**纪律**：只用本人/家人自愿号，一机一号分 IP，不做批量小号、不高频切换、不动主账号。
3. **L2 网关池化（只在「外部工具要复用 WorkBuddy 额度」时才上）**：`workbuddy2api-panel` 的 `windows-amd64` 单文件 exe 可直接本机跑（`.\wb2api.exe -config config.json` → 面板 `http://127.0.0.1:7863/panel/` → 面板内 OAuth 添加账号、热加载免重启），协议面同时给 OpenAI / Responses / Anthropic 兼容形态。**当作一次性资产、不承诺长期可用**，并预设失效预案（回落官方客户端 / 自建 API Key 模型）。
4. **和现有调度体系的接口**：若接 L2，`run_scheduled.ps1` 与 agent 类任务的 message 里「模型降级条款」应加一条「网关无可用账号（`/healthz` 返回 503 / 全部出池）→ 直接走纯脚本兜底并推 `push_alert_card.py` 人工核对卡」，保证额度见底不阻塞交易类动作。**红线**：`auths/`、`config.json`（含 api_key）、任何凭证文件必须进 `.gitignore`，禁止入仓（对齐既有 T-20261027-006「含明文 key 的说明书入 gitignore」）。

---

## 七、未验证 / 遗留

- **未实机安装运行任何工具**，功能全部来自 README 自述 + 元数据实拉；C/D 类是否兼容当前 WorkBuddy 客户端版本、接口是否已被收紧，需实测。
- `Magpie`（★23321）对 WorkBuddy 的支持来自媒体报道（已登录账号绑定、同步接入 20 个模型、多账号故障转移），README 未直接命中，**待核**。
- `Cockpit Tools` 闭源，仓库与许可未核实；B 站流传的若干「安装包」通过网盘分发，**不要装**。
- 「手动签到下线 → 活跃奖励」这一变更发生在 10-22 前后，各自动化项目的签到接口是否仍有效（返回 `code 0` vs `10001` vs 拒绝）需以实测为准；企业版/教育版席位在上游侧对个人权益**写**接口一律拒绝（实测 `10001`），池化时这类号不应纳入签到排程。
- `workbuddy2api-hub` 无 Windows release，需 Python 源码运行，且**国内/国际账号暂未实现混合轮询**（两区独立出口，请求只走所选网关）。

---

## 八、参考来源

- GitHub（元数据 / README / releases，2026-10-27 实拉）：[workbuddy2api-panel](https://github.com/linguo2625469/workbuddy2api-panel)、[workbuddy2api-hub](https://github.com/ardeyouxipianyi/workbuddy2api-hub)、[workbuddy-manager](https://github.com/ithtelab/workbuddy-manager)、[workbuddy-switch](https://github.com/changexbc/workbuddy-switch)、[WorkDaddy](https://github.com/babygoton/WorkDaddy)、[Agent2API](https://github.com/aimod-cc/Agent2API)、[magpie](https://github.com/yetone/magpie)、[dsh-connect-workbuddy](https://github.com/dingminhua/dsh-connect-workbuddy)、[workbuddy-auto-signin](https://github.com/88lin/workbuddy-auto-signin)、[codebuddy topic](https://www.github.com/topics/codebuddy)
- 官方积分规则与福利：[21 款国产 AI Agent 横评（头条）](https://m.toutiao.com/article/7699395044729504294/)、[积分签到风向变了（UC）](https://mparticle.uc.cn/article.html?uc_param_str=frdnsnpfvecpntnwprdssskt#!wm_aid=3520c9d5e0fc41f7aa8c132e8825f78d!!wm_id=e5715c2d54da48f8b2c44834e298114f)、[3 分钟实现 WorkBuddy 积分自由（网易）](https://www.163.com/dy/article/L9OAOQD2055616YL.html)、[每月免费送 2000 积分教育公益版（知乎）](https://zhuanlan.zhihu.com/p/2095541921418572103)、[官方补偿 500 积分（微博）](https://m.weibo.cn/detail/5354627625126452)、[Hy3/Hy4 限免延期至 10-31](https://aihot.virxact.com/items/gtj4ixomlj3lveewtuks0q9vq)、[免费获取积分全攻略（掘金）](https://www.juejin.cn/post/7688603830763323407)、[WorkBuddy 与 CodeBuddy 免费模型与多账号风险边界（51CTO）](https://blog.51cto.com/u_13544/14970518)
- 工具解读：[workbuddy2api 多账号池自动轮换（jamecling）](https://www.jamecling.com/archives/8065)、[WorkBuddy 本地 API 桥 + dsh 插件（CSDN）](https://blog.csdn.net/2503_93201200/article/details/168561744)、[Magpie 统一网关（人人都是产品经理）](https://www.woshipm.com/ai/6481649.html)、[开源 WorkBuddy-Switch 多账号一键切换（B 站）](https://www.bilibili.com/video/BV1Sma665Etw)、[Cockpit Tools 多账号管理（B 站）](https://www.bilibili.com/video/BV1TWe463E4S)、[多账号管理器与一键签到（B 站）](https://www.bilibili.com/video/BV1vee86cEHH)
