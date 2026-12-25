import SwiftUI

struct CalendarItemEditor: View {
    @EnvironmentObject var store: CalendarStore
    @EnvironmentObject var obsidian: ObsidianSync
    @Environment(\.dismiss) private var dismiss
    private let item: CalendarItem?
    @State private var draft: ItemDraft
    @State private var repeats = false
    @State private var weekly = WeeklyDraft()
    @State private var saving = false
    @State private var formError: String?
    @State private var confirmingEnd = false

    init(item: CalendarItem?, selectedDay: Date? = nil, timeZone: TimeZone = .current) {
        self.item = item
        var initial = item.map(ItemDraft.init(item:)) ?? ItemDraft()
        if item?.status == "needs_clarification" {
            initial.status = "active"
        }
        if let item, let day = item.knownDay(in: timeZone), item.targetDate == nil {
            initial.startAt = day
            initial.endAt = day.addingTimeInterval(1800)
            initial.dueAt = day
            initial.remindAt = day
        }
        if item == nil {
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = timeZone
            let hour = calendar.component(.hour, from: initial.startAt)
            if let start = calendar.date(bySettingHour: hour, minute: 0, second: 0, of: selectedDay ?? initial.startAt) {
                initial.startAt = start
                initial.endAt = start.addingTimeInterval(1800)
                initial.remindAt = start
                initial.dueAt = start
            }
        }
        _draft = State(initialValue: initial)
    }

