# TeXlate 插件字符串（zh-CN）。
# 键名约定见 en-US/addon.ftl 头部注释：构建时 scaffold 为每个消息 id
# 加 `texlate-` 前缀。本文件是 t() 唯一解析来源（initLocale 只加载
# `texlate-addon.ftl`），故所有编程式字符串集中在此；窗口声明式 l10n
# 在 mainWindow.ftl，设置面板在 preferences.ftl。

# 设置面板名（Zotero 设置侧栏）。字段与按钮标签走 preferences.ftl 的
# DOM l10n；此处仅留 t() 运行时字符串。
prefs-title = TeXlate
prefs-checking = 正在检查…
prefs-health-ok = 已连接——服务器版本 { $version }
prefs-health-ok-remote = 已连接——远程服务器（排队：{ $queue }）
prefs-health-bad = 响应异常——该地址是 TeXlate 服务器吗？
prefs-health-down = 无法连接服务器——`uvx texlate web` 是否在运行？
prefs-start-remote-disabled = 仅本地回环地址（localhost / 127.0.0.1 / ::1）支持启动本地服务。
prefs-probing = 正在探测翻译渠道…
prefs-probe-ok = 翻译渠道可用：{ $detail }
prefs-probe-bad = 翻译渠道异常：{ $detail }
prefs-probe-none = 服务器上没有可探测的渠道。
prefs-probe-forbidden = 服务器以部署形态运行——渠道由部署方管理，探测不可用。

# 附件类型标签（modules/attach.ts）。
attach-kind-zh-pdf = 中文
attach-kind-en-pdf = 英文原文

# 进度阶段——modules/poller.ts 的 phaseKey() 按任务阶段（fetching…compiling）
# 或状态（queued 及各终态）取后缀；modules/flow.ts 渲染为「{阶段} {进度}%」。
phase-queued = 排队中
phase-fetching = 获取源码中
phase-parsing = 解析 LaTeX 中
phase-translating = 翻译中
phase-compiling = 编译 PDF 中
phase-done = 已完成
phase-partial = 部分完成
phase-fault = 失败
phase-cancelled = 已取消
phase-interrupted = 已中断
phase-needs_auth = 需要授权

# 条目面板任务区（modules/taskpane.ts）——空态文案与头部进行中计数。
taskpane-empty = 暂无翻译任务。
taskpane-running-count = { $count } 进行中

# 翻译流程（modules/flow.ts）——任务面板行文本与完成 toast 行。
flow-done = 翻译完成——PDF 已附加到条目。
flow-done-missing = 翻译完成——PDF 已附加；未产出：{ $kinds }
flow-partial-warn = 任务部分完成——个别段落可能未翻译。
flow-already-translated = 该条目已翻译——请使用「在阅读器打开」查看。
flow-needs-auth = 服务器需要登录——正在打开 { $serverUrl } 进行授权。
flow-attach-failed = 无法附加译文 PDF：{ $detail }
flow-batch-summary = { $failed ->
    [0] 批量翻译完成：{ $total } 个条目全部成功。
   *[other] 批量翻译完成：{ $total } 个中成功 { $ok } 个、失败 { $failed } 个。
}

# 流程错误（任务面板/toast 失败行）。
flow-error-not-regular = 仅支持翻译常规文献条目。
flow-error-no-arxiv-id = 未在该条目上找到 arXiv ID。
flow-error-inflight = 该条目已有翻译任务进行中。
flow-error-server-down = 无法连接 { $serverUrl } 的 TeXlate 服务器——请运行 `uvx texlate web`，或在设置中检查服务器地址。
flow-error-server-unhealthy = TeXlate 服务器已响应，但报告状态异常。
flow-boot-prepare = 正在准备本地服务——首次运行需下载工具，可能需要几分钟。
flow-boot-wait = 正在启动本地服务… { $s } 秒
flow-error-bootstrap = 无法启动本地 TeXlate 服务：{ $detail }
flow-error-invalid-arxiv-id = 服务器拒绝了该 arXiv ID：{ $detail }
flow-error-api = 服务器错误 { $status }：{ $detail }
flow-error-poll-timeout = 等待翻译完成超时。
flow-error-task-fault = 翻译失败：{ $detail }
flow-error-task-cancelled = 翻译任务已取消。
flow-error-task-interrupted = 翻译任务被中断。
flow-error-unexpected = 意外错误：{ $message }
