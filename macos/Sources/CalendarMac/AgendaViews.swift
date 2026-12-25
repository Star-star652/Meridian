import SwiftUI

// MARK: - Date calculations

/// Every boundary is a calendar boundary in the backend's timezone. Intervals
/// are half-open, so an event ending at midnight is not shown on the next day.
struct AgendaDateLogic {
    let timeZone: TimeZone

    var calendar: Calendar {
        var value = Calendar(identifier: .gregorian)
        value.locale = Locale(identifier: "zh_CN")
        value.timeZone = timeZone
        value.firstWeekday = 2
        return value
    }

    func dayInterval(containing date: Date) -> DateInterval {
        calendar.dateInterval(of: .day, for: date) ?? DateInterval(start: calendar.startOfDay(for: date), duration: 0)
    }

    func monthStart(containing date: Date) -> Date {
        calendar.dateInterval(of: .month, for: date)?.start ?? calendar.startOfDay(for: date)
    }

    func adjacentMonth(to date: Date, offset: Int) -> Date {
        monthStart(containing: calendar.date(byAdding: .month, value: offset, to: monthStart(containing: date)) ?? date)
    }

    func selectedDate(inMonth month: Date, preferredDay: Int) -> Date {
        let start = monthStart(containing: month)
        let count = calendar.range(of: .day, in: .month, for: start)?.count ?? 1
        return calendar.startOfDay(for: calendar.date(byAdding: .day, value: min(max(preferredDay, 1), count) - 1, to: start) ?? start)
    }

    func monthDays(containing date: Date) -> [Date] {
        let start = monthStart(containing: date)
        let offset = (calendar.component(.weekday, from: start) - calendar.firstWeekday + 7) % 7
        guard let first = calendar.date(byAdding: .day, value: -offset, to: start) else { return [] }
        // Six stable rows cover every Gregorian month, including 31-day months
        // starting on Sunday. Adjacent-month dates remain selectable.
        return (0..<42).compactMap { calendar.date(byAdding: .day, value: $0, to: first).map { calendar.startOfDay(for: $0) } }
    }

    func occurs(_ item: CalendarItem, on day: Date) -> Bool {
        guard ["active", "needs_clarification", "completed"].contains(item.status) else { return false }
        let interval = dayInterval(containing: day)
        if item.targetDate == nil, let known = item.knownDay(in: timeZone) {
            return interval.start <= known && known < interval.end
        }
        if item.kind == "task" {
            guard let due = item.dueAt else { return false }
            return due >= interval.start && due < interval.end
        }
        guard item.kind == "event", let start = item.startAt else { return false }
        if let end = item.endAt, end > start {
            return start < interval.end && end > interval.start
        }
        return start >= interval.start && start < interval.end
    }

    func items(on day: Date, from items: [CalendarItem]) -> [CalendarItem] {
        let start = dayInterval(containing: day).start
        return items.filter { occurs($0, on: day) }.sorted {
            let lhs = max($0.targetDate ?? .distantFuture, start)
            let rhs = max($1.targetDate ?? .distantFuture, start)
            if lhs != rhs { return lhs < rhs }
            if $0.kind != $1.kind { return $0.kind == "event" }
            return $0.id < $1.id
        }
    }

    /// Today's already-past deadlines remain in today's task section. Only
    /// previous-day unfinished tasks appear here, avoiding duplicate rows.
    func overdueTasks(before day: Date, from items: [CalendarItem]) -> [CalendarItem] {
        let boundary = dayInterval(containing: day).start
        return items.filter {
            $0.kind == "task" && $0.isEditable && ($0.dueAt.map { $0 < boundary } ?? false)
        }.sorted {
            if $0.dueAt != $1.dueAt { return ($0.dueAt ?? .distantFuture) < ($1.dueAt ?? .distantFuture) }
            return $0.id < $1.id
        }
    }
}

// MARK: - Views

struct TodayAgendaView: View {
    let items: [CalendarItem]
    let timeZone: TimeZone
    let onEdit: (CalendarItem) -> Void
    let onComplete: (CalendarItem) -> Void
    @State private var showsAllOverdue = false

