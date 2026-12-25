"""多智能体编排骨架：supervisor 分派任务给 worker。"""


class Supervisor:
    """负责理解用户意图、拆分任务并委派给子 agent。"""

    def __init__(self) -> None:
        self.workers: dict[str, object] = {}

    def register(self, name: str, worker: object) -> None:
        self.workers[name] = worker
