"""store 包共享底料：DDL/状态机枚举/错误码/id 工具。

叶模块（``_tasks``/``_chunks``/``_files``/``_cache``/``_events``/``_usage``）
与 ``__init__`` 门面都从这里取常量——单源防漂移；本文件不依赖任何叶。
"""

from __future__ import annotations

import contextlib
import json
import secrets
import stat as stat_mod
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Final

from texlate.server.schemas.common import (
    ACTIVE_STATUSES as _ACTIVE_STATUSES,
)
from texlate.server.schemas.common import (
    ERROR_CODES as _ERROR_CODES,
)
from texlate.server.schemas.common import (
    RETRYABLE_STATUSES as _RETRYABLE_STATUSES,
)
from texlate.server.schemas.common import (  # noqa: F401 -- re-exported by server.store
    SNAPSHOT_OPTS_DROP as _SNAPSHOT_OPTS_DROP,
)
from texlate.server.schemas.common import (  # noqa: F401 -- re-exported by server.store
    STAGES,
)
from texlate.server.schemas.common import (
    TERMINAL_STATUSES as _TERMINAL_STATUSES,
)

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterable, Mapping, Sized
    from contextlib import AbstractContextManager
    from pathlib import Path

    from texlate.server.store import Store


def _sql_str_list(items: Iterable[str]) -> str:
    """渲染 SQL 字符串字面量列表（``'a','b'``）——仅染内部枚举常量，外部输入禁入。"""
    return ",".join(f"'{s}'" for s in items)


#: cache_key 占用态有序元组 = ``ACTIVE_STATUSES ∪ {"interrupted"}``。
#: 与 DDL ``uq_tasks_cachekey_active`` 谓词同源同序渲染，确保 SQLite 认部分索引蕴涵。
_CACHE_KEY_HELD_STATUSES: Final[tuple[str, ...]] = (*_ACTIVE_STATUSES, "interrupted")

#: 可阅读判定 SQL 片段（表别名约定为 ``t``），供 ``_tasks.py`` 与 ``_usage.py`` 共用。
_READABLE_SQL: Final = (
    "(EXISTS(SELECT 1 FROM files f WHERE f.task_id=t.id AND f.kind='dual_json')"
    " AND EXISTS(SELECT 1 FROM files f WHERE f.task_id=t.id"
    " AND f.kind IN ('zh_pdf','zh_html'))) AS readable"
)

#: 数据库分块状态与 XlatPipeline 状态的双向映射。
DB_TO_PIPE: Final[dict[str, str]] = {
    "ok": "ok",
    "fallback_orig": "skipped",
    "failed": "fault",
}
PIPE_TO_DB: Final[dict[str, str]] = {
    "ok": "ok",
    "partial": "ok",
    "skipped": "fallback_orig",
    "fault": "failed",
}
FAILED_DB: Final[frozenset[str]] = frozenset({"fallback_orig", "failed"})


