"""Local, static evidence. Never execute a repository or store call arguments."""

import json
import os
import re
from collections import defaultdict, deque
from functools import lru_cache
from pathlib import Path

import policy
from cryptogrep.treesitter import Grammar

ROUTINES = {
    "function_declaration",
    "function_definition",
    "function_item",
    "method_declaration",
    "method_definition",
    "constructor_declaration",
    "arrow_function",
    "function_expression",
    "func_literal",
    "lambda",
    "lambda_expression",
    "closure_expression",
    "init_declaration",
}
CALLS = {"call_expression", "call", "method_invocation"}
VERBS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "ANY"}
DIRECT = {
    "crypto/rsa",
    "crypto/ecdsa",
    "crypto/ed25519",
    "crypto/aes",
    "crypto/des",
    "crypto/md5",
    "crypto/sha1",
    "crypto/sha256",
    "crypto/sha512",
    "crypto/sha3",
    "hashlib",
}
# Only these default rules are unambiguous without runtime arguments.
FIXED = {
    "crypto/sha256": {"New": "SHA-256", "Sum256": "SHA-256"},
    "crypto/sha512": {"New": "SHA-512", "Sum512": "SHA-512"},
    "crypto/sha1": {"New": "SHA-1", "Sum": "SHA-1"},
    "crypto/md5": {"New": "MD5", "Sum": "MD5"},
    "crypto/aes": {"NewCipher": "AES"},
}


@lru_cache
def grammars():
    return {
        "." + suffix: (lang, g)
        for lang, catalog in policy.catalogs().items()
        for g, suffixes in catalog["grammars"].items()
        for suffix in suffixes
    }


def field(node, key):
    return node.child_by_field_name(key) if node else None


def text(node, limit=180):
    if node is None or node.end_byte - node.start_byte > limit:
        return ""
    return node.text.decode("utf8", "replace")


def parents(node):
    while node:
        yield node
        node = node.parent


def walk(node):
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(reversed(n.named_children))


def owner(node):
    return next((n for n in parents(node) if n.type in ROUTINES), None)


def function_name(fn):
    name = text(field(fn, "name"))
    if not name and fn.type in {
        "arrow_function",
        "function_expression",
        "closure_expression",
    }:
        name = text(field(fn.parent, "name"))
    if not name and field(fn, "declarator"):
        name = text(field(field(fn, "declarator"), "declarator"))
    if not name:
        return "匿名函数"
    receiver = field(fn, "receiver")
    if receiver:
        typ = next((text(n) for n in walk(receiver) if n.type == "type_identifier"), "")
        if typ:
            return typ + "." + name
    for node in parents(fn.parent):
        if node.type in {
            "class_definition",
            "class_declaration",
            "impl_item",
            "object_declaration",
        }:
            prefix = text(field(node, "name") or field(node, "type"))
            if prefix:
                return prefix + "." + name
    return name


def route(call):
    """Only take a literal path and a simple registration or annotation."""
    name = text(field(call, "function") or field(call, "name")).split(".")[-1]
    args = field(call, "arguments")
    if not args or not args.named_child_count:
        return ""
    literal = text(args.named_children[0])
    if "${" in literal or not re.fullmatch(
        r"""(["'`])(?:[A-Z]+ )?/[^"'`?#\s]*\1""", literal
    ):
        return ""
    path = literal[1:-1]
    method = name.removesuffix("Mapping").upper()
    if name in {
        "HandleFunc",
        "Handle",
        "route",
        "RequestMapping",
        "Path",
        "use",
        "all",
    }:
        return path if " " in path else "HTTP " + path
    return method + " " + path if method in VERBS else ""


