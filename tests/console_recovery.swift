// Appended to main.swift by check_console_recovery.py in a temporary directory.
extension PythonBackendBridge {
    var workerPID: Int32 {
        lock.lock()
        defer { lock.unlock() }
        return process?.isRunning == true ? process!.processIdentifier : -1
    }
}

final class PageRef {
    weak var page: WKWebView?
}

extension AppDelegate {
    private func waitFor(_ condition: () -> Bool, seconds: Double = 10) async throws {
        let end = Date().addingTimeInterval(seconds)
        while !condition() {
            if Date() >= end { throw NSError(domain: "Console test timed out", code: 1) }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
    }

    private func require(_ value: Bool, _ message: String) throws {
        if !value { throw NSError(domain: message, code: 1) }
        print("PASS", message)
        fflush(stdout)
    }

    private func readProgress() async throws -> Int {
        try await withCheckedThrowingContinuation { continuation in
            backend.call(method: "test.progress", params: [:]) { result in
                continuation.resume(with: result.map { $0 as? Int ?? -1 })
            }
        }
    }

    @MainActor
    func exerciseRecovery() async throws {
        window.title = "控制台恢复测试"
        if CommandLine.arguments.contains("--background") {
            try require(webView == nil && healthTimer == nil, "background launch defers WebKit")
            let received = try await readProgress()
            try require(received >= 0, "background worker running before first window")
            _ = applicationShouldHandleReopen(NSApp, hasVisibleWindows: false)
            NSApp.activate(ignoringOtherApps: true)
        }
        try await waitFor { self.canCheckPage && !self.webView.isLoading }
        try await Task.sleep(nanoseconds: 1_000_000_000)
        let pid = backend.workerPID
        try require(pid > 0 && !sidebarIsBlank(), "initial window painted")
        let progress = try await readProgress()
        try require(progress >= 0, "test worker running")
        let original = PageRef()
        original.page = webView
        _ = try await webView.evaluateJavaScript("document.querySelector('[data-tab=system]').click()")
        checkPage()
        try await waitFor { !self.awaitingReply }
        try require(navigation["tab"] == "system", "last navigation recorded")
        let start = Date()
        _ = try await webView.evaluateJavaScript("document.documentElement.style.opacity = '0'")
        try await waitFor { self.sidebarIsBlank() }
        let responsive = try await webView.evaluateJavaScript("window.__vmHealth().tab")
        try require(responsive as? String == "system", "white window still responds to JavaScript")
        try await waitFor({ self.recoveryTimes.count == 1 }, seconds: 30)
        print("White window recovery time", Date().timeIntervalSince(start))
        healthTimer?.invalidate()
        try await waitFor { !self.webView.isLoading && !self.sidebarIsBlank() }
        try require(webView !== original.page, "new view is visible")
        try await waitFor { original.page == nil }
        try await Task.sleep(nanoseconds: 900_000_000)
        let restored = try await webView.evaluateJavaScript("window.__vmHealth().tab")
        try require(restored as? String == "system", "restored navigation in new view and released old view")
        try require(backend.workerPID == pid, "same Python process after white window")
        let received = try await readProgress()
        try require(received > progress, "background file grew across view replacement")
        window.orderOut(nil)
        webViewWebContentProcessDidTerminate(webView)
        for _ in 0..<5 { checkPage() }
        try require(recoveryTimes.count == 1, "hidden window defers recovery")
        window.makeKeyAndOrderFront(nil)
        try await waitFor { self.canCheckPage }
        checkPage()
        try require(recoveryTimes.count == 2, "process termination callback rebuilds visible page")
        try await waitFor { !self.webView.isLoading && !self.sidebarIsBlank() }
        webViewWebContentProcessDidTerminate(webView)
        try require(webView == nil && window.contentView != nil, "repeated failure stops automatic retry")
        retryPage()
        try await waitFor { !self.webView.isLoading && !self.sidebarIsBlank() }
        try require(backend.workerPID == pid && recoveryTimes.isEmpty, "manual recovery keeps worker alive")
        // With the timer paused, simulate three missed intervals before WebKit replies.
        checkPage()
        checkPage()
        checkPage()
        try require(recoveryTimes.isEmpty, "two delayed checks do not cause a restart")
        checkPage()
        try require(recoveryTimes.count == 1 && backend.workerPID == pid, "missing JavaScript reply is bounded")
        try await waitFor { !self.webView.isLoading && !self.sidebarIsBlank() }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = AppDelegate()
app.delegate = delegate
var status: Int32 = 1
DispatchQueue.main.async {
    Task { @MainActor in
        do {
            try await delegate.exerciseRecovery()
            status = 0
        } catch {
            print("FAILED", error)
        }
        app.stop(nil)
        app.postEvent(NSEvent.otherEvent(with: .applicationDefined, location: .zero, modifierFlags: [],
            timestamp: 0, windowNumber: 0, context: nil, subtype: 0, data1: 0, data2: 0)!, atStart: false)
    }
}
app.run()
delegate.applicationWillTerminate(Notification(name: NSApplication.willTerminateNotification))
exit(status)
