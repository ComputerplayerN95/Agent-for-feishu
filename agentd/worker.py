"""GitHub 任务 worker：拉任务 → 让模型写文件 → 跑自测 → 推送到结果分支。

一条链路：`git fetch` 拿到 `tasks/*.md` → 调 LLM 生成文件 → 自测 → 推到
`agent/<任务id>` 分支。发布和回收都走 git over SSH，不需要 HTTPS API。

三条安全边界（这是这块代码的重点，不是装饰）：

1. **任务文件不能指定命令**：它只说"要什么"，跑什么命令由配置决定。
2. **模型只能写仓库内的相对路径**：`.git` / `.env` / 私钥一律拒绝。
3. **worker 用独立克隆**：它会 `reset --hard`，所以启动前要求工作区干净。
"""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .tasks import Task, TaskState, discover_tasks

log = logging.getLogger(__name__)

FILE_BLOCK_RE = re.compile(
    r"<<<FILE:\s*(?P<path>[^>\n]+?)\s*>>>[ \t]*\n(?P<body>.*?)\n?<<<END>>>",
    re.DOTALL,
)
_PR_URL_RE = re.compile(r"https://\S+/pull/new/\S+")

# 不能出现在模型输出的文件路径里的名字：写完就等着被推上 GitHub。
_DENY_NAMES = {".git", ".env", "key.txt", "id_rsa", "id_ed25519", ".ssh"}

_MAX_REFERENCE_CHARS = 4000

_SYSTEM_PROMPT = "你是仓库里的编码助手。只输出带 FILE 标记的完整文件内容，不写解释。"

_OUTPUT_RULES = """\
输出格式（严格遵守，不要输出任何解释、标题或前后缀）：
<<<FILE: 相对路径>>>
文件的完整内容
<<<END>>>

规则：
- 路径必须是仓库内的相对路径，不要以 / 开头，不要出现 ..
- 需要完整文件内容，不要写"其余不变"，不要留 TODO 占位
- 写完就结束"""


class WorkerError(RuntimeError):
    """worker 无法继续，消息可直接展示给用户。"""


class Runner(Protocol):
    async def run(self, args: list[str], cwd: Path) -> tuple[int, str, str]: ...


class Completer(Protocol):
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None = None,
    ) -> str: ...


