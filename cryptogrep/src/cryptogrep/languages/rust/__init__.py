"""Resolve Rust associated calls using explicit lexical imports."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

from tree_sitter import Node

from ...catalog import Catalog
from ...model import FileScan, Location, SourceFile, Symbol, Syntax, UsageSite
from ...plugin import LanguagePlugin
from ...treesitter import matches, node_text


def imports(data: bytes, node: Node, prefix: str = "") -> Iterator[tuple[str, str]]:
    path = node.child_by_field_name("path")
    group = node.child_by_field_name("list")
    alias = node.child_by_field_name("alias")
    if group and path:
        yield from imports(data, group, prefix + node_text(data, path) + "::")
    elif node.type == "use_list":
        for child in node.named_children:
            yield from imports(data, child, prefix)
    elif alias and path:
        yield node_text(data, alias), prefix + node_text(data, path)
    elif node.type in ("identifier", "scoped_identifier"):
        full = prefix + node_text(data, node)
        yield full.split("::")[-1], full


def calls(
    data: bytes, root: Node, plugin: LanguagePlugin
) -> Iterator[tuple[Node, Node]]:
    """Look only at explicit paths, never expand or run a macro."""
    for match in matches(plugin.queries["rust"], root):
        if "call" in match:
            node = match["call"][0]
            yield node, node
            continue
        if node_text(data, match["macro"][0]) not in {
            "assert_eq",
            "assert_ne",
            "assert",
            "assert_snapshot",
            "debug_assert_eq",
            "format",
            "println",
            "print",
            "eprintln",
            "write",
            "writeln",
            "vec",
        }:
            continue
        stack = [match["tokens"][0]]
        while stack:
            tokens = stack.pop().children
            for i, group in enumerate(tokens):
                if group.type != "token_tree" or (i and tokens[i - 1].type == "!"):
                    continue
                stack.append(group)
                if (
                    i < 3
                    or tokens[i - 1].type != "identifier"
                    or tokens[i - 2].type != "::"
                    or group.children[0].type != "("
                ):
                    continue
                start = i - 1
                while (
                    start >= 2
                    and tokens[start - 1].type == "::"
                    and tokens[start - 2].type == "identifier"
                ):
                    start -= 2
                if start < i - 1:
                    yield tokens[start], tokens[i - 1]


class Plugin(LanguagePlugin):
    def scan_file(self, file: SourceFile, catalog: Catalog) -> FileScan:
        data, tree, _ = self.parse(file.path)
        sites: list[UsageSite] = []
        scopes: dict[Node, dict[str, str]] = {}
        for call, end in calls(data, tree.root_node, self):
            text = data[call.start_byte : end.end_byte].decode(
                "utf-8", errors="replace"
            )
            first, _, rest = text.partition("::")
            scope = call.parent
            full = text
            while scope:
                if scope.type in ("block", "source_file", "declaration_list"):
                    if scope not in scopes:
                        names: dict[str, str] = {}
                        for item in scope.named_children:
                            if item.type == "use_declaration":
                                arg = item.child_by_field_name("argument")
                                if arg:
                                    names.update(imports(data, arg))
                            elif item.type in (
                                "struct_item",
                                "enum_item",
                                "type_item",
                                "mod_item",
                                "union_item",
                            ):
                                name = item.child_by_field_name("name")
                                if name:
                                    names[node_text(data, name)] = ""
                        scopes[scope] = names
                    if first in scopes[scope]:
                        full = scopes[scope][first] + "::" + rest
                        break
                    if scope.parent and scope.parent.type == "mod_item":
                        break
                scope = scope.parent
            module, _, name = full.partition("::")
            symbol = Symbol(name, frozenset({module}))
            if catalog.declares(symbol):
                last = Location.from_node(file, data, end)
                sites.append(
                    UsageSite(
                        symbol,
                        text,
                        replace(
                            Location.from_node(file, data, call),
                            end_line=last.end_line,
                            end_column=last.end_column,
                        ),
                        syntax=Syntax.CALL,
                    )
                )
        return FileScan(sites, {file.path: self.digest(data)})
