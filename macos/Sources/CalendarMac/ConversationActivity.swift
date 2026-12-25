import SwiftUI
import AppKit
import UniformTypeIdentifiers

struct CaptureStatusLabel: View {
    let entry: CaptureEntry
    let connected: Bool
    var body: some View {
        HStack(spacing: 6) {
            if connected && entry.isWorking {
                ProgressView().controlSize(.small)
            } else {
                Image(systemName: entry.isFailed ? "exclamationmark.circle" : "text.bubble")
                    .foregroundStyle(entry.isFailed ? Color.orange : MeridianTheme.secondary)
            }
            Text(entry.stage).font(.callout.weight(.medium))
        }
    }
}

struct ConversationActivity: View {
    @ObservedObject var store: CalendarStore
    @State private var older: [CalendarTranscript] = []
    @State private var loading = false
    @State private var reachedEnd = false
    @State private var loadError = ""
    @State private var issue: CaptureIssue?
    @State private var expanded: Set<String> = []

    var body: some View {
        let entries = CaptureEntry.recent(store.snapshot, older: older)
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("对话动态").font(.system(size: 24, weight: .semibold))
                Spacer()
                Button("报告问题…") {
                    issue = CaptureIssue(stage: store.isConnected ? "使用 Meridian" : "连接服务",
                                         actual: store.errorMessage ?? "")
                }
                .buttonStyle(MeridianActionStyle())
            }.padding(24)
            if !store.isConnected {
                Label(store.lastUpdated == nil ? "正在等待连接" : "连接中断，显示上次收到的状态", systemImage: "antenna.radiowaves.left.and.right.slash")
                    .font(.callout).foregroundStyle(MeridianTheme.secondary).padding(.horizontal).padding(.bottom, 8)
                if let error = store.errorMessage { Text(error).font(.caption).textSelection(.enabled).padding(.horizontal).padding(.bottom, 8) }
            }
            MeridianRule().padding(.horizontal, 24)
            if entries.isEmpty {
                AgendaEmptyState(symbol: "waveform", title: "等待第一段对话", detail: nil)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        ForEach(entries) { entry in
                            VStack(alignment: .leading, spacing: 7) {
                                HStack {
                                    CaptureStatusLabel(entry: entry, connected: store.isConnected)
                                    Spacer()
                                    Text(entry.isAudio ? "语音" : "文字")
                                    if let date = entry.date {
                                        Text(date, format: Date.FormatStyle(date: .abbreviated, time: .standard, locale: Locale(identifier: "zh_CN"), timeZone: store.serverTimezone))
                                    }
                                }.font(.caption).foregroundStyle(MeridianTheme.secondary)
                                if let quote = entry.transcript?.text, !quote.isEmpty {
                                    Text(quote).font(.system(size: 14)).lineSpacing(4)
                                        .textSelection(.enabled).lineLimit(expanded.contains(entry.id) ? nil : 2)
                                }
                                if !entry.outcome.isEmpty {
                                    Label(entry.outcome, systemImage: "calendar").font(.callout)
                                        .foregroundStyle(Color.accentColor).textSelection(.enabled)
                                }
                                if let actions = entry.transcript?.actions {
                                    ForEach(Array(actions.enumerated()), id: \.offset) { _, action in
                                        if let date = action.startAt ?? action.dueAt {
                                            Text((action.title ?? "日程") + " · " + date.formatted(Date.FormatStyle(date: .abbreviated, time: .shortened, locale: Locale(identifier: "zh_CN"), timeZone: store.serverTimezone)))
                                                .font(.caption).foregroundStyle(MeridianTheme.secondary)
                                        }
                                    }
                                }
                                ForEach(entry.changedSinceInput) { item in
                                    Text("当前安排　" + entry.currentSummary(item, in: store.serverTimezone))
                                        .font(.callout).textSelection(.enabled)
                                }
                                if let t = entry.transcript, let start = t.startedAt, let received = t.createdAt {
                                    let wait = Int(max(0, start.timeIntervalSince(received)))
                                    let took = t.finishedAt.map { " · 处理 " + String(Int(max(0, $0.timeIntervalSince(start)))) + " 秒" } ?? ""
                                    Text("排队 " + String(wait) + " 秒" + took).font(.caption).foregroundStyle(MeridianTheme.secondary)
                                }
                                if !entry.problem.isEmpty { Text(entry.problem).font(.callout).foregroundStyle(.orange).textSelection(.enabled) }
                                HStack(spacing: 14) {
                                    if let text = entry.transcript?.text, text.count > 45 {
                                        Button(expanded.contains(entry.id) ? "收起原话" : "展开原话") {
                                            if !expanded.insert(entry.id).inserted { expanded.remove(entry.id) }
                                        }
                                    }
                                    Button("报告这条记录…") { issue = CaptureIssue(entry: entry) }
                                    if let t = entry.transcript, t.status == "error" && entry.outcome.isEmpty {
                                        Button("重试理解") { Task { _ = await store.retryTranscript(t) } }
                                            .disabled(!store.isConnected || store.isBusy)
                                    }
                                }.buttonStyle(.link).font(.caption)
                            }.frame(maxWidth: .infinity, alignment: .leading).padding(16).meridianSurface(radius: 8)
                        }
                        if !loadError.isEmpty { Text(loadError).foregroundStyle(.orange) }
                        if !reachedEnd, store.transcripts.count == 100, let cursor = older.last?.id ?? store.transcripts.last?.id {
                            Button("查看更早的对话") {
                                loading = true
                                Task {
                                    defer { loading = false }
                                    do {
                                        let page = try await store.olderTranscripts(before: cursor)
                                        older.append(contentsOf: page)
                                        reachedEnd = page.count < 100
                                        loadError = ""
                                    } catch { loadError = error.localizedDescription }
                                }
                            }.disabled(loading || !store.isConnected).padding(.vertical)
                        }
                    }.padding(24)
                }
            }
        }
        .onChange(of: store.connectedURLString) { _ in older = []; reachedEnd = false; loadError = "" }
        .sheet(item: $issue) { CaptureReportView(issue: $0) }
        .frame(minWidth: 420, minHeight: 260)
        .foregroundStyle(MeridianTheme.ink)
        .background(MeridianTheme.canvas)
    }
}

