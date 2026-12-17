import ast
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = REPO_ROOT / "docs"
DOC_FILES = (
    REPO_ROOT / "README.md",
    REPO_ROOT / "CHANGELOG.md",
    REPO_ROOT / "AGENTS.md",
    *sorted(DOCS_DIR.glob("*.md")),
    REPO_ROOT / "examples" / "example_project" / "README.md",
)
PLACEHOLDER_TEXT = "待撰写"
PYTHON_LANGUAGES = frozenset({"python", "py"})
NON_PYTHON_LANGUAGES = frozenset({"bash", "sh", "shell", "html", "env"})
BOLD_MARKER = "**"
CHANGELOG_TYPES = frozenset(
    {"feat", "fix", "refactor", "perf", "docs", "test", "chore", "build", "ci"}
)
MAX_CHANGELOG_LINE_LENGTH = 72
CHANGELOG_ENTRY_PATTERN = re.compile(r"^-\s+([a-z][a-z0-9-]*)(?:\([^)]*\))?!?:\s+\S")
_FENCE_PATTERN = re.compile(r"^(`{3,}|~{3,})\s*([^\s`]*)\s*$")
_CLOSING_FENCE_PATTERN = re.compile(r"^(`{3,}|~{3,})\s*$")
_LINK_PATTERN = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_EXTERNAL_PREFIXES = ("http://", "https://", "mailto:")


def _split_markdown(text: str) -> tuple[str, list[tuple[str, str]]]:
    prose_lines: list[str] = []
    blocks: list[tuple[str, str]] = []
    fence: str | None = None
    language = ""
    code_lines: list[str] = []

    for line in text.splitlines():
        stripped = line.lstrip()
        if fence is None:
            match = _FENCE_PATTERN.match(stripped)
            if match:
                fence = match.group(1)
                language = match.group(2).lower()
                code_lines = []
            else:
                prose_lines.append(line)
            continue

        closing = _CLOSING_FENCE_PATTERN.match(stripped)
        if (
            closing
            and closing.group(1)[0] == fence[0]
            and len(closing.group(1)) >= len(fence)
        ):
            blocks.append((language, "\n".join(code_lines) + "\n"))
            fence = None
            language = ""
            code_lines = []
        else:
            code_lines.append(line)

    assert fence is None, "存在未闭合的围栏代码块"
    return "\n".join(prose_lines), blocks


def test_docs_exist_utf8_without_placeholders() -> None:
    missing = [
        str(path.relative_to(REPO_ROOT)) for path in DOC_FILES if not path.is_file()
    ]
    assert not missing, f"缺少文档: {missing}"

    for path in DOC_FILES:
        text = path.read_text(encoding="utf-8")
        assert text.strip(), f"文档为空: {path}"
        assert PLACEHOLDER_TEXT not in text, f"文档仍有占位内容: {path}"


def test_docs_relative_links_resolve() -> None:
    for path in DOC_FILES:
        prose, _ = _split_markdown(path.read_text(encoding="utf-8"))
        for match in _LINK_PATTERN.finditer(prose):
            raw_target = match.group(1).strip()
            if raw_target.startswith("<") and raw_target.endswith(">"):
                raw_target = raw_target[1:-1]
            target = raw_target.split()[0] if raw_target else ""
            if not target or target.startswith("#"):
                continue
            if target.startswith(_EXTERNAL_PREFIXES):
                continue
            path_part = target.split("#", 1)[0]
            if not path_part:
                continue
            resolved = (path.parent / path_part).resolve()
            assert (
                resolved.exists()
            ), f"{path.relative_to(REPO_ROOT)} 中的链接不存在: {target}"
            assert (
                resolved == REPO_ROOT or REPO_ROOT in resolved.parents
            ), f"{path.relative_to(REPO_ROOT)} 中的链接指向仓库外: {target}"


def test_docs_python_code_blocks_compile() -> None:
    for path in DOC_FILES:
        _, blocks = _split_markdown(path.read_text(encoding="utf-8"))
        for language, code in blocks:
            if language not in PYTHON_LANGUAGES:
                continue
            compile(
                code,
                str(path.relative_to(REPO_ROOT)),
                "exec",
                flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
                dont_inherit=True,
            )


def test_docs_fences_have_language_markers() -> None:
    for path in DOC_FILES:
        _, blocks = _split_markdown(path.read_text(encoding="utf-8"))
        for language, _ in blocks:
            location = path.relative_to(REPO_ROOT)
            assert language, f"围栏代码块缺少语言标记: {location}"
            assert (
                language in PYTHON_LANGUAGES or language in NON_PYTHON_LANGUAGES
            ), f"未知的代码块语言标记: {language} ({location})"


def test_docs_markdown_has_no_bold_emphasis() -> None:
    for path in DOC_FILES:
        prose, _ = _split_markdown(path.read_text(encoding="utf-8"))
        assert (
            BOLD_MARKER not in prose
        ), f"文档不应使用 {BOLD_MARKER} 粗体强调: {path.relative_to(REPO_ROOT)}"


def test_changelog_entries_follow_rules() -> None:
    changelog = REPO_ROOT / "CHANGELOG.md"
    for line in changelog.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped.startswith("- "):
            continue
        assert (
            len(stripped) <= MAX_CHANGELOG_LINE_LENGTH
        ), f"CHANGELOG 列表行超过 {MAX_CHANGELOG_LINE_LENGTH} 字符: {stripped}"
        if stripped.endswith(":"):
            continue
        entry = CHANGELOG_ENTRY_PATTERN.match(stripped)
        if entry:
            entry_type = entry.group(1)
            assert (
                entry_type in CHANGELOG_TYPES
            ), f"CHANGELOG 条目类型不在规范词表内: {entry_type}"


def test_docs_parser_handles_longer_fence_and_multiline_links(
    tmp_path: Path,
) -> None:
    sample = tmp_path / "sample.md"
    sample.write_text(
        "```python\nprint(1)\n`````\n[link](\n../target.md\n)\n",
        encoding="utf-8",
    )
    prose, blocks = _split_markdown(sample.read_text(encoding="utf-8"))
    assert blocks == [("python", "print(1)\n")]
    matches = _LINK_PATTERN.findall(prose)
    assert len(matches) == 1
    assert matches[0].strip() == "../target.md"
