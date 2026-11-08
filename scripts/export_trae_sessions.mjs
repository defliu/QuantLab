/**
 * 导出 TRAE 端会话明文资产。
 *
 * 数据来源（TRAE 客户端本地明文层）：
 *   - ~/.trae-cn/memory/projects/<project>/<date>/session_memory_*.jsonl
 *   - ~/.trae-cn/memory/projects/<project>/<date>/topics.md
 *
 * 输出：
 *   memory/trae/README.md
 *   memory/trae/index.md
 *   memory/trae/sessions.jsonl
 *   memory/trae/messages.jsonl
 *   memory/trae/orphan_topics.md（无标头的主题摘要段落）
 *   memory/trae/projects/<项目>.md
 *
 * 用法：node scripts/export_trae_sessions.mjs
 */

import fs from 'node:fs';
import path from 'node:path';

const SRC_ROOT = 'C:/Users/Administrator/.trae-cn/memory/projects';
const OUT_ROOT = 'D:/QuantLab/memory/trae';

const PROJECT_NAMES = {
  '-d-QuantLab--p2-b59cbab82494e9b4c396': 'QuantLab',
  '-d-Traework--p2-f5895929d31323875274': 'Traework',
  '-d-Workspace--p2-4cf58ba2a9f2cf0ebd6c': 'Workspace',
};

function projectName(key) {
  if (PROJECT_NAMES[key]) return PROJECT_NAMES[key];
  return key.replace(/^-/, '').replace(/--p2-.*$/, '').replace(/-/g, '/');
}

function listDirs(dir) {
  if (!fs.existsSync(dir)) return [];
  return fs.readdirSync(dir).filter((n) => fs.statSync(path.join(dir, n)).isDirectory());
}

function readJsonl(file) {
  const out = [];
  const text = fs.readFileSync(file, 'utf8');
  for (const line of text.split(/\r?\n/)) {
    const t = line.trim();
    if (!t) continue;
    try {
      out.push(JSON.parse(t));
    } catch {
      // 忽略损坏行，由调用方统计
      out.push(null);
    }
  }
  return out;
}

const sessions = new Map(); // `${projectKey}|${sessionId}` -> session
const messages = [];
const orphanTopics = [];
let badLines = 0;
let duplicateMessages = 0;
const seenMessageIds = new Set();

for (const projectKey of listDirs(SRC_ROOT)) {
  const projectDir = path.join(SRC_ROOT, projectKey);
  const project = projectName(projectKey);
  for (const dateDir of listDirs(projectDir)) {
    const dir = path.join(projectDir, dateDir);
    for (const name of fs.readdirSync(dir)) {
      if (!name.startsWith('session_memory_') || !name.endsWith('.jsonl')) continue;
      const sessionId = name.slice('session_memory_'.length, -'.jsonl'.length);
      const key = `${projectKey}|${sessionId}`;
      if (!sessions.has(key)) {
        sessions.set(key, {
          session_id: sessionId,
          project,
          project_key: projectKey,
          date_dirs: new Set(),
          messages: [],
          topics: [],
        });
      }
      const session = sessions.get(key);
      session.date_dirs.add(dateDir);

      for (const rec of readJsonl(path.join(dir, name))) {
        if (!rec) {
          badLines += 1;
          continue;
        }
        const msgKey = `${key}|${rec.message_id}`;
        if (seenMessageIds.has(msgKey)) {
          duplicateMessages += 1;
          continue;
        }
        seenMessageIds.add(msgKey);
        const msg = {
          session_id: sessionId,
          project,
          date_dir: dateDir,
          message_id: rec.message_id ?? null,
          time: rec.message_summary_time ?? null,
          intent: rec.intent ?? '',
          actions: Array.isArray(rec.actions) ? rec.actions : [],
          outcome: rec.outcome ?? '',
          learned: Array.isArray(rec.learned) ? rec.learned : [],
          meta: rec.compact_summary_meta ?? null,
        };
        session.messages.push(msg);
        messages.push(msg);
      }
    }

    const topicsFile = path.join(dir, 'topics.md');
    if (fs.existsSync(topicsFile)) {
      const lines = fs.readFileSync(topicsFile, 'utf8').split(/\r?\n/);
      let current = null;
      let afterSeparator = false;
      for (const line of lines) {
        const text = line.trim();
        if (!text) continue;
        if (text === '---') {
          current = null;
          afterSeparator = true;
          continue;
        }
        const m = text.match(/^\[session_id:\s*([^|\]]+?)\s*\|\s*topic_summary_time:\s*([^\]]+)\](.*)$/);
        if (m) {
          const key = `${projectKey}|${m[1]}`;
          if (!sessions.has(key)) {
            sessions.set(key, {
              session_id: m[1],
              project,
              project_key: projectKey,
              date_dirs: new Set(),
              messages: [],
              topics: [],
            });
          }
          current = { time: m[2], summary: m[3].trim() };
          sessions.get(key).topics.push(current);
          afterSeparator = false;
          continue;
        }
        if (current && !afterSeparator) {
          current.summary = `${current.summary} ${text}`.trim();
        } else {
          orphanTopics.push({ project, date_dir: dateDir, file: topicsFile.replace(/\\/g, '/'), text });
        }
      }
    }
  }
}