struct CaptureReportView: View {
    let issue: CaptureIssue
    @Environment(\.dismiss) private var dismiss
    @State private var category = "其他问题"
    @State private var note = ""
    @State private var includeContent = false
    @State private var feedback = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 13) {
            Text("报告问题").font(.system(size: 24, weight: .semibold))
            Text(issue.stage).foregroundStyle(MeridianTheme.secondary)
            Picker("问题类型", selection: $category) {
                ForEach(["录音或上传", "转写有误", "理解有误", "日程变更有误", "连接或同步", "其他问题"], id: \.self) { Text($0) }
            }
            Text("哪里出错了？你希望得到什么结果？").font(.callout)
            TextEditor(text: $note).font(.body).frame(height: 72)
                .scrollContentBackground(.hidden).padding(8).meridianSurface(radius: 7)
                .accessibilityLabel("问题描述与预期")
            if !issue.quote.isEmpty || !issue.actual.isEmpty {
                Toggle("附上这条记录的原文和实际结果", isOn: $includeContent)
                if includeContent {
                    ScrollView { Text([issue.quote, issue.actual].filter { !$0.isEmpty }.joined(separator: "\n"))
                        .frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled) }
                        .frame(maxHeight: 75).font(.caption)
                }
            }
            HStack {
                Text(feedback.isEmpty ? "报告可复制或保存到本机。" : feedback).font(.caption).foregroundStyle(MeridianTheme.secondary)
                Spacer()
            }
            HStack {
                Button("完成") { dismiss() }.keyboardShortcut(.cancelAction)
                Spacer()
                Button("复制报告") {
                    NSPasteboard.general.clearContents()
                    feedback = NSPasteboard.general.setString(contents, forType: .string) ? "已复制，可粘贴到反馈对话。" : "复制失败，请保存为文件。"
                }
                Button("存为文件…") { save() }.keyboardShortcut(.defaultAction)
            }
        }.padding(24).frame(width: 460).foregroundStyle(MeridianTheme.ink).background(MeridianTheme.canvas)
    }
    private var contents: String { issue.report(category: category, note: note, includeContent: includeContent) }
    private func save() {
        let panel = NSSavePanel()
        panel.allowedContentTypes = [.plainText]
        panel.nameFieldStringValue = "Meridian-问题报告-\(issue.id.uuidString.prefix(8)).txt"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do { try contents.write(to: url, atomically: true, encoding: .utf8); feedback = "已保存 " + url.lastPathComponent }
        catch { feedback = error.localizedDescription }
    }
}

struct CaptureSummary: View {
    @ObservedObject var store: CalendarStore
    let show: () -> Void
    var body: some View {
        let entries = CaptureEntry.recent(store.snapshot)
        let pending = entries.filter(\.isWorking)
        let focus = pending.first(where: { $0.transcript?.status == "processing" }) ?? pending.first ?? entries.first
        Button(action: show) {
            HStack(spacing: 7) {
                Image(systemName: "text.bubble")
                if let focus {
                    Text(store.isConnected ? (focus.isWorking || focus.outcome.isEmpty ? focus.stage : (focus.changedSinceInput.first.map { focus.currentSummary($0, in: store.serverTimezone) } ?? focus.outcome)) : "已断开 · 上次记录")
                        .lineLimit(1)
                    if let quote = focus.transcript?.text, focus.isWorking { Text(quote).lineLimit(1).foregroundStyle(MeridianTheme.secondary) }
                    let waiting = entries.filter { $0.transcript?.status == "queued" }.count
                    if waiting > 0 { Text("排队 " + String(waiting) + " 段").fixedSize() }
                } else { Text("对话动态") }
                Spacer()
                Image(systemName: "chevron.right")
            }.font(.system(size: 11)).foregroundStyle(MeridianTheme.secondary).contentShape(Rectangle())
        }.buttonStyle(.plain).help("展开对话进度和结果")
    }
}