    var body: some View {
        GeometryReader { geometry in
            TimelineView(.periodic(from: .now, by: 60)) { context in
                let logic = AgendaDateLogic(timeZone: timeZone)
                let todayItems = logic.items(on: context.date, from: items)
                let events = todayItems.filter { $0.kind == "event" }
                let tasks = todayItems.filter { $0.kind == "task" }
                let overdue = logic.overdueTasks(before: context.date, from: items)
                let upcoming = upcomingDays(after: context.date)
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        HStack(alignment: .bottom) {
                            VStack(alignment: .leading, spacing: 10) {
                                Text(agendaFormat(context.date, pattern: "yyyy · EEEE", timeZone: timeZone))
                                    .font(.system(size: 12, weight: .medium)).foregroundStyle(MeridianTheme.secondary)
                                Text(agendaFormat(context.date, pattern: "M月d日", timeZone: timeZone))
                                    .font(.system(size: 44, weight: .semibold)).tracking(-1.4)
                            }
                            Spacer()
                            if !todayItems.isEmpty {
                                VStack(alignment: .trailing, spacing: 6) {
                                    Text("\(events.count) 项活动").font(.system(size: 12, weight: .medium))
                                    Text("\(tasks.count) 项任务").font(.system(size: 12))
                                }.foregroundStyle(MeridianTheme.secondary).padding(.bottom, 4)
                            }
                        }
                        MeridianRule()
                        if events.isEmpty && tasks.isEmpty && overdue.isEmpty {
                            HStack(spacing: 12) {
                                Image(systemName: "sun.max").font(.system(size: 24, weight: .light))
                                Text("今天没有安排").font(.system(size: 15))
                            }
                            .foregroundStyle(MeridianTheme.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.vertical, 14)
                        } else {
                            if !events.isEmpty {
                                VStack(alignment: .leading, spacing: 14) {
                                    agendaSectionLabel("活动", count: events.count)
                                    VStack(spacing: 0) {
                                        ForEach(Array(events.enumerated()), id: \.element.id) { index, item in
                                            AgendaTimelineRow(item: item, day: context.date, now: context.date,
                                                timeZone: timeZone, isLast: index == events.count - 1,
                                                onEdit: onEdit, onComplete: onComplete)
                                        }
                                    }
                                }
                            }
                            if !tasks.isEmpty {
                                VStack(alignment: .leading, spacing: 12) {
                                    agendaSectionLabel("到期任务", count: tasks.count)
                                    VStack(spacing: 8) {
                                        ForEach(tasks) { item in
                                            AgendaItemRow(item: item, day: context.date, now: context.date, timeZone: timeZone,
                                                onEdit: onEdit, onComplete: onComplete)
                                        }
                                    }
                                }
                            }
                            if events.isEmpty && tasks.isEmpty {
                                Text("今天没有新的安排").font(.callout).foregroundStyle(MeridianTheme.secondary)
                            }
                            if !overdue.isEmpty {
                                VStack(alignment: .leading, spacing: 12) {
                                    agendaSectionLabel("逾期任务", count: overdue.count)
                                    VStack(spacing: 8) {
                                        ForEach(Array((showsAllOverdue ? overdue : Array(overdue.prefix(4))))) { item in
                                            AgendaItemRow(item: item, day: context.date, now: context.date, timeZone: timeZone,
                                                showsFullDate: true, onEdit: onEdit, onComplete: onComplete)
                                        }
                                    }
                                    if overdue.count > 4 {
                                        Button(showsAllOverdue ? "收起" : "查看其余 \(overdue.count - 4) 项") { showsAllOverdue.toggle() }
                                            .buttonStyle(.link).font(.callout)
                                    }
                                }
                            }
                        }
                        if !upcoming.isEmpty {
                            VStack(alignment: .leading, spacing: 16) {
                                MeridianSectionLabel(title: "接下来 7 天")
                                let columnCount = min(upcoming.count, max(1, Int((geometry.size.width - 28) / 340)))
                                LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 20, alignment: .top), count: columnCount), alignment: .leading, spacing: 24) {
                                    ForEach(upcoming) { group in
                                        VStack(alignment: .leading, spacing: 12) {
                                            HStack(alignment: .firstTextBaseline, spacing: 8) {
                                                Text(agendaFormat(group.day, pattern: "M月d日", timeZone: timeZone))
                                                    .font(.system(size: 22, weight: .medium)).tracking(-0.5)
                                                Text(agendaFormat(group.day, pattern: "EEE", timeZone: timeZone))
                                                    .font(.system(size: 12)).foregroundStyle(MeridianTheme.secondary)
                                                Spacer(minLength: 0)
                                                Text("\(group.items.count)").font(.system(size: 12, design: .monospaced)).foregroundStyle(MeridianTheme.secondary)
                                            }
                                            MeridianRule()
                                            ForEach(group.items) { item in
                                                AgendaItemRow(item: item, day: group.day, now: context.date, timeZone: timeZone,
                                                    onEdit: onEdit, onComplete: onComplete)
                                            }
                                        }
                                    }
                                }
                            }
                            .padding(.top, 6)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(24)
                }
            }
        }
    }

    private func upcomingDays(after now: Date) -> [AgendaDayGroup] {
        let logic = AgendaDateLogic(timeZone: timeZone)
        let start = logic.calendar.startOfDay(for: now)
        let editable = items.filter { $0.isEditable }
        return (1...7).compactMap { offset in
            guard let day = logic.calendar.date(byAdding: .day, value: offset, to: start) else { return nil }
            let dayItems = logic.items(on: day, from: editable)
            return dayItems.isEmpty ? nil : AgendaDayGroup(day: day, items: dayItems)
        }
    }
}

