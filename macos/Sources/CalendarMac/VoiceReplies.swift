import AVFoundation
import Combine
import SwiftUI

/// Format only server receipts. Never infer a successful change from the user's wording.
enum VoiceResponse {
    static func note(title: String, response: MemoryResponse) -> String? {
        guard response.status?.enabled == true, let cards = response.cards else { return nil }
        func key(_ s: String) -> String {
            s.split(whereSeparator: \.isWhitespace).joined(separator: " ").lowercased()
        }
        guard !key(title).isEmpty else { return nil }
        let matches = cards.filter { $0.kind == "event" && $0.confirmed == 1 && key($0.label) == key(title) }
        guard matches.count == 1, let detail = matches.first?.detail, !key(detail).isEmpty, detail.count <= 64 else { return nil }
        return detail
    }

    static func title(_ t: CalendarTranscript) -> String? {
        guard t.mode == "ptt", t.status == "processed", t.relation == "agenda_read",
              let data = t.result.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String:Any] else { return nil }
        return obj["event_title"] as? String
    }

    static func sentence(_ t: CalendarTranscript, zone: TimeZone, english: Bool) -> String {
        if t.status == "error" { return english ? "I couldn't verify that change. Check the calendar." : "未能核实结果，请查看日程。" }
        if t.relation == "agenda_read" || t.relation == "target_check" { return t.summary }
        guard let a = t.actions?.first else {
            if t.summary.hasPrefix("Which event") || !english { return t.summary }
            if t.summary.contains("同一时段") { return "There's already a meeting at that time." }
            if t.summary.contains("请明确") { return "Which event do you mean? Please repeat its title and time." }
            return "I have no confirmed calendar changes to report."
        }
        if let count = t.actions?.count, count > 1 {
            return english ? "I received \(count) calendar updates. Check the details in the activity log." : "收到 \(count) 项日程操作，请查看对话动态。"
        }
        let title = a.title ?? (english ? "Event" : "事项")
        if a.action == "cancel" { return english ? "Cancelled \(title)." : "已取消\(title)。" }
        if a.action == "existing" && a.status != "needs_clarification" {
            return english ? "\(title) is already on the calendar." : "\(title)已有记录。"
        }
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: english ? "en_US_POSIX" : "zh_CN")
        fmt.timeZone = zone
        fmt.dateFormat = english ? "EEE, MMM d 'at' h:mm a" : "M月d日 HH:mm"
        let time = a.startAt ?? a.dueAt
        let date = time.map(fmt.string(from:)) ?? a.scheduledDate
        var when = date.map { (english ? ", " : "，") + $0 } ?? ""
        if let start = a.startAt, let end = a.endAt, end > start {
            var cal = Calendar(identifier: .gregorian)
            cal.timeZone = zone
            if cal.isDate(start, inSameDayAs: end) { fmt.dateFormat = english ? "h:mm a" : "HH:mm" }
            when += (english ? " to " : " 至 ") + fmt.string(from:end)
            fmt.dateFormat = english ? "EEE, MMM d 'at' h:mm a" : "M月d日 HH:mm"
        }
        if a.status == "needs_clarification" {
            return english ? "In Review: \(title)\(when). No reminder yet." : "\(title)\(when)，待确认，未设提醒。"
        }
        var text = english ? "\(title)\(when)." : "\(a.label)：\(title)\(when)。"
        if let alert = a.remindAt {
            var cal = Calendar(identifier: .gregorian)
            cal.timeZone = zone
            if let time, cal.isDate(alert, inSameDayAs: time) { fmt.dateFormat = english ? "h:mm a" : "HH:mm" }
            let stamp = fmt.string(from:alert)
            text += english ? " Reminder at \(stamp)." : "提醒时间是\(stamp)。"
        }
        return text
    }
}

/// A later clip can finish first, or contain just an acknowledgement.
/// Keep the earlier local request until its own receipt is available.
struct PassiveReceipts {
    private var pending: [(key: String, language: String?, demo: Bool, expiry: Date)] = []

    mutating func track(_ key: String, language: String?, demo: Bool = false) {
        if pending.count >= 32 { pending.removeFirst() }
        pending.append((key, language, demo && language == "en", Date().addingTimeInterval(45)))
    }

