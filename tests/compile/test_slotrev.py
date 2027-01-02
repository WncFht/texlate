r"""Wave 4.4 单测：``slotrev.py`` 与 ``slot_audit.py`` 同源内核及 F5 回归用例。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from texlate.compile.fix import slotrev
from texlate.compile.project import slot_audit
from texlate.compile.project.slot_audit import (
    iter_slot_hits,
    machine_slot_audit,
    paired_slot_diff,
)
from texlate.latex.tables import REGISTRY

if TYPE_CHECKING:
    from pathlib import Path


def test_slotrev_nested_braces_and_dynamic_holders() -> None:
    """平衡括号扫描支持多层嵌套花括号及 ``tabular`` / ``tabularx`` 动态 holder。"""
    src = (
        "\\newcommand{\\myTab}{\\begin{tabular}}\n"
        "\\myTab{>{\\centering\\arraybackslash}p{\\dimexpr 2cm + 1em\\relax}c}\n"
        "A & B \\\\\n\\end{tabular}\n"
        "\\newcommand{\\myTabX}{\\begin{tabularx}}\n"
        "\\myTabX{\\textwidth}{lX}\nC & D \\\\\n\\end{tabularx}\n"
        "\\newcolumntype{L}[1]{>{\\raggedright\\arraybackslash}p{#1}}\n"
        "\\begin{tcolorbox}[title={Header {sub}}]\nbody\n\\end{tcolorbox}\n"
    )
    zh = (
        "\\newcommand{\\myTab}{\\begin{tabular}}\n"
        "\\myTab{>{\\centering\\arraybackslash}p{\\dimexpr 2厘米 + 1em\\relax}c}\n"
        "甲 & 乙 \\\\\n\\end{tabular}\n"
        "\\newcommand{\\myTabX}{\\begin{tabularx}}\n"
        "\\myTabX{\\textwidth}{l甲}\n丙 & 丁 \\\\\n\\end{tabularx}\n"
        "\\newcolumntype{L}[1]{>{\\raggedright\\arraybackslash}p{#1厘米}}\n"
        "\\begin{tcolorbox}[title={标题 {子}}]\n正文\n\\end{tcolorbox}\n"
    )
    holders = slotrev.find_colspec_holders(src)
    assert "myTab" in holders
    assert "myTabX" in holders
    out, n = slotrev.revert_file_slots(src, zh)
    assert n == 4  # noqa: PLR2004
    assert r"p{\dimexpr 2cm + 1em\relax}" in out
    assert r"\myTabX{\textwidth}{lX}" in out
    assert r"\newcolumntype{L}[1]{>{\raggedright\arraybackslash}p{#1}}" in out
    assert "[title={Header {sub}}]" in out
    assert "甲 & 乙" in out
    assert "丙 & 丁" in out
    assert "正文" in out


def test_slotrev_all_reverted_with_exact_count() -> None:
    """逐项真实篡改并断言精确复原数，同时保护已译定理标题与正文。"""
    src = (
        "\\PassOptionsToPackage{utf8}{inputenc}\n"
        "\\counterwithin{figure}{section}\n"
        "\\setkeys{foo}{bar=1}\n"
        "\\newtoggle{draft}\n"
        "\\orcidlink{0000-0001-2345-6789}\n"
        "\\setmainfont{Times New Roman (OTF)}\n"
        "\\newfontfamily{\\myfont}{Times New Roman}\n"
        "\\keys_set:nn{pkg/mod}{opt=1}\n"
        "\\newtcolorbox{mybox}[1]{colback=white,title=demo}\n"
        "\\addplot+[color=red] table[x=a]{data/plot.dat};\n"
        "\\begin{theorem}[Introduction]\nText.\n\\end{theorem}\n"
        "\\hbox to .55em{x}\n"
        "\\hbox{bare}\n"
    )
    zh = (
        "\\PassOptionsToPackage{编码8}{输入编码}\n"
        "\\counterwithin{图}{节}\n"
        "\\setkeys{某族}{bar=1}\n"
        "\\newtoggle{草稿}\n"
        "\\orcidlink{0000-0001-标识}\n"
        "\\setmainfont{时代新罗马 (OTF)}\n"
        "\\newfontfamily{\\myfont}{时代新罗马}\n"
        "\\keys_set:nn{包/模}{opt=1}\n"
        "\\newtcolorbox{mybox}[1]{colback=白色,title=演示}\n"
        "\\addplot+[颜色=red] table[纵=a]{数据/图.dat};\n"
        "\\begin{theorem}[引言]\n正文。\n\\end{theorem}\n"
        "\\hbox 到 .55em{甲}\\hbox 到 .55em{乙}\n"
        "\\hbox{裸文本}\n"
    )
    out, n = slotrev.revert_file_slots(src, zh)
    assert n == 16  # noqa: PLR2004
    assert r"\PassOptionsToPackage{utf8}{inputenc}" in out
    assert r"\counterwithin{figure}{section}" in out
    assert r"\setkeys{foo}{bar=1}" in out
    assert r"\newtoggle{draft}" in out
    assert r"\orcidlink{0000-0001-2345-6789}" in out
    assert r"\setmainfont{Times New Roman (OTF)}" in out
    assert r"\newfontfamily{\myfont}{Times New Roman}" in out
    assert r"\keys_set:nn{pkg/mod}{opt=1}" in out
    assert r"\newtcolorbox{mybox}[1]{colback=white,title=demo}" in out
    assert r"\addplot+[color=red] table[x=a]{data/plot.dat};" in out
    assert r"\hbox to .55em{甲}\hbox to .55em{乙}" in out
    assert r"\hbox{裸文本}" in out
    assert r"\begin{theorem}[引言]" in out


def test_slot_audit_and_slotrev_edge_cases(tmp_path: Path) -> None:
    """F5：转义反斜杠、``\\citecolor``、3 可选参 ``\\cite``、``\\csname`` 边界与跨行 tcb 定义。"""
    assert not hasattr(slot_audit, "_MACHINE_SLOT_RXS")
    assert not hasattr(slot_audit, "_AUDIT_SLOT_RXS")
    assert not hasattr(slot_audit, "_RESTATABLE_HDR_RX")
    assert not hasattr(slot_audit, "_SLOT_CITE_CMDS")
    assert slotrev.iter_slot_hits is slot_audit.iter_slot_hits

    src = (
        "\\documentclass{article}\\begin{document}\n"
        "\\\\ref{not_a_ref} \\\\begin{fake}\n"
        "\\citecolor{red}\n"
        "\\cite[a][b][c]{k1,k2}\n"
        "\\begin{restatable}[Main Theorem]{theorem}{main}\\label{t:a}x\\end{restatable}\n"
        "\\bibliography{refs}\\input macros\n"
        "\\csname foo\\endcsname\n"
        "\\newtcolorbox{b1}{colback=white}\n{next_line_group}\n"
        "\\end{document}\n"
    )
    zh = (
        "\\documentclass{article}\\begin{document}\n"
        "\\\\ref{not_a_ref} \\\\begin{fake}\n"
        "\\citecolor{红}\n"
        "\\cite[a][b][c]{k2, k1}\n"
        "\\begin{restatable}[主定理]{定理}{main}\\label{t:a}甲\\end{restatable}\n"
        "\\bibliography{refs}\\input macros\n"
        "\\csname foo\\endcsname\n"
        "\\newtcolorbox{b1}{colback=白色}\n{中文独立组}\n"
        "\\end{document}\n"
    )
    hits = [(h.kind, h.value) for h in iter_slot_hits(src)]
    assert ("ref", "not_a_ref") not in hits
    assert ("env", "fake") not in hits
    assert ("cite", "red") not in hits
    assert ("cite", "k1,k2") in hits
    assert ("restatable", "theorem") in hits
    assert ("restatable", "main") in hits
    assert ("restatable", "Main Theorem") not in hits
    assert ("input", "macros") in hits
    assert ("csname", "foo") in hits

    out, n = slotrev.revert_file_slots(src, zh)
    assert n == 2  # noqa: PLR2004
    assert r"\newtcolorbox{b1}{colback=white}" in out
    assert r"\begin{restatable}[主定理]{theorem}{main}" in out
    assert "{中文独立组}" in out

    notes = paired_slot_diff(src, zh, "main.tex")
    assert notes == [
        "slot_arg_missing:restatable:main.tex:'theorem'",
        "slot_arg_extra:restatable:main.tex:'定理'",
    ]
    (tmp_path / "main.tex").write_text(zh, encoding="utf-8")
    audit_notes = machine_slot_audit(tmp_path)
    assert any("restatable:main.tex:'定理'" in x for x in audit_notes)
    assert not any("citecolor" in x or "红" in x for x in audit_notes)
    assert REGISTRY.lookup_env("restatable") is not None


def test_slotrev_starred_env_holder_and_path_extra_opts() -> None:
    r"""R3：``theorem*`` 标题不回滚、``tabular*`` 动态 holder 复原、``\includegraphics`` 多可选参命中。"""
    src = (
        "\\newcommand{\\myTabS}{\\begin{tabular*}}\n"
        "\\myTabS{\\textwidth}{lX}\nA & B \\\\\n\\end{tabular*}\n"
        "\\begin{theorem*}[Introduction]\nText.\n\\end{theorem*}\n"
        "\\includegraphics[a=1][b=2]{fig/demo.pdf}\n"
    )
    zh = (
        "\\newcommand{\\myTabS}{\\begin{tabular*}}\n"
        "\\myTabS{\\textwidth}{l甲}\n甲 & 乙 \\\\\n\\end{tabular*}\n"
        "\\begin{theorem*}[引言]\n正文。\n\\end{theorem*}\n"
        "\\includegraphics[a=1][b=2]{fig/演示.pdf}\n"
    )
    assert "myTabS" in slotrev.find_colspec_holders(src)
    out, n = slotrev.revert_file_slots(src, zh)
    assert n == 2  # noqa: PLR2004
    assert r"\myTabS{\textwidth}{lX}" in out
    assert r"\begin{theorem*}[引言]" in out
    assert r"\includegraphics[a=1][b=2]{fig/demo.pdf}" in out
