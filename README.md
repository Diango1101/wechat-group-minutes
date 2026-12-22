# 微信群聊纪要

一个本地运行的 Python 工具，用于读取群聊导出文件，或在已配置的环境中按需读取本机微信记录，并生成带来源覆盖说明的纯文字聊天纪要。

项目保留两种输入方式：

- **导入目录模式**：导入 JSON、JSONL、NDJSON、CSV、TXT 或受支持的微信流 ZIP 文件，将记录保存到本地 SQLite 数据库，并按配置的时间窗口生成纪要。
- **按需读取模式**：每次明确指定群聊和半开时间范围，使用外部配置的本机微信读取器获取所选消息，仅将该范围交给已配置的模型生成纪要。

本仓库不包含群聊名单、成员昵称映射、个人关系说明、本机微信数据库、读取器解密材料或已生成的聊天纪要。请在本地创建并维护自己的 `config.toml`。该文件已列入 `.gitignore`。

## 功能

- 按群聊白名单导入常见聊天导出格式。
- 校验群名、时间范围、导入来源及 ZIP 文件映射，避免猜测消息所属群。
- 使用 Ollama 或 Codex CLI 生成摘要，支持长记录分段提取和合并。
- 从集中维护的提示词生成事件复盘、锐评、金句和群聊之星评选。
- 记录消息覆盖数、来源页数、无法解码数和未识别的媒体类型。
- 将纪要按页写入纯文字文件，并在 Windows 上尽量收紧输出目录访问权限。

## 环境要求

- Python 3.11 或更新版本。项目逻辑主要使用 Python 标准库。
- 一种可用的模型服务：本地 Ollama，或已登录并可运行的 Codex CLI。
- 按需读取微信时，还需单独配置并验证兼容的本机读取器、微信数据目录及其访问权限。

## 安装与配置

在项目根目录执行：

```powershell
Copy-Item .\config.example.toml .\config.toml
```

编辑 `config.toml`，至少替换 `monitor.groups` 中的示例群名，并按需要设置昵称映射、模型和本机读取器路径。不要把个人配置提交到 Git。

### Ollama 示例

默认配置使用本机 Ollama。先安装 Ollama 并准备配置中的模型，再启动服务。模型名称必须与 Ollama 中实际可用的模型一致。

```powershell
ollama pull qwen2.5:7b
```

### Codex CLI 示例

若使用 Codex CLI，在 `[llm]` 中设置：

```toml
provider = "codex"
model = "gpt-6.1-sol"
codex_executable = "codex"
allow_remote = true
```

Codex CLI 使用本机已有的登录和模型服务设置。发送聊天内容前，请确认当前模型服务、组织策略和数据处理要求符合你的预期。`allow_remote = true` 是明确允许把所选聊天文本交给配置的模型服务处理。

## 输入格式

导入目录由 `paths.input_dir` 指定，默认是 `inbox/`。

### JSONL 示例

每行一条消息：

```json
{"group":"Example Group","time":"2026-01-15 10:00:00","sender":"Example User","content":"周五前完成接口联调"}
{"group":"Example Group","time":"2026-01-15 10:03:00","sender":"Another User","content":"收到，我来跟进"}
```

JSON 和 CSV 支持常见字段别名，例如 `chat`、`group_name`、`timestamp`、`created_at`、`from`、`text` 和 `message`。TXT 支持常见逐行格式：

```text
2026-01-15 10:00:00 Example User: 周五前完成接口联调
2026-01-15 10:03:00 Another User: 收到，我来跟进
```

TXT 文件名（不含扩展名）可作为群名回退值。多行文本会并入上一条消息。不同导出工具的格式可能不同，遇到不兼容文件时，请先用去标识化样例扩展解析器。

### 微信流 ZIP

ZIP 导入使用显式的文件名到群名映射。将实际文件名和对应群名写入 `bridge.group_by_filename`，并确保群名也列在 `monitor.groups` 中：

```toml
[bridge.group_by_filename]
"example-export.zip" = "Example Group"
```

未映射的 ZIP 会被拒绝。文件名和微信流中的显示标题可能不足以唯一标识群聊，因此程序不会自动猜测归属。导入器读取支持的原生聊天文本，不解压附件。

## 运行方式

