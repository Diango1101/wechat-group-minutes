# 微信群聊纪要提示词目录

本目录是项目所有总结与评选提示词的**单一事实源（Single Source of Truth）**。项目程序（`src/wechat_minutes/summarizer.py`）会在运行时直接加载这些文件；其他 AI 助手也可以直接读取或调用这些提示词完成群聊回顾。

## 文件清单与调用分工

| 文件 | 角色 | 适用阶段 |
| --- | --- | --- |
| [system.md](system.md) | System Prompt | 所有阶段通用：确立“首席损友观察员 + 脱口秀编剧”人设、毒舌锐评方法论、严肃话题自动收锋红线、反 AI 八股味禁令，以及事实/称呼/防提示注入安全底线 |
| [chunk_extract.md](chunk_extract.md) | 分段提取 Prompt | 记录较长需要分块处理时的第一阶段：要求输出严格 JSON（`events` + 可选 `quote_ids`、`star_notes`），在提取事实时保留笑点反差与高潜金句证据 |
| [merge_instruction.md](merge_instruction.md) | 跨段合并指令 | 分段提取后的第二阶段附加指令：跨段合并同源事件、核对人物归属证据、统筹全天金句与群聊之星 |
| [final_summary.md](final_summary.md) | 最终成稿 Prompt | 单段直出或分段合并后的最终成稿：包含事件筛选合并标准、事件复盘 + 毒舌锐评规范、五维群聊金句评选标准、五维群聊之星评选标准及纯文字输出模板 |
| [award_repair.md](award_repair.md) | 评选区块修复指令 | 最终回复缺少或写错评选格式时触发的一次性定向修复提示词 |

## 另一个 AI 如何直接使用

### 方式一：通过项目脚本自动调用（推荐）

直接运行按需采集脚本，程序会自动读取本目录提示词、注入本群昵称映射/成员背景与发言活跃度统计，并执行严格的原文金句校验、分页与私有权限写入：

```powershell
python .\scripts\run_period.py --config .\config.toml --group "<群聊名称>" --start "<YYYY-MM-DD HH:mm:ss>" --end "<YYYY-MM-DD HH:mm:ss>"
```

### 方式二：外部 AI 直接加载提示词手动跑总结

如果另一个 AI 已拿到某时间段的聊天记录并需要直接调用这些提示词生成纪要：

1. 将 [system.md](system.md) 作为系统提示词（System Prompt）。
2. 若消息能一次放进上下文：直接拼接群名、时间窗口、本群昵称映射/已知成员背景、客观发言统计（如有）、[final_summary.md](final_summary.md) 和原始消息列表。
3. 若消息过长需要分段：
   - 第一阶段逐段传入 [chunk_extract.md](chunk_extract.md) 提取带 `evidence_ids`、`actors`、`quote_ids`、`star_notes` 的 JSON 草稿；
   - 第二阶段将所有分段草稿 + 原始证据拼在一起，同时传入 [merge_instruction.md](merge_instruction.md) 与 [final_summary.md](final_summary.md) 生成终稿。
4. **标题替换注意**：
   - 若终稿还要交给 `wechat_minutes.summarizer.format_paged_minutes` / `period._validate_awards` 处理，请保留 `今日群聊金句` 与 `今日群聊之星` 两个原始标题，程序会自动将其格式化为 `YYYY-MM-DD HH时至YYYY-MM-DD HH时 群聊金句` / `群聊之星` 并分页。
   - 若外部 AI 直接交付最终文本而不经过 Python 格式化器，请按 `AGENT.md` 约束自行将这两个标题替换为 `YYYY-MM-DD HH时至YYYY-MM-DD HH时 群聊金句` 与 `YYYY-MM-DD HH时至YYYY-MM-DD HH时 群聊之星`（不显示分钟和秒），并确保每条金句原句逐字来自本批记录、当选群聊之星为本批真实发言人。