const allSessions = [...sessions.values()].map((s) => {
  s.messages.sort((a, b) => String(a.time).localeCompare(String(b.time)));
  s.topics.sort((a, b) => String(a.time).localeCompare(String(b.time)));
  const times = [...s.messages.map((m) => m.time), ...s.topics.map((t) => t.time)].filter(Boolean).sort();
  return {
    session_id: s.session_id,
    project: s.project,
    project_key: s.project_key,
    start_time: times[0] ?? null,
    end_time: times[times.length - 1] ?? null,
    date_dirs: [...s.date_dirs].sort(),
    message_count: s.messages.length,
    topic_count: s.topics.length,
    intents: s.messages.map((m) => m.intent).filter(Boolean),
    actions: s.messages.flatMap((m) => m.actions),
    outcomes: s.messages.map((m) => m.outcome).filter(Boolean),
    learned: s.messages.flatMap((m) => m.learned),
    topics: s.topics,
    messages: s.messages,
  };
});

allSessions.sort((a, b) => String(a.start_time).localeCompare(String(b.start_time)));

const projectOrder = ['QuantLab', 'Traework', 'Workspace'];
const projects = [...new Set(allSessions.map((s) => s.project))].sort(
  (a, b) => (projectOrder.indexOf(a) + 1 || 99) - (projectOrder.indexOf(b) + 1 || 99) || a.localeCompare(b),
);

function mdEscape(text) {
  return String(text ?? '').replace(/\|/g, '\\|');
}

function short(text, n = 80) {
  const t = String(text ?? '').replace(/\s+/g, ' ').trim();
  return t.length > n ? `${t.slice(0, n)}…` : t;
}

function localNow() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function renderSession(s) {
  const lines = [];
  const startTime = s.start_time ?? '时间未知';
  lines.push(`<a id="s-${s.session_id}"></a>`);
  lines.push(`### ${startTime} · \`${s.session_id}\``);
  lines.push('');
  if (s.topics.length) {
    lines.push('**主题摘要**');
    lines.push('');
    for (const t of s.topics) lines.push(`- ${t.time}｜${t.summary}`);
    lines.push('');
  }
  for (const m of s.messages) {
    lines.push(`**摘要 ${m.time ?? ''}**`);
    lines.push('');
    lines.push(`- 意图：${m.intent}`);
    if (m.actions.length) {
      lines.push('- 动作：');
      for (const a of m.actions) lines.push(`  - ${a}`);
    }
    lines.push(`- 结果：${m.outcome}`);
    if (m.learned.length) {
      lines.push('- 经验：');
      for (const l of m.learned) lines.push(`  - ${l}`);
    }
    lines.push('');
  }
  return lines.join('\n');
}

fs.mkdirSync(path.join(OUT_ROOT, 'projects'), { recursive: true });

// sessions.jsonl
fs.writeFileSync(
  path.join(OUT_ROOT, 'sessions.jsonl'),
  allSessions.map((s) => JSON.stringify(s)).join('\n') + '\n',
  'utf8',
);

// messages.jsonl
fs.writeFileSync(
  path.join(OUT_ROOT, 'messages.jsonl'),
  messages
    .slice()
    .sort((a, b) => String(a.time).localeCompare(String(b.time)))
    .map((m) => JSON.stringify(m))
    .join('\n') + '\n',
  'utf8',
);

