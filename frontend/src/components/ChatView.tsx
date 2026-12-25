import { useEffect, useRef, useState } from "react";
import { api, subscribeTask } from "../api";
import type { Conversation, Repo, Task } from "../types";

interface ChatItem {
  kind: "user" | "task";
  text: string;
  task?: Task;
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const ACTIVE_CONVERSATION_KEY = "codeforge_active_conversation";

function statusClass(status: string) {
  return `badge ${status === "READY" ? "ready" : status === "INDEXING" ? "indexing" : status === "FAILED" ? "failed" : ""}`;
}

export default function ChatView() {
  const [repos, setRepos] = useState<Repo[]>([]);
  const [repoPath, setRepoPath] = useState("");
  const [message, setMessage] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [sessions, setSessions] = useState<Conversation[]>([]);
  const [titleDraft, setTitleDraft] = useState("");
  const [items, setItems] = useState<ChatItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [tokenTexts, setTokenTexts] = useState<Record<string, string>>({});
  const [activity, setActivity] = useState<{
    taskId: string;
    agent: string;
    startedAt: number;
  } | null>(null);
  const [, setTick] = useState(0);
  const streams = useRef<AbortController[]>([]);
  const messagesRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!activity) return;
    const timer = setInterval(() => setTick((value) => value + 1), 1000);
    return () => clearInterval(timer);
  }, [activity]);

  useEffect(() => {
    return () => {
      streams.current.forEach((controller) => controller.abort());
    };
  }, []);

  useEffect(() => {
    const container = messagesRef.current;
    if (container) {
      container.scrollTop = container.scrollHeight;
    }
  }, [items, tokenTexts]);

  const waitForTask = (taskId: string): Promise<Task> =>
    new Promise<Task>((resolve, reject) => {
      const controller = subscribeTask(taskId, {
        onEvent: (event) => {
          if (event.type === "agent_started") {
            const agent = String((event.payload as { agent?: string }).agent ?? "");
            setActivity({ taskId, agent, startedAt: Date.now() });
          }
          if (event.type === "assistant_token") {
            const delta = String(
              (event.payload as { delta?: string }).delta ?? "",
            );
            if (delta) {
              setTokenTexts((previous) => ({
                ...previous,
                [taskId]: (previous[taskId] ?? "") + delta,
              }));
            }
          }
          if (
            event.type === "task_completed" ||
            event.type === "task_failed" ||
            event.type === "task_waiting_human"
          ) {
            setActivity((previous) =>
              previous?.taskId === taskId ? null : previous,
            );
            controller.abort();
            void sleep(250).then(async () => {
              try {
                resolve(await api.getTask(taskId));
              } catch (exc) {
                reject(exc instanceof Error ? exc : new Error(String(exc)));
              }
            });
          }
        },
        onError: (exc) => reject(exc),
      });
      streams.current.push(controller);
    });

  const refreshSessions = async () => {
    try {
      setSessions(await api.listConversations());
    } catch {
      // 会话列表失败不阻塞主流程
    }
  };

  const loadConversation = async (conversationIdValue: string) => {
    try {
      const detail = await api.getConversation(conversationIdValue);
      setRepoPath(detail.conversation.repo_path ?? "");
      setTitleDraft(detail.conversation.title ?? "");
      localStorage.setItem(ACTIVE_CONVERSATION_KEY, conversationIdValue);
      const tasks = (detail.tasks ?? [])
        .filter((task) => task.type === "BUILD" || task.type === "ASSISTANT")
        .sort((a, b) => a.updated_at - b.updated_at);
      // 长时间未访问的会话：打开时自动沉淀长期记忆（静默，不打扰用户）
      const lastTask = tasks[tasks.length - 1];
      if (
        lastTask &&
        Date.now() / 1000 - lastTask.updated_at > 5 * 60
      ) {
        void api.digestConversation(conversationIdValue).catch(() => undefined);
      }
      const restored: ChatItem[] = [];
      for (const task of tasks) {
        restored.push({ kind: "user", text: String(task.request.message ?? "") });
        restored.push({ kind: "task", text: "", task });
      }
      setItems(restored);
      setTokenTexts({});
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  };

  const resetStreams = () => {
    streams.current.forEach((controller) => controller.abort());
    streams.current = [];
  };

  const startNewChat = () => {
    if (busy) {
      setError("任务执行中，请等待完成后再新建会话");
      return;
    }
    const ending = conversationId;
    resetStreams();
    setConversationId(null);
    setItems([]);
    setTokenTexts({});
    setTitleDraft("");
    setActivity(null);
    setError("");
    localStorage.removeItem(ACTIVE_CONVERSATION_KEY);
    if (ending) {
      // 结束当前会话窗口时沉淀长期记忆（不归档、不隐藏历史）
      void api
        .digestConversation(ending)
        .then(() => refreshSessions())
        .catch(() => undefined);
    }
  };

  const openSession = async (conversationIdValue: string) => {
    if (busy) {
      setError("任务执行中，请等待完成后再切换会话");
      return;
    }
    resetStreams();
    setConversationId(conversationIdValue);
    setItems([]);
    setTokenTexts({});
    setActivity(null);
    await loadConversation(conversationIdValue);
  };

  const commitTitle = async () => {
    if (!conversationId || busy) return;
    const title = titleDraft.trim();
    if (!title) return;
    try {
      await api.renameConversation(conversationId, title.slice(0, 80));
      await refreshSessions();
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  };

  const changeRepo = async (next: string) => {
    if (busy) {
      setError("任务执行中，请等待完成后再切换仓库");
      return;
    }
    setRepoPath(next);
    if (conversationId) {
      try {
        await api.updateConversationBinding(
          conversationId,
          next || null,
        );
        await refreshSessions();
      } catch (exc) {
        setError(exc instanceof Error ? exc.message : String(exc));
      }
    }
  };

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        for (const key of Object.keys(localStorage)) {
          if (key.startsWith("codeforge_conv_")) {
            localStorage.removeItem(key);
          }
        }
        const [rows, list] = await Promise.all([
          api.listRepos(),
          api.listConversations(),
        ]);
        if (cancelled) return;
        setRepos(rows);
        setSessions(list);
        const stored = localStorage.getItem(ACTIVE_CONVERSATION_KEY);
        const target = stored
          ? list.find((session) => session.id === stored)
          : undefined;
        if (target) {
          await loadConversation(target.id);
        } else {
          localStorage.removeItem(ACTIVE_CONVERSATION_KEY);
          if (rows.length > 0) {
            setRepoPath(rows[0].repo_path);
          }
        }
      } catch (exc) {
        if (!cancelled) {
          setError(exc instanceof Error ? exc.message : String(exc));
        }
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const patchTask = (task: Task) => {
    setItems((previous) =>
      previous.map((item) =>
        item.task?.id === task.id ? { ...item, task } : item,
      ),
    );
  };

  const send = async () => {
    const text = message.trim();
    if (!text || busy) return;
    setError("");
    setBusy(true);
    setItems((previous) => [...previous, { kind: "user", text }]);
    setMessage("");
    try {
      let conversation = conversationId;
      if (!conversation) {
        conversation = (await api.createConversation(repoPath || undefined)).id;
        setConversationId(conversation);
        localStorage.setItem(ACTIVE_CONVERSATION_KEY, conversation);
        setTitleDraft(text.slice(0, 40));
      }
      const task = await api.sendMessage(conversation, text, repoPath || undefined);
      setItems((previous) => [...previous, { kind: "task", text, task }]);
      const finalTask = await waitForTask(task.id);
      patchTask(finalTask);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
      void refreshSessions();
    }
  };

  const resume = async (task: Task, mode: string, targetPath?: string) => {
    setBusy(true);
    try {
      const reply: Record<string, unknown> =
        mode === "path" && targetPath ? { mode, target_path: targetPath } : { mode };
      const resumed = await api.resumeTask(task.id, reply);
      patchTask(resumed);
      // SSE 偶发错过终态：轮询兜底，保证界面不卡在"无响应"
      for (let attempt = 0; attempt < 90; attempt += 1) {
        await sleep(800);
        const latest = await api.getTask(task.id);
        patchTask(latest);
        if (latest.status === "SUCCESS" || latest.status === "FAILED") {
          break;
        }
      }
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  };

  const visibleSessions = sessions.filter(
    (session) => (session.repo_path ?? "") === repoPath,
  );

  return (
    <div className="chat-layout">
      <aside className="chat-sidebar">
        <button
          className="primary new-chat"
          disabled={busy}
          onClick={startNewChat}
        >
          ＋ 新会话
        </button>
        <div className="sidebar-block">
          <div className="sidebar-title">关联仓库</div>
          <select
            value={repoPath}
            onChange={(event) => {
              void changeRepo(event.target.value);
            }}
            title="切换仓库只更新当前会话绑定，不会清空聊天"
          >
            <option value="">不关联仓库</option>
            {repos.map((repo) => (
              <option key={repo.id} value={repo.repo_path}>
                {repo.name}（{repo.status}）
              </option>
            ))}
          </select>
          <div className="status">切换仓库只更新当前会话绑定，历史保留</div>
        </div>
        <div className="sidebar-block">
          <div className="sidebar-title">会话</div>
          <div className="session-list">
            {visibleSessions.length === 0 && (
              <div className="status">当前仓库暂无历史会话</div>
            )}
            {visibleSessions.map((session) => {
              const label = session.title
                ? session.title
                : (session.preview || "（空会话）");
              return (
                <button
                  key={session.id}
                  className={`session-item ${
                    conversationId === session.id ? "active" : ""
                  }`}
                  disabled={busy}
                  onClick={() => void openSession(session.id)}
                  title={label}
                >
                  <span className="session-title">{label}</span>
                  <span className="status">
                    {new Date(
                      (session.updated_at ?? session.created_at) * 1000,
                    ).toLocaleString()}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
        {conversationId && (
          <div className="sidebar-block">
            <div className="sidebar-title">当前会话</div>
            <input
              value={titleDraft}
              onChange={(event) => setTitleDraft(event.target.value)}
              onBlur={() => void commitTitle()}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  (event.target as HTMLInputElement).blur();
                }
              }}
              placeholder="会话标题（自动取首条消息）"
            />
          </div>
        )}
      </aside>

      <main className="chat-main">
        <div className="chat-messages panel" ref={messagesRef}>
          {items.length === 0 && (
            <div className="status">
              还没有消息。在左侧选择仓库后提问，即可看到带证据的回答。
            </div>
          )}
          {items.map((item, index) =>
            item.kind === "user" ? (
              <div key={index} className="chat-turn user">
                <div className="bubble user">{item.text}</div>
              </div>
            ) : (
              <div key={index} className="chat-turn assistant">
                <TaskCard
                  task={item.task!}
                  onResume={resume}
                  tokenText={tokenTexts[item.task!.id] ?? ""}
                />
              </div>
            ),
          )}
        </div>
        <div className="chat-composer panel">
          <div className="chat-input">
            <textarea
              value={message}
              placeholder="例如：介绍一下这个仓库的 retry 函数 / 帮我实现一个天气提醒脚本"
              onChange={(event) => setMessage(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
                  void send();
                }
              }}
            />
            <button
              className="primary"
              disabled={busy}
              onClick={() => void send()}
            >
              发送
            </button>
          </div>
          {error && <div className="error">{error}</div>}
          {activity && (
            <div className="status activity">
              ⏳ 正在执行 {activity.agent}… 已{" "}
              {Math.max(0, Math.round((Date.now() - activity.startedAt) / 1000))}{" "}
              秒
            </div>
          )}
        </div>
      </main>
    </div>
  );
}

function TaskCard({
  task,
  onResume,
  tokenText,
}: {
  task: Task;
  onResume: (task: Task, mode: string, targetPath?: string) => void;
  tokenText?: string;
}) {
  const result = task.result;
  const hasStreamed = Boolean(tokenText);
  const finished = task.status === "SUCCESS" || task.status === "FAILED";
  const duration =
    finished && task.updated_at > task.created_at
      ? (task.updated_at - task.created_at).toFixed(1)
      : null;
  return (
    <details className="task-card" open>
      <summary title="收起/展开回答">
        <span className={statusClass(task.status)}>{task.status}</span>{" "}
        <span className="status">
          {task.type} · {result?.agent ?? "…"}
          {finished && duration ? ` · 耗时 ${duration}s` : ""}
        </span>
        {task.status === "RUNNING" && <span className="status">执行中…</span>}
      </summary>
      <div className="task-body">
        {task.error && <div className="error">{task.error}</div>}
        {result?.report && result.report.passed === false && (
          <div className="alert">
            基础检查未通过（语法/导入问题），产物已尽力交付——请运行验证，或查看下方详情。
            {result.report.smoke?.output && (
              <details className="report-detail">
                <summary>查看基础检查详情</summary>
                <pre>{result.report.smoke.output}</pre>
              </details>
            )}
          </div>
        )}
        {result?.report &&
          result.report.passed === true &&
          result.report.probe_passed === false && (
            <div className="warn">
              基础检查已通过；自动生成的行为测试有部分未通过——该测试可能误报
              （如状态顺序陷阱），请运行产物确认；确认是产物问题再告诉我。
              {result.report.probe?.execution?.output && (
                <details className="report-detail">
                  <summary>查看探测详情</summary>
                  <pre>{result.report.probe.execution.output}</pre>
                </details>
              )}
            </div>
          )}
        {hasStreamed ? (
          <div>{tokenText}</div>
        ) : (
          result?.answer && <div>{result.answer}</div>
        )}
        {(result?.evidence ?? []).map((evidence, index) => (
          <div className="evidence" key={index}>
            <code>
              {evidence.rel_path}:{evidence.start_line}-{evidence.end_line}
            </code>
          </div>
        ))}
        {(result?.memory ?? []).length > 0 && (
          <details className="memory">
            <summary>历史记忆（{(result?.memory ?? []).length} 条，折叠）</summary>
            {(result?.memory ?? []).map((memory, index) => (
              <div key={index}>
                <code>[{memory.kind}]</code> {memory.title}
              </div>
            ))}
          </details>
        )}
        {(result?.files ?? []).length > 0 && (
          <div className="status">产物：{result!.files!.join(", ")}</div>
        )}
        {task.status === "WAITING_HUMAN" && (
          <DeliveryPanel task={task} onResume={onResume} />
        )}
        {task.status === "SUCCESS" && result?.delivery?.mode === "package" && (
          <button
            onClick={() => {
              void api.downloadDeliverable(task.id);
            }}
          >
            下载 {task.id}.zip
          </button>
        )}
        {task.status === "SUCCESS" && result?.delivery?.mode === "path" && (
          <div className="status">交付路径：{result.delivery.path}</div>
        )}
      </div>
    </details>
  );
}

interface DeliveryPreview {
  files?: string[];
  previews?: { path?: string; lines?: number; head?: string }[];
  verification?: { passed?: boolean; probe_passed?: boolean | null };
}

function deliveryPreview(task: Task): DeliveryPreview | null {
  const event = [...task.events]
    .reverse()
    .find((item) => item.type === "task_waiting_human");
  if (!event) return null;
  const preview = (event.payload as { preview?: DeliveryPreview }).preview;
  return preview ?? null;
}

function DeliveryPanel({
  task,
  onResume,
}: {
  task: Task;
  onResume: (task: Task, mode: string, targetPath?: string) => void;
}) {
  const [pathInput, setPathInput] = useState("");
  const preview = deliveryPreview(task);
  const verification = preview?.verification;
  return (
    <div className="delivery">
      {preview && (
        <>
          <div className="status">
            产物文件：{(preview.files ?? []).join(", ") || "（空）"}
          </div>
          {verification && (
            <div className="status">
              基础检查：{verification.passed ? "通过" : "未通过"}
              {verification.probe_passed === false && " · 行为探测未通过（仅供参考）"}
            </div>
          )}
          {(preview.previews ?? []).map((item) => (
            <details key={item.path} className="preview">
              <summary>
                {item.path}（{item.lines} 行）
              </summary>
              <pre>{item.head}</pre>
            </details>
          ))}
        </>
      )}
      <div className="row" style={{ marginTop: 8 }}>
        <button className="primary" onClick={() => onResume(task, "package")}>
          打包 zip 交付
        </button>
        <input
          value={pathInput}
          placeholder="或输入目标路径后复制交付"
          onChange={(event) => setPathInput(event.target.value)}
        />
        <button
          disabled={!pathInput.trim()}
          onClick={() => onResume(task, "path", pathInput.trim())}
        >
          复制到该路径
        </button>
        <button onClick={() => onResume(task, "skip")}>不交付（清理临时目录）</button>
      </div>
    </div>
  );
}
