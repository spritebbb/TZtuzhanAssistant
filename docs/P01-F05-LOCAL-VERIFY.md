# 菟菚 4.0 · P0.1 · F05 本地隔离验收

执行人 Codex · 2026-12-27 · Windows · Python 3.12

**F05 的原始反例与补充用例均通过本地隔离复验。** 以本地 main `49252597b251935347e70a993ba05d0c62ab19a5` 加上当时的工作区（含 F04）为起点。未改变数据库版本、Git 历史和远程仓库。下表与下文均只反映本地代码。

## 原始反例

在合成账号中设置一条事实和独立情绪标记，先改写事实，再用统一入口删除，检查事件状态为 `forgotten`。分别序列化四种关系包，检查整包正文、状态标记和恢复预览。

| 导出范围 | 修复前附带情绪标记 | 修复后附带情绪标记 | 修复后含已删除事实的前值或后值 | 本例预览 |
|---|---|---|---|---|
| 仅事件 | 是 | 否 | 否 | 通过 |
| 仅记忆 | 是 | 否 | 否 | 通过 |
| 仅会话 | 是 | 否 | 否 | 通过 |
| 完整备份 | 是 | 是 | 否 | 通过 |

F04 已挡住该场景里直接从已撤销事件带走正文的路径。F05 修复前的选择性导出仍然包含情绪标记，旧版部分包恢复前也会把 6 项可迁移状态全部计入待写入内容。

## 行为约定

- 「带走 / 恢复」保留完整备份为默认选项。完整备份调用时省略 `categories`，可带走休息状态、离散情绪、关系张力、情绪记忆、情绪归档、事件记忆。插件私有状态和运行缓存不随包导出。
- 「按类别导出」显式传入分类列表，最多导出对应的 9 类表。即使选全也不附带上述状态。空列表、空参数、未知或重复类别会被拒绝。来源编号只保留包内可重建的关联。用户单独选择的表仍可能有跨类依赖，预览会提示缺失引用，不会擅自增加类别。
- 新包用 `kv.included` 标记是否包含状态。恢复时同时核对类别、实际表集合和键登记表。旧版部分包夹带的状态会在预览和确认时提示跳过数量。v1 旧包缺少标记时，只有九类和全部对应表都齐全才按完整包处理。旧版手动九类全选与旧版完整备份无法区分。
- 导出会排除已撤销的事件、失去事实来源的迟到事件及其依赖行。纠正审计中的旧值留在来源端。打包或 JSON 序列化期间观察到相关撤销版本变化，接口拒绝下载。恢复时遇到已撤销的事件会拒绝，旧包中的纠正前值不会写入目标审计。
- 预览、试恢复和正式写入共用状态筛选逻辑。目标存在同名待写状态时拒绝覆盖。若预览后出现冲突，写入事务整体回滚。

## 核验结果

| 验证 | 结果 |
|---|---|
| F05 专项 | 28 项通过，包括进程内 HTTP 路由、改写后删除、迟到事件、导出中撤销和恢复冲突 |
| 组合复验 | 511 个非空选择组合与 510 个旧版部分包分别做预览及实际恢复，并核对新包的序列化结果。选择包额外状态均为 0。完整包对照恢复 6 项，SQLite quick_check 为 ok |
| 后端相关回归 | 37 个文件，257 项通过，0 失败，41.52 秒。包含 F05 专项，计数不重复相加。86 条旧用例返回非空警告，1 条 Starlette 依赖弃用警告 |
| 前端单元测试 | 41 个文件，244 项通过，0 失败。覆盖选择、空选保护、下载请求、旧包跳过提示与确认 |
| 前端构建 | vue-tsc --noEmit 和 Vite 生产构建通过。前端、Electron 主进程和预加载脚本均构建成功 |
| 隔离与差异 | 620 个代码、资源及测试文件从本地读回一致。另核对 2 张构建用公共背景图。后端回归记录 233 个 SQLite 路径，均在合成环境内。运行拦截记录为空 |

