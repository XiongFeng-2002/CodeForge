export interface Repo {
  id: string;
  user_id: string;
  name: string;
  repo_path: string;
  status: string;
  file_count: number;
  error: string | null;
  created_at: number;
  updated_at: number;
}

export interface TaskEvent {
  type: string;
  payload: Record<string, unknown>;
  seq: number;
}

export interface Evidence {
  chunk_id: string;
  rel_path: string;
  start_line: number;
  end_line: number;
  score?: number;
}

export interface MemoryItem {
  id: string;
  kind: string;
  topic?: string | null;
  title: string;
  content: string;
}

export interface DeliveryInfo {
  mode: string;
  path: string;
}

export interface TaskResult {
  agent?: string;
  answer?: string;
  grounded?: boolean;
  evidence?: Evidence[];
  memory?: MemoryItem[];
  files?: string[];
  workspace?: string;
  delivery?: DeliveryInfo;
  report?: {
    passed?: boolean;
    returncode?: number;
    cause?: string | null;
    degraded?: boolean;
    probe_passed?: boolean | null;
    smoke?: {
      returncode?: number;
      output?: string;
      timed_out?: boolean;
    };
    probe?: {
      test_files?: string[];
      execution?: {
        returncode?: number;
        output?: string;
        timed_out?: boolean;
      } | null;
    } | null;
  };
  [key: string]: unknown;
}

export interface Task {
  id: string;
  type: string;
  status: string;
  user_id: string;
  conversation_id: string | null;
  request: Record<string, unknown>;
  result: TaskResult | null;
  error: string | null;
  events: TaskEvent[];
  created_at: number;
  updated_at: number;
}

export interface Conversation {
  id: string;
  user_id: string;
  title: string | null;
  repo_path: string | null;
  archived_at: number | null;
  created_at: number;
  preview?: string | null;
  task_count?: number;
  updated_at?: number;
}

export interface MemoryEntry {
  id: string;
  owner: string;
  kind: "task" | "profile" | "session_digest";
  status: string;
  topic: string | null;
  title: string;
  content: string;
  source: string;
  scope_repo_id: string | null;
  scope_conversation_id: string | null;
  task_id: string | null;
  version: number;
  supersedes_id: string | null;
  created_at: number;
  updated_at: number;
}