// 按项目输出 Markdown 纪要
for (const project of projects) {
  const list = allSessions.filter((s) => s.project === project);
  const times = list.flatMap((s) => [s.start_time, s.end_time]).filter(Boolean).sort();
  const md = [];
  md.push(`# TRAE 会话纪要 · ${project}`);
  md.push('');
  md.push(`> 会话 ${list.length} 个｜摘要 ${list.reduce((n, s) => n + s.message_count, 0)} 条｜主题 ${list.reduce((n, s) => n + s.topic_count, 0)} 条｜时段 ${times[0] ?? '-'} ~ ${times[times.length - 1] ?? '-'}`);
  md.push('');
  const byDate = new Map();
  for (const s of list) {
    const d = (s.start_time ?? '未知').slice(0, 10);
    if (!byDate.has(d)) byDate.set(d, []);
    byDate.get(d).push(s);
  }
  for (const date of [...byDate.keys()].sort()) {
    md.push(`## ${date}`);
    md.push('');
    for (const s of byDate.get(date)) {
      md.push(renderSession(s));
      md.push('---');
      md.push('');
    }
  }
  fs.writeFileSync(path.join(OUT_ROOT, 'projects', `${project}.md`), md.join('\n'), 'utf8');
}

// index.md
const index = [];
index.push('# TRAE 会话资产索引');
index.push('');
index.push(`> 生成时间：${localNow()}`);
index.push(`> 会话 ${allSessions.length} 个｜摘要 ${messages.length} 条｜主题 ${allSessions.reduce((n, s) => n + s.topic_count, 0)} 条`);
index.push('');
index.push('## 按项目');
index.push('');
index.push('| 项目 | 会话数 | 摘要条数 | 主题条数 | 时间范围 | 纪要 |');
index.push('| --- | ---: | ---: | ---: | --- | --- |');
for (const project of projects) {
  const list = allSessions.filter((s) => s.project === project);
  const times = list.flatMap((s) => [s.start_time, s.end_time]).filter(Boolean).sort();
  index.push(
    `| ${project} | ${list.length} | ${list.reduce((n, s) => n + s.message_count, 0)} | ${list.reduce((n, s) => n + s.topic_count, 0)} | ${times[0] ?? '-'} ~ ${times[times.length - 1] ?? '-'} | [${project}.md](projects/${project}.md) |`,
  );
}
index.push('');
index.push('## 全部会话（按起始时间倒序）');
index.push('');
index.push('| 起始时间 | 项目 | 会话 | 摘要 | 主题 | 首条意图 |');
index.push('| --- | --- | --- | ---: | ---: | --- |');
for (const s of [...allSessions].sort((a, b) => String(b.start_time).localeCompare(String(a.start_time)))) {
  index.push(
    `| ${s.start_time ?? '-'} | ${s.project} | [${s.session_id}](projects/${s.project}.md#s-${s.session_id}) | ${s.message_count} | ${s.topic_count} | ${mdEscape(short(s.intents[0]))} |`,
  );
}
index.push('');
fs.writeFileSync(path.join(OUT_ROOT, 'index.md'), index.join('\n'), 'utf8');

// orphan_topics.md（topics.md 中缺少 session 标头的段落，保留原始出处）
if (orphanTopics.length) {
  const orphan = ['# 无标头主题摘要', '', '以下段落来自 TRAE 的 `topics.md`，但缺少 `[session_id: ...]` 标头，无法归属到具体会话，按原文保留。', ''];
  for (const o of orphanTopics) {
    orphan.push(`## ${o.project} · ${o.date_dir}`);
    orphan.push('');
    orphan.push(`> 来源：\`${o.file}\``);
    orphan.push('');
    orphan.push(o.text);
    orphan.push('');
  }
  fs.writeFileSync(path.join(OUT_ROOT, 'orphan_topics.md'), orphan.join('\n'), 'utf8');
}

