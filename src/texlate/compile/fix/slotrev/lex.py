r"""机位实参正则词法片段与列格式环境表。"""

from __future__ import annotations

__all__ = [
    "_ARG",
    "_ARGB",
    "_ARGNL",
    "_BGM",
    "_COLSPEC_ENVS",
    "_COLSPEC_HOLDER_ENVS",
    "_GAP",
    "_NBC",
    "_OPT",
    "_OPTB",
    "_OPTC",
]

_COLSPEC_ENVS: tuple[str, ...] = (
    "tabular",
    "array",
    "deluxetable",
    "smalldeluxetable",
    "sidewaysdeluxetable",
    "sidewaystable",
    "supertabular",
    "mpsupertabular",
    "longtable",
    "xtabular",
    "tabu",
    "longtabu",
    "tblr",
    "longtblr",
    "talltblr",
    "booktabs",
    "longtabs",
    "talltabs",
    "NiceTabular",
    "NiceArray",
    "pNiceArray",
    "bNiceArray",
    "BNiceArray",
    "vNiceArray",
    "VNiceArray",
)
_COLSPEC_HOLDER_ENVS: tuple[str, ...] = (
    *_COLSPEC_ENVS,
    "tabularx",
    "tabulary",
    "xltabular",
    "NiceTabularX",
)

_ARG = r"\{([^{}\n]*)\}"
_OPT = r"\[[^\]\n]*\]"
_OPTC = r"\[([^\]\n]*)\]"
# 空行 = \par 截断，防 \begin{env} 后散文 {word} 误收
_GAP = r"[^\S\n]*(?:\n[^\S\n]*)?"
_NBC = r"(?:(?!\n[ \t\r]*\n)[^{}])"
_ARGNL = r"\{(" + _NBC + r"*)\}"
_BGM = r"\{(?:" + _NBC + r"|\{" + _NBC + r"*\})*\}"
_ARGB = r"\{((?:" + _NBC + r"|" + _BGM + r")*)\}"
_OPTB = r"\[((?:(?!\n[ \t\r]*\n)[^\[\]]|\[[^\[\]\n]*\])*)\]"
