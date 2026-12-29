"""永久性 AST 架构 DAG 与分层隔离 CI 门禁。

经 Python ``ast`` 扫描 ``src/texlate/**/*.py``（同时覆盖静态 ``Import`` /
``ImportFrom`` 与动态 ``importlib.import_module("texlate...")`` 字符串字面量），
强门禁以下 5 条不可退让的 Clean-Slate 架构不变量：

1. L0 纯净性：``core`` 零导入任何其他 ``texlate.*`` 包；
2. 零包级循环依赖：全顶层包/模块 Tarjan SCC 均无大小 >1 的强连通分量；
3. L1 严格隔离：``compile`` / ``latex`` / ``arxiv`` / ``formats`` / ``llm``
   各禁止跨向非法同层/上层包；
4. 常青模块零 PEP 562 ``def __getattr__`` 门面；
5. 废弃历史模块/目录（``patchseams.py`` / ``textutil/`` / ``chunk.py`` /
   ``redlines.py`` / ``logsetup.py`` / ``texlog.py``）永久清零。
"""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import pytest

SRC_ROOT: Final = Path(__file__).resolve().parent.parent / "src" / "texlate"

#: L1 隔离禁令表：包名 → 禁止依赖的顶层包名集合（含上层 L2 ``pipeline`` 与 L3 ``server``/``cli``）。
L1_FORBIDDEN: Final[dict[str, frozenset[str]]] = {
    "llm": frozenset(
        {"arxiv", "latex", "compile", "formats", "pipeline", "server", "cli"}
    ),
    "compile": frozenset(
        {
            "arxiv",
            "llm",
            "formats",
            "pipeline",
            "repair",
            "pipecore",
            "server",
            "cli",
            "e2e",
        }
    ),
    "latex": frozenset(
        {"arxiv", "llm", "compile", "formats", "pipeline", "server", "cli"}
    ),
    "arxiv": frozenset(
        {"latex", "llm", "compile", "formats", "pipeline", "server", "cli"}
    ),
    "formats": frozenset(
        {
            "arxiv",
            "latex",
            "compile",
            "pipeline",
            "repair",
            "pipecore",
            "e2e",
            "validate",
            "server",
            "cli",
        }
    ),
}

#: L2 隔离禁令表：唯一编排层 ``pipeline`` 严禁依赖 L3（``server`` / ``cli``）。
L2_FORBIDDEN: Final[dict[str, frozenset[str]]] = {
    "pipeline": frozenset({"server", "cli"}),
}

#: 必须永久不存在的历史文件/目录（相对 ``src/texlate/``）。
FORBIDDEN_PATHS: Final = (
    "compile/patchseams.py",
    "core/nets.py",
    "compile/fixloop",
    "compile/normalize",
    "compile/inject.py",
    "compile/cjkmap.py",
    "compile/loginfo.py",
    "compile/logparse.py",
    "compile/_yamlish.py",
    "compile/engine/_tectonic.py",
    "compile/engine/_xelatex",
    "validate",
    "channels",
    "xlat",
    "export",
    "llm/pipeline",
    "xlat/intercept.py",
    "align.py",
    "server/seqpos",
    "textutil",
    "chunk.py",
    "redlines.py",
    "logsetup.py",
    "texlog.py",
    "e2e.py",
    "share.py",
    "pipecore",
    "repair",
    "server/worker",
    "server/babeldoc.py",
    "server/channels",
    "server/http.py",
    "server/bibexport.py",
    "server/srccut.py",
    "server/routers/compat.py",
    "server/validate.py",
)


def _top_pkg(rel: Path) -> str:
    """``src/texlate/`` 相对路径 → 顶层包或顶层模块名。"""
    return rel.with_suffix("").parts[0]


def _is_import_module_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "import_module":
        return True
    return isinstance(func, ast.Name) and func.id == "import_module"


