# 菟菚桌面助手（TZtuzhanAssistant）架构

> 更新日期：**2026-11-27**（Phase 0 → Phase 3 重构 + Prune-1/Prune-2 瘦身之后，本轮
> 完成**微内核插件化与状态收敛**）。
> 本轮里程碑：① `plugins/` 下单文件插件**清零**，只剩 8 个目录插件包；② `PluginContext`
> 由 v3 升到 **v4**（自描述配置 `ctx.config`、生命周期插槽 `on_after_turn` /
> `on_before_tool` / `on_after_tool`、插件间 Service 依赖 `provides`/`requires` + Kahn
> 拓扑排序 + 级联下线、通用声明式面板槽位 `ctx.register_panel`）；③ 情绪收敛为**单一真相
> 源**（`core/emotion_state.py`），`core/affection.py` 瘦身为门面；④ 联网搜索改为 DeepSeek
> 官方通道的 `tools` / `anthropic` **双协议**；⑤ 工具面按 dsh 范式收编为 `workspace`
> （统一 `run`）+ `todo`（`todo_write` 原子快照）。
> 本文档描述**当前实际结构**，每一条关键结论都在「## 9 如何自查」里给了可复现的
> 命令或门禁用例——数字和结构如果对不上，以命令输出为准，并顺手改这里。
>
> 历史上的教训：这份文档曾经描述一个不存在的系统（写着「core 精简后 20 个模块」
> 「移除日程/口头禅/表情收藏」，而那些模块后来全部按需复活）。所以现在的规矩是
> **先有门禁断言，再写进文档**：能断言的写成 `tests/arch/*`，断言不了的标注为「未验证」。

## 1. 整体架构

```
frontend/ (Electron + Vue 3 + TS / 也可纯浏览器)
    │  HTTP API + SSE（默认 127.0.0.1:8801；局域网访问需 token）
    ▼
backend/ (Python FastAPI + SQLite + Chroma)
    │
    ├── foundation/       L0 原语：时钟 / 事件总线 / 文本 / reset 登记
    ├── storage/          L1 存储底座：DatabaseGateway（唯一持连接者）/ 迁移 / 加密容器
    ├── repositories/     L1 仓储：9 个「表 ↔ SQL」翻译层
    ├── core/             L2 业务域（历史叫法，即「domains」）：102 个模块，内部零导入环
    ├── orchestration/    L3 轮级编排：TurnOrchestrator + 四个阶段组件
    ├── api/              L4 接口层：29 个公开路由模块，只做参数校验 + 转发
    ├── plugins/          L4 插件加载器 + PluginContext v4（自描述配置 / 生命周期插槽 /
    │                     服务依赖 / 声明式面板槽位）
    ├── tools/            工具层：MCP 客户端/服务端 + 工具循环 + 加固
    ├── maintenance/      后台维护：周期任务 / 时间滴答 / 备份 / 快照
    └── agent/ session/ models/ local_stt/ resources/ skills/
plugins/            11 个目录插件包（cocreation_focus / cocreation_projects / desktop_awareness /
                    persona_cognition / shared_lore / skill / subagent / system / todo /
                    web_search / workspace），单文件插件已清零
skills/             技能目录（按 trigger 匹配，命中即注入「干活姿势」）
```

规模实测（2026-11-27）：`backend/` **215 个 `.py` / 50,778 行**；导出 OpenAPI
**108 条路径 / 124 个总操作（其中 117 个 `/api/` 操作）/ 122 个 schema**。老陪伴模块
（活动、日记、角落、成长总览、酒馆、双视角、未来信件、阶段封存、诊断遥测、离线补算）
的路由与核心模块已物理移除，前端对应界面同步下线。

**状态收敛：极简 2 层状态机。** 情绪只有一处真相源——`core/emotion_state.py`
（**501 行**）的离散情绪集合（joy / sadness / anger / hurt / anxiety / calm / tenderness，
同时最多 3 条，按半衰期确定性消退，`advance` 是纯函数）；上层关系状态由
`core/affection.py`（**339 行**）承担，它已瘦身为信任 × 亲密二维关系的**门面**，只留
派生规则 / 二维入账 / 时间维度 / 反向钩子登记四件事，文本判定与 legacy 垫片移入
`_affection_legacy` 显式再导出。**「日常陪伴态 ↔ 共创专注态」不在 core 里**：它是业务态
而非情绪态，由 `cocreation_focus` 目录插件做识别与切换（专注态超时自动回落，见 manifest
的 `focus_ttl_minutes`）。