def row_json(row: Mapping[str, Any], key: str) -> dict[str, Any]:
    """容错解析任务表 ``*_json`` 字段为字典（损坏或非对象返回 ``{}``）。"""
    try:
        data = json.loads(str(row.get(key) or "{}"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def usage_cache_hit_rate(prompt_tokens: int, cached_tokens: int) -> float:
    """计算输入缓存命中率（范围 ``0.0..1.0``，保留 4 位小数）。"""
    if prompt_tokens <= 0 or cached_tokens <= 0:
        return 0.0
    return round(min(1.0, max(0.0, cached_tokens / prompt_tokens)), 4)


#: SQLite schema 版本号（单源，与 ``DDL`` 末尾 ``PRAGMA user_version`` 同值）。
_SCHEMA_VERSION: Final = 6

#: DDL（可直接执行；外键 + 部分唯一索引压实 reuse 语义）
DDL = f"""
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS tasks (
  id            TEXT PRIMARY KEY,
  kind          TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'queued',
  stage         TEXT,
  progress      INTEGER NOT NULL DEFAULT 0,
  message       TEXT NOT NULL DEFAULT '',
  title         TEXT NOT NULL DEFAULT '',
  arxiv_id      TEXT,
  source_name   TEXT NOT NULL DEFAULT '',
  main_tex      TEXT NOT NULL DEFAULT '',
  target_lang   TEXT NOT NULL,
  model         TEXT NOT NULL,
  config_json   TEXT NOT NULL DEFAULT '{{}}',
  options_json  TEXT NOT NULL DEFAULT '{{}}',
  auth_source   TEXT NOT NULL DEFAULT 'none',
  tenant        TEXT NOT NULL DEFAULT 'local',
  cache_key     TEXT,
  idempotency_key TEXT,
  is_mock       INTEGER NOT NULL DEFAULT 0,
  total_chunks  INTEGER NOT NULL DEFAULT 0,
  done_chunks   INTEGER NOT NULL DEFAULT 0,
  cached_chunks INTEGER NOT NULL DEFAULT 0,
  failed_chunks INTEGER NOT NULL DEFAULT 0,
  tokens        INTEGER NOT NULL DEFAULT 0,
  error_json    TEXT,
  worker_id     TEXT,
  execution_no INTEGER NOT NULL DEFAULT 1,
  published_rev INTEGER NOT NULL DEFAULT 0,
  published_engine TEXT,
  published_input TEXT,
  published_options_json TEXT,
  created_at    REAL NOT NULL, updated_at REAL NOT NULL,
  started_at REAL, finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status  ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_tenant  ON tasks(tenant, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_tasks_cachekey_active
  ON tasks(cache_key) WHERE status IN
  ({_sql_str_list(_CACHE_KEY_HELD_STATUSES)});
-- 终态臂 find_reusable 查不了上面的 ACTIVE 部分唯一索引——无此索引则
-- cache_key 等值查是全表扫（建行热路径，每次 create 都来）
CREATE INDEX IF NOT EXISTS idx_tasks_cachekey
  ON tasks(cache_key) WHERE cache_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_tasks_idem
  ON tasks(tenant, idempotency_key, created_at DESC)
  WHERE idempotency_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS chunks (
  task_id    TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  seq        INTEGER NOT NULL,
  chunk_id   TEXT NOT NULL,
  src_file   TEXT NOT NULL,
  byte_start INTEGER NOT NULL, byte_end INTEGER NOT NULL,
  kind       TEXT NOT NULL DEFAULT 'text',
  src_text   TEXT NOT NULL,
  status     TEXT NOT NULL DEFAULT 'pending',
  translation TEXT,
  error_code TEXT,
  attempts   INTEGER NOT NULL DEFAULT 0,
  warnings   TEXT,
  sent_groups TEXT,
  PRIMARY KEY (task_id, chunk_id),
  UNIQUE (task_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_chunks_pending
  ON chunks(task_id, status) WHERE status='pending';

CREATE TABLE IF NOT EXISTS files (
  task_id  TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  kind     TEXT NOT NULL,
  path     TEXT NOT NULL,
  bytes    INTEGER, sha256 TEXT,
  rev      INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  PRIMARY KEY (task_id, kind)
);

CREATE TABLE IF NOT EXISTS translation_cache (
  key        TEXT PRIMARY KEY,
  translation TEXT NOT NULL,
  model TEXT NOT NULL, target_lang TEXT NOT NULL,
  hit_count INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, last_hit_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cache_last_hit
  ON translation_cache(last_hit_at);

CREATE TABLE IF NOT EXISTS task_events (
  task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  seq     INTEGER NOT NULL,
  type    TEXT NOT NULL,
  data    TEXT NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (task_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_events_task_type_seq
  ON task_events (task_id, type, seq);

-- T4：全阶段真实 usage/latency 聚合（ChatClient.usage_sink → worker 单源记账）
CREATE TABLE IF NOT EXISTS task_usage (
  task_id            TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  model              TEXT NOT NULL DEFAULT '',
  calls              INTEGER NOT NULL DEFAULT 0,
  prompt_tokens      INTEGER NOT NULL DEFAULT 0,
  completion_tokens  INTEGER NOT NULL DEFAULT 0,
  cached_tokens      INTEGER NOT NULL DEFAULT 0,
  cache_write_tokens INTEGER NOT NULL DEFAULT 0,
  reasoning_tokens   INTEGER NOT NULL DEFAULT 0,
  truncated_calls    INTEGER NOT NULL DEFAULT 0,
  by_stage_json      TEXT NOT NULL DEFAULT '{{}}',
  latency_s          REAL NOT NULL DEFAULT 0,
  updated_at         REAL NOT NULL
);

-- M4 Phase B：kept refs 收藏（misc-pack 实现文档 §M4）。payload 是自含
-- RefMeta 快照 JSON 文本（`label/text/arxivId/doi/meta`——dom 路 key 漂移
-- 时导出不受影响）；无 tenant 列——task_id 经 get_task 租户闸即隔离；
-- 任务删行 ON DELETE CASCADE 殉葬。64KB 上限 CHECK 兜底（API 层先闸）。
CREATE TABLE IF NOT EXISTS kept_refs (
  task_id    TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  ref_key    TEXT NOT NULL,
  payload    TEXT NOT NULL CHECK (length(payload) <= 65536),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (task_id, ref_key)
);

PRAGMA user_version = {_SCHEMA_VERSION};
"""

#: 11 态机（单源在 ``server.schemas.common``）
ACTIVE_STATUSES: Final[frozenset[str]] = frozenset(_ACTIVE_STATUSES)
TERMINAL_STATUSES: Final[frozenset[str]] = frozenset(_TERMINAL_STATUSES)

#: retry 允许的源态（单源在 ``server.schemas.common``）
RETRYABLE_FROM: Final[frozenset[str]] = frozenset(_RETRYABLE_STATUSES)

#: task_events 每任务滚动上限
EVENT_CAP = 2000

#: ``chunks_page`` 单页上限——``src_text``/``translation`` 全文列，页大即 MB 级
#: 载荷。``/api/task/{id}/chunks`` 的 ``limit`` Query 上限须与此同值（单源），
#: 声明界高于钳位即静默丢尾页
CHUNKS_PAGE_MAX = 500

#: ``snapshot.warnings`` 回放上限——只留最近 N 条 warning 事件
_WARNINGS_CAP = 200

#: 错误码枚举（单源在 ``server.schemas.common``）
ERROR_CODES: Final[frozenset[str]] = frozenset(_ERROR_CODES)

_TASK_ID_PREFIX = "t_"
_TASK_ID_LEN = len(_TASK_ID_PREFIX) + 16  # t_ + 16 hex

#: transition 参数的"未传"哨兵（None 是合法值——清 error/stage 要用）
_UNSET: Any = object()


# ------------------------------------------------------------ SQL 拼块件
# 包内占位符/SET 子句/枚举字面量渲染单源——叶 repo 一律从这里取，
# 防各聚合手滚漂移。


def _qmarks(items: Sized) -> str:
    """IN 占位符串（``?,?,…``）——只产占位符，值全走绑定参数。"""
    return ",".join("?" * len(items))


def _set_clause(fields: dict[str, Any]) -> str:
    """UPDATE SET 子句（``k = ?`` 逗号串）——键名全为调用方内部白名单。"""
    return ", ".join(f"{k} = ?" for k in fields)


def slim_task_dir(
    task_root: Path,
    keep: set[str],
    keep_dirs: tuple[str, ...] = (),
    *,
    dry: bool = False,
) -> int:
    """删 ``task_root`` 内未登记路径 + 摘空目录 → 释放字节数（幂等、纯 FS）。

    ``dry=True`` 只走同一口径核算将释放的字节——不 unlink 不 rmdir，
    供 API 端给 UI 出「约可释放 X」预估。

    ``keep`` = files 表登记的相对路径集（posix 分隔）——``file_get`` 的
    可服务面即白名单：产物字节一个不动，管线脚手架（build 目录/展开
    源码/tar 包外的中间件）全删。``keep_dirs`` = 整棵保留的子树
    （如 done/partial 的 ``zh``/``base``——单块重译与 share 打包的
    glossary 指纹都读活树），其内文件不走白名单逐件判。

    lexically 非法的 keep 项（绝对路径或含 ``..``）不生效，与 ``file_get`` 的路径限制一致。
    符号链接一律删除（不跟随目标、不计字节）；空目录自底向上清理，根目录保留。
    并发删除或缺失按 OSError 忽略；活跃任务的排除由调用方（``runner.inflight_task_ids``）负责。
    """
    if task_root.is_symlink() or not task_root.is_dir():
        return 0

    def _norm(rels: Iterable[str]) -> set[str]:
        return {
            pp.as_posix()
            for rel in rels
            if not (pp := PurePosixPath(rel)).is_absolute() and ".." not in pp.parts
        }

    keep_norm = _norm(keep)
    prefixes = tuple(d + "/" for d in _norm(keep_dirs))
    freed = 0
    dirs: list[Path] = []
    with contextlib.suppress(OSError):
        for p in task_root.rglob("*"):
            # symlink 先于 is_dir 判定——dir 型 symlink 不递归不登记，直接摘链
            if not p.is_symlink() and p.is_dir():
                dirs.append(p)
                continue
            rel = p.relative_to(task_root).as_posix()
            if rel in keep_norm or rel.startswith(prefixes):
                continue
            with contextlib.suppress(OSError):
                st = p.lstat()
                if stat_mod.S_ISREG(st.st_mode):
                    freed += st.st_size
                if not dry:
                    p.unlink()
    if not dry:
        for d in sorted(dirs, key=lambda x: len(x.parts), reverse=True):
            with contextlib.suppress(OSError):
                d.rmdir()
    return freed


def new_task_id() -> str:
    """``t_`` + 16hex（URL 安全）。"""
    return _TASK_ID_PREFIX + secrets.token_hex(8)


def valid_task_id(task_id: str) -> bool:
    """校验服务端任务 ID 格式（``t_`` + 16 位十六进制，仅匹配 ``new_task_id`` 产出）。"""
    if len(task_id) != _TASK_ID_LEN or not task_id.startswith(_TASK_ID_PREFIX):
        return False
    try:
        int(task_id.removeprefix(_TASK_ID_PREFIX), 16)
    except ValueError:
        return False
    return True


class StoreError(Exception):
    """store 层异常基类。"""


class TransitionError(StoreError):
    """非法状态迁移——API 层映射 409。"""

    def __init__(self, task_id: str, current: str, target: str) -> None:
        """记录 当前→目标 迁移对。"""
        self.task_id = task_id
        self.current = current
        self.target = target
        super().__init__(f"{task_id}: {current} -> {target} rejected")


class _Repo:
    """存储子仓储基类：持有对 ``Store`` 的引用并复用其共享 SQLite 连接。"""

    def __init__(self, store: Store) -> None:
        """保存所属 ``Store`` 引用（连接在 ``open()`` 后通过 ``store.conn`` 访问）。"""
        self._s = store

    @property
    def conn(self) -> sqlite3.Connection:
        """返回 ``Store`` 管理的共享连接（单写者约束由 ``Store`` 统一维护）。"""
        return self._s.conn

    def _tx(self) -> AbstractContextManager[sqlite3.Connection]:
        """委托进入 ``Store`` 的可重入 ``BEGIN IMMEDIATE`` 事务上下文。"""
        return self._s._tx()  # noqa: SLF001 -- 包内子仓储共用事务原语
