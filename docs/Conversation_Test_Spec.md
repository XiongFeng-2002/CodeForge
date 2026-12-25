# 会话层测试规格（Conversation Test Spec）

> 目的：从用户视角定义会话层的验收场景，驱动会话粒度设计与后续实现 / 评测。
> 用法：每个用例对应一个可断言的测试；断言点包括路由目标、任务粒度、上下文引用、
> 是否 resume、交付行为。

## 被测的会话粒度模型

- 一个用户消息 = 一个 Task（Conversation 是容器，负责多轮连续性）；
- 交付交互 = 同一 Task 的 resume（WAITING_HUMAN → RUNNING），不是新任务；
- 增量修改 / 衍生任务 / 无关新话题 = 新 Task；修改类任务带 `referenced_task_id`；
- 会话上下文（最近轮次摘要 + 引用关系 + 用户画像）注入新任务 request；
- 所有实体按 `user_id` 隔离，跨用户访问必须被拒绝。

## 测试用例

| # | 场景 | 用户输入 | 期望行为 | 关键断言 |
|---|------|----------|----------|----------|
| 1 | 完整新任务 | 帮我设计一个应用，自动捕获我本地的天气，每两小时推送一下最新的天气预报 | 新建 Conversation；Task#1 type=BUILD；走 build→verify→交付交互 | 路由 build；Task 挂 conversation_id；交付请求出现 |
| 2 | 增量修改 | 对了，在输出的开头加上日期 | 新 Task，type=BUILD，`referenced_task_id=Task#1`，复用其工作区，改完重新验证 | referenced_task_id 正确；复用同一工作区 |
| 3 | 增量修改（明确指代） | 把天气应用的推送频率改成每小时 | 同 2 | 同上 |
| 4 | 衍生任务 | 再做一个股票版的，逻辑一样 | 新 Task，type=BUILD，引用 Task#1 的设计/实现摘要做变体 | 上下文携带 Task#1 摘要 |
| 5 | 无关新任务 | 我想知道最新的 agent 技术 | 新 Task，type=ASSISTANT，不带项目上下文 | 路由 assistant；无 referenced_task_id |
| 6 | 产物提问 | 这个应用怎么用？ | 新 Task，type=ASSISTANT，带 Task#1 的说明书/实现上下文 | 路由 assistant；上下文含项目说明 |
| 7 | 交付回复（挂起时） | 打包成 zip 发给我 | 同一 Task resume，执行 web 打包 | 不新建 Task；任务状态 RUNNING→SUCCESS；产出压缩包 |
| 8 | 交付回复（挂起时） | 放到 D:/myapps/weather | 同一 Task resume，本地项目复制到指定路径 | 不新建 Task；产物出现在目标路径 |
| 9 | 按需调试 | 天气推送一直失败，帮我查根因 | 新 Task，启用 Debug（按需），引用 Task#1 | 路由 debug（按需）；referenced_task_id=Task#1 |
| 10 | 取消/改主意 | 算了，不要推送功能了，改成手动触发 | 新 Task，type=BUILD，修改范围（删除推送模块） | 路由 build；referenced_task_id=Task#1 |
| 11 | 指代消解 | 它怎么部署？ | 解析"它"=Task#1 产物；新 Task，ASSISTANT 带项目上下文 | 上下文含 Task#1 信息 |
| 12 | 跨会话记忆 | 第一轮："我习惯用 FastAPI 和 SQLite"；后面："就用我常用的技术栈" | 从 user profile 记忆检索技术栈偏好，用于 Build 选型 | 生成物使用 FastAPI + SQLite |
| 13 | 用户隔离 | 用户 B 访问用户 A 的会话 / 任务 / SSE | 拒绝（404/403），数据不泄露 | 跨 user_id 查询返回空/错误 |

## 与实现里程碑的对应

- 用例 1、2、3、5、13 → 会话层（Conversation + Task 字段 + 多轮 API + 隔离）
- 用例 4、6、10、11 → 会话级意图分类 + 指代消解（上下文注入）
- 用例 7、8 → 交付交互（WAITING_HUMAN + resume + 本地复制 / web 打包）
- 用例 9 → Debug 按需启用
- 用例 12 → 用户画像记忆检索

## 验收原则

用例以"用户能感知的行为"为准：路由结果、任务粒度（新 Task vs resume）、上下文是否带对、
产物是否到达用户指定位置。不把内部实现细节（如具体哪个节点）当验收标准。