private struct AgendaDayGroup: Identifiable {
    let day: Date
    let items: [CalendarItem]
    var id: Date { day }
}

struct MonthAgendaView: View {
    let items: [CalendarItem]
    let timeZone: TimeZone
    let onEdit: (CalendarItem) -> Void
    let onComplete: (CalendarItem) -> Void
    var onAdd: ((Date) -> Void)? = nil
    @State private var displayedMonth = Date()
    @State private var selectedDate = Date()

    private var logic: AgendaDateLogic { AgendaDateLogic(timeZone: timeZone) }
    private let weekdays = ["一", "二", "三", "四", "五", "六", "日"]
    private let columns = Array(repeating: GridItem(.flexible(minimum: 32), spacing: 1), count: 7)

    var body: some View {
        GeometryReader { geometry in
            TimelineView(.periodic(from: .now, by: 60)) { context in
                let sideBySide = geometry.size.width >= 1000
                let detailWidth: CGFloat = 300
                let gridWidth = geometry.size.width - 48 - (sideBySide ? detailWidth + 24 : 0)
                let rowHeight = sideBySide ? max(100, (geometry.size.height - 168) / 6) : CGFloat(104)
                ScrollView {
                    VStack(alignment: .leading, spacing: 20) {
                        monthHeader
                        if sideBySide {
                            HStack(alignment: .top, spacing: 24) {
                                monthGrid(now: context.date, rowHeight: rowHeight, width: gridWidth)
                                    .frame(maxWidth: .infinity)
                                dayDetail(now: context.date)
                                    .frame(width: detailWidth)
                            }
                        } else {
                            monthGrid(now: context.date, rowHeight: rowHeight, width: gridWidth)
                            dayDetail(now: context.date)
                        }
                    }
                    .padding(24)
                }
            }
        }
        .onAppear {
            displayedMonth = logic.monthStart(containing: displayedMonth)
            selectedDate = logic.calendar.startOfDay(for: selectedDate)
        }
        .onChange(of: timeZone.identifier) { _ in goToToday() }
    }

    private func monthGrid(now: Date, rowHeight: CGFloat, width: CGFloat) -> some View {
        VStack(spacing: 0) {
            LazyVGrid(columns: columns, spacing: 0) {
                ForEach(weekdays, id: \.self) { weekday in
                    Text(weekday).font(.system(size: 12, weight: .medium))
                        .foregroundStyle(MeridianTheme.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.leading, 12).frame(height: 32)
                }
            }
            LazyVGrid(columns: columns, spacing: 1) {
                ForEach(logic.monthDays(containing: displayedMonth), id: \.self) { day in
                    dayCell(day, now: now, height: rowHeight, width: (width - 8) / 7)
                }
            }
            .padding(1)
            .background(MeridianTheme.line)
            .clipShape(RoundedRectangle(cornerRadius: 5))
        }
    }

