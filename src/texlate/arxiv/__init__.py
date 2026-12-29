"""arXiv 源获取层：fetch / sniff / unpack / cache / locate / ratelimit。"""

from texlate.arxiv.acquire import acquire_source
from texlate.arxiv.cache import CacheEntry, CacheError, SourceCache, default_cache_root
from texlate.arxiv.fetch import (
    AcquireResult,
    AcquireStatus,
    Fetcher,
    FetchStatus,
    HeadInfo,
    SrcResult,
)
from texlate.arxiv.id import (
    ARXIV_ID_FIND_RX,
    CanonError,
    CanonId,
    canon,
    normalize_arxiv_id,
    req_base_ver,
    try_canon,
    valid_id,
)
from texlate.arxiv.locate import DocKind, InputRef, LocateResult, locate
from texlate.arxiv.meta import (
    PaperMeta,
    VersionInfo,
    fetch_metadata,
    resolve_version,
)
from texlate.arxiv.ratelimit import (
    BudgetExhaustedError,
    ParkedError,
    RateLimiter,
    path_class,
)
from texlate.arxiv.sniff import (
    BlobKind,
    SniffError,
    SniffResult,
    WrapperVerdict,
    check_pdf_wrapper,
    sniff,
)
from texlate.arxiv.unpack import (
    MemberEntry,
    UnpackError,
    UnpackResult,
    unpack_single,
    unpack_sniffed,
    unpack_tar,
    write_manifest,
)

__all__ = [
    "ARXIV_ID_FIND_RX",
    "AcquireResult",
    "AcquireStatus",
    "BlobKind",
    "BudgetExhaustedError",
    "CacheEntry",
    "CacheError",
    "CanonError",
    "CanonId",
    "DocKind",
    "FetchStatus",
    "Fetcher",
    "HeadInfo",
    "InputRef",
    "LocateResult",
    "MemberEntry",
    "PaperMeta",
    "ParkedError",
    "RateLimiter",
    "SniffError",
    "SniffResult",
    "SourceCache",
    "SrcResult",
    "UnpackError",
    "UnpackResult",
    "VersionInfo",
    "WrapperVerdict",
    "acquire_source",
    "canon",
    "check_pdf_wrapper",
    "default_cache_root",
    "fetch_metadata",
    "locate",
    "normalize_arxiv_id",
    "path_class",
    "req_base_ver",
    "resolve_version",
    "sniff",
    "try_canon",
    "unpack_single",
    "unpack_sniffed",
    "unpack_tar",
    "valid_id",
    "write_manifest",
]
