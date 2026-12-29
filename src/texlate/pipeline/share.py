"""L2 共享缓存寻址、打包、校验与引擎无关分块对账（``pipeline/share.py``）。

严格位于 L2 层（零 ``server`` 依赖），兼容扁平产物目录与 ``builds/rev-<N>-<eng>-<token>/`` 路径映射。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import secrets
import shutil
import tempfile
import threading
import zipfile
import zlib
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from texlate.core.config import (
    ENV_CACHE_SCOPE,
    ENV_ENV_JUDGE,
    ENV_NO_RESID_SWEEP,
    ENV_NO_SEQ_MARKS,
    env_flag,
    env_str,
    opt_switch,
    utc_now,
)
from texlate.core.fs import safe_is_file, safe_resolve
from texlate.core.text import CJK_RX, append_jsonl
from texlate.llm.protocol.prompts import PROMPT_VERSION
from texlate.llm.validate import validate_pair
from texlate.pipeline.config import (
    RepairPolicy,
    ShareRejectError,
    context_guidance_of,
    front_matter_of,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

log = logging.getLogger(__name__)

SHARE_FORMAT: Final = "texlate-share/1"
MANIFEST_NAME: Final = "manifest.json"
ARTIFACT_NAMES: Final = ("zh-src.zip", "zh.pdf", "dual.json")
REQUIRED_ARTIFACTS: Final = ("zh-src.zip", "dual.json")
KEY_PART_FIELDS: Final = (
    "arxiv_id",
    "version",
    "model",
    "prompt_ver",
    "target_lang",
    "glossary_hash",
    "pipeline_ver",
)
_EMPTY_OK: Final = frozenset({"version", "glossary_hash"})
#: 管线产物与共享包语义纪元——与包版本号 ``__version__`` 解耦，仅在产物协议演进时升级
PIPELINE_SCHEMA: Final = "texlate-p2"
#: 共享清单 ``pipeline_ver`` 字段值（不再重复嵌套 ``PROMPT_VERSION``，由 ``prompt_ver`` 独立承载）
PIPELINE_VERSION: Final = PIPELINE_SCHEMA
_MANIFEST_MAX: Final = 1 << 20
_MEMBER_MAX: Final = 256 << 20
_ARTIFACT_MAX: Final = 64
_INFLATED_MAX: Final = 300 << 20
_DUAL_JSON_MAX: Final = 32 << 20
_SHA256_HEX_LEN: Final = 64
_NAME_MAX: Final = 255
_MANIFEST_FIELD_MAX: Final = 256
_ZIP_ERRORS: Final = (
    OSError,
    zipfile.BadZipFile,
    RuntimeError,
    NotImplementedError,
    zlib.error,
)
OPTION_FALSE_WORDS: Final = frozenset({"", "0", "false", "no", "off"})


class ShareError(Exception):
    """共享缓存包校验或打包失败异常。"""


@dataclass(frozen=True)
class ShareArtifact:
    """``manifest.json`` 中经校验的单个产物元信息条目。"""

    sha256: str
    size: int


@dataclass(frozen=True)
class ShareManifest:
    """``unpack_share`` 返回的已校验 ``manifest.json`` 视图。"""

    fmt: str
    share_key: str
    key_parts: dict[str, str]
    artifacts: dict[str, ShareArtifact]
    contributor: str
    created_at: str


def _norm_version(version: object) -> str:
    if version is None:
        return ""
    v = str(version).strip()
    if not v:
        return ""
    return v if v.startswith("v") else f"v{v}"


def share_key(  # noqa: PLR0913, PLR0917
    arxiv_id: str,
    version: int | str | None,
    model: str,
    prompt_ver: str,
    target_lang: str,
    glossary_hash: str,
    pipeline_ver: str,
    *,
    front_matter: str = "",
) -> str:
    """计算公开内容寻址的 ``share_key``。"""
    ver = _norm_version(version)
    parts = [
        arxiv_id.strip(),
        ver,
        model.strip(),
        prompt_ver.strip(),
        target_lang.strip(),
        glossary_hash.strip(),
    ]
    fm = front_matter.strip()
    if fm:
        parts.append(fm)
    parts.append(pipeline_ver.strip())
    for part in parts[:-1]:
        if "|" in part:
            msg = f"share_key component must not contain '|': {part!r}"
            raise ShareError(msg)
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def cache_scope() -> str:
    """读取 ``TEXLATE_CACHE_SCOPE``：``shared``（默认）或 ``per_key``。"""
    v = env_str(ENV_CACHE_SCOPE) or "shared"
    if v == "per_key":
        return "per_key"
    if v != "shared":
        log.warning("TEXLATE_CACHE_SCOPE=%r invalid, falling back to shared", v)
    return "shared"


def _artifact_options(
    options: Mapping[str, Any], config: Mapping[str, Any]
) -> dict[str, object]:
    """仅选取影响产物的参数。并发、鉴权、审计及任意扩展字段不参与寻址。"""
    repair = RepairPolicy.resolve(options)
    glossary = str(options.get("glossary") or config.get("glossary") or "")
    return {
        "engine": str(options.get("engine") or "auto"),
        "main": str(options.get("main") or ""),
        "glossary": glossary,
        "glossary_dir": str(config.get("glossary_dir") or "") if glossary else "",
        "auto_glossary": opt_switch(options, "auto_glossary", lambda: True),
        "context_guidance": context_guidance_of(options, config),
        "retry_model": str(options.get("retry_model") or "").strip(),
        "custom_system_prompt": str(options.get("custom_system_prompt") or ""),
        "send_temperature": bool(options.get("send_temperature")),
        "fixloop": repair.fixloop,
        "logfix": repair.logfix,
        "fixloop_llm": opt_switch(options, "fixloop_llm", lambda: False),
        "env_judge": opt_switch(
            options, "env_judge", lambda: env_flag(ENV_ENV_JUDGE, default=False)
        ),
        "resid_sweep": opt_switch(
            options,
            "resid_sweep",
            lambda: not env_flag(ENV_NO_RESID_SWEEP, default=False),
        ),
        "seq_marks": opt_switch(
            options, "seq_marks", lambda: not env_flag(ENV_NO_SEQ_MARKS, default=False)
        ),
    }


def cache_key_for(  # noqa: PLR0913
    *,
    arxiv_id: str,
    version: int | None,
    model: str,
    target_lang: str,
    api_key: str = "",
    source: str = "eprint",
    front_matter: frozenset[str] | None = None,
    reasoning_effort: str = "",
    options: Mapping[str, Any] | None = None,
    config: Mapping[str, Any] | None = None,
    glossary_hash: str = "",
) -> str:
    """计算产物级去重缓存键（按显式 ``PIPELINE_SCHEMA`` + ``PROMPT_VERSION`` 寻址）。"""
    ver = f"v{version}" if version else ""
    material = (
        f"{arxiv_id}@{ver}|{model}|{PIPELINE_SCHEMA}|{PROMPT_VERSION}|{target_lang}"
    )
    if source != "eprint":
        material += f"|src:{source}"
    if front_matter:
        material += f"|fm:{','.join(sorted(front_matter))}"
    if reasoning_effort:
        material += f"|re:{reasoning_effort}"
    # 显式任务参数（含空前言集合）隔离旧键，防止历史非默认产物命中默认请求。
    if options is not None or front_matter is not None or glossary_hash:
        output = _artifact_options(options or {}, config or {})
        if options and options.get("channel_id"):
            output["channel_id"] = options["channel_id"]
            output["base_url"] = (config or {}).get("base_url")
            output["dialect"] = (config or {}).get("dialect")
        output["glossary_hash"] = glossary_hash
        material += "|output:" + json.dumps(
            output, sort_keys=True, separators=(",", ":")
        )
    if cache_scope() == "per_key":
        material += f"|k:{hashlib.sha256(api_key.encode()).hexdigest()[:16]}"
    return hashlib.sha256(material.encode()).hexdigest()


def glossary_content_hash(
    *,
    user_layer: Path | None,
    local_layer: Path | None,
    fallback_user: Path | None = None,
    strict_layers: frozenset[Path] = frozenset(),
) -> str:
    """计算生效自定义术语表各层的组合 SHA-256 指纹。"""
    gfile = user_layer if user_layer is not None and safe_is_file(user_layer) else None
    if gfile is None and fallback_user is not None and safe_is_file(fallback_user):
        gfile = fallback_user
    files = [f for f in (gfile, local_layer) if f is not None and safe_is_file(f)]
    if not files:
        return ""
    strict = frozenset(strict_layers)
    h = hashlib.sha256()
    hashed = 0
    for f in files:
        try:
            h.update(hashlib.sha256(f.read_bytes()).digest())
        except OSError as e:
            if f in strict:
                msg = f"glossary layer {f} unreadable: {e}"
                raise ShareError(msg) from e
            log.warning("glossary layer %s unreadable (%s) — treated as absent", f, e)
        else:
            hashed += 1
    return h.hexdigest() if hashed else ""


def _key_parts(manifest: Mapping[str, object]) -> dict[str, str]:
    parts: dict[str, str] = {}
    for field_name in KEY_PART_FIELDS:
        if field_name not in manifest:
            msg = f"manifest missing key part: {field_name}"
            raise ShareError(msg)
        raw = manifest[field_name]
        if raw is None:
            if field_name in _EMPTY_OK:
                parts[field_name] = ""
                continue
            msg = f"manifest key part empty: {field_name}"
            raise ShareError(msg)
        value = _norm_version(raw) if field_name == "version" else str(raw).strip()
        if not value and field_name not in _EMPTY_OK:
            msg = f"manifest key part empty: {field_name}"
            raise ShareError(msg)
        if len(value.encode("utf-8", "replace")) > _MANIFEST_FIELD_MAX:
            msg = f"manifest key part too large: {field_name} > {_MANIFEST_FIELD_MAX}B"
            raise ShareError(msg)
        parts[field_name] = value
    fm_raw = manifest.get("front_matter")
    fm = "" if fm_raw is None else str(fm_raw).strip()
    if len(fm.encode("utf-8", "replace")) > _MANIFEST_FIELD_MAX:
        msg = f"manifest key part too large: front_matter > {_MANIFEST_FIELD_MAX}B"
        raise ShareError(msg)
    if fm:
        parts["front_matter"] = fm
    return parts


def _derive_key(parts: Mapping[str, str]) -> str:
    return share_key(
        parts["arxiv_id"],
        parts["version"],
        parts["model"],
        parts["prompt_ver"],
        parts["target_lang"],
        parts["glossary_hash"],
        parts["pipeline_ver"],
        front_matter=parts.get("front_matter") or "",
    )


def share_manifest(  # noqa: PLR0913
    *,
    arxiv_base: str,
    version: int | None,
    model: str,
    target_lang: str,
    glossary_hash: str,
    options: Mapping[str, Any],
    contributor: str | None = None,
) -> dict[str, object]:
    """构造规范的 7 段（含可选 ``front_matter``/``contributor``）共享清单字典。"""
    manifest: dict[str, object] = {
        "arxiv_id": arxiv_base,
        "version": f"v{version}" if version is not None else "",
        "model": model,
        "prompt_ver": PROMPT_VERSION,
        "target_lang": target_lang,
        "glossary_hash": glossary_hash,
        "front_matter": ",".join(sorted(front_matter_of(options))),
        "pipeline_ver": PIPELINE_VERSION,
    }
    if contributor:
        manifest["contributor"] = contributor
    return manifest


def _pack_member(
    zf: zipfile.ZipFile, name: str, src: Path
) -> tuple[dict[str, object], int]:
    digest = hashlib.sha256()
    written = 0
    with zf.open(name, "w") as member, src.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            written += len(chunk)
            if written > _MEMBER_MAX:
                msg = f"artifact too large: {name} ({written}B > {_MEMBER_MAX}B)"
                raise ShareError(msg)
            member.write(chunk)
            digest.update(chunk)
    return {"sha256": digest.hexdigest(), "bytes": written}, written


def _manifest_field_str(doc: Mapping[str, Any], name: str) -> str:
    value = str(doc.get(name) or "")
    if len(value.encode("utf-8", "replace")) > _MANIFEST_FIELD_MAX:
        msg = f"manifest {name} too large: >{_MANIFEST_FIELD_MAX}B"
        raise ShareError(msg)
    return value


def _pack_share_with_manifest(
    work_dir: Path,
    manifest: Mapping[str, object],
    *,
    out_dir: Path | None = None,
    artifact_paths: Mapping[str, Path] | None = None,
    mirror_path: Path | None = None,
) -> tuple[Path, ShareManifest]:
    """打包现有产物与自校验 ``manifest.json``，返回 ``(bundle_path, ShareManifest)``。"""
    parts = _key_parts(manifest)
    key = _derive_key(parts)
    given = manifest.get("share_key")
    if given is not None and str(given) != key:
        msg = f"share_key mismatch: given {given!r} != derived {key}"
        raise ShareError(msg)
    planned: list[tuple[str, Path]] = []
    for name in ARTIFACT_NAMES:
        src = (
            artifact_paths[name]
            if artifact_paths is not None and name in artifact_paths
            else work_dir / name
        )
        if not src.is_file():
            if name in REQUIRED_ARTIFACTS:
                msg = f"artifact missing in work_dir: {name}"
                raise ShareError(msg)
            log.info("optional artifact absent, omitted from bundle: %s", name)
            continue
        if src.stat().st_size > _MEMBER_MAX:
            msg = f"artifact too large: {name}"
            raise ShareError(msg)
        planned.append((name, src))
    doc: dict[str, object] = {
        "format": SHARE_FORMAT,
        "share_key": key,
        "key_parts": parts,
        "artifacts": {},
        "contributor": _manifest_field_str(manifest, "contributor")
        or f"c-{secrets.token_hex(8)}",
        "created_at": _manifest_field_str(manifest, "created_at") or utc_now(),
    }
    out = (out_dir or work_dir) / f"{key}.share.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{secrets.token_hex(4)}.tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            artifacts: dict[str, dict[str, object]] = {}
            total = 0
            for name, src in planned:
                entry, written = _pack_member(zf, name, src)
                artifacts[name] = entry
                total += written
                if total > _INFLATED_MAX:
                    msg = (
                        f"artifacts too large in aggregate: {total}B > {_INFLATED_MAX}B"
                    )
                    raise ShareError(msg)
            doc["artifacts"] = artifacts
            manifest_blob = (
                json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
            ).encode()
            if len(manifest_blob) > _MANIFEST_MAX:
                msg = f"manifest too large: {len(manifest_blob)}B > {_MANIFEST_MAX}B"
                raise ShareError(msg)
            zf.writestr(MANIFEST_NAME, manifest_blob)
        verified_mf = _verify_packed_share(tmp)
        # 公共文件名按共享键复用，先为本次请求留存已校验的独立副本。
        if mirror_path is not None:
            shutil.copyfile(tmp, mirror_path)
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
    return out, verified_mf


def pack_share(
    work_dir: Path,
    manifest: Mapping[str, object],
    *,
    out_dir: Path | None = None,
    artifact_paths: Mapping[str, Path] | None = None,
) -> Path:
    """打包现有产物与自校验 ``manifest.json``，产出 ``{share_key}.share.zip``。

    ``artifact_paths`` 可显式指定 ``"zh-src.zip"`` / ``"zh.pdf"`` / ``"dual.json"``
    的路径（例如 ``builds/rev-<N>-<eng>-<token>/`` 下的产物）；未指定时默认从 ``work_dir`` 读取。
    """
    bundle, _mf = _pack_share_with_manifest(
        work_dir, manifest, out_dir=out_dir, artifact_paths=artifact_paths
    )
    return bundle


def _name_ok(name: object) -> bool:
    return (
        isinstance(name, str)
        and bool(name)
        and name not in (".", "..")
        and "/" not in name
        and "\\" not in name
        and "\x00" not in name
        and len(os.fsencode(name)) <= _NAME_MAX
    )


def _read_member_capped(
    zf: zipfile.ZipFile, info: zipfile.ZipInfo, cap: int, what: str
) -> bytes:
    try:
        with zf.open(info) as fp:
            return fp.read(cap + 1)
    except _ZIP_ERRORS as e:
        msg = f"{what}: {e}"
        raise ShareError(msg) from e


def _read_manifest(zf: zipfile.ZipFile) -> dict[str, Any]:
    try:
        info = zf.getinfo(MANIFEST_NAME)
    except KeyError as e:
        msg = f"{MANIFEST_NAME} missing from bundle"
        raise ShareError(msg) from e
    if info.file_size > _MANIFEST_MAX:
        msg = f"{MANIFEST_NAME} too large: {info.file_size}B"
        raise ShareError(msg)
    blob = _read_member_capped(zf, info, _MANIFEST_MAX, f"{MANIFEST_NAME} unreadable")
    if len(blob) > _MANIFEST_MAX:
        msg = f"{MANIFEST_NAME} too large: {len(blob)}B"
        raise ShareError(msg)
    try:
        doc = json.loads(blob)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
        msg = f"{MANIFEST_NAME} unreadable: {e}"
        raise ShareError(msg) from e
    if not isinstance(doc, dict):
        msg = f"{MANIFEST_NAME} is not a JSON object"
        raise ShareError(msg)
    return doc


def _artifact_checked(name: object, entry: object) -> ShareArtifact:
    if not _name_ok(name):
        msg = f"unsafe artifact name: {name!r}"
        raise ShareError(msg)
    if not isinstance(entry, dict):
        msg = f"artifact entry not an object: {name}"
        raise ShareError(msg)
    sha, size = entry.get("sha256"), entry.get("bytes")
    hex_ok = isinstance(sha, str) and len(sha) == _SHA256_HEX_LEN
    if hex_ok:
        try:
            bytes.fromhex(sha)
        except ValueError:
            hex_ok = False
    size_ok = (
        isinstance(size, int)
        and not isinstance(size, bool)
        and 0 <= size <= _MEMBER_MAX
    )
    if not (hex_ok and size_ok):
        msg = f"artifact entry malformed: {name}"
        raise ShareError(msg)
    return ShareArtifact(sha256=str(sha), size=int(size))


def _manifest_checked(doc: Mapping[str, Any]) -> ShareManifest:
    fmt = doc.get("format")
    if fmt != SHARE_FORMAT:
        msg = f"unsupported share format: {fmt!r}"
        raise ShareError(msg)
    raw_parts = doc.get("key_parts")
    if not isinstance(raw_parts, dict):
        msg = "key_parts missing or not an object"
        raise ShareError(msg)
    parts = _key_parts(raw_parts)
    derived = _derive_key(parts)
    if doc.get("share_key") != derived:
        msg = "share_key missing or does not match key_parts"
        raise ShareError(msg)
    raw_arts = doc.get("artifacts")
    if not isinstance(raw_arts, dict) or not raw_arts:
        msg = "artifacts missing or not an object"
        raise ShareError(msg)
    if len(raw_arts) > _ARTIFACT_MAX:
        msg = f"too many artifacts: {len(raw_arts)} > {_ARTIFACT_MAX}"
        raise ShareError(msg)
    missing = [n for n in REQUIRED_ARTIFACTS if n not in raw_arts]
    if missing:
        msg = f"required artifacts absent from manifest: {missing}"
        raise ShareError(msg)
    arts = {str(n): _artifact_checked(n, a) for n, a in raw_arts.items()}
    total = sum(a.size for a in arts.values())
    if total > _INFLATED_MAX:
        msg = f"artifacts too large in aggregate: {total}B > {_INFLATED_MAX}B"
        raise ShareError(msg)
    return ShareManifest(
        fmt=SHARE_FORMAT,
        share_key=derived,
        key_parts=parts,
        artifacts=arts,
        contributor=_manifest_field_str(doc, "contributor"),
        created_at=_manifest_field_str(doc, "created_at"),
    )


def _extract_verified(
    zf: zipfile.ZipFile, name: str, art: ShareArtifact, dest: Path
) -> None:
    try:
        info = zf.getinfo(name)
    except KeyError as e:
        msg = f"artifact member missing from bundle: {name}"
        raise ShareError(msg) from e
    if info.file_size != art.size:
        msg = (
            f"size mismatch for {name}: "
            f"manifest {art.size}B != member {info.file_size}B"
        )
        raise ShareError(msg)
    blob = _read_member_capped(zf, info, art.size, f"corrupt member: {name}")
    if len(blob) != art.size or hashlib.sha256(blob).hexdigest() != art.sha256:
        msg = f"sha256 mismatch for artifact: {name}"
        raise ShareError(msg)
    (dest / name).write_bytes(blob)


def _publish_artifacts(
    artifacts: dict[str, ShareArtifact], tmp: Path, dest: Path
) -> None:
    for name in artifacts:
        if (dest / name).is_dir():
            msg = f"publish target is a directory: {dest / name}"
            raise IsADirectoryError(msg)
    backup = Path(tempfile.mkdtemp(prefix=f".{dest.name}.bak.", dir=dest))
    published: list[str] = []
    try:
        for name in artifacts:
            target = dest / name
            if target.is_symlink() or target.exists():
                target.replace(backup / name)
        for name in artifacts:
            (tmp / name).replace(dest / name)
            published.append(name)
    except BaseException:
        for name in published:
            with contextlib.suppress(OSError):
                (dest / name).unlink()
        for name in artifacts:
            rescued = backup / name
            if rescued.is_symlink() or rescued.exists():
                with contextlib.suppress(OSError):
                    rescued.replace(dest / name)
        raise
    finally:
        shutil.rmtree(backup, ignore_errors=True)


def _verify_packed_share(path: Path) -> ShareManifest:
    """流式校验打包产物（CRC + manifest + 成员大小），免除全量自解压落盘。"""
    try:
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            if bad is not None:
                msg = f"corrupt member in packed bundle: {bad}"
                raise ShareError(msg)
            mf = _manifest_checked(_read_manifest(zf))
            for name, art in mf.artifacts.items():
                try:
                    info = zf.getinfo(name)
                except KeyError as e:
                    msg = f"artifact member missing from bundle: {name}"
                    raise ShareError(msg) from e
                if info.file_size != art.size:
                    msg = (
                        f"size mismatch for {name}: "
                        f"manifest {art.size}B != member {info.file_size}B"
                    )
                    raise ShareError(msg)
            return mf
    except (*_ZIP_ERRORS, UnicodeDecodeError) as e:
        msg = f"not a readable share bundle: {path}"
        raise ShareError(msg) from e


def unpack_share(path: Path, dest: Path) -> ShareManifest:
    """校验并事务化解压 ``.share.zip`` 到 ``dest`` 目录。"""
    try:
        zf = zipfile.ZipFile(path)
    except (*_ZIP_ERRORS, UnicodeDecodeError) as e:
        msg = f"not a readable share bundle: {path}"
        raise ShareError(msg) from e
    with zf:
        mf = _manifest_checked(_read_manifest(zf))
        fresh = not dest.exists()
        dest.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=f".{dest.name}.", dir=dest))
        try:
            for name, art in mf.artifacts.items():
                _extract_verified(zf, name, art, tmp)
            _publish_artifacts(mf.artifacts, tmp, dest)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            if fresh:
                with contextlib.suppress(OSError):
                    dest.rmdir()
        extra = set(zf.namelist()) - {MANIFEST_NAME, *mf.artifacts}
        if extra:
            log.debug("share bundle extra members ignored: %s", sorted(extra))
        return mf


# ---------------------------------------------------------------- 索引读写


def index_append(
    index_path: Path, manifest: ShareManifest, url: str, package_bytes: int
) -> dict[str, Any]:
    """向 ``index.jsonl`` 追加一条已校验的共享包索引记录。"""
    row: dict[str, Any] = {
        "share_key": manifest.share_key,
        "url": url,
        "key_parts": manifest.key_parts,
        "bytes": package_bytes,
        "created_at": manifest.created_at,
        "contributor": manifest.contributor,
    }
    append_jsonl(index_path, row)
    return row


_INDEX_CACHE_MAX: Final = 8
_INDEX_CACHE_LOCK = threading.Lock()
_INDEX_CACHE: dict[Path, tuple[int, int, dict[str, dict[str, Any]]]] = {}


def _index_rows(text: str) -> tuple[dict[str, dict[str, Any]], list[int]]:
    rows: dict[str, dict[str, Any]] = {}
    bad_lines: list[int] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            bad_lines.append(lineno)
            continue
        if not isinstance(row, dict):
            bad_lines.append(lineno)
            continue
        key = row.get("share_key")
        if isinstance(key, str):
            rows[key] = row
    return rows, bad_lines


def index_lookup(index_path: Path, share_key: str) -> dict[str, Any] | None:
    """在 ``index.jsonl`` 中按 ``share_key`` 查表（后写覆盖，按文件 fstat 缓存）。"""
    key_path = index_path.resolve()
    try:
        with key_path.open("r", encoding="utf-8") as fh:
            st = os.fstat(fh.fileno())
            with _INDEX_CACHE_LOCK:
                hit = _INDEX_CACHE.get(key_path)
                if (
                    hit is not None
                    and hit[0] == st.st_mtime_ns
                    and hit[1] == st.st_size
                ):
                    return hit[2].get(share_key)
            text = fh.read()
    except FileNotFoundError:
        return None
    rows, bad_lines = _index_rows(text)
    if bad_lines:
        log.warning("share index %s: skipped malformed lines %s", key_path, bad_lines)
    with _INDEX_CACHE_LOCK:
        if len(_INDEX_CACHE) >= _INDEX_CACHE_MAX:
            _INDEX_CACHE.clear()
        _INDEX_CACHE[key_path] = (st.st_mtime_ns, st.st_size, rows)
    return rows.get(share_key)


def task_cache_key(  # noqa: PLR0913 -- 与 cache_key_for 参数面对齐，从 options 统一派生默认值
    *,
    arxiv_id: str,
    version: int | None,
    model: str,
    target_lang: str,
    options: Mapping[str, Any],
    config: Mapping[str, Any],
    api_key: str = "",
    source: str | None = None,
    front_matter: frozenset[str] | None = None,
    reasoning_effort: str | None = None,
    glossary_hash: str = "",
) -> str:
    """从任务参数与配置快照统一派生去重 ``cache_key``，消除多端组装漂移。"""
    return cache_key_for(
        arxiv_id=arxiv_id,
        version=version,
        model=model,
        target_lang=target_lang,
        api_key=api_key,
        source=str(options.get("source") or "eprint") if source is None else source,
        front_matter=front_matter_of(options) if front_matter is None else front_matter,
        reasoning_effort=(
            str(options.get("reasoning_effort") or "")
            if reasoning_effort is None
            else reasoning_effort
        ),
        options=options,
        config=config,
        glossary_hash=glossary_hash,
    )


def resolve_share_bundle(out_dir: Path, key: str) -> tuple[str, Path] | None:
    """按 ``share_key`` 查询 ``index.jsonl`` 并校验包文件名与目录边界，返回 ``(name, path)``。"""
    hit = index_lookup(out_dir / "index.jsonl", key)
    if hit is None:
        return None
    name = hit.get("url")
    if not _name_ok(name):
        return None
    assert isinstance(name, str)  # noqa: S101 -- _name_ok 已校验 str
    root_r = safe_resolve(out_dir)
    bundle = safe_resolve(out_dir / name)
    if (
        root_r is None
        or bundle is None
        or not bundle.is_relative_to(root_r)
        or not bundle.is_file()
    ):
        return None
    return name, bundle


def share_pack_publish(
    work_dir: Path,
    manifest: Mapping[str, object],
    out_dir: Path,
    *,
    artifact_paths: Mapping[str, Path] | None = None,
    mirror_path: Path | None = None,
) -> tuple[Path, ShareManifest]:
    """发布自检通过的共享包。调用方可指定独占的临时镜像路径并负责清理。"""
    bundle, mf = _pack_share_with_manifest(
        work_dir,
        manifest,
        out_dir=out_dir,
        artifact_paths=artifact_paths,
        mirror_path=mirror_path,
    )
    index_append(
        out_dir / "index.jsonl",
        mf,
        url=bundle.name,
        package_bytes=(mirror_path or bundle).stat().st_size,
    )
    return bundle, mf


# ---------------------------------------------------------------- 引擎无关分块对账


def _share_pool(raw: list[object]) -> dict[tuple[str, str], deque[str]]:
    pool: dict[tuple[str, str], deque[str]] = defaultdict(deque)
    for c in raw:
        if not isinstance(c, dict):
            continue
        src_file, en, zh = c.get("src_file"), c.get("en"), c.get("zh")
        if not (isinstance(src_file, str) and isinstance(en, str)):
            continue
        if not isinstance(zh, str) or not zh.strip():
            continue
        if zh == en and not CJK_RX.search(zh):
            continue
        pool[(src_file, en)].append(zh)
    return pool


def _share_row(
    r: Mapping[str, Any], pool: dict[tuple[str, str], deque[str]]
) -> tuple[str, dict[str, Any] | None]:
    if r["status"] != "pending":
        return ("resumed_ok" if r["status"] == "ok" else "resumed", None)
    q = pool.get((str(r["src_file"]), str(r["src_text"])))
    if not q:
        return "missed", {
            "status": "fallback_orig",
            "translation": str(r["src_text"]),
            "error_code": "share_miss",
        }
    zh = q.popleft()
    rep = validate_pair(str(r["src_text"]), zh)
    if rep.ok:
        return "ok", {"status": "ok", "translation": zh}
    return "dropped", {
        "status": "fallback_orig",
        "translation": str(r["src_text"]),
        "error_code": "validate",
        "warnings": json.dumps(
            [f"share_validate: {rep.feedback()}"], ensure_ascii=False
        ),
    }


def reconcile_share_chunks(  # noqa: C901 -- 对账决策矩阵
    dual_path: Path,
    local_rows: Sequence[Mapping[str, Any]],
    *,
    should_cancel: Callable[[], bool] | None = None,
) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, int]]:
    """将共享包中的 ``dual.json`` 与本地 ``base/`` 分块执行引擎无关对账。

    返回 ``(chunk_updates, stats)``，其中 ``chunk_updates`` 为 ``[(chunk_id, fields)]``，
    ``stats`` 为 ``{total, matched, dropped, missed, extra}``。若 JSON 损坏或零命中，
    抛出 :class:`ShareRejectError`。
    """
    try:
        if dual_path.stat().st_size > _DUAL_JSON_MAX:
            msg = f"dual.json too large: >{_DUAL_JSON_MAX}B"
            raise ShareRejectError(msg)
        doc = json.loads(dual_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        msg = f"dual.json unreadable: {e}"
        raise ShareRejectError(msg) from e
    raw = doc.get("chunks") if isinstance(doc, dict) else None
    if not isinstance(raw, list):
        msg = "dual.json missing chunks[]"
        raise ShareRejectError(msg)
    pool = _share_pool(raw)
    updates: list[tuple[str, dict[str, Any]]] = []
    total = matched = dropped = missed = 0
    for r in local_rows:
        if should_cancel is not None and should_cancel():
            raise asyncio.CancelledError
        total += 1
        outcome, upd = _share_row(r, pool)
        if upd is not None:
            updates.append((str(r["chunk_id"]), upd))
        if outcome in ("ok", "resumed_ok"):
            matched += 1
        elif outcome == "dropped":
            dropped += 1
        elif outcome == "missed":
            missed += 1
    if matched == 0:
        msg = (
            f"share chunks 对账零命中（包内 {len(raw)} 条 vs 本地 "
            f"{total} 块）——包与本源不对应"
        )
        raise ShareRejectError(msg)
    return updates, {
        "total": total,
        "matched": matched,
        "dropped": dropped,
        "missed": missed,
        "extra": sum(len(q) for q in pool.values()),
    }


__all__ = [
    "ARTIFACT_NAMES",
    "KEY_PART_FIELDS",
    "MANIFEST_NAME",
    "OPTION_FALSE_WORDS",
    "PIPELINE_SCHEMA",
    "PIPELINE_VERSION",
    "REQUIRED_ARTIFACTS",
    "SHARE_FORMAT",
    "ShareArtifact",
    "ShareError",
    "ShareManifest",
    "cache_key_for",
    "cache_scope",
    "glossary_content_hash",
    "index_append",
    "index_lookup",
    "pack_share",
    "reconcile_share_chunks",
    "resolve_share_bundle",
    "share_key",
    "share_manifest",
    "share_pack_publish",
    "task_cache_key",
    "unpack_share",
]
