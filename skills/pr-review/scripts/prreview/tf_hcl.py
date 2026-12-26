"""Structural HCL reader for the local snapshots. Never evaluate Terraform expressions."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import sys

IDENTIFIER = re.compile(r"[a-zA-Z_][a-zA-Z0-9_-]*")
VENDOR = Path(__file__).resolve().parents[1] / "engine/vendor/hcl"
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".deps/python"))
from lark import Lark, LarkError, Token, Tree


@lru_cache(maxsize=1)
def parser():
    return Lark(
        (VENDOR / "hcl2.lark").read_text(encoding="utf8"),
        parser="lalr",
        keep_all_tokens=True,
        propagate_positions=True,
        cache=False,
    )


@dataclass(frozen=True)
class Field:
    name: str
    line: int
    tokens: tuple[str, ...]
    lines: tuple[int, ...]

    def refs(self):
        """Yield actual traversals, ignoring literal text, comments and attribute suffixes."""
        t = self.tokens
        for i in range(len(t) - 2):
            if (
                t[i + 1] == "."
                and (not i or t[i - 1] != ".")
                and IDENTIFIER.fullmatch(t[i])
                and IDENTIFIER.fullmatch(t[i + 2])
            ):
                yield i, t[i], t[i + 2]


@dataclass
class Block:
    file: str
    line: int
    kind: str
    labels: tuple[str, ...]
    fields: dict[str, Field]
    shape: dict[str, tuple]

    @property
    def directory(self):
        return str(Path(self.file).parent)

    @property
    def key(self):
        return self.directory, self.kind, self.labels

    @property
    def ref(self):
        return f"repo/{self.file}:{self.line}"

    @property
    def signature(self):
        return {name: entry.tokens for name, entry in self.fields.items()}


def flatten(node, text):
    """Retain positions, and keep each literal atomic to avoid matching examples in strings."""
    if isinstance(node, Token):
        yield (str(node) if node.type == "STRING_CHARS" else str(node).strip()), node.line
    elif node.data == "string" and next(node.find_data("interpolation"), None) is not None:
        # Only genuine template expressions contain traversal tokens. Literal
        # text and escaped interpolation stay opaque, including embedded dots.
        for child in node.children:
            yield from flatten(child, text)
    elif node.data in (
        "string",
        "heredoc_template",
        "heredoc_template_trim",
        "int_lit",
        "float_lit",
    ):
        yield text[node.meta.start_pos : node.meta.end_pos], node.meta.line
    elif node.data != "new_line_or_comment":
        for x in node.children:
            yield from flatten(x, text)


def statements(body):
    for x in body.children:
        if isinstance(x, Tree) and x.data in ("attribute", "block"):
            yield x


def unpack(node, text):
    pieces = [
        x
        for x in node.children
        if isinstance(x, Tree) and x.data in ("identifier", "string", "body")
    ]
    *labels, body = pieces
    return tuple(text[x.meta.start_pos : x.meta.end_pos].strip('"') for x in labels), body


def collect(body, text, fields, shape, prefix=""):
    serial = {}
    for x in statements(body):
        if x.data == "block":
            labels, child = unpack(x, text)
            name = labels[1] if labels[0] == "dynamic" and len(labels) == 2 else labels[0]
            serial[name] = idx = serial.get(name, 0) + 1
            if not prefix:
                shape[name + "{}"] = ("block",)
            collect(child, text, fields, shape, f"{prefix}{name}[{idx}].")
            continue
        name, _, expr = x.children
        k = str(name.children[0])
        tokens, lines = zip(*flatten(expr, text))
        entry = Field(prefix + k, x.meta.line, tokens, lines)
        fields[entry.name] = entry
        if not prefix:
            shape[k] = tokens if k in ("count", "for_each") else ("present",)


@lru_cache(maxsize=256)
def read_blocks(file, text):
    result = []
    try:
        text = text.replace("\r\n", "\n")
        body = parser().parse(text + "\n").children[0]
        for node in statements(body):
            if node.data != "block":
                continue
            (kind, *labels), child = unpack(node, text)
            if (kind, len(labels)) not in {
                ("resource", 2),
                ("module", 1),
                ("variable", 1),
                ("output", 1),
                ("locals", 0),
            }:
                continue
            fields, shape = {}, {}
            collect(child, text, fields, shape)
            result.append(Block(file, node.meta.line, kind, tuple(labels), fields, shape))
    except (LarkError, RecursionError, ValueError, IndexError):
        # Never echo snippets from the parser's exception.
        return None
    return tuple(result)
