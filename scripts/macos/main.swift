import AppKit
import WebKit

let home = URL(string: "http://127.0.0.1:8765/")!
final class ReaderApp: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate,
  WKDownloadDelegate
{
  let page = WKWebView()
  let window = NSWindow(
    contentRect: NSRect(x: 0, y: 0, width: 1400, height: 900),
    styleMask: [.titled, .closable, .miniaturizable, .resizable],
    backing: .buffered, defer: false)
  func applicationDidFinishLaunching(_ notification: Notification) {
    let menu = NSMenu()
    func group(_ name: String) -> NSMenu {
      let child = NSMenu(title: name)
      menu.addItem(withTitle: name, action: nil, keyEquivalent: "").submenu = child
      return child
    }
    let app = group("TeXlate")
    app.addItem(withTitle: "设置…", action: #selector(route(_:)), keyEquivalent: ",")
      .representedObject = "#/settings"
    app.addItem(.separator())
    app.addItem(
      withTitle: "隐藏 TeXlate", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
    app.addItem(
      withTitle: "退出 TeXlate", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
    let file = group("文件")
    file.addItem(withTitle: "在浏览器中打开", action: #selector(browser), keyEquivalent: "o")
    file.addItem(
      withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
    let edit = group("编辑")
    for (name, cmd, key) in [
      ("撤销", "undo:", "z"), ("重做", "redo:", "Z"), ("剪切", "cut:", "x"), ("复制", "copy:", "c"),
      ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a"),
    ] {
      edit.addItem(withTitle: name, action: NSSelectorFromString(cmd), keyEquivalent: key)
    }
    let go = group("前往")
    for (name, link, key) in [
      ("翻译", "#/", "1"), ("论文库", "#/tasks", "2"), ("发现", "#/discover", "3"),
    ] {
      go.addItem(withTitle: name, action: #selector(route(_:)), keyEquivalent: key)
        .representedObject = link
    }
    go.addItem(.separator())
    go.addItem(withTitle: "后退", action: #selector(back), keyEquivalent: "[")
    go.addItem(withTitle: "前进", action: #selector(forward), keyEquivalent: "]")
    go.addItem(withTitle: "刷新", action: #selector(reload), keyEquivalent: "r")
    let windows = group("窗口")
    windows.addItem(
      withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
    windows.addItem(withTitle: "缩放", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
    NSApp.windowsMenu = windows
    NSApp.mainMenu = menu
    window.title = "TeXlate"
    window.minSize = NSSize(width: 480, height: 460)
    if let screen = NSScreen.main {
      let bounds = screen.visibleFrame.insetBy(dx: 20, dy: 20)
      window.setContentSize(
        NSSize(width: min(bounds.width, 1560), height: min(bounds.height, 1000)))
    }
    window.center()
    window.setFrameAutosaveName("TeXlate Reader")
    window.isReleasedWhenClosed = false
    window.contentView = page
    page.navigationDelegate = self
    page.uiDelegate = self
    page.allowsBackForwardNavigationGestures = true
    page.allowsMagnification = true
    window.makeKeyAndOrderFront(nil)
    window.makeFirstResponder(page)
    page.load(URLRequest(url: home))
  }
  func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
  @objc func route(_ sender: NSMenuItem) {
    if let path = sender.representedObject as? String, let url = URL(string: path, relativeTo: home)
    {
      page.load(URLRequest(url: url))
    }
  }
  @objc func back() { page.goBack() }
  @objc func forward() { page.goForward() }
  @objc func reload() {
    if page.url == nil { page.load(URLRequest(url: home)) } else { page.reload() }
  }
  @objc func browser() { NSWorkspace.shared.open(page.url ?? home) }
  func webView(
    _ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
    decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
  ) {
    guard let url = action.request.url else {
      decisionHandler(.cancel)
      return
    }
    if action.shouldPerformDownload || url.scheme == "blob" {
      decisionHandler(.download)
    } else if ["http", "https", "mailto"].contains(url.scheme ?? "")
      && (action.targetFrame == nil || url.host != home.host || url.port != home.port)
    {
      NSWorkspace.shared.open(url)
      decisionHandler(.cancel)
    } else {
      decisionHandler(.allow)
    }
  }
  func webView(
    _ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
    decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
  ) {
    let disposition =
      (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition")
      ?? ""
    decisionHandler(
      disposition.hasPrefix("attachment") || !response.canShowMIMEType ? .download : .allow)
  }
  func webView(
    _ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload
  ) { download.delegate = self }
  func webView(
    _ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload
  ) { download.delegate = self }
  func download(
    _ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
    completionHandler: @escaping (URL?) -> Void
  ) {
    let save = NSSavePanel()
    save.nameFieldStringValue = suggestedFilename
    save.beginSheetModal(for: window) { result in completionHandler(result == .OK ? save.url : nil)
    }
  }
  func webView(
    _ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
    initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void
  ) {
    let open = NSOpenPanel()
    open.allowsMultipleSelection = parameters.allowsMultipleSelection
    open.canChooseDirectories = parameters.allowsDirectories
    open.beginSheetModal(for: window) { result in completionHandler(result == .OK ? open.urls : nil)
    }
  }
  func webView(
    _ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
    initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void
  ) {
    let alert = NSAlert()
    alert.messageText = message
    alert.addButton(withTitle: "确定")
    alert.addButton(withTitle: "取消")
    alert.beginSheetModal(for: window) { result in
      completionHandler(result == .alertFirstButtonReturn)
    }
  }
  func webView(
    _ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
    withError error: Error
  ) {
    guard (error as NSError).code != NSURLErrorCancelled else { return }
    let alert = NSAlert(error: error)
    alert.messageText = "暂时无法连接 TeXlate"
    alert.addButton(withTitle: "重新连接")
    alert.addButton(withTitle: "取消")
    alert.beginSheetModal(for: window) { result in
      if result == .alertFirstButtonReturn { self.page.load(URLRequest(url: home)) }
    }
  }
}
let app = NSApplication.shared
let controller = ReaderApp()
app.delegate = controller
app.setActivationPolicy(.regular)
app.run()
