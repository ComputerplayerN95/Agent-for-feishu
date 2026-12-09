from pathlib import Path

import pytest

from agentd.config import Settings
from agentd.worker import GitWorker, WorkerError, parse_file_blocks

FILE_OUT = "<<<FILE: tests/test_extra.py>>>\nimport pytest\n<<<END>>>\n"
BAD_PATH_OUT = "<<<FILE: ../escape.py>>>\nx = 1\n<<<END>>>\n"
DENIED_OUT = "<<<FILE: .env>>>\nAGENTD_LLM_API_KEY=leak\n<<<END>>>\n"


class FakeLlm:
    def __init__(self, *outputs: str) -> None:
        self.outputs = list(outputs)
        self.calls: list[list[dict[str, str]]] = []
        self.max_tokens: list[int | None] = []

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None = None,
    ) -> str:
        self.calls.append(messages)
        self.max_tokens.append(max_tokens)
        return self.outputs.pop(0) if self.outputs else FILE_OUT


class FakeRunner:
    """只回放 git / 自测命令，不真的动文件系统。"""

    def __init__(self, *, dirty: str = "") -> None:
        self.calls: list[list[str]] = []
        self.dirty = dirty
        self.test_rc = 0
        self.test_output = "17 passed"
        self.push_output = "remote: https://github.com/o/r/pull/new/agent/001\n"

    async def run(self, args: list[str], cwd: Path) -> tuple[int, str, str]:
        self.calls.append(list(args))
        if args[0] != "git":
            return self.test_rc, self.test_output, ""
        if "status" in args:
            return 0, self.dirty, ""
        if "rev-parse" in args:
            return 0, "abc1234", ""
        if "push" in args:
            return 0, "", self.push_output
        return 0, "", ""


def make_worker(
    tmp_path: Path,
    llm: FakeLlm,
    runner: FakeRunner,
) -> tuple[GitWorker, Path]:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "tasks").mkdir()
    (repo / "tasks" / "001-add-tests.md").write_text(
        "# 给 split_text 补边界测试\n\n只写 tests/test_extra.py。\n",
        encoding="utf-8",
    )
    settings = Settings(
        worker_repo=repo,
        worker_state_file=tmp_path / "worker-state.json",
        worker_test_cmd="pytest -q",
        llm_api_key="test-key",
    )
    return GitWorker(settings, llm, runner=runner), repo


async def test_happy_path_writes_pushes_and_records(tmp_path: Path) -> None:
    llm = FakeLlm(FILE_OUT)
    runner = FakeRunner()
    worker, repo = make_worker(tmp_path, llm, runner)

    handled = await worker.run_once()

    assert handled == 1
    assert (repo / "tests" / "test_extra.py").read_text(encoding="utf-8") == "import pytest\n"
    branch_calls = [call for call in runner.calls if "-B" in call]
    assert branch_calls and branch_calls[0][-1] == "agent/001-add-tests"
    assert worker.state.status("001-add-tests") == "done"
    assert llm.max_tokens == [2048]


async def test_failed_self_test_retries_once_then_marks_failed(tmp_path: Path) -> None:
    llm = FakeLlm(FILE_OUT, FILE_OUT)
    runner = FakeRunner()
    runner.test_rc = 1
    runner.test_output = "AssertionError: boom"
    worker, _ = make_worker(tmp_path, llm, runner)

    handled = await worker.run_once()

    assert handled == 0
    assert len(llm.calls) == 2
    assert "AssertionError" in llm.calls[1][1]["content"]
    assert worker.state.status("001-add-tests") == "failed"
    assert not any("push" in call for call in runner.calls)


async def test_path_traversal_rejected(tmp_path: Path) -> None:
    worker, _ = make_worker(tmp_path, FakeLlm(BAD_PATH_OUT), FakeRunner())

    handled = await worker.run_once()

    assert handled == 0
    assert not (tmp_path / "escape.py").exists()
    assert worker.state.status("001-add-tests") == "failed"


async def test_protected_file_rejected(tmp_path: Path) -> None:
    worker, repo = make_worker(tmp_path, FakeLlm(DENIED_OUT), FakeRunner())

    assert await worker.run_once() == 0
    assert not (repo / ".env").exists()


async def test_dirty_worktree_refuses_to_run(tmp_path: Path) -> None:
    worker, _ = make_worker(tmp_path, FakeLlm(FILE_OUT), FakeRunner(dirty=" M agentd/x.py\n"))

    with pytest.raises(WorkerError):
        await worker.run_once()


async def test_handled_task_is_skipped(tmp_path: Path) -> None:
    runner = FakeRunner()
    worker, _ = make_worker(tmp_path, FakeLlm(FILE_OUT), runner)
    worker.state.record("001-add-tests", "done")
    worker.state.save()

    assert await worker.run_once() == 0
    assert not any("push" in call for call in runner.calls)


async def test_references_are_inlined_into_prompt(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "tasks").mkdir()
    (repo / "agentd").mkdir()
    (repo / "agentd" / "sample.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (repo / "tasks" / "001-ref.md").write_text(
        "# 参考文件测试\n参考文件：agentd/sample.py\n补测试。\n",
        encoding="utf-8",
    )
    settings = Settings(
        worker_repo=repo,
        worker_state_file=tmp_path / "worker-state.json",
        worker_test_cmd="pytest -q",
        llm_api_key="test-key",
    )
    llm = FakeLlm(FILE_OUT)
    worker = GitWorker(settings, llm, runner=FakeRunner())

    await worker.run_once()

    prompt = llm.calls[0][1]["content"]
    assert "def f():" in prompt
    assert "agentd/sample.py" in prompt


def test_parse_file_blocks_keeps_last_definition() -> None:
    text = "<<<FILE: a.py>>>\n1\n<<<END>>>\n<<<FILE: a.py>>>\n2\n<<<END>>>"

    assert parse_file_blocks(text) == {"a.py": "2\n"}


def test_parse_file_blocks_without_blocks() -> None:
    assert parse_file_blocks("模型跑偏了，没有输出块") == {}
