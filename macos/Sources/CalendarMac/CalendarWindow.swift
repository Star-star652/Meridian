import SwiftUI
import AppKit

enum CalendarFilter: String, CaseIterable, Identifiable {
    case today, month, pending, all
    var id: Self { self }
    var title: String {
        switch self {
        case .month: return "日历"
        case .today: return "今天"
        case .pending: return "待明确"
        case .all: return "全部事项"
        }
    }
    var symbol: String {
        switch self {
        case .month: return "calendar"
        case .today: return "sun.max"
        case .pending: return "tray"
        case .all: return "list.bullet.rectangle"
        }
    }
}

private struct EditorRequest: Identifiable {
    let id = UUID()
    var item: CalendarItem?
    var selectedDay: Date?
}

struct CalendarWindow: View {
    @Environment(\.openWindow) private var openWindow
    @State private var issue: CaptureIssue?
    @EnvironmentObject var obsidian: ObsidianSync
    @EnvironmentObject var store: CalendarStore
    @EnvironmentObject var recorder: NativeAudioRecorder
    @EnvironmentObject var replies: VoiceReplies
    @State private var selection: CalendarFilter? = .today
    @State private var input = ""
    @State private var search = ""
    @State private var libraryScope = "all"
    @State private var showingCapture = false
    @State private var editor: EditorRequest?
    @State private var showingActivity = false
    @State private var showingSource: CalendarItem?
    @State private var isSending = false
    @FocusState private var inputFocused: Bool

    init(initialFilter: CalendarFilter = .today) {
        _selection = State(initialValue: initialFilter)
    }

    private var currentFilter: CalendarFilter { selection ?? .today }
    private var outstandingNotifications: [CalendarNotification] {
        store.notifications.filter { !$0.acknowledged }
    }
    private var libraryItems: [CalendarItem] {
        store.items.filter { item in
            (libraryScope == "all" || item.kind == libraryScope) &&
                (search.isEmpty || item.title.localizedCaseInsensitiveContains(search))
        }.sorted { lhs, rhs in
            let first = lhs.targetDate ?? .distantFuture
            let second = rhs.targetDate ?? .distantFuture
            return first == second ? lhs.title < rhs.title : first < second
        }
    }
    private var pendingItems: [CalendarItem] { store.items.filter { $0.status == "needs_clarification" } }

