# muse-memory-vault

[English Documentation](README_EN.md) | 简体中文

为 **Meta Muse** 云电脑量身打造的**本地持久化长期记忆 Skill**（遵循开放 Agent Skills / `SKILL.md` 标准）。

**零第三方依赖**（仅使用 Python 3.9+ 标准库），以**人类可读的 Markdown 卡片**为唯一真源、以**中英文混合分词 SQLite FTS5** 为高速检索引擎，并可与 Meta Muse 原生 `~/MEMORY.md` **无损互补同步**，同时内置记忆整理、冲突演进与 SHA-256 快照备份恢复。

---

## 为什么需要它？

Meta Muse 的云电脑（Muse Secure VM）为用户提供了持久化的主目录（通常为 `~/`，如 `/home/hatch/`），正常休眠或重启**不会丢失**主目录内的文件；但原生扁平的 `~/MEMORY.md` 用久了会出现四个典型痛点：

1. **越写越胖，稀释上下文**：所有事实堆在一个文件里，每次对话全量塞进 Prompt，既费 Token 又干扰判断。
2. **新旧偏好打架**：几个月前的旧想法和今天的新决定并存，AI 经常把过时信息当真。
3. **中文精准检索难**：细节不敢塞进 `MEMORY.md`，散落在对话里又找不到。
4. **误存临时盘 / 误点 Reset 风险**：写进 `/tmp` 会在重启后消失；在设置里手动重置云电脑会清空磁盘。

`muse-memory-vault` 专门解决上述所有问题：

- **强制持久存储守卫**：默认存放在云电脑持久主目录 `~/memory-vault/`，脚本内置路径检查，**拒绝写入 `/tmp` 等临时目录**。
- **双轨架构（Markdown 真源 + SQLite FTS5 检索）**：
  - 每一条记忆都是带 YAML Frontmatter 的独立 `.md` 卡片，按 `profile` / `preference` / `project` / `decision` / `knowledge` / `episode` 六大类存放，随时可人工查看和编辑。
  - 自研**中英文混合分词器**（CJK 二元切分 + 英文词段拆分）驱动 SQLite FTS5，结合「BM25 相关性 × 重要度 × 分类半衰期 × 置顶 × 访问强化」综合排序，按需只召回 Top-K。索引损坏随时可从 Markdown 100% 无损重建。
- **与 Meta Muse 原生 `~/MEMORY.md` 无损互补**：
  - 仅在 `~/MEMORY.md` 中维护 `<!-- muse-memory-vault:start --> ... <!-- muse-memory-vault:end -->` 之间的精简核心索引（≤ 12 条），**绝不修改或覆盖区块外任何原有内容**，随时可用 `unsync-native` 无痕移除。
- **完整记忆生命周期**：
  - **写入查重与合并**（`--merge`）
  - **冲突演进**（`supersede`：旧记忆标为 `superseded` 并指向新记忆，保留历史链但不污染正常检索）
  - **记忆整理 / 巩固**（`consolidate`：刷新 `L0_CORE.md`、检测重复对、归档长期未访问的低优先级旧记忆）
  - **精准遗忘**（`forget --mode archive | purge`）
  - **SHA-256 快照备份与恢复**（`backup` / `restore`，内置完整性校验与防路径穿越保护，防止误点云电脑 Reset 丢失记忆）
  - **温和的密钥防误存守卫**：拦截明显私钥、API Key、明文密码落盘，保护隐私安全。

---

## 目录与数据架构

```text
~/memory-vault/                     # 云电脑持久主目录（重启不丢失）
├── L0_CORE.md                      # 自动提炼的精简核心记忆摘要
├── vault.json                      # 仓库元数据（创建时间、上次整理时间）
├── index.sqlite                    # 可随时重建的 SQLite FTS5 混合检索引擎
├── entries/                        # 人类可读的原子记忆卡片（唯一真源）
│   ├── profile/                    # 个人画像、背景、长期目标
│   ├── preference/                 # 习惯、偏好、风格与禁忌
│   ├── project/                    # 长期项目背景与进度
│   ├── decision/                   # 重要决策及其原因
│   ├── knowledge/                  # 踩坑经验、方法论、非敏感指引
│   └── episode/                    # 重要里程碑事件
├── journal/                        # 轻量月度流水日志（YYYY-MM.md）
└── backups/                        # SHA-256 校验的 .tar.gz 快照备份

~/MEMORY.md                         # Meta Muse 原生文件（仅在标记区块内无损同步精简索引）
```

