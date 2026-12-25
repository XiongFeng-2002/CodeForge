# Docker 与执行沙箱：链路、依赖与边界

> 用途：面试深挖（"你们的隔离验证具体是怎么跑起来的"）+ 后续扩展的现状基线。
> 更新：2026-09-14。本文只描述**当前实现**，扩展计划见
> [BUILD_MATURITY.md](BUILD_MATURITY.md) 的 BM-3 / BM-4。

## 0. 先分清两条 Docker 链路

被问"你们怎么用 Docker"时，第一件事是把两层分开——混在一起答，后面必崩。

| | A 层：平台编排 | B 层：执行沙箱 |
|---|---|---|
| 配置文件 | `docker-compose.yml` | `infra/sandbox/Dockerfile` |
| 镜像 | postgres / qdrant / rabbitmq / redis / 后端自建镜像 | `codeforge-sandbox:latest` |
| 解决什么 | "CodeForge 这个产品怎么跑起来" | "被验证的代码在哪儿跑" |
| 生命周期 | 常驻服务（按 profile 启停） | 一次性容器，跑完即销毁 |
| 谁触发 | 开发者 / 部署脚本 | Verify 节点的工具调用 |

面试官问"隔离验证"，问的是 B 层。A 层只是它的运行环境。

## 1. B 层链路：谁触发、怎么触发

```
BUILD 任务 → supervisor 路由 → plan（产出 SPEC.md）→ build（生成代码到工作区）
  → verify 子图
      ├─ smoke 节点：python -m py_compile + 入口导入（权威信号）
      └─ probe 节点：LLM 生成 pytest 用例并执行（仅报告，不判死）
```

两个节点都不直接起进程，而是走工具层：

```
verify 节点
  → registry.invoke("run_command", root=工作区, argv=[...])
      → run_command 校验（builtin_tools.py）
      → sandbox.run(root, argv, timeout)
```

`run_command` 的三层校验（[builtin_tools.py](../backend/tools/builtin_tools.py)）：

1. 必须已注入沙箱后端，否则抛 `RuntimeError`；
2. `argv[0]` 必须是 `python` / `python3`；
3. 命令前缀必须在白名单里——**只有三条**：
   `python -m py_compile`、`python -m pytest`、`python -c`。

也就是说，模型即使被 prompt 注入说服，想跑 `rm` / `curl` / `pip install`，在工具层
就被拒，根本到不了沙箱。沙箱实例在服务启动时创建一次、常驻复用
（`backend/api/app.py` 的 `create_sandbox(...)`），通过依赖注入交给各 worker。

权限侧另有一层：`PermissionPolicy` 按 agent 身份给权限集合——assistant 只读、
plan 读+写、build 只写、**verify 写+执行**（`backend/harness/permissions/policy.py`）。
write_file 只在授权根目录内落盘、自动建父目录、拒绝越界与符号链接目标。

## 2. 沙箱怎么执行：两种后端

接口只有一个：`Sandbox.run(workspace, args, timeout)`（`backend/sandbox/base.py`）。

### 2.1 DockerSandbox（`SANDBOX_MODE=docker`）

用 docker-py 起一个**一次性容器**——注意措辞：不是"在容器里起一个进程"，而是
**容器的主进程就是那条命令**（`python -m pytest`），跑完退出、容器销毁。

| 参数 | 值 | 说明 |
|---|---|---|
| image | `codeforge-sandbox:latest` | 只装了 pytest 的最小镜像 |
| working_dir | `/workspace` | 容器内工作目录 |
| volumes | 任务工作区 → `/workspace`（rw） | 只挂载这一个目录 |
| labels | `codeforge.sandbox=true` | 供孤儿回收识别 |
| mem_limit | 512m | 默认值，可配 |
| nano_cpus | 1.0 核 | 默认值，可配 |
| network_disabled | true | 默认**禁网** |
| timeout | 60s | 超时 `kill` + `remove`，返回码 124（区别于普通失败） |

生命周期：detach 创建 → 每 0.2s 轮询状态 → 退出后取 `ExitCode` 与日志 →
`remove(force=True)`。日志截断保留最后 4000 字符。任何异常路径都会尽力清理容器。

崩溃残留由 `cleanup_orphans()` 兜底：服务启动时按 `codeforge.sandbox` 标签列出所有
容器并 kill + remove（`app.py` 的 startup 段），避免上次崩溃留下的容器长期占资源。

