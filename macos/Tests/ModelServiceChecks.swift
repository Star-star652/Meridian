import Foundation

@main
@MainActor
struct ModelServiceChecks {
    static func wait(_ condition: () -> Bool) async throws {
        for _ in 0..<250 {
            if condition() { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        fatalError("Missing model transition")
    }

    static func main() async throws {
        let domain = "MeridianChecks-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: domain)!
        defer { defaults.removePersistentDomain(forName: domain) }
        var started = 0
        let service = ModelService(defaults: defaults, launch: { host in
            started += 1
            let child = Process()
            child.executableURL = URL(fileURLWithPath: "/bin/sh")
            child.arguments = ["-c", host == "fail" ? "echo AUTH; exit 1" : "echo READY; cat >/dev/null"]
            return child
        })
        func update(_ host: String, _ engine: String = "openclaw") {
            service.observe(host: host, engine: engine, supported: true)
        }
        update("one")
        precondition(service.selected == .ollama && started == 0)
        service.select(.deepseek)
        service.select(.deepseek)
        try await wait { service.ready }
        precondition(started == 1 && service.pending == .deepseek)
        update("one", "deepseek")
        precondition(service.selected == .deepseek && service.pending == nil)
        service.shutdown()
        update("two")
        precondition(!service.ownsSession && service.selected == .ollama)
        update("one")
        try await wait { service.ready }
        update("one", "deepseek")
        precondition(started == 2 && service.issue == nil)
        service.select(.ollama)
        try await wait { !service.ownsSession }
        update("one")
        precondition(service.selected == .ollama && service.pending == nil)
        service.shutdown()
        update("one")
        precondition(started == 2)
        update("fail")
        service.select(.deepseek)
        try await wait { service.pending == nil }
        precondition(service.issue?.contains("密钥") == true && service.selected == .ollama)
        update("external","deepseek")
        precondition(service.selected == .deepseek && !service.ownsSession)
        service.select(.ollama)
        precondition(service.issue != nil && started == 3)
        var clock = Date()
        var attempts = 0
        let retry = ModelService(defaults: defaults, now: { clock }) { _ in
            attempts += 1
            let child = Process()
            child.executableURL = URL(fileURLWithPath: "/bin/sh")
            child.arguments = ["-c", attempts == 1 ? "echo DISCONNECTED; exit 1" : "echo READY; cat >/dev/null"]
            return child
        }
        defaults.set(true, forKey: "Meridian.DeepSeek.board")
        func poll(_ engine: String = "openclaw") {
            retry.observe(host: "board", engine: engine, supported: true)
        }
        poll()
        try await wait { !retry.ownsSession }
        poll()
        precondition(attempts == 1 && retry.selected == .deepseek)
        clock.addTimeInterval(5)
        poll("deepseek")
        precondition(attempts == 1)
        poll()
        try await wait { retry.ready }
        poll("deepseek")
        precondition(attempts == 2 && retry.pending == nil && retry.issue == nil)
        retry.select(.ollama)
        try await wait { !retry.ownsSession }
        clock.addTimeInterval(60)
        poll()
        precondition(attempts == 2 && retry.selected == .ollama)
        retry.shutdown()
        print("PASS: provider choice, acknowledgement, lifetime, scoped restore, auth failure and external ownership")
    }
}
