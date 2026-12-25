import Foundation

struct CaptureEntry: Identifiable {
    let upload: AudioUploadReceipt?
    let transcript: CalendarTranscript?
    let items: [CalendarItem]

    private static func audioID(_ transcript: CalendarTranscript) -> String? {
        let prefix = "browser-audio:"
        guard let key = transcript.idempotencyKey, key.hasPrefix(prefix) else { return nil }
        return String(key.dropFirst(prefix.count))
    }

    static func recent(_ snapshot: CalendarSnapshot?, older: [CalendarTranscript] = []) -> [Self] {
        guard let snapshot else { return [] }
        let uploads = Dictionary(grouping: snapshot.audioUploads, by: \.requestID)
        let items = Dictionary(grouping: snapshot.items.compactMap { item in
            item.sourceTranscriptID.map { ($0, item) }
        }, by: { $0.0 })
        let byID = Dictionary(grouping: snapshot.items, by: \.id)
        var used = Set<String>()
        var ids = Set<String>()
        var entries = (snapshot.transcripts + older).filter { ids.insert($0.id).inserted }.map { transcript -> Self in
            let key = audioID(transcript)
            if let key { used.insert(key) }
            var linked = items[transcript.id]?.map { $0.1 } ?? []
            for action in transcript.actions ?? [] {
                if let id = action.itemID, !linked.contains(where: { $0.id == id }), let item = byID[id]?.first {
                    linked.append(item)
                }
            }
            return Self(upload: key.flatMap { uploads[$0]?.first }, transcript: transcript, items: linked)
        }
        entries += snapshot.audioUploads.filter { !used.contains($0.requestID) }.map {
            Self(upload: $0, transcript: nil, items: [])
        }
        return entries.sorted {
            let lhs = $0.date ?? .distantPast, rhs = $1.date ?? .distantPast
            return lhs == rhs ? $0.id > $1.id : lhs > rhs
        }
    }

    var id: String { upload?.requestID ?? transcript.flatMap(Self.audioID) ?? transcript?.id ?? "" }
    var date: Date? { transcript?.recordedAt ?? upload?.recordedAt }
    var isAudio: Bool { upload != nil || transcript.flatMap(Self.audioID) != nil }
    var isFailed: Bool {
        if let transcript { return transcript.status == "error" }
        return ["failed", "interrupted", "empty"].contains(upload?.status ?? "")
    }
    var isWorking: Bool {
        ["queued", "processing"].contains(transcript?.status ?? upload?.status ?? "")
    }
    var stage: String {
        if let transcript {
            switch transcript.status {
            case "queued": return "等待理解"
            case "processing": return "正在理解日程"
            case "dispatched": return "等待处理回执"
            case "error": return "日程处理失败"
            case "processed": return outcome.isEmpty ? "已处理" : (hasWrite ? "已更新日程" : "已完成判断")
            default: return "状态待确认"
            }
        }
        switch upload?.status {
        case "queued": return "已收到音频，等待转写"
        case "processing": return "正在转写语音"
        case "transcribed": return "语音已转写"
        case "failed": return "语音转写失败"
        case "interrupted": return "语音转写中断"
        case "empty": return "未听清这段语音"
        default: return "等待状态更新"
        }
    }
    private var hasWrite: Bool {
        if let actions = transcript?.actions, !actions.isEmpty { return actions.contains { $0.action != "existing" } }
        return transcript?.result.hasPrefix("已执行 ") == true || !items.isEmpty
    }
    var outcome: String {
        guard let transcript else { return "" }
        if let actions = transcript.actions, !actions.isEmpty {
            return actions.map { act in
                var line = act.label + " · " + (act.title ?? "日程")
                if let day = act.scheduledDate, act.startAt == nil && act.dueAt == nil { line += " · " + day + " 钟点待补" }
                return line
            }.joined(separator: "\n")
        }
        if let titles = transcript.relatedTitles, !titles.isEmpty {
            return (transcript.relation == "repeat" ? "重复片段 · " : "后续已补入 · ") + titles.joined(separator: "、")
        }
        let summary = transcript.summary
        for (key, label) in [("create_item", "已添加"), ("create_weekly_series", "已添加每周活动"),
                             ("update_item", "已修改"), ("cancel_item", "已取消"), ("set_reminder", "已调整提醒")] {
            let prefix = "已执行 " + key + "："
            if summary.hasPrefix(prefix) {
                let detail = String(summary.dropFirst(prefix.count))
                return label + " · " + detail + (key == "create_weekly_series" && items.count > 1 ? "（已生成 \(items.count) 场）" : "")
            }
        }
        if !items.isEmpty { return "已记录 · " + items[0].title }
        if transcript.status == "processed" && summary.hasPrefix("OpenClaw 评估已完成") { return "本次没有修改日程" }
        if ["processed", "error"].contains(transcript.status) { return summary }
        return ""
    }
    var changedSinceInput: [CalendarItem] {
        items.filter { item in
            guard let action = transcript?.actions?.last(where: { $0.itemID == item.id }) else { return false }
            return item.status != action.status || item.title != action.title || item.startAt != action.startAt || item.dueAt != action.dueAt || item.endAt != action.endAt
        }
    }
    func currentSummary(_ item: CalendarItem, in zone: TimeZone) -> String {
        let format = Date.FormatStyle(date: .abbreviated, time: .shortened, locale: Locale(identifier: "zh_CN"), timeZone: zone)
        let when = item.targetDate?.formatted(format) ?? item.scheduledDate
        return [item.title, item.isActive ? nil : item.statusLabel, when].compactMap { $0 }.joined(separator: " · ")
    }
    var problem: String {
        if let transcript { return transcript.error }
        return upload?.error ?? ""
    }
    var reference: String {
        [upload.map { "音频 " + $0.requestID }, transcript.map { "输入 " + $0.id }].compactMap { $0 }.joined(separator: "\n")
    }
}

struct CaptureIssue: Identifiable {
    let id = UUID()
    let stage: String
    var reference = ""
    var actual = ""
    var quote = ""
    var date: Date? = nil

    init(stage: String, actual: String = "") {
        self.stage = stage
        self.actual = actual
    }
    init(entry: CaptureEntry) {
        stage = entry.stage
        reference = entry.reference
        actual = [entry.outcome, entry.problem].filter { !$0.isEmpty }.joined(separator: "\n")
        quote = entry.transcript?.text ?? ""
        date = entry.date
    }
    func report(category: String, note: String, includeContent: Bool) -> String {
        var lines = ["Meridian 问题报告", "类别　" + category, "阶段　" + stage,
                     "报告时间　" + CalendarDates.string(Date())]
        if let date { lines.append("输入时间　" + CalendarDates.string(date)) }
        if !reference.isEmpty { lines.append(reference) }
        if includeContent {
            if !quote.isEmpty { lines.append("识别原文　" + quote) }
            if !actual.isEmpty { lines.append("实际结果　" + actual) }
        }
        if !note.isEmpty { lines.append("问题与预期　" + note) }
        return lines.joined(separator: "\n") + "\n"
    }
}