所有开始和结束时间按运行机器的本地时区解释。时间区间为**半开区间** `[start, end)`，包含开始时刻，不包含结束时刻。

### 导入目录模式

在 `config.toml` 中填写群白名单与模型配置。处理一次目录后退出：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m wechat_minutes --config .\config.toml --once
```

持续监听导入目录：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m wechat_minutes --config .\config.toml
```

### 按需读取本机微信

此模式要求 `[native]` 中的外部读取器 Python、源码目录和微信数据目录都已在本机正确配置。当前 `run_period.py` 还要求 Codex 提供方及其支持的模型配置。请按本机环境填写这些路径，不要使用或复制其他用户的读取器路径。

```powershell
python .\scripts\run_period.py `
  --config .\config.toml `
  --group "Example Group" `
  --start "2026-01-15 00:00:00" `
  --end "2026-01-16 00:00:00"
```

程序会先在本机读取器中重新查找群聊，并要求唯一匹配，然后只读取指定的群和时间范围。配置、读取器和访问权限必须由使用者自行验证。本仓库不提供微信解密材料，也不会将这些材料写入项目目录。

## 昵称与成员背景

- `monitor.group_sender_names` 按群映射微信原始昵称到纪要显示名。
- `monitor.group_member_context` 可保存已确认且确有必要的简短背景，供模型区分发言者和被谈论者。
- 映射应限于当前群，不要用全局昵称表跨群套用。
- 避免写入真实姓名、私人关系或其他不必要的个人信息。若不需要映射，保留空表即可。

## 摘要提示词

提示词集中存放在 `prompts/`，调用方式见 [`prompts/README.md`](prompts/README.md)。核心文件包括：

- `system.md`：通用写作、事实边界和安全要求。
- `final_summary.md`：最终摘要、金句和群聊之星结构。
- `chunk_extract.md`、`merge_instruction.md`：长记录的分段提取与合并。
- `award_repair.md`：评选区块格式修复。

程序运行时会自动加载这些提示词。若模型配置允许远程处理，所选消息文本会发送到配置的服务；请勿把未经授权的聊天记录上传到第三方服务。

## 输出与数据处理

- 纪要默认写入 `minutes/daily/`，文件名包含群名和时间段。
- 导入目录模式会将导入消息保存在 `data/messages.sqlite3`，并可依据数据库为时间窗口生成纪要。
- 按需读取模式不把所选原始消息写入该 SQLite 数据库；临时内容由程序在本机进程中处理，再交由配置的模型服务生成摘要。
- 未识别的图片、语音、视频和表情附件不会被推断为已知内容，输出会注明媒体覆盖限制。
- 导入文件、SQLite 数据库、配置、读取器数据和纪要均可能包含个人信息。默认不要提交这些文件。

## 常见问题

| 现象 | 检查方式 |
| --- | --- |
| 提示群名为空或示例群名仍未修改 | 检查 `config.toml` 中的 `monitor.groups`。 |
| ZIP 未被导入 | 检查文件名是否精确列入 `bridge.group_by_filename`，且目标群在 `monitor.groups` 中。 |
| 找不到或匹配到多个群 | 确认群名和昵称标点，避免依赖相似群名；按需读取要求唯一匹配。 |
| 模型请求失败 | 检查对应服务是否运行、模型是否可用、CLI 是否已登录，以及超时和网络配置。 |
| 记录过长 | 程序会按提示词分段摘要；若模型超时，查看阶段进度和服务日志，不要并行重启同一采集任务。 |
| 媒体内容不在纪要中 | 只有被读取器明确识别的文本会用于总结；附件本体未分析时应保留这一限制。 |

## 测试

在项目根目录运行：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m unittest discover -s tests -v
```

测试使用本地样例，不需要访问真实微信数据。运行前请确认测试目录中未放入私人聊天导出。

## 项目结构

```text
src/wechat_minutes/   导入、存储、摘要和按需读取逻辑
scripts/              命令行入口
tests/                单元测试
prompts/              摘要与评选提示词
config.example.toml   去标识化配置模板
AGENT.md              项目范围与协作约束
EXECUTION.md          可复现操作流程
```

开始使用前请阅读 [`AGENT.md`](AGENT.md) 和 [`EXECUTION.md`](EXECUTION.md)。