    private var monthHeader: some View {
        HStack(alignment: .firstTextBaseline, spacing: 14) {
            Text(agendaFormat(displayedMonth, pattern: "M月", timeZone: timeZone))
                .font(.system(size: 44, weight: .semibold)).tracking(-1.8)
            Text(agendaFormat(displayedMonth, pattern: "yyyy", timeZone: timeZone))
                .font(.system(size: 18, weight: .regular, design: .monospaced)).foregroundStyle(MeridianTheme.secondary)
            Spacer(minLength: 8)
            Button("今天", action: goToToday).buttonStyle(MeridianActionStyle())
            HStack(spacing: 4) {
                Button { changeMonth(-1) } label: { Image(systemName: "chevron.left").frame(width: 10, height: 14) }
                    .help("上个月").accessibilityLabel("上个月")
                Button { changeMonth(1) } label: { Image(systemName: "chevron.right").frame(width: 10, height: 14) }
                    .help("下个月").accessibilityLabel("下个月")
            }
            .buttonStyle(MeridianActionStyle())
        }
    }

    private func dayCell(_ day: Date, now: Date, height: CGFloat, width: CGFloat) -> some View {
        let calendar = logic.calendar
        let selected = calendar.isDate(day, inSameDayAs: selectedDate)
        let today = calendar.isDate(day, inSameDayAs: now)
        let inMonth = calendar.isDate(day, equalTo: displayedMonth, toGranularity: .month)
        let dayItems = logic.items(on: day, from: items)
        let eventCount = dayItems.filter { $0.kind == "event" }.count
        let taskCount = dayItems.filter { $0.kind == "task" }.count
        let lineCount = max(2, Int((height - 50) / 20))
        let visibleCount = dayItems.count > lineCount ? lineCount - 1 : lineCount
        return Button {
            selectedDate = day
            if !inMonth { displayedMonth = logic.monthStart(containing: day) }
        } label: {
            VStack(alignment: .leading, spacing: 5) {
                HStack(alignment: .firstTextBaseline, spacing: 5) {
                    Text("\(calendar.component(.day, from: day))")
                        .font(.system(size: width >= 105 ? 27 : 23, weight: .medium)).monospacedDigit().tracking(-0.7)
                        .foregroundStyle(today ? MeridianTheme.accent : MeridianTheme.ink)
                        .opacity(inMonth ? 1 : 0.38)
                    if today && width >= 100 {
                        Text("今天").font(.system(size: 9, weight: .medium)).foregroundStyle(MeridianTheme.accent)
                    }
                }
                .frame(height: 31, alignment: .leading)
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(dayItems.prefix(visibleCount)) { item in
                        HStack(spacing: 4) {
                            if item.kind == "task" {
                                Image(systemName: "checkmark").font(.system(size: 8, weight: .medium))
                            } else {
                                Rectangle().fill(MeridianTheme.secondary).frame(width: 2, height: 11)
                            }
                            if width >= 150, let date = item.targetDate {
                                Text(agendaTime(date, on: day, timeZone: timeZone))
                                    .font(.system(size: 10, design: .monospaced))
                            }
                            Text(item.title).font(.system(size: 11, weight: .medium)).lineLimit(1)
                                .strikethrough(item.status == "completed")
                            Spacer(minLength: 0)
                        }
                        .foregroundStyle(item.status == "completed" ? MeridianTheme.secondary : MeridianTheme.ink)
                        .padding(.horizontal, 4).frame(height: 17)
                        .background(MeridianTheme.inset.opacity(0.75), in: RoundedRectangle(cornerRadius: 3))
                    }
                    if dayItems.count > visibleCount {
                        Text("+\(dayItems.count - visibleCount) 项")
                            .font(.system(size: 10, weight: .medium)).foregroundStyle(MeridianTheme.secondary)
                            .padding(.leading, 4).frame(height: 17)
                    }
                }
            }
            .padding(.horizontal, 9).padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .frame(height: height, alignment: .topLeading)
            .background(selected ? MeridianTheme.inset : inMonth ? MeridianTheme.surface : MeridianTheme.canvas)
            .overlay(alignment: .top) {
                if selected { Rectangle().fill(MeridianTheme.accent).frame(height: 2) }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help((["\(agendaFormat(day, pattern: "M月d日 EEEE", timeZone: timeZone)) · \(eventCount) 项活动，\(taskCount) 项任务"] + dayItems.map(\.title)).joined(separator: "\n"))
        .accessibilityLabel(agendaFormat(day, pattern: "yyyy年M月d日 EEEE", timeZone: timeZone))
        .accessibilityValue("\(selected ? "已选中，" : "")\(eventCount) 项活动，\(taskCount) 项任务")
    }

    private func dayDetail(now: Date) -> some View {
        let selectedItems = logic.items(on: selectedDate, from: items)
        return VStack(alignment: .leading, spacing: 16) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(agendaFormat(selectedDate, pattern: "M月d日", timeZone: timeZone)).font(.system(size: 26, weight: .semibold)).tracking(-0.7)
                    Text(agendaFormat(selectedDate, pattern: "EEEE", timeZone: timeZone) + " · \(selectedItems.count) 项安排")
                        .font(.system(size: 12)).foregroundStyle(MeridianTheme.secondary)
                }
                Spacer()
                if let onAdd {
                    Button { onAdd(logic.calendar.startOfDay(for: selectedDate)) } label: {
                        Image(systemName: "plus")
                    }
                    .buttonStyle(MeridianActionStyle()).help("为这一天新增事项").accessibilityLabel("新增所选日期的事项")
                }
            }
            MeridianRule()
            if selectedItems.isEmpty {
                AgendaEmptyState(symbol: "calendar", title: "这一天没有安排", detail: nil)
                    .frame(maxWidth: .infinity).padding(.vertical, 22)
            } else {
                VStack(spacing: 8) {
                    ForEach(selectedItems) { item in
                        AgendaItemRow(item: item, day: selectedDate, now: now, timeZone: timeZone,
                            onEdit: onEdit, onComplete: onComplete)
                    }
                }
            }
        }
    }

    private func changeMonth(_ offset: Int) {
        let preferred = logic.calendar.component(.day, from: selectedDate)
        displayedMonth = logic.adjacentMonth(to: displayedMonth, offset: offset)
        selectedDate = logic.selectedDate(inMonth: displayedMonth, preferredDay: preferred)
    }
    private func goToToday() {
        let today = Date()
        displayedMonth = logic.monthStart(containing: today)
        selectedDate = logic.calendar.startOfDay(for: today)
    }
}

