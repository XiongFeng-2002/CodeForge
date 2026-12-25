# 设计说明

系统采用 supervisor + worker 的编排模式：

- supervisor 负责意图路由与任务拆分；
- build worker 负责按设计实现功能；
- assistant worker 负责知识库检索与举证；
- 索引任务通过消息队列异步执行，失败自动重试并落审计。
