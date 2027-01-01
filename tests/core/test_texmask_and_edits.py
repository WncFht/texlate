"""L0 原语单测：``TexMask`` 惰性遮罩与 ``apply_edits_mapped`` 精确区间投影。"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from texlate.core import texscan
from texlate.core.texscan import TexMask, mask_tex, mask_tex_and_math
from texlate.core.text import apply_edits, apply_edits_mapped


class TestTexMask:
    """``TexMask`` 单次遮盖与惰性数学遮罩缓存。"""

    def test_build_and_lazy_math_masked_match_helpers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        raw = (
            "Alpha % comment $x$\n"
            r"\begin{comment}"
            "\n$y$\n"
            r"\end{comment}"
            "\n"
            r"Inline $a+b$ and \begin{equation}c=d\end{equation} tail."
        )
        tm = TexMask.build(raw)
        assert tm.raw == raw
        assert tm.masked == mask_tex(raw, mask_dead=True)
        assert tm._math_masked is None  # noqa: SLF001

        calls = 0
        real = texscan._mask_math_from_masked  # noqa: SLF001

        def _spy(masked: str, *, unclosed_to_eol: bool = False) -> str:
            nonlocal calls
            calls += 1
            return real(masked, unclosed_to_eol=unclosed_to_eol)

        monkeypatch.setattr(texscan, "_mask_math_from_masked", _spy)
        first = tm.math_masked
        second = tm.math_masked
        assert calls == 1
        assert first is second
        assert first == mask_tex_and_math(raw)

    def test_build_mask_dead_false_preserves_comment_env_and_isolates_math_mask(
        self,
    ) -> None:
        raw = (
            "\\begin{comment}\nkept $z \\begin{equation} y\n\\end{comment}\nTail prose."
        )
        tm = TexMask.build(raw, mask_dead=False)
        assert "kept" in tm.masked
        assert tm.masked == mask_tex(raw, mask_dead=False)
        assert tm.math_masked == mask_tex_and_math(raw)
        assert tm.math_masked.endswith("Tail prose.")

    def test_frozen_and_equality_unaffected_by_lazy_cache(self) -> None:
        raw = "Alpha $x+1$ beta."
        a = TexMask.build(raw)
        b = TexMask.build(raw)
        assert a == b
        _ = a.math_masked
        assert a == b
        with pytest.raises(FrozenInstanceError):
            a.raw = "changed"  # type: ignore[misc]


class TestApplyEditsMapped:
    """``apply_edits_mapped`` 精确 O(log E) 区间投影。"""

    def test_empty_edits_returns_copy(self) -> None:
        spans = {0: (1, 4)}
        out, mapped = apply_edits_mapped("hello", [], spans)
        assert out == "hello"
        assert mapped == spans
        assert mapped is not spans

    def test_unsorted_mixed_edits_and_exact_projection(self) -> None:
        text = "0123456789abcdefghij"
        # Unsorted: insert at 10, expand [2, 4), shrink/delete [14, 17), insert at 19.
        edits = [
            (14, 17, ""),
            (10, 10, "XX"),
            (2, 4, "ABCDE"),
            (19, 19, "!"),
        ]
        spans = {
            0: (0, 2),  # completely before edits
            1: (2, 4),  # exact replaced span -> expanded to "ABCDE"
            2: (4, 10),  # between [2,4) and insertion at 10
            3: (10, 14),  # starts right at insertion at 10 -> shifts right
            4: (14, 17),  # deleted -> collapses
            5: (12, 19),  # spans deletion and stops right at insertion at 19
            6: (19, 20),  # starts right at insertion at 19 -> shifts right
            7: (15, 16),  # strictly inside deleted region
            8: (15, 18),  # starts inside deleted region, ends after
            9: (10, 10),  # empty span right at insertion
        }
        out, mapped = apply_edits_mapped(text, edits, spans)
        assert out == apply_edits(text, edits)
        assert out[mapped[0][0] : mapped[0][1]] == "01"
        assert out[mapped[1][0] : mapped[1][1]] == "ABCDE"
        assert out[mapped[2][0] : mapped[2][1]] == "456789"
        assert out[mapped[3][0] : mapped[3][1]] == "abcd"
        assert mapped[4][0] == mapped[4][1]
        assert out[mapped[5][0] : mapped[5][1]] == "cdhi"
        assert out[mapped[6][0] : mapped[6][1]] == "j"
        assert mapped[7][0] == mapped[7][1]
        assert out[mapped[8][0] : mapped[8][1]] == "h"
        assert mapped[9][0] == mapped[9][1]

    def test_touching_edits_and_preserve_lines(self) -> None:
        text = "aa\nbb\nccdd"
        edits = [(0, 4, "X"), (4, 4, "Y")]
        spans = {0: (0, 4), 1: (4, 10)}
        out, mapped = apply_edits_mapped(text, edits, spans, preserve_lines=True)
        assert out == apply_edits(text, edits, preserve_lines=True)
        assert out == "X\nYb\nccdd"
        assert out[mapped[0][0] : mapped[0][1]] == "X\n"
        assert out[mapped[1][0] : mapped[1][1]] == "b\nccdd"

    def test_same_offset_insertions_preserve_caller_order(self) -> None:
        edits = [(2, 2, r"\TlxSE{}"), (2, 2, r"\TlxSB{2}")]
        out, mapped = apply_edits_mapped("abcd", edits, {0: (0, 2), 1: (2, 4)})
        assert out == r"ab\TlxSE{}\TlxSB{2}cd"
        assert mapped == {0: (0, 2), 1: (19, 21)}

    def test_overlapping_or_invalid_edit_raises(self) -> None:
        with pytest.raises(ValueError, match="overlapping"):
            apply_edits_mapped("abcdef", [(1, 4, "x"), (3, 5, "y")], {0: (0, 6)})
        with pytest.raises(ValueError, match="invalid"):
            apply_edits_mapped("abcdef", [(4, 2, "x")], {0: (0, 6)})
        with pytest.raises(ValueError, match="invalid"):
            apply_edits_mapped("abcdef", [(2, 7, "x")], {0: (0, 6)})
        with pytest.raises(ValueError, match="invalid"):
            apply_edits_mapped("abcdef", [(7, 7, "x")], {0: (0, 6)})
