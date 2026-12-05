#!/usr/bin/env python3
"""ASCII sweep for VoxelMill source and documentation.

Modes (exactly one):

  --fix PATH...          rewrite comments/docstrings (code) and dashes,
                         quotes, ellipses (docs) to the house ASCII forms
  --check PATH...        exit 1 and list violations
  --diff                 check the ADDED lines of ``git diff --cached``
                         read from stdin
  --message FILE         fail on any non-ASCII byte in a commit message
  --write-allowlist      regenerate tests/data/ascii_allowlist.json

Code rules: comments, docstrings and identifiers must be pure ASCII.
Non-docstring string literals may stay non-ASCII only when they are listed
in the allowlist (keyed by repo-relative path, value = literal source text).
Middle dots are never converted automatically; they are reported so that
each one can be judged by hand (separator -> " | ", math -> kept in docs).

This file is ASCII only: every non-ASCII character is written as a \\u escape.
"""

from __future__ import annotations

import argparse
import ast
import bisect
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ALLOWLIST_PATH = REPO / "tests" / "data" / "ascii_allowlist.json"

CODE_PREFIXES = ("src/", "tests/", "scripts/", "native/", "packaging/", ".github/")
CODE_EXTS = {".py", ".cpp", ".h", ".hpp", ".c", ".cmake", ".yml", ".yaml",
             ".toml", ".sh", ".ps1", ".cmd", ".spec"}

# Code replacement table (applied to comments and docstrings only).
CODE_TABLE = {
    "\u2014": "--",      # em dash
    "\u2026": "...",     # ellipsis
    "\u2192": "->",      # rightwards arrow
    "\u2190": "<-",      # leftwards arrow
    "\u2194": "<->",     # left-right arrow
    "\u00d7": "x",       # multiplication sign
    "\u00b2": "2",       # superscript two
    "\u00b3": "3",       # superscript three
    "\u00b0": " deg",    # degree sign
    "\u00b5": "u",       # micro sign
    "\u2264": "<=",
    "\u2265": ">=",
    "\u2248": "~",
    "\u00b1": "+/-",
    "\u2212": "-",       # minus sign
    "\u00f7": "/",
    "\u2013": "-",       # en dash
    "\u25cf": "*",       # black circle
    "\u20ac": "EUR",
    "\u2018": "'",       # curly quotes
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
}

# Documentation replacement table (en dash is handled separately).
DOC_TABLE = {
    "\u2014": "--",
    "\u2026": "...",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
}

MIDDLE_DOT = "\u00b7"
EN_DASH = "\u2013"
DOC_BAD = re.compile("[\u2014\u2026\u2018\u2019\u201c\u201d]")
NON_ASCII = re.compile(r"[^\x00-\x7f]")


# --------------------------------------------------------------------------
# file discovery and classification
# --------------------------------------------------------------------------

def rel_path(path) -> str:
    p = Path(path)
    if not p.is_absolute():
        p = REPO / p
    p = p.resolve()
    try:
        return p.relative_to(REPO).as_posix()
    except ValueError:
        return p.as_posix()


def is_code_path(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    if rel in ("pyproject.toml", "CMakeLists.txt"):
        return True
    if not rel.startswith(CODE_PREFIXES):
        return False
    return os.path.splitext(name)[1] in CODE_EXTS or name == "CMakeLists.txt"


def code_files() -> list[str]:
    """Tracked code files in scope (includes files other agents are editing)."""
    out = subprocess.run(["git", "ls-files"], cwd=REPO, check=True,
                         capture_output=True, text=True).stdout.split("\n")
    return sorted(rel for rel in out if rel and is_code_path(rel))


def doc_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "*.md"], cwd=REPO, check=True,
                         capture_output=True, text=True).stdout.split("\n")
    return sorted(rel for rel in out if rel)


def style_of(rel: str):
    name = rel.rsplit("/", 1)[-1]
    ext = os.path.splitext(name)[1]
    if ext == ".md":
        return "doc"
    if ext in (".py", ".spec"):
        return "python"
    if ext in (".cpp", ".h", ".hpp", ".c"):
        return "c"
    if ext == ".cmd":
        return "cmd"
    if ext == ".ps1":
        return "ps1"
    if name == "CMakeLists.txt" or ext == ".cmake":
        return "cmake"
    if ext in (".yml", ".yaml", ".toml", ".sh"):
        return "hash"
    return None