@dataclass
class SubprocessRunner:
    """真实执行：只用于 git 和配置里的自测命令。"""

    timeout: float = 120.0

    async def run(self, args: list[str], cwd: Path) -> tuple[int, str, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=str(cwd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            return 127, "", f"命令起不来：{args[0]}（{exc}）"

        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=self.timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return 124, "", f"命令超时（{self.timeout:g}s）：{' '.join(args)}"

        return (
            proc.returncode or 0,
            out.decode("utf-8", errors="replace"),
            err.decode("utf-8", errors="replace"),
        )


@dataclass
class GitWorker:
    settings: Any
    llm: Completer
    runner: Runner | None = None
    state: TaskState | None = None
    dry_run: bool = False
    repo: Path = field(init=False)

    def __post_init__(self) -> None:
        settings = self.settings
        if settings.worker_repo is None:
            raise WorkerError(
                "没有配置 AGENTD_WORKER_REPO，不知道要在哪个仓库里干活。"
                f"（当前工作目录 {Path.cwd()}，agentd 只读这个目录下的 .env）"
                " 二选一：在该目录的 .env 里加 AGENTD_WORKER_REPO=/path/to/clone，"
                "或者用 --repo /path/to/clone 直接指定。"
            )

        if not settings.llm_configured:
            raise WorkerError("没有配置 AGENTD_LLM_API_KEY，worker 没法干活")

        self.repo = Path(settings.worker_repo).expanduser().resolve()
        if not (self.repo / ".git").exists():
            raise WorkerError(f"{self.repo} 不是一个 git 仓库")

        if self.runner is None:
            self.runner = SubprocessRunner(settings.worker_git_timeout)
        if self.state is None:
            state_file = settings.worker_state_file or (
                Path(settings.db_path).parent / "worker-state.json"
            )
            self.state = TaskState(Path(state_file))
        self.state.load()

    # ---- 对外 ----

    async def run_once(self) -> int:
        """跑一轮：同步 → 找任务 → 逐个处理。返回成功处理的个数。"""
        await self._assert_clean()
        await self._sync()

        tasks = discover_tasks(self.repo / self.settings.worker_tasks_dir)
        pending = [task for task in tasks if not self.state.is_handled(task.id)]
        log.info("任务 %d 个，待处理 %d 个", len(tasks), len(pending))

        handled = 0
        for task in pending:
            try:
                if await self.process(task):
                    handled += 1
            except WorkerError as exc:
                self._fail(task, str(exc))
            if not self.dry_run:
                await self._sync()
        return handled

    async def run_forever(self, poll: float | None = None) -> None:
        interval = poll if poll is not None else self.settings.worker_poll_seconds
        log.info("worker 进入轮询，仓库 %s，间隔 %gs", self.repo, interval)
        while True:
            try:
                handled = await self.run_once()
            except WorkerError as exc:
                log.error("本轮失败：%s", exc)
                handled = 0
            except Exception:
                log.exception("未知错误，等下一轮")
                handled = 0
            if handled == 0:
                await asyncio.sleep(interval)

    async def process(self, task: Task) -> bool:
        log.info("处理任务 %s：%s", task.id, task.title)
        try:
            output = await self._ask(task)
            written = self._write_files(parse_file_blocks(output))
            ok, test_output = await self._self_test()
            if not ok:
                log.warning("任务 %s 自测未通过，带错误重试一次", task.id)
                output = await self._ask(task, previous=written, failure=test_output)
                written = self._write_files(parse_file_blocks(output))
                ok, test_output = await self._self_test()
        except WorkerError:
            raise
        except Exception as exc:  # LlmError 等：把任务记失败，别让整轮挂掉
            raise WorkerError(f"{type(exc).__name__}：{exc}") from exc

        if not ok:
            self._fail(task, "自测未通过：" + _tail(test_output))
            return False

        branch = f"{self.settings.worker_branch_prefix}{task.id}"
        if self.dry_run:
            for rel in written:
                preview = self._safe_target(rel).read_text(encoding="utf-8", errors="replace")
                log.info("[dry-run] %s ↓\n%s", rel, _head(preview))
            await self._restore(written)
            log.info("[dry-run] 已还原工作区，未提交；真跑会推到 %s", branch)
            return True

        commit = await self._commit_and_push(task, branch)
        self.state.record(task.id, "done", branch=branch, commit=commit, files=written)
        self.state.save()
        log.info("任务 %s 完成：%s @ %s", task.id, branch, commit)
        return True

    # ---- git ----

    async def _git(self, *args: str, check: bool = True) -> str:
        rc, out, err = await self.runner.run(["git", *args], self.repo)
        if check and rc != 0:
            raise WorkerError(f"git {' '.join(args)} 失败（rc={rc}）：{_tail(err or out)}")
        return f"{out}{err}"

    async def _assert_clean(self) -> None:
        status = await self._git("status", "--porcelain")
        if status.strip():
            raise WorkerError(
                "工作区有未提交改动，拒绝运行（worker 会对 main 做 reset --hard）。"
                "请指向一个专用的克隆目录，或先手动处理这些改动：\n" + _tail(status)
            )

    async def _sync(self) -> None:
        branch = self.settings.worker_base_branch
        await self._git("fetch", "--prune", "origin")
        await self._git("checkout", "-q", branch)
        await self._git("reset", "--hard", f"origin/{branch}")

    async def _commit_and_push(self, task: Task, branch: str) -> str:
        await self._git("checkout", "-q", "-B", branch)
        await self._git("add", "-A")
        message = f"agent: {task.title} (task {task.id})"
        await self._git(
            "-c",
            f"user.name={self.settings.worker_git_name}",
            "-c",
            f"user.email={self.settings.worker_git_email}",
            "commit",
            "-q",
            "-m",
            message,
        )
        push_output = await self._git("push", "-u", "origin", branch)
        commit = (await self._git("rev-parse", "--short", "HEAD")).strip()

        url = _pr_url(push_output)
        if url:
            log.info("开 PR：%s", url)
        log.info("已推送 %s @ %s", branch, commit)
        return commit

    # ---- 模型 ----

    async def _ask(
        self,
        task: Task,
        *,
        previous: list[str] | None = None,
        failure: str | None = None,
    ) -> str:
        messages = self._build_messages(task, previous=previous, failure=failure)
        log.info("调用模型生成文件（max_tokens=%d）", self.settings.worker_llm_max_tokens)
        return await self.llm.complete(messages, max_tokens=self.settings.worker_llm_max_tokens)

    def _build_messages(
        self,
        task: Task,
        *,
        previous: list[str] | None = None,
        failure: str | None = None,
    ) -> list[dict[str, str]]:
        parts = [f"任务：{task.title}", "", task.body.strip(), ""]
        parts.extend(self._references_block(task))
        parts.append(_OUTPUT_RULES)
        if previous:
            parts.extend(["", "上一版输出的文件：" + "、".join(previous)])
        if failure:
            parts.extend(
                [
                    "",
                    "上一版没通过自测，输出如下：",
                    _tail(failure, 2000),
                    "",
                    "修好后重新输出完整文件。",
                ]
            )
        return [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": "\n".join(parts)},
        ]

    def _references_block(self, task: Task) -> list[str]:
        if not task.references:
            return []
        parts = ["参考文件内容（只读，不要改它们）："]
        for rel in task.references:
            try:
                path = self._safe_target(rel)
            except WorkerError as exc:
                parts.append(f"- {rel}：{exc}")
                continue
            if not path.is_file():
                parts.append(f"- {rel}：文件不存在")
                continue
            text = path.read_text(encoding="utf-8", errors="replace")[:_MAX_REFERENCE_CHARS]
            parts.extend([f"--- {rel} ---", text, f"--- {rel} 结束 ---"])
        return parts

    # ---- 落盘 ----

    def _write_files(self, blocks: dict[str, str]) -> list[str]:
        if not blocks:
            raise WorkerError("模型没有输出任何 <<<FILE: ...>>> 块")

        written: list[str] = []
        for rel, content in blocks.items():
            target = self._safe_target(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            written.append(rel)
            log.info("写入 %s（%d 字节）", rel, len(content.encode("utf-8")))
        return written

    async def _restore(self, written: list[str]) -> None:
        """dry-run 之后把工作区还原，否则下一轮会被"工作区不干净"挡住。

        只处理我们自己写过的路径：不碰 `.env` 这类本来就未跟踪的文件。
        """
        for rel in written:
            rc, _, _ = await self.runner.run(["git", "ls-files", "--error-unmatch", rel], self.repo)
            if rc == 0:
                await self._git("checkout", "--", rel)
            else:
                target = self._safe_target(rel)
                if target.exists():
                    target.unlink()

    def _safe_target(self, rel: str) -> Path:
        rel = rel.replace("\\", "/").strip()
        parts = [part for part in rel.split("/") if part]
        if not rel or rel.startswith("/") or ".." in parts:
            raise WorkerError(f"拒绝写入 {rel!r}：只允许仓库内的相对路径")
        for part in parts:
            if part in _DENY_NAMES:
                raise WorkerError(f"拒绝写入 {rel!r}：受保护的文件名")

        target = (self.repo / rel).resolve()
        if self.repo not in target.parents:
            raise WorkerError(f"拒绝写入 {rel!r}：解析后落在仓库外")
        return target

    # ---- 自测 ----

    async def _self_test(self) -> tuple[bool, str]:
        args = shlex.split(self.settings.worker_test_cmd)
        if not args:
            return True, ""
        log.info("自测：%s", self.settings.worker_test_cmd)
        rc, out, err = await self.runner.run(args, self.repo)
        combined = f"{out}{err}".strip()
        log.info("自测返回码 %s", rc)
        return rc == 0, combined

    def _fail(self, task: Task, reason: str) -> None:
        log.error("任务 %s 失败：%s", task.id, reason)
        self.state.record(task.id, "failed", error=_tail(reason, 800))
        self.state.save()


def parse_file_blocks(text: str) -> dict[str, str]:
    """从模型输出里抠出 FILE 块；同一个路径出现多次时后者覆盖前者。"""
    blocks: dict[str, str] = {}
    for match in FILE_BLOCK_RE.finditer(text):
        rel = match.group("path").strip()
        body = match.group("body")
        if rel:
            blocks[rel] = body if body.endswith("\n") else body + "\n"
    return blocks


def _pr_url(output: str) -> str | None:
    match = _PR_URL_RE.search(output)
    return match.group(0) if match else None


def _tail(text: str, limit: int = 600) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "…" + text[-limit:]


def _head(text: str, limit: int = 1200) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（已截断）"
