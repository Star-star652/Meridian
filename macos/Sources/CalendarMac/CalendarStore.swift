import Foundation
import Combine
import UserNotifications

enum CalendarDates {
    static func parse(_ value: String) -> Date? {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = formatter.date(from: value) { return date }
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.date(from: value)
    }

    static func string(_ value: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.string(from: value)
    }

    static func decoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .custom { decoder in
            let container = try decoder.singleValueContainer()
            let string = try container.decode(String.self)
            guard let date = parse(string) else {
                throw DecodingError.dataCorruptedError(in: container, debugDescription: "无效的服务端日期")
            }
            return date
        }
        return decoder
    }
}

struct CalendarItem: Decodable, Identifiable, Equatable {
    let id: String
    let kind: String
    let title: String
    let status: String
    let version: Int
    let startAt: Date?
    let endAt: Date?
    let dueAt: Date?
    let remindAt: Date?
    let sourceText: String
    let syncStatus: String
    let syncError: String?
    let googleEventURL: URL?
    let createdAt: Date?
    let updatedAt: Date?
    var seriesID: String? = nil
    var weekIndex: Int? = nil
    var seriesTimezone: String? = nil
    var seriesWeeks: Int? = nil
    var sourceTranscriptID: String? = nil
    var scheduledDate: String? = nil

    var targetDate: Date? { kind == "task" ? dueAt : startAt }
    func knownDay(in zone: TimeZone) -> Date? {
        guard let scheduledDate else { return nil }
        let numbers = scheduledDate.split(separator: "-").compactMap { Int($0) }
        guard numbers.count == 3 else { return nil }
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = zone
        return cal.date(from: DateComponents(year: numbers[0], month: numbers[1], day: numbers[2]))
    }
    var kindLabel: String { kind == "task" ? "截止任务" : "活动" }
    var statusLabel: String {
        ["active": "进行中", "needs_clarification": "待明确", "completed": "已完成", "cancelled": "已取消"][status] ?? status
    }
    var isActive: Bool { status == "active" }
    var isEditable: Bool { status == "active" || status == "needs_clarification" }
    var syncLabel: String {
        ["local_only": "已保存本地", "pending": "等待同步", "synced": "已同步", "error": "同步失败"][syncStatus] ?? syncStatus
    }

    enum CodingKeys: String, CodingKey {
        case id, kind, title, status, version
        case startAt = "start_at", endAt = "end_at", dueAt = "due_at", remindAt = "remind_at"
        case sourceText = "source_text", syncStatus = "sync_status", syncError = "sync_error"
        case sourceTranscriptID = "source_transcript_id", scheduledDate = "scheduled_date"
        case googleEventURL = "google_event_url", createdAt = "created_at", updatedAt = "updated_at"
        case seriesID = "series_id", weekIndex = "week_index", seriesTimezone = "series_timezone", seriesWeeks = "series_weeks"
    }
}

/// A separate value copy for forms. Polling replaces snapshots, never this draft.
struct ItemDraft {
    var kind: String
    var title = ""
    var status = "active"
    var startAt: Date
    var endAt: Date
    var dueAt: Date
    var remindAt: Date
    var hasStart = true
    var hasEnd = true
    var hasDue = true
    var hasReminder = true
    var reminderChanged = false

    init(kind: String = "event") {
        self.kind = kind
        let start = Date().addingTimeInterval(3600)
        startAt = start
        endAt = start.addingTimeInterval(1800)
        dueAt = start
        remindAt = start
    }

    init(item: CalendarItem) {
        kind = item.kind
        title = item.title
        status = item.status
        let fallback = Date().addingTimeInterval(3600)
        startAt = item.startAt ?? fallback
        endAt = item.endAt ?? startAt.addingTimeInterval(1800)
        dueAt = item.dueAt ?? fallback
        remindAt = item.remindAt ?? item.targetDate ?? fallback
        hasStart = item.startAt != nil
        hasEnd = item.endAt != nil
        hasDue = item.dueAt != nil
        hasReminder = item.remindAt != nil
    }
}

struct TranscriptAction: Decodable, Equatable {
    let itemID: String?
    let action: String?
    let title: String?
    let status: String?
    let occurrences: Int?
    let startAt: Date?
    let endAt: Date?
    let dueAt: Date?
    let scheduledDate: String?
    var remindAt: Date? = nil
    enum CodingKeys: String, CodingKey {
        case itemID = "item_id", action, title, status, occurrences
        case startAt = "start_at", endAt = "end_at", dueAt = "due_at", scheduledDate = "scheduled_date", remindAt = "remind_at"
    }
    var label: String {
        if action == "existing" { return "已匹配原事项" }
        if let occurrences { return "已生成每周安排（" + String(occurrences) + " 场）" }
        if status == "needs_clarification" { return "已放入待明确" }
        return ["create": "已添加", "update": "已修改", "cancel": "已取消", "reminder": "已调整提醒"][action ?? ""] ?? "已记录"
    }
}