### 2.2 LocalSandbox（必须显式选择）

`subprocess.run(argv, cwd=workspace, timeout=...)`，把 `argv[0]` 的 "python" 换成
当前进程的解释器 `sys.executable`——**跑在本地 venv 里，没有额外隔离**。

它只用于没有 Docker 的开发/测试环境，且**必须显式设置**（`SANDBOX_MODE=local`）；
选中时工厂会打 warning，其验证结果不得作为隔离验证证据。

### 2.3 工厂与预检（不静默降级）

`create_sandbox(mode, ...)`：**默认 mode 是 docker**（`backend/config.py`、
`.env.example`、工厂默认参数三处一致），且 `mode=docker` 时不做静默降级：

1. 先 `docker info` 探活（5s 超时）；不可用即抛 `SandboxUnavailableError`，提示
   "请启动 Docker，或显式设置 SANDBOX_MODE=local（结果不作为隔离证据）"；
2. 再校验 `SANDBOX_IMAGE` 是否存在；缺失即抛错并给出构建命令
   （`docker build -t codeforge-sandbox:latest infra/sandbox`）。

该约定 2026-09-15 落地：此前"daemon 不可用自动回退 local"会让验证**静默**失去隔离、
而报告仍显示通过，等于制造了不可信的验证证据。当前沙箱状态可在 `/healthz` 的
`sandbox` 字段与 `/metrics` 的 `codeforge_sandbox_isolated` 指标上查到。

## 3. 依赖怎么统一管理

一句话：**依赖在镜像构建期预装，运行期不装任何东西。**

```
infra/sandbox/Dockerfile
FROM python:3.12-slim
RUN pip install --no-cache-dir pytest
WORKDIR /workspace
```

构建：`docker build -t codeforge-sandbox:latest infra/sandbox`。

为什么这么做：容器禁网，运行期 `pip install` 连不上源；即便放开网络，每次验证都装
依赖既慢又不稳定，还引入供应链风险。所以**镜像 tag 就是依赖版本的锚点**，要加依赖
就改 Dockerfile 重新构建。

代价（要主动说）：镜像里只有 pytest，与被测项目声明的依赖无关。我们生成的产物基本
是标准库 + pytest，所以最小镜像够用；**一旦产物 import 第三方库，`import main`
这一步就会失败**，进而走 Build 有限修复（修不了依赖，只能改写实现或用标准库），
三轮耗尽后按 DEGRADED 交付。

## 4. 两种部署形态与 DinD 取舍

| 形态 | 后端跑在哪 | SANDBOX_MODE | 隔离边界 |
|---|---|---|---|
| 本机开发 | 宿主机 venv | `docker`（**默认**，不可用即报错） | 一次性容器 |
| 本机开发（无 Docker） | 宿主机 venv | 显式 `local` | 无隔离（标为"未隔离"） |
| 全容器部署（compose app profile） | backend 容器内 | **`local`**（当前唯一例外） | backend 容器本身 |

`docker-compose.yml` 里 backend 显式设置 `SANDBOX_MODE: "local"`，注释已写明原因。
这是**当前唯一保留的例外**——Docker-in-Docker：容器里没有 docker daemon，
要跑就得挂 `/var/run/docker.sock`（等于把宿主机 root 交出去）或起 privileged dind
（慢、存储嵌套、安全差）。我们的取舍是**隔离由最外层容器提供**。

## 5. 现在验证到什么深度

| 层级 | 内容 | 现状 |
|---|---|---|
| L0 烟测 | **递归** `py_compile` 全部 `.py`（跳过缓存/依赖目录）+ 入口模块导入 | ✅ 已实现（2026-09-14 修正递归与入口识别），是**唯一权威信号** |
| L1 仓库自带测试 | 跑仓库自己的 `tests/` 并作为通过条件 | ❌ 未实现（probe 会跑到，但不判死） |
| L2 依赖装配 | 按仓库依赖声明装依赖 | ❌ 未实现 |
| L2 服务装配 | 起 pg / redis 等依赖服务 | ❌ 未实现 |
| L3 黑盒 E2E | 起应用打真实接口 | ❌ 未实现 |

入口识别规则（2026-09-14 起）：`pyproject.toml` 的 `[project.scripts]` → 常见命名
`main.py / app.py / cli.py / run.py / server.py / __main__.py`（含 `src/` 布局）→
唯一顶层 `.py` 兜底；都识别不到时跳过导入步骤（不算失败）。

