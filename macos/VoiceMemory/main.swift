import AppKit
import AVFoundation
import Foundation
import UniformTypeIdentifiers
import WebKit

// MARK: - Persistent Python JSON-RPC Bridge (Zero TCP Ports, Async Pipe Draining)

final class PythonBackendBridge {
    private let vaultRoot: String
    private var process: Process?
    private let writeQueue = DispatchQueue(label: "com.antigravity.voice-memory.input")
    private var stdinHandle: FileHandle?
    private var stdoutBuffer = Data()
    private let lock = NSLock()
    private var nextId: Int = 1
    private var pending: [Int: (Result<Any, Error>) -> Void] = [:]
    private var shuttingDown = false

    init(vaultRoot: String) {
        self.vaultRoot = vaultRoot
        startWorker()
    }

    private func pythonExecutablePath() -> String {
        let venvPy = (vaultRoot as NSString).appendingPathComponent(".venv/bin/python")
        if FileManager.default.isExecutableFile(atPath: venvPy) {
            return venvPy
        }
        return "/usr/bin/python3"
    }

    func startWorker() {
        lock.lock()
        if let proc = process, proc.isRunning {
            lock.unlock()
            return
        }
        lock.unlock()

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pythonExecutablePath())
        let apiScript = (vaultRoot as NSString).appendingPathComponent("scripts/dashboard/api.py")
        proc.arguments = [apiScript, "--serve"]
        proc.currentDirectoryURL = URL(fileURLWithPath: vaultRoot)

        var env = ProcessInfo.processInfo.environment
        env["VOICE_MEMORY_HOME"] = vaultRoot
        env["HF_HUB_OFFLINE"] = "1"
        env["HF_HUB_DISABLE_TELEMETRY"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        let oldPath = env["PATH"] ?? "/usr/bin:/bin"
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:\(oldPath)"
        proc.environment = env

        let inPipe = Pipe()
        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardInput = inPipe
        proc.standardOutput = outPipe
        proc.standardError = errPipe

        outPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty else {
                handle.readabilityHandler = nil
                return
            }
            self?.consumeStdout(chunk)
        }

        // Drain stderr continuously so large warning logs never block the worker pipe.
        errPipe.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            if chunk.isEmpty {
                handle.readabilityHandler = nil
            }
        }

        proc.terminationHandler = { [weak self] _ in
            self?.handleWorkerExit()
        }

        do {
            try proc.run()
            lock.lock()
            self.process = proc
            self.stdinHandle = inPipe.fileHandleForWriting
            lock.unlock()
        } catch {
            NSLog("[VoiceMemory] Failed to launch Python backend: \(error)")
        }
    }

    private func consumeStdout(_ chunk: Data) {
        lock.lock()
        var lines: [Data] = []
        var start = chunk.startIndex
        // Scan only new bytes and release large responses after each complete line.
        while let newline = chunk[start...].firstIndex(of: 0x0A) {
            stdoutBuffer.append(chunk[start..<newline])
            if !stdoutBuffer.isEmpty {
                lines.append(stdoutBuffer)
                stdoutBuffer = Data()
            }
            start = chunk.index(after: newline)
        }
        stdoutBuffer.append(chunk[start...])
        lock.unlock()

        for line in lines {
            guard
                let obj = try? JSONSerialization.jsonObject(with: line) as? [String: Any],
                let reqId = obj["id"] as? Int
            else { continue }

            lock.lock()
            let cb = pending.removeValue(forKey: reqId)
            lock.unlock()
            guard let callback = cb else { continue }

            let ok = (obj["ok"] as? Bool) ?? false
            if ok {
                let res = obj["result"] ?? NSNull()
                DispatchQueue.main.async {
                    callback(.success(res))
                }
            } else {
                let errMsg = (obj["error"] as? String) ?? "后端调用失败"
                let err = NSError(domain: "VoiceMemoryRPC", code: 1, userInfo: [NSLocalizedDescriptionKey: errMsg])
                DispatchQueue.main.async {
                    callback(.failure(err))
                }
            }
        }
    }

    private func handleWorkerExit() {
        lock.lock()
        let callbacks = Array(pending.values)
        pending.removeAll()
        stdoutBuffer = Data()
        process = nil
        stdinHandle = nil
        let shouldRestart = !shuttingDown
        lock.unlock()

        let err = NSError(domain: "VoiceMemoryRPC", code: 2, userInfo: [NSLocalizedDescriptionKey: "本地后台进程已重启，请重试该操作"])
        DispatchQueue.main.async {
            for cb in callbacks {
                cb(.failure(err))
            }
        }
        if shouldRestart {
            DispatchQueue.global().asyncAfter(deadline: .now() + 0.5) { [weak self] in
                self?.startWorker()
            }
        }
    }

    func call(method: String, params: [String: Any] = [:], completion: @escaping (Result<Any, Error>) -> Void) {
        startWorker()
        lock.lock()
        let reqId = nextId
        nextId += 1
        guard let writer = stdinHandle else {
            lock.unlock()
            let err = NSError(domain: "VoiceMemoryRPC", code: 3, userInfo: [NSLocalizedDescriptionKey: "本地 Python 引擎未就绪"])
            DispatchQueue.main.async { completion(.failure(err)) }
            return
        }
        pending[reqId] = completion
        lock.unlock()

        let payload: [String: Any] = [
            "id": reqId,
            "method": method,
            "params": params,
        ]
        guard
            let jsonData = try? JSONSerialization.data(withJSONObject: payload),
            var lineData = String(data: jsonData, encoding: .utf8)?.data(using: .utf8)
        else {
            lock.lock()
            pending.removeValue(forKey: reqId)
            lock.unlock()
            let err = NSError(domain: "VoiceMemoryRPC", code: 4, userInfo: [NSLocalizedDescriptionKey: "请求参数编码失败"])
            DispatchQueue.main.async { completion(.failure(err)) }
            return
        }
        lineData.append(0x0A)

        writeQueue.async {
            do {
                try writer.write(contentsOf: lineData)
            } catch {
                self.lock.lock()
                let cb = self.pending.removeValue(forKey: reqId)
                self.lock.unlock()
                DispatchQueue.main.async {
                    cb?(.failure(error))
                }
            }
        }
    }

    func shutdown() {
        lock.lock()
        shuttingDown = true
        let proc = process
        let writer = stdinHandle
        stdinHandle = nil
        process = nil
        lock.unlock()

        try? writer?.close()
        if let p = proc, p.isRunning {
            p.terminate()
        }
    }
}