struct CalendarTranscript: Decodable, Identifiable, Equatable {
    let id: String
    let text: String
    let mode: String
    let status: String
    let result: String
    let error: String
    let recordedAt: Date?
    let createdAt: Date?
    var idempotencyKey: String? = nil
    var startedAt: Date? = nil
    var finishedAt: Date? = nil
    var actions: [TranscriptAction]? = nil
    var relatedTitles: [String]? = nil
    var relation: String? = nil
    var statusLabel: String {
        ["queued": "等待处理", "processing": "处理中", "processed": "已处理", "dispatched": "等待 AI 回执", "error": "处理失败"][status] ?? status
    }
    var summary: String {
        if let data = result.data(using: .utf8),
           let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let summary = object["summary"] as? String { return summary }
        return result
    }
    enum CodingKeys: String, CodingKey {
        case id, text, mode, status, result, error
        case actions, relation, relatedTitles = "related_titles", startedAt = "started_at", finishedAt = "finished_at", idempotencyKey = "idempotency_key"
        case recordedAt = "recorded_at", createdAt = "created_at"
    }
}

struct CalendarHistory: Decodable, Identifiable, Equatable {
    let id: String
    let itemID: String
    let action: String
    let summary: String
    let canUndo: Bool
    let createdAt: Date?
    enum CodingKeys: String, CodingKey {
        case id, action, summary
        case itemID = "item_id", canUndo = "can_undo", createdAt = "created_at"
    }
}

struct CalendarNotification: Decodable, Identifiable, Equatable {
    let id: String
    let itemID: String
    let title: String
    let message: String
    let acknowledged: Bool
    let dueAt: Date?
    let createdAt: Date?
    enum CodingKeys: String, CodingKey {
        case id, title, message, acknowledged
        case itemID = "item_id", dueAt = "due_at", createdAt = "created_at"
    }
}

struct AudioUploadReceipt: Decodable, Identifiable, Equatable {
    let requestID: String
    let mode: String
    let status: String
    let error: String
    let recordedAt: Date?
    var id: String { requestID }
    var statusLabel: String {
        ["queued": "等待转写", "processing": "转写中", "transcribed": "已转写", "empty": "未识别到文字", "failed": "转写失败", "interrupted": "已中断，需重传"][status] ?? status
    }
    enum CodingKeys: String, CodingKey {
        case mode, status, error
        case requestID = "request_id", recordedAt = "recorded_at"
    }
}

struct ServerSettings: Decodable, Equatable {
    let userName: String
    let timezone: String
    let engine: String
    let calendarMode: String
    enum CodingKeys: String, CodingKey {
        case timezone, engine
        case userName = "user_name", calendarMode = "calendar_mode"
    }
}

enum SpeechLanguage: String, CaseIterable {
    case zh, en

    var title: String { self == .en ? "English" : "中文" }
}

struct AudioStatus: Decodable, Equatable {
    let input: String
    let enabled: Bool
    let available: Bool
    let asrStatus: String
    let error: String?
    let availabilityError: String?
    let warning: String?
    let queuedSegments: Int
    let transcribing: Bool
    let languages: Set<SpeechLanguage>

    enum CodingKeys: String, CodingKey {
        case input, enabled, available, error, warning, transcribing, languages
        case asrStatus = "asr_status", availabilityError = "availability_error", queuedSegments = "queued_segments"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        input = try c.decodeIfPresent(String.self, forKey: .input) ?? "device"
        enabled = try c.decodeIfPresent(Bool.self, forKey: .enabled) ?? false
        available = try c.decodeIfPresent(Bool.self, forKey: .available) ?? false
        asrStatus = try c.decodeIfPresent(String.self, forKey: .asrStatus) ?? "unverified"
        error = try c.decodeIfPresent(String.self, forKey: .error)
        availabilityError = try c.decodeIfPresent(String.self, forKey: .availabilityError)
        warning = try c.decodeIfPresent(String.self, forKey: .warning)
        queuedSegments = try c.decodeIfPresent(Int.self, forKey: .queuedSegments) ?? 0
        transcribing = try c.decodeIfPresent(Bool.self, forKey: .transcribing) ?? false
        // Previous nodes only transcribe Mandarin, even if given an unknown query parameter.
        let codes = try c.decodeIfPresent([String].self, forKey: .languages) ?? ["zh"]
        languages = Set(codes.compactMap(SpeechLanguage.init(rawValue:)))
    }
}

struct IntegrationStatus: Decodable, Equatable {
    let deepseekReady: Bool?
    let engine: String
    let calendarMode: String
    let warning: String
    let lastError: String
    enum CodingKeys: String, CodingKey {
        case engine, warning
        case deepseekReady = "deepseek_ready"
        case calendarMode = "calendar_mode", lastError = "last_error"
    }
}

