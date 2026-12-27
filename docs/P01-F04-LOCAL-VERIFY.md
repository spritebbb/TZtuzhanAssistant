# 菟菚 4.0 · P0.1 · F04 本地隔离验收

执行人 Codex · 2026-12-27 · Windows · Python 3.12.10

**本地复现出的 F04 路径通过隔离回归。** 代码基线为本地 main 的工作目录，HEAD 为 `49252597b251935347e70a993ba05d0c62ab19a5`。基线已有 35 个跟踪文件带未提交修改。保留既有改动，未合并云端补丁、重置分支或推送。

## 删除后再学习

使用合成人格、模拟提炼器和真实 SQLite。每组分别运行三个 Python 进程，应用配置与数据库均使用临时目录。

1. 通过本地聊天管线保存第 10 条用户消息「我很爱喝岚杏Q47奶茶」。增量提炼返回「用户最爱喝的饮品是岚杏Q47奶茶」。对照组只补上来源编号。游标已到 11，调用带版本校验的删除处理器，确认 2 号事实消失。
2. 退出并重启，不追加对话，不导出、恢复或重建索引。运行该日第一次日批处理。提炼器只在输入仍有完整原句和原编号时给出同一事实。两组都观察到无关对照输入和批处理完成信号。
3. 再用独立进程打开 SQLite，启用 `PRAGMA query_only=ON`，核对同内容记录、原编号及 `quick_check`。

| 版本 | 模型给出的来源 | 保存的消息编号 | 日批仍见原句 | 最终同内容记录 |
|---|---|---|---|---|
| 修复前 | 省略 | 1 至 11 | 是 | 3 号 |
| 修复前 | 10 | 1 至 11 | 是 | 3 号 |
| 修复后 | 省略 | 10 | 否 | 无 |
| 修复后 | 10 | 10 | 否 | 无 |

四次检查中，原 2 号均已删除，无关消息和另一人格保留，数据库完整性检查均返回 ok。另有回归用例确认用户主动重新告知后仍可记住。

## 回归结果

从本地读回 462 个源码、资源和测试文件，逐字节核对。26 个相关测试文件合并执行，**185 项通过，0 项失败**，耗时 29.00 秒。63 条警告中，62 条为测试函数返回非空，1 条为依赖弃用提示。审计记录的 155 个 SQLite 路径均在隔离范围内。旧库升级只使用仓库内 v40 合成夹具，使用隔离 Python 代替其硬编码的虚拟环境。22 个代码与测试文件通过差异及哈希核对。

- 已检查缺失、错误、重复和旧格式来源，覆盖短文本、跨人格、手工记录、重新告知和事务失败回滚。
- 已检查同源自动画像、摘要、实时与日提炼、自动日期、共同梗、关系事件和导出恢复。包含插件离线、异步任务迟到、完成检索后删除及生成中途撤销。
- 向量结果按人格、分区和当前 SQLite 正文核验。查库失败时不放行旧向量正文，也不把它误判为孤儿删除。
- 完整关系包恢复会重映射来源。新人格内再次删除不会影响原人格。新导出包和索引迁移输入均检查了目标词与无关对照。本机仍有撤销版本时，早于该版本的旧关系包不能直接恢复。

## 边界

独立聊天归档、手工画像、手工日期和独立置顶记录保留。更正的前后值保留在本机纠正审计中，删除关联事实会清掉事件正文。对完全无法归因的历史提炼窗口，保留原对话并限制无直接证据的自动重学，避免误删整天记录。

本轮未访问真实用户数据、真实模型或物理 Chroma。未覆盖所有语义改写，已经显示的流式片段也无法追回。既有离线副本没有被改写或擦除。旧包判断依赖本机撤销记录，不提供跨设备全局撤销保证。

## 复核入口

在不含运行数据与 .env 的独立源码副本内，使用测试依赖和新建的临时数据目录，先运行以下重点用例。

```powershell
python -m pytest -q --asyncio-mode=auto tests/test_fact_forgetting.py tests/test_shared_lore_plugin.py tests/test_vector_authority_gate.py
```

完整验收使用下列测试文件，按调用顺序列出，省略公共前缀 `tests/test_` 与后缀 `.py`。