仍然存在的边界（被追问时直接讲）：

1. 无依赖装配、无服务容器、禁网——需要外部依赖或服务的产物验不了；
2. 递归扫描不做语法树级检查，`py_compile` 只保证语法与可编译性。

**"加一个登录模块"这类任务在当前实现下会怎样**：子目录布局已经能正确编译与识别入口
（2026-09-14 修复），但入口导入会因为缺 fastapi / sqlalchemy / passlib 等库而失败；
修复轮次无法解决依赖问题，最终 DEGRADED 交付。这不是 bug，是定位边界——我们的验证
目标是"能不能跑起来"，不是"能不能在完整环境里跑通"。

## 6. 服务依赖：现状与企业做法

现状：沙箱容器只挂任务工作区、禁网、不接任何数据库或消息队列。验证目标产物是
"能不能独立跑起来"。

企业里的四种做法（被问"如果产物要连数据库怎么办"时展开）：

1. **临时服务容器 + 共享网络**：验证前用 compose / testcontainers 起依赖服务实例，
   沙箱容器接入同一 user-defined network，用服务名做 DNS，跑完销毁；配套迁移与种子
   数据钩子（否则空库测不了登录流程）；
2. **CI 原生服务容器**：GitHub Actions `services:` / GitLab CI `services:`，本质相同；
3. **DinD 或挂 docker socket**：让容器内能起兄弟容器。代价是安全边界被打破，
   我们刻意没走；
4. **依赖预热镜像**：把项目依赖在构建期装进镜像（tag 带依赖哈希），运行期零安装。

我们的升级路径：依赖装配（BM-3）→ 服务容器与 fixture（BM-4），见
[BUILD_MATURITY.md](BUILD_MATURITY.md)。真正要放开网络时，正确做法是**只允许同一
network 内通信、不给出网出口**，而不是简单把 `network_disabled` 关掉。

## 7. 本地怎么验证这条链路

```powershell
# 1. 构建沙箱镜像（只装 pytest）
docker build -t codeforge-sandbox:latest infra/sandbox

# 2. 用 docker 模式起后端（本机跑，不要走 compose 的 app profile）
#    .env: SANDBOX_MODE=docker

# 3. 发一个 BUILD 任务，然后在任务事件里看 verify_smoke 的 sandbox 字段
#    值应为 "docker"；local 模式则显示 "local"
```

`verify_smoke` 事件里带 `sandbox` 字段（`sandbox_backend()` 按类名判定
docker / local），这是判断"这次验证到底跑在哪儿"的直接证据。

## 8. 面试问答速查

| 追问 | 一句话答案 |
|---|---|
| 沙箱在哪儿跑？ | 宿主机后端→一次性容器；容器化部署→backend 容器内子进程（隔离靠容器） |
| 是起进程还是起容器？ | 起容器，容器主进程就是那条命令，跑完即销毁 |
| 依赖从哪来？ | 镜像构建期预装（只有 pytest），运行期禁网零安装；tag 即依赖锚点 |
| 谁能执行命令？ | 白名单三条：`py_compile` / `pytest` / `python -c`，且必须 python 开头 |
| 怎么防止跑飞？ | 512MB / 1 核 / 60s 超时 kill / 禁网 / 用完 remove |
| 崩溃残留怎么办？ | 打 `codeforge.sandbox` 标签，服务启动时按标签回收 |
| 需要 pg、redis 怎么办？ | 现在不支持；企业做法是临时服务容器 + 共享网络 + fixture |
| 为什么不用 DinD？ | 要么挂 socket 交出 root，要么 privileged，代价大于收益 |
| 验证可信到什么程度？ | 只信"能跑起来"（L0 真实工具链信号）；行为对不对靠契约与人工确认 |
| 多文件产物支持吗？ | 支持：递归编译全部 `.py` + 多命名入口识别（pyproject scripts / main / app / cli / run / server / `__main__`，含 `src/`）；仍不支持第三方依赖与服务 |

## 9. 相关文档

- 产品/交互设计：[CodeForge_Design.md](CodeForge_Design.md)
- 验证哲学与信号分层：[Interview_QA.md](Interview_QA.md)（Q7 / Q28）
- 模块级任务与验证分层扩展：[BUILD_MATURITY.md](BUILD_MATURITY.md)
- 队列与死信：[BROKER_INTEGRATION.md](BROKER_INTEGRATION.md)