## 2. 后端分层：严格 DAG（门禁可断言，不靠人工审查）

```
L0 foundation          纯原语，不认识任何上层
        ▲
L1 storage/repositories 只做存储与「表 ↔ SQL」
        ▲
L2 core（业务域）       业务规则；不 import api
        ▲
L3 orchestration        一轮对话的定序者
        ▲
L4 api / plugins        接口与扩展入口：只做校验、转发、注册
```

箭头方向 = 允许的依赖方向。**下层不许认识上层**，函数内 import 同样算违反
（运行期依赖一样强）。三条结构性断言写在 `tests/arch/test_import_dag.py`：

| 断言 | 现状 | 含义 |
|---|---|---|
| `test_layer_dag_no_reverse_dependencies` | 0 违规 | L0/L1/L2 无反向依赖；唯一例外是 `core/reset.py` 函数内取 api 的后台任务表（单独登记） |
| `test_core_has_zero_sccs` | **SCC = 0** | 对 `backend/core` 全量建导入图跑 Tarjan，size > 1 的强连通分量为 0，也没有自引用 |
| `test_raw_db_conn_watermark` | **硬 0** | 全仓零裸 `db.conn`，只豁免连接持有者 `storage/db_gateway.py` |
| `test_repositories_cover_nine_and_never_import_core` | 9/9 齐全 | L1 只依赖 `foundation` + `storage.db_gateway`，零 `backend.core` |
| `test_userdb_stays_thin_facade` | 180 ≤ 185 行 | `core/userdb.py` 已退化成网关门面，业务 SQL 一行都不许回流 |
| `test_pipeline_stays_slim` | 167 ≤ 260 行 | `core/pipeline.py` 只留「同用户串行锁 + 转交编排层」 |
| `test_in_function_import_watermark` | 全仓 579 / core 330 | 函数内导入只许下降（水位 880 / 550）：它涨 = 又有环靠它绕过去了 |

**为什么锁「裸 db.conn」**：裸连接绕过网关的写锁、迁移门（未迁移时不许写）与加密
态，也不在事务深度计数里。归零之后数据访问只剩两条权威路径——
`backend/repositories/*.py`（L1）或 `gateway.read()` / `gateway.transaction()`。

### 2.1 DatabaseGateway 与 9 个领域 Repository

- `storage/db_gateway.py`：**唯一**持连接者。提供 `read()`（只读快照/连接）与
  `transaction()`（写锁 + 提交/回滚），加密态、迁移门、事务深度都在这里收口。
- `repositories/`（9 个）：`activity` / `conversation` / `initiative` / `keepsake` /
  `knowledge` / `memory` / `ops` / `relationship` / `user_state`。
  约定：仓储只做「表 ↔ SQL」，业务判定留在 L2；需要上层策略时用注入
  （如 `MemoryRepo.expiry_gate`）而不是反向 import。

## 3. 一轮对话的数据流

```
POST /api/chat (SSE)
        │
        ▼
core/pipeline.py（L4 薄入口，167 行）
        │  只做：同用户串行锁 → TurnOrchestrator.process(...)
        ▼
orchestration/turn_orchestrator.py（L3 定序者，唯一决定「下一步是什么」的地方）
        │
        ├─► TurnPreProcessor        休息门控 / 用户消息落库 / 称呼解析 / 本轮确定性副作用
        ├─► UnifiedContextAssembler 只读上下文采集 + system 注入 + 插件语境 provider
        ├─► GenerationRunner        模型调用 + 工具循环 + 输出卫生 + 唯一一次重写预算
        └─► PostTurnCommitter       回复落库 / 表情包与可解释性结算 / 后台向量化 / 发布事件
        │
        ▼
core/llm.py（流式 / 非流式 / 原生 Function Calling）
        │
        ├─► tools/tool_loop.py + tools/service.py   熔断 / 预算 / 确认钩子
        └─► core/output_hygiene.py + stream_hygiene.py   防内部协议外泄
```

