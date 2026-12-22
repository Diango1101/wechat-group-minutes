# 执行流程

长期范围、隐私和协作约束见同目录 `AGENT.md`。本文件记录可复现的运行和验证步骤。

## 1. 准备配置

在项目根目录首次使用时复制通用模板：

```powershell
Copy-Item .\config.example.toml .\config.toml
```

编辑本机 `config.toml`，将 `monitor.groups` 中的示例群名替换为准确群名，选择模型提供方，并按需要填写按需读取所需的本机读取器路径。该文件含使用者专属配置，必须留在本机且不得提交。

## 2. 选择输入模式

### 导入目录模式

将受支持的聊天导出文件放入 `paths.input_dir` 指定目录。对于微信流 ZIP，先在 `bridge.group_by_filename` 中明确配置文件名与群名的映射。群名必须同时存在于 `monitor.groups`。

一次性扫描并处理：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m wechat_minutes --config .\config.toml --once
```

持续监听目录：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m wechat_minutes --config .\config.toml
```

导入目录模式会把消息写入配置的 SQLite 数据库。不要将导出文件或数据库加入 Git。

### 按需读取本机微信

确认 `native.python`、`native.source_root` 和 `native.data_root` 指向本机已安装并验证的读取环境。随后在 PowerShell 中指定唯一群名、开始时间和结束时间：

```powershell
python .\scripts\run_period.py `
  --config .\config.toml `
  --group "Example Group" `
  --start "2026-01-15 00:00:00" `
  --end "2026-01-16 00:00:00"
```

时间按本机时区解释，范围包含开始时间、不包含结束时间。脚本会重新定位群聊，并只读取明确指定的群和时间段。当前按需读取入口使用 Codex CLI，配置要求见 `README.md`。不要将本机读取器副本、微信数据或解密材料复制进本项目。

## 3. 检查结果

导入目录模式会输出导入和摘要状态。按需读取模式成功时应返回 `status: generated`、群名、起止时间、`message_count`、`source_pages` 和文件路径。

检查 `minutes/daily/` 中生成的纪要：

- 页眉中的群名和时间段与请求一致。
- 覆盖说明中的消息数、来源页数、解码失败数和媒体类型与程序结果一致。
- 金句原文确实来自本批记录，人物归属清楚，计划或推测仍按未确认内容表述。
- 未识别附件未被描述为已知内容。

如读取器、模型、CLI 或服务调用失败，保留错误状态并排查对应阶段。不得用旧纪要冒充本批结果，不从其他群或日期补写内容，不为绕过失败而修改群名校验或读取权限。

## 4. 验证代码

在项目根目录执行：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m unittest discover -s tests -v
```

测试通过后，确认 `config.toml`、`data/`、`inbox/`、`minutes/` 和 `verification/` 未进入 Git 暂存区。

## 5. 提示词流程

`prompts/README.md` 是提示词入口。单段摘要使用 `system.md` 和 `final_summary.md`。长记录先配合 `chunk_extract.md` 分段，再结合 `merge_instruction.md` 和 `final_summary.md` 合并。只有评选区块格式不符合程序要求时，才使用一次 `award_repair.md` 定向修复。