def load_allowlist() -> dict[str, set[str]]:
    if not ALLOWLIST_PATH.exists():
        return {}
    data = json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))
    return {k: set(v) for k, v in data.items()}


# --------------------------------------------------------------------------
# region scanners
# --------------------------------------------------------------------------

class _Lines:
    def __init__(self, src: str):
        self.src = src
        self.starts = [0]
        for m in re.finditer("\n", src):
            self.starts.append(m.end())

    def char_offset(self, row: int, col: int) -> int:
        return self.starts[row - 1] + col

    def byte_offset(self, row: int, bcol: int) -> int:
        end = self.starts[row] if row < len(self.starts) else len(self.src)
        line = self.src[self.starts[row - 1]:end]
        return self.starts[row - 1] + len(line.encode("utf-8")[:bcol].decode("utf-8"))


def _python_spans(src: str):
    lines = _Lines(src)
    tree = ast.parse(src)
    doc = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                doc.append((lines.byte_offset(first.lineno, first.col_offset),
                            lines.byte_offset(first.end_lineno, first.end_col_offset)))
    doc.sort()
    doc_starts = [d[0] for d in doc]

    def in_doc(pos):
        i = bisect.bisect_right(doc_starts, pos) - 1
        return i >= 0 and doc[i][0] <= pos < doc[i][1]

    spans = []
    fstack = []
    fstring_start = getattr(tokenize, "FSTRING_START", None)
    fstring_end = getattr(tokenize, "FSTRING_END", None)
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        s = lines.char_offset(*tok.start)
        e = lines.char_offset(*tok.end)
        if tok.type == tokenize.COMMENT:
            spans.append((s, e, "comment"))
        elif tok.type == tokenize.NAME:
            if not tok.string.isascii():
                spans.append((s, e, "identifier"))
        elif tok.type == tokenize.STRING:
            # Python 3.12+ yields the strings nested in an f-string's fields as
            # their own tokens; the enclosing f-string span already covers them.
            if not fstack:
                spans.append((s, e, "docstring" if in_doc(s) else "literal"))
        elif fstring_start is not None and tok.type == fstring_start:
            fstack.append(s)
        elif fstring_end is not None and tok.type == fstring_end:
            fs = fstack.pop()
            if not fstack:
                spans.append((fs, e, "literal"))
    return spans


def _c_spans(src: str):
    spans, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c in "\"'":
            j = i + 1
            while j < n and src[j] != c:
                if src[j] == "\\":
                    j += 1
                elif src[j] == "\n":
                    break
                j += 1
            i = j + 1
            continue
        if src.startswith("//", i):
            end = src.find("\n", i)
            end = n if end < 0 else end
            spans.append((i, end))
            i = end
            continue
        if src.startswith("/*", i):
            end = src.find("*/", i + 2)
            end = n if end < 0 else end + 2
            spans.append((i, end))
            i = end
            continue
        i += 1
    return spans


def _cmd_spans(src: str):
    spans, pos = [], 0
    for line in src.split("\n"):
        stripped = line.lstrip(" \t")
        if stripped.startswith("::") or stripped[:4].upper() in ("REM ", "REM\t") \
                or stripped.upper() == "REM":
            spans.append((pos, pos + len(line)))
        pos += len(line) + 1
    return spans


def _hash_spans(src: str, flavor: str):
    spans, i, n = [], 0, len(src)
    quote = None
    while i < n:
        c = src[i]
        if quote is not None:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in "\"'" and (i == 0 or src[i - 1] in " \t\r\n([{,:="):
            quote = c
            i += 1
            continue
        if flavor == "ps1" and src.startswith("<#", i):
            end = src.find("#>", i + 2)
            end = n if end < 0 else end + 2
            spans.append((i, end))
            i = end
            continue
        if flavor == "cmake" and src.startswith("#[[", i):
            end = src.find("]]", i + 3)
            end = n if end < 0 else end + 2
            spans.append((i, end))
            i = end
            continue
        if c == "#" and (i == 0 or src[i - 1] in " \t\r\n"):
            end = src.find("\n", i)
            end = n if end < 0 else end
            spans.append((i, end))
            i = end
            continue
        i += 1
    return spans


