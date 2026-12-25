import Foundation
import Darwin

// Compiled with the actual product sources by ../check.sh. Only pure date and
// wheel calculations run: no app launch, CalendarStore instance or permissions.
@main
struct AgendaClockChecks {
    private struct Failure: Error { let message: String }
    private static var passed = 0

    static func main() {
        do {
            try checkAgenda()
            try checkLocalClock()
            try checkWheelBounds()
            print("PASS: \(passed) agenda, local-clock and wheel-boundary checks")
        } catch {
            let message = (error as? Failure)?.message ?? String(describing: error)
            FileHandle.standardError.write(Data("FAIL: \(message)\n".utf8))
            exit(EXIT_FAILURE)
        }
    }

    private static func check(_ condition: @autoclosure () -> Bool, _ message: String) throws {
        guard condition() else { throw Failure(message: message) }
        passed += 1
    }

    private static func date(_ text: String) -> Date { CalendarDates.parse(text)! }
    private static func zone(_ identifier: String) -> TimeZone { TimeZone(identifier: identifier)! }
    private static func item(_ id: String, kind: String = "event", status: String = "active",
                             start: String? = nil, end: String? = nil, due: String? = nil) -> CalendarItem {
        CalendarItem(id: id, kind: kind, title: id, status: status, version: 1,
            startAt: start.map(date), endAt: end.map(date), dueAt: due.map(date), remindAt: nil,
            sourceText: "", syncStatus: "local_only", syncError: nil,
            googleEventURL: nil, createdAt: nil, updatedAt: nil)
    }

    private static func checkAgenda() throws {
        let cn = AgendaDateLogic(timeZone: zone("Asia/Shanghai"))
        let ny = AgendaDateLogic(timeZone: zone("America/New_York"))
        let today = date("2026-11-18T12:00:00+08:00")
        let overnight = item("overnight", start: "2026-11-17T23:30:00+08:00", end: "2026-11-18T01:00:00+08:00")
        try check(cn.occurs(overnight, on: today) && cn.occurs(overnight, on: date("2026-11-17T12:00:00+08:00")),
                  "overnight activity appears on both intersected days")
        let midnight = item("midnight", start: "2026-11-17T23:30:00+08:00", end: "2026-11-18T00:00:00+08:00")
        try check(!cn.occurs(midnight, on: today), "midnight end excludes the following day")
        let deadline = item("deadline", kind: "task", due: "2026-11-19T00:00:00+08:00")
        try check(!cn.occurs(deadline, on: today) && cn.occurs(deadline, on: date("2026-11-19T12:00:00+08:00")),
                  "midnight deadline belongs only to its due date")
        let eastern = item("zone", kind: "task", due: "2026-11-18T00:30:00+08:00")
        try check(cn.occurs(eastern, on: today) && !ny.occurs(eastern, on: date("2026-11-18T12:00:00-05:00")),
                  "date classification uses the backend timezone")
        let tasks = [item("old", kind: "task", due: "2026-11-17T12:00:00+08:00"),
                     item("done", kind: "task", status: "completed", due: "2026-11-17T12:00:00+08:00"),
                     item("cancelled", kind: "task", status: "cancelled", due: "2026-11-17T12:00:00+08:00"),
                     item("today", kind: "task", due: "2026-11-18T08:00:00+08:00"), item("unknown", kind: "task")]
        try check(cn.overdueTasks(before: today, from: tasks).map(\.id) == ["old"],
                  "overdue tasks exclude finished, cancelled, undated and today's entries")
        try check(!cn.occurs(item("undated"), on: today), "undated activity has no invented date")

        let december = date("2026-12-31T12:00:00+08:00")
        try check(cn.adjacentMonth(to: december, offset: 1) == date("2027-01-01T00:00:00+08:00"),
                  "next month crosses the year without carrying day 31")
        try check(cn.adjacentMonth(to: date("2027-01-31T12:00:00+08:00"), offset: -1) == date("2026-12-01T00:00:00+08:00"),
                  "previous month crosses the year")
        try check(cn.selectedDate(inMonth: date("2026-02-01T00:00:00+08:00"), preferredDay: 31) == date("2026-02-28T00:00:00+08:00"),
                  "selection clamps to the shorter destination month")
        try check(cn.selectedDate(inMonth: date("2024-02-01T00:00:00+08:00"), preferredDay: 31) == date("2024-02-29T00:00:00+08:00"),
                  "leap February keeps its 29th day")
        let august = date("2021-08-15T12:00:00+08:00")
        let grid = cn.monthDays(containing: august)
        try check(grid.count == 42 && grid.first == date("2021-07-26T00:00:00+08:00") &&
                  grid.filter { cn.calendar.isDate($0, equalTo: august, toGranularity: .month) }.count == 31,
                  "Monday-first grid covers a 31-day month beginning Sunday")
        try check(ny.dayInterval(containing: date("2026-03-08T12:00:00-04:00")).duration == 23 * 3600 &&
                  ny.dayInterval(containing: date("2026-11-01T12:00:00-05:00")).duration == 25 * 3600,
                  "DST day boundaries use 23 and 25 hours")
        let springGrid = ny.monthDays(containing: date("2026-03-15T12:00:00-04:00"))
        try check(Set(springGrid).count == 42 && springGrid.allSatisfy { ny.calendar.component(.hour, from: $0) == 0 },
                  "calendar cells stay at local midnight across DST")
        let brazil = AgendaDateLogic(timeZone: zone("America/Sao_Paulo"))
        let gapDay = date("2018-11-04T12:00:00-02:00")
        try check(brazil.dayInterval(containing: gapDay).end == date("2018-11-05T00:00:00-02:00") &&
                  !brazil.occurs(item("next", kind: "task", due: "2018-11-05T00:15:00-02:00"), on: gapDay),
                  "missing midnight does not extend the day into tomorrow")
    }

