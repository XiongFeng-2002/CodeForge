import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { Repo } from "../types";

function repoClass(status: string) {
  return `badge ${status === "READY" ? "ready" : status === "INDEXING" ? "indexing" : status === "FAILED" ? "failed" : ""}`;
}

export default function ReposView() {
  const [repos, setRepos] = useState<Repo[]>([]);
  const [name, setName] = useState("");
  const [repoPath, setRepoPath] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(() => {
    api
      .listRepos()
      .then(setRepos)
      .catch((exc: Error) => setMessage(exc.message));
  }, []);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, 2000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const register = async () => {
    if (!repoPath.trim() || busy) return;
    setBusy(true);
    setMessage("");
    try {
      await api.createRepo(name.trim() || null, repoPath.trim());
      setName("");
      setRepoPath("");
      refresh();
      setMessage("注册成功，正在后台自动建索引…");
    } catch (exc) {
      setMessage(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  };

  const unlink = async (repo: Repo) => {
    if (
      !window.confirm(
        `确认取消关联仓库「${repo.name}」？\n将删除该仓库的索引，并归档绑定它的会话（历史仍保留）。`,
      )
    ) {
      return;
    }
    setBusy(true);
    setMessage("");
    try {
      await api.deleteRepo(repo.id);
      refresh();
      setMessage(`已取消关联 ${repo.name}`);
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
          <input
            placeholder="仓库名（可选）"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
          <input
            placeholder="本地仓库绝对路径，例如 D:/xxx"
            value={repoPath}
            style={{ flex: 1 }}
            onChange={(event) => setRepoPath(event.target.value)}
          />
          <button className="primary" disabled={busy} onClick={() => void register()}>
            注册
          </button>
        </div>
        {message && <div className="status">{message}</div>}
        <div className="status">注册后自动索引；READY 后即可在对话中选择该仓库提问。</div>
      </div>
      <div className="panel">
        {repos.length === 0 && <div className="status">还没有仓库。</div>}
        {repos.map((repo) => (
          <div className="list-item" key={repo.id}>
            <span className={repoClass(repo.status)}>{repo.status}</span>{" "}
            <strong>{repo.name}</strong>{" "}
            <span className="status">{repo.repo_path}</span>
            <div className="status">
              {repo.file_count} 个文件
              {repo.error ? ` · ${repo.error}` : ""}
            </div>
            <button
              disabled={busy}
              onClick={() => void unlink(repo)}
              style={{ marginTop: 6 }}
            >
              取消关联
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
