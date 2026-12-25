import SwiftUI

struct SpokenToggle: View {
    @ObservedObject var replies: VoiceReplies
    let english: Bool

    var body: some View {
        let label = english ? (replies.audible ? "Mute replies" : "Speak replies")
                            : (replies.audible ? "关闭播报" : "开启播报")
        Button { replies.audible.toggle() } label: {
            Image(systemName: replies.audible ? "speaker.wave.2.fill" : "speaker.slash")
                .frame(width: 26, height: 26)
                .foregroundStyle(replies.audible ? MeridianTheme.accent : MeridianTheme.secondary)
        }
        .buttonStyle(.plain).help(label).accessibilityLabel(label)
    }
}

/// Present the current exchange without the sidebar, activity feed, or unrelated events.
struct VoiceWindow: View {
    @ObservedObject var store: CalendarStore
    @ObservedObject var recorder: NativeAudioRecorder
    @ObservedObject var replies: VoiceReplies
    private var en: Bool { recorder.language == .en }
    private var status: String {
        if recorder.isSpeaking { return en ? "Speaking" : "播报中" }
        if recorder.isStarting { return en ? "Starting microphone…" : "正在打开麦克风…" }
        if recorder.isPushToTalking { return en ? "Listening…" : "正在听…" }
        if recorder.queuedCount > 0 { return en ? "Sending…" : "正在上传…" }
        if !store.isConnected { return en ? "Reconnecting…" : "正在重新连接…" }
        if !recorder.isVoiceEnabled { return en ? "Microphone unavailable" : "语音未连接" }
        if !recorder.supportedLanguages.contains(recorder.language) { return en ? "English unavailable" : "当前语言不可用" }
        if replies.busy { return en ? "Checking your calendar…" : "正在核对日程…" }
        if recorder.isListening { return en ? "Listening" : "监听中" }
        return ""
    }

    var body: some View {
        GeometryReader { geo in
            VStack(spacing: 18) {
                HStack(spacing: 16) {
                    Image(nsImage: MeridianArtwork.mark).resizable().scaledToFit().frame(width: 36, height: 36)
                    Text("Meridian").font(.system(size: 22, weight: .semibold))
                    Spacer()
                    Picker(en ? "Language" : "转写语言", selection: Binding(get: { recorder.language }, set: recorder.setLanguage)) {
                        ForEach(SpeechLanguage.allCases, id: \.self) { language in
                            Text(language == .en ? "EN" : "中文").tag(language)
                                .disabled(!recorder.supportedLanguages.contains(language))
                        }
                    }.labelsHidden().pickerStyle(.segmented).frame(width: 116).disabled(recorder.isPushToTalking)
                    SpokenToggle(replies: replies, english: en)
                    Button { replies.clear() } label: {
                        Image(systemName: "xmark.circle").frame(width: 24, height: 26)
                    }.buttonStyle(.plain).help(en ? "Clear display" : "清空显示")
                        .accessibilityLabel(en ? "Clear display" : "清空显示")
                }
                VStack(alignment: .leading, spacing: 18) {
                    if !replies.quote.isEmpty {
                        Text(replies.quote).font(.system(size: min(30, geo.size.width * 0.026)))
                            .lineLimit(3).foregroundStyle(MeridianTheme.secondary)
                    }
                    if !replies.answer.isEmpty {
                        Text(replies.answer).font(.system(size: min(62, geo.size.width * 0.045), weight: .medium))
                            .lineLimit(7).minimumScaleFactor(0.5).textSelection(.enabled)
                    } else if replies.quote.isEmpty {
                        Text(status.isEmpty ? (en ? "What’s next?" : "接下来做什么？") : status)
                            .font(.system(size: min(80, geo.size.width * 0.065), weight: .medium))
                            .lineLimit(2).minimumScaleFactor(0.6)
                    }
                    if let item = replies.draft, item.kind == "event", item.startAt != nil, item.endAt != nil,
                       store.items.contains(item) {
                        Button(en ? "Confirm meeting" : "确认日程") {
                            Task { await replies.confirm(item, in: store, english: en) }
                        }.buttonStyle(.borderedProminent).controlSize(.large)
                            .disabled(!store.isConnected || replies.busy)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
                if let error = recorder.errorMessage ?? recorder.warningMessage {
                    Text(error).font(.callout).lineLimit(2).foregroundStyle(MeridianTheme.accent)
                }
                MeridianRule()
                HStack(spacing: 12) {
                    PushToTalkControl(recorder: recorder, enabled: recorder.canRecord)
                    if recorder.isRecording && !recorder.isSpeaking {
                        Circle().fill(Color.red).frame(width: 8, height: 8)
                    }
                    if !replies.answer.isEmpty || !replies.quote.isEmpty {
                        Text(status).lineLimit(1).foregroundStyle(MeridianTheme.secondary)
                    }
                    Spacer()
                    Toggle(en ? "Continuous listening" : "持续监听", isOn: Binding(
                        get: { recorder.isListening }, set: recorder.setListening
                    )).toggleStyle(.switch).disabled(!recorder.canRecord && !recorder.isListening)
                }
            }
            .padding(.horizontal, max(28, geo.size.width * 0.055)).padding(.vertical, 28)
        }
        .frame(minWidth: 660, minHeight: 440)
        .foregroundStyle(MeridianTheme.ink).background(MeridianTheme.canvas)
    }
}
