# Windows 跨工作目录合同路径恢复

本次故障不是 RTA 或能耗不可行：`soft_60000/input.json` 生成的相对合同引用含多层 `..`，
未规范化的绝对路径263字符超过 Windows 传统 MAX_PATH；实际合同目标119字符且存在。
Python/Windows 在规范化之前的 exists/read_bytes 返回不存在。直接忽略会留下 ERROR，不能作为完整正式结果。

## 修复与保护

`inputs.py` 仅将 source/graph **物理读取路径** `.resolve()` 后再 exists/read_bytes，
保留原始配置引用、provenance、输入身份和 SHA 校验。没有修改任务、参数、映射、RTA、能耗、搜索或种子。
真实失败的 Soft 配置已可加载；根 case 的修复前后 input SHA 完全一致。

继续运行前先 Ctrl+C，等 Python 退出。保留全部输出，不删除 candidate_cache.pkl、exact_checkpoint.pkl 或失败记录。
仅更换代码会触发原版本防混用检查，因此使用 `repair_source_path_resume` 进行显式、可审计的清单迁移。
工具先检查整批所有已有 manifest 与固定配置/输入的一致性，严格只接受已知旧/新 inputs.py 哈希（LF/CRLF均明确列出），
其他任何代码变化、参数或预算变化均拒绝。不会运行搜索、RTA或仿真，不反序列化缓存。

修复验证：定向35项通过；保留Windows CRLF字节的隔离交接副本联合217项通过。
实际失败输出目录已完成恢复工具只读审计（未执行apply或正式续跑），46个其他代码文件指纹保持一致。

`--apply` 保存每次运行的原 manifest、ERROR摘要及日志到 `path_normalization_recovery/`，
只更新 manifest 中 inputs.py 的代码指纹；保护候选、checkpoint、结果文件的 SHA。
已完成 EXACT/PARTIAL 运行仍由原runner跳过；ERROR会重放固定种子的搜索控制逻辑并命中已有缓存，
不重复已完成候选的 RTA/能耗计算，已保存EXACT状态继续使用。
此前未开始的 Soft Trace 从头仿真；不将其冒充暂停状态续算。

## 用户 PowerShell

先取得本次修复提交（以实际交接修复SHA为准），在冻结独立工作目录切换到该提交。
不要改用带有其他未提交搜索/M2草稿的主工作目录执行恢复工具，否则会正确拒绝不同代码上下文。

```powershell
Set-Location 'D:\Workspace\research2-v2-formal-eo15'
$py = 'D:\Workspace\research2-v2\.venv\Scripts\python.exe'
$config = 'experiments\real_heterogeneous\eo_priority\configs\natural_eo15_formal.json'
$out = 'D:\Workspace\research2-v2\experiments\real_heterogeneous\output\eo15_unconstrained_formal_v1'

# 默认只审计，零修改
& $py -m handoff.chapter4.repair_source_path_resume --output $out
if ($LASTEXITCODE -ne 0) { throw '恢复审计失败，暂不续跑' }

# 显式备份并迁移唯一允许的代码指纹变化
& $py -m handoff.chapter4.repair_source_path_resume --output $out --apply
if ($LASTEXITCODE -ne 0) { throw '恢复迁移失败，暂不续跑' }

# 原始正式参数与缓存目录不变
& $py -u -m experiments.real_heterogeneous.eo_priority.runner `
    --suite $config --output $out --resume `
    *>&1 | Tee-Object -FilePath "$out.log" -Append
```

不手工删除 manifest 或放宽版本检查，不重新创建输出目录。未来其他代码修改不被本工具自动批准。
