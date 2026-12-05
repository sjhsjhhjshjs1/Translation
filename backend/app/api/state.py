"""进程内共享状态：前端最后一次填写的领域（供默认复用）。"""
import logging

log = logging.getLogger(__name__)


class State:
    def __init__(self) -> None:
        self.last_domain: str = ""

    def set_domain(self, domain: str) -> None:
        self.last_domain = domain or ""


STATE = State()