// README.md
const readme = `# TRAE 会话资产

从 TRAE 客户端本地明文层整理出的会话知识资产，供人工检索与后续 AI 会话直接引用。

## 数据边界

| 层 | 位置 | 是否可导出 |
| --- | --- | --- |
| 完整对话正文 | \`%APPDATA%\\Trae CN\\ModularData\\ai-agent\\database.db\`（约 1.2 GB） | 否，文件已加密，非标准 SQLite |
| 会话摘要 | \`~/.trae-cn/memory/projects/<project>/<date>/session_memory_*.jsonl\` | 是（本资产主体） |
| 主题摘要 | \`~/.trae-cn/memory/projects/<project>/<date>/topics.md\` | 是 |
| 会话工作目录 | \`~/.trae-cn/work/<session_id>/\` | 目录 ID 与摘要会话 ID 不同源（少量同名目录均为空），未纳入本资产 |

完整对话可在 TRAE 界面用单个会话的 “Export Chat” 手动导出，但无法在命令行批量完成。

## 文件清单

| 文件 | 说明 |
| --- | --- |
| \`index.md\` | 总索引：按项目统计 + 全部会话表（含跳转链接） |
| \`projects/<项目>.md\` | 人读纪要：按日期排列，含主题、意图、动作、结果、经验 |
| \`sessions.jsonl\` | 每会话一条聚合记录（含全部摘要消息） |
| \`messages.jsonl\` | 每条摘要消息一条扁平记录，便于筛选/统计 |
| \`orphan_topics.md\` | 缺少会话标头的主题摘要段落（如有） |

## 字段说明（sessions.jsonl）

| 字段 | 说明 |
| --- | --- |
| \`session_id\` | TRAE 会话 ID |
| \`project\` / \`project_key\` | 项目名 / 原始目录名 |
| \`start_time\` / \`end_time\` | 会话内摘要时间范围 |
| \`date_dirs\` | 摘要落盘的日期目录 |
| \`message_count\` / \`topic_count\` | 摘要条数 / 主题条数 |
| \`intents\` / \`actions\` / \`outcomes\` / \`learned\` | 全部摘要的扁平聚合 |
| \`topics\` | 主题摘要（time、summary） |
| \`messages\` | 原始摘要消息数组 |

## 统计

- 会话：${allSessions.length}
- 摘要：${messages.length}
- 主题：${allSessions.reduce((n, s) => n + s.topic_count, 0)}
- 无标头主题段落：${orphanTopics.length}
- 解析失败行：${badLines}
- 重复消息（按 message_id 去重）：${duplicateMessages}

## 检索（推荐入口）

整包 Markdown 不适合整篇读进上下文，按需检索用 \`scripts/trae_memory_search.py\`：

\`\`\`powershell
python scripts/trae_memory_search.py --stats
python scripts/trae_memory_search.py -q "F5 死代码"
python scripts/trae_memory_search.py -q "dead code" --field topic --project QuantLab --since 2026-09-01
python scripts/trae_memory_search.py --id 6aa4b1a2
\`\`\`

字段：\`topic\`（主题摘要）/ \`intent\` / \`action\` / \`outcome\` / \`learned\`（经验）；\`--json\` 供脚本消费，\`--limit/--width\` 控输出。主题摘要由 TRAE 自动生成且多为英文，中文关键词查不到时换英文锚点再试。**结论边界**：这批会话是历史快照，不是权威结论；引用其中的数字/口径前须以当前代码、看板与审计报告复核。

## 主题索引与备份

\`\`\`powershell
python scripts/trae_memory_digest.py          # 生成 digest.md / digest.json
python scripts/trae_sessions_archive.py --backup --keep 5
python scripts/trae_sessions_archive.py --verify <zip>
python scripts/trae_sessions_archive.py --restore <zip> --to <目录> [--force]
python scripts/trae_sessions_archive.py --freshness --max-age-days 14
\`\`\`

\`digest.md\` 把经验条目按主题聚类去重、把主题摘要排成时间线，并对照现行 \`AGENTS.md\` 标出锚点；**它是机器索引不是审核结论**，条目一律标「待复核 / 历史状态」，引用前必须复核。归档 zip 落到 \`archive/trae_sessions/\`（同样不入库），内含 \`manifest.json\` 记录每个文件的 sha256，\`--verify\` 可校验、\`--restore\` 可原样解包（默认不覆盖已有文件）。**换机或 TRAE 源目录清理前跑一次 \`--backup\`，把 zip 拷到新机器再 \`--restore\` 即可恢复整包资产**；\`--freshness\` 超阈值会退 2 提示重归档。未归类条目仍可用 \`-q\` 全文检索定位。

## 重新生成

\`\`\`powershell
node scripts/export_trae_sessions.mjs
\`\`\`

注意：TRAE 的 memory 目录会定期清理（存在 \`.cleanup\` 记录），建议定期重跑本脚本归档。本资产位于 \`memory/\` 下，已被仓库 \`.gitignore\` 忽略，默认不进入版本管理。
`;
fs.writeFileSync(path.join(OUT_ROOT, 'README.md'), readme, 'utf8');

console.log(
  JSON.stringify(
    {
      sessions: allSessions.length,
      messages: messages.length,
      topics: allSessions.reduce((n, s) => n + s.topic_count, 0),
      projects: projects.map((p) => ({ project: p, sessions: allSessions.filter((s) => s.project === p).length })),
      orphanTopics: orphanTopics.length,
      badLines,
      duplicateMessages,
      out: OUT_ROOT,
    },
    null,
    2,
  ),
);