def _extract_file_deps(py_file: Path, rel: Path) -> list[tuple[str, int, str]]:
    """AST 提取单文件对 ``texlate.*`` 顶层包的全部静态与动态依赖。"""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    cur_pkg_parts = list(rel.with_suffix("").parts[:-1])
    deps: list[tuple[str, int, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            deps.extend(
                (alias.name.split(".")[1], node.lineno, alias.name)
                for alias in node.names
                if alias.name.startswith("texlate.")
            )
        elif isinstance(node, ast.ImportFrom):
            _collect_import_from(node, cur_pkg_parts, deps)
        elif isinstance(node, ast.Call) and _is_import_module_call(node) and node.args:
            arg0 = node.args[0]
            if (
                isinstance(arg0, ast.Constant)
                and isinstance(arg0.value, str)
                and arg0.value.startswith("texlate.")
            ):
                deps.append(
                    (
                        arg0.value.split(".")[1],
                        node.lineno,
                        f"import_module({arg0.value!r})",
                    )
                )
    return deps


def _collect_import_from(
    node: ast.ImportFrom,
    cur_pkg_parts: list[str],
    deps: list[tuple[str, int, str]],
) -> None:
    if node.level == 0 and node.module:
        if node.module == "texlate":
            deps.extend(
                (alias.name, node.lineno, f"texlate.{alias.name}")
                for alias in node.names
                if alias.name != "__version__"
            )
        elif node.module.startswith("texlate."):
            deps.append((node.module.split(".")[1], node.lineno, node.module))
    elif node.level > 0:
        base = cur_pkg_parts[: len(cur_pkg_parts) - (node.level - 1)]
        if not base:
            if node.module:
                deps.append((node.module.split(".")[0], node.lineno, f".{node.module}"))
            else:
                deps.extend(
                    (alias.name, node.lineno, f".{alias.name}") for alias in node.names
                )


def _build_package_graph() -> tuple[
    dict[str, set[str]], dict[tuple[str, str], list[str]]
]:
    """扫描 ``src/texlate/**/*.py`` 构造包级有向依赖图与边源码位置表。"""
    edges: dict[str, set[str]] = defaultdict(set)
    locs: dict[tuple[str, str], list[str]] = defaultdict(list)

    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(SRC_ROOT)
        if len(rel.parts) == 1 and rel.name in ("__init__.py", "__main__.py"):
            continue
        src_pkg = _top_pkg(rel)
        edges.setdefault(src_pkg, set())
        for tgt_pkg, lineno, raw in _extract_file_deps(py_file, rel):
            if tgt_pkg != src_pkg:
                edges[src_pkg].add(tgt_pkg)
                locs[(src_pkg, tgt_pkg)].append(f"{rel.as_posix()}:{lineno} ({raw})")
    return edges, locs


@dataclass(slots=True)
class _TarjanState:
    edges: dict[str, set[str]]
    counter: int = 0
    stack: list[str] = field(default_factory=list)
    on_stack: set[str] = field(default_factory=set)
    index: dict[str, int] = field(default_factory=dict)
    lowlink: dict[str, int] = field(default_factory=dict)
    cycles: list[list[str]] = field(default_factory=list)

    def _pop_scc(self, root: str) -> list[str]:
        scc: list[str] = []
        while True:
            w = self.stack.pop()
            self.on_stack.remove(w)
            scc.append(w)
            if w == root:
                return scc

    def visit(self, v: str) -> None:
        self.index[v] = self.lowlink[v] = self.counter
        self.counter += 1
        self.stack.append(v)
        self.on_stack.add(v)
        for w in sorted(self.edges.get(v, ())):
            if w not in self.index:
                self.visit(w)
                self.lowlink[v] = min(self.lowlink[v], self.lowlink[w])
            elif w in self.on_stack:
                self.lowlink[v] = min(self.lowlink[v], self.index[w])
        if self.lowlink[v] == self.index[v]:
            scc = self._pop_scc(v)
            if len(scc) > 1:
                self.cycles.append(sorted(scc))


def _tarjan_cycles(edges: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan 强连通分量算法：返回全部大小 >1 的循环分量（排序确定性）。"""
    st = _TarjanState(edges=edges)
    for node in sorted(edges):
        if node not in st.index:
            st.visit(node)
    return st.cycles


def _subpkg_node(pkg_root: Path, name: str) -> str:
    if (pkg_root / name).is_dir() or (pkg_root / f"{name}.py").is_file():
        return name if (pkg_root / name).is_dir() else f"@{name}"
    return "@__init__"


def _collect_subpkg_import_from(
    node: ast.ImportFrom,
    pkg_name: str,
    pkg_root: Path,
    cur_pkg_parts: list[str],
    deps: list[tuple[str, int, str]],
) -> None:
    prefix = f"texlate.{pkg_name}."
    if node.level == 0 and node.module:
        if node.module == f"texlate.{pkg_name}":
            deps.extend(
                (_subpkg_node(pkg_root, alias.name), node.lineno, alias.name)
                for alias in node.names
            )
        elif node.module.startswith(prefix):
            head = node.module[len(prefix) :].split(".")[0]
            deps.append((_subpkg_node(pkg_root, head), node.lineno, node.module))
    elif node.level > 0:
        up = node.level - 1
        if up > len(cur_pkg_parts):
            return
        base = cur_pkg_parts[: len(cur_pkg_parts) - up]
        if base:
            deps.append((_subpkg_node(pkg_root, base[0]), node.lineno, f".{base[0]}"))
        elif node.module:
            head = node.module.split(".")[0]
            deps.append((_subpkg_node(pkg_root, head), node.lineno, f".{node.module}"))
        else:
            deps.extend(
                (_subpkg_node(pkg_root, alias.name), node.lineno, f".{alias.name}")
                for alias in node.names
            )


def _extract_import_module_target(
    node: ast.Call, pkg_name: str, pkg_root: Path
) -> tuple[str, int, str] | None:
    if not (_is_import_module_call(node) and node.args):
        return None
    arg0 = node.args[0]
    if not (isinstance(arg0, ast.Constant) and isinstance(arg0.value, str)):
        return None
    prefix = f"texlate.{pkg_name}."
    target = arg0.value
    if target.startswith(prefix):
        head = target[len(prefix) :].split(".")[0]
        return (_subpkg_node(pkg_root, head), node.lineno, f"import_module({target!r})")
    if target.startswith(".") and len(node.args) >= 2:  # noqa: PLR2004 -- importlib.import_module(name, package)
        pkg_arg = node.args[1]
        if isinstance(pkg_arg, ast.Constant) and isinstance(pkg_arg.value, str):
            base = pkg_arg.value
            if base == f"texlate.{pkg_name}" or base.startswith(prefix):
                rel_base = (
                    base[len(prefix) :].split(".") if base.startswith(prefix) else []
                )
                dots = len(target) - len(target.lstrip("."))
                mod = target[dots:]
                up = dots - 1
                if up <= len(rel_base):
                    rem = rel_base[: len(rel_base) - up]
                    head = rem[0] if rem else (mod.split(".")[0] if mod else "__init__")
                    return (
                        _subpkg_node(pkg_root, head),
                        node.lineno,
                        f"import_module({target!r}, {base!r})",
                    )
    return None


def _extract_subpkg_deps(
    py_file: Path, rel: Path, pkg_name: str, pkg_root: Path
) -> list[tuple[str, int, str]]:
    """AST 提取单文件对同包内子包/根模块的全部静态与动态依赖。"""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    cur_pkg_parts = list(rel.with_suffix("").parts[:-1])
    prefix = f"texlate.{pkg_name}."
    deps: list[tuple[str, int, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(prefix):
                    head = alias.name[len(prefix) :].split(".")[0]
                    deps.append((_subpkg_node(pkg_root, head), node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            _collect_subpkg_import_from(node, pkg_name, pkg_root, cur_pkg_parts, deps)
        elif isinstance(node, ast.Call):
            hit = _extract_import_module_target(node, pkg_name, pkg_root)
            if hit is not None:
                deps.append(hit)
    return deps


def _build_subpackage_graph(
    pkg_name: str,
) -> tuple[dict[str, set[str]], dict[tuple[str, str], list[str]]]:
    """扫描 ``src/texlate/<pkg_name>/**/*.py`` 构造子包/根模块有向依赖图。"""
    pkg_root = SRC_ROOT / pkg_name
    edges: dict[str, set[str]] = defaultdict(set)
    locs: dict[tuple[str, str], list[str]] = defaultdict(list)

    for py_file in sorted(pkg_root.rglob("*.py")):
        rel = py_file.relative_to(pkg_root)
        src_node = (
            rel.with_suffix("").parts[0] if len(rel.parts) > 1 else f"@{rel.stem}"
        )
        edges.setdefault(src_node, set())
        for tgt_node, lineno, raw in _extract_subpkg_deps(
            py_file, rel, pkg_name, pkg_root
        ):
            if tgt_node != src_node:
                edges[src_node].add(tgt_node)
                locs[(src_node, tgt_node)].append(f"{rel.as_posix()}:{lineno} ({raw})")
    return edges, locs


# ---------------------------------------------------------------- 门禁用例
def test_l0_core_has_zero_non_core_texlate_imports() -> None:
    """L0 铁律：``core/`` 不得导入任何其他 ``texlate.*`` 包（静态与动态均零）。"""
    edges, locs = _build_package_graph()
    forbidden = sorted(edges.get("core", ()))
    details = [f"core -> {tgt}: {locs[('core', tgt)]}" for tgt in forbidden]
    assert not forbidden, "L0 violation in texlate.core:\n" + "\n".join(details)


def test_zero_package_level_cycles_tarjan_scc() -> None:
    """全仓顶层包/模块构成严格有向无环图（Tarjan SCC 零环）。"""
    edges, locs = _build_package_graph()
    cycles = _tarjan_cycles(edges)
    if cycles:
        lines: list[str] = []
        for scc in cycles:
            s = set(scc)
            lines.append(f"Cycle SCC {scc}:")
            lines.extend(
                f"  {a} -> {b}: {locs[(a, b)][:5]}"
                for a in scc
                for b in sorted(edges.get(a, ()))
                if b in s
            )
        pytest.fail("Package-level import cycles detected:\n" + "\n".join(lines))


@pytest.mark.parametrize("pkg", ["compile", "llm"])
def test_zero_subpackage_cycles_tarjan_scc(pkg: str) -> None:
    """``compile/`` 与 ``llm/`` 内部子包与根模块构成严格 DAG（Tarjan SCC 零环）。"""
    edges, locs = _build_subpackage_graph(pkg)
    cycles = _tarjan_cycles(edges)
    if cycles:
        lines: list[str] = []
        for scc in cycles:
            s = set(scc)
            lines.append(f"Cycle SCC in {pkg}/ {scc}:")
            lines.extend(
                f"  {a} -> {b}: {locs[(a, b)][:5]}"
                for a in scc
                for b in sorted(edges.get(a, ()))
                if b in s
            )
        pytest.fail(
            f"Subpackage-level import cycles detected in {pkg}/:\n" + "\n".join(lines)
        )


@pytest.mark.parametrize("pkg", sorted(L1_FORBIDDEN))
def test_l1_layer_isolation(pkg: str) -> None:
    """L1 各领域包严格隔离，不得反向或横向依赖禁止清单内的包。"""
    edges, locs = _build_package_graph()
    actual = edges.get(pkg, set())
    violations = sorted(actual & L1_FORBIDDEN[pkg])
    details = [f"{pkg} -> {tgt}: {locs[(pkg, tgt)]}" for tgt in violations]
    assert not violations, f"L1 isolation violation in {pkg}:\n" + "\n".join(details)


@pytest.mark.parametrize("pkg", sorted(L2_FORBIDDEN))
def test_l2_layer_isolation(pkg: str) -> None:
    """L2 唯一编排层 ``pipeline`` 严格单向，零导入 ``server``/``cli``。"""
    edges, locs = _build_package_graph()
    actual = edges.get(pkg, set())
    violations = sorted(actual & L2_FORBIDDEN[pkg])
    details = [f"{pkg} -> {tgt}: {locs[(pkg, tgt)]}" for tgt in violations]
    assert not violations, f"L2 isolation violation in {pkg}:\n" + "\n".join(details)


def test_zero_getattr_across_entire_src_tree() -> None:
    """全仓 ``src/texlate/**/*.py`` 永久零 ``def __getattr__``（模块级或类级）。"""
    offenders: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        offenders.extend(
            f"{py_file.relative_to(SRC_ROOT).as_posix()}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "__getattr__"
        )
    assert not offenders, "Forbidden `def __getattr__` in src/texlate/:\n" + "\n".join(
        offenders
    )


def test_deleted_legacy_modules_do_not_exist() -> None:
    """废弃模块与目录永久不存在，防历史兼容壳死灰复燃。"""
    still_present = [rel for rel in FORBIDDEN_PATHS if (SRC_ROOT / rel).exists()]
    assert not still_present, f"Deleted legacy paths still exist: {still_present}"


def test_zero_yaml_rules_in_compile() -> None:
    """``src/texlate/compile/`` 永久零 ``.yaml``/``.yml`` 规则文件。"""
    comp = SRC_ROOT / "compile"
    yamls = sorted(
        p.relative_to(SRC_ROOT).as_posix()
        for p in comp.rglob("*")
        if p.suffix.lower() in {".yaml", ".yml"}
    )
    assert not yamls, f"YAML files forbidden in compile/: {yamls}"


#: L3 CLI -> Server 严格白名单：仅 ``cli/web.py`` 允许按需引入 ``server`` 启动 Web 服务。
CLI_TO_SERVER_ALLOWLIST: Final[dict[str, frozenset[str]]] = {
    "cli/web.py": frozenset({"app", "http", "settings"}),
}


def test_cli_to_server_import_allowlist() -> None:
    """L3 ``cli/`` 仅允许 ``cli/web.py`` 导入 ``server.{app,http,settings}``。"""
    violations: list[str] = []
    cli_dir = SRC_ROOT / "cli"
    for py_file in sorted(cli_dir.rglob("*.py")):
        rel = py_file.relative_to(SRC_ROOT).as_posix()
        allowed = CLI_TO_SERVER_ALLOWLIST.get(rel, frozenset())
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            targets: list[tuple[int, str]] = []
            if isinstance(node, ast.Import):
                targets.extend(
                    (node.lineno, alias.name)
                    for alias in node.names
                    if alias.name == "texlate.server"
                    or alias.name.startswith("texlate.server.")
                )
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module == "texlate.server":
                    targets.extend(
                        (node.lineno, f"texlate.server.{alias.name}")
                        for alias in node.names
                    )
                elif node.module.startswith("texlate.server."):
                    targets.append((node.lineno, node.module))
            for lineno, mod in targets:
                parts = mod.split(".")
                sub = parts[2] if len(parts) > 2 else ""  # noqa: PLR2004
                if sub not in allowed:
                    violations.append(
                        f"{rel}:{lineno} -> {mod} (allowed={sorted(allowed)})"
                    )
    assert not violations, "Forbidden cli -> server import(s):\n" + "\n".join(
        violations
    )


def test_no_private_module_filenames() -> None:
    """全仓 ``src/texlate/`` 永久零非 dunder 私有模块文件名（``_*.py``）与私有目录名（``_*``）。"""
    offenders = sorted(
        p.relative_to(SRC_ROOT).as_posix()
        for p in SRC_ROOT.rglob("_*.py")
        if p.name not in {"__init__.py", "__main__.py"}
    )
    private_dirs = sorted(
        p.relative_to(SRC_ROOT).as_posix()
        for p in SRC_ROOT.rglob("_*")
        if p.is_dir()
        and p.name != "__pycache__"
        and not (p.name.startswith("__") and p.name.endswith("__"))
    )
    problems = offenders + [f"{d}/" for d in private_dirs]
    assert not problems, (
        "Private `_*.py` modules or `_*` directories forbidden in src/texlate/:\n"
        + "\n".join(problems)
    )


def test_pyproject_ty_exclude_is_empty() -> None:
    """全仓 ``[tool.ty.src].exclude`` 永久清零，防类型检查回退。"""
    import tomllib  # noqa: PLC0415

    pyproject = SRC_ROOT.parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    excluded = data.get("tool", {}).get("ty", {}).get("src", {}).get("exclude", [])
    assert excluded == [], f"[tool.ty.src].exclude must stay empty, got: {excluded}"