- `fact_forgetting`、`fact_mutation_guards`、`memory_correction`、`memory_salience`、`profile_evolution`
- `vector_authority_gate`、`fact_decay`、`relationship_events`、`learning_pipeline`、`daily_batch_orchestration`
- `pipeline_scenario`、`relationship_bundle`、`relationship_and_share_regressions`、`export_table_coverage`、`context_registry`
- `memory_lifecycle_display`、`memory_m2`、`memory_validation`、`plugin_context_v3`、`shared_lore_plugin`
- `turn_prompt_dialogue`、`vector_backfill`、`thought_context`、`relationship_dimensions`、`relationship_style`
- `old_database_upgrade`

## 本地检查点

以下 SHA-256 按工作目录文件字节计算，包含本机换行格式。两个新增文件 `backend/core/fact_sources.py` 和 `tests/test_fact_forgetting.py` 尚未加入 Git 索引，后续提交时需一并纳入。

| 文件 | SHA-256 |
|---|---|
| `backend/core/daily_facts.py` | `237f6846a9f71beb67448f0bcdcb794891724927c7259b4ce8e551a58a97038a` |
| `backend/core/fact_lifecycle.py` | `8f19194f66da580e9f556bef63f7330ea8f36599bd2242aa09917e70fe66c083` |
| `backend/core/fact_sources.py` | `5dc2b2181307de265c7f91668c944ff5fcb704340104e00ca28d3a11d0fd19c1` |
| `backend/core/kv_registry.py` | `de9e2c637e387eb2df50fa1a4aaf93c4227f6a24fa9354faf5ad40a600dfa917` |
| `backend/core/memory/compress.py` | `f9b64f1e37e810fdc0e3a035f062515b14e1f211f6da12c1256a68783aa976cc` |
| `backend/core/memory/date_memory.py` | `f2bc98d8c234771bb13a6b7e37d025a637fd2db0061a6c605d334ffdfab3fa08` |
| `backend/core/memory/long_term.py` | `9169f6a76102ae20765012e3e69172fafbbb313a1cb69dd769a77d3ad1cf9842` |
| `backend/core/memory/realtime_facts.py` | `056ee99981e9e7d2565ed489b113262d1956193cc3ff65b443b078122cff77e0` |
| `backend/core/profile.py` | `035fcef34fa83c4f3b5be8afb9fafd5b03fe518a2fe02a1dfcf6e7814ed45ff5` |
| `backend/core/relationship_events.py` | `06d7a1f3a6bd34e648c8be15a407dbe487d05c0da10f11a9df789fb67a1d9baf` |
| `backend/core/relationship_export.py` | `03e755097263346b9ebc4e0a363514558895d8b34ec10b2a94b1dffec0ba8e73` |
| `backend/orchestration/context_assembler.py` | `37df0889f1601df297d962d3f1f71044535622c2cc637c936a86ee593e6c75af` |
| `backend/orchestration/post_turn_committer.py` | `1c1464bc9859c3d9718fd47d823f460c368a7726ca1890abbcdab3950fd2e086` |
| `backend/orchestration/turn_orchestrator.py` | `269a248e0df878d3aed9133e3b981a68a4468cb2bdd9c09ee0d4a31cf413e9f1` |
| `backend/orchestration/turn_preprocessor.py` | `fb73eb80a32064c460b00e952171d9cc5d2a1bb08a5781d4b1fb1a01738e1ef1` |
| `backend/tools/builtin/memory.py` | `58ebc90153d2e69bab26f0269adc2d3e76a1b974326730e06294058fc25a7dad` |
| `tests/test_fact_forgetting.py` | `3dced8c77a8764826b6b5dd00670c6f1db7e87fa82acf5fb58d685a1053e2ffe` |
| `tests/test_vector_authority_gate.py` | `fc40e6e26e1a44546846508ee4f65c7c74c2c737aecad973534e0a2dec3e3f3e` |
| `backend/plugins/context.py` | `b714c23d8e72ff4f5b3698404a024b73d4a164303f64ec63656538648060634b` |
| `plugins/shared_lore/plugin.py` | `4a5bcac44652db12d2846d135ace5f71ac42b7e94c1b2d5fac31bf2614ddf41c` |
| `tests/test_shared_lore_plugin.py` | `3a33b92908a8e301eca82558a7b6d1fb5ce23fcb682f98c7d277a7f22ad260f7` |
| `backend/orchestration/generation_runner.py` | `6a36da9a35f849df23ca31472ce782b9f506fe94f7f07d072d4f80ad4f8e489b` |