// MARK: - Native Streaming Audio Player (FFmpeg PCM Pipe -> AVAudioEngine, Zero HTTP Ports)

final class NativeAudioPlayer {
    private let engine = AVAudioEngine()
    private let playerNode = AVAudioPlayerNode()
    private let format = AVAudioFormat(standardFormatWithSampleRate: 48000, channels: 1)!
    private var ffmpegProc: Process?
    private var generation: Int = 0
    private let stateLock = NSLock()

    private(set) var isPlaying: Bool = false
    private(set) var isPaused: Bool = false
    private var baseOffsetSec: Double = 0.0
    private var clipDurationSec: Double = 0.0
    private var totalDurationSec: Double = 0.0
    private var currentEpisodeFilename: String = ""
    private var currentAudioPath: String = ""
    private var progressTimer: Timer?

    var onStateUpdate: (([String: Any]) -> Void)?

    init() {
        engine.attach(playerNode)
        engine.connect(playerNode, to: engine.mainMixerNode, format: format)
    }

    private func ffmpegPath() -> String {
        if FileManager.default.isExecutableFile(atPath: "/opt/homebrew/bin/ffmpeg") {
            return "/opt/homebrew/bin/ffmpeg"
        }
        return "/usr/local/bin/ffmpeg"
    }

    func playResolved(
        audioPath: String,
        episodeFilename: String,
        offsetSec: Double,
        durationSec: Double,
        totalDuration: Double
    ) {
        stopInternal(emit: false)

        stateLock.lock()
        generation += 1
        let myGen = generation
        currentAudioPath = audioPath
        currentEpisodeFilename = episodeFilename
        baseOffsetSec = max(0.0, offsetSec)
        clipDurationSec = max(0.0, durationSec)
        totalDurationSec = max(totalDuration, baseOffsetSec + clipDurationSec)
        isPlaying = true
        isPaused = false
        stateLock.unlock()

        do {
            if !engine.isRunning {
                try engine.start()
            }
        } catch {
            emitState(error: "音频输出引擎启动失败：\(error.localizedDescription)")
            return
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: ffmpegPath())
        var args = [
            "-nostdin",
            "-v", "error",
            "-ss", String(format: "%.2f", baseOffsetSec),
        ]
        if clipDurationSec > 0.1 {
            args += ["-t", String(format: "%.2f", clipDurationSec)]
        }
        args += [
            "-i", audioPath,
            "-f", "f32le",
            "-acodec", "pcm_f32le",
            "-ac", "1",
            "-ar", "48000",
            "pipe:1",
        ]
        proc.arguments = args

        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        errPipe.fileHandleForReading.readabilityHandler = { h in
            if h.availableData.isEmpty { h.readabilityHandler = nil }
        }

        do {
            try proc.run()
        } catch {
            emitState(error: "调用本地 FFmpeg 解码失败：\(error.localizedDescription)")
            return
        }

        stateLock.lock()
        ffmpegProc = proc
        stateLock.unlock()

        playerNode.play()
        startProgressTimer()
        emitState()

        let reader = outPipe.fileHandleForReading
        let audioFormat = self.format
        let node = self.playerNode
        let throttleSem = DispatchSemaphore(value: 10) // ~2.5s buffered PCM lookahead

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self = self else { return }
            let chunkFrames: AVAudioFrameCount = 12000 // 0.25s at 48kHz
            let chunkBytes = Int(chunkFrames) * 4
            var scheduledAny = false
            let drainGroup = DispatchGroup()

            while true {
                if throttleSem.wait(timeout: .now() + 0.25) == .timedOut {
                    self.stateLock.lock()
                    let cancelled = (self.generation != myGen)
                    self.stateLock.unlock()
                    if cancelled { break }
                    continue
                }

                self.stateLock.lock()
                let cancelled = (self.generation != myGen)
                self.stateLock.unlock()
                if cancelled {
                    throttleSem.signal()
                    break
                }

                let data = reader.readData(ofLength: chunkBytes)
                if data.count < 4 {
                    throttleSem.signal()
                    break
                }

                let frameCount = AVAudioFrameCount(data.count / 4)
                guard
                    let pcmBuf = AVAudioPCMBuffer(pcmFormat: audioFormat, frameCapacity: frameCount),
                    let channelPtr = pcmBuf.floatChannelData?[0]
                else {
                    throttleSem.signal()
                    break
                }
                pcmBuf.frameLength = frameCount
                data.withUnsafeBytes { rawBuf in
                    if let base = rawBuf.baseAddress {
                        memcpy(channelPtr, base, Int(frameCount) * 4)
                    }
                }

                scheduledAny = true
                drainGroup.enter()
                node.scheduleBuffer(pcmBuf) {
                    throttleSem.signal()
                    drainGroup.leave()
                }
            }

            if scheduledAny {
                drainGroup.wait()
            }
            DispatchQueue.main.async {
                self.stateLock.lock()
                let stillSame = (self.generation == myGen)
                if stillSame {
                    self.isPlaying = false
                    self.isPaused = false
                }
                self.stateLock.unlock()
                if stillSame {
                    self.stopProgressTimer()
                    self.emitState(ended: true)
                }
            }
        }
    }

    func togglePause() {
        stateLock.lock()
        let active = isPlaying || isPaused
        let curAudio = currentAudioPath
        stateLock.unlock()
        guard active, !curAudio.isEmpty else { return }

        if playerNode.isPlaying {
            playerNode.pause()
            stateLock.lock()
            isPlaying = false
            isPaused = true
            stateLock.unlock()
        } else {
            if !engine.isRunning {
                try? engine.start()
            }
            playerNode.play()
            stateLock.lock()
            isPlaying = true
            isPaused = false
            stateLock.unlock()
        }
        emitState()
    }

    func seekRelative(deltaSec: Double) {
        stateLock.lock()
        let path = currentAudioPath
        let ep = currentEpisodeFilename
        let tot = totalDurationSec
        stateLock.unlock()
        guard !path.isEmpty else { return }
        let cur = currentPlaybackOffsetSec()
        let target = max(0.0, min(tot > 0 ? tot - 0.5 : cur + deltaSec, cur + deltaSec))
        playResolved(audioPath: path, episodeFilename: ep, offsetSec: target, durationSec: 0.0, totalDuration: tot)
    }

    func stop() {
        stopInternal(emit: true)
    }

    private func stopInternal(emit: Bool) {
        stateLock.lock()
        generation += 1
        let proc = ffmpegProc
        ffmpegProc = nil
        isPlaying = false
        isPaused = false
        stateLock.unlock()

        stopProgressTimer()
        if let p = proc, p.isRunning {
            p.terminate()
        }
        playerNode.stop()
        if emit {
            emitState()
        }
    }

    func currentPlaybackOffsetSec() -> Double {
        stateLock.lock()
        let base = baseOffsetSec
        stateLock.unlock()
        guard
            let nodeTime = playerNode.lastRenderTime,
            let playerTime = playerNode.playerTime(forNodeTime: nodeTime)
        else {
            return base
        }
        let elapsed = max(0.0, Double(playerTime.sampleTime) / playerTime.sampleRate)
        return base + elapsed
    }

    private func startProgressTimer() {
        stopProgressTimer()
        progressTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
            self?.emitState()
        }
    }

    private func stopProgressTimer() {
        progressTimer?.invalidate()
        progressTimer = nil
    }

    private func emitState(ended: Bool = false, error: String? = nil) {
        let cur = currentPlaybackOffsetSec()
        stateLock.lock()
        let payload: [String: Any] = [
            "playing": isPlaying,
            "paused": isPaused,
            "ended": ended,
            "episode_filename": currentEpisodeFilename,
            "offset_sec": round(cur * 100) / 100,
            "total_duration_sec": totalDurationSec,
            "error": error ?? "",
        ]
        stateLock.unlock()
        DispatchQueue.main.async { [weak self] in
            self?.onStateUpdate?(payload)
        }
    }
}

