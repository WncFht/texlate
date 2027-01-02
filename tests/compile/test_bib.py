"""Unit tests for ``texlate.compile.bib`` (unified bibliography parser)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from texlate.compile.bib import (
    canon_cite_key,
    canonical_bib_lookup,
    extract_bib,
    extract_ref_ids,
    parse_aux_file,
    parse_bib,
    parse_biblatex_bbl,
    parse_classic_bbl,
    parse_latexml_html,
    string_closure,
    tex_to_plain,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_parse_bib_strings_quotes_comments_and_at_in_value() -> None:
    src = r"""
    % top-level comment
    @string{base = "Proc. of "}
    @string{conf = base # {NeurIPS}}
    @preamble{"\noop{1}"}
    @comment{ignored entry}
    @article(quoted2024,
      title = "Email user@example.com in {Nested {Braces}}",
      author = {Smith, Alice and O'Connor, Bob},
      booktitle = conf,
      month = jan,
      year = 2024,
      eprint = {2401.12345},
      archivePrefix = {arXiv},
    )
    """
    parsed = parse_bib(src)
    assert list(parsed.entries) == ["quoted2024"]
    ent = parsed.entries["quoted2024"]
    assert ent.entry_type == "article"
    assert "user@example.com" in ent.fields["title"]
    closure = string_closure([ent.raw], parsed.strings)
    assert [s.split("{", 1)[0] for s in closure] == ["@string", "@string"]


def test_classic_bbl_nested_opt_and_percent_url_continuation() -> None:
    bbl = (
        r"\begin{thebibliography}{2}" + "\n"
        r"\bibitem[{Smith [2020] \citet[p.~1]{a}}]{nested2020}" + "\n"
        r"Alice Smith. \bibinfo{title}{Cool Title}. % inline comment" + "\n"
        r"\newblock \href{https://arxiv.org/abs/%" + "\n" + r"2601.18778}{Link} and "
        r"\url{https://example.com/a%20b}. \penalty0 \bibinfo{year}{2020}." + "\n"
        r"\end{thebibliography}"
    )
    rows = parse_classic_bbl(bbl)
    assert len(rows) == 1
    key, opt, body = rows[0]
    assert key == "nested2020"
    assert "Smith [2020]" in opt
    ids = extract_ref_ids(raw_tex=body, plain_text=tex_to_plain(body))
    assert ids.arxiv_id == "2601.18778"
    assert ids.url == "https://example.com/a%20b"
    plain = tex_to_plain(body)
    assert "\\bibinfo" not in plain
    assert "\\newblock" not in plain
    assert "\\penalty" not in plain
    assert "Cool Title" in plain
    assert "2020" in plain


def test_extract_ref_ids_forbids_bare_yymm_and_accepts_explicit_forms() -> None:
    assert extract_ref_ids(plain_text="Scored 2401.12345 on bench.").arxiv_id is None
    assert (
        extract_ref_ids(plain_text="See //arxiv.org/abs/2601.18778.").arxiv_id
        == "2601.18778"
    )
    assert (
        extract_ref_ids(plain_text="10.48550/arXiv.2306.13649").arxiv_id == "2306.13649"
    )
    assert extract_ref_ids(plain_text="cs/0102003").arxiv_id == "cs/0102003"
    assert extract_ref_ids(plain_text="foo/0102003").arxiv_id is None
    assert (
        extract_ref_ids(plain_text="doi:10.1145/1234.5678").doi == "10.1145/1234.5678"
    )
    assert extract_ref_ids(plain_text="Bare 10.5555/abc-def.").doi == "10.5555/abc-def"


def test_tex_to_plain_decodes_accents_and_punctuation() -> None:
    raw = r"J{\"o}rg {\'E}cole --- {\ss} & 10\% \emph{test} ~ A--B"
    plain = tex_to_plain(raw)
    assert "Jörg" in plain
    assert "École" in plain
    assert "ß" in plain
    assert "10%" in plain
    assert "—" in plain
    assert "A–B" in plain


def test_biblatex_bbl_parser() -> None:
    bbl = r"""
    \entry{blx2024}{inproceedings}{}{}
      \name{author}{2}{}{%
        {{hash=aa, family={Doe}, given={Jane}}}%
        {{hash=bb, family={Roe}, given={John}}}%
      }
      \field{labelnumber}{7}
      \field{title}{Structured {BibLaTeX} Paper}
      \field{booktitle}{ICML}
      \field{year}{2024}
      \field{eprint}{2402.00001}
      \field{eprinttype}{arXiv}
      \verb{url}
      \verb https://example.org/project
      \endverb
    \endentry
    """
    ents = parse_biblatex_bbl(bbl)
    assert len(ents) == 1
    e = ents[0]
    assert e["key"] == "blx2024"
    assert e["label"] == "[7]"
    assert e["authors"] == ["Jane Doe", "John Roe"]
    assert e["arxivId"] == "2402.00001"
    assert e["url"] == "https://example.org/project"
    assert "et al.." not in e["text"]


def test_aux_reader_follows_input_safely_and_handles_cycles(tmp_path: Path) -> None:
    main_aux = tmp_path / "main.aux"
    sub_aux = tmp_path / "sub.aux"
    main_aux.write_text(
        r"""
        \@input{sub.aux}
        \@input{../../etc/passwd}
        \bibcite{natkey}{{1}{2023}{{Smith et~al.}}{{Smith, Jones, and Lee}}}
        \abx@aux@number{0}{blxkey}{}{hash}{12}
        \bibcite{broken
        \citation{natkey,blxkey}
        """,
        encoding="utf-8",
    )
    sub_aux.write_text(
        r"""
        \@input{main.aux}
        \bibcite{subkey}{42}
        """,
        encoding="utf-8",
    )
    aux_num = parse_aux_file(main_aux, tmp_path, numbers_mode=True)
    assert aux_num.labels["natkey"] == "[1]"
    assert aux_num.labels["blxkey"] == "[12]"
    assert aux_num.labels["subkey"] == "[42]"
    assert aux_num.citations == ["natkey", "blxkey"]

    aux_ay = parse_aux_file(main_aux, tmp_path, numbers_mode=False)
    assert aux_ay.labels["natkey"] == "Smith et al. (2023)"


def test_latexml_html_parser_and_canon_cite_key() -> None:
    html = """
    <ul>
      <li id="bib.bib20" class="ltx_bibitem">
        <span class="ltx_tag ltx_tag_bibitem">[20]</span>
        <span class="ltx_bibblock">Jane Doe. Cool Paper.
          <a href="https://arxiv.org/abs/2501.00001">arXiv</a>
          <a href="https://example.org/code">Code</a>
        </span>
      </li>
    </ul>
    """
    ents = parse_latexml_html(html)
    assert len(ents) == 1
    assert ents[0]["key"] == "bib20"
    assert ents[0]["label"] == "[20]"
    assert ents[0]["arxivId"] == "2501.00001"
    assert ents[0]["url"] == "https://example.org/code"

    assert canon_cite_key("cite.0@foo") == "foo"
    assert canon_cite_key("bib.bib20") == "bib20"
    assert canon_cite_key("cite.jastrz^^c4^^99bski2018on") == "jastrzębski2018on"
    assert (
        canonical_bib_lookup(
            [{"key": "jastrzębski2018on"}], "cite.jastrz^^c4^^99bski2018on"
        )
        == "jastrzębski2018on"
    )


def test_extract_bib_precedence_and_bib_left_join(tmp_path: Path) -> None:
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    (base_dir / "main.tex").write_text(
        r"\documentclass{article}\begin{document}\cite{k1}\end{document}",
        encoding="utf-8",
    )
    (base_dir / "main.bbl").write_text(
        r"\begin{thebibliography}{1}\bibitem{k1} Doe. Title. 2024.\end{thebibliography}",
        encoding="utf-8",
    )
    (base_dir / "refs.bib").write_text(
        r"@article{k1, title={Joined Title}, author={Doe, Jane}, year={2024}, doi={10.1000/j1}}",
        encoding="utf-8",
    )
    doc = extract_bib(base_dir=base_dir)
    assert doc.source == "bbl"
    assert doc.has_bib_src is True
    assert doc.entries[0]["title"] == "Joined Title"
    assert doc.entries[0]["doi"] == "10.1000/j1"
