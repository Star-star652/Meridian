import Foundation

enum ObsidianNotesChecks {
    private struct Failure: Error { let message: String }
    private static var count = 0

    private static func check(_ condition: @autoclosure () throws -> Bool, _ message: String) throws {
        guard try condition() else { throw Failure(message: message) }
        count += 1
    }

    private static func item(_ id: String, _ title: String, status: String = "active",
                             start: TimeInterval = 1_800_000_000) -> CalendarItem {
        CalendarItem(id: id, kind: "event", title: title, status: status, version: 1,
                     startAt: Date(timeIntervalSince1970: start), endAt: Date(timeIntervalSince1970: start + 3600),
                     dueAt: nil, remindAt: nil, sourceText: "", syncStatus: "local_only", syncError: nil,
                     googleEventURL: nil, createdAt: nil, updatedAt: nil, seriesID: "周会", weekIndex: 3)
    }

    static func main() throws {
        let files = FileManager.default
        let root = files.temporaryDirectory.appendingPathComponent("meridian-notes-" + UUID().uuidString)
        try files.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? files.removeItem(at: root) }
        let vault = root.appendingPathComponent("课题 + 笔记")
        try files.createDirectory(at: vault, withIntermediateDirectories: false)
        let notes = ObsidianNotes(vault: vault, service: "demo")
        let first = item("week3", "周会/讨论")
        let updated = item("week3", "Lab: \"改期\"\n新行", status: "cancelled", start: 1_800_090_000)
        let otherWeek = item("week4", "周会/讨论")
        try check(try notes.existingNote(for: first) == nil, "lookup on a new vault")
        try check(try notes.refresh(items: [first]).isEmpty, "sync does not create unsolicited notes")
        try check(try files.contentsOfDirectory(atPath: vault.path).isEmpty, "lookup/sync creates no folders")
        let initial = try notes.ensureNote(for: first)
        let repeated = try notes.ensureNote(for: first)
        try check(repeated.standardizedFileURL == initial.standardizedFileURL, "idempotent creation: \(repeated.path) vs \(initial.path)")
        try check(try notes.existingNote(for: otherWeek) == nil, "different week has a distinct identity")
        let foreign = ObsidianNotes(vault: vault, service: "board")
        try check(try foreign.existingNote(for: first) == nil, "services with same item ID isolated")

        let original = try String(contentsOf: initial, encoding: .utf8)
        let body = "\r\n\r\n## 我的记录\r\n- 保留🌙\r\n---\r\n最后一行"
        let properties = "my_property: |\r\n  正文里提到了 Meridian\r\ntags:\r\n  - 研究\r\n"
        let annotation = original.components(separatedBy: "\n---\n")[0].replacingOccurrences(of: "\n", with: "\r\n")
            + "\r\n" + properties + "---" + body
        try annotation.write(to: initial, atomically: true, encoding: .utf8)
        let renamed = initial.deletingLastPathComponent().appendingPathComponent("讨论 + 纪要 & 100%.md")
        try files.moveItem(at: initial, to: renamed)
        try check(try notes.existingNote(for: first)?.standardizedFileURL == renamed.standardizedFileURL, "locates renamed note")
        let mapped = try notes.refresh(items: [updated, otherWeek])
        try check(mapped.mapValues { $0.standardizedFileURL } == [first.id: renamed.standardizedFileURL], "refreshes only existing association")
        let revised = try String(contentsOf: renamed, encoding: .utf8)
        try check(revised.contains(properties + "---" + body), "preserves custom YAML, CRLF, multiline properties, exact body")
        try check(revised.contains("已取消") && revised.contains("Lab:") && revised.contains("meridian_week: 3"), "fields follow reschedule/cancellation")
        let iso = ISO8601DateFormatter().string(from: updated.startAt!)
        try check(revised.contains("meridian_start: " + iso), "authoritative UTC time")
        try check(try notes.ensureNote(for: updated).standardizedFileURL == renamed.standardizedFileURL, "reopen cancellation note without duplicate")
        let link = ObsidianNotes.openURL(for: renamed)
        let components = URLComponents(url: link, resolvingAgainstBaseURL: false)
        try check(link.scheme == "obsidian" && components?.host == "open"
                  && components?.queryItems?.first?.value == renamed.path && link.absoluteString.contains("%2B"), "opens exact renamed note")
        try check(try notes.ensureNote(for: otherWeek) != renamed, "recurring occurrences have separate notes")

        let bytes = Data("自己的文档，请保留".utf8)
        try files.moveItem(at: renamed, to: root.appendingPathComponent("存档.md"))
        try bytes.write(to: initial)
        let replacement = try notes.ensureNote(for: first)
        try check(replacement != initial && (try Data(contentsOf: initial)) == bytes, "preexisting unrelated file preserved")
        let outside = root.appendingPathComponent("outside.md")
        try bytes.write(to: outside)
        try files.removeItem(at: replacement)
        try files.createSymbolicLink(at: replacement, withDestinationURL: outside)
        let another = try notes.ensureNote(for: first)
        try check(another != replacement && (try Data(contentsOf: outside)) == bytes, "skip note symlink")

        let invalidVault = root.appendingPathComponent("bad-vault")
        try files.createDirectory(at: invalidVault, withIntermediateDirectories: false)
        try files.createSymbolicLink(at: invalidVault.appendingPathComponent("Meridian"), withDestinationURL: vault)
        var rejected = false
        do { _ = try ObsidianNotes(vault: invalidVault, service: "demo").ensureNote(for: first) }
        catch { rejected = true }
        try check(rejected, "integration directory symlink rejected")

        print("PASS: \(count) Obsidian note checks in a temporary vault")
    }
}
