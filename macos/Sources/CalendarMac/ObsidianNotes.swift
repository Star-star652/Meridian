import CryptoKit
import Foundation

struct ObsidianNotes {
    let vault: URL
    let service: String
    private let files = FileManager.default
    private let identityKey = "meridian_id"

    private struct NoteError: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    /// Never substitutes a new vault when a selected drive or folder is unavailable.
    func integrationDirectory() throws -> URL {
        guard try fileType(vault) == .typeDirectory else {
            throw NoteError("所选笔记库不可用，请重新选择原文件夹。")
        }
        let directory = vault.appendingPathComponent("Meridian", isDirectory: true)
        try createDirectory(directory)
        return directory
    }

    static func openURL(for file: URL) -> URL {
        var link = URLComponents()
        link.scheme = "obsidian"
        link.host = "open"
        let unreserved = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~")
        link.percentEncodedQuery = "path=" + (file.path.addingPercentEncoding(withAllowedCharacters: unreserved) ?? "")
        return link.url!
    }

    func existingNote(for item: CalendarItem) throws -> URL? {
        guard let directory = try existingNotesDirectory() else { return nil }
        return try noteIndex(in: directory)[identity(for: item)]
    }

    private func existingNotesDirectory() throws -> URL? {
        guard try fileType(vault) == .typeDirectory else { throw NoteError("所选笔记库不可用。") }
        var directory = vault
        for part in ["Meridian", "笔记"] {
            directory.appendPathComponent(part, isDirectory: true)
            guard let type = try fileType(directory) else { return nil }
            guard type == .typeDirectory else { throw NoteError("「\(part)」必须是普通文件夹。") }
        }
        return directory
    }

    /// Only existing notes are refreshed. A renamed note keeps its identity
    /// anywhere directly inside Meridian/笔记, independent of its filename.
    func refresh(items: [CalendarItem]) throws -> [String: URL] {
        guard let directory = try existingNotesDirectory() else { return [:] }
        let indexed = try noteIndex(in: directory)
        var result: [String: URL] = [:]
        for item in items {
            let key = identity(for: item)
            if let url = indexed[key] {
                try updateNote(at: url, item: item, key: key)
                result[item.id] = url
            }
        }
        return result
    }