    private static func clock(_ hour: Int, _ minute: Int, on input: String, zone identifier: String) -> Date? {
        LocalClockSelection.applying(hour: hour, minute: minute, to: date(input), timeZone: zone(identifier))
    }

    private static func checkLocalClock() throws {
        try check(clock(0, 5, on: "2026-11-18T14:20:19+08:00", zone: "Asia/Shanghai") == date("2026-11-18T00:05:00+08:00"),
                  "hour/minute edit preserves the local selected date and clears seconds")
        try check(clock(23, 59, on: "2026-11-18T00:00:00+08:00", zone: "Asia/Shanghai") == date("2026-11-18T23:59:00+08:00"),
                  "23:59 stays on the selected day")
        try check(clock(24, 0, on: "2026-11-18T00:00:00Z", zone: "UTC") == nil &&
                  clock(1, 60, on: "2026-11-18T00:00:00Z", zone: "UTC") == nil,
                  "invalid clock components are rejected")
        try check(clock(2, 30, on: "2026-03-08T00:00:00-05:00", zone: "America/New_York") == nil,
                  "missing spring-DST time is rejected instead of shifted")
        try check(clock(3, 30, on: "2026-03-08T00:00:00-05:00", zone: "America/New_York") == date("2026-03-08T03:30:00-04:00"),
                  "valid time after the spring gap stays on the same day")
        for offset in ["-04:00", "-05:00"] {
            try check(clock(1, 50, on: "2026-11-01T01:40:00" + offset, zone: "America/New_York") == date("2026-11-01T01:50:00" + offset),
                      "repeated hour preserves original UTC offset \(offset)")
        }
        try check(clock(2, 15, on: "2026-10-04T00:30:00+10:30", zone: "Australia/Lord_Howe") == nil &&
                  clock(2, 30, on: "2026-10-04T00:30:00+10:30", zone: "Australia/Lord_Howe") == date("2026-10-04T02:30:00+11:00"),
                  "half-hour DST gap is handled without assuming a one-hour shift")
        try check(clock(0, 15, on: "2018-11-04T01:00:00-02:00", zone: "America/Sao_Paulo") == nil,
                  "missing midnight cannot silently select tomorrow's 00:15")
    }

    private static func checkWheelBounds() throws {
        try check(LocalClockSelection.index(atScrollOffset: 13, rowHeight: 28, count: 24) == 0 &&
                  LocalClockSelection.index(atScrollOffset: 15, rowHeight: 28, count: 24) == 1,
                  "scroll offset snaps to the nearest row")
        try check(LocalClockSelection.index(atScrollOffset: -100, rowHeight: 28, count: 24) == 0 &&
                  LocalClockSelection.index(atScrollOffset: 9999, rowHeight: 28, count: 60) == 59,
                  "scrolling clamps to the first and last row")
        try check(LocalClockSelection.index(atScrollOffset: .infinity, rowHeight: 28, count: 24) == 0,
                  "nonfinite scroll offset is handled safely")
        try check(LocalClockSelection.moved(23, by: 1, count: 24) == 23 &&
                  LocalClockSelection.moved(0, by: -1, count: 60) == 0,
                  "keyboard and accessibility steps do not wrap the day")
        try check(LocalClockSelection.moved(58, by: 5, count: 60) == 59,
                  "page-sized step clamps to minute 59")
    }
}
