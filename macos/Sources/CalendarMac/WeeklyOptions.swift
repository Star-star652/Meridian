import SwiftUI

struct WeeklyOptions: View {
    @Binding var weekly: WeeklyDraft
    let firstStart: Date
    let firstEnd: Date
    let timeZone: TimeZone

    private var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        return calendar
    }

    private var weekNumbers: ClosedRange<Int> { 1...(weekly.isOngoing ? 52 : weekly.weeks) }

    var body: some View {
        Section {
            Picker("结束", selection: $weekly.isOngoing) {
                Text("持续重复").tag(true)
                Text("指定次数").tag(false)
            }
            if !weekly.isOngoing {
                Stepper("重复 \(weekly.weeks) 次", value: $weekly.weeks, in: 1...52)
            }
        }
        Section {
            ForEach($weekly.exceptions) { $entry in
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Picker("改动周次", selection: Binding(
                            get: { entry.week },
                            set: { week in
                                let delta = week - entry.week
                                entry.start = calendar.date(byAdding: .weekOfYear, value: delta, to: entry.start) ?? entry.start
                                entry.end = calendar.date(byAdding: .weekOfYear, value: delta, to: entry.end) ?? entry.end
                                entry.week = week
                            }
                        )) {
                            let available = weekNumbers.filter { number in
                                !weekly.exceptions.contains { $0.week == number && $0.id != entry.id }
                            }
                            ForEach(Array(Set(available + [entry.week])).sorted(), id: \.self) { week in
                                Text("第 \(week) 周").tag(week)
                            }
                        }
                        Spacer()
                        Button { weekly.exceptions.removeAll { $0.id == entry.id } } label: {
                            Image(systemName: "minus.circle")
                        }.buttonStyle(.borderless).help("移除本周的例外")
                    }
                    DateAndTimePicker(label: "改为", selection: Binding(get: { entry.start }, set: { newStart in
                        let duration = entry.end.timeIntervalSince(entry.start)
                        let newEnd = newStart.addingTimeInterval(duration)
                        let changedDate = !calendar.isDate(newStart, inSameDayAs: entry.start)
                        if changedDate || calendar.isDate(newEnd, inSameDayAs: entry.end) { entry.end = newEnd }
                        entry.start = newStart
                    }), timeZone: timeZone)
                    DateAndTimePicker(label: "结束", selection: $entry.end, timeZone: timeZone)
                }.padding(.vertical, 3)
            }
            Button(action: addException) { Label("添加某周的例外时间", systemImage: "plus") }
                .disabled(weekly.exceptions.count >= weekNumbers.count)
        } footer: {
            if !weekly.exceptions.isEmpty { Text("第 1 周从首次活动所在的星期一算起。") }
        }
    }

    private func addException() {
        let used = Set(weekly.exceptions.map(\.week))
        // The first occurrence already has its own date fields.
        let choices = Array(weekNumbers.dropFirst()) + [1]
        guard let week = choices.first(where: { !used.contains($0) }),
              let start = calendar.date(byAdding: .weekOfYear, value: week - 1, to: firstStart),
              let end = calendar.date(byAdding: .weekOfYear, value: week - 1, to: firstEnd) else { return }
        weekly.exceptions.append(WeeklyOverride(week: week, start: start, end: end))
    }
}