// MARK: - Native 10-Second Microphone Voiceprint Recorder (AVAudioRecorder 16kHz Mono WAV)

final class NativeMicRecorder: NSObject, AVAudioRecorderDelegate {
    private var recorder: AVAudioRecorder?
    private var meterTimer: Timer?
    private var startedAt: Date?
    private var currentFilename: String = ""
    private var targetDurationSec: Double = 10.0

    var onStateUpdate: (([String: Any]) -> Void)?

    private func micDirectory() -> URL {
        let appSup = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first!
        let dir = appSup.appendingPathComponent("Voice Memory/mic_enroll", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        return dir
    }

    func startRecording(durationSec: Double = 10.0) {
        targetDurationSec = max(5.0, min(20.0, durationSec))
        AVCaptureDevice.requestAccess(for: .audio) { [weak self] granted in
            DispatchQueue.main.async {
                guard let self = self else { return }
                if !granted {
                    self.onStateUpdate?([
                        "recording": false,
                        "finished": false,
                        "error": "未获得麦克风权限。请在「系统设置 › 隐私与安全性 › 麦克风」中允许 Voice Memory。",
                    ])
                    return
                }
                self.beginSession()
            }
        }
    }

    private func beginSession() {
        stopRecording(cancelled: true)
        let stamp = Int(Date().timeIntervalSince1970)
        let fname = "self_enroll_\(stamp).wav"
        let url = micDirectory().appendingPathComponent(fname)

        let settings: [String: Any] = [
            AVFormatIDKey: Int(kAudioFormatLinearPCM),
            AVSampleRateKey: 16000.0,
            AVNumberOfChannelsKey: 1,
            AVLinearPCMBitDepthKey: 16,
            AVLinearPCMIsBigEndianKey: false,
            AVLinearPCMIsFloatKey: false,
        ]

        do {
            let rec = try AVAudioRecorder(url: url, settings: settings)
            rec.delegate = self
            rec.isMeteringEnabled = true
            guard rec.record(forDuration: targetDurationSec) else {
                onStateUpdate?(["recording": false, "finished": false, "error": "麦克风无法启动录音，请检查输入设备。"])
                return
            }
            recorder = rec
            currentFilename = fname
            startedAt = Date()
            meterTimer = Timer.scheduledTimer(withTimeInterval: 0.15, repeats: true) { [weak self] _ in
                self?.emitMeter()
            }
            emitMeter()
        } catch {
            onStateUpdate?(["recording": false, "finished": false, "error": "初始化录音失败：\(error.localizedDescription)"])
        }
    }

    private func emitMeter() {
        guard let rec = recorder, rec.isRecording else { return }
        rec.updateMeters()
        let power = rec.averagePower(forChannel: 0) // -160..0 dB
        let normLevel = max(0.0, min(1.0, (Double(power) + 55.0) / 50.0))
        let elapsed = Date().timeIntervalSince(startedAt ?? Date())
        onStateUpdate?([
            "recording": true,
            "finished": false,
            "filename": currentFilename,
            "elapsed_sec": round(elapsed * 10) / 10,
            "target_sec": targetDurationSec,
            "level": round(normLevel * 100) / 100,
            "error": "",
        ])
    }

    func stopRecording(cancelled: Bool = false) {
        meterTimer?.invalidate()
        meterTimer = nil
        if let rec = recorder, rec.isRecording {
            rec.stop()
        }
        recorder = nil
        if !cancelled && !currentFilename.isEmpty {
            let elapsed = Date().timeIntervalSince(startedAt ?? Date())
            onStateUpdate?([
                "recording": false,
                "finished": true,
                "filename": currentFilename,
                "elapsed_sec": round(elapsed * 10) / 10,
                "target_sec": targetDurationSec,
                "level": 0.0,
                "error": "",
            ])
        }
    }

    func audioRecorderDidFinishRecording(_ recorder: AVAudioRecorder, successfully flag: Bool) {
        meterTimer?.invalidate()
        meterTimer = nil
        self.recorder = nil
        onStateUpdate?([
            "recording": false,
            "finished": flag,
            "filename": currentFilename,
            "elapsed_sec": targetDurationSec,
            "target_sec": targetDurationSec,
            "level": 0.0,
            "error": flag ? "" : "录音未正常完成，请重试",
        ])
    }
}

// MARK: - Main Application Controller & Strict Offline WKWebView

final class AppDelegate: NSObject, NSApplicationDelegate, WKScriptMessageHandler, WKNavigationDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var backend: PythonBackendBridge!
    private let audioPlayer = NativeAudioPlayer()
    private let micRecorder = NativeMicRecorder()

