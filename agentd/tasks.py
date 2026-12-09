"""把仓库里的 `tasks/*.md` 当成任务投递箱。

为什么用 git 当队列、而不是 GitHub Issue API：这台服务器到 `github.com:443`
是 000 不通，只有 22 端口的 SSH 可达。发布任务、传回结果都走同一条已验证的
通路，整条链路不依赖任何 HTTPS 外网。

安全边界：任务文件只能描述"要什么"，不能指定"跑什么命令"。测试命令来自配置
（`AGENTD_WORKER_TEST_CMD`），否则一个任务文件就等于一张任意执行门票。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# 任务正文里写 `参考文件：agentd/textutil.py` 时，worker 会把该文件内容带进提示词。
_REFERENCE_RE = re.compile(r"^参考文件\s*[：:]\s*(?P<paths>.+)$", re.MULTILINE)
_REFERENCE_SPLIT = re.compile(r"[,，、;；\s]+")


@dataclass(slots=True)
class Task:
    id: str
    title: str
    body: str
    source: str
    references: list[str] = field(default_factory=list)


def parse_task(text: str, *, task_id: str = "", source: str = "") -> Task:
    """第一段非空内容若是 `#` 标题就当标题，其余全部是要求。"""
    lines = text.splitlines()
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1

    title = ""
    if index < len(lines) and lines[index].lstrip().startswith("#"):
        title = lines[index].lstrip().lstrip("#").strip()
        index += 1

    body = "\n".join(lines[index:]).strip()
    if not title:
        first = body.splitlines()[0] if body else (source or task_id)
        title = first.strip()[:80]
    return Task(
        id=task_id or source,
        title=title,
        body=body or title,
        source=source,
        references=_parse_references(text),
    )


def _parse_references(text: str) -> list[str]:
    refs: list[str] = []
    for match in _REFERENCE_RE.finditer(text):
        for item in _REFERENCE_SPLIT.split(match.group("paths")):
            item = item.strip().strip("`").strip()
            if item and item not in refs:
                refs.append(item)
    return refs


def discover_tasks(tasks_dir: Path) -> list[Task]:
    """按文件名排序返回所有任务；目录不存在就是没有任务，不算错误。"""
    if not tasks_dir.is_dir():
        return []

    tasks: list[Task] = []
    for path in sorted(tasks_dir.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            log.warning("读不了任务文件 %s：%s", path, exc)
            continue
        tasks.append(parse_task(text, task_id=path.stem, source=str(path)))
    return tasks


@dataclass
class TaskState:
    """任务处理记录：哪个任务落在哪个分支、成功还是失败。

    放在仓库外面（默认与 SQLite 同目录），否则每次落盘都会弄脏工作区，
    而 worker 启动时要求工作区干净。
    """

    path: Path
    _records: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)

    def load(self) -> None:
        self._records = {}
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("状态文件损坏，按空状态处理：%s（%s）", self.path, exc)
            return
        if isinstance(data, dict):
            self._records = {k: v for k, v in data.items() if isinstance(v, dict)}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        payload = json.dumps(self._records, ensure_ascii=False, indent=2)
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(self.path)

    def record(self, task_id: str, status: str, **extra: Any) -> None:
        self._records[task_id] = {"status": status, **extra}

    def status(self, task_id: str) -> str | None:
        record = self._records.get(task_id)
        return record.get("status") if record else None

    def is_handled(self, task_id: str) -> bool:
        """done / failed 都不再自动重试。

        失败要重跑，就把状态文件里那一条删掉 —— 让"重试"是人的显式决定，
        而不是每轮轮询都重新烧一次 token。
        """
        return self.status(task_id) in {"done", "failed"}
