import Foundation
import EventKit
import CryptoKit

private enum AppleProjectionError: LocalizedError {
    case message(String)
    var errorDescription: String? {
        switch self { case .message(let message): return message }
    }
}

/// Optional, one-way projection into a calendar this installation created.
/// A missing backend item never authorizes deleting an Apple Calendar event.
@MainActor
final class AppleCalendarProvider {
    private struct EventRecord: Codable, Equatable {
        var marker: String
        var calendarIdentifier: String
        var eventIdentifier: String?
        var calendarItemIdentifier: String?
        var externalIdentifier: String?
        var start: Date
        var end: Date
        var pendingStart: Date?
        var pendingEnd: Date?
    }

    private struct Registry: Codable, Equatable {
        var owner: String
        var calendarIdentifier: String?
        var events: [String: EventRecord]
    }

    private let defaults: UserDefaults
    private let calendarTitle = "Meridian"
    private let legacyCalendarTitles: Set<String> = ["课程助手", "时笺", "dayleaf"]
    private let defaultEventNotes = "由 Meridian 同步。"
    private let legacyEventNotes: Set<String> = ["由课程助手同步。", "由时笺同步。", "由 dayleaf 同步。"]
    // Branding changes must not change ownership, mappings or event markers.
    private let registryKey = "AmbientCalendarMac.appleProjection.v1"
    private var registry: Registry
    // Do not create EventKit machinery merely because the application starts.
    private var eventStore: EKEventStore?

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        if let data = defaults.data(forKey: "AmbientCalendarMac.appleProjection.v1"),
           let saved = try? JSONDecoder().decode(Registry.self, from: data),
           UUID(uuidString: saved.owner) != nil {
            registry = saved
        } else {
            registry = Registry(owner: UUID().uuidString.lowercased(), calendarIdentifier: nil, events: [:])
        }
    }

    /// Called only from the user's explicit enable action.
    func requestAccess() async throws {
        if hasFullAccess { return }
        let store = storeAfterOptIn()
        let granted: Bool
        if #available(macOS 14.0, *) {
            granted = try await withCheckedThrowingContinuation { continuation in
                store.requestFullAccessToEvents { allowed, error in
                    if let error { continuation.resume(throwing: error) }
                    else { continuation.resume(returning: allowed) }
                }
            }
        } else {
            granted = try await withCheckedThrowingContinuation { continuation in
                store.requestAccess(to: .event) { allowed, error in
                    if let error { continuation.resume(throwing: error) }
                    else { continuation.resume(returning: allowed) }
                }
            }
        }
        guard granted, hasFullAccess else {
            throw AppleProjectionError.message("未获得日历完整访问权限。可在系统设置 → 隐私与安全性 → 日历中开启。")
        }
    }

    /// Only supplied IDs and their explicit states are considered. Partial or
    /// empty snapshots do not delete missing entries, even after a reconnect.
    func synchronize(_ items: [CalendarItem], service: String) throws {
        guard hasFullAccess else {
            throw AppleProjectionError.message("苹果日历权限尚未开启或已被撤销，请重新开启日历同步。")
        }
        let serviceID = service.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !serviceID.isEmpty else { throw AppleProjectionError.message("缺少后端服务标识，未写入苹果日历。") }
        var seenIDs = Set<String>()
        for item in items {
            guard !item.id.isEmpty, seenIDs.insert(item.id).inserted else {
                throw AppleProjectionError.message("后端事项列表包含空编号或重复编号，本次未同步。")
            }
        }
        let events = items.filter { $0.kind == "event" }
        let store = storeAfterOptIn()
        let serviceHash = SHA256.hash(data: Data(serviceID.utf8)).map { String(format: "%02x", $0) }.joined()
        // The user has opted in: create the dedicated calendar even for an empty
        // successful snapshot so its destination is visible in the system app.
        let calendar = try ownedCalendar(in: store)

        var failures: [String] = []
        for item in events {
            do {
                try synchronizeItem(item, serviceHash: serviceHash, calendar: calendar, store: store)
            } catch {
                failures.append(String(item.title.prefix(60)) + "：" + error.localizedDescription)
            }
        }
        if !failures.isEmpty {
            let detail = failures.prefix(5).joined(separator: "\n")
            throw AppleProjectionError.message("有 \(failures.count) 项未完成苹果日历同步，其他可同步事项已继续处理。\n" + detail)
        }
    }

    private func synchronizeItem(_ item: CalendarItem, serviceHash: String,
                                 calendar: EKCalendar, store: EKEventStore) throws {
        guard item.kind == "event", ["active", "completed", "cancelled", "needs_clarification"].contains(item.status) else { return }
        if item.status == "active" {
            guard let start = item.startAt, let end = item.endAt, end > start, !item.title.isEmpty else {
                throw AppleProjectionError.message("活动时间或标题不完整，请先在助手中更正。")
            }
        }
        let key = serviceHash + ":" + item.id
        let marker = try markerURL(serviceHash: serviceHash, itemID: item.id)
        let previous = registry.events[key]
        let matches = try matchingEvents(for: item, marker: marker, previous: previous, calendar: calendar, store: store)
        if ["completed", "cancelled", "needs_clarification"].contains(item.status) {
            for event in matches {
                try requireSimpleOwnedEvent(event, marker: marker, calendar: calendar)
                try store.remove(event, span: .thisEvent, commit: true)
            }
            if registry.events.removeValue(forKey: key) != nil { try persist() }
            return
        }
        guard item.status == "active", let rawStart = item.startAt, let rawEnd = item.endAt else { return }
        // EventKit may discard fractional seconds. Use the same precision
        // for comparison, writes and receipts, and retain a positive span.
        let start = Date(timeIntervalSince1970: floor(rawStart.timeIntervalSince1970))
        let end = Date(timeIntervalSince1970: max(floor(rawEnd.timeIntervalSince1970), start.timeIntervalSince1970 + 1))
        let existing = matches.first(where: { $0.eventIdentifier == previous?.eventIdentifier }) ?? matches.first
        let event = existing ?? EKEvent(eventStore: store)
        if existing != nil { try requireSimpleOwnedEvent(event, marker: marker, calendar: calendar) }

        // Save the intended search window before EventKit writes. If a save
        // succeeds but the process exits before recording its new identifiers,
        // a retry can find the marker in this window instead of duplicating it.
        var receipt = previous ?? EventRecord(marker: marker.absoluteString,
            calendarIdentifier: calendar.calendarIdentifier, start: start, end: end)
        receipt.marker = marker.absoluteString
        receipt.calendarIdentifier = calendar.calendarIdentifier
        receipt.pendingStart = start
        receipt.pendingEnd = end

        let migratesDefaultNotes = existing != nil && legacyEventNotes.contains(event.notes ?? "")
        let needsWrite = existing == nil || event.title != item.title || !sameSecond(event.startDate, start) || !sameSecond(event.endDate, end) || event.isAllDay || migratesDefaultNotes
        if needsWrite {
            registry.events[key] = receipt
            try persist()
            event.calendar = calendar
            event.title = item.title
            event.startDate = start
            event.endDate = end
            event.isAllDay = false
            event.url = marker
            let previousNotes = event.notes
            if existing == nil || migratesDefaultNotes { event.notes = defaultEventNotes }
            if existing == nil {
                event.alarms = nil
            }
            do {
                try store.save(event, span: .thisEvent, commit: true)
            } catch {
                if migratesDefaultNotes { event.notes = previousNotes }
                throw error
            }
        }
        let saved = EventRecord(marker: marker.absoluteString, calendarIdentifier: calendar.calendarIdentifier,
            eventIdentifier: nonempty(event.eventIdentifier), calendarItemIdentifier: nonempty(event.calendarItemIdentifier),
            externalIdentifier: nonempty(event.calendarItemExternalIdentifier), start: start, end: end)
        if registry.events[key] != saved {
            registry.events[key] = saved
            try persist()
        }
        // Every duplicate considered here has our exact ownership marker and
        // is still inside our exact owned calendar. Never match by title.
        for duplicate in matches where duplicate.eventIdentifier != event.eventIdentifier {
            try requireSimpleOwnedEvent(duplicate, marker: marker, calendar: calendar)
            try store.remove(duplicate, span: .thisEvent, commit: true)
        }
    }

    private var hasFullAccess: Bool {
        let status = EKEventStore.authorizationStatus(for: .event)
        if #available(macOS 14.0, *) { return status == .fullAccess }
        return status == .authorized
    }

    private func storeAfterOptIn() -> EKEventStore {
        if let eventStore { return eventStore }
        let store = EKEventStore()
        eventStore = store
        return store
    }

    private func persist() throws {
        defaults.set(try JSONEncoder().encode(registry), forKey: registryKey)
    }

    private func ownedCalendar(in store: EKEventStore) throws -> EKCalendar {
        if let identifier = registry.calendarIdentifier, let calendar = store.calendar(withIdentifier: identifier) {
            guard calendar.allowsContentModifications else {
                throw AppleProjectionError.message("Meridian 专用日历目前不可写，已保留其现有内容。请在系统日历检查账户权限。")
            }
            // Only a persisted owned identifier can authorize a rename, and an
            // exact old default distinguishes it from a user's custom title.
            if legacyCalendarTitles.contains(calendar.title) {
                let previousTitle = calendar.title
                calendar.title = calendarTitle
                do {
                    try store.saveCalendar(calendar, commit: true)
                } catch {
                    calendar.title = previousTitle
                    throw error
                }
            }
            return calendar
        }
        // Persist the installation identity before making any external change.
        try persist()
        var sources: [EKSource] = []
        if let local = store.sources.first(where: { $0.sourceType == .local }) { sources.append(local) }
        if let defaultCalendar = store.defaultCalendarForNewEvents, defaultCalendar.allowsContentModifications,
           let defaultSource = defaultCalendar.source,
           !sources.contains(where: { $0.sourceIdentifier == defaultSource.sourceIdentifier }) {
            sources.append(defaultSource)
        }
        guard !sources.isEmpty else {
            throw AppleProjectionError.message("没有可写的本机来源或系统默认日历来源，无法创建「Meridian」专用日历。请先在系统日历启用可写账户。")
        }
        var lastError: Error?
        for source in sources {
            let calendar = EKCalendar(for: .event, eventStore: store)
            calendar.title = calendarTitle
            calendar.source = source
            do {
                try store.saveCalendar(calendar, commit: true)
                registry.calendarIdentifier = calendar.calendarIdentifier
                try persist()
                return calendar
            } catch { lastError = error }
        }
        throw AppleProjectionError.message("无法在本机或系统默认来源创建专用日历，未使用任何已有日历。" + (lastError.map { " " + $0.localizedDescription } ?? ""))
    }

    private func markerURL(serviceHash: String, itemID: String) throws -> URL {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-_")
        guard let component = itemID.addingPercentEncoding(withAllowedCharacters: allowed),
              let url = URL(string: "ambient-course://projection/\(registry.owner)/\(serviceHash)/\(component)") else {
            throw AppleProjectionError.message("事项编号无法用于安全同步，未写入该事项。")
        }
        return url
    }

    private func matchingEvents(for item: CalendarItem, marker: URL, previous: EventRecord?,
                                calendar: EKCalendar, store: EKEventStore) throws -> [EKEvent] {
        var results: [String: EKEvent] = [:]
        func appendOwned(_ event: EKEvent?) {
            guard let event, event.calendar.calendarIdentifier == calendar.calendarIdentifier, event.url == marker else { return }
            let id = nonempty(event.eventIdentifier) ?? event.calendarItemIdentifier
            results[id] = event
        }
        var directlyMapped: EKEvent?
        if let identifier = previous?.eventIdentifier { directlyMapped = store.event(withIdentifier: identifier) }
        if directlyMapped == nil, let identifier = previous?.calendarItemIdentifier {
            directlyMapped = store.calendarItem(withIdentifier: identifier) as? EKEvent
        }
        if let event = directlyMapped, previous?.calendarIdentifier == calendar.calendarIdentifier {
            guard event.calendar.calendarIdentifier == calendar.calendarIdentifier, event.url == marker else {
                throw AppleProjectionError.message("一条受管活动被移到其他日历或修改了同步标记，已保留原条目并暂停该次同步。请先在系统日历核对。")
            }
        }
        appendOwned(directlyMapped)
        if let external = previous?.externalIdentifier {
            for item in store.calendarItems(withExternalIdentifier: external) { appendOwned(item as? EKEvent) }
        }
        var starts: [Date] = []
        if let date = item.startAt { starts.append(date) }
        if let previous {
            starts.append(previous.start)
            if let date = previous.pendingStart { starts.append(date) }
        }
        // EventKit bounds event predicates to a finite interval. Query narrow,
        // known current/previous windows rather than pretending an unbounded
        // calendar query is a complete account snapshot.
        for start in Set(starts) {
            let predicate = store.predicateForEvents(withStart: start.addingTimeInterval(-86400),
                                                     end: start.addingTimeInterval(86400), calendars: [calendar])
            for event in store.events(matching: predicate) { appendOwned(event) }
        }
        return results.values.sorted { ($0.eventIdentifier ?? $0.calendarItemIdentifier) < ($1.eventIdentifier ?? $1.calendarItemIdentifier) }
    }

    private func requireSimpleOwnedEvent(_ event: EKEvent, marker: URL, calendar: EKCalendar) throws {
        guard event.calendar.calendarIdentifier == calendar.calendarIdentifier, event.url == marker else {
            throw AppleProjectionError.message("活动所有权无法确认，已保留该日历条目。")
        }
        guard !event.hasRecurrenceRules else {
            throw AppleProjectionError.message("一条受管活动被改成了重复活动。为保留整个系列，本次未修改或删除它，请先在系统日历核对。")
        }
    }

    private func nonempty(_ value: String?) -> String? {
        guard let value, !value.isEmpty else { return nil }
        return value
    }

    private func sameSecond(_ lhs: Date?, _ rhs: Date) -> Bool {
        guard let lhs else { return false }
        return floor(lhs.timeIntervalSince1970) == floor(rhs.timeIntervalSince1970)
    }
}
