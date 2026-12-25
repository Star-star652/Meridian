import SwiftUI

struct CalendarSettings: View {
    @EnvironmentObject var store: CalendarStore
    @EnvironmentObject var recorder: NativeAudioRecorder
    @EnvironmentObject var appleCalendar: AppleCalendarSync
    @EnvironmentObject var obsidian: ObsidianSync
    @State private var connecting = false
    @State private var appleCalendarActionPending = false
    @State private var attemptedAppleCalendarEnable = false

    var body: some View {
        Form {
            Section("连接") {
                Picker("连接方式", selection: $store.useBoard) {
                    Text("开发板").tag(true)
                    Text("手动地址").tag(false)
                }
                if store.useBoard {
                    LabeledContent("SSH 主机", value: store.boardHost)
                } else {
                    TextField("服务地址", text: $store.baseURLString).textFieldStyle(.roundedBorder)
                    SecureField("访问口令", text: $store.appToken).textFieldStyle(.roundedBorder)
                }
                HStack {
                    Text(store.statusText).foregroundStyle(MeridianTheme.secondary)
                    Spacer()
                    Button(connecting ? "连接中…" : "连接") {
                        connecting = true
                        Task { _ = await store.connect(); connecting = false }
                    }
                    .disabled(connecting)
                }
                if let error = store.errorMessage, !error.isEmpty {
                    Text(error).font(.caption).foregroundStyle(.red).textSelection(.enabled)
                }
                Text(store.useBoard ? "打开应用时通过 SSH 自动连接。" : "手动输入的口令只保留在本次运行中。")
                    .font(.caption).foregroundStyle(MeridianTheme.secondary)
            }
            Section("提醒") {
                Toggle("系统通知", isOn: Binding(
                    get: { store.notificationsEnabled },
                    set: { enabled in
                        if enabled { Task { await store.enableNotifications() } }
                        else { store.disableNotifications() }
                    }
                ))
                HStack {
                    Text("提醒仍会保留在应用内。")
                        .font(.caption).foregroundStyle(MeridianTheme.secondary)
                    Spacer()
                    Button("测试提醒") { Task { _ = await store.testReminder() } }
                        .disabled(!store.isConnected || store.isBusy)
                }
            }
            Section("苹果日历") {
                Toggle("同步到「Meridian」", isOn: Binding(
                    get: { appleCalendar.isEnabled },
                    set: { enabled in
                        if enabled { runAppleCalendarAction() }
                        else {
                            appleCalendar.disable()
                            attemptedAppleCalendarEnable = false
                        }
                    }
                ))
                .disabled(appleCalendar.isWorking || appleCalendarActionPending)
                Text("活动单向同步，截止任务留在本应用。优先存到「在我的 Mac 上」，其次使用系统默认日历账户。")
                    .font(.caption).foregroundStyle(MeridianTheme.secondary)
                if let message = appleCalendar.statusMessage, !message.isEmpty {
                    Text(message).font(.caption).foregroundStyle(MeridianTheme.secondary)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if appleCalendar.isEnabled || appleCalendar.isWorking || appleCalendarActionPending || attemptedAppleCalendarEnable {
                    HStack {
                        if appleCalendar.isWorking || appleCalendarActionPending {
                            ProgressView().controlSize(.small)
                            Text(appleCalendar.isEnabled ? "正在同步…" : "正在启用…").font(.caption).foregroundStyle(MeridianTheme.secondary)
                        }
                        Spacer()
                        Button(appleCalendar.isEnabled ? "立即同步" : "重试") { runAppleCalendarAction() }
                            .disabled(appleCalendar.isWorking || appleCalendarActionPending)
                    }
                }
            }
            Section("Obsidian") {
                if let vault = obsidian.vaultName {
                    LabeledContent("笔记库") {
                        Text(vault).lineLimit(1)
                        Button("更换…", action: obsidian.chooseVault)
                    }
                    Toggle("同步日程和关联笔记", isOn: Binding(get: { obsidian.isEnabled }, set: obsidian.setEnabled))
                    HStack {
                        Text(obsidian.statusText).font(.caption).foregroundStyle(MeridianTheme.secondary)
                        Spacer()
                        Button("立即同步", action: obsidian.refresh).disabled(!obsidian.isEnabled)
                    }
                    Text("Full Calendar Remastered 的本地 ICS 来源：\(obsidian.calendarRelativePath)")
                        .font(.caption).foregroundStyle(MeridianTheme.secondary).textSelection(.enabled)
                } else {
                    Button("选择笔记库…", action: obsidian.chooseVault)
                    if obsidian.statusText != "尚未选择笔记库" {
                        Text(obsidian.statusText).font(.caption).foregroundStyle(MeridianTheme.secondary)
                    }
                }
            }
            Section("语音") {
                HStack {
                    Text("本机麦克风")
                    Spacer()
                    Text(recorder.isRecording ? "正在采集" : "未录音").foregroundStyle(MeridianTheme.secondary)
                }
                Text("录音交给已连接的设备转写；主动开启后才会申请麦克风权限。")
                    .font(.caption).foregroundStyle(MeridianTheme.secondary)
                if recorder.isListening || recorder.isPushToTalking {
                    Button("停止录音") { recorder.stop() }
                }
            }
            if store.snapshot != nil {
                Section("当前服务") {
                    LabeledContent("模式", value: store.engineLabel)
                    LabeledContent("时区", value: store.serverTimezone.identifier)
                    LabeledContent("日历", value: store.snapshot?.settings.calendarMode == "google" ? "Google Calendar" : "本地日程")
                }
            }
        }
        .formStyle(.grouped)
        .scrollContentBackground(.hidden)
        .padding(12)
        .frame(width: 490, height: 640)
        .foregroundStyle(MeridianTheme.ink)
        .background(MeridianTheme.canvas)
    }

    private func runAppleCalendarAction() {
        guard !appleCalendar.isWorking, !appleCalendarActionPending else { return }
        attemptedAppleCalendarEnable = true
        appleCalendarActionPending = true
        Task {
            if appleCalendar.isEnabled { await appleCalendar.retry() }
            else { await appleCalendar.enable() }
            appleCalendarActionPending = false
        }
    }
}
