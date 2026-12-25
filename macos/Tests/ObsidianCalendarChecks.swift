import Foundation

struct ObsidianCalendarChecks {
    private static func item(_ id: String, title: String, start: Date?, status: String = "active",
                             kind: String = "event", version: Int = 1) -> CalendarItem {
        CalendarItem(id: id, kind: kind, title: title, status: status, version: version,
                     startAt: start, endAt: start?.addingTimeInterval(3600), dueAt: start,
                     remindAt: nil, sourceText: "private original input", syncStatus: "local_only",
                     syncError: "", googleEventURL: nil, createdAt: nil, updatedAt: nil,
                     seriesID: "weekly", weekIndex: id == "w1" ? 1 : 2)
    }

    static func main() {
        let time = CalendarDates.parse("2026-11-24T09:00:00+08:00")!
        let original = item("w1", title: "组会", start: time)
        let title = String(repeating: "实验📅", count: 18) + "\\,;\r\n下一行\u{07}"
        let shifted = item("w1", title: title, start: time.addingTimeInterval(2 * 86400), version: 2)
        let next = item("w2", title: "组会", start: time.addingTimeInterval(7 * 86400))
        let ignored = [item("cancelled", title: "取消", start: time, status: "cancelled"),
                       item("pending", title: "待明确", start: time, status: "needs_clarification"),
                       item("done", title: "已完成", start: time, status: "completed"),
                       item("deadline", title: "截止任务", start: time, kind: "task"),
                       item("undated", title: "待定", start: nil)]
        let link = URL(string: "obsidian://open?vault=Demo&file=Meridian%2F%E7%BB%84%E4%BC%9A.md")!
        func render(_ items: [CalendarItem]) -> String {
            String(decoding: ObsidianCalendar.render(items: items) { $0.id == "w1" ? link : nil }, as: UTF8.self)
        }

        let exported = render([next, shifted] + ignored)
        let lines = exported.components(separatedBy: "\r\n")
        precondition(lines.allSatisfy { $0.utf8.count <= 75 })
        precondition(lines.contains(where: { $0.hasPrefix(" ") }))
        precondition(exported.hasSuffix("END:VCALENDAR\r\n"))
        let unfolded = exported.replacingOccurrences(of: "\r\n ", with: "")
        precondition(unfolded.components(separatedBy: "BEGIN:VEVENT").count == 3)
        precondition(unfolded.contains("DTSTART:20261126T010000Z\r\nDTEND:20261126T020000Z"))
        precondition(unfolded.contains("DTSTART:20261201T010000Z"))
        precondition(unfolded.contains("SEQUENCE:2\r\n"))
        precondition(unfolded.contains(String(repeating: "实验📅", count: 18) + "\\\\\\,\\;\\n下一行\r\n"))
        precondition(!unfolded.contains("\u{07}") && !unfolded.contains("private original input"))
        precondition(unfolded.contains("URL:\(link.absoluteString)\r\n"))
        precondition(unfolded.contains("DESCRIPTION:活动笔记：\(link.absoluteString)\r\n"))
        precondition(unfolded.components(separatedBy: "URL:").count == 2)
        precondition(exported == render([shifted, next]))
        let uid = "UID:w1@meridian.local\r\n"
        precondition(render([original]).contains(uid) && unfolded.contains(uid))
        precondition(!render(ignored).contains("BEGIN:VEVENT"))
        print("PASS: Obsidian ICS encoding, UTC times, instance identity, statuses and note links")
    }
}