def regions(rel: str, src: str):
    """Sorted (start, end, kind) regions that hold non-ASCII text.

    kind is one of: comment, docstring, identifier (must be ASCII),
    literal (string literal, allowlist-checked), code (other text on a
    non-Python line, allowlist-checked by line text).
    """
    style = style_of(rel)
    if style == "python":
        spans = _python_spans(src)
    else:
        if style == "c":
            raw = _c_spans(src)
        elif style == "cmd":
            raw = _cmd_spans(src)
        else:
            raw = _hash_spans(src, style or "hash")
        spans = [(s, e, "comment") for s, e in raw]
    spans.sort()
    starts = [s for s, _, _ in spans]
    out = [(s, e, k) for s, e, k in spans if not src[s:e].isascii()]
    seen_lines = set()
    for m in NON_ASCII.finditer(src):
        pos = m.start()
        idx = bisect.bisect_right(starts, pos) - 1
        if idx >= 0 and spans[idx][0] <= pos < spans[idx][1]:
            continue
        ls = src.rfind("\n", 0, pos) + 1
        le = src.find("\n", pos)
        le = len(src) if le < 0 else le
        if ls not in seen_lines:
            seen_lines.add(ls)
            out.append((ls, le, "code"))
    out.sort()
    return out


def _translate(text: str, table: dict) -> str:
    return "".join(table.get(ch, ch) if ord(ch) > 127 else ch for ch in text)


def _line_of(src: str, pos: int) -> int:
    return src.count("\n", 0, pos) + 1


def _line_text(src: str, pos: int) -> str:
    ls = src.rfind("\n", 0, pos) + 1
    le = src.find("\n", pos)
    le = len(src) if le < 0 else le
    return src[ls:le].strip()[:140]


def _char_name(ch: str) -> str:
    import unicodedata
    return "U+%04X %s" % (ord(ch), unicodedata.name(ch, "?"))


# --------------------------------------------------------------------------
# docs
# --------------------------------------------------------------------------

def doc_fix_text(text: str) -> str:
    text = _translate(text, DOC_TABLE)
    # An en dash between two digits is a numeric range and stays.
    return re.sub(r"(?<!\d)\u2013|\u2013(?!\d)", "--", text)


def doc_violations(rel: str, src: str) -> list[str]:
    out = []
    for lineno, line in enumerate(src.split("\n"), 1):
        for m in DOC_BAD.finditer(line):
            out.append("%s:%d: %s not allowed in docs" % (rel, lineno, _char_name(m.group())))
    return out


# --------------------------------------------------------------------------
# modes
# --------------------------------------------------------------------------

def _report_middle_dots(rel: str, src: str, regs) -> list[str]:
    notes = []
    for m in re.finditer(re.escape(MIDDLE_DOT), src):
        pos = m.start()
        kind = "code"
        for s, e, k in regs:
            if s <= pos < e:
                kind = k
                break
        notes.append("%s:%d: middle dot (%s) -- judge by hand: %s"
                     % (rel, _line_of(src, pos), kind, _line_text(src, pos)))
    return notes


def fix_file(path: Path) -> list[str]:
    rel = rel_path(path)
    style = style_of(rel)
    if style is None:
        return ["%s: skipped (not a code or doc file)" % rel]
    src = path.read_text(encoding="utf-8")
    notes = []
    if style == "doc":
        new = doc_fix_text(src)
        notes += ["%s: en dash kept as numeric range: line %d"
                  % (rel, _line_of(src, m.start()))
                  for m in re.finditer(r"(?<=\d)\u2013(?=\d)", src)]
        regs = []
    else:
        regs = regions(rel, src)
        edits = []
        for s, e, kind in regs:
            if kind in ("comment", "docstring"):
                seg = src[s:e]
                repl = _translate(seg, CODE_TABLE)
                if repl != seg:
                    edits.append((s, e, repl))
        new = src
        for s, e, repl in reversed(edits):
            new = new[:s] + repl + new[e:]
        if style == "python":
            ast.parse(new)  # refuse to write a file that no longer parses
    if new != src:
        path.write_text(new, encoding="utf-8")
        notes.insert(0, "%s: rewritten" % rel)
    else:
        notes.insert(0, "%s: no change" % rel)
    # residual reports (after the fix)
    if style != "doc":
        regs_after = regions(rel, new)
        for s, e, kind in regs_after:
            if kind in ("identifier", "comment", "docstring"):
                for m in NON_ASCII.finditer(new, s, e):
                    notes.append("%s:%d: %s not auto-fixed (%s): %s"
                                 % (rel, _line_of(new, m.start()), _char_name(m.group()),
                                    kind, _line_text(new, m.start())))
            else:
                notes.append("%s:%d: non-ASCII %s kept, check allowlist: %s"
                             % (rel, _line_of(new, s), kind, new[s:e].strip()[:120]))
        notes += _report_middle_dots(rel, new, regs_after)
    else:
        notes += _report_middle_dots(rel, new, [])
    return notes


