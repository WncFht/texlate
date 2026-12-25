"""texlate 命令行入口（静态导出，无 PEP 562 门面）。"""

from __future__ import annotations

from importlib.util import find_spec

from texlate import __version__  # noqa: F401
from texlate.arxiv.acquire import acquire_source
from texlate.arxiv.cache import SourceCache
from texlate.arxiv.fetch import (
    AcquireResult,
    AcquireStatus,
    Fetcher,
    normalize_arxiv_id,
)
from texlate.cli._common import (
    _CLI_FILE,  # noqa: F401
    _CLI_PATH,  # noqa: F401
    _CTRL_CHARS_RE,  # noqa: F401
    _DEFAULT_CACHE,  # noqa: F401
    _CliPath,  # noqa: F401
    _is_dir,  # noqa: F401
    _is_file,  # noqa: F401
    _main,  # noqa: F401
    app,
)

# 静态导入命令叶以注册全部 Typer 子命令（在公共缝名就位后再导入叶模块，避免环引）。
from texlate.cli.channels import (
    channels_app,
    channels_list,
    channels_route,
    channels_test,
)
from texlate.cli.doctor import (  # noqa: F401
    _DOC_GATEWAY_TIMEOUT_S,
    _DOC_PROBE_TIMEOUT_S,
    _Check,
    _doc_babeldoc,
    _doc_channels,
    _doc_cjk_fonts,
    _doc_data_dir,
    _doc_engines,
    _doc_fc_list_zh,
    _doc_gateway,
    _doc_kpsewhich,
    _doc_pdftotext,
    _doc_python,
    _doc_run,
    _doc_tool_version,
    doctor,
)
from texlate.cli.export import (  # noqa: F401
    _export_translator,
    export,
)
from texlate.cli.fetch import _acquire, _echo_acquire, fetch  # noqa: F401
from texlate.cli.parse import parse
from texlate.cli.run import (  # noqa: F401
    _populate_work_dir,
    _resolve_source,
    run,
)
from texlate.cli.service import (  # noqa: F401
    _probe_service,
    _ServiceStatus,
    service_app,
    service_restart,
    service_start,
    service_status,
    service_stop,
)
from texlate.cli.share import (  # noqa: F401
    _share_data_root,
    _share_db,
    _share_fields,
    _share_final_move,
    _share_glossary_hash,
    _share_out_is_file,
    _share_row,
    _share_task_dir,
    _share_verify_pipeline,
    _share_warn_no_pdf,
    share_app,
    share_pack,
    share_unpack,
)
from texlate.cli.thin import (  # noqa: F401
    _THIN_POLL_S,
    _THIN_TERMINAL,
    _thin_download,
    _thin_fetch_one,
    _thin_run,
    _thin_submit,
    _thin_wait,
)
from texlate.cli.tools import tools_app, tools_install_hjfy
from texlate.cli.version import version
from texlate.cli.web import _connect_url, _service_lock, web  # noqa: F401
from texlate.compile import toolchain
from texlate.core.config import env_flag, env_raw, env_str
from texlate.core.fs import data_root
from texlate.core.sandbox import find_tool
from texlate.latex.api import parse_file
from texlate.pipeline.share import (
    KEY_PART_FIELDS,
    ShareError,
    glossary_content_hash,
    pack_share,
    unpack_share,
)
from texlate.pipeline.tex import run_tex_pipeline_sync as mock_pipeline_run

__all__ = [
    "KEY_PART_FIELDS",
    "AcquireResult",
    "AcquireStatus",
    "Fetcher",
    "ShareError",
    "SourceCache",
    "acquire_source",
    "app",
    "channels_app",
    "channels_list",
    "channels_route",
    "channels_test",
    "data_root",
    "doctor",
    "env_flag",
    "env_raw",
    "env_str",
    "export",
    "fetch",
    "find_spec",
    "find_tool",
    "glossary_content_hash",
    "mock_pipeline_run",
    "normalize_arxiv_id",
    "pack_share",
    "parse",
    "parse_file",
    "run",
    "service_app",
    "service_restart",
    "service_start",
    "service_status",
    "service_stop",
    "share_app",
    "share_pack",
    "share_unpack",
    "toolchain",
    "tools_app",
    "tools_install_hjfy",
    "unpack_share",
    "version",
    "web",
]
