"""EPUB DRM 检测（仅检测，不做解密或规避）。"""

from __future__ import annotations

import zipfile
import zlib
from typing import TYPE_CHECKING

import defusedxml.ElementTree

from texlate.core.archive import bounded_zip_read

if TYPE_CHECKING:
    from pathlib import Path
from defusedxml.common import DefusedXmlException

DRM_MESSAGE = (
    "This EPUB is protected by DRM and cannot be translated; "
    "the tool does not and will not remove it."
)

#: 不含 ``META-INF/signatures.xml``：签名断言完整性而非 DRM。
PROTECTION_FILES = frozenset(
    {
        "META-INF/rights.xml",
        "META-INF/license.lcpl",
        "META-INF/sinf.xml",
    }
)

ENCRYPTION_FILE = "META-INF/encryption.xml"

#: 字体混淆不加密内容文档，不属于 DRM。
FONT_OBFUSCATION = frozenset(
    {
        "http://www.idpf.org/2008/embedding",
        "http://ns.adobe.com/pdf/enc#RC",
    }
)

_DECLARATION_MAX = 1 << 20


def _local_name(tag: object) -> str:
    """去命名空间取元素名，防恶意产物隐藏 AES 声明。"""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def check_epub(path: Path | str) -> str:  # noqa: PLR0911 -- DRM 规则逐条提前返回
    """声明 DRM 或 ``encryption.xml`` 不可解析返回 ``"drm"``；非 zip 或不存在交由后续读取器报错而返回 ``"ok"``。"""
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if names & PROTECTION_FILES:
                return "drm"
            if ENCRYPTION_FILE not in names:
                return "ok"
            try:
                declaration = bounded_zip_read(
                    archive, ENCRYPTION_FILE, _DECLARATION_MAX
                )
            except (
                OSError,
                ValueError,
                KeyError,
                RuntimeError,
                NotImplementedError,
                zipfile.BadZipFile,
                zlib.error,
            ):
                return "drm"
    except (OSError, ValueError, zipfile.BadZipFile):
        return "ok"

    try:
        root = defusedxml.ElementTree.fromstring(declaration)
    except (defusedxml.ElementTree.ParseError, DefusedXmlException):
        return "drm"

    # 白名单判定：须确认每个加密条目均为字体混淆。
    entries = [el for el in root.iter() if _local_name(el.tag) == "EncryptedData"]
    if not entries:
        return "drm"
    for entry in entries:
        # 仅认直属 EncryptionMethod 子节点，防深层伪造节点掩盖加密方法。
        algorithms = [
            el.get("Algorithm")
            for el in entry
            if _local_name(el.tag) == "EncryptionMethod"
        ]
        if not algorithms:
            return "drm"
        if any(algorithm not in FONT_OBFUSCATION for algorithm in algorithms):
            return "drm"
    return "ok"