    func ensureNote(for item: CalendarItem) throws -> URL {
        let directory = try integrationDirectory().appendingPathComponent("笔记", isDirectory: true)
        try createDirectory(directory)
        let key = identity(for: item)
        if let existing = try noteIndex(in: directory)[key] {
            try updateNote(at: existing, item: item, key: key)
            return existing
        }
        let invalid = CharacterSet(charactersIn: "/\\:*?\"<>|#^[]").union(.controlCharacters)
        let cleaned = item.title.components(separatedBy: invalid).filter { !$0.isEmpty }.joined(separator: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: ".")))
        var title = ""
        for character in cleaned {
            guard title.utf8.count + character.utf8.count <= 120 else { break }
            title.append(character)
        }
        let name = (title.isEmpty ? "事项" : title) + (item.weekIndex.map { " · 第\($0)周" } ?? "")
        let content = try metadata(for: item, key: key).map { "\($0.name): \($0.value)" }.joined(separator: "\n")
        let data = Data("---\n\(content)\n---\n\n".utf8)
        var suffix = 0
        while true {
            let filename = suffix == 0 ? name : "\(name) (\(suffix + 1))"
            let url = directory.appendingPathComponent(filename + ".md")
            if try fileType(url) == nil {
                // Exclusive create also protects a file that appeared after the lookup.
                do {
                    try data.write(to: url, options: .withoutOverwriting)
                    return url
                } catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileWriteFileExistsError {
                    if try fileType(url) == .typeRegular,
                       try NoteHeader(String(contentsOf: url, encoding: .utf8))?.identity == key {
                        try updateNote(at: url, item: item, key: key)
                        return url
                    }
                }
            }
            suffix += 1
        }
    }

    private func identity(for item: CalendarItem) -> String {
        let bytes = service.trimmingCharacters(in: .whitespacesAndNewlines).utf8
        let data = Data(bytes) + Data([0]) + Data(item.id.utf8)
        return SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    private func fileType(_ url: URL) throws -> FileAttributeType? {
        do { return try files.attributesOfItem(atPath: url.path)[.type] as? FileAttributeType }
        catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileReadNoSuchFileError { return nil }
    }

    private func createDirectory(_ directory: URL) throws {
        if try fileType(directory) == nil {
            do { try files.createDirectory(at: directory, withIntermediateDirectories: false) }
            catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileWriteFileExistsError {
                // A parallel operation may have created it; verify the actual entry below.
            }
        }
        guard try fileType(directory) == .typeDirectory else {
            throw NoteError("「\(directory.lastPathComponent)」必须是普通文件夹。")
        }
    }

    private func noteIndex(in directory: URL) throws -> [String: URL] {
        guard try fileType(directory) == .typeDirectory else { throw NoteError("笔记目录不可用。") }
        var notes: [String: URL] = [:]
        for url in try files.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles])
        where url.pathExtension.lowercased() == "md" {
            guard try fileType(url) == .typeRegular else { continue }
            let data = try Data(contentsOf: url)
            guard let text = String(data: data, encoding: .utf8), let key = NoteHeader(text)?.identity else { continue }
            guard notes.updateValue(url, forKey: key) == nil else { throw NoteError("有两篇笔记使用同一 Meridian 标识，请检查「\(url.lastPathComponent)」的副本。") }
        }
        return notes
    }

    private func metadata(for item: CalendarItem, key: String) throws -> [(name: String, value: String)] {
        // JSON double-quoted strings are valid YAML and keep punctuation and
        // newlines inside one scalar instead of introducing new properties.
        func quote(_ value: String) throws -> String { String(decoding: try JSONEncoder().encode(value), as: UTF8.self) }
        var values = [(identityKey, key), ("meridian_title", try quote(item.title)),
                      ("meridian_status", try quote(item.statusLabel))]
        let iso = ISO8601DateFormatter()
        for (name, date) in [("meridian_start", item.startAt), ("meridian_end", item.endAt), ("meridian_due", item.dueAt)] {
            if let date { values.append((name, iso.string(from: date))) }
        }
        if let week = item.weekIndex { values.append(("meridian_week", String(week))) }
        return values
    }

    private func updateNote(at url: URL, item: CalendarItem, key: String) throws {
        let values = try metadata(for: item, key: key)
        let owned: Set<String> = [identityKey, "meridian_title", "meridian_status", "meridian_start", "meridian_end", "meridian_due", "meridian_week"]
        let coordinator = NSFileCoordinator()
        var coordinationError: NSError?
        var result: Result<Void, Error> = .success(())
        coordinator.coordinate(writingItemAt: url, options: [], error: &coordinationError) { target in
            result = Result {
                guard try fileType(target) == .typeRegular else { throw NoteError("笔记位置已变化，请重试。") }
                let original = try String(contentsOf: target, encoding: .utf8)
                guard let header = NoteHeader(original), header.identity == key else {
                    throw NoteError("「\(url.lastPathComponent)」的 Meridian 标识已变化，请检查笔记。")
                }
                let custom = header.lines.filter { !owned.contains(NoteHeader.propertyName($0) ?? "") }
                let lines = values.map { "\($0.name): \($0.value)" } + custom
                let updated = "---" + header.newline + lines.joined(separator: header.newline) + header.suffix
                if original != updated { try Data(updated.utf8).write(to: target, options: .atomic) }
            }
        }
        if let coordinationError { throw coordinationError }
        try result.get()
    }

    private struct NoteHeader {
        let newline: String
        let lines: [String]
        /// Includes the preceding newline, closing delimiter, and exact original body.
        let suffix: String

        init?(_ text: String) {
            let newline = text.hasPrefix("---\r\n") ? "\r\n" : "\n"
            guard text.hasPrefix("---" + newline) else { return nil }
            let opener = text.index(text.startIndex, offsetBy: ("---" + newline).count)
            let delimiter = newline + "---"
            var search = opener
            while let match = text.range(of: delimiter, range: search..<text.endIndex) {
                if match.upperBound == text.endIndex || text[match.upperBound...].hasPrefix(newline) {
                    self.newline = newline
                    self.lines = String(text[opener..<match.lowerBound]).components(separatedBy: newline)
                    self.suffix = String(text[match.lowerBound...])
                    return
                }
                search = match.upperBound
            }
            return nil
        }

        static func propertyName(_ line: String) -> String? {
            guard let colon = line.firstIndex(of: ":") else { return nil }
            return String(line[..<colon])
        }

        var identity: String? {
            let matches = lines.filter { Self.propertyName($0) == "meridian_id" }
            guard matches.count == 1, let colon = matches[0].firstIndex(of: ":") else { return nil }
            let value = matches[0][matches[0].index(after: colon)...].trimmingCharacters(in: .whitespaces)
                .trimmingCharacters(in: CharacterSet(charactersIn: "\"'"))
            return value.count == 64 && value.allSatisfy(\.isHexDigit) ? value : nil
        }
    }
}