struct WebNodeConnection: Decodable, Identifiable, Equatable {
    let id: String
    let name: String
    let online: Bool
    let phase: String
    let camera: Bool
    let microphone: Bool
}

struct CalendarSnapshot: Decodable, Equatable {
    let settings: ServerSettings
    let audio: AudioStatus
    let items: [CalendarItem]
    let transcripts: [CalendarTranscript]
    let history: [CalendarHistory]
    let notifications: [CalendarNotification]
    let audioUploads: [AudioUploadReceipt]
    let integration: IntegrationStatus
    let series: [SeriesSummary]
    let webNodes: [WebNodeConnection]
    enum CodingKeys: String, CodingKey {
        case settings, audio, items, transcripts, history, notifications, integration, series
        case audioUploads = "audio_uploads"
        case webNodes = "web_nodes"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        settings = try c.decode(ServerSettings.self, forKey: .settings)
        audio = try c.decode(AudioStatus.self, forKey: .audio)
        items = try c.decode([CalendarItem].self, forKey: .items)
        transcripts = try c.decode([CalendarTranscript].self, forKey: .transcripts)
        history = try c.decode([CalendarHistory].self, forKey: .history)
        notifications = try c.decode([CalendarNotification].self, forKey: .notifications)
        audioUploads = try c.decodeIfPresent([AudioUploadReceipt].self, forKey: .audioUploads) ?? []
        integration = try c.decode(IntegrationStatus.self, forKey: .integration)
        series = try c.decodeIfPresent([SeriesSummary].self, forKey: .series) ?? []
        webNodes = try c.decodeIfPresent([WebNodeConnection].self, forKey: .webNodes) ?? []
    }
}

struct SeriesSummary: Decodable, Equatable {
    let id: String
    let endedFromWeek: Int?
    let error: String?
    enum CodingKeys: String, CodingKey {
        case id = "series_id", endedFromWeek = "ended_from_week", error
    }
}

struct WeeklyOverride: Identifiable {
    let id = UUID()
    var week: Int
    var start: Date
    var end: Date
}

struct WeeklyDraft {
    let requestID = UUID()
    var isOngoing = true
    var weeks = 16
    var reminderMinutes = 10
    var exceptions: [WeeklyOverride] = []
}

struct CalendarAPIError: LocalizedError {
    let statusCode: Int?
    let message: String
    var errorDescription: String? { message }
}

private final class NoRedirectDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        // An access token must never follow a redirect to another service.
        completionHandler(nil)
    }
}

private final class NotificationPresenter: NSObject, UNUserNotificationCenterDelegate {
    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .sound])
    }
}

/// Local, opt-in video cue. Never used for normal interpretation.
struct MeetingDemo {
    let transcriptID: String
    let quote: String
    let start: Date
    let end: Date
    let title = "Project meeting"

    init?(_ t: CalendarTranscript, zone: TimeZone) {
        guard t.mode == "passive", let recorded = t.recordedAt,
              let cue = t.text.range(of: #"\bshould[\W_]+we\b[^?？]*[?？]?"#,
                                     options: [.caseInsensitive, .regularExpression]) else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        guard let tomorrow = calendar.date(byAdding: .day, value: 1, to: recorded),
              let start = calendar.date(bySettingHour: 19, minute: 0, second: 0, of: tomorrow),
              let end = calendar.date(bySettingHour: 20, minute: 0, second: 0, of: tomorrow) else { return nil }
        self.start = start
        self.end = end
        transcriptID = t.id
        quote = String(t.text[cue])
    }

    func matches(_ item: CalendarItem) -> Bool {
        item.kind == "event" && item.title.caseInsensitiveCompare(title) == .orderedSame &&
            item.startAt == start && item.endAt == end && item.isEditable
    }

    var arguments: [String: String] {
        ["source_transcript_id": transcriptID, "request_id": "meeting-demo-v1", "kind": "event",
         "title": title, "status": "needs_clarification", "start_at": CalendarDates.string(start),
         "end_at": CalendarDates.string(end)]
    }
}

@MainActor
final class CalendarStore: ObservableObject {
    // Session only. Ordinary launches and non-English uploads keep the normal planner.
    @Published var meetingDemo = CommandLine.arguments.contains("--meeting-demo")
    /// Only replies to requests created on this Mac can be read aloud.
    var onLocalInput: ((String, String?, String) -> Void)?
    var onServiceChange: (() -> Void)?
    func trackVoiceInput(_ id: UUID, language: String, mode: String) {
        onLocalInput?("browser-audio:" + id.uuidString.lowercased(), language, mode)
    }
    let modelService: ModelService
    @Published private(set) var snapshot: CalendarSnapshot?
    @Published var baseURLString: String
    @Published var useBoard: Bool
    private(set) var boardHost: String
    private var preferredBoardPort: Int
    private var boardSession: BoardSession?
    private static let defaultBoard = "nvidia@meridian-edge"
    /// Memory only: never written to UserDefaults, disk, logs or a URL.
    @Published var appToken = ""
    @Published private(set) var isConnected = false
    @Published private(set) var isRefreshing = false
    @Published private(set) var isBusy = false
    @Published private(set) var errorMessage: String?
    @Published private(set) var lastUpdated: Date?
    @Published private(set) var notificationsEnabled: Bool

