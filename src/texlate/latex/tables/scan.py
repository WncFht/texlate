r"""扫描层共享正则、条件判据与 ``\input`` / 对界命令表。"""

from __future__ import annotations

import re

from texlate.latex.tables.names import CITE_NAMES, REF_NAMES

CS_RX = re.compile(r"\\[a-zA-Z@]+\*?|\\[^a-zA-Z]")
NONALPHA_RX = re.compile(r"[^a-zA-Z]")
WORD_RX = re.compile(r"[a-zA-Z]{2,}")

COND_RX = re.compile(r"^(if[a-zA-Z@]*|else|fi|or)$")

PROTECTED_PARAM_CMDS = CITE_NAMES | REF_NAMES | {"label", "url", "includegraphics"}

# 不含 CatchFileBetweenTags（首参是 \cs，由 gullet 单独处理）
INPUT_SCAN_CMDS = {
    "input",
    "@input",
    "include",
    "InputIfFileExists",
    "subfile",
    "includestandalone",
    "import",
    "subimport",
}

IMPORT2_CMDS = ("import", "subimport")

FILENAME_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-"
)


def strip_fname_quotes(fname: str) -> str:
    r"""剥除一层成对双引号。"""
    if fname.startswith('"') and fname.endswith('"') and len(fname) > 1:
        return fname[1:-1]
    return fname


PAIR_BLOCK_CMDS: dict[str, str] = {
    "labellist": "endlabellist",
}
PAIR_BLOCK_ALL = frozenset(PAIR_BLOCK_CMDS) | frozenset(PAIR_BLOCK_CMDS.values())