    private func resolveVaultRoot() -> String {
        if let env = ProcessInfo.processInfo.environment["VOICE_MEMORY_HOME"], !env.isEmpty {
            return env
        }
        if let bundledTxt = Bundle.main.url(forResource: "vault_root", withExtension: "txt"),
           let path = try? String(contentsOf: bundledTxt, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
           !path.isEmpty {
            return path
        }
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        return "\(home)/.gemini/antigravity/scratch/voice-memory"
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        setupMainMenu()
        let vaultRoot = resolveVaultRoot()
        backend = PythonBackendBridge(vaultRoot: vaultRoot)

        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1320, height: 860),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.minSize = NSSize(width: 1040, height: 680)
        window.title = "Voice Memory"
        window.isReleasedWhenClosed = false
        window.center()
        if !CommandLine.arguments.contains("--background") {
            installPage()
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }

        audioPlayer.onStateUpdate = { [weak self] payload in
            self?.emitToWeb(function: "__onNativeAudioState", payload: payload)
        }
        micRecorder.onStateUpdate = { [weak self] payload in
            self?.emitToWeb(function: "__onNativeMicState", payload: payload)
        }
    }

    private var healthTimer: Timer?
    private var awaitingReply = false
    private var failedChecks = 0
    private var contentTerminated = false
    private var recoveryTimes: [TimeInterval] = []
    private var navigation = [String: String]()

