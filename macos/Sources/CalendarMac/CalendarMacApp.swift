import AppKit
import Combine
import EventKit
import SwiftUI

enum MeridianArtwork {
    static let mark = bundledImage("MeridianMark") ?? NSWorkspace.shared.icon(forFile: Bundle.main.bundlePath)
    static let menuIcon: NSImage = {
        guard let image = bundledImage("MeridianMenuTemplate@2x") ?? bundledImage("MeridianMenuTemplate") else {
            return mark
        }
        image.size = NSSize(width: 18, height: 18)
        image.isTemplate = true
        return image
    }()

    private static func bundledImage(_ name: String) -> NSImage? {
        Bundle.main.url(forResource: name, withExtension: "png").flatMap { NSImage(contentsOf: $0) }
    }
}

@MainActor
final class CalendarAppDelegate: NSObject, NSApplicationDelegate, ObservableObject {
    let store: CalendarStore
    let recorder: NativeAudioRecorder
    let appleCalendar = AppleCalendarSync(provider: AppleCalendarProvider())
    let obsidian = ObsidianSync()
    let memory = PersonalMemory()
    let replies = VoiceReplies()
    private var audioAvailability: AnyCancellable?
    private var calendarSnapshot: AnyCancellable?
    private var calendarChanges: AnyCancellable?

    override init() {
        let store = CalendarStore()
        self.store = store
        recorder = NativeAudioRecorder(upload: { data, mode, date, requestID, language in
            store.trackVoiceInput(requestID, language: language.rawValue, mode: mode)
            try await store.uploadAudio(data, mode: mode, recordedAt: date, requestID: requestID, language: language)
        })
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.applicationIconImage = MeridianArtwork.mark
        memory.start(store)
        replies.start(store: store, recorder: recorder, memory: memory)
        audioAvailability = store.$snapshot.combineLatest(store.$isConnected)
            .map { snapshot, connected in connected ? snapshot?.audio : nil }
            .removeDuplicates()
            .sink { [weak self] audio in self?.recorder.setAudioAvailability(audio) }
        calendarSnapshot = store.$snapshot.combineLatest(store.$isConnected)
            .sink { [weak self] snapshot, connected in
                guard let self else { return }
                let items = connected ? snapshot?.items : nil
                let service = self.store.connectedURLString
                self.obsidian.update(items: items, service: service)
                self.appleCalendar.update(items: items, service: service)
            }
        calendarChanges = NotificationCenter.default.publisher(for: .EKEventStoreChanged)
            .debounce(for: .milliseconds(500), scheduler: RunLoop.main)
            .sink { [weak self] _ in self?.appleCalendar.calendarDidChange() }
        let arguments = CommandLine.arguments
        func option(_ name: String) -> String? {
            guard let index = arguments.firstIndex(of: name), arguments.indices.contains(index + 1) else { return nil }
            return arguments[index + 1]
        }
        var input = stat()
        if let value = option("--board-port"), let port = UInt16(value), port >= 1024 {
            if let host = option("--board-host") {
                store.selectBoard(host: host, port: port)
                Task { _ = await store.connect(); store.startPolling() }
                return
            }
            // Compatibility with previous launchers that passed a token through stdin.
            if fstat(STDIN_FILENO, &input) == 0, (input.st_mode & S_IFMT) == S_IFIFO,
               let token = readLine(), !token.isEmpty {
                store.baseURLString = "http://127.0.0.1:\(port)"
                Task { _ = await store.connect(legacyToken: token); store.startPolling() }
                return
            }
        }
        store.startPolling()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationWillTerminate(_ notification: Notification) {
        replies.clear()
        recorder.shutdown()
        memory.stop()
        store.stopPolling()
    }
}

@main
struct CalendarMacApp: App {
    @NSApplicationDelegateAdaptor(CalendarAppDelegate.self) private var appDelegate
    private let accent = MeridianTheme.accent

