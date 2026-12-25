import Foundation
import SwiftUI

struct MemoryCard: Codable, Identifiable {
    var id = ""
    var kind = "person"
    var label = ""
    var detail = ""
    var aliases: [String] = []
    var version = 0
    var confirmed = 0
    var mentions = 0
    var supported = 0
    var lastDay: String?
    static let types = [("person","姓名"),("routine","惯例"),("preference","偏好"),("event","往事")]
    var typeName: String { Self.types.first { $0.0 == kind }?.1 ?? kind }
}

struct MemoryStatus: Decodable {
    let enabled, learning: Bool
    let remaining, processed, confirmed, candidates, revision: Int
    let state: String
    var summary: String {
        let name = ["working":"正在整理","retry":"等待模型恢复","waiting":"等待空闲",
                    "paused":"已暂停","offline":"服务离线","idle":"已就绪"][state] ?? state
        return "model-host · \(name)　已整理 \(processed) 段" + (remaining > 0 ? " · 还有 \(remaining) 段" : "")
    }
}

struct MemoryExample: Decodable {
    let day, snippet: String
}

struct MemoryResponse: Decodable {
    let status: MemoryStatus?
    let missing: [String]?
    let cards: [MemoryCard]?
    let evidence: [MemoryExample]?
}

private struct MemoryError: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

/// A serial, app-owned SSH session for review and import. The API uses a separate
/// read-only channel so history synchronization never blocks a live request.
private actor MemoryTransport {
    private var child: Process?
    private var input: FileHandle?
    private var output: FileHandle?
    private var buffer = Data()
    private var seq = 0
    private let disconnected = MemoryError(message: "暂时无法连接 model-host，日程仍可照常使用。")

    func close() {
        try? input?.close()
        if let child, child.isRunning { child.terminate() }
        child = nil
        input = nil
        output = nil
        buffer.removeAll()
    }

    private func receive() throws -> [String:Any] {
        while buffer.firstIndex(of: 10) == nil {
            guard let data = output?.availableData, !data.isEmpty, buffer.count < 4_194_304 else { throw disconnected }
            buffer.append(data)
        }
        let end = buffer.firstIndex(of: 10)!
        let line = Data(buffer[..<end])
        buffer.removeSubrange(...end)
        guard let object = try JSONSerialization.jsonObject(with: line) as? [String:Any] else { throw disconnected }
        return object
    }

    func call(_ op: String, body: Data) throws -> MemoryResponse {
        do {
            let newSession = child?.isRunning != true
            if newSession {
                close()
                let p = Process(), stdin = Pipe(), stdout = Pipe()
                p.executableURL = URL(fileURLWithPath: "/usr/bin/ssh")
                p.arguments = ["-T","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes","-o","UpdateHostKeys=no",
                               "-o","ClearAllForwardings=yes","-o","ConnectTimeout=7","-o","ServerAliveInterval=15",
                               "-o","ServerAliveCountMax=2","meridian-model",
                               "exec /usr/bin/python3 -EsB ~/.local/share/meridian-memory/app/node.py manage"]
                p.standardInput = stdin
                p.standardOutput = stdout
                p.standardError = FileHandle.nullDevice
                try p.run()
                child = p
                input = stdin.fileHandleForWriting
                output = stdout.fileHandleForReading
            }
            guard let p = child, let input else { throw disconnected }
            let timeout = DispatchWorkItem { if p.isRunning { p.terminate() } }
            DispatchQueue.global().asyncAfter(deadline: .now()+16,execute: timeout)
            defer { timeout.cancel() }
            if newSession {
                guard try receive()["protocol"] as? Int == 1 else { throw disconnected }
            }
            seq += 1
            let args: [String:Any] = ["seq":seq, "op":op, "body":try JSONSerialization.jsonObject(with: body)]
            var request = try JSONSerialization.data(withJSONObject: args)
            request.append(10)
            try input.write(contentsOf: request)
            let reply = try receive()
            guard reply["seq"] as? Int == seq else { throw disconnected }
            if let error = reply["error"] as? String { throw MemoryError(message: error) }
            guard let obj = reply["result"] else { throw disconnected }
            return try JSONDecoder().decode(MemoryResponse.self, from: JSONSerialization.data(withJSONObject: obj))
        } catch {
            close()
            throw error as? MemoryError ?? disconnected
        }
    }
}

