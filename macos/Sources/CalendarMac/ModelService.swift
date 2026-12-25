import Foundation
import Combine

/// The app owns one helper for its current board, independent of the devices window.
@MainActor
final class ModelService: ObservableObject {
    enum Provider: String, CaseIterable, Identifiable {
        case ollama = "Ollama"
        case deepseek = "DeepSeek Flash"
        var id: Self { self }
    }

    @Published private(set) var pending: Provider?
    @Published private(set) var issue: String?
    @Published private(set) var ready = false
    @Published private(set) var lastRecall: String?
    private var process: Process?
    private var lifetime: Pipe?
    private var target: String?
    @Published private var lastEngine: String?
    private var canSwitch = false
    private var restoreOnConnect = true
    @Published private var retryAfter: Date?
    private var retryDelay: TimeInterval = 3
    private var permanentFailure = false
    private let now: () -> Date
    private var deadline: Task<Void, Never>?
    private let defaults: UserDefaults
    private let makeProcess: (String) -> Process?

    init(defaults: UserDefaults = .standard, now: @escaping () -> Date = Date.init,
         launch: @escaping (String) -> Process? = ModelService.helper) {
        self.defaults = defaults
        self.now = now
        self.makeProcess = launch
    }

    private nonisolated static func helper(_ host: String) -> Process? {
        // The course app lives at macos/build/Meridian.app. Never copy the
        // project secret or Python environment into the signed bundle.
        let root = Bundle.main.bundleURL.deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
        let python = root.appendingPathComponent(".conda-env/bin/python")
        let project = root.appendingPathComponent("ambient_calendar_course")
        guard FileManager.default.isExecutableFile(atPath: python.path),
              FileManager.default.fileExists(atPath: project.appendingPathComponent("ambient_calendar/deepseek_link.py").path)
        else { return nil }
        let child = Process()
        child.executableURL = python
        child.currentDirectoryURL = project
        let link = root.appendingPathComponent("macos/memory_link.py")
        if FileManager.default.fileExists(atPath: link.path) {
            child.arguments = ["-E", "-s", "-B", link.path, "--app", host]
        } else {
            child.arguments = ["-E", "-s", "-B", "-m", "ambient_calendar.deepseek_link", "--app", host]
        }
        return child
    }

    var ownsSession: Bool { process != nil }
    var selected: Provider { pending ?? (lastEngine == "deepseek" || ready || retryAfter != nil ? .deepseek : .ollama) }
    private var preference: String { "Meridian.DeepSeek." + (target ?? "") }

    func observe(host: String?, engine: String, supported: Bool) {
        if target != host {
            shutdown()
            target = host
            restoreOnConnect = true
            issue = nil
        }
        if lastEngine != engine { lastEngine = engine }
        canSwitch = supported && host != nil
        if pending == .deepseek && ready && engine == "deepseek" {
            defaults.set(true, forKey: preference)
            retryDelay = 3
            finish()
        } else if pending == .ollama && process == nil && engine == "openclaw" {
            finish()
        }
        // Only reconnect on a fresh successful poll of the same calendar node.
        // Never replace another Mac's session or replay a calendar request.
        guard canSwitch, process == nil, pending == nil, engine == "openclaw",
              restoreOnConnect || (retryAfter.map { now() >= $0 } ?? false) else { return }
        restoreOnConnect = false
        if defaults.bool(forKey: preference) { select(.deepseek) }
    }

    func select(_ choice: Provider) {
        guard let host = target, canSwitch, pending == nil else { return }
        restoreOnConnect = false
        retryAfter = nil
        issue = nil
        switch choice {
        case .ollama:
            defaults.removeObject(forKey: preference)
            guard process != nil else {
                if lastEngine == "deepseek" { issue = "请先结束在其他窗口启动的 DeepSeek 会话。" }
                return
            }
            begin(.ollama)
            closeInput()
        case .deepseek:
            guard lastEngine == "openclaw", process == nil else { return }
            // A first selection is persisted only after an acknowledgement.
            // During recovery keep the last acknowledged choice.
            permanentFailure = false
            guard let child = makeProcess(host) else {
                issue = "未找到项目环境，请使用 macos/build 中的 Meridian。"
                return
            }
            let input = Pipe(), output = Pipe()
            child.standardInput = input
            child.standardOutput = output
            child.standardError = FileHandle.nullDevice
            do { try child.run() } catch {
                issue = "无法启动 DeepSeek 连接，请检查项目环境。"
                return
            }
            process = child
            lifetime = input
            begin(.deepseek)
            let handle = output.fileHandleForReading
            Task.detached { [weak self] in
                var buffer = Data()
                while true {
                    let chunk = handle.availableData
                    if chunk.isEmpty { break }
                    buffer.append(chunk)
                    while let end = buffer.firstIndex(of: 10) {
                        let line = String(decoding: buffer[..<end], as: UTF8.self)
                        buffer.removeSubrange(...end)
                        await self?.receive(line, from: child)
                    }
                }
                child.waitUntilExit()
                await self?.ended(child)
            }
        }
    }

    private func receive(_ event: String, from child: Process) {
        guard process === child, pending != .ollama else { return }
        if event.hasPrefix("RECALL ") {
            lastRecall = String(event.dropFirst(7).prefix(28))
            return
        }
        if ["AUTH", "KEY", "HOST"].contains(event) { permanentFailure = true }
        switch event {
        case "READY": ready = true
        case "REQUEST_OK": issue = nil
        case "REQUEST_FAILED": issue = "DeepSeek 请求失败，请核对网络和账户余额。"
        case "KEY": issue = "检查 secrets/deepseek.env 中的密钥及文件权限。"
        case "AUTH": issue = "密钥无效或无权使用 DeepSeek Flash。"
        case "NETWORK": issue = "无法连接 DeepSeek，请检查 Mac 网络。"
        case "HOST", "BOARD": issue = "无法建立模型连接，请检查 Jetson 和 SSH。"
        default: issue = "DeepSeek 连接已断开，请重新选择。"
        }
    }

    private func ended(_ child: Process) {
        guard process === child else { return }
        process = nil
        lifetime = nil
        lastRecall = nil
        ready = false
        if pending == .ollama { return } // Wait for the board to acknowledge the switch.
        if permanentFailure { defaults.removeObject(forKey: preference) }
        if defaults.bool(forKey: preference) {
            retryAfter = now().addingTimeInterval(retryDelay)
            retryDelay = min(30, retryDelay * 2)
            issue = "DeepSeek 连接中断，正在自动重连。"
        } else if issue == nil { issue = "DeepSeek 连接已断开，请重新选择。" }
        finish()
    }

    private func begin(_ choice: Provider) {
        pending = choice
        deadline?.cancel()
        deadline = Task { [weak self] in
            do { try await Task.sleep(nanoseconds: 32_000_000_000) } catch { return }
            guard let self, self.pending != nil else { return }
            self.closeInput()
            self.issue = "节点没有确认切换，请刷新设备状态。"
            self.finish()
        }
    }

    private func finish() {
        deadline?.cancel()
        deadline = nil
        pending = nil
    }

    private func closeInput() {
        try? lifetime?.fileHandleForWriting.close()
        lifetime = nil
    }

    func shutdown() {
        retryAfter = nil
        retryDelay = 3
        lastRecall = nil
        closeInput()
        process = nil
        ready = false
        finish()
        lastEngine = nil
        target = nil
        canSwitch = false
    }
}
