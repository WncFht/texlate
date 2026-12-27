"""离线 TeX → oxide HTML。只读原文，复用已交付译文，独立目录发布。"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import unquote

from lxml import etree  # ty: ignore[unresolved-import]

from texlate.arxiv.html import editable_html
from texlate.core.fs import atomic_json, safe_rel, sha256_file
from texlate.pipeline.html import sanitize_dom
from texlate.pipeline.oxide_projection import project_frozen

if TYPE_CHECKING:
    from bs4 import BeautifulSoup

_VERSION: Final = "0.8.0-b954c9e5162"
_SHA: Final = "8f002a235fd58e680721459c995605a0845fd6ba6edeb10c9d3ba8c16bf8a248"
_FLAGS: Final = ("--mathtex", "--source-map", "--nocache", "--streaming=false")
_LIMIT: Final = 256 * 1024 * 1024
_MAX_FILES: Final = 10000
_MIME: Final = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
}
_CSS: Final = """body{margin:2rem auto;padding:0 1rem;max-width:56rem;line-height:1.6}
img,svg{max-width:100%;height:auto}table{max-width:100%;overflow:auto}
.ltx_eqn_table{width:100%}pre{overflow:auto}"""


def _files(root: Path) -> dict[str, Path]:
    files = {}
    size = 0
    for i, path in enumerate(root.rglob("*")):
        if (
            i >= _MAX_FILES
            or path.is_symlink()
            or not (path.is_dir() or path.is_file())
        ):
            msg = "工程含链接、特殊文件或文件数过多"
            raise ValueError(msg)
        if path.is_file():
            size += path.stat().st_size
            if size > _LIMIT:
                msg = "工程超过 256 MiB"
                raise ValueError(msg)
            files[path.relative_to(root).as_posix()] = path
    return files


def _convert(source: Path, main: str, raw: Path, binary: str) -> None:
    exe = shutil.which(binary)
    if not exe or sha256_file(Path(exe)) != _SHA:
        msg = f"需要 Linux x86_64 latexml_oxide {_VERSION}，请核对 --binary 路径与摘要"
        raise ValueError(msg)
    cmd = [
        "/usr/bin/prlimit",
        "--as=4294967296",
        "--fsize=67108864",
        "--",
        "/usr/bin/bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib",
        "/lib64",
        "--ro-bind",
        str(Path(exe).resolve()),
        "/oxide",
        "--tmpfs",
        "/tmp",  # noqa: S108 -- bwrap 私有 tmpfs
        "--dir",
        "/tmp/home",  # noqa: S108 -- bwrap 私有 tmpfs
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--setenv",
        "HOME",
        "/tmp/home",  # noqa: S108 -- bwrap 私有 tmpfs
        "--setenv",
        "PATH",
        "/usr/bin",
        "--setenv",
        "LANG",
        "C.UTF-8",
        "--setenv",
        "RAYON_NUM_THREADS",
        "2",
        "--ro-bind",
        str(source),
        "/paper",
        "--bind",
        str(raw),
        "/out",
        "--chdir",
        "/paper",
        "/oxide",
        f"--source=/paper/{main}",
        "--dest=/out/index.html",
        "--log=/tmp/oxide.log",
        *_FLAGS,
    ]
    subprocess.run(  # noqa: S603 -- 固定命令，入口限定为工程内文件
        cmd,
        check=True,
        timeout=135,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _offline(soup: BeautifulSoup, files: dict[str, Path]) -> list[dict[str, str]]:
    # 本地资源只能从本次输出清单读取。外置 SVG 仅以图片上下文内嵌。
    sanitize_dom(soup, "")
    for logo in soup.select("footer.ltx_page_footer .ltx_page_logo img"):
        logo.decompose()
    for tag in soup.select(
        "link, base, meta, style, embed, animate, animatetransform, set"
    ):
        tag.decompose()
    if soup.head is None or len(soup.select("article.ltx_document")) != 1:
        msg = "oxide 输出缺少 head 或唯一的文章"
        raise ValueError(msg)
    csp = soup.new_tag(
        "meta",
        attrs={
            "http-equiv": "Content-Security-Policy",
            "content": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
        },
    )
    soup.head.insert(0, csp)
    soup.head.insert(0, soup.new_tag("meta", charset="utf-8"))
    style = soup.new_tag("style")
    style.string = _CSS
    soup.head.append(style)
    return _embed(soup, files)


def _embed(soup: BeautifulSoup, files: dict[str, Path]) -> list[dict[str, str]]:
    assets = []
    total = 0
    for el in soup.find_all():
        for name in ("srcset", "poster", "ping", "background", "action", "srcdoc"):
            el.attrs.pop(name, None)
        for attr in ("href", "xlink:href"):
            url = str(el.get(attr, ""))
            if url and not (
                url.startswith("#")
                or (
                    el.name == "a"
                    and url.startswith(("https://", "http://", "mailto:"))
                )
            ):
                del el[attr]
        url = unquote(str(el.attrs.pop("data" if el.name == "object" else "src", "")))
        if el.name not in {"img", "object"}:
            continue
        if el.name == "object":
            el.name = "img"
            el.clear()
            el.attrs.pop("type", None)
            el.can_be_empty_element = True
        path = files.get(url)
        mime = _MIME.get(path.suffix.lower()) if path else None
        if not path or not mime:
            assets.append({"status": "omitted"})
            continue
        total += path.stat().st_size
        if total > _LIMIT:
            msg = "内嵌资源超过 256 MiB"
            raise ValueError(msg)
        data = path.read_bytes()
        el["src"] = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
        assets.append(
            {
                "status": "embedded",
                "path": url,
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    return assets


def _structure(path: Path) -> dict[str, Any]:
    """实际重读交付页，检查标签、父子关系、属性与链接落点。"""
    parser = etree.HTMLParser(encoding="utf-8", no_network=True)
    articles = etree.parse(str(path), parser).xpath("//article")
    if len(articles) != 1:
        msg = "无法重读唯一的文章，未发布"
        raise ValueError(msg)
    article = articles[0]
    digest = hashlib.sha256()
    for el in article.iter():
        if isinstance(el.tag, str):
            digest.update(repr((el.tag, len(el), sorted(el.attrib.items()))).encode())
    ids = Counter(article.xpath(".//@id"))
    links = [
        unquote(h[1:])
        for h in article.xpath(".//a/@href")
        if h.startswith("#") and len(h) > 1
    ]
    return {
        "sha256": digest.hexdigest(),
        "math": len(article.xpath(".//math")),
        "tex_annotations": len(
            article.xpath('.//math//annotation[@encoding="application/x-tex"]')
        ),
        "unparsed_math": len(
            article.xpath(
                './/*[contains(concat(" ", normalize-space(@class), " "), " ltx_math_unparsed ")]'
            )
        ),
        "images": len(article.xpath(".//img[@src]")),
        "links": len(links),
        "unresolved_links": sum(ids[h] != 1 for h in links),
        "anchors": len(article.xpath(".//@data-chunk")),
    }


def _render(
    raw: Path, dest: Path, sources: dict[str, Path], chunks: list[dict[str, Any]]
) -> dict[str, Any]:
    files = _files(raw)
    index = files.get("index.html")
    if not index:
        msg = "oxide 未生成 index.html"
        raise ValueError(msg)
    soup, targets = editable_html(index.read_text(encoding="utf-8"))
    before = len(soup.select("article math"))
    assets = _offline(soup, files)
    (dest / "en.html").write_text(str(soup), encoding="utf-8")
    units = project_frozen(targets, sources, chunks)
    (dest / "zh.html").write_text(str(soup), encoding="utf-8")
    structure = _structure(dest / "en.html")
    if structure["math"] != before or structure != _structure(dest / "zh.html"):
        msg = "双语 HTML 结构不一致或公式丢失，未发布"
        raise ValueError(msg)
    applied = [r for r in units if r["status"] == "applied"]
    return {
        "assets": assets,
        "structure": structure,
        "units": units,
        "coverage": {
            "applied": len(applied),
            "total": len(units),
            "body_applied": sum(r["kind"] == "para" for r in applied),
            "body_total": sum(r["kind"] == "para" for r in units),
            "frozen_total": len(chunks),
            "reasons": dict(Counter(r["status"] for r in units)),
        },
        "documents": {
            name: sha256_file(dest / name) for name in ("en.html", "zh.html")
        },
    }


def build_oxide(
    source: Path, *, main: str, dual: Path, out: Path, binary: str = "latexml_oxide"
) -> dict[str, Any]:
    """从原文工程和 dual.json 生成独立 HTML 目录。转换或校验失败不发布。"""
    source = source.resolve(strict=True)
    out = out.absolute()
    if out.exists() or out.is_symlink() or out.resolve().is_relative_to(source):
        msg = "输出应为原文工程外的新目录"
        raise ValueError(msg)
    files = _files(source)
    if not safe_rel(main) or main not in files or not main.lower().endswith(".tex"):
        msg = "主文件必须是工程内 .tex 相对路径"
        raise ValueError(msg)
    if not dual.is_file() or dual.stat().st_size > _LIMIT:
        msg = "请提供不超过 256 MiB 的 dual.json 文件"
        raise ValueError(msg)
    payload = dual.read_bytes()
    doc = json.loads(payload)
    if (
        not isinstance(doc, dict)
        or doc.get("version") != 1
        or not isinstance(doc.get("chunks"), list)
    ):
        msg = "需要 version 1 dual.json"
        raise ValueError(msg)
    inputs = {key: sha256_file(path) for key, path in sorted(files.items())}
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        raw = Path(temp) / "raw"
        raw.mkdir()
        _convert(source, main, raw, binary)
        dest = Path(temp) / "html"
        dest.mkdir()
        report = _render(raw, dest, files, doc["chunks"])
        report.update(
            version=1,
            oxide=_VERSION,
            binary_sha256=_SHA,
            flags=_FLAGS,
            main=main,
            dual_sha256=hashlib.sha256(payload).hexdigest(),
            sources=inputs,
        )
        atomic_json(dest / "manifest.json", report)
        dest.rename(out)
    return report