第一轮扩大回归出现 6 个重置失败。修复前副本按「向量补灌 → 重置」同序复跑为 6 失败、10 通过。单独重置 13 项通过。确认旧测试 `test_no_gap_and_not_ready` 离开时留下向量可用性等模拟值。只改该测试的退出清理，保留原断言。相同 16 项复验通过后，以相同顺序重跑上述 257 项。未改重置业务逻辑。

## 可复查入口

使用独立源码副本、项目测试依赖和空的临时数据目录。不要复制真实数据、个人配置或 .env。前端命令在副本的 frontend 目录运行。下列命令列出专项复验入口，实际验收另加了临时用户目录、离线开关及访问限制。

```powershell
python -m pytest -q --asyncio-mode=auto tests/test_relationship_export_scope.py
python -m pytest -q --asyncio-mode=auto tests/test_vector_backfill.py tests/test_reset_target.py tests/test_reset_receipts.py tests/test_reset_clear.py
node node_modules/vitest/vitest.mjs run --maxWorkers=3
node node_modules/vue-tsc/bin/vue-tsc.js --noEmit
node node_modules/vite/bin/vite.js build
```

本轮后端回归的测试文件按调用顺序如下，省略公共前缀 `tests/test_` 与后缀 `.py`。

- `relationship_export_scope`、`restore_whitelist`、`relationship_bundle`、`relationship_and_share_regressions`、`export_table_coverage`
- `shared_resources`、`aesthetic_preferences`、`domain_trust`、`persona_evolution`、`fact_forgetting`
- `fact_mutation_guards`、`memory_correction`、`memory_salience`、`profile_evolution`、`vector_authority_gate`
- `fact_decay`、`relationship_events`、`learning_pipeline`、`daily_batch_orchestration`、`pipeline_scenario`
- `context_registry`、`memory_lifecycle_display`、`memory_m2`、`memory_validation`、`plugin_context_v3`
- `shared_lore_plugin`、`turn_prompt_dialogue`、`vector_backfill`、`thought_context`、`relationship_dimensions`
- `relationship_style`、`old_database_upgrade`、`reset_target`、`reset_ownership`、`reset_receipts`
- `reset_clear`、`reset_registry_coverage`

## 检查点与边界

下面的 SHA-256 按本机工作区原始字节计算。涉及前轮同名文件时以本表的最新读回值为准。新增测试和本记录尚未加入 Git 索引。

| 文件 | SHA-256 |
|---|---|
| `backend/api/relationship.py` | `8c327ecde19389a85be23dd608e445b8100c8445b700b0a6b51f380e2f177cd1` |
| `backend/core/relationship_export.py` | `b6fa4779fb2e5797027953ae544302742642713f093e29a6b12b3ee3d69c4de4` |
| `tests/test_relationship_export_scope.py` | `8220cbf52c7638e7d8c5e45aefe8076672e50565dc09b1678bf484de78f51686` |
| `frontend/src/api/__tests__/client.test.ts` | `5a3a35e2dcd786da9b5b4d9e07c0584035dd57a7d5cdf2b27476d6d253d7a525` |
| `frontend/src/api/relationship.ts` | `df1a81327d181775d62286d47f227cc49162f060c9173d651fca809c20c185d9` |
| `frontend/src/components/__tests__/MemoryPanel.test.ts` | `65b67b848bc939945ff52d7cb65734d50b0e5c21135c4830c3a3b7050fdb206b` |
| `frontend/src/components/memory/RelationshipBundleTab.vue` | `b33e7b2fd113ca3fb964533470b35566eeb4cc339898655e6ca19ca5c2de4c4b` |
| `tests/test_vector_backfill.py` | `5a839e26d033d2f6913806a73836e47d18b4ddbaca85b90437490d080968cdca` |

没有访问真实用户数据、调用真实外部模型、启动桌面客户端或执行真实迁移。前端使用组件测试和隔离生产构建，未做桌面人工点验。后端按相关范围回归，未运行全仓全部测试。已有明文导出文件仍在原持有人手中，本次不会改写。独立旧整库备份的撤销核对属于 F12。F08、F09、F10、F11、F12 仍待单独处理，P0.1 整体尚未验收。