def declarations(root, lang):
    imports = {}
    if root.has_error:
        return imports
    shadow = set()
    for n in walk(root):
        if lang == "go" and n.type == "import_spec":
            path = text(field(n, "path")).strip('"`')
            alias = text(field(n, "name")) or path.split("/")[-1]
            if alias in imports:
                shadow.add(alias)
            imports[alias] = path
        elif lang == "python" and n.type == "import_statement" and n.parent == root:
            for child in n.named_children:
                name = text(field(child, "name") or child)
                alias = text(field(child, "alias")) or name
                if alias in imports:
                    shadow.add(alias)
                imports[alias] = name
        elif n.type == "identifier" and n.parent.type not in {
            "selector_expression",
            "attribute",
            "dotted_name",
            "aliased_import",
        }:
            shadow.add(text(n))
        elif lang == "python" and n.type == "wildcard_import":
            return {}
        elif (
            lang == "python"
            and n.type == "assignment"
            and field(n, "left")
            and field(n, "left").type == "attribute"
        ):
            shadow.add(text(field(field(n, "left"), "object")))
        elif lang == "python" and n.type == "import_from_statement":
            shadow.update(
                text(child) for child in walk(n) if child.type == "identifier"
            )
    return {a: m for a, m in imports.items() if a not in shadow}


def evidence(hit, node, lang, imports):
    """A high rating concerns algorithm identity only, not execution or secure use."""
    if hit["alg"] in {"未知", "Unknown", ""}:
        return "低", "参数或算法未解析"
    if hit["alg"] != hit["engine_alg"]:
        return "中", "本地规则或历史结果，需核对原始证据"
    module, symbol = hit["module"], hit["symbol"]
    if module not in DIRECT or not node or lang not in {"go", "python"}:
        return "中", "引擎已分类，未满足直接引用规则"
    ref = next(
        (
            n
            for n in parents(node)
            if n.type in {"qualified_type", "selector_expression", "attribute"}
        ),
        None,
    )
    if not ref or ref.has_error or not ref.parent or ref.parent.has_error:
        return "中", "缺少直接引用证据"
    base, _, member = text(ref).partition(".")
    if imports.get(base) != module or member != symbol:
        return "中", "引用来源不唯一或经由封装"
    typed = ref.type == "qualified_type" and symbol in {"PublicKey", "PrivateKey"}
    called = ref.parent.type in CALLS and field(ref.parent, "function") == ref
    if not (called or typed):
        return "中", "引用未解析为直接调用或密钥类型"
    catalog = (
        policy.catalogs()[lang]["libs"]
        .get(hit["lib"], {})
        .get("modules", {})
        .get(module, {})
    )
    mapping = catalog.get("symbols", {}).get(symbol, {})
    fixed = mapping.get("algorithm") or FIXED.get(module, {}).get(symbol)
    if (
        called
        and module == "crypto/rsa"
        and symbol in {"SignPSS", "VerifyPSS", "SignPKCS1v15", "VerifyPKCS1v15"}
    ):
        pos = 3 if symbol.startswith("Sign") else 2
        args = field(ref.parent, "arguments").named_children
        if len(args) >= pos:
            pkg, _, digest = text(args[pos - 1]).partition(".")
            digest_name = {
                "SHA256": "SHA-256",
                "SHA384": "SHA-384",
                "SHA512": "SHA-512",
                "SHA1": "SHA-1",
            }.get(digest)
            if (
                fixed
                and digest_name
                and imports.get(pkg) == "crypto"
                and hit["alg"] == fixed + "-" + digest_name
            ):
                return (
                    "高",
                    f"crypto/rsa.{symbol} 与第 {pos} 个参数 crypto.{digest} 均为显式引用",
                )
    if fixed == hit["alg"]:
        return "高", f"{module}.{symbol} 的导入与固定算法映射一致" + (
            "，仅为类型引用" if typed else "，直接调用"
        )
    return "中", "算法取决于参数、对象或运行环境"


def go_package(root, rel):
    """Use the closest go.mod. Never resolve dependencies or run Go tooling."""
    folder = (root / rel).parent
    for parent in (folder, *folder.parents):
        if not parent.is_relative_to(root):
            break
        config = parent / "go.mod"
        if (
            config.is_file()
            and not config.is_symlink()
            and config.stat().st_size < 1000000
        ):
            match = re.search(rb'(?m)^module[ \t]+"?([^\s"]+)', config.read_bytes())
            if match:
                return (Path(match[1].decode()) / folder.relative_to(parent)).as_posix()
    return ""