    var items: [CalendarItem] { snapshot?.items ?? [] }
    var transcripts: [CalendarTranscript] { snapshot?.transcripts ?? [] }
    var history: [CalendarHistory] { snapshot?.history ?? [] }
    var notifications: [CalendarNotification] { snapshot?.notifications ?? [] }
    var audioUploads: [AudioUploadReceipt] { snapshot?.audioUploads ?? [] }
    var serverTimezone: TimeZone { TimeZone(identifier: snapshot?.settings.timezone ?? "Asia/Shanghai") ?? .current }
    var engineLabel: String {
        switch snapshot?.settings.engine {
        case "deepseek": return "DeepSeek Flash"
        case "openclaw": return "Ollama"
        default: return "本地规则演示"
        }
    }
    var statusText: String { isConnected ? "已连接" : (isRefreshing ? "正在连接" : "未连接 · 自动重试") }
    var deviceBoardHost: String? { connection.boardHost }
    var deviceTarget: String {
        if let host = connection.boardHost { return host.components(separatedBy: "@").last ?? host }
        return [connection.url.host, connection.url.port.map(String.init)].compactMap { $0 }.joined(separator: ":")
    }
    var connectedURLString: String {
        if let host = connection.boardHost, host != Self.defaultBoard { return "ssh://" + host }
        return connection.url.absoluteString
    }

    private struct Connection {
        let boardHost: String?
        let url: URL
        let token: String
        let generation: Int
    }
    private struct PendingTranscript {
        let text: String
        let mode: String
        let key: String
        let recordedAt: Date
        let generation: Int
    }
    private let defaults: UserDefaults
    private let session: URLSession
    private let notificationPresenter = NotificationPresenter()
    private var connection: Connection
    private var pollingTask: Task<Void, Never>?
    private var refreshingGeneration: Int?
    private var connectionFailures = 0
    private var pendingTranscript: PendingTranscript?
    private var deliveredIDs: [String] = []
    private var deliveredIDSet: Set<String> = []
    private var notificationDeliveryRunning = false
    private let baseURLKey = "AmbientCalendarMac.serverURL"
    private let notificationsKey = "AmbientCalendarMac.notificationsEnabled"

    init(baseURL: String? = nil, defaults: UserDefaults = .standard) {
        self.defaults = defaults
        modelService = ModelService(defaults: defaults)
        let savedURL = baseURL ?? defaults.string(forKey: "AmbientCalendarMac.serverURL")
        let boardHost = defaults.string(forKey: "Meridian.boardHost") ?? Self.defaultBoard
        self.boardHost = boardHost
        let savedPort = defaults.integer(forKey: "Meridian.boardPort")
        let port = (1024...65535).contains(savedPort) ? savedPort : 18000
        preferredBoardPort = port
        // The public build starts offline from any remote SSH target.
        let automatic = baseURL == nil && ((defaults.object(forKey: "Meridian.useBoard") as? Bool) ?? false)
        useBoard = automatic
        let initialURL = automatic ? URL(string: "http://127.0.0.1:\(port)")! :
            ((try? Self.validatedURL(savedURL ?? "")) ?? URL(string: "http://127.0.0.1:8000")!)
        baseURLString = initialURL.absoluteString
        connection = Connection(boardHost: automatic ? boardHost : nil, url: initialURL, token: "", generation: 0)
        notificationsEnabled = defaults.bool(forKey: "AmbientCalendarMac.notificationsEnabled")
        let config = URLSessionConfiguration.ephemeral
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.urlCache = nil
        config.urlCredentialStorage = nil
        config.httpShouldSetCookies = false
        config.timeoutIntervalForRequest = 15
        config.timeoutIntervalForResource = 30
        config.waitsForConnectivity = false
        session = URLSession(configuration: config, delegate: NoRedirectDelegate(), delegateQueue: nil)
        loadDeliveredIDs()
    }

    deinit { pollingTask?.cancel(); session.invalidateAndCancel() }

