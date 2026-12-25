# RabbitMQ + Celery 真实容器联调清单

> 目标：验证“API 投递 → RabbitMQ → Celery worker → PG index_jobs → 索引完成”的
> 端到端链路与异常兜底（acks_late、重投、死信），而不是只看单元测试。

> 状态（2026-09）：第 4 节正常链路已在真实容器验证通过（job SUCCESS、
> 队列归零、仓库 READY、前端可检索）；异常演练 6.1/6.2（崩溃重投 +
> lease 恢复，演练 A/B）与 6.3 失败重试均已通过；DLX 未单独演练
> （业务失败不进入死信路径，属队列级保险，见 6.4）。

## 0. 前置

- Docker 可用，Postgres 容器可起；
- `.venv` 已安装 `queue` 组依赖（Celery）；
- 项目根目录执行命令，PowerShell。

## 1. 启动依赖容器

```powershell
docker compose up -d postgres
docker compose --profile queue up -d rabbitmq
docker compose ps
```

检查点：

- [ ] `postgres` 健康（compose healthcheck ok）；
- [ ] `rabbitmq` 运行中；
- [ ] 管理页可开：http://localhost:15672（guest/guest）。

## 2. 打开投递开关

编辑 `.env`：

```ini
KNOWLEDGE_BROKER_ENABLED=true
RABBITMQ_URL=amqp://guest:guest@localhost:5672/
DATABASE_URL=postgresql+psycopg://codeforge:codeforge@localhost:5432/codeforge
```

检查点：

- [ ] `.env` 未提交、密钥无变更；
- [ ] 重启后配置被读取（后端日志无 broker 报错）。

## 3. 启动依赖进程（三个终端）

终端 A（beat：单实例定时调度，启用自动恢复时必起）：

```powershell
python -m celery -A backend.jobs.celery_app beat -l info
```

终端 B（worker）：

```powershell
python -m celery -A backend.jobs.celery_app worker -l info
```

终端 C（API）：

```powershell
python -m backend.main
```

检查点：

- [ ] worker 日志出现 `ready`，注册任务含 `codeforge.index_repo`；
- [ ] beat 日志出现调度器就绪，每 30s 触发 `recover-stale-index-jobs`；
- [ ] API 启动无异常；
- [ ] RabbitMQ 管理页出现队列 `codeforge.index`（含 DLX 参数）与
  `codeforge.index.dlx`（Exchange：codeforge / codeforge.dlx）。

## 4. 正常链路验证

1. 前端（http://localhost:5173）仓库页注册一个小仓库（如 `demo_repo`）；
2. 观察各端状态。

检查点：

- [ ] API 日志出现索引请求，不再由请求线程执行（很快返回）；
- [ ] worker 日志出现 `codeforge.index_repo` 消费记录；
- [ ] PG `index_jobs` 表：新行 QUEUED → RUNNING → SUCCESS，attempts ≥ 1；
- [ ] `repos` 表状态 INDEXING → READY，`file_count` 更新；
- [ ] RabbitMQ `codeforge.index` 消息数归零（已 ack）；
- [ ] 前端可正常提问/检索（索引真实生效）。

查询 job 示例：

```sql
SELECT id, repo_id, status, attempts, error, started_at, finished_at
FROM index_jobs ORDER BY created_at DESC LIMIT 5;
```

## 5. 幂等与防重验证

检查点：

- [ ] 同一仓库 READY 后再次触发索引：不产生新的 QUEUED/RUNNING 任务
  （部分唯一约束 + 状态检查）；
- [ ] 手动向 worker 重复投递同一 job_id：`run_job` 认领守卫拒绝第二次执行。

## 6. 异常兜底验证

### 6.1 worker 崩溃 → 消息重投

1. 触发一个索引任务（注册新仓库）；
2. 任务 RUNNING 时直接 Ctrl+C / 强杀 worker；
3. 重启 worker。

检查点：

- [ ] 重启后同一条消息被重新消费（acks_late + 未 ack）；
- [ ] `run_job` 幂等认领：若已被执行则跳过，未被执行则完成；
- [ ] job 最终只有一个终态（SUCCESS/FAILED），无重复执行副作用。

### 6.2 启动恢复（服务重启）

1. 制造一个 lease 过期的 RUNNING job（等待超时或手动把 lease_until 改小）；
2. 重启 API。

检查点：

- [ ] `recover_stale_jobs` 把过期 RUNNING 重新入队为 QUEUED；
- [ ] worker 消费后正常完成。

### 6.3 失败重试

1. 让索引失败（如仓库目录不存在、embedding 服务不可用）；
2. 观察 worker 与队列。

检查点：

- [x] job attempts 递增，未超过上限前重试（2026-09 真实容器验证：401 → 1→2→3；
  注：L2 落地后 4xx 属永久失败，改为一次性 FAILED，不再空转重试）；
- [x] 超过 max_attempts 后 job 变 FAILED（同上，error 记录根因）。

### 6.4 死信（DLX）：配置与触发条件（未单独演练）

- 队列已声明 `x-dead-letter-exchange=codeforge.dlx`、
  `x-dead-letter-routing-key=dead`，并绑定 `codeforge.index.dlx` 死信队列
  （见 celery_app.py），属队列参数级保险。
- 触发条件（RabbitMQ）：消费者显式 reject/nack 且 requeue=false；消息 TTL
  到期；队列超过 x-max-length 挤出最老消息。
- 本项目业务失败被 PG 状态机消化（attempt 重试 → FAILED 终态），任务正常
  ack，不进入死信路径；死信仅兜底 worker 层未捕获异常 / 毒消息。如需人为
  验证：从管理页对一条 ready 消息执行 reject（requeue=false）或移动到
  codeforge.dlx，观察其落入 codeforge.index.dlx。

