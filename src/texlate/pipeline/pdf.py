"""L2 BabelDOC 外部进程 PDF 翻译管线（``pipeline/pdf.py``）。"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import glob
import json
import logging
import os
import re
import signal
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from texlate.core.config import (
    ENV_BABELDOC_TIMEOUT,
    env_float,
    filtered_env,
)
from texlate.core.text import is_cjk_cp
from texlate.pipeline.config import TARGET_LANGS
from texlate.xlat._errors import redact
from texlate.xlat.client import normalize_base_url

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

log = logging.getLogger(__name__)

try:
    import pty
except ImportError:
    pty = None  # type: ignore[assignment]

DEFAULT_TIMEOUT_S: Final = 3600.0
_CONFIG_FILENAME: Final = "babeldoc.toml"
_PUMP_CHUNK: Final = 65536
_POLL_S: Final = 0.5
_MAX_ERROR_SAMPLES: Final = 3
_MAX_ERRORS: Final = 64
_ERR_TAIL_CHARS: Final = 500
_CJK_MIN_RATIO: Final = 0.10

_ENV_PASS_EXACT: Final[frozenset[str]] = frozenset(
    {
        "HOME",
        "PATH",
        "TMPDIR",
        "TEMP",
        "TMP",
        "LANG",
        "TERM",
        "SystemRoot",
        "WINDIR",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "HF_ENDPOINT",
        "OMP_NUM_THREADS",
        "FAKE_BABELDOC_MODE",
    }
)
_ENV_PASS_PREFIX: Final = ("LC_",)

_ANSI_RE: Final = re.compile(
    r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|[()][0-2A-B]|[=>#][0-9]?|\][^\x1b\x07]*(?:\x07|\x1b\\))"
)
_OVERALL_RE: Final = re.compile(r"^translate\b.*?(\d+(?:\.\d+)?)\s*/\s*100")
_TQDM_RE: Final = re.compile(r"^(\d{1,3})\s*%\|")
_STAGE_ROW_RE: Final = re.compile(
    r"^([^\s(][^()]*?)\s*\(\d+\s*/\s*\d+\)"
    r"(?=\s*[━─═│┃%]|[:：]?\s*\d)"
)
_STAT_RES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("total_tokens", re.compile(r"Total tokens:\s*(\d+)")),
    ("prompt_tokens", re.compile(r"Prompt tokens:\s*(\d+)")),
    ("completion_tokens", re.compile(r"Completion tokens:\s*(\d+)")),
    ("cache_hit_prompt_tokens", re.compile(r"Cache hit prompt tokens:\s*(\d+)")),
    ("peak_memory_mb", re.compile(r"Peak memory usage:\s*([\d.]+)\s*MB")),
)
_COMPLETED_RE: Final = re.compile(
    r"Translation completed\.\s*Total:\s*(\d+),"
    r"\s*Successful:\s*(\d+),\s*Fallback:\s*(\d+)"
)
_SCANNED_RE: Final = re.compile(r"ScannedPDFError|Scanned PDF detected", re.IGNORECASE)
_ERROR_RES: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"translate error:\s*(.+)", re.IGNORECASE),
    re.compile(r"progress_monitor handle translate_error:\s*(.+)", re.IGNORECASE),
    re.compile(r"Error in part \d+:\s*(.+)", re.IGNORECASE),
    re.compile(r"Error:\s*(.+)"),
)
_RATE_RE: Final = re.compile(r"RateLimitError|too many requests|\b429\b", re.IGNORECASE)
_AUTH_RE: Final = re.compile(
    r"AuthenticationError|Incorrect API key|invalid api key|\b401\b", re.IGNORECASE
)


def lang_out_for(target_lang: str) -> str:
    """将产品语言码映射为 babeldoc 的 ``--lang-out`` 参数（默认 ``zh-CN``）。"""
    return target_lang if target_lang in TARGET_LANGS else "zh-CN"


def default_timeout() -> float:
    """读取 ``TEXLATE_BABELDOC_TIMEOUT`` 秒数，未配置或非正值时返回 ``DEFAULT_TIMEOUT_S``。"""
    v = env_float(ENV_BABELDOC_TIMEOUT, 0.0)
    return v if v > 0 else DEFAULT_TIMEOUT_S


@dataclass(slots=True)
class BabeldocJob:
    """单次 ``babeldoc`` 子进程调用的参数配置。"""

    src: Path
    outdir: Path
    workdir: Path
    model: str
    base_url: str
    api_key: str = ""
    lang_in: str = "en"
    lang_out: str = "zh-CN"
    qps: int = 4
    pages: str | None = None
    dual: bool = True
    mono: bool = True
    alternating: bool = True
    send_temperature: bool = False
    custom_system_prompt: str | None = None
    glossary_csv: Path | None = None
    timeout: float = DEFAULT_TIMEOUT_S


@dataclass(slots=True)
class BabeldocRun:
    """单次 ``babeldoc`` 子进程执行结果。"""

    rc: int
    seconds: float
    status: str  # 取值："ok" | "degraded" | "failed"
    error_code: str | None = None
    error: str = ""
    retryable: bool = True
    outputs: dict[str, Path] = field(default_factory=dict)
    stats: dict[str, Any] = field(default_factory=dict)
    stderr_tail: str = ""


def write_config(job: BabeldocJob) -> Path:
    """在 ``job.workdir`` 中以 0600 权限写出 TOML 凭证文件 ``babeldoc.toml``。"""
    cfg = job.workdir / _CONFIG_FILENAME
    cfg.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(cfg, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(
            "[babeldoc]\nopenai-api-key = "
            f"{json.dumps(job.api_key or 'texlate', ensure_ascii=False)}\n"
        )
    cfg.chmod(0o600)
    return cfg


def _openai_sdk_root(base_url: str) -> str:
    return f"{normalize_base_url(base_url)}/v1"


def build_argv(job: BabeldocJob, binary: str) -> list[str]:
    """组装 ``babeldoc`` 命令行参数（API Key 仅通过 ``-c`` TOML 文件传递）。"""
    argv = [
        binary,
        "--files",
        str(job.src),
        "--output",
        str(job.outdir),
        "--working-dir",
        str(job.workdir),
        "--lang-in",
        job.lang_in,
        "--lang-out",
        job.lang_out,
        "--openai",
        "--openai-model",
        job.model,
        "--qps",
        str(job.qps),
        "--watermark-output-mode",
        "no_watermark",
        "-c",
        str(job.workdir / _CONFIG_FILENAME),
    ]
    if job.base_url:
        argv += ["--openai-base-url", _openai_sdk_root(job.base_url)]
    if not job.send_temperature:
        argv.append("--no-send-temperature")
    if not job.dual:
        argv.append("--no-dual")
    if not job.mono:
        argv.append("--no-mono")
    if job.alternating:
        argv.append("--use-alternating-pages-dual")
    if job.pages:
        argv += ["--pages", job.pages]
    if job.custom_system_prompt:
        argv += ["--custom-system-prompt", job.custom_system_prompt]
    if job.glossary_csv is not None:
        argv += ["--glossary-files", str(job.glossary_csv)]
    return argv


def write_glossary_csv(path: Path, terms: list[tuple[str, str]]) -> Path | None:
    """写出供 ``babeldoc --glossary-files`` 使用的 ``source,target,tgt_lng`` CSV 文件。"""
    if not terms:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["source", "target", "tgt_lng"])
        w.writerows((en, zh, "") for en, zh in terms)
    return path


def tracking_paths(workdir: Path, stem: str) -> list[Path]:
    """查找 babeldoc 产出的 ``translate_tracking.json`` 路径列表。"""
    base = workdir / stem
    out: list[Path] = []
    main = base / "translate_tracking.json"
    if main.is_file():
        out.append(main)
    out.extend(sorted(base.glob("part_*/translate_tracking.json")))
    return out


def _iter_dicts(value: object) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        yield from (x for x in value if isinstance(x, dict))


def _tracking_paragraphs(paths: list[Path]) -> Iterator[dict[str, Any]]:
    for tp in paths:
        try:
            data = json.loads(tp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            log.warning("babeldoc tracking json unreadable: %s", tp)
            continue
        if not isinstance(data, dict):
            continue
        for section in ("page", "cross_page", "cross_column"):
            for page in _iter_dicts(data.get(section)):
                yield from _iter_dicts(page.get("paragraph"))


def assess_tracking(workdir: Path, stem: str) -> dict[str, Any]:
    """质量判定沿用逐次尝试的计数，用户提示按片段去重并比较段级最终输出。"""
    total = errors = fallbacks = 0
    affected = unchanged = 0
    samples: list[str] = []
    paths = tracking_paths(workdir, stem)
    for para in _tracking_paragraphs(paths):
        flagged = False
        for t in _iter_dicts(para.get("llm_translate_trackers")):
            total += 1
            if t.get("has_error"):
                errors += 1
                flagged = True
                msg = str(t.get("error_message") or "").strip()
                if msg and len(samples) < _MAX_ERROR_SAMPLES:
                    samples.append(msg[:200])
            if t.get("fallback_to_translate"):
                fallbacks += 1
                flagged = True
        if flagged:
            affected += 1
            if para.get("input") and para["input"] == para.get("output"):
                unchanged += 1
    return {
        "total": total,
        "errors": errors,
        "fallbacks": fallbacks,
        "affected_paragraphs": affected,
        "unchanged_affected_paragraphs": unchanged,
        "error_samples": samples,
        "tracking_found": bool(paths),
    }


def cjk_ratio(pdf_path: Path, *, max_pages: int = 8) -> float | None:
    """计算 PDF 前 ``max_pages`` 页中 CJK/(CJK+Latin) 字符占比。"""
    try:
        from pypdf import PdfReader  # noqa: PLC0415

        cjk = alpha = 0
        for page in PdfReader(str(pdf_path)).pages[:max_pages]:
            for ch in page.extract_text() or "":
                if is_cjk_cp(ord(ch)):
                    cjk += 1
                elif ch.isalpha():
                    alpha += 1
    except Exception:  # noqa: BLE001
        return None
    total = cjk + alpha
    return cjk / total if total else 0.0


class _Feed:
    """增量解析 babeldoc 标准输出/错误流中的进度、统计与报错信息。"""

    def __init__(
        self,
        *,
        on_progress: Callable[[float, str], None] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        self.on_progress = on_progress
        self.on_log = on_log
        self.stats: dict[str, Any] = {}
        self.errors: deque[str] = deque(maxlen=_MAX_ERRORS)
        self.scanned = False
        self.stage = ""
        self.progress = -1.0
        self._carry = b""
        self._tail: list[str] = []

    def feed(self, data: bytes) -> None:
        *recs, self._carry = re.split(rb"[\r\n]+", self._carry + data)
        for raw in recs:
            self._record(raw)

    def flush(self) -> None:
        if self._carry:
            self._record(self._carry)
            self._carry = b""

    @property
    def tail(self) -> str:
        return "\n".join(self._tail)

    def _record(self, raw: bytes) -> None:
        text = _ANSI_RE.sub("", raw.decode("utf-8", "replace")).strip()
        if not text:
            return
        self._tail.append(text)
        del self._tail[:-40]
        if _SCANNED_RE.search(text):
            self.scanned = True
        self._collect(text)
        if not self._progress(text) and self.on_log is not None:
            self.on_log(text)

    def _collect(self, text: str) -> None:
        m = _COMPLETED_RE.search(text)
        if m:
            self.stats["translate_total"] = int(m.group(1))
            self.stats["translate_ok"] = int(m.group(2))
            self.stats["translate_fallback"] = int(m.group(3))
            return
        for key, rx in _STAT_RES:
            m = rx.search(text)
            if m:
                v = m.group(1)
                self.stats[key] = float(v) if "." in v else int(v)
                return
        for rx in _ERROR_RES:
            m = rx.search(text)
            if m:
                msg = m.group(1).strip()
                if msg and msg not in self.errors:
                    self.errors.append(msg[:300])

    def _progress(self, text: str) -> bool:
        om = _OVERALL_RE.match(text) or _TQDM_RE.match(text)
        sm = _STAGE_ROW_RE.match(text)
        if sm is not None and om is None:
            name = sm.group(1).strip()
            if name.lower() != "translate":
                self.stage = name
        if om is not None:
            pct = float(om.group(1))
            if pct != self.progress:
                self.progress = pct
                if self.on_progress is not None:
                    self.on_progress(pct, self.stage)
        return om is not None or sm is not None


def _pump_fd(fd: int, buf: bytearray, lock: threading.Lock) -> None:
    try:
        while True:
            try:
                chunk = os.read(fd, _PUMP_CHUNK)
            except OSError:
                break
            if not chunk:
                break
            with lock:
                buf += chunk
    finally:
        os.close(fd)


def _err_tail(feed: _Feed, api_key: str) -> str:
    tail = redact(feed.tail, api_key).strip()
    if len(tail) > _ERR_TAIL_CHARS:
        tail = f"…{tail[-_ERR_TAIL_CHARS:]}"
    return re.sub(r"\s*\n\s*", " | ", tail)


def _classify_rc(
    feed: _Feed, *, api_key: str = "", rc: int | None = None
) -> tuple[str, str, bool]:
    tail = feed.tail
    msg = feed.errors[-1] if feed.errors else tail.strip().splitlines()[-1:]
    text = msg if isinstance(msg, str) else (msg[0] if msg else "")
    text = redact(text, api_key)
    if _AUTH_RE.search(tail):
        return "provider_auth", text or "LLM 凭证被拒", False
    if _RATE_RE.search(tail):
        return "provider_rate", text or "上游限流", True
    suffix = f"（rc={rc}）" if rc is not None else ""
    return "compile", f"{text or 'babeldoc 未产出译文 pdf'}{suffix}", True


def harvest_outputs(job: BabeldocJob) -> dict[str, Path]:
    """从 ``job.outdir`` 收集单语/双语 PDF、术语表 CSV 与追踪 JSON 产物。"""
    stem = job.src.stem
    pat = f"{glob.escape(stem)}*.{glob.escape(job.lang_out)}."
    pdfs = sorted(job.outdir.glob(f"{pat}*.pdf"))
    out: dict[str, Path] = {}

    def pick(kind: str) -> Path | None:
        cands = [p for p in pdfs if p.name.endswith(f".{kind}.pdf")]
        for p in cands:
            if ".no_watermark." in p.name:
                return p
        return cands[0] if cands else None

    if (m := pick("mono")) is not None:
        out["mono"] = m
    if (d := pick("dual")) is not None:
        out["dual"] = d
    csvs = sorted(job.outdir.glob(f"{pat}glossary.csv"))
    if csvs:
        out["glossary_csv"] = csvs[0]
    tracks = tracking_paths(job.workdir, stem)
    if tracks:
        out["tracking"] = tracks[0]
    return out


def _tracking_warning(track: dict[str, Any]) -> str:
    count = track.get("affected_paragraphs")
    subject = f"有 {count} 个片段" if count else "部分片段"
    reasons = []
    if track["errors"]:
        reasons.append("报错")
    if track["fallbacks"]:
        reasons.append("触发回退")
    message = f"翻译时{subject}{'或'.join(reasons)}"
    if same := track.get("unchanged_affected_paragraphs"):
        message += f"，其中 {same} 个片段的最终输出与输入相同"
    return f"{message}。请核对译文。"


def _judge_run(  # noqa: C901, PLR0911, PLR0913
    job: BabeldocJob,
    *,
    rc: int,
    timed_out: bool,
    feed: _Feed,
    outputs: dict[str, Path],
    track: dict[str, Any],
    stats: dict[str, Any],
) -> tuple[str, str | None, str, bool]:
    if timed_out:
        return "failed", "timeout", f"babeldoc 超时（{int(job.timeout)}s）", True
    if feed.scanned:
        return (
            "failed",
            "scanned_pdf",
            "扫描件/OCR PDF（BabelDOC 拒收，走 OCR 兜底通路）",
            False,
        )
    if rc != 0:
        code, msg, retryable = _classify_rc(feed, api_key=job.api_key, rc=rc)
        return "failed", code, msg, retryable
    if not outputs.get("mono") and not outputs.get("dual"):
        detail = f"rc={rc}"
        if excerpt := _err_tail(feed, job.api_key):
            detail = f"{detail}，stderr 尾: {excerpt}"
        return "failed", "compile", f"babeldoc 未产出译文 pdf（{detail}）", True
    total, errors, fallbacks = (
        track["total"],
        track["errors"],
        track["fallbacks"],
    )
    if total and errors >= total * 0.5:
        err = (
            track["error_samples"][0]
            if track["error_samples"]
            else f"共 {total} 次翻译尝试，其中 {errors} 次报错"
        )
        return "failed", "babeldoc_translate", err, True
    if errors or fallbacks:
        return "degraded", None, _tracking_warning(track), True
    if (
        feed.stats.get("total_tokens") == 0
        and feed.stats.get("cache_hit_prompt_tokens", 0) == 0
        and total == 0
    ):
        msg = "babeldoc 未发起任何翻译调用"
        if excerpt := _err_tail(feed, job.api_key):
            msg = f"{msg}（stderr 尾: {excerpt}）"
        return "failed", "zero_tokens", msg, True
    if job.lang_out.startswith("zh") and (mono := outputs.get("mono")) is not None:
        ratio = cjk_ratio(mono)
        if ratio is not None and ratio < _CJK_MIN_RATIO:
            stats["cjk_ratio"] = round(ratio, 4)
            return (
                "degraded",
                None,
                f"产物 CJK 占比 {ratio:.2f} 过低（疑似整文未译）",
                True,
            )
    return "ok", None, "", True


def _child_env() -> dict[str, str]:
    env = filtered_env(_ENV_PASS_EXACT, _ENV_PASS_PREFIX)
    env.setdefault("OMP_NUM_THREADS", "4")
    env.setdefault("TERM", "xterm")
    env["PYTHONUNBUFFERED"] = "1"
    return env


async def _spawn(argv: list[str]) -> tuple[asyncio.subprocess.Process, int]:
    env = _child_env()
    read_fd: int | None = None
    write_fd: int | None = None
    if pty is not None:
        try:
            read_fd, write_fd = pty.openpty()
            import fcntl  # noqa: PLC0415
            import struct  # noqa: PLC0415
            import termios  # noqa: PLC0415

            fcntl.ioctl(
                write_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 120, 0, 0)
            )
        except OSError:
            for fd in (read_fd, write_fd):
                if fd is not None:
                    with contextlib.suppress(OSError):
                        os.close(fd)
            read_fd = write_fd = None
    if read_fd is None or write_fd is None:
        read_fd, write_fd = os.pipe()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=write_fd,
            stderr=write_fd,
            env=env,
            start_new_session=True,
        )
    except Exception:
        os.close(read_fd)
        raise
    finally:
        os.close(write_fd)
    return proc, read_fd


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    if sys.platform != "win32":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        else:
            return
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()


async def run_babeldoc(
    job: BabeldocJob,
    *,
    binary: str,
    on_progress: Callable[[float, str], None] | None = None,
    on_log: Callable[[str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> BabeldocRun:
    """启动 BabelDOC 子进程，流式上报进度与日志，收集产物并裁决结果。"""
    job.outdir.mkdir(parents=True, exist_ok=True)
    job.workdir.mkdir(parents=True, exist_ok=True)
    write_config(job)
    argv = build_argv(job, binary)

    feed = _Feed(on_progress=on_progress, on_log=on_log)
    t0 = time.monotonic()
    proc, feed_fd = await _spawn(argv)
    buf = bytearray()
    lock = threading.Lock()
    pump = asyncio.create_task(asyncio.to_thread(_pump_fd, feed_fd, buf, lock))

    timed_out = False
    deadline = t0 + job.timeout

    def drain() -> None:
        with lock:
            chunk = bytes(buf)
            buf.clear()
        if chunk:
            feed.feed(chunk)

    try:
        while proc.returncode is None:
            await asyncio.sleep(_POLL_S)
            drain()
            if should_cancel is not None and should_cancel():
                _kill_tree(proc)
                await proc.wait()
                raise asyncio.CancelledError
            if time.monotonic() > deadline:
                timed_out = True
                _kill_tree(proc)
                await proc.wait()
                break
    finally:
        if proc.returncode is None:
            _kill_tree(proc)
            await proc.wait()
        try:
            await asyncio.wait_for(asyncio.shield(pump), timeout=5.0)
        except (TimeoutError, asyncio.CancelledError):
            pump.cancel()
        drain()
        feed.flush()

    seconds = time.monotonic() - t0
    outputs = harvest_outputs(job)
    track = assess_tracking(job.workdir, job.src.stem)
    stats: dict[str, Any] = {
        **feed.stats,
        "seconds": round(seconds, 1),
        "paragraphs": track["total"],
        "error_paragraphs": track["errors"],
        "fallback_paragraphs": track["fallbacks"],
        "tracking_found": track["tracking_found"],
    }

    status, error_code, error, retryable = _judge_run(
        job,
        rc=proc.returncode if proc.returncode is not None else -1,
        timed_out=timed_out,
        feed=feed,
        outputs=outputs,
        track=track,
        stats=stats,
    )

    return BabeldocRun(
        rc=proc.returncode if proc.returncode is not None else -1,
        seconds=seconds,
        status=status,
        error_code=error_code,
        error=error,
        retryable=retryable,
        outputs=outputs,
        stats=stats,
        stderr_tail=redact(feed.tail, job.api_key)[-2048:],
    )


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "BabeldocJob",
    "BabeldocRun",
    "assess_tracking",
    "build_argv",
    "cjk_ratio",
    "default_timeout",
    "harvest_outputs",
    "lang_out_for",
    "run_babeldoc",
    "tracking_paths",
    "write_config",
    "write_glossary_csv",
]