阶段之间的数据只经 `orchestration/turn_preprocessor.TurnContext` 传递，组件之间互不
回读对方模块属性——这样任何一段都能单独测，不必起整条链路。旁路事件（`TurnStarted`
/ `TurnCommitted`）发布失败不影响回复。

**为什么这样拆**：拆分前 `_process_locked` 是 1562 行的单函数，90 个内联
`try/except` 平铺在同一层；每加一个能力就在中间插一个分支。现在的规则只有一条：
**新增能力先回答「它属于哪个阶段」**，然后进对应组件，`pipeline.py` 只允许出现锁与转交。

## 4. 数据与状态

- **权威**：`data/bot.db`（SQLite）。关系、记忆、活动、事件都在这。
- **派生**：`data/chroma/`（向量索引）。可随时重建，**不是**真相来源。
- **加密**：支持整库加密（SQLCipher + HKDF 分域派生 + AES-GCM 文件容器）。迁移是显式
  状态机（`storage/migration.py`），明文目录删除必须由用户确认，找不到明文目录时
  **报错而不是假装成功**。
- **隔离**：`TZTUZHAN_DATA_DIR` 可把整套数据目录挪走，测试与多实例都靠它。
- **重置**：销毁链路统一走 `core/reset.py` 的登记表（`foundation/reset_registry.py`），
  前端入口在「设置 → 数据与安全 → 危险操作」（确认弹窗 `shell/ResetAccountModal.vue`）。

## 5. 插件能力面：PluginContext v4

`backend/plugins/context.py` 给每个插件发一个属于自己的 `PluginContext`，所有注册都
记进**按插件名分组的模块级注册表**，卸载/重载时 `cleanup_plugin(name)` 统一撤销。

- **v2**：`schedule`（周期任务）/ `on_system_prompt` / `on_user_message` / `on_reply` / `route`
- **v3**：`storage`（插件私有 kv，键前缀 `plugin:<名>:`，落在 `user_state_repo` 的 `kv_store`
  上，**不新增核心表**，所以换机导出/reset/加密态照旧覆盖它）、`events` + `on_event`、
  `register_context_provider`、`include_router`
- **v4（本轮）**：四块新增能力——自描述配置、生命周期插槽、插件间 Service 依赖、通用面板槽位。

**5.1 自描述配置 `ctx.config`。** 插件在 `manifest.json` 里写 `config_schema`，值的真相源
是 `data/plugin_configs.json`（`{插件名: {键: 值}}`，一次原子写盘），`ctx.config` **每次
读取都实时读盘**（带路径 + mtime 缓存），所以面板改完立刻生效、不需要重载插件。默认值
来自 `config_schema[].default`，磁盘上缺键时回落默认值——配置面只有一份，不再出现
「插件里配了一遍、环境变量又配了一遍」的双开关打架。

**5.2 生命周期插槽 `on_after_turn` / `on_before_tool` / `on_after_tool`。** 三者都拿到
**只读快照**（插件改不动本轮真实状态），并且**异步 + 超时隔离**：`on_after_turn` 10s、
工具钩子 2s，超时只记警告、不阻塞回复。工具钩子的注入点是单向的——
`ToolRegistry.set_tool_observers(...)` 由 `backend/plugins/context.py` 调用，`tools/` 完全
不认识插件层，方向不会反过来。

**5.3 插件间 Service 依赖。** `ctx.provide(name, impl)` 登记服务、`ctx.service(name)` 取用；
`manifest.json` 的 `provides` / `requires` 声明静态依赖，加载顺序由
`backend/plugins/loader.py` 的 `_dependency_order` 按 `requires` 做 **Kahn 拓扑排序**
（同层按插件名升序），成环 / 依赖无人提供 / 提供方被禁用的插件在**不执行模块代码**的
前提下就被判为 `error`；卸载走**级联下线**（提供方下线后，依赖它的下游插件一并卸载，
只改内存状态、不写 `plugins.json`——用户并没有禁用它们），提供方恢复后自动重载恢复。
契约用例：`tests/test_plugin_services.py`。

**5.4 通用声明式面板槽位 `ctx.register_panel(...)`。** 插件只声明面板的 `kind`
（`kv` / `list` / `markdown`）与数据 provider，后端统一归一化并对 provider 施加 **3s 超时**
（超时不炸接口，只在面板里显示「渲染超时」），再经**显式 OpenAPI 路由**
`GET /api/plugins/panels`（全部声明）与 `GET /api/plugins/{name}/panels/{id}`（单块渲染）
暴露。前端 `PluginPanelView.vue`（92 行）按 kind 用组件渲染，**零 `v-html`**——插件给的
只是数据，不是可执行标记。契约用例：`tests/test_plugin_panels.py`。