// MARK: - Shared rows

private struct AgendaTimelineRow: View {
    let item: CalendarItem
    let day: Date
    let now: Date
    let timeZone: TimeZone
    let isLast: Bool
    let onEdit: (CalendarItem) -> Void
    let onComplete: (CalendarItem) -> Void

    var body: some View {
        let logic = AgendaDateLogic(timeZone: timeZone)
        let boundary = logic.dayInterval(containing: day)
        let carried = item.startAt.map { $0 < boundary.start } ?? false
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .trailing, spacing: 3) {
                Text(carried ? "跨日" : item.startAt.map { agendaTime($0, on: day, timeZone: timeZone) } ?? "待定")
                    .font(.system(size: 12, weight: .medium, design: .monospaced)).foregroundStyle(MeridianTheme.secondary)
                if carried, let start = item.startAt {
                    Text(agendaFormat(start, pattern: "M/d", timeZone: timeZone) + " 起")
                        .font(.caption2).foregroundStyle(MeridianTheme.secondary)
                }
            }
            .frame(width: 62, alignment: .trailing).padding(.top, 15)
            AgendaItemRow(item: item, day: day, now: now, timeZone: timeZone,
                onEdit: onEdit, onComplete: onComplete)
                .padding(.leading, 18)
                .padding(.bottom, isLast ? 0 : 12)
                .overlay(alignment: .topLeading) {
                    GeometryReader { geometry in
                        Rectangle().fill(isLast ? Color.clear : MeridianTheme.line)
                            .frame(width: 1, height: max(0, geometry.size.height - 24))
                            .offset(x: 3, y: 24)
                        Circle().fill(MeridianTheme.secondary.opacity(item.status == "completed" ? 0.35 : 1))
                            .frame(width: 7, height: 7).offset(y: 20)
                    }
                    .allowsHitTesting(false)
                }
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

private struct AgendaItemRow: View {
    let item: CalendarItem
    let day: Date
    let now: Date
    let timeZone: TimeZone
    var showsFullDate = false
    let onEdit: (CalendarItem) -> Void
    let onComplete: (CalendarItem) -> Void

