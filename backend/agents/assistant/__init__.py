"""Assistant Worker：知识库建设 + 对用户问题检索举证（承接 Codebase RAG，只读）。

核心是检索与证据判定（Hybrid Retrieval + 多信号 + 证据充分性重试），保持轻量过程式
实现，外层以单节点子图满足 AgentSpec 契约；将来需要多步工具调用时再升级为图。
"""
