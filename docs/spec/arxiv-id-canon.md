# arXiv ID 规范化契约

## 单一事实源（Python L0）

`src/texlate/core/ids.py` 是全仓库唯一的 Python arXiv ID 与 DOI 规范化源，零网络、零上层依赖，同时提供 `norm_doi`。

| 符号                                 | 契约                                                                                                                                                          |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `CanonId(base, version, scheme)`     | 规范化结果；`.safe()` 将旧式 `/` 转为 `--` 供文件系统路径使用                                                                                                 |
| `CanonError.reason`                  | 枚举取值：`bad_shape`、`bad_month`、`bad_era`、`bad_version`、`unsafe`                                                                                        |
| `canon(raw, *, strict_era=True)`     | 剥离协议/前缀并校验形状、月份、时代与版本号；旧式要求 `yymm >= "9107"` 或 `yymm <= "0703"`，新式在 `strict_era=True` 时拒绝该旧时代窗（仅接收 `0704`–`9106`） |
| `try_canon(raw, *, strict_era=True)` | 失败返回 `None` 的非抛错包装                                                                                                                                  |
| `normalize_arxiv_id(raw)`            | 成功返回 `(base, version)`，失败返回 `(stripped, None)`                                                                                                       |
| `valid_id(raw)`                      | 仅当输入本身已规范化且无 `vN` 后缀时为真                                                                                                                      |
| `req_base_ver(raw, version=...)`     | 显式 `version` 参数优先于字符串内嵌 `vN`                                                                                                                      |
| `ARXIV_ID_FIND_RX`                   | 文本中扫描候选 arXiv ID 的共享正则                                                                                                                            |
| `norm_doi(raw)`                      | DOI 规范化（支持可选协议头与 `dx.`/`www.` `doi.org`）                                                                                                         |

规范化不变量：剥离前先将安全存储形 `--` 展开为 `/`；任何含 `..` 的结果直接以 `unsafe` 拒收；旧式 ID（`(?:\.[A-Za-z][A-Za-z-]*)?`）剥离学科子类后缀并将 archive 段转小写；版本尾 `V` 归一为 `v` 且前导零折叠（`v03` → `v3`），`v0`/`v00` 以 `bad_version` 拒收而绝不静默去钉。前缀规则中，`_PREFIX_RES` 要求 `(dx.)?doi.org/` 带 `https?://`（不识别 `www.doi.org`），`_MIRROR_PREFIX_RE` 要求 `ar5iv`/`alphaxiv.org/(abs|pdf|html)/` 带 `https?://`；Python 端不包含 `hjfy.top` 前缀、不包含旧式学科白名单，也不做动态 UTC 次月未来上界校验（仅受 `strict_era` 静态窗口 `0704`–`9106` 约束）。

## Python 消费者

| 位置                                                             | 使用方式                                                                 |
| ---------------------------------------------------------------- | ------------------------------------------------------------------------ |
| `src/texlate/arxiv/id.py`、`arxiv/fetch.py`、`arxiv/__init__.py` | 重导出 `core.ids` 符号                                                   |
| `src/texlate/compile/bib/extract.py`                             | 调用 `norm_doi`、`normalize_arxiv_id`、`valid_id` 抽取参考文献标识       |
| `src/texlate/server/routers/refs.py`                             | 调用 `norm_doi`、`normalize_arxiv_id`、`valid_id` 规范化引用与元数据请求 |
| `src/texlate/server/reader/bibexport.py`                         | 调用 `norm_doi`、`normalize_arxiv_id` 生成远端 `.bib` 查询键             |
| `bench/runner.py`、`bench/arms/arm_usage.py`                     | 经 `texlate.core.ids.try_canon` 或 `normalize_arxiv_id` 生成稳定论文键   |

## 前端镜像（`web/src/arxivId.ts`）

前端镜像提供 `canonStrip(raw, strict=false)`、`canonArxivKey`（宽松剥离并转小写）、`arxivBaseId`、`arxivVersionTag`、`parseArxivId`、`isSameArxiv`、`isArxivHref`、`findArxivMatches` 与 `extractArxivId`。与 Python `core/ids.py` 的刻意差异如下：

| 维度                    | `src/texlate/core/ids.py`               | `web/src/arxivId.ts`                                                |
| ----------------------- | --------------------------------------- | ------------------------------------------------------------------- |
| `hjfy.top/arxiv/` 前缀  | 不识别                                  | 宽松模式可省略协议头；严格模式强制 `https?://`                      |
| `ar5iv`/`alphaxiv` 前缀 | 强制 `https?://`                        | `PREFIX_RXS_LOOSE` 不识别；`PREFIX_RXS_STRICT` 识别且允许省略协议头 |
| `www.doi.org` 前缀      | `_PREFIX_RES` 不识别（`norm_doi` 识别） | 宽松与严格模式均识别（需 `https?://`）                              |
| 旧式学科白名单          | 无                                      | `parseArxivId` 校验 `OLD_ARXIV_ARCHIVES`                            |
| 新式月份上界            | 静态上界 `9106`（无动态次月上界）       | `parseArxivId` 动态限制 `yymm` ∈ `[0704, UTC 次月]`                 |
| 正文裸新式 ID 扫描      | 按 `ARXIV_ID_FIND_RX`                   | `findArxivMatches` 刻意忽略裸 `YYMM.NNNNN`，避免误判小数/日期       |

## Zotero 插件（`zotero/src/modules/arxivId.ts`）

插件端主导出 `extractArxivId(item)`（及仅用于控制菜单项显隐的 `hasArxivId(item)`），执行 4 级原始候选提取（`DOI` → `url` → `archiveID` → `extra`），原样保留 `vN` 后缀与旧式分类前缀，将最终规范化交由服务端 `normalize_arxiv_id` 完成。注意插件端 `ARXIV_ID_RE` 仅接受两位字母的旧式子类（`(?:\.[A-Z]{2})?`），会拒绝如 `cond-mat.mes-hall/9701001` 等长子类旧式 ID（不同于 Python/Web 的 `(?:\.[A-Za-z][A-Za-z-]*)?`）。