    private var overdue: Bool { item.kind == "task" && item.isEditable && (item.dueAt.map { $0 < now } ?? false) }
    private var happening: Bool {
        item.kind == "event" && item.isActive && (item.startAt.map { $0 <= now } ?? false) && (item.endAt.map { $0 > now } ?? false)
    }
    private var status: String? {
        if item.status == "completed" { return "已完成" }
        if item.status == "needs_clarification" { return "待明确" }
        if overdue { return "逾期" }
        if happening { return "进行中" }
        return nil
    }

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            VStack(alignment: .leading, spacing: 7) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(item.title).font(.system(size: 14, weight: .medium))
                        .strikethrough(item.status == "completed")
                        .foregroundStyle(item.status == "completed" ? MeridianTheme.secondary : MeridianTheme.ink)
                    if let status {
                        Text(status).font(.caption2.weight(.medium))
                            .foregroundStyle(overdue ? Color.orange : happening ? Color.accentColor : MeridianTheme.secondary)
                    }
                }
                Label(schedule, systemImage: item.kind == "task" ? "checklist" : "clock")
                    .font(.system(size: 12)).foregroundStyle(MeridianTheme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if let syncError = item.syncError, !syncError.isEmpty {
                    Text(syncError).font(.caption).foregroundStyle(.red).textSelection(.enabled)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if item.isEditable {
                Button { onComplete(item) } label: {
                    Image(systemName: "circle").font(.system(size: 18, weight: .light)).foregroundStyle(MeridianTheme.secondary)
                }
                .buttonStyle(.plain).help("标记完成").accessibilityLabel("完成\(item.title)")
                Menu {
                    Button { onEdit(item) } label: { Label("编辑", systemImage: "pencil") }
                    Button { onComplete(item) } label: { Label("完成", systemImage: "checkmark") }
                } label: { Image(systemName: "ellipsis") }
                .menuStyle(.borderlessButton).tint(MeridianTheme.secondary).fixedSize().help("更多操作")
            } else if item.status == "completed" {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(MeridianTheme.secondary)
                    .accessibilityLabel("已完成")
            }
        }
        .padding(16)
        .meridianSurface(radius: 8)
        .overlay(alignment: .leading) {
            if happening {
                RoundedRectangle(cornerRadius: 1).fill(MeridianTheme.accent).frame(width: 2).padding(.vertical, 15)
            }
        }
        .contentShape(RoundedRectangle(cornerRadius: 8))
        .onTapGesture(count: 2) { if item.isEditable { onEdit(item) } }
    }

    private var schedule: String {
        let calendar = AgendaDateLogic(timeZone: timeZone).calendar
        func text(_ date: Date) -> String {
            if showsFullDate || !calendar.isDate(date, inSameDayAs: day) {
                let pattern = calendar.component(.year, from: date) == calendar.component(.year, from: day) ? "M月d日 HH:mm" : "yyyy年M月d日 HH:mm"
                return agendaFormat(date, pattern: pattern, timeZone: timeZone)
            }
            return agendaTime(date, on: day, timeZone: timeZone)
        }
        if item.kind == "task" { return item.dueAt.map { "截止 \(text($0))" } ?? "截止时间待定" }
        guard let start = item.startAt else { return item.scheduledDate.map { $0 + " · 钟点待补" } ?? "时间待定" }
        guard let end = item.endAt else { return text(start) + " · 结束待定" }
        guard end > start else { return "时间待核对" }
        return "\(text(start)) – \(text(end))"
    }
}

struct AgendaEmptyState: View {
    let symbol: String
    let title: String
    let detail: String?
    var body: some View {
        VStack(spacing: 18) {
            Image(systemName: symbol).font(.system(size: 26, weight: .ultraLight))
                .foregroundStyle(MeridianTheme.secondary)
                .frame(width: 68, height: 68)
                .background(MeridianTheme.surface, in: Circle())
                .overlay(Circle().stroke(MeridianTheme.line, lineWidth: 1))
                .accessibilityHidden(true)
            Text(title).font(.system(size: 13)).foregroundStyle(MeridianTheme.secondary)
            if let detail { Text(detail).font(.system(size: 12)).foregroundStyle(MeridianTheme.secondary) }
        }
    }
}

private func agendaSectionLabel(_ title: String, count: Int) -> some View {
    MeridianSectionLabel(title: title, count: count)
}

private func agendaFormat(_ date: Date, pattern: String, timeZone: TimeZone) -> String {
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "zh_CN")
    formatter.timeZone = timeZone
    formatter.dateFormat = pattern
    return formatter.string(from: date)
}

private func agendaTime(_ date: Date, on day: Date, timeZone: TimeZone) -> String {
    let interval = AgendaDateLogic(timeZone: timeZone).dayInterval(containing: day)
    // Repeated/skipped local hours on a DST transition day are disambiguated.
    return agendaFormat(date, pattern: abs(interval.duration - 86400) > 1 ? "HH:mm z" : "HH:mm", timeZone: timeZone)
}