def go_resolver(tree, namespace):
    aliases = {}
    for decl in tree.named_children:
        if decl.type != "import_declaration":
            continue
        for n in walk(decl):
            if n.type == "import_spec":
                module = text(field(n, "path")).strip('"`')
                alias = text(field(n, "name")) or module.split("/")[-1]
                aliases[alias] = module

    @lru_cache(None)
    def parameters(fn):
        types = {}
        for key in ("receiver", "parameters"):
            arglist = field(fn, key)
            if not arglist:
                continue
            for arg in arglist.named_children:
                value = text(field(arg, "type")).lstrip("*")
                types[text(field(arg, "name"))] = value
        return types

    def resolve(fn, expr):
        if expr.isidentifier():
            return namespace, expr
        if not re.fullmatch(r"\w+\.\w+", expr):
            return None
        prefix, member = expr.split(".")
        typ = parameters(fn).get(prefix)
        if typ:
            if "." in typ:
                package, _, receiver = typ.partition(".")
                if package in aliases:
                    return ("import", aliases[package]), receiver + "." + member
            return namespace, typ + "." + member
        if prefix in aliases:
            return ("import", aliases[prefix]), member
        return None

    return resolve


def add_go_files(root, files):
    """Bound additional parsing. Skip vendored copies and generated stubs."""
    if not any(p.endswith(".go") for p in files):
        return
    size = 0
    count = 0
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(
            s
            for s in dirs
            if s not in {"vendor", "node_modules", "third_party", "testdata"}
            and not s.startswith(".")
        )
        for filename in sorted(names):
            if not filename.endswith(".go") or filename.endswith(
                ("_test.go", ".pb.go")
            ):
                continue
            path = Path(base) / filename
            rel = str(path.relative_to(root))
            if rel in files or path.is_symlink():
                continue
            try:
                n = path.stat().st_size
            except OSError:
                continue
            if n > 1000000:
                continue
            if count >= 2400 or size + n > 32000000:
                return
            size += n
            count += 1
            files[rel] = []


def readunit(path, tree, hits, lang, graph, source, root):
    namespace = path
    if lang == "go":
        package = next(
            (text(x) for x in tree.named_children if x.type == "package_clause"), ""
        )
        namespace = (str(Path(path).parent), package, path.endswith("_test.go"))
        resolve = go_resolver(tree, namespace)
        module = (
            go_package(root, path)
            if "vendor" not in Path(path).parts and not namespace[-1]
            else ""
        )

    def key(n):
        return (path, n.start_byte)

    funcs, definitions, edges, routes, registrations = graph
    for n in walk(tree):
        if n.type in ROUTINES:
            name = function_name(n)
            k = key(n)
            funcs[k] = {
                "name": name,
                "file": path,
                "line": n.start_point[0] + 1,
                "offset": n.start_byte,
            }
            scope = n.parent
            if scope.type in {"decorated_definition", "export_statement"}:
                scope = scope.parent
            if scope.type == "variable_declarator":
                scope = scope.parent.parent
            if (
                name.isidentifier()
                and scope
                and scope.type in {"module", "source_file", "program"}
            ):
                definitions[namespace, name].append(k)
            if lang == "go" and n.type in {
                "method_declaration",
                "function_declaration",
            }:
                if "." in name:
                    definitions[namespace, name].append(k)
                if module:
                    definitions[("import", module), name].append(k)
            if n.parent.type == "decorated_definition":
                for deco in n.parent.named_children:
                    if deco.type == "decorator" and deco.named_child_count:
                        url = route(deco.named_children[0])
                        if url:
                            routes[k].append((url, path, deco.start_point[0] + 1))
            if lang == "java":
                for mod in n.named_children:
                    if mod.type == "modifiers":
                        for a in mod.named_children:
                            url = route(a) if a.type == "annotation" else ""
                            if url:
                                routes[k].append((url, path, a.start_point[0] + 1))
        elif n.type in CALLS:
            fn = owner(n.parent)
            callee = text(field(n, "function"))
            if (
                fn
                and callee.isidentifier()
                and lang in {"python", "javascript", "rust"}
            ):
                edges.append((key(fn), (namespace, callee)))
            if lang == "go" and fn and (target := resolve(fn, callee)):
                edges.append((key(fn), target))
            url = route(n) if lang in {"go", "javascript"} else ""
            if url:
                args = field(n, "arguments").named_children
                if len(args) < 2:
                    continue
                handler = args[-1]
                binding = (url, path, n.start_point[0] + 1)
                if handler.type in ROUTINES:
                    routes[key(handler)].append(binding)
                elif lang == "go" and (target := resolve(fn, text(handler))):
                    registrations.append((target, binding))
                elif handler.type == "identifier":
                    registrations.append(((namespace, text(handler)), binding))
    if not hits:
        return
    imports = declarations(tree, lang) if lang in {"python", "go"} else {}
    lines = source.split(b"\n")
    for h in hits:
        line = h["line"] - 1
        if line < 0 or line >= len(lines):
            continue
        column = len(lines[line].decode("utf8", "replace")[: h["col"] - 1].encode())
        node = tree.descendant_for_point_range((line, column), (line, column))
        if not node:
            continue
        fn = owner(node)
        level, reason = evidence(h, node, lang, imports)
        info = h["info"]
        info.update(confidence=level, reason=reason, language=lang)
        if fn:
            info["function"] = funcs[key(fn)]
            info["_key"] = key(fn)
        if "usage" not in info:
            info["usage"] = next(
                (
                    {
                        "qualified_type": "类型引用",
                        "call_expression": "调用",
                        "call": "调用",
                        "method_invocation": "调用",
                    }[a.type]
                    for a in parents(node)
                    if a.type in CALLS | {"qualified_type"}
                ),
                "引用",
            )


