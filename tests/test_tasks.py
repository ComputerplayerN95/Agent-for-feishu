from pathlib import Path

from agentd.tasks import TaskState, discover_tasks, parse_task


def test_parse_task_with_heading() -> None:
    task = parse_task("# 补边界测试\n\n只写 tests/x.py。", task_id="001", source="tasks/001.md")

    assert task.id == "001"
    assert task.title == "补边界测试"
    assert "只写 tests/x.py" in task.body
    assert "# 补边界测试" not in task.body


def test_parse_task_without_heading() -> None:
    task = parse_task("\n\n给 textutil 补三个用例\n细节…", task_id="002", source="tasks/002.md")

    assert task.id == "002"
    assert task.title == "给 textutil 补三个用例"
    assert "细节" in task.body


def test_parse_task_collects_references() -> None:
    text = "# 任务\n参考文件：agentd/textutil.py, `tests/test_textutil.py`\n要求：补边界。"
    task = parse_task(text, task_id="003", source="tasks/003.md")

    assert task.references == ["agentd/textutil.py", "tests/test_textutil.py"]


def test_discover_tasks_sorted_and_filtered(tmp_path: Path) -> None:
    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    (tasks_dir / "002-b.md").write_text("# B", encoding="utf-8")
    (tasks_dir / "001-a.md").write_text("# A", encoding="utf-8")
    (tasks_dir / "note.txt").write_text("不是任务", encoding="utf-8")

    tasks = discover_tasks(tasks_dir)

    assert [task.id for task in tasks] == ["001-a", "002-b"]


def test_discover_tasks_missing_dir(tmp_path: Path) -> None:
    assert discover_tasks(tmp_path / "nope") == []


def test_state_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "worker-state.json"
    state = TaskState(path)
    state.load()
    assert not state.is_handled("001")

    state.record("001", "done", branch="agent/001")
    state.save()

    reloaded = TaskState(path)
    reloaded.load()
    assert reloaded.is_handled("001")
    assert reloaded.status("001") == "done"
    assert reloaded.status("999") is None


def test_state_corrupt_file_treated_as_empty(tmp_path: Path) -> None:
    path = tmp_path / "worker-state.json"
    path.write_text("{ 不是 json", encoding="utf-8")

    state = TaskState(path)
    state.load()

    assert state.status("001") is None
    assert not state.is_handled("001")
