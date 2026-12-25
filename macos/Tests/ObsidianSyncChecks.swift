import Foundation

@main
enum ObsidianSyncChecks {
    struct Failure: Error, CustomStringConvertible { let description: String }
    static func expect(_ condition: @autoclosure () throws -> Bool, _ message: String) throws {
        if try !condition() { throw Failure(description: message) }
    }

    @MainActor
    static func main() async throws {
        ObsidianCalendarChecks.main()
        try ObsidianNotesChecks.main()
        let fm = FileManager.default
        let vault = fm.temporaryDirectory.appendingPathComponent("Meridian 测试 " + UUID().uuidString)
        try fm.createDirectory(at: vault, withIntermediateDirectories: false)
        defer { try? fm.removeItem(at: vault) }
        let suite = "Meridian.ObsidianChecks." + UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let service = "http://127.0.0.1:18000"
        var linkOpened = false
        let sync = ObsidianSync(defaults: defaults, openURL: { _ in linkOpened = true; return true })
        func meeting(_ date: String, status: String = "active") -> CalendarItem {
            let start = CalendarDates.parse(date)!
            return CalendarItem(id: "week-3", kind: "event", title: "项目组会", status: status, version: 2,
                                startAt: start, endAt: start.addingTimeInterval(3600), dueAt: nil,
                                remindAt: nil, sourceText: "", syncStatus: "local_only", syncError: nil,
                                googleEventURL: nil, createdAt: nil, updatedAt: nil, seriesID: "meeting", weekIndex: 3)
        }
        let original = meeting("2026-12-01T09:00:00+08:00")
        let moved = meeting("2026-12-03T14:00:00+08:00")
        let cancelled = meeting("2026-12-03T14:00:00+08:00", status: "cancelled")
        let ics = vault.appendingPathComponent(sync.calendarRelativePath)
        func contents() throws -> String {
            try String(contentsOf: ics, encoding: .utf8).replacingOccurrences(of: "\r\n ", with: "")
        }

        try sync.selectVault(vault)
        await sync.waitForPublication()
        try expect(!fm.fileExists(atPath: ics.path), "no feed published before a connected snapshot")
        sync.update(items: [original], service: service)
        await sync.waitForPublication()
        try expect(try contents().contains("BEGIN:VEVENT") && !sync.hasNote(for: original), "feed first, notes on demand: " + sync.statusText)
        sync.createNote(for: original)
        await sync.waitForPublication()
        let notes = ObsidianNotes(vault: vault, service: service)
        guard let note = try notes.existingNote(for: original) else { throw Failure(description: sync.statusText) }
        let link = ObsidianNotes.openURL(for: note).absoluteString
        try expect(try contents().contains("URL:" + link) && sync.hasNote(for: original), "note creation updates feed link: " + sync.statusText)
        let body = "\n## 讨论记录\n保留手写的内容。\n"
        let written = try String(contentsOf: note, encoding: .utf8) + body
        try written.write(to: note, atomically: true, encoding: .utf8)
        sync.update(items: [moved], service: service)
        await sync.waitForPublication()
        try expect(try contents().contains("DTSTART:20261203T060000Z") && contents().contains(link), "reschedule retains note")
        try expect(try String(contentsOf: note, encoding: .utf8).hasSuffix(body), "rescheduled note preserves body")
        let previous = try contents()
        sync.update(items: nil, service: service)
        await sync.waitForPublication()
        try expect(try contents() == previous, "disconnect preserves feed")
        sync.setEnabled(false)
        sync.update(items: [cancelled], service: service)
        await sync.waitForPublication()
        try expect(try contents() == previous, "pause preserves feed")
        sync.setEnabled(true)
        await sync.waitForPublication()
        let archived = try String(contentsOf: note, encoding: .utf8)
        try expect(try !contents().contains("BEGIN:VEVENT") && archived.hasSuffix(body) && archived.contains("已取消"), "cancel preserves annotated note")
        try expect(!linkOpened, "publishing and creating notes never launch Obsidian")
        let restored = ObsidianSync(defaults: defaults)
        try expect(restored.isEnabled && restored.vaultName == vault.lastPathComponent, "remembers selected vault")

        let dir = ics.deletingLastPathComponent()
        let emptyCalendar = ObsidianCalendar.render(items: []) { _ in nil }
        try fm.removeItem(at: ics)
        let foreign = Data("unrelated calendar".utf8)
        try foreign.write(to: ics)
        do { try ObsidianCalendar.write(emptyCalendar, in: dir); throw Failure(description: "overwrote a foreign file") }
        catch is Failure { throw Failure(description: "foreign-file protection failed") } catch {}
        try expect(try Data(contentsOf: ics) == foreign, "retains unrelated file")
        try fm.removeItem(at: ics)
        let outside = vault.appendingPathComponent("unrelated.ics")
        try fm.createSymbolicLink(at: ics, withDestinationURL: outside)
        do { try ObsidianCalendar.write(emptyCalendar, in: dir); throw Failure(description: "accepted a dangling link") }
        catch is Failure { throw Failure(description: "symlink protection failed") } catch {}
        try expect(!fm.fileExists(atPath: outside.path), "never follows a dangling link")
        print("PASS: Obsidian end-to-end calendar and note publishing, bookmark, pause, offline and file ownership")
    }
}
