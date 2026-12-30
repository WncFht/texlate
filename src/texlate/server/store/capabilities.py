"""任务能力判定单源（``server/store/capabilities.py``）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from texlate.arxiv.id import normalize_arxiv_id, valid_id
from texlate.server.store.common import row_json

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from texlate.server.schemas.common import ErrorCode

__all__ = [
    "SHARE_REQUIRED_DB_KINDS",
    "is_readable_artifacts",
    "is_shareable",
    "share_pack_reject_reason",
]

SHARE_REQUIRED_DB_KINDS: Final[frozenset[str]] = frozenset({"zh_src_zip", "dual_json"})
_SHARE_ALLOWED_KINDS: Final[frozenset[str]] = frozenset({"arxiv", "upload_tex"})


def is_readable_artifacts(artifacts: Mapping[str, Any]) -> bool:
    """判定产物集合是否满足阅读器开放条件（与 ``_READABLE_SQL`` 同源）。"""
    return "dual_json" in artifacts and (
        "zh_pdf" in artifacts or "zh_html" in artifacts
    )


def share_pack_reject_reason(
    row: Mapping[str, Any],
    *,
    file_kinds: Collection[str] | None = None,
) -> tuple[int, str, ErrorCode] | None:
    """判定任务是否可事后打共享包；不可打包时返回 ``(status, detail, code)``。"""
    kind = str(row["kind"])
    if kind not in _SHARE_ALLOWED_KINDS:
        return (
            422,
            f"kind={kind} 任务不打共享包（产物形态不参与共享寻址）",
            "share_pack_rejected",
        )
    opts = row_json(row, "options_json")
    if opts.get("reuse_hit"):
        return (
            422,
            f"reuse 命中任务（产物物化自 {opts['reuse_hit']}）不打共享包",
            "share_pack_rejected",
        )
    if row["status"] not in ("done", "partial"):
        return (
            409,
            f"任务状态 {row['status']}：仅 done/partial 终态可打包",
            "invalid_state",
        )
    base, _ver = normalize_arxiv_id(str(row.get("arxiv_id") or ""))
    if not base or not valid_id(base):
        return 422, "任务无 arxiv_id（不参与共享寻址）", "share_pack_rejected"
    if file_kinds is not None:
        present = set(file_kinds)
        missing = sorted(SHARE_REQUIRED_DB_KINDS - present)
        # 无本地产物的未发布任务仍允许从共享目录索引恢复
        if missing and (row.get("published_rev") or present):
            return 422, f"缺必需产物: {missing}", "share_pack_artifacts"
    return None


def is_shareable(
    row: Mapping[str, Any],
    *,
    file_kinds: Collection[str] | None = None,
) -> bool:
    """任务是否满足共享包打包前提（与 ``POST /api/task/{id}/share/pack`` 同源）。"""
    return share_pack_reject_reason(row, file_kinds=file_kinds) is None