    func startPolling() {
        guard pollingTask == nil else { return }
        pollingTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.refresh()
                let seconds = self.isConnected ? 2.0 : min(30.0, pow(2.0, Double(min(self.connectionFailures, 5))))
                do { try await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000)) }
                catch { return }
            }
        }
    }

    func stopPolling() {
        modelService.shutdown()
        pollingTask?.cancel()
        pollingTask = nil
        boardSession?.close()
        boardSession = nil
    }

    func selectBoard(host: String, port: UInt16) {
        boardHost = host
        preferredBoardPort = Int(port)
        useBoard = true
    }

    @discardableResult
    func connect(legacyToken: String? = nil) async -> Bool {
        do {
            let automatic = useBoard && legacyToken == nil
            let url = automatic ? URL(string: "http://127.0.0.1:\(preferredBoardPort)")! : try Self.validatedURL(baseURLString)
            let previousService = connectedURLString
            if connection.boardHost != (automatic ? boardHost : nil) { modelService.shutdown() }
            boardSession?.close()
            boardSession = nil
            if automatic { appToken = "" }
            let token = automatic ? "" : (legacyToken ?? appToken).trimmingCharacters(in: .whitespacesAndNewlines)
            connection = Connection(boardHost: automatic ? boardHost : nil, url: url, token: token, generation: connection.generation + 1)
            baseURLString = url.absoluteString
            if legacyToken == nil {
                defaults.set(useBoard, forKey: "Meridian.useBoard")
                defaults.set(url.absoluteString, forKey: baseURLKey)
                if automatic {
                    defaults.set(boardHost, forKey: "Meridian.boardHost")
                    defaults.set(preferredBoardPort, forKey: "Meridian.boardPort")
                }
            }
            isConnected = false
            connectionFailures = 0
            errorMessage = nil
            pendingTranscript = nil
            if previousService != connectedURLString {
                onServiceChange?()
                snapshot = nil
                lastUpdated = nil
                loadDeliveredIDs()
            }
            await refresh()
            return isConnected
        } catch {
            errorMessage = readableError(error)
            return false
        }
    }

    func refresh() async {
        let current = connection
        guard refreshingGeneration != current.generation else { return }
        refreshingGeneration = current.generation
        isRefreshing = true
        defer {
            if refreshingGeneration == current.generation {
                refreshingGeneration = nil
                isRefreshing = false
            }
        }
        do {
            if let host = current.boardHost, boardSession?.endpoint == nil {
                boardSession?.close()
                let tunnel = BoardSession()
                boardSession = tunnel
                try await tunnel.start(target: host, port: current.url.port ?? 18000)
                guard current.generation == connection.generation, boardSession === tunnel, !Task.isCancelled else { return }
            }
            let data = try await request("api/state", connection: current)
            let updated = try CalendarDates.decoder().decode(CalendarSnapshot.self, from: data)
            guard current.generation == connection.generation, !Task.isCancelled else { return }
            snapshot = updated
            modelService.observe(host: current.boardHost, engine: updated.settings.engine,
                                 supported: updated.integration.deepseekReady == true)
            isConnected = true
            lastUpdated = Date()
            connectionFailures = 0
            // Preserve actionable mutation errors until the user dismisses or retries.
            if errorMessage?.hasPrefix("连接失败：") == true { errorMessage = nil }
            await deliverNativeNotifications()
        } catch {
            guard current.generation == connection.generation, !Task.isCancelled else { return }
            isConnected = false
            connectionFailures += 1
            if current.boardHost != nil && (boardSession?.endpoint == nil || error is URLError || (error as? CalendarAPIError)?.statusCode == 401) {
                boardSession?.close()
                boardSession = nil
            }
            errorMessage = "连接失败：" + readableError(error)
        }
    }

    func olderTranscripts(before id: String) async throws -> [CalendarTranscript] {
        let data = try await request("api/transcripts", query: [URLQueryItem(name: "before", value: id)], connection: connection)
        return try CalendarDates.decoder().decode([CalendarTranscript].self, from: data)
    }

    func clearError() { errorMessage = nil }

    func saveMeetingDemo(_ plan: MeetingDemo) async throws -> CalendarItem {
        guard meetingDemo, !Task.isCancelled else { throw CancellationError() }
        if let found = items.first(where: plan.matches) { return found }
        let current = connection
        let data = try await request("api/tools/create_item", method: "POST", body: plan.arguments,
                                     connection: current)
        let result = try CalendarDates.decoder().decode(CalendarItem.self, from: data)
        guard current.generation == connection.generation, plan.matches(result) else {
            throw CalendarAPIError(statusCode: nil, message: "请检查演示日程回执。")
        }
        await refresh()
        return items.first(where: { $0.id == result.id }) ?? result
    }

    @discardableResult
    func createItem(_ draft: ItemDraft) async -> Bool {
        await mutate { current in
            var body = try self.itemFields(draft)
            body["kind"] = draft.kind
            body["source_text"] = "用户在 Mac 客户端创建"
            if draft.hasReminder { body["remind_at"] = CalendarDates.string(draft.remindAt) }
            let query = draft.hasReminder ? [] : [URLQueryItem(name: "default_reminder", value: "false")]
            _ = try await self.request("api/items", method: "POST", body: body, query: query, connection: current)
        }
    }

    @discardableResult
    func createWeeklySeries(_ draft: ItemDraft, weekly: WeeklyDraft) async -> Bool {
        await mutate { current in
            let overrides: [[String: Any]] = weekly.exceptions.map {
                ["week": $0.week, "start_at": CalendarDates.string($0.start), "end_at": CalendarDates.string($0.end)]
            }
            let body: [String: Any] = [
                "title": draft.title, "start_at": CalendarDates.string(draft.startAt),
                "end_at": CalendarDates.string(draft.endAt), "timezone": self.serverTimezone.identifier,
                "weeks": weekly.isOngoing ? NSNull() as Any : weekly.weeks,
                "reminder_minutes_before": draft.hasReminder ? weekly.reminderMinutes as Any : NSNull(),
                "overrides": overrides, "request_id": weekly.requestID.uuidString
            ]
            _ = try await self.request("api/series", method: "POST", body: body, connection: current)
        }
    }

    @discardableResult
    func endSeries(_ item: CalendarItem) async -> Bool {
        guard let id = item.seriesID, let week = item.weekIndex else { return false }
        return await mutate { current in
            _ = try await self.request("api/series/\(id)/end", method: "POST", body: ["from_week": week], connection: current)
        }
    }

    @discardableResult
    func updateItem(_ item: CalendarItem, draft: ItemDraft) async -> Bool {
        await mutate { current in
            guard item.kind == draft.kind else { throw CalendarAPIError(statusCode: nil, message: "已有事项不能改变类型，请另建事项。") }
            var body = try self.itemFields(draft)
            body["expected_version"] = item.version
            if draft.reminderChanged {
                body["remind_at"] = draft.hasReminder ? CalendarDates.string(draft.remindAt) as Any : NSNull()
            }
            _ = try await self.request("api/items/\(item.id)", method: "PATCH", body: body, connection: current)
        }
    }

    @discardableResult
    func cancel(_ item: CalendarItem) async -> Bool { await endItem(item, action: "cancel") }
    @discardableResult
    func complete(_ item: CalendarItem) async -> Bool { await endItem(item, action: "complete") }

    private func endItem(_ item: CalendarItem, action: String) async -> Bool {
        await mutate { current in
            _ = try await self.request("api/items/\(item.id)/\(action)", method: "POST",
                                       body: ["expected_version": item.version], connection: current)
        }
    }

    @discardableResult
    func undo(_ history: CalendarHistory) async -> Bool {
        await mutate { current in
            _ = try await self.request("api/history/\(history.id)/undo", method: "POST", body: [:], connection: current)
        }
    }

    @discardableResult
    func acknowledge(_ notification: CalendarNotification) async -> Bool {
        await mutate { current in
            _ = try await self.request("api/notifications/\(notification.id)/ack", method: "POST", body: [:], connection: current)
            UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: ["ambient-" + notification.id])
        }
    }

    @discardableResult
    func setReminder(_ item: CalendarItem, at date: Date?) async -> Bool {
        await mutate { current in
            _ = try await self.request("api/items/\(item.id)", method: "PATCH", body: [
                "expected_version": item.version,
                "remind_at": date.map { CalendarDates.string($0) as Any } ?? NSNull()
            ], connection: current)
        }
    }

    @discardableResult
    func sendText(_ text: String, mode: String = "ptt") async -> Bool {
        let cleaned = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty, cleaned.count <= 8000, ["passive", "ptt"].contains(mode) else {
            errorMessage = "请输入 1 至 8000 字的内容，并选择有效输入模式。"
            return false
        }
        let pending: PendingTranscript
        if let previous = pendingTranscript, previous.text == cleaned, previous.mode == mode,
           previous.generation == connection.generation {
            pending = previous
        } else {
            pending = PendingTranscript(text: cleaned, mode: mode, key: "mac-text:" + UUID().uuidString,
                                        recordedAt: Date(), generation: connection.generation)
        }
        pendingTranscript = pending
        onLocalInput?(pending.key, nil, mode)
        let succeeded = await mutate { current in
            _ = try await self.request("api/transcripts", method: "POST", body: [
                "text": pending.text, "mode": pending.mode,
                "recorded_at": CalendarDates.string(pending.recordedAt), "idempotency_key": pending.key
            ], connection: current)
        }
        if succeeded { pendingTranscript = nil }
        return succeeded
    }

    @discardableResult
    func retryTranscript(_ transcript: CalendarTranscript) async -> Bool {
        await mutate { current in
            _ = try await self.request("api/transcripts/\(transcript.id)/retry", method: "POST", body: [:], connection: current)
        }
    }

    @discardableResult
    func testReminder() async -> Bool {
        await mutate { current in
            _ = try await self.request("api/demo/reminder", method: "POST", body: [:], connection: current)
        }
    }

    @discardableResult
    func syncCalendar() async -> Bool {
        await mutate { current in
            _ = try await self.request("api/sync", method: "POST", body: [:], connection: current)
        }
    }

    func uploadAudio(_ wav: Data, mode: String, recordedAt: Date, requestID: UUID, language: SpeechLanguage) async throws {
        guard !wav.isEmpty, wav.count <= 1024 * 1024, ["passive", "ptt"].contains(mode) else {
            throw CalendarAPIError(statusCode: 422, message: "录音片段无效或超过 1 MiB。")
        }
        guard snapshot?.audio.languages.contains(language) == true else {
            throw CalendarAPIError(statusCode: nil, message: "当前服务不支持所选转写语言。")
        }
        let current = connection
        let data = try await request("api/audio/upload", method: "POST", rawBody: wav,
                                     contentType: "audio/wav", query: [
                                        URLQueryItem(name: "mode", value: mode),
                                        URLQueryItem(name: "language", value: language.rawValue),
                                        URLQueryItem(name: "recorded_at", value: CalendarDates.string(recordedAt)),
                                        URLQueryItem(name: "request_id", value: requestID.uuidString.lowercased())
                                     ], connection: current, expectedStatus: 202)
        guard let result = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              result["accepted"] as? Bool == true,
              result["request_id"] as? String == requestID.uuidString.lowercased() else {
            throw CalendarAPIError(statusCode: nil, message: "服务未返回可核对的音频接收回执，请用原编号重传。")
        }
        // Accepted means queued; actual ASR completion appears in audioUploads.
    }

    func enableNotifications() async {
        do {
            let center = UNUserNotificationCenter.current()
            center.delegate = notificationPresenter
            let allowed = try await center.requestAuthorization(options: [.alert, .sound])
            notificationsEnabled = allowed
            defaults.set(allowed, forKey: notificationsKey)
            if allowed { await deliverNativeNotifications() }
            else { errorMessage = "通知未获授权，可在系统设置 → 通知中为本应用开启。" }
        } catch { errorMessage = "无法启用通知：" + readableError(error) }
    }

    func disableNotifications() {
        notificationsEnabled = false
        defaults.set(false, forKey: notificationsKey)
    }

    private func mutate(_ operation: (Connection) async throws -> Void) async -> Bool {
        guard !isBusy else { return false }
        isBusy = true
        errorMessage = nil
        let current = connection
        defer { isBusy = false }
        do {
            try await operation(current)
            guard current.generation == connection.generation else {
                errorMessage = "操作期间连接已切换，请到原服务核对执行结果。"
                return false
            }
            await refresh()
            return true
        } catch {
            guard current.generation == connection.generation else { return false }
            let message = readableError(error, mutation: true)
            await refresh()
            errorMessage = message
            return false
        }
    }

    private func itemFields(_ draft: ItemDraft) throws -> [String: Any] {
        let title = draft.title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty, title.count <= 180 else { throw CalendarAPIError(statusCode: nil, message: "事项标题需要 1 至 180 字。") }
        guard ["event", "task"].contains(draft.kind), ["active", "needs_clarification"].contains(draft.status) else {
            throw CalendarAPIError(statusCode: nil, message: "事项类型或状态无效。")
        }
        if draft.status == "active" {
            if draft.kind == "event" && (!draft.hasStart || !draft.hasEnd) {
                throw CalendarAPIError(statusCode: nil, message: "活动需要开始和结束时间；未确定时请选择待明确。")
            }
            if draft.kind == "task" && !draft.hasDue {
                throw CalendarAPIError(statusCode: nil, message: "任务需要截止时间；未确定时请选择待明确。")
            }
        }
        if draft.kind == "event", draft.hasStart, draft.hasEnd, draft.endAt <= draft.startAt {
            throw CalendarAPIError(statusCode: nil, message: "结束时间必须晚于开始时间。")
        }
        var fields: [String: Any] = ["title": title, "status": draft.status]
        if draft.kind == "event" {
            fields["start_at"] = draft.hasStart ? CalendarDates.string(draft.startAt) as Any : NSNull()
            fields["end_at"] = draft.hasEnd ? CalendarDates.string(draft.endAt) as Any : NSNull()
        } else {
            fields["due_at"] = draft.hasDue ? CalendarDates.string(draft.dueAt) as Any : NSNull()
        }
        return fields
    }

    private static func validatedURL(_ raw: String) throws -> URL {
        let clean = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard var parts = URLComponents(string: clean), ["http", "https"].contains(parts.scheme?.lowercased() ?? ""),
              let host = parts.host, !host.isEmpty, parts.user == nil, parts.password == nil,
              parts.query == nil, parts.fragment == nil else {
            throw CalendarAPIError(statusCode: nil, message: "服务地址应为 http://127.0.0.1:8000、http://localhost:18000 或完整 HTTP(S) 地址，不含口令和查询参数。")
        }
        if let port = parts.port, !(1...65535).contains(port) {
            throw CalendarAPIError(statusCode: nil, message: "服务端口必须为 1 至 65535。")
        }
        while parts.path.hasSuffix("/") { parts.path.removeLast() }
        guard let url = parts.url else { throw CalendarAPIError(statusCode: nil, message: "服务地址无效。") }
        return url
    }

    private func request(_ path: String, method: String = "GET", body: [String: Any]? = nil,
                         rawBody: Data? = nil, contentType: String = "application/json",
                         query: [URLQueryItem] = [], connection current: Connection,
                         expectedStatus: Int? = nil) async throws -> Data {
        guard current.generation == connection.generation else { throw CancellationError() }
        let endpoint: URL
        let token: String
        if current.boardHost != nil {
            guard let live = boardSession?.endpoint else {
                throw CalendarAPIError(statusCode: nil, message: "正在建立开发板 SSH 连接。")
            }
            endpoint = live.url
            token = live.token
        } else {
            endpoint = current.url
            token = current.token
        }
        guard var parts = URLComponents(url: endpoint, resolvingAgainstBaseURL: false) else {
            throw CalendarAPIError(statusCode: nil, message: "服务地址无效。")
        }
        parts.path += "/" + path
        if !query.isEmpty { parts.queryItems = query }
        guard let url = parts.url else { throw CalendarAPIError(statusCode: nil, message: "无法构造请求地址。") }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if !token.isEmpty { request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization") }
        if let rawBody {
            request.httpBody = rawBody
            request.setValue(contentType, forHTTPHeaderField: "Content-Type")
        } else if let body {
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, response) = try await session.data(for: request)
        guard let response = response as? HTTPURLResponse else {
            throw CalendarAPIError(statusCode: nil, message: "服务返回了无效响应。")
        }
        guard (200...299).contains(response.statusCode), expectedStatus == nil || response.statusCode == expectedStatus else {
            let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            let detail = object?["detail"] as? String
            var message = detail ?? "服务返回 HTTP \(response.statusCode)。"
            if response.statusCode == 401 {
                message = current.boardHost == nil ? "访问口令不正确或未设置，请检查连接设置。" : "开发板拒绝了当前口令，将通过 SSH 重新读取。"
            }
            if response.statusCode == 409 { message += " 请刷新核对；编辑草稿会保留。" }
            if !token.isEmpty { message = message.replacingOccurrences(of: token, with: "[已隐藏]") }
            throw CalendarAPIError(statusCode: response.statusCode, message: String(message.prefix(1200)))
        }
        return data
    }

    private func readableError(_ error: Error, mutation: Bool = false) -> String {
        if error is DecodingError { return "服务数据格式与客户端不兼容，请核对后端版本。" }
        if let urlError = error as? URLError {
            switch urlError.code {
            case .timedOut, .networkConnectionLost:
                return mutation ? "请求中断，操作可能已被接收；请刷新核对后再重试。" : "服务响应超时或连接中断，将自动重连。"
            case .cannotConnectToHost, .cannotFindHost, .notConnectedToInternet:
                return "无法访问服务，请检查后端、地址或 SSH 隧道。"
            case .cancelled: return "请求已取消。"
            default: return "网络连接失败：" + urlError.localizedDescription
            }
        }
        var message = error.localizedDescription
        if !connection.token.isEmpty { message = message.replacingOccurrences(of: connection.token, with: "[已隐藏]") }
        return message
    }

    private var deliveredIDsKey: String {
        "AmbientCalendarMac.delivered." + Data(connectedURLString.utf8).base64EncodedString()
    }

    private func loadDeliveredIDs() {
        deliveredIDs = defaults.stringArray(forKey: deliveredIDsKey) ?? []
        deliveredIDSet = Set(deliveredIDs)
    }

    private func deliverNativeNotifications() async {
        guard notificationsEnabled, !notificationDeliveryRunning else { return }
        notificationDeliveryRunning = true
        defer { notificationDeliveryRunning = false }
        let current = connection
        let center = UNUserNotificationCenter.current()
        center.delegate = notificationPresenter
        let settings = await center.notificationSettings()
        guard current.generation == connection.generation, notificationsEnabled else { return }
        guard settings.authorizationStatus == .authorized || settings.authorizationStatus == .provisional else {
            notificationsEnabled = false
            defaults.set(false, forKey: notificationsKey)
            return
        }
        let unseen = notifications.filter { !$0.acknowledged && !deliveredIDSet.contains($0.id) }
            .sorted { ($0.createdAt ?? .distantPast) < ($1.createdAt ?? .distantPast) }
        for notification in unseen {
            guard current.generation == connection.generation, notificationsEnabled else { return }
            let content = UNMutableNotificationContent()
            content.title = notification.title
            content.body = notification.message
            content.sound = .default
            do {
                try await center.add(UNNotificationRequest(identifier: "ambient-" + notification.id, content: content, trigger: nil))
                guard current.generation == connection.generation else { return }
                deliveredIDs.append(notification.id)
                if deliveredIDs.count > 500 { deliveredIDs.removeFirst(deliveredIDs.count - 500) }
                deliveredIDSet = Set(deliveredIDs)
                defaults.set(deliveredIDs, forKey: deliveredIDsKey)
            } catch {
                errorMessage = "系统通知发送失败；提醒仍保留在应用内。"
                return
            }
        }
    }
}