    var body: some View {
        NavigationSplitView {
            sidebar
                .navigationSplitViewColumnWidth(min: 184, ideal: 208, max: 240)
        } detail: {
            detail
                .navigationTitle(currentFilter.title)
                .toolbarBackground(MeridianTheme.canvas, for: .windowToolbar)
                .toolbarBackground(.visible, for: .windowToolbar)
                .toolbar {
                    ToolbarItemGroup {
                        Button {
                            if currentFilter == .today { inputFocused = true }
                            else { showingCapture.toggle() }
                        } label: {
                            Label("快速记录", systemImage: recorder.isRecording ? "waveform" : "square.and.pencil")
                        }
                        .help("快速记录文字或语音")
                        .keyboardShortcut("k", modifiers: .command)
                        .popover(isPresented: $showingCapture) {
                            composer.frame(width: 480).padding(8)
                                .onAppear { inputFocused = true }
                        }
                        Button { openWindow(id: "voice") } label: {
                            Label("语音对话", systemImage: "waveform.circle")
                        }.help("语音对话（⇧⌘V）").keyboardShortcut("v",modifiers:[.command,.shift])
                        Button { openWindow(id: "conversation") } label: {
                            Label("对话动态", systemImage: "text.bubble")
                        }.help("查看原话、处理进度和结果")
                        Button { showingActivity.toggle() } label: {
                            Label("近期记录", systemImage: "clock.arrow.circlepath")
                        }
                        .help("近期记录与撤销")
                        .popover(isPresented: $showingActivity) { activity }
                        Button { openEditor(nil) } label: {
                            Label("新增事项", systemImage: "plus")
                        }
                        .keyboardShortcut("n", modifiers: .command)
                        .help("新增事项")
                        if #available(macOS 14.0, *) {
                            SettingsLink { Label("设置", systemImage: "gearshape") }
                                .help("设置")
                        } else {
                            Button(action: openCalendarSettings) { Label("设置", systemImage: "gearshape") }
                                .help("设置")
                        }
                    }
                }
        }
        .frame(minWidth: 760, minHeight: 560)
        .foregroundStyle(MeridianTheme.ink)
        .sheet(item: $issue) { CaptureReportView(issue: $0) }
        .sheet(item: $editor) { request in
            CalendarItemEditor(item: request.item, selectedDay: request.selectedDay, timeZone: store.serverTimezone)
                .environmentObject(store)
        }
        .sheet(item: $showingSource) { item in
            VStack(alignment: .leading, spacing: 16) {
                Text("来源原话").font(.headline)
                ScrollView { Text(item.sourceText).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading) }
                HStack { Spacer(); Button("完成") { showingSource = nil }.keyboardShortcut(.defaultAction) }
            }
            .padding(24)
            .frame(width: 450, height: 260)
        }
        // A held gesture must not remain active after switching applications.
        // Continuous listening is intentionally allowed to run in the background.
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didResignActiveNotification)) { _ in
            recorder.stopPushToTalk()
        }
    }

    private var sidebar: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Image(nsImage: MeridianArtwork.mark)
                    .renderingMode(.original)
                    .resizable().interpolation(.high)
                    .frame(width: 30, height: 30)
                    .accessibilityHidden(true)
                Text("Meridian").font(.system(size: 21, weight: .semibold)).tracking(-0.7)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 20).padding(.top, 24).padding(.bottom, 30)
            VStack(spacing: 5) {
                ForEach(CalendarFilter.allCases) { filter in
                    Button { selection = filter } label: {
                        HStack(spacing: 12) {
                            Image(systemName: filter.symbol).font(.system(size: 15, weight: .regular)).frame(width: 18)
                            Text(filter.title).font(.system(size: 13, weight: currentFilter == filter ? .semibold : .regular))
                            Spacer(minLength: 0)
                            if filter == .pending && !pendingItems.isEmpty {
                                Text("\(pendingItems.count)").font(.system(size: 11, design: .monospaced))
                            }
                        }
                    }
                    .buttonStyle(MeridianNavigationStyle(selected: currentFilter == filter))
                    .accessibilityAddTraits(currentFilter == filter ? .isSelected : [])
                }
            }
            .padding(.horizontal, 12)
            Spacer(minLength: 24)
            VStack(alignment: .leading, spacing: 12) {
                Button { openWindow(id: "memory") } label: {
                    HStack(spacing: 10) {
                        Image(systemName: "person.text.rectangle").frame(width: 18)
                        Text("个人记忆")
                        Spacer(minLength: 0)
                        Image(systemName: "arrow.up.right").font(.system(size: 10))
                    }.font(.system(size: 12))
                }
                .buttonStyle(MeridianNavigationStyle())
                Button { openWindow(id: "devices") } label: {
                    HStack(spacing: 10) {
                        Image(systemName: "desktopcomputer").frame(width: 18)
                        Text("我的设备")
                        Spacer(minLength: 0)
                        Image(systemName: "arrow.up.right").font(.system(size: 10))
                    }
                    .font(.system(size: 12))
                }
                .buttonStyle(MeridianNavigationStyle())
                MeridianRule()
                HStack(spacing: 6) {
                    Circle().fill(MeridianTheme.secondary).frame(width: 5, height: 5)
                    Text(store.statusText).font(.system(size: 11)).foregroundStyle(MeridianTheme.secondary)
                    Spacer()
                    Button { Task { await store.refresh() } } label: { Image(systemName: "arrow.clockwise") }
                        .buttonStyle(.plain).foregroundStyle(MeridianTheme.secondary)
                        .help("刷新日程").disabled(store.isRefreshing)
                }
                .padding(.horizontal, 10)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 12).padding(.bottom, 20)
        }
        .background(MeridianTheme.sidebar)
    }

    private var detail: some View {
        VStack(spacing: 0) {
            if let error = store.errorMessage ?? obsidian.noteActionError, !error.isEmpty {
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "exclamationmark.circle").foregroundStyle(.red)
                    Text(error).font(.callout).textSelection(.enabled)
                    Spacer(minLength: 8)
                    Button("报告…") { issue = CaptureIssue(stage: "连接或日程操作", actual: error) }.buttonStyle(.link)
                    Button {
                        if store.errorMessage != nil { store.clearError() }
                        else { obsidian.noteActionError = nil }
                    } label: { Image(systemName: "xmark") }
                        .buttonStyle(.plain).help("关闭提示")
                }
                .padding(12)
                .background(Color.red.opacity(0.06))
                .clipShape(RoundedRectangle(cornerRadius: 8))
                .padding(.horizontal, 20)
                .padding(.bottom, 12)
            }
            if !outstandingNotifications.isEmpty { reminders.padding(.horizontal, 20).padding(.bottom, 14) }
            switch currentFilter {
            case .today:
                TodayAgendaView(items: store.items, timeZone: store.serverTimezone, onEdit: { openEditor($0) }, onComplete: completeItem)
                composer
                    .padding(.horizontal, 24).padding(.top, 8).padding(.bottom, 20)
                    .frame(maxWidth: .infinity)
            case .month:
                MonthAgendaView(items: store.items, timeZone: store.serverTimezone, onEdit: { openEditor($0) }, onComplete: completeItem, onAdd: { day in editor = EditorRequest(item: nil, selectedDay: day) })
            case .pending:
                pendingView
            case .all:
                libraryView
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(MeridianTheme.canvas)
    }

    private func completeItem(_ item: CalendarItem) {
        guard item.isEditable, !store.isBusy else { return }
        Task { _ = await store.complete(item) }
    }

    private var pendingView: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack(alignment: .firstTextBaseline) {
                    Text("待明确").font(MeridianTheme.heading)
                    Spacer()
                    Text("\(pendingItems.count)").monospacedDigit().foregroundStyle(MeridianTheme.secondary)
                }
                MeridianRule()
                if pendingItems.isEmpty {
                    AgendaEmptyState(symbol: "checkmark", title: "所有安排都已明确", detail: nil)
                        .frame(maxWidth: .infinity).padding(.vertical, 70)
                }
                ForEach(pendingItems) { item in
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text(item.title).font(.headline)
                            Spacer()
                            Button("补全安排") { openEditor(item) }.buttonStyle(MeridianActionStyle())
                        }
                        Text(itemSchedule(item)).font(.callout).foregroundStyle(MeridianTheme.secondary)
                        if !item.sourceText.isEmpty { Text(item.sourceText).font(.callout).textSelection(.enabled) }
                        Button("忽略此项") { Task { _ = await store.cancel(item) } }
                            .buttonStyle(.link).font(.caption).disabled(store.isBusy)
                    }.padding(18).meridianSurface()
                }
            }.frame(maxWidth: .infinity, alignment: .leading).padding(24)
        }
    }

    private var libraryView: some View {
        GeometryReader { geometry in
            let wide = geometry.size.width >= 850
            let showsReminder = geometry.size.width >= 1100
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    Text("全部事项").font(.system(size: 32, weight: .semibold)).tracking(-0.8)
                    Text("\(libraryItems.count)").font(.system(size: 17, design: .monospaced)).foregroundStyle(MeridianTheme.secondary)
                    Spacer()
                }.padding(.horizontal, 24).padding(.top, 24)
                HStack(spacing: 16) {
                    HStack(spacing: 8) {
                        Image(systemName: "magnifyingglass").foregroundStyle(MeridianTheme.secondary)
                        TextField("搜索事项", text: $search).textFieldStyle(.plain)
                    }.padding(10).frame(maxWidth: 360).meridianSurface(radius: 6)
                    Spacer(minLength: 0)
                    Picker("类型", selection: $libraryScope) {
                        Text("全部").tag("all")
                        Text("活动").tag("event")
                        Text("任务").tag("task")
                    }.labelsHidden().pickerStyle(.segmented).frame(width: 175)
                }.padding(.horizontal, 24).padding(.vertical, 18)
                MeridianRule().padding(.horizontal, 24)
                if libraryItems.isEmpty {
                    VStack(spacing: 10) {
                        Image(systemName: search.isEmpty ? "list.bullet.rectangle" : "magnifyingglass")
                            .font(.title).foregroundStyle(MeridianTheme.secondary)
                        Text(search.isEmpty ? "没有已收录的事项" : "没有匹配的事项").foregroundStyle(MeridianTheme.secondary)
                        if search.isEmpty { Button("新增事项") { openEditor(nil) } }
                    }.frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 24) {
                            librarySection("进行中", items: libraryItems.filter { $0.isEditable }, wide: wide, showsReminder: showsReminder)
                            librarySection("已结束", items: libraryItems.filter { !$0.isEditable }, wide: wide, showsReminder: showsReminder)
                        }.padding(24).frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
        }
    }

    @ViewBuilder private func librarySection(_ title: String, items: [CalendarItem], wide: Bool, showsReminder: Bool) -> some View {
        if !items.isEmpty {
            LazyVStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 12) {
                    MeridianSectionLabel(title: title, count: items.count).frame(maxWidth: .infinity, alignment: .leading)
                    if wide {
                        Text("类型").frame(width: 64, alignment: .leading)
                        Text("时间").frame(width: 220, alignment: .leading)
                        if showsReminder { Text("提醒").frame(width: 180, alignment: .leading) }
                        Color.clear.frame(width: 48, height: 1)
                    }
                }
                .font(.system(size: 11, weight: .medium)).foregroundStyle(MeridianTheme.secondary)
                .padding(.horizontal, 14).padding(.vertical, 11)
                .background(MeridianTheme.inset.opacity(0.45))
                ForEach(items) { item in
                    MeridianRule()
                    itemRow(item, wide: wide, showsReminder: showsReminder)
                        .padding(.horizontal, 14).padding(.vertical, wide ? 12 : 14)
                        .contextMenu { itemActions(item) }
                        .onTapGesture(count: 2) { if item.isEditable { openEditor(item) } }
                }
            }
            .meridianSurface(radius: 6)
        }
    }

    private var composer: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top, spacing: 12) {
                TextField("记一件事…", text: $input, axis: .vertical)
                    .textFieldStyle(.plain)
                    .font(.system(size: 15))
                    .lineLimit(1...4)
                    .focused($inputFocused)
                    .padding(.vertical, 7)
                Button(action: sendInput) {
                    if isSending { ProgressView().controlSize(.small).frame(width: 16, height: 16) }
                    else { Image(systemName: "arrow.up").font(.body.weight(.semibold)).frame(width: 16, height: 16) }
                }
                .buttonStyle(MeridianActionStyle(prominent: true))
                .disabled(isSending || input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !store.isConnected)
                .keyboardShortcut(.return, modifiers: .command)
                .help("提交（⌘↩）")
                .accessibilityLabel("提交文字")
            }
            MeridianRule()
            HStack(spacing: 9) {
                PushToTalkControl(recorder: recorder, enabled: recorder.canRecord)
                Picker("转写语言", selection: Binding(get: { recorder.language }, set: recorder.setLanguage)) {
                    ForEach(SpeechLanguage.allCases, id: \.self) { language in
                        Text(language == .en ? "EN" : "中文")
                            .accessibilityLabel(language.title)
                            .tag(language)
                            .disabled(!recorder.supportedLanguages.contains(language))
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .controlSize(.small)
                .frame(width: 79)
                .disabled(recorder.isPushToTalking)
                .help(recorder.supportedLanguages.contains(.en)
                      ? "选择转写语言，切换时会先发送当前监听片段"
                      : "当前服务只支持中文转写")
                Toggle("持续监听", isOn: Binding(
                    get: { recorder.isListening },
                    set: { recorder.setListening($0) }
                ))
                .toggleStyle(.switch)
                .controlSize(.small)
                .font(.system(size: 12))
                .disabled(!recorder.canRecord && !recorder.isListening)
                Spacer(minLength: 2)
                HStack(spacing: 4) {
                    if recorder.isRecording && !recorder.isSpeaking {
                        Image(systemName: "waveform").foregroundStyle(.red)
                    }
                    Text(voiceStatus).font(.caption)
                        .foregroundStyle(recorder.isRecording && !recorder.isSpeaking ? Color.red : MeridianTheme.secondary)
                }
            }
            if !replies.answer.isEmpty {
                // Split-view minimum sizing can propose almost zero width. Keep the
                // resulting wrapped height local to the reply, not the whole window.
                let answer = Text(replies.answer).font(.system(size: 15, weight: .medium))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                ViewThatFits(in: .vertical) {
                    answer.fixedSize(horizontal: false, vertical: true)
                    ScrollView { answer }.id(replies.answer)
                }
                .frame(maxHeight: 80, alignment: .topLeading)
                .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                CaptureSummary(store: store) { openWindow(id: "conversation") }
                SpokenToggle(replies: replies, english: recorder.language == .en)
            }
            if let error = voiceError {
                HStack {
                    Text(error).font(.caption).foregroundStyle(.red).textSelection(.enabled)
                    Button("报告…") { issue = CaptureIssue(stage: "录音或上传", actual: error) }.buttonStyle(.link)
                }
            } else if let warning = recorder.warningMessage, !warning.isEmpty {
                Text(warning).font(.caption).foregroundStyle(MeridianTheme.secondary)
            }
        }
        .padding(18)
        .meridianSurface(radius: 12)
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(inputFocused ? MeridianTheme.ink.opacity(0.35) : Color.clear, lineWidth: 1))
    }

    private var voiceStatus: String {
        if recorder.isSpeaking { return "播报中" }
        if recorder.isStarting { return "等待麦克风" }
        if recorder.isPushToTalking { return "录音中" }
        if recorder.queuedCount > 0 { return "上传中 · \(recorder.queuedCount) 段" }
        if recorder.isListening { return "监听中" }
        if !recorder.isVoiceEnabled { return "语音未连接" }
        if !recorder.supportedLanguages.contains(recorder.language) { return "请切换语言" }
        if let latest = store.audioUploads.first {
            switch latest.status {
            case "queued": return "等待转写"
            case "processing": return "转写中"
            case "failed", "interrupted": return "转写未完成"
            default: break
            }
        }
        return "语音就绪"
    }

    private var voiceError: String? {
        if let error = recorder.errorMessage, !error.isEmpty { return error }
        if let error = store.snapshot?.audio.error, !error.isEmpty { return error }
        if let upload = store.audioUploads.first, ["failed", "interrupted"].contains(upload.status), !upload.error.isEmpty {
            return upload.error
        }
        return nil
    }

    private var reminders: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label("提醒", systemImage: "bell.badge").font(.subheadline.weight(.semibold))
            ForEach(outstandingNotifications.prefix(3)) { notification in
                HStack(alignment: .top, spacing: 12) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(notification.title).font(.body.weight(.medium))
                        if !notification.message.isEmpty {
                            Text(notification.message).font(.caption).foregroundStyle(MeridianTheme.secondary).lineLimit(2)
                        }
                    }
                    Spacer(minLength: 10)
                    Button("知道了") { Task { _ = await store.acknowledge(notification) } }
                        .controlSize(.small).disabled(store.isBusy)
                        .help("确认提醒，不会完成事项")
                }
            }
            if outstandingNotifications.count > 3 {
                Text("还有 \(outstandingNotifications.count - 3) 条提醒").font(.caption).foregroundStyle(MeridianTheme.secondary)
            }
        }
        .padding(14)
        .background(MeridianTheme.surface)
        .clipShape(RoundedRectangle(cornerRadius: 9))
    }

    private func itemRow(_ item: CalendarItem, wide: Bool, showsReminder: Bool) -> some View {
        HStack(alignment: .center, spacing: 12) {
            HStack(alignment: .center, spacing: 12) {
                Button { Task { _ = await store.complete(item) } } label: {
                    Image(systemName: item.status == "completed" ? "checkmark.circle.fill" : item.status == "cancelled" ? "minus.circle" : "circle")
                        .font(.system(size: 19, weight: .light))
                        .foregroundStyle(MeridianTheme.secondary)
                }
                .buttonStyle(.plain)
                .disabled(!isEditable(item) || store.isBusy)
                .help("标记完成")
                .accessibilityLabel("完成\(item.title)")
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 8) {
                        Text(item.title).font(.system(size: 15, weight: .medium))
                            .strikethrough(item.status == "cancelled" || item.status == "completed")
                            .foregroundStyle(isEditable(item) ? MeridianTheme.ink : MeridianTheme.secondary)
                        if item.status == "needs_clarification" {
                            Text("待明确").font(.caption2).foregroundStyle(.orange)
                        }
                    }
                    if !wide {
                        HStack(spacing: 6) {
                        if let week = item.weekIndex {
                            Label("第 \(week) 周", systemImage: "repeat")
                        }
                        Image(systemName: item.kind == "task" ? "checklist" : "calendar")
                        Text(itemSchedule(item))
                    }
                        .font(.caption).foregroundStyle(MeridianTheme.secondary)
                    } else if let week = item.weekIndex {
                        Label("第 \(week) 周", systemImage: "repeat").font(.caption).foregroundStyle(MeridianTheme.secondary)
                    }
                    if !showsReminder, let reminder = item.remindAt {
                        Label(calendarDate(reminder, timezone: store.serverTimezone), systemImage: "bell")
                            .font(.system(size: 11)).foregroundStyle(MeridianTheme.secondary)
                    }
                    if let error = item.syncError, !error.isEmpty {
                        Text(error).font(.caption).foregroundStyle(.red).textSelection(.enabled)
                    }
                }
                Spacer(minLength: 8)
            }.frame(maxWidth: .infinity, alignment: .leading)
            if wide {
                Text(item.kind == "task" ? "任务" : "活动")
                    .font(.system(size: 12)).foregroundStyle(MeridianTheme.secondary)
                    .frame(width: 64, alignment: .leading)
                Text(itemSchedule(item)).font(.system(size: 12)).monospacedDigit()
                    .foregroundStyle(MeridianTheme.secondary)
                    .frame(width: 220, alignment: .leading)
                if showsReminder {
                    Text(item.remindAt.map { calendarDate($0, timezone: store.serverTimezone) } ?? "—")
                        .font(.system(size: 12)).monospacedDigit().foregroundStyle(MeridianTheme.secondary)
                        .frame(width: 180, alignment: .leading)
                }
            }
            HStack(spacing: 10) {
                if item.syncStatus == "pending" {
                    Image(systemName: "arrow.triangle.2.circlepath").foregroundStyle(MeridianTheme.secondary).help("待同步")
                } else if item.syncStatus == "error" {
                    Image(systemName: "exclamationmark.icloud").foregroundStyle(.red).help("同步失败")
                } else if item.syncStatus == "synced" {
                    Image(systemName: "checkmark.icloud").foregroundStyle(MeridianTheme.secondary).help("已同步")
                }
                if isEditable(item) || !item.sourceText.isEmpty || item.googleEventURL != nil || obsidian.offersNote(for: item) {
                    Menu { itemActions(item) } label: { Image(systemName: "ellipsis") }
                        .menuStyle(.borderlessButton).tint(MeridianTheme.secondary).fixedSize().help("更多操作")
                }
            }.frame(width: 48, alignment: .trailing)
        }
        .padding(.vertical, 3)
        .frame(minHeight: wide ? 34 : 44)
        .contentShape(Rectangle())
    }

    @ViewBuilder private func itemActions(_ item: CalendarItem) -> some View {
        if obsidian.offersNote(for: item) { ObsidianNoteButton(item: item) }
        if isEditable(item) {
            Button { openEditor(item) } label: { Label("编辑", systemImage: "pencil") }
            Button { Task { _ = await store.complete(item) } } label: { Label("完成", systemImage: "checkmark") }.disabled(store.isBusy)
            Button(role: .destructive) { Task { _ = await store.cancel(item) } } label: { Label("取消事项", systemImage: "xmark") }.disabled(store.isBusy)
        }
        if !item.sourceText.isEmpty {
            Button { showingSource = item } label: { Label("查看来源", systemImage: "text.quote") }
        }
        if let url = item.googleEventURL { Link("在日历中打开", destination: url) }
    }

    private var activity: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("近期记录").font(.headline)
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if store.history.isEmpty && store.transcripts.isEmpty {
                        Text("暂无记录").foregroundStyle(MeridianTheme.secondary)
                    }
                    ForEach(store.history.prefix(6)) { change in
                        HStack(alignment: .firstTextBaseline, spacing: 10) {
                            Text(change.summary).font(.callout)
                            Spacer(minLength: 8)
                            if let date = change.createdAt { Text(calendarTime(date, timezone: store.serverTimezone)).font(.caption).foregroundStyle(MeridianTheme.secondary) }
                            if change.canUndo {
                                Button("撤销") { Task { _ = await store.undo(change) } }.buttonStyle(.link).disabled(store.isBusy)
                            }
                        }
                    }
                    if !store.transcripts.isEmpty {
                        if !store.history.isEmpty { Divider() }
                        ForEach(store.transcripts.prefix(3)) { transcript in
                            VStack(alignment: .leading, spacing: 4) {
                                HStack {
                                    Text(transcript.text).font(.callout).lineLimit(3).textSelection(.enabled)
                                    Spacer(minLength: 8)
                                    Text(transcript.statusLabel).font(.caption).foregroundStyle(MeridianTheme.secondary)
                                }
                                if !transcript.error.isEmpty {
                                    Text(transcript.error).font(.caption).foregroundStyle(.red)
                                    Button("重试") { Task { _ = await store.retryTranscript(transcript) } }.buttonStyle(.link).disabled(store.isBusy)
                                }
                            }
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 10)
            }
        }
        .padding(18)
        .frame(width: 420, height: 240)
    }

    private func isEditable(_ item: CalendarItem) -> Bool { item.status == "active" || item.status == "needs_clarification" }
    private func itemSchedule(_ item: CalendarItem) -> String {
        if item.kind == "task" { return item.dueAt.map { "截止 \(calendarDate($0, timezone: store.serverTimezone))" } ?? "截止时间待定" }
        guard let start = item.startAt else { return item.scheduledDate.map { $0 + " · 时间待补" } ?? "时间待定" }
        let startText = calendarDate(start, timezone: store.serverTimezone)
        guard let end = item.endAt else { return startText }
        var calendar = Calendar(identifier: .gregorian); calendar.timeZone = store.serverTimezone
        return startText + " – " + (calendar.isDate(start, inSameDayAs: end) ? calendarTime(end, timezone: store.serverTimezone) : calendarDate(end, timezone: store.serverTimezone))
    }
    private func openEditor(_ item: CalendarItem?) { editor = EditorRequest(item: item) }
    private func sendInput() {
        let submitted = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !submitted.isEmpty, !isSending else { return }
        isSending = true
        Task {
            let success = await store.sendText(submitted, mode: "ptt")
            if success && input.trimmingCharacters(in: .whitespacesAndNewlines) == submitted { input = ""; showingCapture = false }
            isSending = false
        }
    }
}

