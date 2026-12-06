import Cocoa
import WebKit

let name = "Phosphene Ref2VA"
let home = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Phosphene")
let site = URL(string: "http://127.0.0.1:8299/")!

@MainActor
final class Studio: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    let worker = Process()
    var window: NSWindow!
    var web: WKWebView!
    var quitting = false
    var ready = false
    var verified = false
    var retries = 0
    let log = home.appendingPathComponent("logs/ref2va-launch.log")
    var output: FileHandle?

    func dialog(_ message: String, _ detail: String = "", _ accept: String? = nil) -> Bool {
        let a = NSAlert()
        a.messageText = message
        a.informativeText = detail
        if let accept {
            a.addButton(withTitle: accept)
            a.addButton(withTitle: "Cancel")
        }
        return a.runModal() == .alertFirstButtonReturn
    }

    func fail(_ reason: String) {
        guard !quitting else { return }
        quitting = true
        _ = dialog("Could not open \(name)", reason)
        NSApp.terminate(nil)
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.activate()
        let bar = NSMenu()
        func menu(_ title: String) -> NSMenu {
            let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
            bar.addItem(item)
            let m = NSMenu(title: title)
            item.submenu = m
            return m
        }
        let app = menu(name)
        app.addItem(withTitle: "About \(name)", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(.separator())
        app.addItem(withTitle: "Hide \(name)", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "Quit \(name)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let edit = menu("Edit")
        for (title, action, key) in [("Undo","undo:","z"), ("Redo","redo:","Z"), ("Cut","cut:","x"),
                                     ("Copy","copy:","c"), ("Paste","paste:","v"), ("Select All","selectAll:","a")] {
            edit.addItem(withTitle: title, action: Selector(action), keyEquivalent: key)
        }
        let studio = menu("Studio")
        studio.addItem(withTitle: "Reload Studio", action: #selector(reload), keyEquivalent: "r").target = self
        studio.addItem(withTitle: "Show Phosphene Data Folder", action: #selector(showHome), keyEquivalent: "").target = self
        studio.addItem(withTitle: "Open in Browser", action: #selector(browser), keyEquivalent: "").target = self
        NSApp.mainMenu = bar

        if !NSRunningApplication.runningApplications(withBundleIdentifier: "app.phosphene.mac").isEmpty {
            fail("Quit the original Phosphene first. Both apps share the same queue and files.")
            return
        }
        let python = home.appendingPathComponent("app/current/ltx-2-mlx/env/bin/python")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            fail("Run setup in the original Phosphene app to restore the shared Python runtime.")
            return
        }
        var args = [python.path, "-Bu", Bundle.main.resourceURL!.appendingPathComponent("launch.py").path, String(site.port!)]
        if pendingJobs() {
            guard dialog("Resume the shared queue?", "Starting Studio will run the pending jobs.", "Start Studio") else {
                NSApp.terminate(nil)
                return
            }
            args.append("--resume")
        }
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1320, height: 850),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = name
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 820, height: 550)
        window.center()
        window.setFrameAutosaveName("Studio")
        let config = WKWebViewConfiguration()
        config.userContentController.addUserScript(WKUserScript(source: """
            window.studioMissingModules = [];
            addEventListener('error', e => {
                if (e.target?.tagName === 'SCRIPT' && e.target.src.includes('/webapp/js/'))
                    studioMissingModules.push(e.target.src);
            }, true);
            """, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        window.contentView = web
        web.loadHTMLString("<body style='background:#17191e;color:white;font:18px system-ui;display:grid;place-items:center'>Opening Phosphene Ref2VA…</body>", baseURL: nil)
        window.makeKeyAndOrderFront(nil)
        do {
            try FileManager.default.createDirectory(at: log.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data().write(to: log)
            output = try FileHandle(forWritingTo: log)
            worker.standardOutput = output
            worker.standardError = output
            worker.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            worker.arguments = args
            worker.terminationHandler = { [weak self] _ in
                DispatchQueue.main.async {
                    guard let self, !self.quitting else { return }
                    let tail = (try? String(contentsOf: self.log, encoding: .utf8)) ?? ""
                    self.fail("The engine stopped. See \(self.log.path)\n\n\(tail.suffix(600))")
                }
            }
            try worker.run()
            Task { await connect() }
        } catch { fail(error.localizedDescription) }
    }

    func pendingJobs() -> Bool {
        guard let data = try? Data(contentsOf: home.appendingPathComponent("state/panel_queue.json")),
              let q = (try? JSONSerialization.jsonObject(with: data)) as? [String:Any] else { return false }
        return q["current"] is [String:Any] || !((q["queue"] as? [Any]) ?? []).isEmpty
    }

    func connect() async {
        let session = URLSession(configuration: .ephemeral)
        defer { session.invalidateAndCancel() }
        let request = URLRequest(url: site.appendingPathComponent("agents/info"), timeoutInterval: 3)
        let deadline = Date().addingTimeInterval(120)
        while Date() < deadline && worker.isRunning && !quitting {
            if let (data, _) = try? await session.data(for: request),
               let info = (try? JSONSerialization.jsonObject(with: data)) as? [String:Any],
               info["pid"] as? Int == Int(worker.processIdentifier) {
                ready = true
                web.load(URLRequest(url: site))
                return
            }
            try? await Task.sleep(nanoseconds: 500_000_000)
        }
        if worker.isRunning { fail("Timed out waiting for Studio. Check \(log.path).") }
    }

    @objc func reload() { if ready { web.reloadFromOrigin() } }
    @objc func showHome() { NSWorkspace.shared.open(home) }
    @objc func browser() { if ready { NSWorkspace.shared.open(site) } }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if !quitting && worker.isRunning && pendingJobs() {
            if !dialog("Quit with pending jobs?", "An active render may be interrupted.", "Quit") {
                window.makeKeyAndOrderFront(nil)
                return .terminateCancel
            }
        }
        quitting = true
        if worker.isRunning {
            worker.interrupt()
            let deadline = Date().addingTimeInterval(5)
            while worker.isRunning && Date() < deadline { Thread.sleep(forTimeInterval: 0.05) }
            if worker.isRunning { worker.terminate() }
        }
        return .terminateNow
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard webView.url == site, !verified else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
            guard let self, !self.quitting, webView.url == site else { return }
            webView.evaluateJavaScript("Boolean(document.getElementById('hmEnabled') && window.h3Media && typeof loadParams === 'function' && !window.studioMissingModules.length)") { value, _ in
                self.verified = value as? Bool == true
                self.output?.write(Data("Ref2VA window editor loaded: \(self.verified)\n".utf8))
                if !self.verified {
                    self.retries += 1
                    if self.retries < 3 { webView.reloadFromOrigin() }
                    else { _ = self.dialog("Studio could not load all controls.", "Try Studio → Reload Studio.") }
                }
            }
        }
    }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if ["about","blob","data"].contains(url.scheme ?? "") ||
            (url.host == site.host && url.port == site.port && url.scheme == "http") {
            if action.shouldPerformDownload { decisionHandler(.download) }
            else if action.targetFrame == nil && url.scheme == "http" {
                NSWorkspace.shared.open(url)
                decisionHandler(.cancel)
            } else { decisionHandler(.allow) }
        } else {
            if ["https","http","mailto"].contains(url.scheme ?? ""), action.targetFrame?.isMainFrame != false {
                NSWorkspace.shared.open(url)
            }
            decisionHandler(.cancel)
        }
    }
    func webView(_ webView: WKWebView, runOpenPanelWith p: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = p.allowsMultipleSelection
        panel.canChooseDirectories = p.allowsDirectories
        panel.beginSheetModal(for: window) { result in completionHandler(result == .OK ? panel.urls : nil) }
    }
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        _ = dialog(name, message)
        completionHandler()
    }
    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        completionHandler(dialog(name, message, "OK"))
    }
    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let a = NSAlert()
        a.messageText = prompt
        let field = NSTextField(frame: NSRect(x: 0,y: 0,width: 320,height: 24))
        field.stringValue = defaultText ?? ""
        a.accessoryView = field
        a.addButton(withTitle: "OK")
        a.addButton(withTitle: "Cancel")
        a.window.initialFirstResponder = field
        completionHandler(a.runModal() == .alertFirstButtonReturn ? field.stringValue : nil)
    }
    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        panel.beginSheetModal(for: window) { result in completionHandler(result == .OK ? panel.url : nil) }
    }
}

let app = NSApplication.shared
let studio = MainActor.assumeIsolated { Studio() }
app.delegate = studio
app.setActivationPolicy(.regular)
app.run()
