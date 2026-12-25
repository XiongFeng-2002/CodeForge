"""企业化 P0：真实代码 query 集（金标分层）。

语料 = backend_knowledge（真实 backend/config.py + knowledge/ 快照），
query 模拟真实开发者问法：不依赖精确文件名，多数用中文功能/行为描述，
刻意混入易混淆模块（text_chunker vs structural_chunker、factory vs api、
chroma vs qdrant）作干扰，逼近真实检索难度。

分层口径：
- L1 功能定位：这个能力/实现在哪（偏"找代码"）；
- L2 行为机制：某机制怎么做、边界与失败怎么处理（偏"读代码"）；
- L3 配置与切换：开关/供应商/存储后端在何处、怎么改；
- L4 链路与任务：跨模块编排、幂等、恢复、隔离、失败策略；
- L5 模糊口语：不带术语的大白话问法（模拟不熟悉内部命名的使用者）。

金标标注为 rel_paths（可含多个直接证据文件，任一命中即算检索到）；
所有任务 real_only=True：语义 query 在 mock 向量下无意义，只进真实标定。
"""

from __future__ import annotations

from backend.evaluation.tasks import EvalTask, TaskCategory

CORPUS = "backend_knowledge"


ENTERPRISE_TASKS: list[EvalTask] = [
    # ---------- L1 功能定位（找实现） ----------
    EvalTask(
        id="e2e_loc_supported_suffixes",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L1 定位：源文件扩展名白名单定义处（scanner.py）",
        message=(
            "想给知识库增加对新文件格式的支持，比如以后想索引 .go 源码，"
            "应该在哪个文件里维护允许入库的扩展名列表？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/ingestion/scanner.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_loc_python_structural_chunking",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L1 定位：Python AST 结构切块（structural_chunker.py；干扰 text_chunker.py）",
        message=(
            "python 代码在做切块时想按代码结构拆，比如一个类一块、一个函数一块，"
            "而不是简单按行数硬切。这个结构拆分的逻辑写在哪？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/chunking/structural_chunker.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_loc_hybrid_fusion",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L1 定位：稠密+关键词 RRF 融合实现（hybrid.py）",
        message=(
            "检索时语义相似和关键词命中各出一份候选结果，两边要做合并排序。"
            "负责把这两份合到一起的那段逻辑（不是单独某一侧的召回）在哪个文件？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/retrieval/hybrid.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_loc_rerank_provider_call",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L1 定位：重排对线上服务的 HTTP 调用实现（rerank/api.py；干扰 factory.py）",
        message=(
            "候选结果最后会再过一遍精排，真正向外部服务发请求、把返回分数"
            "处理成排序结果的代码在哪个文件里？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/retrieval/rerank/api.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_loc_tokenizer",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L1 定位：中英文统一分词实现（analyzer.py）",
        message=(
            "同一个分词器既要拆英文标识符又要处理中文，拆出来的词才能跟倒排"
            "索引对上，这套分析逻辑放在哪个模块？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/retrieval/analyzer.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    # ---------- L2 行为机制（怎么做/边界/兜底） ----------
    EvalTask(
        id="e2e_mech_change_detection",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L2 机制：git 拉取式变更检测 vs 全量指纹扫描（git_diff.py）",
        message=(
            "仓库里的文件改动之后，系统怎么知道这次变了哪些文件？"
            "是老老实实把整个目录重新扫一遍，还是有更取巧的办法先缩小范围？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/indexing/git_diff.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_mech_chunk_reuse",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L2 机制：块级复用——块身份如何稳定、未变块如何跳过 embedding（engine.py + service.py）",
        message=(
            "一个文件里只改了一小段，重新索引时其它没动的代码块能直接复用旧向量吗？"
            "系统怎么认出‘内容没变’的块，保证能对上号？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/indexing/engine.py",
                "backend/knowledge/service.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_mech_dense_fallback",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L2 机制：向量通道故障降级到关键词（service.py）",
        message=(
            "向量数据库万一连不上或查询报错，用户提问是不是就直接失败了？"
            "检索链路上有没有给这种情况留后路？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/service.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_mech_embedding_batch",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L2 机制：embedding 单批上限与分批处理（openai_compatible.py）",
        message=(
            "一次要向量化几百条文本，线上 embedding 接口不可能一口气全传。"
            "代码里单批最多带多少条、多出来的怎么一批批处理？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/embedding/openai_compatible.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_mech_rerank_batch",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L2 机制：rerank 候选分批与全局截断避免漏优（rerank/api.py）",
        message=(
            "精排的候选段落特别多时，接口单次请求放不下。"
            "如果每批各自截断，会不会漏掉更优的候选？代码里怎么处理这个边界？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/retrieval/rerank/api.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_mech_markdown_fence",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L2 机制：markdown 代码围栏内空行保护（structural_chunker.py）",
        message=(
            "markdown 文档里嵌着代码块，代码中间恰好有空行时，按空行切块"
            "会不会把这段代码拦腰切断？有没有对这种场景做保护？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/chunking/structural_chunker.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    # ---------- L3 配置与切换 ----------
    EvalTask(
        id="e2e_cfg_unified_config",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L3 配置：统一配置入口与环境变量前缀（config.py）",
        message=(
            "embedding 模型名、精排开关、向量库类型这些运行参数是在哪个文件"
            "统一读取的？想通过环境变量覆盖的话，前缀规则是什么？"
        ),
        expected={
            "rel_paths": [
                "backend/config.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_cfg_embedding_switch",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L3 配置：embedding 供应商装配切换点（embedding/factory.py）",
        message=(
            "现在默认用的是本地假 embedding 实现，想切到真实在线模型服务时，"
            "由哪个文件决定该返回哪种实现？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/embedding/factory.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_cfg_rerank_toggle",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L3 配置：精排开关定义位置（config.py）",
        message=(
            "想临时把精排那一步关掉，让检索结果直接按融合后的分数排序，"
            "配置里应该动哪个开关？"
        ),
        expected={
            "rel_paths": [
                "backend/config.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_cfg_vector_store_impls",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L3 定位：两套向量库适配器实现文件（chroma_store.py + qdrant_store.py）",
        message=(
            "向量数据存储现在有本地文件版和独立服务版两套后端，"
            "这两套适配实现分别写在哪个文件里？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/indexing/chroma_store.py",
                "backend/knowledge/indexing/qdrant_store.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_cfg_keyword_schema",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L3 机制：BM25 关键词库表结构（keyword.py）",
        message=(
            "关键词倒排索引也是落盘存储的。它内部大概用了几张表、每张表存什么，"
            "比如原文放在哪、词项到块的倒排放在哪？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/indexing/keyword.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    # ---------- L4 链路与任务 ----------
    EvalTask(
        id="e2e_flow_dedup_submit",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L4 链路：索引任务提交幂等防重（job_store.py + service.py）",
        message=(
            "同一个仓库的索引任务还在排队或正在跑的时候，又有人触发了一次索引，"
            "系统会重复执行吗？是靠什么机制拦住的？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/job_store.py",
                "backend/knowledge/service.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_flow_stale_recovery",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L4 链路：worker 崩溃后 RUNNING 任务租约过期恢复（service.py + job.py）",
        message=(
            "索引任务执行到一半进程挂了，数据库里的任务会一直卡在运行中吗？"
            "重启之后有没有机制把它捞回来重新排队？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/service.py",
                "backend/knowledge/job.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_flow_cancel_on_delete",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L4 链路：仓库删除联动取消未完成任务（service.py）",
        message=(
            "把仓库整个删掉的时候，之前排在队列里或正在跑的索引任务会怎样？"
            "会不会还在继续白跑？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/service.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_flow_transient_retry",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L4 链路：瞬时失败识别与指数退避重试（service.py）",
        message=(
            "embedding 或上游接口偶尔超时、偶尔返回 5xx，索引任务会立刻判失败吗？"
            "系统能不能识别出这类临时故障，等一等再重试？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/service.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_flow_tenant_isolation",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L4 链路：用户/仓库数据隔离设计（repo.py + service.py）",
        message=(
            "多个用户都注册了自己的代码库，A 用户的索引和检索数据会不会被 B 用户"
            "看到？这套隔离是靠什么保证的？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/repo.py",
                "backend/knowledge/service.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    # ---------- L5 模糊口语（大白话问法） ----------
    EvalTask(
        id="e2e_vague_ignored_dirs",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L5 口语：依赖/缓存等无关目录不应入库（scanner.py）",
        message=(
            "我放进去的项目文件夹里有一大堆依赖包、缓存目录和编译产物，"
            "它们是不是也会被一股脑收进知识库？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/ingestion/scanner.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_vague_why_not_ready",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description=(
            "L5 口语：注册后为何不能立即提问——状态机定义 repo.py + "
            "后台索引编排 service.py"
        ),
        message=(
            "我刚刚把代码库登记好就急着提问，系统却说还没准备好让我等一会儿。"
            "这中间到底在做什么？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/repo.py",
                "backend/knowledge/service.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_vague_overlap_chunks",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L5 口语：超长切块的衔接/重叠处理（text_chunker.py）",
        message=(
            "有个函数特别长，入库切块时会不会被切得七零八落？块和块之间是"
            "硬生生断开的，还是留了一点衔接避免丢了上下文？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/chunking/text_chunker.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_vague_deleted_file_cleanup",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description=(
            "L5 口语：删除文件后旧索引清理——编排 service.py + 清单维护 manifest.py"
        ),
        message=(
            "我把仓库里某个源文件删掉了，它对应的旧记录和那些切出来的小段"
            "是不是还留在索引清单里？清理这块逻辑在哪？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/indexing/manifest.py",
                "backend/knowledge/service.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
    EvalTask(
        id="e2e_vague_single_file_failure",
        category=TaskCategory.ASSISTANT_RETRIEVAL,
        description="L5 口语：单文件解析失败不拖垮整仓（service.py）",
        message=(
            "仓库里如果有一个文件格式坏了、切块的时候报错，整个仓库的索引"
            "是不是就跟着全失败了？"
        ),
        expected={
            "rel_paths": [
                "backend/knowledge/service.py",
            ]
        },
        corpus=CORPUS,
        real_only=True,
    ),
]


__all__ = ["CORPUS", "ENTERPRISE_TASKS"]