    private var weeklyCreation: Bool { item == nil && draft.kind == "event" && repeats }
    private var timeZone: TimeZone { item?.seriesTimezone.flatMap(TimeZone.init(identifier:)) ?? store.serverTimezone }
    private var heading: String {
        if let week = item?.weekIndex { return "编辑第 \(week) 周的安排" }
        if item?.status == "needs_clarification" { return "补全安排" }
        return item == nil ? "新增事项" : "编辑事项"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(heading).font(.system(size: 24, weight: .semibold))
                .padding(.horizontal, 24).padding(.top, 24).padding(.bottom, 18)
            MeridianRule().padding(.horizontal, 24)
            Form {
                Section {
                    TextField("名称", text: $draft.title)
                    Picker("类型", selection: $draft.kind) {
                        Text("活动").tag("event")
                        Text("截止任务").tag("task")
                    }.disabled(item != nil)
                    if item == nil && draft.kind == "event" {
                        Picker("重复", selection: $repeats) {
                            Text("不重复").tag(false)
                            Text("每周").tag(true)
                        }
                    }
                    if !weeklyCreation && item?.seriesID == nil {
                        Picker("状态", selection: $draft.status) {
                            Text("已明确").tag("active")
                            Text("待明确").tag("needs_clarification")
                        }
                    }
                }
                Section {
                    if draft.kind == "event" {
                        if weeklyCreation || item?.seriesID != nil {
                            DateAndTimePicker(label: weeklyCreation ? "首次开始" : "开始", selection: eventStart, timeZone: timeZone)
                            DateAndTimePicker(label: weeklyCreation ? "首次结束" : "结束", selection: $draft.endAt, timeZone: timeZone)
                        } else {
                            optionalDate("开始", enabled: $draft.hasStart, date: eventStart)
                            optionalDate("结束", enabled: $draft.hasEnd, date: $draft.endAt)
                        }
                    } else {
                        optionalDate("截止", enabled: $draft.hasDue, date: Binding(get: { draft.dueAt }, set: { value in
                            if !draft.reminderChanged { draft.remindAt = draft.remindAt.addingTimeInterval(value.timeIntervalSince(draft.dueAt)) }
                            draft.dueAt = value
                        }))
                    }
                } footer: {
                    if let week = item?.weekIndex { Text("本页的时间和提醒只影响第 \(week) 周。") }
                }
                if weeklyCreation {
                    WeeklyOptions(weekly: $weekly, firstStart: draft.startAt, firstEnd: draft.endAt, timeZone: timeZone)
                }
                reminderSection
                if let item, let id = item.seriesID,
                   let problem = store.snapshot?.series.first(where: { $0.id == id })?.error, !problem.isEmpty {
                    Text(problem).foregroundStyle(.red)
                }
                if let item, !item.sourceText.isEmpty {
                    DisclosureGroup("来源原话") {
                        Text(item.sourceText).font(.callout).foregroundStyle(MeridianTheme.secondary).textSelection(.enabled)
                    }
                }
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .environment(\.timeZone, timeZone)
            .disabled(saving)
            if let error = formError ?? obsidian.noteActionError {
                Text(error).font(.callout).foregroundStyle(.red).textSelection(.enabled)
                    .padding(.horizontal, 24).padding(.bottom, 10)
            }
            HStack {
                if let item, item.isEditable {
                    Menu("更多") {
                        Button(item.seriesID == nil ? "取消事项" : "仅取消这一次") {
                            finish { await store.cancel(item) }
                        }
                        if item.seriesID != nil {
                            Button("从本周起结束重复…") { confirmingEnd = true }
                        }
                    }.fixedSize()
                }
                if let item, obsidian.offersNote(for: item) { ObsidianNoteButton(item: item) }
                Spacer()
                Button("关闭") { dismiss() }.keyboardShortcut(.cancelAction)
                Button(weeklyCreation ? "建立重复活动" : "保存", action: save)
                    .buttonStyle(MeridianActionStyle(prominent: true)).keyboardShortcut(.defaultAction)
                    .disabled(draft.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }.padding(.horizontal, 24).padding(.vertical, 12).disabled(saving)
        }
        .frame(width: 530, height: 590)
        .foregroundStyle(MeridianTheme.ink)
        .background(MeridianTheme.canvas)
        .alert("从第 \(item?.weekIndex ?? 1) 周起结束重复？", isPresented: $confirmingEnd) {
            Button("返回", role: .cancel) {}
            Button("结束重复", role: .destructive) {
                if let item { finish { await store.endSeries(item) } }
            }
        } message: { Text("本次和之后尚未完成的安排及提醒将一并取消。") }
    }

    private var eventStart: Binding<Date> {
        Binding(get: { draft.startAt }, set: { value in
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = timeZone
            let changedDate = !calendar.isDate(value, inSameDayAs: draft.startAt)
            let delta = value.timeIntervalSince(draft.startAt)
            let end = draft.endAt.addingTimeInterval(delta)
            if draft.hasEnd && (changedDate || calendar.isDate(end, inSameDayAs: draft.endAt)) { draft.endAt = end }
            if !draft.reminderChanged { draft.remindAt = draft.remindAt.addingTimeInterval(delta) }
            draft.startAt = value
        })
    }

    @ViewBuilder private func optionalDate(_ label: String, enabled: Binding<Bool>, date: Binding<Date>) -> some View {
        if enabled.wrappedValue {
            HStack {
                DateAndTimePicker(label: label, selection: date, timeZone: timeZone)
                Button { enabled.wrappedValue = false } label: { Image(systemName: "minus.circle") }
                    .buttonStyle(.borderless).help("将\(label)时间留待确定")
            }
        } else {
            Button("设置\(label)时间") { enabled.wrappedValue = true }
        }
    }

    private var reminderSection: some View {
        Section {
            Toggle("提醒", isOn: Binding(get: { draft.hasReminder }, set: { draft.hasReminder = $0; draft.reminderChanged = true }))
            if draft.hasReminder {
                if weeklyCreation {
                    HStack {
                        Text("每次提前")
                        TextField("分钟", value: $weekly.reminderMinutes, format: .number.grouping(.never))
                            .multilineTextAlignment(.trailing).textFieldStyle(.roundedBorder).frame(width: 65)
                        Text("分钟提醒")
                    }
                } else {
                    DateAndTimePicker(label: "提醒时间", selection: Binding(get: { draft.remindAt }, set: {
                        draft.remindAt = $0; draft.reminderChanged = true
                    }), timeZone: timeZone)
                }
            }
        }
    }

    private func save() {
        draft.title = draft.title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !draft.title.isEmpty, draft.title.count <= 180 else { formError = "名称需要 1 至 180 字。"; return }
        if weeklyCreation {
            guard draft.endAt > draft.startAt else { formError = "结束时间需要晚于开始时间。"; return }
            guard !draft.hasReminder || (0...525600).contains(weekly.reminderMinutes) else { formError = "提醒提前量应为 0 至 525600 分钟。"; return }
            guard weekly.exceptions.allSatisfy({ $0.end > $0.start && (weekly.isOngoing || $0.week <= weekly.weeks) }) else {
                formError = "请检查例外的周次和起止时间。"; return
            }
            finish { await store.createWeeklySeries(draft, weekly: weekly) }
            return
        }
        if draft.kind == "event" {
            if draft.hasStart && draft.hasEnd && draft.endAt <= draft.startAt { formError = "结束时间需要晚于开始时间。"; return }
            if !draft.hasStart || !draft.hasEnd { draft.status = "needs_clarification" }
        } else if !draft.hasDue { draft.status = "needs_clarification" }
        finish {
            if let item { return await store.updateItem(item, draft: draft) }
            return await store.createItem(draft)
        }
    }

    private func finish(_ operation: @escaping @MainActor () async -> Bool) {
        guard !saving else { return }
        formError = nil
        saving = true
        Task {
            let success = await operation()
            saving = false
            if success { dismiss() }
            else { formError = store.errorMessage ?? "保存未完成，请重试。" }
        }
    }
}
