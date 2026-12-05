"""项目格式规则保留 Python 语义，并稳定对齐局部声明。"""

from pathlib import Path

from scripts.format_code import format_source


def test_colon_alignment_preserves_slices_strings_and_is_idempotent():
    source = """class Settings:
    x: int = 1
    longer: str = "http://example.com:a"

data = {
    "短": 1,
    "longer": values[1:3],
    tuple(values[2:4]): "literal: = unchanged",
}
if data:
    result = values[1:2]
"""
    result    = format_source(source, Path("example.py"))
    namespace = {"values": [0, 1, 2, 3]}
    exec(result, namespace)
    assert namespace["result"] == [1]
    assert namespace["data"] == {"短": 1, "longer": [1, 2], (2, 3): "literal: = unchanged"}
    assert "x     : int" in result
    rows = [
        line
        for line in result.splitlines()
        if line.startswith(('    "短"', '    "longer"', "    tuple"))
    ]
    assert len({line.index(": ") for line in rows}) == 1
    assert "values[1:3]" in result
    assert "literal: = unchanged" in result
    assert format_source(result, Path("example.py")) == result


def test_assignment_alignment_treats_fstring_contents_as_text():
    """f-string 替换域里的 `=` 不算赋值：带关键字参数的那一行照常和相邻赋值对齐。"""

    source = """lines = [f"{index}. {render(paper, with_doi=True)}"]
subjects = paper.get("uat")
label = f"{value=}"
"""
    result = format_source(source, Path("example.py"))
    assert (
        result
        == """lines    = [f"{index}. {render(paper, with_doi=True)}"]
subjects = paper.get("uat")
label    = f"{value=}"
"""
    )
    assert format_source(result, Path("example.py")) == result