### 6.5 演练结论（2026-09）

- 6.1 与 6.2 合并为演练 A/B，已在真实容器验证通过：强杀 worker →
  broker 自动重投 → 认领守卫幂等跳过 → lease 过期后 `recover_stale_jobs`
  恢复为 QUEUED 并重新投递 → worker 真正执行。
- 恢复触发点已改造（2026-09，完成）：`recover_stale_jobs` 不再只依赖
  API 启动——Celery beat 每 30s 周期调度 `codeforge.recover_stale_jobs`
  （beat 单实例独立进程），worker 启动（worker_ready）时也兜底执行一次，
  API lifespan 保留作为部署兜底。恢复触发与请求进程生命周期解耦。
  真机验证（2026-09）：不重启 API，人工制造 lease 过期 RUNNING job，
  30s 内自动 QUEUED → 重投 → 终态，链路通过。
- 6.3 失败重试已在真实容器验证：embedding 401 → 内部 attempt 循环
  1→2→3 → job/repo 落 FAILED 终态，error 记录根因；消息正常 ack，
  队列归零。Celery 日志的 succeeded 是传输层成功（任务正常返回），
  业务成败的唯一真相源在 PG 状态机。
- DLX 说明：业务失败被 PG 状态机消化，不会触发死信；死信仅兜底
  worker 层未捕获异常 / 消息损坏等毒消息，属队列级保险，未单独演练。

### 6.6 失败处理分层（企业化改造方案，2026-09 讨论结论）

设计口径：消息只做投递信号，PG 是唯一真相源；失败按类型分层，避免
无意义重投与毒消息风暴。

- L1 业务失败（4xx / 确定失败）：PG attempts → FAILED 终态，任务正常
  ack，不重投。现状已实现并验证（见 6.3）。
- L2 瞬时失败（5xx / 超时 / 网络抖动）：与永久失败区分，做指数退避重试。
  已实现（service.py，2026-09）：4xx/未知错误立即 FAILED 不浪费 attempts；
  5xx/429/超时/网络错误按指数退避（基数可配，默认 1s，封顶 8s）重试至
  max_attempts。重试放在单次消费内，未用 Celery retry（重投时 job 已是
  RUNNING，幂等守卫会拒绝）。生产可再加 jitter 防惊群。
- L3 未预期异常（代码 bug / 配置坏 / service 构造失败）：任务入口整体
  兜底，异常先尝试落 PG FAILED 后正常返回（消息 ack、PG 留审计）；
  仅当 PG 本身不可用（连落库都失败）时 re-raise，交给 broker 重投等待
  恢复。已实现（tasks.py，2026-09）。
  说明：未采用 acks_on_failure_or_timeout=True——该配置会把基础设施
  故障（DB down）的消息也 ack 掉，任务将永久卡在 QUEUED 无人投递；
  保留默认 requeue 语义反而能在 PG 恢复后自愈。
- L4 死信队列：定位为 broker 层最后防御（人为 reject / 队列物理事件），
  正常业务不触发；已为 DLQ 配置 x-message-ttl=7 天（celery_app.py，
  2026-09），过期自动清理防无界积压（消息仅含 job_id，PG 为真相源，
  丢弃不损失审计）；DLQ 有 7 天保留期。
- 死信消费者（backend/jobs/dead_letter.py，2026-09，默认不启用）：
  企业形态——主 worker 只订阅 codeforge.index（task_queues 已收窄），
  DLQ 由独立进程 `python -m backend.jobs.dead_letter` 消费，不把死信
  当任务重跑；对照 PG 处置：消息不可解析/job 不存在 → orphan（告警日志
  归档）；job QUEUED → redeliver（重投回主队列）；RUNNING/终态 →
  archive（不动）。启动命令与验收步骤见 6.7。

### 6.7 死信消费者启动与验收

```powershell
# 终端 A：主 worker（只消费业务队列）
python -m celery -A backend.jobs.celery_app worker -l info -P solo

# 终端 B：死信消费者（可选启用）
python -m backend.jobs.dead_letter
```

验收（管理页 http://localhost:15672 → Queues → codeforge.index.dlx →
Publish message）：

1. 投一条引用不存在 job 的负载，如
   `{"task":"codeforge.index_repo","args":["nonexistent-job"]}`
   → 死信消费者日志出现 `action=orphan`，DLQ 归零（2026-09 真机通过）；
2. 投一条引用历史终态 job 的负载（如 CANCELLED/FAILED 的 job_id）
   → 日志出现 `action=archive`，DLQ 归零（2026-09 真机通过）；
3. redeliver 分支（job QUEUED → 重投）由单测覆盖，真机需要造 QUEUED
   现场，验收可跳过。

验收结论（2026-09）：orphan / archive 分支真机验证通过；保留代码、
停掉死信消费者进程即可（默认不启用），主 worker 行为不受影响。

## 7. 关闭与回滚

```powershell
# 回到线程池默认模式
把 .env 的 KNOWLEDGE_BROKER_ENABLED 改回 false，重启 API
docker compose --profile queue down
```

检查点：

- [ ] 关闭 broker 后 API 仍可用（走线程池）；
- [ ] 已存在的 `index_jobs` 历史保留，不阻塞后续索引。

## 8. 常见问题

- worker 连不上 RabbitMQ：确认 `RABBITMQ_URL`、容器在跑、5672 未被占用；
- 队列不存在：确认 worker 先启动过（队列由 worker 声明）；
- 消息堆积不消费：看 worker 日志与 `task_acks_late` 配置是否生效；
- API 与 worker 配置不一致（如不同 .env）：统一从项目根 .env 读取。
