"""新增网址和文本域下划线必须同时通过翻译校验与缓存否决检查。"""

from __future__ import annotations

import pytest

from texlate.xlat.validate import check_veto, validate_pair


@pytest.mark.parametrize(
    ("src", "zh"),
    [
        ("See [[REF_1]].", "见 [[REF_1]](https://example.org/ref_1)。"),
        ("See [[MATH_1]].", "见 [[MATH_1]](https://example.org/math1)。"),
        ("Download here.", "下载地址为 https://example.org/info。"),
        ("See https://a.io/x", "见 https://a.io/y"),
        ("See https://a.io/x", "见 https://a.io/x 和 https://a.io/x"),
        (r"Use a\_b.", "使用 a_b。"),
        (r"Line \\ next.", r"换行 \\_next。"),
        (r"Given $x_i$.", r"给定 $x$ 和 x_i。"),
        (r"Set \texttt{a\_b}.", r"设置 \texttt{a_b}。"),
    ],
)
def test_unsafe_literal_rejected(src: str, zh: str) -> None:
    assert any(i.rule == "unsafe_literal" for i in validate_pair(src, zh).issues)
    veto = check_veto(src, zh)
    assert veto
    assert veto[0] == "unsafe_literal"


@pytest.mark.parametrize(
    ("src", "zh"),
    [
        (r"Check \url{https://a.io/a_b}.", r"查看 \url{https://a.io/a_b}。"),
        ("See https://a.io/x.", "见 https://a.io/x。"),
        (r"Use a\_b.", r"使用 a\_b 和 c\_d。"),
        ("Existing a_b.", "已有 a_b。"),
        ("See [[MATH_1]] and [[CITE_2]].", "参见 [[CITE_2]] 和 [[MATH_1]]。"),
        (r"Use \foo_bar:n{a}.", r"用 \foo_bar:n{a}。"),
        (r"Set $x$, $$y$$, \(z\), \[w\].", r"设 $x_i$、$$y_j$$、\(z_k\)、\[w_l\]。"),
        (
            r"Here \begin{equation}x\end{equation}",
            r"这里 \begin{equation}x_i\end{equation}",
        ),
        (r"Set \ensuremath{x}.", r"设 \ensuremath{x_{i_j}}。"),
        (r"Use \verb|x|.", r"用 \verb|a_b|。"),
        ("New line.", "新行。% https://example.org/a_b\n"),
        ("Here too.", "这里 также。"),
    ],
)
def test_unsafe_literal_preserves_valid_source(src: str, zh: str) -> None:
    assert not any(i.rule == "unsafe_literal" for i in validate_pair(src, zh).issues)
    veto = check_veto(src, zh)
    assert not veto or veto[0] != "unsafe_literal"