def check_file(path) -> list[str]:
    rel = rel_path(path)
    style = style_of(rel)
    p = Path(path) if Path(path).is_absolute() else REPO / path
    if style is None:
        return []
    src = p.read_text(encoding="utf-8")
    if style == "doc":
        return doc_violations(rel, src)
    out = []
    if style == "python":
        try:
            ast.parse(src)
        except SyntaxError as exc:
            return ["%s:%s: syntax error: %s" % (rel, exc.lineno, exc.msg)]
    allow = load_allowlist().get(rel, set())
    for s, e, kind in regions(rel, src):
        text = src[s:e]
        if kind in ("comment", "docstring", "identifier"):
            for m in NON_ASCII.finditer(text):
                out.append("%s:%d: %s non-ASCII in %s: %s"
                           % (rel, _line_of(src, s + m.start()), _char_name(m.group()),
                              kind, _line_text(src, s + m.start())))
        else:
            key = text.strip()
            if key not in allow:
                out.append("%s:%d: non-ASCII %s not in allowlist: %s"
                           % (rel, _line_of(src, s), kind, key[:120]))
    return out


def diff_check(stdin_text: str) -> list[str]:
    out = []
    current = None
    lineno = 0
    for line in stdin_text.split("\n"):
        if line.startswith("+++ "):
            target = line[4:].strip()
            current = target[2:] if target.startswith("b/") else None
            continue
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) - 1 if m else 0
            continue
        if current is None or line.startswith("---"):
            continue
        if line.startswith("+"):
            lineno += 1
            body = line[1:]
            style = style_of(current)
            if style == "doc":
                for m in DOC_BAD.finditer(body):
                    out.append("%s:%d: %s added" % (current, lineno, _char_name(m.group())))
            elif style is not None:
                for m in NON_ASCII.finditer(body):
                    out.append("%s:%d: %s added (review if a string literal)"
                               % (current, lineno, _char_name(m.group())))
        elif line.startswith(" "):
            lineno += 1
    return out


def message_check(path: Path) -> list[str]:
    out = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
        for m in NON_ASCII.finditer(line):
            out.append("%s:%d: %s in commit message" % (path, lineno, _char_name(m.group())))
    return out


def write_allowlist() -> int:
    data = {}
    for rel in code_files():
        src = (REPO / rel).read_text(encoding="utf-8")
        try:
            regs = regions(rel, src)
        except SyntaxError as exc:
            print("cannot parse %s: %s" % (rel, exc), file=sys.stderr)
            return 1
        lits = sorted({src[s:e].strip() for s, e, k in regs if k in ("literal", "code")})
        if lits:
            data[rel] = lits
    ALLOWLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    ALLOWLIST_PATH.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n",
                              encoding="ascii")
    total = sum(len(v) for v in data.values())
    print("wrote %s: %d files, %d literals" % (rel_path(ALLOWLIST_PATH), len(data), total))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fix", nargs="+", metavar="PATH")
    mode.add_argument("--check", nargs="+", metavar="PATH")
    mode.add_argument("--diff", action="store_true")
    mode.add_argument("--message", metavar="FILE")
    mode.add_argument("--write-allowlist", action="store_true")
    args = ap.parse_args(argv)

    if args.fix:
        for p in args.fix:
            for note in fix_file(Path(p) if Path(p).is_absolute() else REPO / p):
                print(note)
        return 0
    if args.check:
        problems = []
        for p in args.check:
            problems += check_file(p)
        for line in problems:
            print(line)
        return 1 if problems else 0
    if args.diff:
        found = diff_check(sys.stdin.read())
        for line in found:
            print(line)
        return 1 if found else 0
    if args.message:
        found = message_check(Path(args.message))
        for line in found:
            print(line)
        return 1 if found else 0
    return write_allowlist()


if __name__ == "__main__":
    sys.exit(main())
