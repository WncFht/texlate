"""encode_batch_members 契约钉点：payload≡encode_batch、members[k]≡encode_newlines(texts[k])[0]。

移除冗余 ``keep:`` 名单前缀后，批行统一为 ``[k] <enc>``，与 ``bare_token_audit``
基线逐字节同源且不浪费未命中缓存的用户输入 token。
"""

from texlate.llm.protocol import batch
from texlate.llm.protocol.placeholders import encode_newlines


class TestEncodeBatchMembers:
    def test_payload_matches_encode_batch(self) -> None:
        texts = ["hello world", "second\nline", "[[MATH_1]] only", ""]
        payload, _members = batch.encode_batch_members(texts)
        assert payload == batch.encode_batch(texts)

    def test_members_match_encode_newlines(self) -> None:
        texts = ["alpha\nbeta", "x~y  z", "para one\n\npara two"]
        _payload, members = batch.encode_batch_members(texts)
        assert members == [encode_newlines(t)[0] for t in texts]

    def test_member_index_alignment(self) -> None:
        texts = ["first\none", "second", "third\n\npara", "plain four"]
        payload, members = batch.encode_batch_members(texts)
        lines = payload.split("\n")
        assert len(lines) == len(members)
        for k, enc in enumerate(members):
            assert lines[k] == f"[{k + 1}] {enc}"

    def test_no_keep_prefix_emitted(self) -> None:
        payload, _m = batch.encode_batch_members(
            ["see [[CITE_1]] and [[MATH_2]] twice [[CITE_1]]", "plain"]
        )
        assert "keep:" not in payload
        assert payload == (
            "[1] see [[CITE_1]] and [[MATH_2]] twice [[CITE_1]]\n[2] plain"
        )

    def test_marker_shaped_member_stays_inline(self) -> None:
        payload, _m = batch.encode_batch_members(["[12] cite head~x", "plain"])
        lines = payload.split("\n")
        assert len(lines) == 2  # noqa: PLR2004
        assert lines[0] == "[1] [12] cite head[[NBSP]]x"
        assert lines[0].index("[12]") > 0
        assert batch.parse_batch_response(payload, 2) is not None

    def test_empty(self) -> None:
        assert batch.encode_batch_members([]) == ("", [])