    private func detachPage() {
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "nativeBridge")
        webView?.navigationDelegate = nil
        webView?.stopLoading()
        if webView != nil {
            window.makeFirstResponder(nil)
            window.initialFirstResponder = nil
            webView.removeFromSuperview()
            window.contentView = nil
        }
        webView = nil
        failedChecks = 0
        awaitingReply = false
        contentTerminated = false
    }

    private func installPage() {
        detachPage()
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        let controller = config.userContentController
        controller.add(self, name: "nativeBridge")
        if let data = try? JSONSerialization.data(withJSONObject: navigation),
           let json = String(data: data, encoding: .utf8) {
            controller.addUserScript(WKUserScript(source: "window.__vmRestore = \(json);",
                injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        window.contentView = webView
        loadBundledUI()
        if healthTimer == nil {
            healthTimer = Timer.scheduledTimer(withTimeInterval: 6, repeats: true) { [weak self] _ in
                self?.checkPage()
            }
            healthTimer?.tolerance = 1
        }
    }

    private var canCheckPage: Bool {
        window.isVisible && window.occlusionState.contains(.visible) && !window.isMiniaturized
            && !NSApp.isHidden && !window.inLiveResize && window.attachedSheet == nil
    }

    // Sample only this window's sidebar. A stalled compositor can still answer JavaScript.
    private func sidebarIsBlank() -> Bool {
        guard let screen = NSScreen.screens.first, window.windowNumber > 0 else { return false }
        let area = CGRect(x: window.frame.minX + 6, y: screen.frame.maxY - window.frame.maxY + 40,
                          width: 132, height: 128)
        guard let image = CGWindowListCreateImage(area, .optionIncludingWindow,
                CGWindowID(window.windowNumber), [.boundsIgnoreFraming, .nominalResolution]),
              image.width > 0, image.height > 0 else { return false }
        var pixels = [UInt8](repeating: 255, count: 32 * 32)
        return pixels.withUnsafeMutableBytes { buffer in
            guard let context = CGContext(data: buffer.baseAddress, width: 32, height: 32,
                    bitsPerComponent: 8, bytesPerRow: 32, space: CGColorSpaceCreateDeviceGray(),
                    bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: 32, height: 32))
            return Int(buffer.max() ?? 255) - Int(buffer.min() ?? 0) <= 3
        }
    }

    private func checkPage() {
        guard let page = webView, canCheckPage else {
            failedChecks = 0
            return
        }
        if contentTerminated {
            recoverPage("WebContent terminated")
            return
        }
        if awaitingReply {
            recordFailure("JavaScript timeout")
            return
        }
        awaitingReply = true
        page.evaluateJavaScript("window.__vmHealth?.()") { [weak self, weak page] value, _ in
            guard let self, let page, page === self.webView else { return }
            self.awaitingReply = false
            guard self.canCheckPage else { self.failedChecks = 0; return }
            guard let state = value as? [String: String] else {
                self.recordFailure("page unavailable")
                return
            }
            self.navigation = state
            if self.sidebarIsBlank() {
                self.recordFailure("blank sidebar")
            } else {
                self.failedChecks = 0
            }
        }
    }

    private func recordFailure(_ reason: String) {
        failedChecks += 1
        if failedChecks >= 3 { recoverPage(reason) }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        guard webView === self.webView else { return }
        contentTerminated = true
        if canCheckPage { recoverPage("WebContent terminated") }
    }

    private func recoverPage(_ reason: String) {
        let now = ProcessInfo.processInfo.systemUptime
        recoveryTimes.removeAll { now - $0 >= 120 }
        NSLog("[VoiceMemory] Console recovery: \(reason), attempts: \(recoveryTimes.count)")
        if recoveryTimes.count < 2 {
            recoveryTimes.append(now)
            installPage()
            return
        }
        detachPage()
        let label = NSTextField(labelWithString: "控制台多次加载失败。后台任务仍可继续。")
        let button = NSButton(title: "恢复控制台", target: self, action: #selector(retryPage))
        let stack = NSStackView(views: [label, button])
        stack.orientation = .vertical
        stack.spacing = 16
        stack.translatesAutoresizingMaskIntoConstraints = false
        let container = NSView()
        window.contentView = container
        container.addSubview(stack)
        NSLayoutConstraint.activate([stack.centerXAnchor.constraint(equalTo: container.centerXAnchor),
                                     stack.centerYAnchor.constraint(equalTo: container.centerYAnchor)])
    }

    @objc private func retryPage() {
        guard window.attachedSheet == nil else { return }
        recoveryTimes.removeAll()
        installPage()
        window.makeKeyAndOrderFront(nil)
    }


    private func loadBundledUI() {
        if let webDir = Bundle.main.resourceURL?.appendingPathComponent("web", isDirectory: true) {
            let indexURL = webDir.appendingPathComponent("index.html")
            if FileManager.default.fileExists(atPath: indexURL.path) {
                webView.loadFileURL(indexURL, allowingReadAccessTo: webDir)
                return
            }
        }
        let fallbackDir = URL(fileURLWithPath: resolveVaultRoot()).appendingPathComponent("macos/VoiceMemory/web", isDirectory: true)
        let fallbackIndex = fallbackDir.appendingPathComponent("index.html")
        webView.loadFileURL(fallbackIndex, allowingReadAccessTo: fallbackDir)
    }

    // Strict offline navigation policy: block all non-bundled / remote URLs.
    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.cancel)
            return
        }
        if url.isFileURL {
            decisionHandler(.allow)
        } else {
            decisionHandler(.cancel)
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard
            message.webView === webView, webView != nil, message.name == "nativeBridge",
            let body = message.body as? [String: Any],
            let kind = body["kind"] as? String
        else { return }

        let cbId = (body["cbId"] as? Int) ?? 0

        switch kind {
        case "rpc":
            let method = (body["method"] as? String) ?? ""
            let params = (body["params"] as? [String: Any]) ?? [:]
            backend.call(method: method, params: params) { [weak self, weak page = webView] result in
                guard let page, page === self?.webView else { return }
                switch result {
                case .success(let val):
                    self?.resolveWebCallback(cbId: cbId, ok: true, data: val, error: nil)
                case .failure(let err):
                    self?.resolveWebCallback(cbId: cbId, ok: false, data: nil, error: err.localizedDescription)
                }
            }

        case "audio":
            let action = (body["action"] as? String) ?? ""
            handleAudioAction(action: action, body: body, cbId: cbId)

        case "mic":
            let action = (body["action"] as? String) ?? ""
            if action == "start" {
                let dur = (body["durationSec"] as? Double) ?? 10.0
                micRecorder.startRecording(durationSec: dur)
                resolveWebCallback(cbId: cbId, ok: true, data: ["started": true], error: nil)
            } else if action == "stop" {
                micRecorder.stopRecording(cancelled: false)
                resolveWebCallback(cbId: cbId, ok: true, data: ["stopped": true], error: nil)
            }

        case "fileDialog":
            let mode = (body["mode"] as? String) ?? ""
            handleFileDialog(mode: mode, cbId: cbId)

        case "revealInFinder":
            if let rel = body["relPath"] as? String, !rel.contains("..") {
                let full = (resolveVaultRoot() as NSString).appendingPathComponent(rel)
                if FileManager.default.fileExists(atPath: full) {
                    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: full)])
                }
            }
            resolveWebCallback(cbId: cbId, ok: true, data: ["ok": true], error: nil)

        default:
            resolveWebCallback(cbId: cbId, ok: false, data: nil, error: "未知原生桥接命令: \(kind)")
        }
    }

    private func handleAudioAction(action: String, body: [String: Any], cbId: Int) {
        switch action {
        case "play":
            let epFile = (body["episodeFilename"] as? String) ?? ""
            let rawRel = (body["rawAudioRel"] as? String) ?? ""
            let enrollFile = (body["enrollFilename"] as? String) ?? ""
            let offsetSec = (body["offsetSec"] as? Double) ?? 0.0
            let durationSec = (body["durationSec"] as? Double) ?? 0.0

            backend.call(
                method: "audio.resolve",
                params: [
                    "episode_filename": epFile,
                    "raw_audio_rel": rawRel,
                    "enroll_filename": enrollFile,
                ]
            ) { [weak self, weak page = webView] result in
                guard let page, page === self?.webView else { return }
                switch result {
                case .success(let val):
                    guard
                        let dict = val as? [String: Any],
                        let path = dict["audio_path"] as? String
                    else {
                        self?.resolveWebCallback(cbId: cbId, ok: false, data: nil, error: "未能解析音频路径")
                        return
                    }
                    let tot = (dict["duration_sec"] as? Double) ?? 0.0
                    self?.audioPlayer.playResolved(
                        audioPath: path,
                        episodeFilename: epFile.isEmpty ? enrollFile : epFile,
                        offsetSec: offsetSec,
                        durationSec: durationSec,
                        totalDuration: tot
                    )
                    self?.resolveWebCallback(cbId: cbId, ok: true, data: ["playing": true, "duration_sec": tot], error: nil)
                case .failure(let err):
                    self?.resolveWebCallback(cbId: cbId, ok: false, data: nil, error: err.localizedDescription)
                }
            }

        case "togglePause":
            audioPlayer.togglePause()
            resolveWebCallback(cbId: cbId, ok: true, data: ["ok": true], error: nil)

        case "seekRelative":
            let delta = (body["deltaSec"] as? Double) ?? 0.0
            audioPlayer.seekRelative(deltaSec: delta)
            resolveWebCallback(cbId: cbId, ok: true, data: ["ok": true], error: nil)

        case "stop":
            audioPlayer.stop()
            resolveWebCallback(cbId: cbId, ok: true, data: ["ok": true], error: nil)

        default:
            resolveWebCallback(cbId: cbId, ok: false, data: nil, error: "不支持的音频动作: \(action)")
        }
    }

    private func handleFileDialog(mode: String, cbId: Int) {
        if mode == "importPairing" {
            let panel = NSOpenPanel()
            panel.title = "选择离线 NotePin S 配对备份文件 (.json)"
            panel.canChooseFiles = true
            panel.canChooseDirectories = false
            panel.allowsMultipleSelection = false
            panel.allowedContentTypes = [.json]
            panel.beginSheetModal(for: window) { [weak self, weak page = webView] resp in
                guard let page, page === self?.webView else { return }
                guard resp == .OK, let url = panel.url else {
                    self?.resolveWebCallback(cbId: cbId, ok: true, data: ["cancelled": true], error: nil)
                    return
                }
                self?.backend.call(method: "device.importPairingFile", params: ["path": url.path]) { [weak page] res in
                    guard let page, page === self?.webView else { return }
                    switch res {
                    case .success(let v): self?.resolveWebCallback(cbId: cbId, ok: true, data: v, error: nil)
                    case .failure(let e): self?.resolveWebCallback(cbId: cbId, ok: false, data: nil, error: e.localizedDescription)
                    }
                }
            }
        } else if mode == "exportPairing" {
            let panel = NSSavePanel()
            panel.title = "导出离线 NotePin S 配对备份文件 (.json)"
            panel.nameFieldStringValue = "notepin-pairing-backup.json"
            panel.allowedContentTypes = [.json]
            panel.beginSheetModal(for: window) { [weak self, weak page = webView] resp in
                guard let page, page === self?.webView else { return }
                guard resp == .OK, let url = panel.url else {
                    self?.resolveWebCallback(cbId: cbId, ok: true, data: ["cancelled": true], error: nil)
                    return
                }
                self?.backend.call(method: "device.exportPairingFile", params: ["path": url.path]) { [weak page] res in
                    guard let page, page === self?.webView else { return }
                    switch res {
                    case .success(let v): self?.resolveWebCallback(cbId: cbId, ok: true, data: v, error: nil)
                    case .failure(let e): self?.resolveWebCallback(cbId: cbId, ok: false, data: nil, error: e.localizedDescription)
                    }
                }
            }
        }
    }

    private func resolveWebCallback(cbId: Int, ok: Bool, data: Any?, error: String?) {
        guard cbId > 0 else { return }
        var envelope: [String: Any] = ["cbId": cbId, "ok": ok]
        if let d = data { envelope["data"] = d }
        if let e = error { envelope["error"] = e }
        emitToWeb(function: "__onNativeCallback", payload: envelope)
    }

    private func emitToWeb(function: String, payload: [String: Any]) {
        guard
            let jsonData = try? JSONSerialization.data(withJSONObject: payload),
            let jsonStr = String(data: jsonData, encoding: .utf8)
        else { return }
        let js = "window.\(function) && window.\(function)(\(jsonStr));"
        webView?.evaluateJavaScript(js, completionHandler: nil)
    }

    private func setupMainMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "关于 Voice Memory", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(NSMenuItem.separator())
        let retry = appMenu.addItem(withTitle: "恢复控制台", action: #selector(retryPage), keyEquivalent: "r")
        retry.target = self
        retry.keyEquivalentModifierMask = [.command, .shift]
        appMenu.addItem(withTitle: "隐藏 Voice Memory", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "退出 Voice Memory", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu

        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(NSMenuItem.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu

        NSApp.mainMenu = mainMenu
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if healthTimer == nil { installPage() }
        window.makeKeyAndOrderFront(nil)
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        audioPlayer.stop()
        micRecorder.stopRecording(cancelled: true)
        let root = URL(fileURLWithPath: resolveVaultRoot())
        for relative in ["config/auto_sync.json", "config/organizer.json"] {
            if let data = try? Data(contentsOf: root.appendingPathComponent(relative)),
               let settings = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               settings["enabled"] as? Bool == true { return false }
        }
        return !FileManager.default.fileExists(atPath: root.appendingPathComponent("config/schedule_pending.json").path)
    }

    func applicationWillTerminate(_ notification: Notification) {
        audioPlayer.stop()
        micRecorder.stopRecording(cancelled: true)
        healthTimer?.invalidate()
        detachPage()
        backend?.shutdown()
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = AppDelegate()
app.delegate = delegate
app.run()
