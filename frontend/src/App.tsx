import { useState } from "react";
import { getUser, setUser } from "./api";
import ChatView from "./components/ChatView";
import MemoryView from "./components/MemoryView";
import ReposView from "./components/ReposView";
import TasksView from "./components/TasksView";

type Tab = "chat" | "repos" | "tasks" | "memory";

export default function App() {
  const [user, setLocalUser] = useState(getUser());
  const [tab, setTab] = useState<Tab>("chat");

  const changeUser = (value: string) => {
    setUser(value);
    setLocalUser(getUser());
  };

  return (
    <div className="app">
      <header className="topbar">
        <strong>CodeForge</strong>
        <nav>
          <button
            className={tab === "chat" ? "active" : ""}
            onClick={() => setTab("chat")}
          >
            对话
          </button>
          <button
            className={tab === "repos" ? "active" : ""}
            onClick={() => setTab("repos")}
          >
            仓库
          </button>
          <button
            className={tab === "tasks" ? "active" : ""}
            onClick={() => setTab("tasks")}
          >
            任务
          </button>
          <button
            className={tab === "memory" ? "active" : ""}
            onClick={() => setTab("memory")}
          >
            记忆
          </button>
        </nav>
        <label className="user-switch">
          用户
          <input
            value={user}
            onChange={(event) => changeUser(event.target.value)}
          />
        </label>
      </header>
      <main className="content">
        {tab === "chat" && <ChatView />}
        {tab === "repos" && <ReposView />}
        {tab === "tasks" && <TasksView />}
        {tab === "memory" && <MemoryView />}
      </main>
    </div>
  );
}