设计契约只有一句：**谁注册的，就由谁清理**。少一个注册表，卸载就会漏一块能力
（上一版 system 提示钩子就是这么漏的）。v2/v3 契约用例：`tests/test_plugin_context_v3.py`。

### 5.5 11 个目录插件包（`plugins/*/`，单文件插件已清零）

每个包统一是 `manifest.json`（名称/版本/`config_schema`/`enabled_by_default` /
`provides`/`requires`）+ `plugin.py`（只做「注入 ctx + 注册工具/面板」）+ 私有实现模块。

| 包 | 职责与关键取舍 |
|---|---|
| `web_search` | `web_search` + `web_fetch` 收编为一个插件（共享同一份「能不能出网、怎么出网」的配置面）。搜索**只走 DeepSeek 官方通道**，两套协议分开解析：`tools`（`/v1/tools/search`，默认）与 `anthropic`（`/v1/messages` + `deepseek_web_search`），模式由 `api_mode` / `DEEPSEEK_SEARCH_MODE` / base_url 三条判据决定；`web_fetch` 带完整 SSRF 防线（逐跳复检、连接钉在已校验 IP 防 DNS 重绑定、不自动跟随重定向、2MB 上限） |
| `workspace` | dsh 范式：把原 `file_ops` / `file_edit` / `file_search` / `code_exec` 收成一个包，安全底座 `_common.py` 只有一份，执行面统一为一个 `run` 工具（shell / python 双模式），另有 6 个文件读写搜索工具 |
| `todo` | 只两个工具，不是六个：`todo_write(todos=[...])` **原子替换整清单** + `todo_read` 只读查询，清单本身就是真相源，不需要 id 往返；存储仍落 `ops_repo` 的 `tasks` 表（不换 `ctx.storage`）；`current` 面板是 5.4 的示范用法 |
| `subagent` | 子代理协作：派发 / 批量任务 |
| `skill` | 技能检索与加载（按 trigger 命中） |
| `desktop_awareness` | 原 `desktop_sensory_voice` **去 voice 收口**后的名字；旧名在 `plugins.json` 里的记录由 loader 的 `_RENAMED_PLUGINS` 读时归一（`desktop_sensory_voice → desktop_awareness`，不回写文件），插件同时点亮两个 capability id 保证 `has_capability` 老引用不失效；`config_schema` 刻意为空——开关权威是全局 `config.desktop_awareness`，不在插件里复制一份 |
| `system` | 本机系统操控；列在 `DEFAULT_DISABLED_PLUGINS` 里**出厂默认禁用**（用户要在面板里显式打开） |
| `cocreation_focus` | 日常陪伴态 ↔ 共创专注态的识别与切换：专注态收敛表达节奏，按 `focus_ttl_minutes` 超时自动回落；以 context provider 注入，不进 core，对外提供 `cocreation_focus` 状态服务 |
| `shared_lore` | 共同梗（暗号/称呼）/ 小约定 / 磨合避雷：轮后确定性提取 + `FactMutated` / `UserResetRequested` 联动清理，按触发词轻注入并注册 `lore_record`/`lore_forget` 与面板 |
| `cocreation_projects` | 共创项目档案与概念词典：目标/已拍板/已否决/待定设定与防跑偏计数，提供 `cocreation_projects` 只读服务、`project_manage`/`glossary_manage` 与面板 |
| `persona_cognition` | 交互认知与节奏：反讨好红队（日常闲聊/安抚抑制）、输入节奏自适应（共创专注期让位给 `cocreation_focus`）与「她眼中的你」认知面板 |

## 6. 对外契约：OpenAPI 100% 显式响应模型

`tests/arch/test_openapi_contract.py` 守三件事（跑一次 ~2 秒，纯静态）：

1. `/api/*` 每个返回 JSON 的操作，200 响应必须有**显式** schema（`$ref` 或带 items 的
   类型化数组）——否则前端只能看到 `{}`，等于后端对外宣称「我不知道我返回什么」；
