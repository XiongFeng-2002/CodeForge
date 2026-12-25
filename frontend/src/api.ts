import type { Conversation, Repo, Task } from "./types";
import type { MemoryEntry } from "./types";

export interface SseEvent {
  type: string;
  payload: Record<string, unknown>;
  seq: number;
}

export interface SubscribeCallbacks {
  onEvent?: (event: SseEvent) => void;
  onClose?: () => void;
  onError?: (error: Error) => void;
}

let currentUser = localStorage.getItem("codeforge_user") || "anonymous";

export function setUser(user: string) {
  currentUser = user.trim() || "anonymous";
  localStorage.setItem("codeforge_user", currentUser);
}

export function getUser() {
  return currentUser;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {
    "X-User-Id": currentUser,
    ...(init?.body ? { "Content-Type": "application/json" } : {}),
  };
  const response = await fetch(`/api${path}`, { ...init, headers });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: string };
      detail = body.detail || detail;
    } catch {
      // 保留状态码提示
    }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

export const api = {
  listRepos: () => request<Repo[]>("/repos"),
  createRepo: (name: string | null, repo_path: string) =>
    request<Repo>("/repos", {
      method: "POST",
      body: JSON.stringify({ name, repo_path }),
    }),
  deleteRepo: async (id: string, archiveConversations = true) => {
    const url = `/api/repos/${id}?archive_conversations=${
      archiveConversations ? "true" : "false"
    }`;
    const response = await fetch(url, {
      method: "DELETE",
      headers: { "X-User-Id": currentUser },
    });
    if (!response.ok) {
      throw new Error(`取消关联失败 HTTP ${response.status}`);
    }
  },
  getRepo: (id: string) => request<Repo>(`/repos/${id}`),
  listTasks: () => request<Task[]>("/tasks"),
  getTask: (id: string) => request<Task>(`/tasks/${id}`),
  listMemory: (kind?: string) =>
    request<MemoryEntry[]>(`/memory${kind ? `?kind=${kind}` : ""}`),
  deleteMemory: async (id: string) => {
    const response = await fetch(`/api/memory/${id}`, {
      method: "DELETE",
      headers: { "X-User-Id": currentUser },
    });
    if (!response.ok) {
      throw new Error(`删除记忆失败 HTTP ${response.status}`);
    }
  },
  listConversations: () => request<Conversation[]>("/conversations"),
  getConversation: (id: string) =>
    request<{ conversation: Conversation; tasks: Task[] }>(
      `/conversations/${id}`,
    ),
  renameConversation: (id: string, title: string) =>
    request<Conversation>(`/conversations/${id}/rename`, {
      method: "POST",
      body: JSON.stringify({ title }),
    }),
  updateConversationBinding: (id: string, repoPath?: string | null) =>
    request<Conversation>(`/conversations/${id}/binding`, {
      method: "POST",
      body: JSON.stringify({ repo_path: repoPath || null }),
    }),
  digestConversation: (id: string) =>
    request<{ conversation?: Conversation; status?: string }>(
      `/conversations/${id}/digest`,
      {
        method: "POST",
      },
    ),
  archiveConversation: (id: string) =>
    request<{ conversation: Conversation }>(`/conversations/${id}/archive`, {
      method: "POST",
    }),
  createConversation: (repoPath?: string) =>
    request<Conversation>("/conversations", {
      method: "POST",
      body: JSON.stringify({ repo_path: repoPath || null }),
    }),
  sendMessage: (conversationId: string, message: string, repoPath?: string) =>
    request<Task>(`/conversations/${conversationId}/messages`, {
      method: "POST",
      body: JSON.stringify({
        message,
        repo_path: repoPath || null,
      }),
    }),
  resumeTask: (taskId: string, reply: Record<string, unknown>) =>
    request<Task>(`/tasks/${taskId}/resume`, {
      method: "POST",
      body: JSON.stringify({ reply }),
    }),
  downloadDeliverable: async (taskId: string) => {
    const response = await fetch(`/api/tasks/${taskId}/deliverable`, {
      headers: { "X-User-Id": currentUser },
    });
    if (!response.ok) {
      throw new Error(`下载失败 HTTP ${response.status}`);
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `${taskId}.zip`;
    anchor.click();
    URL.revokeObjectURL(url);
  },
};

export function subscribeTask(
  taskId: string,
  callbacks: SubscribeCallbacks,
): AbortController {
  const controller = new AbortController();
  (async () => {
    const response = await fetch(`/api/tasks/${taskId}/events`, {
      headers: { "X-User-Id": currentUser },
      signal: controller.signal,
    });
    if (!response.ok || !response.body) {
      callbacks.onError?.(new Error(`事件流失败 HTTP ${response.status}`));
      return;
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let boundary = buffer.indexOf("\n\n");
        while (boundary >= 0) {
          const block = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          const dataLine = block
            .split("\n")
            .filter((line) => line.startsWith("data:"))
            .map((line) => line.slice(5).trim())
            .join("\n");
          if (dataLine) {
            try {
              callbacks.onEvent?.(JSON.parse(dataLine) as SseEvent);
            } catch {
              // 忽略无法解析的碎片
            }
          }
          boundary = buffer.indexOf("\n\n");
        }
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        callbacks.onError?.(error instanceof Error ? error : new Error(String(error)));
      }
    } finally {
      callbacks.onClose?.();
    }
  })();
  return controller;
}
