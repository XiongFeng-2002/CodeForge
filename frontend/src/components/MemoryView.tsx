import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { MemoryEntry } from "../types";

const KIND_LABELS: Record<MemoryEntry["kind"], string> = {
  task: "事件",
  profile: "画像",
  session_digest: "会话摘要",
};

export default function MemoryView() {
  const [entries, setEntries] = useState<MemoryEntry[]>([]);
  const [kind, setKind] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  const refresh = useCallback(() => {
    api
      .listMemory(kind || undefined)
      .then(setEntries)
      .catch((exc: Error) => setMessage(exc.message));
  }, [kind]);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, 3000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const remove = async (entry: MemoryEntry) => {
    if (
      !window.confirm(
        `删除这条${KIND_LABELS[entry.kind]}记忆？\n${entry.topic || entry.title}`,
      )
    ) {
      return;
    }
    setBusy(true);
    setMessage("");
    try {
      await api.deleteMemory(entry.id);
      refresh();
      setMessage("已删除");
    } catch (exc) {
      setMessage(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <div className="panel">
        <div className="row">
          <select value={kind} onChange={(event) => setKind(event.target.value)}>
            <option value="">全部</option>
            <option value="profile">画像</option>
            <option value="task">事件</option>
            <option value="session_digest">会话摘要</option>
          </select>
          <span className="status">记忆由系统自动沉淀；可查看与删除。</span>
        </div>
        {message && <div className="status">{message}</div>}
      </div>
      <div className="panel">
        {entries.length === 0 && <div className="status">暂无记忆。</div>}
        {entries.map((entry) => (
          <div className="list-item" key={entry.id}>
            <span className="badge">{KIND_LABELS[entry.kind]}</span>{" "}
            <strong>{entry.topic || entry.title}</strong>{" "}
            <span className="status">
              v{entry.version}
              {entry.source ? ` · ${entry.source}` : ""}
            </span>
            <div className="status">{entry.content}</div>
            <button
              disabled={busy}
              onClick={() => void remove(entry)}
              style={{ marginTop: 6 }}
            >
              删除
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
