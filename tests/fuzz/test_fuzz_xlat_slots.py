"""``repair._make_slots`` 与 ``repair._valid_slot_text`` 槽位机械对抗面。

覆盖：
- ``_make_slots``：seq 平铺编码文的覆盖 oracle、>``SLOT_MAX_CHARS`` 空白
  run 整片按 ``raw`` 记账保 seq 平铺、cs 名与其 ``{arg}`` 之间不再允许切分、
  槽号 ``%04d`` 超 4 位仍规范、槽散文含字面 ``[[x]]`` 的拒收边界；
- ``_valid_slot_text`` 象形括号面：``⟦⟧《》「」［］⟨⟩｟｠【】`` 贴
  ``S\\d{4,}`` 的形变回显拒收、``\\u200b``/``\\ufeff`` 零宽-only 拒收、
  裸 ``S0000``/``［1］`` 不误伤与随机 soup 全量 oracle。
"""

from __future__ import annotations

from _fuzzkit import fuzz_rng
from test_fuzz_xlat_retry import (
    _FUZZ_MED,
    _make_slots,
    _recon,
    _vst,
)

from texlate.llm.engine import repair as rp
from texlate.llm.protocol import placeholders as ph

# ---------------------------------------------------------------- _make_slots 对抗面


class TestMakeSlotsAdversarial:
    def test_seq_tiles_encoded_oracle(self) -> None:
        """seq 载荷解析回源即平铺——``slot→slots[sid]``、``ph``/``raw`` 原样，``join == encoded``。"""
        for enc in [
            "alpha [[MATH_1]] beta [[CITE_2]] gamma",
            "a  [[MATH_1]]   b",
            "lead [[MATH_1]]",
            "[[MATH_1]] tail",
            "x [[SL]] y [[PL]] z",
            "see [[math_1]] literal [[MATH_1]] tail",
        ]:
            slots, seq = _make_slots(enc)
            assert _recon(slots, seq) == enc, enc

    def test_fuzz_seq_tiles_encoded(self) -> None:
        """随机编码文：seq 平铺恒等。"""
        rng = fuzz_rng(20260917)
        soup = ["word ", "[[MATH_1]]", "[[CITE_2]]", "[[SL]]", " ", "x", " t", "~"]
        for _ in range(_FUZZ_MED):
            enc = "".join(rng.choice(soup) for _ in range(rng.randint(0, 15)))
            slots, seq = _make_slots(enc)
            assert _recon(slots, seq) == enc, enc

    def test_whitespace_run_piece_kept_as_raw(self) -> None:
        """散文段内 >``SLOT_MAX_CHARS`` 的纯空白 run 按 ``raw`` 记账，seq 仍平铺覆盖 encoded。"""
        seg = "a" + " " * (rp.SLOT_MAX_CHARS * 2) + "b"
        slots, seq = _make_slots(seg)
        assert _recon(slots, seq) == seg
        assert [k for k, _ in seq] == ["slot", "raw", "slot"]

    def test_no_cut_between_cs_name_and_arg(self) -> None:
        """cs 名与其 ``{arg}`` 是复合原子——切点不落在 ``\\textbf`` 与 ``{AAAA}`` 之间。"""
        head = "x" * (rp.SLOT_MAX_CHARS - 7)
        seg = head + "\\textbf{AAAA} " + "y" * 800
        slots, _seq = _make_slots(seg)
        vals = list(slots.values())
        assert vals[0].endswith("x")
        assert vals[1].startswith("\\textbf{AAAA}")

    def test_slot_names_canonical_past_four_digits(self) -> None:
        """``%04d`` 是最小宽度——第 10001 槽 ``⟪S10000⟫`` 仍命中 ``⟪S\\d{4,}⟫`` 规范形。"""
        enc = " [[MATH_1]] ".join(f"p{i}" for i in range(10_001))
        slots, _seq = _make_slots(enc)
        assert len(slots) == 10_001  # noqa: PLR2004 -- 万槽直数
        last = f"⟪S{10_000:04d}⟫"
        assert last == "⟪S10000⟫"
        assert last in slots
        assert rp.SLOT_NAME_RX.fullmatch(last)

    def test_fuzz_slot_names_canonical_sequential(self) -> None:
        """随机输入：槽键恰为 ``⟪S{i:04d}⟫`` 连续枚举，seq 槽序同构。"""
        rng = fuzz_rng(20260917)
        soup = ["a", " [[MATH_1]] ", "[[CITE_2]]", " ", "b ", "\n"]
        for _ in range(600):
            enc = ph.encode_newlines(
                "".join(rng.choice(soup) for _ in range(rng.randint(0, 20)))
            )[0]
            slots, seq = _make_slots(enc)
            want = [f"⟪S{i:04d}⟫" for i in range(len(slots))]
            assert sorted(slots) == want
            assert [p for k, p in seq if k == "slot"] == want
            assert all(rp.SLOT_NAME_RX.fullmatch(k) for k in slots)

    def test_literal_double_bracket_lives_in_slot_prose(self) -> None:
        """非规范字面 ``[[math_1]]`` 留在散文槽值里，模型回显时被 ``_valid_slot_text`` 拒收。"""
        enc = "see [[math_1]] literal [[MATH_1]] tail"
        slots, _seq = _make_slots(enc)
        assert slots["⟪S0000⟫"] == "see [[math_1]] literal "
        assert not _vst("see [[math_1]] literal ")