struct PushToTalkControl: View {
    @ObservedObject var recorder: NativeAudioRecorder
    let enabled: Bool
    @State private var held = false

    var body: some View {
        Label(recorder.language == .en ? (recorder.isPushToTalking ? "Release to send" : "Hold to talk")
              : (recorder.isPushToTalking ? "松开结束" : "按住说话"), systemImage: "mic.fill")
            .font(.callout)
            .padding(.horizontal, 11)
            .padding(.vertical, 7)
            .background(recorder.isPushToTalking ? Color.accentColor.opacity(0.16) : Color.primary.opacity(0.05))
            .clipShape(RoundedRectangle(cornerRadius: 6))
            .contentShape(RoundedRectangle(cornerRadius: 6))
            .opacity(enabled || recorder.isPushToTalking ? 1 : 0.5)
            .gesture(DragGesture(minimumDistance: 0)
                .onChanged { _ in
                    guard enabled, !held else { return }
                    held = true; recorder.startPushToTalk()
                }
                .onEnded { _ in held = false; recorder.stopPushToTalk() }
            )
            .accessibilityAddTraits(.isButton)
            .accessibilityLabel(recorder.isPushToTalking ? "结束录音" : "开始主动录音")
            .accessibilityHint("按住录音，松开结束")
            .accessibilityAction {
                guard enabled || recorder.isPushToTalking else { return }
                if recorder.isPushToTalking { recorder.stopPushToTalk() } else { recorder.startPushToTalk() }
            }
            .help("按住录音，松开发送")
            .onDisappear { held = false; recorder.stopPushToTalk() }
            .onReceive(NotificationCenter.default.publisher(for: NSApplication.didResignActiveNotification)) { _ in held = false }
    }
}

private func calendarDate(_ date: Date, timezone: TimeZone) -> String {
    let formatter = DateFormatter(); formatter.locale = Locale(identifier: "zh_CN"); formatter.timeZone = timezone
    formatter.setLocalizedDateFormatFromTemplate("MMMd E HHmm")
    return formatter.string(from: date)
}

private func calendarTime(_ date: Date, timezone: TimeZone) -> String {
    let formatter = DateFormatter(); formatter.locale = Locale(identifier: "zh_CN"); formatter.timeZone = timezone
    formatter.dateFormat = "HH:mm"
    return formatter.string(from: date)
}

private func openCalendarSettings() {
    if !NSApp.sendAction(Selector(("showSettingsWindow:")), to: nil, from: nil) {
        NSApp.sendAction(Selector(("showPreferencesWindow:")), to: nil, from: nil)
    }
}