---

## 快速安装到 Meta Muse

### 方式 1：一句话让 Meta Muse 自己安装（最推荐）

直接把下面这段话发给 Meta Muse：

> 请帮我安装并启用我的长期记忆技能 `muse-memory-vault`：
> 1. 将 `https://github.com/Nickmao6/muse-memory-vault` 克隆到 `~/.config/muse/skills/muse-memory-vault`
> 2. 运行 `bash ~/.config/muse/skills/muse-memory-vault/scripts/install_to_muse.sh` 完成初始化和体检
> 3. 阅读其中的 `SKILL.md` 并记住：以后凡涉及我的偏好、背景、长期项目、重要决策，或者我让你记住/回忆/整理/遗忘/备份记忆时，都按这套长期记忆技能执行。

### 方式 2：在云电脑终端手动一键安装

```bash
git clone https://github.com/Nickmao6/muse-memory-vault.git ~/.config/muse/skills/muse-memory-vault
bash ~/.config/muse/skills/muse-memory-vault/scripts/install_to_muse.sh
```

安装脚本会自动完成：
1. 部署 Skill 到 `~/.config/muse/skills/muse-memory-vault`；
2. 初始化持久化记忆库 `~/memory-vault/`；
3. 在 `~/MEMORY.md` 末尾安全创建同步区块；
4. 运行 `doctor` 体检持久化路径和 SQLite FTS5 状态。

---

## 日常对话示例

装好后，你可以直接用自然语言指挥 Meta Muse：

- **写入记忆**：“记住，以后写代码优先用 Python，注释简洁，回复尽量直接给结论。”
- **按需回忆**：“按我平时的习惯，帮我规划一下下周那个新项目的目录结构。”
- **更新/取代旧偏好**：“我最近主力从 Go 换成 Python 了，把之前的偏好更新一下。”
- **定期整理**：“帮我整理一下长期记忆，把近期日志提炼出来，看看有没有重复或过期的记忆。”
- **精准遗忘**：“把关于旧测试项目的记忆彻底忘掉。”
- **快照备份**：“帮我把长期记忆打包备份一份快照发给我保存。”
- **恢复快照**：“用我刚上传的备份压缩包帮我恢复长期记忆。”

---

## CLI 命令速查

```bash
MEM="python3 ~/.config/muse/skills/muse-memory-vault/scripts/mem.py"

# 初始化与体检
$MEM init --json
$MEM doctor --json
$MEM stats --json

# 写入记忆（支持 --pin 置顶、--merge 合并重复、--supersedes 取代旧记忆）
$MEM add --type preference --title "回复风格" --content "简洁直接中文回答" --tags "style,zh" --importance 5 --pin --json

# 中英文混合排序检索
$MEM search "回复风格 中文" --top 6 --json

# 取代过时记忆（旧卡片标记为 superseded，保留演进历史）
$MEM supersede <old_id> --title "新偏好" --content "最新偏好内容" --json

# 轻日志记录与读取
$MEM journal "今天完成了项目架构评审"
$MEM journal --lines 20

# 记忆整理（刷新 L0_CORE.md、同步 ~/MEMORY.md、扫描重复与过期条目）
$MEM consolidate --json
$MEM consolidate --stale-days 90 --apply-archive --json

# 遗忘（archive 归档 / purge 彻底删除）
$MEM forget <id> --mode archive --json
$MEM forget <id> --mode purge --json

# SHA-256 快照备份与恢复（strategy: merge 或 replace）
$MEM backup --json
$MEM restore ~/memory-vault/backups/vault-backup-YYYYMMDD-HHMMSS.tar.gz --strategy merge --json

# 从 Markdown 无损重建索引 / 取消原生 ~/MEMORY.md 同步
$MEM rebuild --json
$MEM unsync-native --json
```

---

## 关于隐私与 Meta Muse 密码箱

- 本技能**不会也不应该**存储任何明文密码、私钥、API Key、Token 或验证码；`mem.py` 默认内置高置信度密钥拦截守卫。
- 涉及网站自动登录凭据时，请使用 Meta Muse 原生的安全凭据库或 **1Password Connector**。
- 在长期记忆中，你可以安全地记录**非敏感的登录提示**（例如：“登录某某网站时，使用 1Password 中的 `WorkPortal` 条目”）。

---

## 运行本地测试

```bash
python3 -m unittest discover -s tests -v
```

---

## License

[MIT License](LICENSE)
