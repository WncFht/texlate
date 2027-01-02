r"""统一参考文献抽取、解析与 ``bib.json`` 构建包（纯 L1，零 server/arxiv/pipeline 依赖）。

数据流单源：``.bbl``（经典/``biblatex``）> ``.tex`` 内联 ``\bibitem`` > ``.bib`` > ``en.html`` > ``none``。
"""

from texlate.compile.bib.bibtex import (
    ParsedBib,
    RawBibEntry,
    entry_uses_strings,
    expand_bib_value,
    parse_bib,
    string_closure,
)
from texlate.compile.bib.build import (
    BIB_SCHEMA_VERSION,
    BibDoc,
    build_bib_json,
    extract_bib,
    load_raw_bib,
)
from texlate.compile.bib.extract import (
    RefIds,
    canon_cite_key,
    canonical_bib_lookup,
    extract_ref_ids,
)
from texlate.compile.bib.parsers import (
    AuxData,
    parse_aux_file,
    parse_biblatex_bbl,
    parse_classic_bbl,
    parse_latexml_html,
)
from texlate.compile.bib.tex import strip_tex_comments_protect_urls, tex_to_plain

__all__ = [
    "BIB_SCHEMA_VERSION",
    "AuxData",
    "BibDoc",
    "ParsedBib",
    "RawBibEntry",
    "RefIds",
    "build_bib_json",
    "canon_cite_key",
    "canonical_bib_lookup",
    "entry_uses_strings",
    "expand_bib_value",
    "extract_bib",
    "extract_ref_ids",
    "load_raw_bib",
    "parse_aux_file",
    "parse_bib",
    "parse_biblatex_bbl",
    "parse_classic_bbl",
    "parse_latexml_html",
    "string_closure",
    "strip_tex_comments_protect_urls",
    "tex_to_plain",
]