2. `app.openapi()` 构建期**零**「Duplicate Operation ID」警告（重名会让代码生成器把两个
   接口合成一个，历史上插件通配路由踩过）；
3. `scripts/export_openapi.py` 离线导出的是合法 OpenAPI 3.x，且规模覆盖真实体量
   （兜底下限：100 条路径 / 105 个 `/api` 操作 / 90 条 `/api` 路径——定得比实测低一点，
   这样「路由被整片删掉」会红、正常增删不假红；**实测 108 条路径 / 117 个 `/api` 操作 /
   124 个总操作 / 122 个 schema**）。

前端的 `src/api/generated/{openapi.json,schema.d.ts}` 就来自这份导出：
`npm run gen:api` 重新生成，`src/api/client.ts` 只在其上做类型收窄，绝不另写一套 fetch。

## 7. 测试与验证

- **后端（原生极速 Pytest）**：`tests/` 下 **181 个 `test_*.py` / 937 个用例**。`pytest.ini` 已改成原生收集
  （`python_functions = test_* suite_*`、`asyncio_mode = auto`），脚本入口一律收进
  `if __name__ == "__main__":`，收集期零 DB / 零 feature-flag 副作用；`-n auto` 走
  xdist 并行，真实网络/真实模型用例显式 ignore。架构门禁单独一组：`tests/arch/`（**15 条**）。
- **前端单元**：`frontend/src/**/__tests__`，**40 个文件 / 226 个用例**（vitest + happy-dom）。
- **前端端到端**：`frontend/e2e/critical-paths.spec.ts`，**11 条**核心路径（Playwright）。
- **视觉/Token 门禁**：`frontend/src/styles/__tests__/designTokens.test.ts` 四类门（9 条断言）→ 见 8.2。
- **CI**：`.github/workflows/regression.yml` 在后端/测试/前端变更时自动跑，让「全绿」由
  机器产出，而不是靠记忆。

## 8. 前端结构

### 8.1 Pinia 3 Stores（状态层收敛）

| Store | 职责 |
|---|---|
| `stores/shell.ts` | 唯一活跃浮层 `activeDrawer`、侧栏、应用锁、全局 toast、**外观偏好**（按人格独立记忆） |
| `stores/persona.ts` | 当前人格、会话键、草稿、归档/重置/动效开关 |
| `stores/capabilities.ts` | 能力协商（功能开关 + 插件 `ui_capabilities`，缺省降级为简洁布局） |

`activeDrawer` 的取值只有 8 个：`memory` / `knowledge` / `agent` / `usage` / `settings` /
`persona` / `command` / `reset`——老陪伴模块的 `activity` / `diary` / `corner` / `dashboard` /
`tavern` 已随 Prune-2 一并删除，左栏核心导航收敛为 4 个入口（记忆与她 / 书架知识库 /
任务代理 / 命令台）。

`stores/piniaGuard.ts` 的 `hasAppPinia()` 是硬护栏：孤立单测（没注入 Pinia）与独立挂载
场景下，组件必须走安全默认值而不是抛错。

### 8.2 三层对称 CSS Token（10 套预设 × 亮暗 = 20 组合，WCAG AA）

```
styles/primitives.css  原子层：色阶 / 间距 / 圆角 / 字号 / z-index / 缓动
styles/themes.css      语义层：45 个语义 Token × 20 个组合，逐组合显式定义
styles/components.css  组件层：气泡 / 岛屿 Token + 历史孤儿变量兼容映射
styles/glass.css       工具类：.glass-rail / .glass-island / .glass-drawer / .glass-modal / .velvet-bubble
styles/panel-content.css    抽屉内容层（Slice 3.4）：.panel-tab 前缀，零裸色值
styles/settings-content.css 设置弹窗内容层（Slice 3.5）：.settings 前缀，零裸色值
```

`themes.css` 的约束：`--brand-solid` / `--text-on-brand` / `--text-primary` /
`--text-secondary` / `--text-muted` / `--surface-elevated` / `--surface-canvas` 必须是
6 位裸 hex——它们是 WCAG 对比度门禁的输入。

`designTokens.test.ts` 的四类门（9 条断言）：

