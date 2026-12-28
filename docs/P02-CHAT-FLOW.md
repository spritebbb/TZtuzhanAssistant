# 菟菚 4.0 · P0.2 对话调用时序

> 本文保留修复前的调用顺序。下文复现窗口 1、2 已完成本地修复，见[重试和重新生成隔离验收](./P02-RETRY-LOCAL-VERIFY.md)。窗口 3 的跨库恢复仍待验证。

2026-12-28 · 本地工作区，含 HEAD `49252597b251` 之后未提交的 F10 改动。按[路线图 §3.4](./菟菚4.0-数字生命设计纲领与技术路线.md#L145)静态核对主聊天窗口的非临时文字对话。未运行应用或故障实验。

**同一条已保存的用户消息可以复用轮次。** 如果客户端重新提交普通发送请求，后端仍会追加用户行。即使两次带着同一个 `request_id`，也没有在写入前据此去重。

## 普通发送

| 顺序 | 调用与写入 |
| --- | --- |
| 1 · 发出 | [send → runBotStream](../frontend/src/composables/useChatSession.ts#L298) 先显示用户气泡和回复占位，每次开流新建请求 UUID，再由 [streamChat](../frontend/src/api/chat.ts#L38) 向 `/api/chat` 发送表单。 |
| 2 · 保存输入 | [api_chat](../backend/api/chat.py#L127) 生成服务端时间戳，先把用户行提交到 [sessions.db](../backend/session/store.py#L178)。[SSE 开流](../backend/api/chat.py#L302)后启动后台任务，按请求 UUID 登记取消入口。 |
| 3 · 认领轮次 | [后台任务](../backend/api/chat.py#L184) 传入人格用户、会话和时间戳。[process](../backend/core/pipeline.py#L149) 取得用户锁。[编排器](../backend/orchestration/turn_orchestrator.py#L61) 先通知轮次开始、运行输入插件，再由 [claim](../backend/core/session_turns.py#L36) 找到唯一会话行，创建或复用 `bot.db` 的用户消息和轮次映射。 |
| 4 · 生成前 | [预处理](../backend/orchestration/turn_preprocessor.py#L198) 命中已有映射时提前返回，跳过输入侧记账。首次正常发言在回复前就会更新好感、启动感知、登记[学习候选](../backend/core/turn_effects.py#L159)。休息门控可提前结束。 |
| 5 · 生成和采纳 | [组装上下文 → 生成 → 提交](../backend/orchestration/turn_orchestrator.py#L93)。生成可经过[工具循环](../backend/orchestration/generation_runner.py#L94)。[提交器](../backend/orchestration/post_turn_committer.py#L320) 在认知库事务内登记采纳、保存回复和两条长期副本、关联来源。仅首次采纳继续安排实时事实提取、发布 `TurnCommitted` 和派发轮后插件。 |
| 6 · 保存展示结果 | `process` 返回时释放用户锁。[接口层](../backend/api/chat.py#L215) 再检查重置代次，把非空回复另写入 `sessions.db`，随后将完成帧入队。两库之间没有共同事务。 |

## 重新生成、断流与取消

- [重新生成](../frontend/src/composables/useChatSession.ts#L496)先请求截掉末条回复。[截断入口](../backend/api/sessions.py#L89) 取得用户锁，[先清理认知库中的关联副本](../backend/core/session_turns.py#L96)，[再删除会话行](../backend/session/store.py#L241)。原用户行及其采纳状态保留。前端另开请求，后端[读取末条用户消息并检查 60 秒限流](../backend/api/chat.py#L102)。已有采纳时可替换回复，跳过首次采纳后的学习和通知。输入插件和生成阶段仍会再执行。
- [断流](../backend/api/chat.py#L344)时后台任务继续。点击[停止](../frontend/src/composables/useChatSession.ts#L464)会另发取消请求并中断前端读取。服务端[按请求号取消任务](../backend/api/chat.py#L352)，[取消、超时和异常分支](../backend/api/chat.py#L232)可能保存提示或片段。仅凭气泡无法判断是否已采纳。

## 路线图的四类标识

| 标识 | 当前对应关系与缺口 |
| --- | --- |
| `message_id` | 会话行和认知库消息各自编号。[用户消息事件](../backend/foundation/events.py#L55)使用认知库编号。普通发送未携带跨重试稳定的原始发言编号。 |
| `turn_id` | 用认知库用户消息 ID。按人格保存[会话行号和时间戳组成的键](../backend/core/session_turns.py#L21)，值含消息 ID 与采纳标志。此路径只映射一条用户行。 |
| `attempt_id` | 一次开流可能触发多次模型调用。[用量日志](../backend/repositories/ops_repo.py#L442)记录通道、模型、用量和时间，未关联轮次及每次调用的尝试编号。 |
| `event_id` | [关系事件](../backend/core/relationship_events.py#L128)有来源和局部去重。[TurnCommitted](../backend/foundation/events.py#L65)只含用户、轮次和提交时间，单凭它不能确认每次工具动作是否已执行。 |

## 待复现的三个窗口

| 优先顺序 | 用合成数据验证 | 判定依据 |
| --- | --- | --- |
| 1 | 第一次重新生成成功后，在 60 秒内再次点击，令第二次请求返回 429 | 拒绝发生在截断之后。重开检查上一条有效回复及其来源关联是否仍可用。 |
| 2 | 普通发送已保存但客户端没收到结果，用相同请求号重放。另做两次主动发送相同文本的对照 | 重放应只有一条用户输入、一次有效采纳。主动发送两次应保留两条。 |
| 3 | 认知库提交后、会话回复写入前暂停，分别模拟截断和进程中断 | 重开后两库应能对账，已截断回复不得回流。[现有锁测试](../tests/test_session_truncate.py#L190)只验证持锁时截断会等待，未覆盖释放锁后的写入。 |