    var body: some Scene {
        Window("Meridian", id: "agenda") {
            CalendarWindow()
                .environmentObject(appDelegate.store)
                .environmentObject(appDelegate.recorder)
                .environmentObject(appDelegate.replies)
                .environmentObject(appDelegate.obsidian)
                .environment(\.locale, Locale(identifier: "zh_CN"))
                .tint(accent).accentColor(accent)
        }
        .defaultSize(width: 1080, height: 720)

        Window("Meridian", id: "voice") {
            VoiceWindow(store: appDelegate.store, recorder: appDelegate.recorder, replies: appDelegate.replies)
                .tint(accent)
        }
        .defaultSize(width: 900, height: 560)

        Window("对话动态", id: "conversation") {
            ConversationActivity(store: appDelegate.store)
                .environment(\.locale, Locale(identifier: "zh_CN")).tint(accent).accentColor(accent)
        }
        .defaultSize(width: 580, height: 540)

        Window("个人记忆", id: "memory") {
            PersonalMemoryView(memory: appDelegate.memory, model: appDelegate.store.modelService)
                .environment(\.locale, Locale(identifier: "zh_CN")).tint(accent).accentColor(accent)
        }
        .defaultSize(width: 640, height: 610)

        Window("我的设备", id: "devices") {
            DeviceConnectionsView(store: appDelegate.store, service: appDelegate.store.modelService)
                .environment(\.locale, Locale(identifier: "zh_CN")).tint(accent).accentColor(accent)
        }
        .defaultSize(width: 560, height: 430)
        .windowResizability(.contentSize)

        Settings {
            CalendarSettings()
                .environmentObject(appDelegate.store)
                .environmentObject(appDelegate.recorder)
                .environmentObject(appDelegate.appleCalendar)
                .environmentObject(appDelegate.obsidian)
                .environment(\.locale, Locale(identifier: "zh_CN"))
                .tint(accent).accentColor(accent)
        }

        MenuBarExtra {
            CalendarMenu(recorder: appDelegate.recorder, store: appDelegate.store)
        } label: {
            CalendarMenuLabel(recorder: appDelegate.recorder)
        }
    }
}

private struct CalendarMenu: View {
    @Environment(\.openWindow) private var openWindow
    @ObservedObject var recorder: NativeAudioRecorder
    @ObservedObject var store: CalendarStore

    var body: some View {
        Button("打开 Meridian") {
            openWindow(id: "agenda")
            NSApp.activate(ignoringOtherApps: true)
        }
        Button("对话动态") {
            openWindow(id: "conversation")
            NSApp.activate(ignoringOtherApps: true)
        }
        Toggle("持续监听", isOn: Binding(get: { recorder.isListening }, set: { recorder.setListening($0) }))
            .disabled(!recorder.canRecord && !recorder.isListening)
        Button("切换至\(recorder.language == .zh ? "英语" : "中文")转写") {
            recorder.setLanguage(recorder.language == .zh ? .en : .zh)
        }
        .disabled(recorder.isPushToTalking || !recorder.supportedLanguages.contains(recorder.language == .zh ? .en : .zh))
        Toggle("会议演示 · Should we", isOn: $store.meetingDemo)
            .disabled(recorder.isRecording || recorder.queuedCount > 0)
        Divider()
        Button("退出 Meridian") { NSApp.terminate(nil) }.keyboardShortcut("q")
    }
}

private struct CalendarMenuLabel: View {
    @ObservedObject var recorder: NativeAudioRecorder

    var body: some View {
        HStack(spacing: 3) {
            Image(nsImage: MeridianArtwork.menuIcon)
                .renderingMode(.template)
                .resizable()
                .frame(width: 18, height: 18)
            if recorder.isRecording {
                Image(systemName: "waveform")
                    .font(.system(size: 10, weight: .semibold))
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(recorder.isRecording ? "Meridian，正在录音" : "Meridian")
        .help(recorder.isRecording ? "Meridian · 正在录音" : "Meridian")
    }
}