1. `src` 下所有 `var(--*)` 引用都必须有定义（零未定义变量）；
2. 20 个组合的语义 Key 集合 **100% 对称且完整**（45 个），预设 ID 与 `themes.css` 逐一对应；
3. 全部 20 组合按 WCAG 2.1 相对亮度算法，品牌色/正文/次级/弱化文字 **≥ 4.5**；
4. 组件文件「行数上限 + `<style>` 零裸 `#hex` / `rgba()`」：`components/ui`（≤200）、
   `components/shell` + `App.vue`（≤280 / App ≤180）、`components/chat` 与三个对话入口、
   **`MemoryPanel` 及其 `components/memory/*` Tab 子组件**（Prune-2 后只剩这一个业务抽屉）、
   `SettingsPanel` 与 `components/settings/*`（≤280，壳 ≤180）。含样式表
   `panel-content.css` / `settings-content.css` 一起验——防止「把色值挪到别的文件」绕过门禁。

### 8.3 四层景深毛玻璃壳层

```
L1 WallpaperStage（全视口壁纸 + 遮罩 + 晕影，缺图降级为渐变网格）
L2 SessionGlassRail（左侧悬浮岛：人格卡 / 新建 / 4 个核心入口 / 历史归档 / 心情卡）
L3 ChatView + PersonaCornerWidget（对话舞台与右下角无边框立绘挂件）
L4 BaseDrawer / BaseModal（懒加载抽屉与弹窗）+ ModalHost（唯一浮层总机）
```

`ModalHost.vue` 是浮层总机：重型面板全部 `defineAsyncComponent` 懒加载，且只在
`activeDrawer` 命中时 `v-if` 挂载——**包括设置弹窗**（Slice 3.5 起去掉常驻挂载）。唯一
例外是 `PersonaSwitcher`（它的 `load()` 只听 `show` 的 false→true）。

### 8.4 巨石 SFC 拆解总表（Phase 3 全量 8 个，Prune-2 后仍在的是 6 个）

| 文件 | 拆前 | 现在 | 拆到哪 |
|---|---|---|---|
| `App.vue` | 1,017 | 161 | `components/shell/*` + `stores/*`（13 个 `xxxOpen` 布尔收敛成 `activeDrawer`） |
| `ChatView.vue` | 1,516 | 164 | `components/chat/*` + `composables/useChatSession`、`usePortraitState` |
| `MessageBubble.vue` | 668 | 192 | `chat/MessageExplainDrawer.vue` + `chat/MessageActions.vue` |
| `ChatInput.vue` | 449 | 187 | `composables/useChatInputMedia.ts`（图片/语音输入编排） |
| `MemoryPanel.vue` | 722 | 56 | `components/memory/**`（事实表 / 了解她 / 关系包） |
| `SettingsPanel.vue` | 1,128 | 92 | `components/settings/**`（模型 / 陪伴外观 / 数据安全 / 扩展 / 诊断 5 分类） |
| ~~`ActivityPanel.vue`~~ | ~~1,324~~ | — | Prune-2 已随「共处时光」整体删除（`components/activities/**` 一并移除） |
| ~~`CornerPanel.vue`~~ | ~~1,114~~ | — | Prune-2 已随「我们的角落」整体删除（`components/corner/**` 一并移除） |

共同套路：**壳只留 Tab 编排 + 懒挂载**，子组件按 Tab 各自拉自己的接口。这既压住了单
文件行数，也顺手消灭了「一点开面板就并发打 6 个接口」——设置页尤其明显：打开只拉
配置 / 备份 / 加密状态三件事，插件轮询只在「扩展」页签激活时存在（切走即 `clearInterval`）。

### 8.5 目录结构

