"""The development server restarts for changed code only."""

from src.utils.content_reload import ContentChanged


def test_only_changed_code_restarts_the_server(tmp_path) -> None:
    for name in ("src", "scripts"):
        (tmp_path / name).mkdir()
    code, tool = tmp_path / "src" / "a.py", tmp_path / "scripts" / "t.py"
    code.write_text("x = 1")
    tool.write_text("x = 1")
    changed = ContentChanged(tmp_path, ignored=("scripts",))

    code.touch()
    assert changed([code]) == []
    copy = tmp_path / "src" / "a 2.py"
    copy.write_text("x = 0")
    tool.write_text("x = 2")
    assert changed([copy, tool]) == []

    code.write_text("x = 2")
    assert changed([code]) == [code.resolve()]
    assert changed([code]) == []
    new = tmp_path / "src" / "b2.py"
    new.write_text("")
    assert changed([new]) == [new.resolve()]
    code.unlink()
    assert changed([code]) == [code.resolve()]
