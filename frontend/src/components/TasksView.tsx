import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { Task } from "../types";

export default function TasksView() {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [error, setError] = useState("");

  const refresh = useCallback(() => {
    api
      .listTasks()
      .then(setTasks)
      .catch((exc: Error) => setError(exc.message));
  }, []);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, 2000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  return (
    <div className="panel">
      {error && <div className="error">{error}</div>}
      {tasks.length === 0 && <div className="status">还没有任务。</div>}
      {tasks.map((task) => (
        <div className="list-item" key={task.id}>
          <span className="badge">{task.status}</span>{" "}
          <strong>{task.type}</strong>{" "}
          <span className="status">{task.id}</span>
          <div className="status">
            {String((task.request as { message?: string }).message ?? "")}
          </div>
        </div>
      ))}
    </div>
  );
}