```
frontend/src/
├── App.vue                 根壳：生命周期 / 全局快捷键 / 应用锁 / toast 通道
├── main.ts                 入口（Pinia + 样式表装配）
├── mini-main.ts / pet-main.ts   迷你速聊窗 / 桌宠独立入口
├── api/                    后端契约层（generated/ 来自 OpenAPI，其余每域一个文件，14 个）
├── stores/                 Pinia 3 stores + piniaGuard
├── themes/                 themeTypes（预设元数据）/ flavorPacks（界面微文案皮肤）
├── styles/                 三层 Token + 玻璃工具类 + 面板内容层 + Token 门禁
├── composables/            useChatSession / useChatInputMedia / useConfirmAction /
│                           useSettingsState / usePortraitState
├── components/
│   ├── shell/              WallpaperStage / SessionGlassRail / ModalHost / ResetAccountModal
│   ├── ui/                 原子组件库（BaseModal / BaseDrawer / BaseButton / BaseTabs /
│   │                       BaseSwitch / BaseBadge / BaseEmpty / CommandPalette）
│   ├── chat/               ChatMessageList / ChatSearchBar / ChatWelcomeHero /
│   │                       MessageExplainDrawer / MessageActions / PersonaCornerWidget
│   ├── settings/           ModelConfig / CompanionPrefs / AppearanceWorkshop /
│   │                       DataSecurity / ExtensionsPane（239 行）/ McpServers /
│   │                       Diagnostics(+AuditLog) / PluginConfigForm（199 行，
│   │                       `config_schema` 驱动的插件配置表单）/ PluginPanelView
│   │                       （92 行，按 kind 渲染插件面板，零 `v-html`）
│   ├── memory/             「记住的事」抽屉的 Tab 子组件（事实表 / 了解她 / 关系包）
│   └── …                   ChatView / MessageBubble / ChatInput / 各核心面板壳
├── state/                  visualState（与 /api/meta 的 visual_state 对齐）
└── utils/                  markdown / 图片 / 焦点管理 / TTS / STT / 通知
```

前端仍是**瘦客户端**：人格、记忆、关系、活动状态只在后端保存，前端不持有真相。
唯一「前端持有并持久化」的是外观偏好（主题/壁纸/遮罩/模糊/挂件/文案包），它按人格
存本机 `localStorage`，因为它是纯皮肤、不需要也不应该进数据库。

## 9. 如何自查（防止文档再次漂移）

```powershell
# 后端架构门禁（分层 DAG / 零 SCC / 零裸 db.conn / 薄门面 / OpenAPI 契约）
.\.venv\Scripts\python.exe -m pytest tests/arch -q

# 全量后端用例
.\.venv\Scripts\python.exe -m pytest tests/ -q      # pytest.ini 已开 -n auto

# 薄门面与薄入口的行数（对应 2 节的 185 / 260 上限）
(Get-Content backend\core\userdb.py).Count
(Get-Content backend\core\pipeline.py).Count

# 分层目录与仓储数量
(Get-ChildItem backend\repositories -Filter *_repo.py).Count   # 应为 9

# 对外契约规模（实测 108 路径 / 117 个 /api 操作 / 124 个总操作 / 122 个 schema）
$j = Get-Content frontend\src\api\generated\openapi.json -Raw | ConvertFrom-Json
$j.paths.PSObject.Properties.Name.Count

# 插件面：目录包数量（应 11）与单文件插件（应 0）
(Get-ChildItem plugins -Directory | ? Name -ne '__pycache__').Count  # 应为 11
(Get-ChildItem plugins -Filter *.py).Count  # 应为 0

# 前端单元用例与 Token 门禁
cd frontend; npm test

# 前端构建（vue-tsc --noEmit + vite build）
cd frontend; npm run build
```

## 10. 已知债务（写在这里，别假装没有）

1. **函数内导入水位不是 0**（全仓 579 / core 330）。SCC = 0 是硬约束，但存量函数内
   导入仍是「模块边界不够干净」的疤痕；新代码不许再加，只许往下削。
2. **端到端用例需要真实后端**，本机跑 `npm run test:e2e` 前要先起服务并准备隔离数据
   目录（`.tmp/e2e-datadir`）；单测（`npm test`）不覆盖它。
3. **「强模型」这类多端点路由还没有后端字段**：设置页只渲染 `/api/config` 真实支持的
   字段，不凭空造一个存不下去的下拉框——要加就得先有接口。
4. `ConfirmPanel.vue`（136 行 → `confirm-panel.css`）、`MiniChat.vue`（153 行 → `mini-chat.css`）、
   `SessionList.vue`（163 行 + `components/session/*.vue` → `session-list.css`）以及
   `KnowledgePanel.vue`（247 行 → `panel-content.css`）已完成样式迁移与拆瘦并受 Token 门禁守护。
5. **端到端 11 条只在有真实后端的机器上跑过才算数**：`npm test` 与 `npm run build` 全绿
   只说明单测与类型/构建通过，不代表 E2E 通过。