def analyze(root, records):
    """Follow unambiguous local function names only. Limit extra Go files and paths."""
    files = defaultdict(list)
    for h in records:
        h.setdefault("info", {}).update(confidence="低", reason="缺少源码或定位证据")
        files[h["path"]].append(h)
    add_go_files(root, files)
    funcs, defs, edges, routes, refs = {}, defaultdict(list), [], defaultdict(list), []
    parsers = {}
    for rel, hits in files.items():
        src = root / rel
        try:
            if (
                not src.resolve().is_relative_to(root)
                or src.is_symlink()
                or not src.is_file()
                or src.stat().st_size > 4000000
            ):
                continue
            lang, grammar = grammars()[src.suffix]
            if grammar not in parsers:
                parsers[grammar] = Grammar(grammar)
            source = src.read_bytes()
            tree = parsers[grammar].parse(source)
            readunit(
                rel,
                tree.root_node,
                hits,
                lang,
                (funcs, defs, edges, routes, refs),
                source,
                root,
            )
        except (KeyError, ValueError, RuntimeError, OSError, IndexError, UnicodeError):
            continue
    for name, binding in refs:
        if len(defs[name]) == 1:
            routes[defs[name][0]].append(binding)
    callers = defaultdict(set)
    for src, name in edges:
        if len(defs[name]) == 1 and src in funcs:
            callers[defs[name][0]].add(src)

    @lru_cache(None)
    def trace(start):
        result = []
        queue = deque([[start]])
        seen = set()
        while queue and len(seen) < 100 and len(result) < 16:
            chain = queue.popleft()
            k = chain[-1]
            if k in seen:
                continue
            seen.add(k)
            for url, path, line in routes[k][: 16 - len(result)]:
                result.append(
                    {
                        "route": url,
                        "file": path,
                        "line": line,
                        "chain": [funcs[f] for f in reversed(chain)],
                    }
                )
            if len(chain) < 5:
                queue.extend(
                    chain + [f] for f in sorted(callers[k])[:60] if f not in seen
                )
        return result

    for h in records:
        info = h["info"]
        key = info.pop("_key", None)
        if key:
            info["routes"] = trace(key)
            info["callers"] = [funcs[f] for f in sorted(callers[key])[:12]]


def present(row):
    r = dict(row)
    info = json.loads(r.pop("detail", None) or "{}")
    if r["rev"] and r["effective"] != r["alg"]:
        info["reason"] = "以下依据仅针对引擎原判。" + info.get("reason", "")
    if not r["rev"] and info.get("confidence") == "高":
        r["status"] = "自动确认"
    r.update(info)
    return r