    mutating func take(_ rows: [CalendarTranscript], zone: TimeZone = .current) -> (CalendarTranscript, String?, MeetingDemo?)? {
        let now = Date()
        pending.removeAll { $0.expiry < now }
        for i in pending.indices.reversed() {
            let input = pending[i]
            guard let t = rows.first(where: { $0.idempotencyKey == input.key && $0.mode == "passive" }) else { continue }
            // Match the local recording as soon as Whisper produces text, independently of model completion.
            if input.demo, let plan = MeetingDemo(t, zone: zone) {
                pending.removeFirst(i + 1)
                return (t, input.language, plan)
            }
            guard t.status == "processed" || t.status == "error" else { continue }
            guard t.status == "processed", t.actions?.first != nil else {
                pending.remove(at: i)
                continue
            }
            pending.removeFirst(i + 1)
            return (t, input.language, nil)
        }
        return nil
    }
}

@MainActor
final class VoiceReplies: NSObject, ObservableObject, AVSpeechSynthesizerDelegate {
    @Published private(set) var answer = ""
    @Published private(set) var quote = ""
    @Published private(set) var draft: CalendarItem?
    @Published private(set) var busy = false
    @Published var audible = false { didSet { if !audible { silence() } } }
    private let synth = AVSpeechSynthesizer()
    private weak var recorder: NativeAudioRecorder?
    private var currentSpeech: AVSpeechUtterance?
    private var guardTimer: Task<Void,Never>?
    private var work: Task<Void,Never>?
    private var passive = PassiveReceipts()
    private var observer: AnyCancellable?
    private var lastKey = ""
    private var service = ""

    func start(store: CalendarStore, recorder: NativeAudioRecorder, memory: PersonalMemory) {
        self.recorder = recorder
        synth.delegate = self
        store.onServiceChange = { [weak self] in self?.clear() }
        observer = store.$snapshot.sink { [weak self, weak store] snapshot in
            guard let self, let store, let snapshot, !self.busy,
                  self.service == store.connectedURLString,
                  let (t, language, plan) = self.passive.take(snapshot.transcripts, zone: store.serverTimezone) else { return }
            if let plan, store.meetingDemo {
                self.showMeeting(plan, in: store)
                return
            }
            guard t.actions?.first != nil else { return }
            let english = language.map { $0 == "en" } ?? (t.text.range(of: "[A-Za-z]{2,}", options:.regularExpression) != nil)
            let action = t.actions?.first
            self.draft = (t.actions?.count == 1 && action?.status == "needs_clarification")
                ? snapshot.items.first { $0.id == action?.itemID && $0.status == "needs_clarification" } : nil
            self.quote = t.text
            self.answer = VoiceResponse.sentence(t, zone: store.serverTimezone, english: english)
        }
        store.onLocalInput = { [weak self, weak store, weak memory] key, language, mode in
            guard let self, let store, let memory, key != self.lastKey else { return }
            let active = mode == "ptt"
            if !active && self.busy { return }
            self.lastKey = key
            self.service = store.connectedURLString
            if !active {
                self.passive.track(key, language: language, demo: store.meetingDemo)
                return
            }
            self.passive = PassiveReceipts()
            self.work?.cancel()
            self.busy = true; self.answer = ""; self.quote = ""; self.draft = nil
            self.work = Task { [weak self] in
                guard let self else { return }
                let until = Date().addingTimeInterval(45)
                while Date() < until {
                    if Task.isCancelled || self.service != store.connectedURLString { return }
                    if let t = store.transcripts.first(where: { $0.idempotencyKey == key }) {
                        self.quote = t.text
                        if t.status == "processed" || t.status == "error" {
                            let english = language.map { $0 == "en" } ?? (t.text.range(of: "[A-Za-z]{2,}", options:.regularExpression) != nil)
                            let action = t.actions?.first
                            self.draft = (t.actions?.count == 1 && action?.status == "needs_clarification")
                                    ? store.items.first { $0.id == action?.itemID && $0.status == "needs_clarification" } : nil
                            self.quote = t.text
                            var line = VoiceResponse.sentence(t,zone:store.serverTimezone,english:english)
                            self.answer = line
                            if let title = VoiceResponse.title(t),
                               ["nvidia@meridian-edge"].contains(store.deviceBoardHost ?? "") {
                                // A slow/offline memory host must never hold up the calendar.
                                self.noteResult = nil
                                let note = Task { [weak self] in
                                    let value = await memory.note(for:title)
                                    if !Task.isCancelled { self?.noteResult = (key,value) }
                                }
                                for _ in 0..<18 {
                                    if Task.isCancelled || self.service != store.connectedURLString { note.cancel(); return }
                                    if let result = self.noteResult, result.key == key {
                                        if let detail = result.value { line += " " + detail }
                                        break
                                    }
                                    try? await Task.sleep(nanoseconds:50_000_000)
                                }
                                note.cancel()
                            }
                            guard !Task.isCancelled, self.service == store.connectedURLString else { return }
                            self.answer = line
                            self.busy = false
                            if language != nil && self.audible && store.isConnected {
                                self.speak(line, english:english)
                            }
                            return
                        }
                    } else if let receipt = store.audioUploads.first(where: { "browser-audio:" + $0.requestID == key }),
                              ["empty","failed","interrupted"].contains(receipt.status) {
                        self.answer = language == "en" ? "I couldn't hear that clearly. Please try again." : "未能识别，请再说一次。"
                        self.busy = false
                        return
                    }
                    do { try await Task.sleep(nanoseconds:400_000_000) } catch { return }
                    if store.isConnected { await store.refresh() }
                }
                if self.lastKey == key {
                    self.busy = false
                    self.answer = language == "en" ? "Still waiting. Check the activity log." : "仍未收到回执，请查看对话动态。"
                }
            }
        }
    }
    private var noteResult: (key:String, value:String?)?

