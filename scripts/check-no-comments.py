#!/usr/bin/env python3
from __future__ import annotations
import argparse
import io
import re
import subprocess
import sys
import tokenize
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

SKIPPED_SUFFIXES = {".md", ".json", ".txt", ".dat", ".lock"}
SKIPPED_NAMES = {"package-lock.json"}
SKIPPED_FILES = {
    "pkg/text/languages.blood", "pkg/text/snowball.blood",
    "pkg/text/fold_table.blood", "pkg/text/icu_words.blood",
}

@dataclass(frozen=True)
class Comment:
    line: int
    text: str
def first_line(text: str) -> str:
    return text.split("\n", 1)[0].strip()
def is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"
def quoted_end(src: str, start: int) -> int:
    j = start + 1
    n = len(src)
    while j < n:
        if src[j] == "\\":
            j += 2
            continue
        if src[j] == '"':
            return j + 1
        j += 1
    return n
def char_end(src: str, start: int) -> int:
    j = start + 1
    n = len(src)
    while j < n:
        if src[j] == "\\":
            j += 2
            continue
        if src[j] == "'":
            return j + 1
        if src[j] == "\n":
            return j
        j += 1
    return n
def raw_string_end(src: str, start: int) -> int | None:
    j = start
    n = len(src)
    hashes = 0
    while j < n and src[j] == "#":
        hashes += 1
        j += 1
    if j >= n or src[j] != '"':
        return None
    closing = '"' + "#" * hashes
    end = src.find(closing, j + 1)
    return n if end < 0 else end + len(closing)
def blood_doc_allowed(lines: list[str], line_no: int, stack: list[str]) -> bool:
    idx = line_no
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("///") or stripped.startswith("@"):
            idx += 1
            continue
        break
    if idx >= len(lines):
        return False
    target = lines[idx].strip()
    if target.startswith("priv "):
        return False
    if target.startswith("}"):
        return False
    if stack:
        return stack[-1] == "pub_block"
    return target.startswith(("pub ", "namespace ", "Workspace "))