# ---------------------------------------------------------------- _valid_slot_text 象形面


class TestValidSlotTextLookalikes:
    def test_lookalike_bracket_slot_echo_rejected(self) -> None:
        """``⟦⟧《》「」［］⟨⟩｟｠`` 象形括号贴 ``S``+四位数的槽 token 形变回显入口即拒。"""
        for tok in [
            "⟦S0000⟧",
            "《S0000》",
            "「S0000」",
            "［S0000］",
            "⟨S0000⟩",
            "｟S0000｠",
            "⟦S0000",  # 半边形态同拒
            "S0000⟧",
        ]:
            assert not _vst(f"译文 {tok}"), tok
            d = ph.diff("alpha [[MATH_1]]", f"译文 {tok} [[MATH_1]]")
            assert d.ok, tok  # diff 确实看不见——入口拒是唯一兜网

    def test_cjk_corner_bracket_caught_at_entry_and_downstream(self) -> None:
        """``【S0000】`` 在 ``_valid_slot_text`` 入口即拒，下游 ``PH_FUZZY_RX`` 同网兜底。"""
        assert not _vst("译文 【S0000】")
        d = ph.diff("alpha [[MATH_1]]", "译文 【S0000】 [[MATH_1]]")
        assert "【S0000】" in d.extra

    def test_zero_width_only_values_rejected(self) -> None:
        """零宽-only 槽值按无可见字符拒收，可见字符夹杂零宽不误伤。"""
        assert not _vst("\u200b")
        assert not _vst("\ufeff")
        assert not _vst("\u200b \u200d\ufeff")
        assert not _vst(" ")
        assert not _vst("\u3000")
        assert _vst("译\u200b文")
        assert _vst("\u200c\u200djoiner")

    def test_bare_slot_id_text_accepted(self) -> None:
        """裸 ``S0000`` 与全角 ``［1］`` 引用号不误伤。"""
        assert _vst("见 S0000 节")
        assert _vst("在文献 ［1］ 中")

    def test_fuzz_bracket_charset_only_gate(self) -> None:
        """随机 soup：``_valid_slot_text`` 判定与三条件 oracle 逐条一致。"""
        rng = fuzz_rng(20260917)
        soup = [
            "a",
            " ",
            "⟪",
            "⟫",
            "⟦",
            "⟧",
            "[",
            "]",
            "[[",
            "]]",
            "【",
            "】",
            "S0000",
            "译文",
            "\u200b",
            "\xa0",
            "\n",
        ]
        for _ in range(_FUZZ_MED):
            v = "".join(rng.choice(soup) for _ in range(rng.randint(0, 8)))
            want = (
                any(
                    not c.isspace() and c not in rp._SLOT_ZW_CHARS  # noqa: SLF001
                    for c in v
                )
                and not any(
                    m in v
                    for m in rp._SLOT_PH_BRACKETS  # noqa: SLF001
                )
                and rp._SLOT_ECHO_RX.search(v) is None  # noqa: SLF001
            )
            assert _vst(v) == want, v