    private func showMeeting(_ plan: MeetingDemo, in store: CalendarStore) {
        busy = true
        quote = plan.quote
        draft = nil
        answer = ""
        work = Task { [weak self, weak store] in
            guard let self, let store, !Task.isCancelled, self.service == store.connectedURLString else { return }
            defer { if !Task.isCancelled { self.busy = false } }
            do {
                let item = try await store.saveMeetingDemo(plan)
                guard !Task.isCancelled, self.service == store.connectedURLString else { return }
                if item.status == "needs_clarification" {
                    self.draft = item
                    let day = DateFormatter()
                    day.locale = Locale(identifier: "en_US_POSIX")
                    day.timeZone = store.serverTimezone
                    day.dateFormat = "EEE, MMM d"
                    self.answer = "In Review: \(item.title), \(day.string(from: plan.start)) at 7:00 PM to 8:00 PM."
                        + (item.remindAt == nil ? " No reminder yet." : "")
                } else {
                    self.answer = "Project meeting is already on the calendar."
                }
            } catch {
                if !Task.isCancelled { self.answer = "I couldn't verify the meeting. Check the calendar." }
            }
        }
    }

    func clear() {
        passive = PassiveReceipts()
        work?.cancel()
        silence()
        lastKey = ""; busy = false; quote = ""; answer = ""; draft = nil; noteResult = nil
    }

    func confirm(_ item: CalendarItem, in store: CalendarStore, english: Bool) async {
        guard !busy, draft == item, store.isConnected, store.connectedURLString == service,
              store.items.contains(item), let start = item.startAt, item.endAt != nil, item.kind == "event" else { return }
        let previous = lastKey
        busy = true
        var edit = ItemDraft(item:item)
        edit.status = "active"
        edit.hasReminder = true
        edit.reminderChanged = true
        edit.remindAt = item.remindAt ?? start
        let ok = await store.updateItem(item,draft: edit)
        guard previous == lastKey else { return }
        busy = false
        draft = nil
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: english ? "en_US_POSIX" : "zh_CN")
        fmt.timeZone = store.serverTimezone
        fmt.dateFormat = english ? "EEE, MMM d 'at' h:mm a" : "M月d日 HH:mm"
        let stamp = fmt.string(from:start)
        answer = ok ? (english ? "\(item.title) confirmed for \(stamp)." : "已确认\(item.title)，\(stamp)。")
                    : (english ? "Please check this draft in Review." : "请到待明确核对这条安排。")
    }

    private func speak(_ text:String, english:Bool) {
        guard !text.isEmpty, currentSpeech == nil, recorder?.setSpeaking(true) == true else { return }
        let line = AVSpeechUtterance(string:String(text.prefix(300)))
        line.voice = AVSpeechSynthesisVoice(language:english ? "en-US" : "zh-CN")
        line.rate = AVSpeechUtteranceDefaultSpeechRate
        currentSpeech = line
        synth.speak(line)
        guardTimer = Task { [weak self] in
            do { try await Task.sleep(nanoseconds:35_000_000_000) } catch { return }
            self?.silence()
        }
    }

    private func silence() {
        guard currentSpeech != nil else { return }
        currentSpeech = nil
        guardTimer?.cancel()
        synth.stopSpeaking(at:.immediate)
        recorder?.setSpeaking(false)
    }
    private func finished(_ utterance: AVSpeechUtterance) {
        guard currentSpeech === utterance else { return }
        currentSpeech = nil; guardTimer?.cancel()
        recorder?.setSpeaking(false)
    }
    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        Task { @MainActor in self.finished(utterance) }
    }
    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        Task { @MainActor in self.finished(utterance) }
    }
}

