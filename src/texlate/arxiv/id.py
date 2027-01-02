"""arXiv ID 规范化与校验（单一事实源位于 ``texlate.core.ids``）。"""

from texlate.core.ids import (
    ARXIV_ID_FIND_RX,
    CanonError,
    CanonId,
    canon,
    normalize_arxiv_id,
    req_base_ver,
    try_canon,
    valid_id,
)

__all__ = [
    "ARXIV_ID_FIND_RX",
    "CanonError",
    "CanonId",
    "canon",
    "normalize_arxiv_id",
    "req_base_ver",
    "try_canon",
    "valid_id",
]