@MainActor
final class PersonalMemory: ObservableObject {
    @Published private(set) var status: MemoryStatus?
    @Published private(set) var cards: [MemoryCard] = []
    @Published var error: String?
    private let channel = MemoryTransport()
    private var synced = Set<String>()
    private var historySynced = false
    private var loop: Task<Void,Never>?
    private var refreshing = false

    private func send(_ op: String, _ args: [String:Any] = [:]) async throws -> MemoryResponse {
        let answer = try await channel.call(op, body: JSONSerialization.data(withJSONObject: args))
        if let info = answer.status { status = info }
        if let cards = answer.cards { self.cards = cards }
        return answer
    }

    func start(_ store: CalendarStore) {
        loop = Task { [weak self,weak store] in
            while !Task.isCancelled {
                guard let self, let store else { return }
                do {
                    let snapshot = store.transcripts
                    if store.isConnected && ["nvidia@meridian-edge"].contains(store.deviceBoardHost ?? "") {
                        if self.status == nil || self.status?.learning == false { _ = try await self.send("status") }
                        if self.status?.learning == true {
                            let service = store.connectedURLString
                            var page = snapshot
                            repeat {
                                guard service == store.connectedURLString, store.isConnected else { break }
                                try await self.importPage(page, zone: store.serverTimezone)
                                if self.historySynced || self.status?.learning == false { break }
                                guard page.count == 100, let cursor = page.last?.id else {
                                    self.historySynced = true
                                    break
                                }
                                page = try await store.olderTranscripts(before: cursor)
                                if page.last?.id == cursor { break }
                            } while !Task.isCancelled
                        }
                    }
                } catch {
                    self.error = "历史同步稍后重试，不影响日程。"
                }
                do { try await Task.sleep(nanoseconds: 15_000_000_000) } catch { return }
            }
        }
    }

    private func importPage(_ page: [CalendarTranscript], zone: TimeZone) async throws {
        let fresh = page.filter { !synced.contains($0.id) && $0.status == "processed" &&
            $0.relation != "repeat" && $0.relation != "subtitle_noise" && (3...512).contains($0.text.count) }
        guard !fresh.isEmpty else { return }
        let ids = fresh.map(\.id)
        let answer = try await send("missing", ["ids":ids])
        guard answer.status?.learning == true else { return }
        let missing = Set(answer.missing ?? [])
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier:"en_US_POSIX")
        fmt.timeZone = zone
        fmt.dateFormat = "yyyy-MM-dd"
        let rows = fresh.compactMap { t -> [String:String]? in
            guard missing.contains(t.id), let date = t.recordedAt else { return nil }
            return ["id":t.id,"text":t.text,"day":fmt.string(from:date),"mode":t.mode,"status":t.status]
        }
        if !rows.isEmpty {
            guard try await send("ingest", ["rows":rows]).status?.learning == true else { return }
        }
        synced.formUnion(ids)
    }

    func refresh() async {
        if refreshing { return }
        refreshing = true
        defer { refreshing = false }
        do { _ = try await send("list"); error = nil }
        catch { self.error = error.localizedDescription }
    }

    /// Read a current, unambiguous user-approved event note. Never reuse the
    /// review UI's cached cards or send the detail back to the calendar Node.
    func note(for title: String) async -> String? {
        guard let response = try? await send("list") else { return nil }
        return VoiceResponse.note(title: title, response: response)
    }

    func change(_ op: String,_ args: [String:Any]) async -> String? {
        do {
            _ = try await send(op,args)
            if op == "settings", args["learning"] as? Bool == true { historySynced = false }
            self.error = nil
            return nil
        } catch { return error.localizedDescription }
    }

    func evidence(_ id: String) async -> [MemoryExample] {
        (try? await send("evidence",["id":id]).evidence) ?? []
    }

    func stop() {
        loop?.cancel()
        Task { await channel.close() }
    }
}