def blood_comments(src: str) -> list[Comment]:
    out: list[Comment] = []
    lines = src.split("\n")
    i = 0
    n = len(src)
    line = 1
    brace_stack: list[str] = []
    header: list[str] = []
    def advance(to: int) -> None:
        nonlocal i, line
        line += src.count("\n", i, to)
        i = to
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            end = src.find("\n", i)
            end = n if end < 0 else end
            text = src[i:end]
            is_doc = text.startswith("///") and not text.startswith("////")
            allowed = False
            if is_doc:
                line_start = src.rfind("\n", 0, i) + 1
                before = src[line_start:i]
                allowed = before.strip() == "" and blood_doc_allowed(lines, line, brace_stack)
            if not allowed:
                out.append(Comment(line, first_line(text)))
            header.append(" ")
            advance(end)
            continue
        if ch == "/" and nxt == "*":
            start_line = line
            depth = 1
            j = i + 2
            while j < n and depth:
                if src.startswith("/*", j):
                    depth += 1
                    j += 2
                elif src.startswith("*/", j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            out.append(Comment(start_line, first_line(src[i:j])))
            header.append(" ")
            advance(j)
            continue
        prev = src[i - 1] if i > 0 else ""
        if not is_ident_char(prev):
            raw_end = None
            for prefix in ("br", "cr", "r"):
                if src.startswith(prefix, i):
                    raw_end = raw_string_end(src, i + len(prefix))
                    if raw_end is not None:
                        break
            if raw_end is not None:
                advance(raw_end)
                header.append(" ")
                continue
            if ch in "bc" and nxt == '"':
                advance(quoted_end(src, i + 1))
                header.append(" ")
                continue
        if ch == '"':
            advance(quoted_end(src, i))
            header.append(" ")
            continue
        if ch == "'":
            if nxt == "\\":
                j = i + 3
                while j < n and src[j] != "'":
                    j += 1
                advance(min(j + 1, n))
            elif i + 2 < n and src[i + 2] == "'" and nxt != "\n":
                advance(i + 3)
            else:
                advance(i + 1)
            header.append(" ")
            continue
        if ch == "{":
            header_text = "".join(header)
            if re.search(r"\bpub\s+(?:struct|enum|trait)\b", header_text):
                brace_stack.append("pub_block")
            else:
                brace_stack.append("other")
            header.clear()
            advance(i + 1)
            continue
        if ch == "}":
            if brace_stack:
                brace_stack.pop()
            header.clear()
            advance(i + 1)
            continue
        if ch == ";":
            header.clear()
            header.append(";")
            advance(i + 1)
            continue
        if is_ident_char(ch):
            j = i
            while j < n and is_ident_char(src[j]):
                j += 1
            header.append(src[i:j])
            advance(j)
            continue
        header.append(ch)
        advance(i + 1)
    return out
def c_comments(src: str) -> list[Comment]:
    out: list[Comment] = []
    i = 0
    n = len(src)
    line = 1
    def advance(to: int) -> None:
        nonlocal i, line
        line += src.count("\n", i, to)
        i = to
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            end = src.find("\n", i)
            end = n if end < 0 else end
            out.append(Comment(line, first_line(src[i:end])))
            advance(end)
            continue
        if ch == "/" and nxt == "*":
            end = src.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out.append(Comment(line, first_line(src[i:end])))
            advance(end)
            continue
        if ch == '"':
            advance(quoted_end(src, i))
            continue
        if ch == "'":
            advance(char_end(src, i))
            continue
        advance(i + 1)
    return out
REGEX_PRECEDERS = set("(,=:[!&|?{};+-*%<>~^")
REGEX_KEYWORDS = {
    "return", "typeof", "instanceof", "in", "of", "new", "delete", "void",
    "throw", "case", "do", "else", "yield", "await",
}
def ts_export_follows(src: str, pos: int) -> bool:
    n = len(src)
    while pos < n and src[pos].isspace():
        pos += 1
    return src.startswith("export ", pos)
def ts_comments(src: str) -> list[Comment]:
    out: list[Comment] = []
    i = 0
    n = len(src)
    line = 1
    last_token = ""
    brace_stack: list[str] = []
    def advance(to: int) -> None:
        nonlocal i, line
        line += src.count("\n", i, to)
        i = to
    def skip_quoted(quote: str) -> None:
        j = i + 1
        while j < n:
            if src[j] == "\\":
                j += 2
                continue
            if src[j] == quote or (src[j] == "\n" and quote != "`"):
                break
            j += 1
        advance(min(j + 1, n))
    def skip_template() -> None:
        j = i
        while j < n:
            if src[j] == "\\":
                j += 2
                continue
            if src[j] == "`":
                advance(j + 1)
                return
            if src.startswith("${", j):
                advance(j + 2)
                brace_stack.append("template")
                return
            j += 1
        advance(n)
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            end = src.find("\n", i)
            end = n if end < 0 else end
            out.append(Comment(line, first_line(src[i:end])))
            advance(end)
            continue
        if ch == "/" and nxt == "*":
            end = src.find("*/", i + 2)
            end = n if end < 0 else end + 2
            text = src[i:end]
            jsdoc = text.startswith("/**") and not text.startswith("/***") and text != "/**/"
            if not (jsdoc and ts_export_follows(src, end)):
                out.append(Comment(line, first_line(text)))
            advance(end)
            continue
        if ch in "'\"":
            skip_quoted(ch)
            last_token = "str"
            continue
        if ch == "`":
            advance(i + 1)
            skip_template()
            last_token = "str"
            continue
        if ch == "{":
            brace_stack.append("code")
            last_token = "{"
            advance(i + 1)
            continue
        if ch == "}":
            kind = brace_stack.pop() if brace_stack else "code"
            advance(i + 1)
            if kind == "template":
                skip_template()
                last_token = "str"
            else:
                last_token = "}"
            continue
        if ch == "/":
            if last_token == "" or last_token in REGEX_PRECEDERS or last_token in REGEX_KEYWORDS:
                j = i + 1
                in_class = False
                while j < n and src[j] != "\n":
                    if src[j] == "\\":
                        j += 2
                        continue
                    if src[j] == "[":
                        in_class = True
                    elif src[j] == "]":
                        in_class = False
                    elif src[j] == "/" and not in_class:
                        break
                    j += 1
                j += 1
                while j < n and is_ident_char(src[j]):
                    j += 1
                advance(j)
                last_token = "regex"
                continue
            last_token = "/"
            advance(i + 1)
            continue
        if is_ident_char(ch) or ch == "$":
            j = i
            while j < n and (is_ident_char(src[j]) or src[j] == "$"):
                j += 1
            last_token = src[i:j]
            advance(j)
            continue
        if not ch.isspace():
            last_token = ch
        advance(i + 1)
    return out
def python_comments(src: str) -> list[Comment]:
    out: list[Comment] = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except (tokenize.TokenError, SyntaxError) as err:
        return [Comment(1, f"unparseable Python: {err}")]
    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            if tok.start[0] == 1 and tok.start[1] == 0 and tok.string.startswith("#!"):
                continue
            out.append(Comment(tok.start[0], tok.string.strip()))
    return out
HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
def shell_line_comments(
    lines: list[str], first_line_no: int, allow_shebang: bool
) -> list[Comment]:
    out: list[Comment] = []
    quote = ""
    heredocs: list[tuple[str, bool]] = []
    idx = 0
    while idx < len(lines):
        raw = lines[idx]
        line_no = first_line_no + idx
        idx += 1
        if heredocs and not quote:
            delim, strip_tabs = heredocs[0]
            candidate = raw.lstrip("\t") if strip_tabs else raw
            if candidate.strip() == delim:
                heredocs.pop(0)
            continue
        if allow_shebang and line_no == first_line_no and raw.startswith("#!"):
            continue
        j = 0
        n = len(raw)
        while j < n:
            ch = raw[j]
            if quote == "'":
                if ch == "'":
                    quote = ""
                j += 1
                continue
            if quote == '"':
                if ch == "\\":
                    j += 2
                    continue
                if ch == '"':
                    quote = ""
                j += 1
                continue
            if ch == "\\":
                j += 2
                continue
            if ch in "'\"":
                quote = ch
                j += 1
                continue
            if ch == "<":
                match = HEREDOC.match(raw, j)
                if match and not raw.startswith("<<<", j):
                    heredocs.append((match.group(3), match.group(1) == "-"))
                    j = match.end()
                    continue
            if ch == "#" and (j == 0 or raw[j - 1] in " \t;|&()"):
                out.append(Comment(line_no, first_line(raw[j:])))
                break
            j += 1
    return out
def shell_comments(src: str) -> list[Comment]:
    return shell_line_comments(src.split("\n"), 1, True)
def just_comments(src: str) -> list[Comment]:
    return shell_comments(src)
def toml_comments(src: str) -> list[Comment]:
    out: list[Comment] = []
    i = 0
    n = len(src)
    line = 1
    while i < n:
        ch = src[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        for delim, escapes in (('"""', True), ("'''", False), ('"', True), ("'", False)):
            if src.startswith(delim, i):
                j = i + len(delim)
                while j < n:
                    if escapes and src[j] == "\\":
                        j += 2
                        continue
                    if src.startswith(delim, j):
                        j += len(delim)
                        while len(delim) == 3 and j < n and src[j] == delim[0]:
                            j += 1
                        break
                    if len(delim) == 1 and src[j] == "\n":
                        break
                    j += 1
                line += src.count("\n", i, j)
                i = j
                break
        else:
            if ch == "#":
                end = src.find("\n", i)
                end = n if end < 0 else end
                if not (line == 1 and i == 0 and src.startswith("#!")):
                    out.append(Comment(line, first_line(src[i:end])))
                i = end
                continue
            i += 1
    return out
BLOCK_SCALAR = re.compile(r"^(\s*)(?:-\s+)?(?:([^\s:'\"][^:]*?|\"[^\"]*\"|'[^']*'):\s+)?[|>][+-]?[0-9]?[+-]?\s*$")
def yaml_scan_line(raw: str, quote: str) -> tuple[str, int | None]:
    j = 0
    n = len(raw)
    while j < n:
        ch = raw[j]
        if quote == "'":
            if ch == "'":
                if j + 1 < n and raw[j + 1] == "'":
                    j += 2
                    continue
                quote = ""
            j += 1
            continue
        if quote == '"':
            if ch == "\\":
                j += 2
                continue
            if ch == '"':
                quote = ""
            j += 1
            continue
        if ch in "'\"" and (j == 0 or raw[j - 1] in " \t:-[{,"):
            quote = ch
            j += 1
            continue
        if ch == "#" and (j == 0 or raw[j - 1] in " \t"):
            return quote, j
        j += 1
    return quote, None
def yaml_comments(src: str) -> list[Comment]:
    out: list[Comment] = []
    lines = src.split("\n")
    quote = ""
    idx = 0
    while idx < len(lines):
        raw = lines[idx]
        line_no = idx + 1
        idx += 1
        if line_no == 1 and raw.startswith("#!"):
            continue
        quote, pos = yaml_scan_line(raw, quote)
        if pos is not None:
            out.append(Comment(line_no, first_line(raw[pos:])))
            continue
        match = BLOCK_SCALAR.match(raw) if not quote else None
        if not match:
            continue
        parent_indent = len(match.group(1))
        if raw.lstrip().startswith("-"):
            parent_indent += 1
        key = (match.group(2) or "").strip()
        block: list[str] = []
        start = idx
        while idx < len(lines):
            body = lines[idx]
            if body.strip() and len(body) - len(body.lstrip(" ")) <= parent_indent:
                break
            block.append(body)
            idx += 1
        if key == "run":
            out.extend(shell_line_comments(block, start + 1, False))
    return out
def is_skipped_path(path: Path) -> bool:
    padded = path.as_posix()
    if path.name in SKIPPED_NAMES:
        return True
    if path.suffix in SKIPPED_SUFFIXES:
        return True
    if padded in SKIPPED_FILES:
        return True
    if padded.startswith("pkg/engine/samples/"):
        return True
    if padded.startswith("data/"):
        return True
    if padded.startswith("benchmarks/results/"):
        return True
    return False
def checker_for(path: Path) -> Callable[[str], list[Comment]] | None:
    if is_skipped_path(path):
        return None
    suffix = path.suffix
    name = path.name
    if suffix == ".blood":
        return blood_comments
    if suffix == ".c":
        return c_comments
    if suffix in {".ts", ".mjs", ".js"}:
        return ts_comments
    if suffix == ".py":
        return python_comments
    if suffix == ".sh":
        return shell_comments
    if suffix == ".toml":
        return toml_comments
    if suffix in {".yml", ".yaml"}:
        return yaml_comments
    if name == "justfile":
        return just_comments
    return None
def is_binary(data: bytes) -> bool:
    return b"\x00" in data
def tracked_files(root: Path) -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    return [Path(p) for p in result.stdout.decode("utf-8").split("\0") if p]
def scan(root: Path, paths: list[Path]) -> Iterator[str]:
    for rel in paths:
        check = checker_for(rel)
        if check is None:
            continue
        full = root / rel
        if not full.is_file():
            continue
        data = full.read_bytes()
        if is_binary(data):
            continue
        try:
            src = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for comment in check(src):
            yield f"{rel.as_posix()}:{comment.line}: disallowed comment: {first_line(comment.text)}"

class SelfTest(unittest.TestCase):
    def lines(self, fn: Callable[[str], list[Comment]], src: str) -> list[int]:
        return [comment.line for comment in fn(src)]
    def test_blood_bans_line_and_block_comments(self) -> None:
        src = "let a = 1 // bad\n/* block */\nlet b = 2\n"
        self.assertEqual(self.lines(blood_comments, src), [1, 2])
    def test_blood_skips_strings_and_literals(self) -> None:
        src = (
            'let url = "https://example.com/a/*b*/"\n'
            "let c = '/'\n"
            'let raw = r#"// not a comment"#\n'
            'let escaped = "quote \\" // still string"\n'
        )
        self.assertEqual(self.lines(blood_comments, src), [])
    def test_blood_docs_on_pub_allowed(self) -> None:
        src = (
            "/// docs\n"
            "pub fn f() {}\n"
            "/// docs\n"
            "@derive(Copy)\n"
            "pub enum E {\n"
            "    /// variant\n"
            "    A\n"
            "}\n"
            "/// docs\n"
            "namespace x\n"
            "/// docs\n"
            "Workspace y\n"
        )
        self.assertEqual(self.lines(blood_comments, src), [])
    def test_blood_docs_rejected_on_priv_and_private(self) -> None:
        src = (
            "/// docs\n"
            "priv fn f() {}\n"
            "/// docs\n"
            "fn g() {}\n"
            "struct S {\n"
            "    /// field\n"
            "    x: u32,\n"
            "}\n"
        )
        self.assertEqual(self.lines(blood_comments, src), [1, 3, 6])
    def test_blood_docs_allowed_in_pub_blocks(self) -> None:
        src = (
            "pub struct S {\n"
            "    /// field\n"
            "    x: u32,\n"
            "}\n"
            "pub enum E {\n"
            "    /// variant\n"
            "    A\n"
            "}\n"
            "pub trait T {\n"
            "    /// method\n"
            "    fn f()\n"
            "}\n"
        )
        self.assertEqual(self.lines(blood_comments, src), [])
    def test_blood_docs_rejected_in_function_body(self) -> None:
        src = "pub fn f() {\n    /// bad\n    let x = 1;\n}\n"
        self.assertEqual(self.lines(blood_comments, src), [2])
    def test_blood_docs_rejected_for_priv_in_pub_block(self) -> None:
        src = "pub struct S {\n    /// bad\n    priv x: u32,\n}\n"
        self.assertEqual(self.lines(blood_comments, src), [2])
    def test_blood_other_slash_docs_rejected(self) -> None:
        src = "//// banner\n//! inner\npub fn f() {}\n"
        self.assertEqual(self.lines(blood_comments, src), [1, 2])
    def test_blood_trailing_doc_rejected(self) -> None:
        src = "pub fn f() {} /// trailing\n"
        self.assertEqual(self.lines(blood_comments, src), [1])
    def test_python(self) -> None:
        src = (
            "#!/usr/bin/env python3\n"
            'x = "# not a comment"  # trailing\n'
            "# full line\n"
            'text = """\n'
            "# inside string\n"
            '"""\n'
        )
        self.assertEqual(self.lines(python_comments, src), [2, 3])
    def test_python_shebang_only_line_one_column_zero(self) -> None:
        src = " #!/usr/bin/env python3\n#!/usr/bin/env python3\n"
        self.assertEqual(self.lines(python_comments, src), [1, 2])
    def test_ts(self) -> None:
        src = (
            "/** doc */\n"
            "export const a = 'x//y';\n"
            "/** bad */\n"
            'const b = "// not a comment"; // trailing\n'
            "/* block */\n"
            "const u = `https://example.com/${a}`;\n"
            "/** doc */\n"
            "export function f() {}\n"
            "/** no */\n"
            "function g() {}\n"
        )
        self.assertEqual(self.lines(ts_comments, src), [3, 4, 5, 9])
    def test_ts_inline_doc_and_regex(self) -> None:
        src = (
            "/** doc */ export const x = 1;\n"
            "const r = /https?:\\/\\//g;\n"
            "const t = `a // b ${x} c`;\n"
            "const d = 8 / 2 / 1;\n"
        )
        self.assertEqual(self.lines(ts_comments, src), [])
    def test_c(self) -> None:
        src = (
            "#include <stdio.h>\n"
            'const char *u = "https://x/*y*/";\n'
            "// bad\n"
            "/* block\n"
            "still block */\n"
            "char c = '/';\n"
            "int x = 1; // trailing\n"
        )
        self.assertEqual(self.lines(c_comments, src), [3, 4, 7])
    def test_shell(self) -> None:
        src = (
            "#!/bin/sh\n"
            "echo \"a # b\" 'c # d'\n"
            "x=${#arr} y=${x#y} z=$#\n"
            "# full\n"
            "echo hi # trailing\n"
            "echo '#' \\#literal\n"
            "cat <<'EOF'\n"
            "# heredoc data\n"
            "EOF\n"
        )
        self.assertEqual(self.lines(shell_comments, src), [4, 5])
    def test_shell_shebang_only_first_line(self) -> None:
        src = "echo hi\n#!/bin/sh\n"
        self.assertEqual(self.lines(shell_comments, src), [2])
    def test_toml(self) -> None:
        src = (
            'name = "a # b"\n'
            "literal = 'c#d'\n"
            'block = """\n'
            "# inside\n"
            '"""\n'
            "# full\n"
            "x = 1 # trailing\n"
            "multi = '''\n"
            "# inside literal\n"
            "'''\n"
        )
        self.assertEqual(self.lines(toml_comments, src), [6, 7])
    def test_toml_shebang(self) -> None:
        src = '#!/usr/bin/env toml\nname = "x"\n# bad\n'
        self.assertEqual(self.lines(toml_comments, src), [3])
    def test_yaml(self) -> None:
        src = (
            'name: "a # b"\n'
            "other: 'x # y'\n"
            "# full\n"
            "key: v # trail\n"
        )
        self.assertEqual(self.lines(yaml_comments, src), [3, 4])
    def test_justfile(self) -> None:
        src = "echo := 'a # b'\n# bad\nrun:\n    echo hi # trailing\n"
        self.assertEqual(self.lines(just_comments, src), [2, 4])
    def test_skip_rules_and_dispatch(self) -> None:
        self.assertIsNone(checker_for(Path("README.md")))
        self.assertIsNone(checker_for(Path("pkg/engine/samples/a.blood")))
        self.assertIsNone(checker_for(Path("pkg/text/languages.blood")))
        self.assertIsNone(checker_for(Path("data/a.blood")))
        self.assertIsNone(checker_for(Path("benchmarks/results/a.py")))
        self.assertIsNotNone(checker_for(Path("pkg/core/a.blood")))
        self.assertIsNotNone(checker_for(Path("scripts/a.sh")))
        self.assertIsNotNone(checker_for(Path("justfile")))

def self_test() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SelfTest)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Reject disallowed comments in git-tracked files."
    )
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    root = Path(
        subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    if args.paths:
        paths = []
        for path in args.paths:
            if path.is_absolute():
                try:
                    paths.append(path.relative_to(root))
                except ValueError:
                    paths.append(path)
            else:
                paths.append(path)
    else:
        paths = tracked_files(root)
    violations = list(scan(root, paths))
    for violation in violations:
        print(violation)
    if violations:
        return 1
    return 0
if __name__ == "__main__":
    sys.exit(main())
