import Foundation

enum ObsidianCalendar {
    static let filename = "日程.ics"
    private static let productID = "PRODID:-//Meridian//Obsidian Calendar//EN"

    static func write(_ data: Data, in directory: URL) throws {
        let file = directory.appendingPathComponent(filename)
        let attributes: [FileAttributeKey: Any]
        do {
            attributes = try FileManager.default.attributesOfItem(atPath: file.path)
        } catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == NSFileReadNoSuchFileError {
            try data.write(to: file, options: .withoutOverwriting)
            return
        }
        let conflict = NSError(domain: "Meridian.Obsidian", code: 1, userInfo: [
            NSLocalizedDescriptionKey: "笔记库内的 Meridian/日程.ics 已被其他文件占用，请先移动该文件。"
        ])
        guard attributes[.type] as? FileAttributeType == .typeRegular else { throw conflict }
        let previous = try Data(contentsOf: file)
        guard previous != data else { return }
        let header = Data(("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + productID + "\r\n").utf8)
        guard previous.starts(with: header) else { throw conflict }
        try data.write(to: file, options: .atomic)
    }

    /// The service already expands weekly events and applies single-week exceptions.
    /// Each occurrence keeps its ID when moved or renamed.
    static func render(items: [CalendarItem], noteURL: (CalendarItem) -> URL?) -> Data {
        let timestamp = DateFormatter()
        timestamp.locale = Locale(identifier: "en_US_POSIX")
        timestamp.calendar = Calendar(identifier: .gregorian)
        timestamp.timeZone = TimeZone(secondsFromGMT: 0)
        timestamp.dateFormat = "yyyyMMdd'T'HHmmss'Z'"

        var lines = ["BEGIN:VCALENDAR", "VERSION:2.0", productID,
                     "CALSCALE:GREGORIAN", "X-WR-CALNAME:Meridian"]
        for item in items.sorted(by: { $0.id < $1.id }) {
            guard item.kind == "event", item.isActive, let start = item.startAt,
                  let end = item.endAt, end > start else { continue }

            let stamp = item.updatedAt ?? item.createdAt ?? start
            lines += ["BEGIN:VEVENT",
                      "UID:\(escapedText(item.id))@meridian.local",
                      "DTSTAMP:\(timestamp.string(from: stamp))",
                      "SEQUENCE:\(max(item.version, 0))",
                      "DTSTART:\(timestamp.string(from: start))",
                      "DTEND:\(timestamp.string(from: end))",
                      "SUMMARY:\(escapedText(item.title))"]
            if let url = noteURL(item) {
                lines.append("URL:\(url.absoluteString)")
                lines.append("DESCRIPTION:活动笔记：\(escapedText(url.absoluteString))")
            }
            lines.append("END:VEVENT")
        }
        lines.append("END:VCALENDAR")

        var content = ""
        for line in lines {
            // Fold at a scalar boundary so every physical line is valid UTF-8.
            var octets = 0
            for scalar in line.unicodeScalars {
                let length = scalar.utf8.count
                if octets + length > 75 {
                    content += "\r\n "
                    octets = 1
                }
                content.unicodeScalars.append(scalar)
                octets += length
            }
            content += "\r\n"
        }
        return Data(content.utf8)
    }

    private static func escapedText(_ value: String) -> String {
        let normalized = value.replacingOccurrences(of: "\r\n", with: "\n")
        var escaped = ""
        for scalar in normalized.unicodeScalars {
            switch scalar {
            case "\n", "\r": escaped += "\\n"
            case "\\", ",", ";":
                escaped += "\\"
                escaped.unicodeScalars.append(scalar)
            case "\t", "\u{20}"..."\u{7e}", "\u{80}"..."\u{10ffff}":
                escaped.unicodeScalars.append(scalar)
            default: break
            }
        }
        return escaped
    }
}
