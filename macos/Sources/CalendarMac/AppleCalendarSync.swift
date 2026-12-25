import Combine
import Foundation

@MainActor
protocol AppleCalendarProviding {
    func requestAccess() async throws
    func synchronize(_ items: [CalendarItem], service: String) throws
}

extension AppleCalendarProvider: AppleCalendarProviding {}

@MainActor
final class AppleCalendarSync: ObservableObject {
    @Published private(set) var isEnabled: Bool
    @Published private(set) var isWorking = false
    @Published private(set) var statusMessage: String?

    private struct Source: Equatable {
        let service: String
        let items: [CalendarItem]
    }

    private let provider: AppleCalendarProviding
    private let defaults: UserDefaults
    private let enabledKey = "AmbientCalendarMac.appleCalendar.enabled"
    private var latest: Source?
    private var lastSynced: Source?
    private var nextAttempt = Date.distantPast
    private var permissionGeneration = 0

    init(provider: AppleCalendarProviding, defaults: UserDefaults = .standard) {
        self.provider = provider
        self.defaults = defaults
        isEnabled = defaults.bool(forKey: enabledKey)
    }

    func update(items: [CalendarItem]?, service: String) {
        if let latest, latest.service != service {
            nextAttempt = .distantPast
        }
        latest = items.map { Source(service: service, items: $0) }
        syncIfNeeded()
    }

    func enable() async {
        guard !isWorking else { return }
        isWorking = true
        let generation = permissionGeneration
        do {
            try await provider.requestAccess()
            guard generation == permissionGeneration else { return }
            isWorking = false
            isEnabled = true
            defaults.set(true, forKey: enabledKey)
            nextAttempt = .distantPast
            calendarDidChange()
        } catch {
            guard generation == permissionGeneration else { return }
            isWorking = false
            statusMessage = error.localizedDescription
            nextAttempt = .now.addingTimeInterval(60)
        }
    }

    func disable() {
        permissionGeneration += 1
        isEnabled = false
        isWorking = false
        defaults.set(false, forKey: enabledKey)
        lastSynced = nil
        statusMessage = nil
    }

    func retry() async {
        guard isEnabled else { return }
        await enable()
    }

    func calendarDidChange() {
        lastSynced = nil
        syncIfNeeded()
    }

    private func syncIfNeeded() {
        guard isEnabled, !isWorking else { return }
        guard let latest else {
            lastSynced = nil
            statusMessage = "等待连接日程服务。"
            return
        }
        guard latest != lastSynced, Date.now >= nextAttempt else { return }
        do {
            try provider.synchronize(latest.items, service: latest.service)
            lastSynced = latest
            nextAttempt = .distantPast
            statusMessage = nil
        } catch {
            lastSynced = nil
            nextAttempt = .now.addingTimeInterval(60)
            statusMessage = error.localizedDescription
        }
    }
}
