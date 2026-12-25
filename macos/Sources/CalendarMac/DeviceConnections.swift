import SwiftUI

private struct ModelConnection: Decodable {
    enum Status: String, Decodable {
        case reachable, missingModel, unreachable, unverified
    }

    let status: Status
    let model: String?
    let endpoint: String?
    let peer: String?
    let peerName: String?

    static func read(from host: String) async -> Self? {
        guard let script = Bundle.main.url(forResource: "board-diagnostics", withExtension: "sh") else { return nil }
        return await Task.detached(priority: .utility) {
            let process = Process()
            let output = Pipe()
            process.executableURL = URL(fileURLWithPath: "/bin/bash")
            process.arguments = [script.path, host]
            process.standardOutput = output
            process.standardError = FileHandle.nullDevice
            do { try process.run() } catch { return nil }

            let timeout = DispatchWorkItem {
                if process.isRunning { process.terminate() }
            }
            DispatchQueue.global().asyncAfter(deadline: .now() + 10, execute: timeout)
            defer { timeout.cancel() }
            let data = output.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            guard process.terminationStatus == 0 else { return nil }
            return try? JSONDecoder().decode(Self.self, from: data)
        }.value
    }
}

@MainActor
struct DeviceConnectionsView: View {
    @ObservedObject var store: CalendarStore
    @ObservedObject var service: ModelService
    @State private var refreshRequest = 0
    @State private var model: ModelConnection?
    @State private var checkedAt: Date?

    private struct Probe: Equatable {
        let host: String
        let refreshRequest: Int
    }

    private var engine: String? { store.snapshot?.settings.engine }

    private var probe: Probe? {
        guard store.isConnected, engine == "openclaw", let host = store.deviceBoardHost else { return nil }
        return Probe(host: host, refreshRequest: refreshRequest)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                Text("我的设备").font(MeridianTheme.heading)
                Spacer()
                Button {
                    Task {
                        await store.refresh()
                        refreshRequest += 1
                    }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .accessibilityLabel("刷新设备状态")
                .help("刷新设备状态")
                .buttonStyle(MeridianActionStyle())
            }
            .padding(.bottom, 24)

            row("Meridian for Mac", icon: "desktopcomputer", connection: "运行中", tint: MeridianTheme.secondary,
                details: [ProcessInfo.processInfo.hostName])
            connectionLine
            row("Meridian Node", icon: "externaldrive", connection: store.isConnected ? "已连接" : store.statusText,
                tint: MeridianTheme.secondary,
                details: [store.deviceTarget, store.isConnected ? audioDetail : nil].compactMap { $0 })
            connectionLine
            row("Meridian Model Service", icon: "server.rack", connection: modelStatus, tint: modelTint,
                details: modelDetails, modelPicker: true)

            ForEach(store.snapshot?.webNodes ?? []) { node in
                connectionLine
                row("Meridian Web Node", icon: "ipad", connection: node.online ? "在线" : "离线",
                    tint: MeridianTheme.secondary,
                    details: [node.name, node.online ? [node.camera ? "相机已开启" : nil,
                        node.microphone ? "麦克风已开启" : nil].compactMap { $0 }.joined(separator: " · ") : nil]
                        .compactMap { $0 }.filter { !$0.isEmpty })
            }

            if let checkedAt, probe != nil {
                Text("最近检查 \(checkedAt.formatted(date: .omitted, time: .standard))")
                    .font(.caption2).foregroundStyle(MeridianTheme.secondary)
                    .padding(.top, 18).frame(maxWidth: .infinity, alignment: .trailing)
            }
        }
        .padding(28)
        .frame(width: 560, alignment: .topLeading)
        .foregroundStyle(MeridianTheme.ink)
        .background(MeridianTheme.canvas)
        .task(id: probe) {
            model = nil
            checkedAt = nil
            guard let probe else { return }
            let result = await ModelConnection.read(from: probe.host)
            guard !Task.isCancelled else { return }
            model = result
            checkedAt = Date()
        }
    }

    private var audioDetail: String? {
        guard let audio = store.snapshot?.audio, audio.enabled else { return nil }
        return switch audio.asrStatus {
        case "working": "Whisper 正在转写"
        case "ready": "Whisper 最近转写正常"
        case "error": "Whisper 转写异常"
        default: audio.available ? "Whisper 已配置" : "Whisper 未就绪"
        }
    }

    private var modelStatus: String {
        if let pending = service.pending { return pending == .deepseek ? "正在连接…" : "正在切换…" }
        guard store.isConnected else { return "等待日程服务" }
        if engine == "demo" { return "本地规则演示" }
        if engine == "deepseek" { return service.ready ? "已连接" : "外部会话" }
        guard probe != nil else { return "未验证" }
        switch model?.status {
        case .reachable: return "接口可达"
        case .missingModel: return "未找到模型"
        case .unreachable: return "接口不可达"
        case .unverified: return "未验证"
        case nil: return checkedAt == nil ? "正在检查…" : "未取得状态"
        }
    }

    private var modelTint: Color {
        if service.issue != nil { return .orange }
        guard probe != nil else { return .secondary }
        switch model?.status {
        case .reachable: return MeridianTheme.secondary
        case .unreachable, .missingModel: return .orange
        default: return .secondary
        }
    }

    private var modelDetails: [String] {
        if service.pending != nil { return [] }
        if store.isConnected && engine == "deepseek" {
            return service.ready ? ["经此 Mac 调用 · Mac 与手机共用"] : ["请在原启动端关闭 DeepSeek 后切换。"]
        }
        guard probe != nil else { return [] }
        let detail = [model?.peerName ?? model?.peer, model?.model].compactMap { $0 }.joined(separator: " · ")
        return detail.isEmpty ? [] : [detail]
    }

    @ViewBuilder private var providerControl: some View {
        if engine == "openclaw" || engine == "deepseek" || service.ownsSession {
            let available = store.deviceBoardHost != nil && store.snapshot?.integration.deepseekReady == true
            let external = engine == "deepseek" && !service.ownsSession
            Picker("模型服务", selection: Binding(get: { service.selected }, set: { service.select($0) })) {
                ForEach(ModelService.Provider.allCases) { option in
                    Text(option.rawValue).tag(option)
                }
            }
            .labelsHidden()
            .pickerStyle(.segmented)
            .disabled(!available || !store.isConnected || external || service.pending != nil)
            .padding(.vertical, 3)
            if let issue = service.issue {
                Text(issue).font(.caption).foregroundStyle(MeridianTheme.accent)
                    .fixedSize(horizontal: false, vertical: true)
            } else if !available {
                Text("切换模型需要通过 SSH 连接支持此功能的 Jetson。")
                    .font(.caption).foregroundStyle(MeridianTheme.secondary)
            } else if !external {
                Text("Mac 与手机共用此选择。DeepSeek 会接收转写及必要的事项摘要。")
                    .font(.caption).foregroundStyle(MeridianTheme.secondary)
            }
        }
    }

    private var connectionLine: some View {
        Rectangle().fill(MeridianTheme.line).frame(width: 1, height: 20)
            .padding(.leading, 34).accessibilityHidden(true)
    }

    private func row(_ title: String, icon: String, connection: String, tint: Color, details: [String],
                     modelPicker: Bool = false) -> some View {
        HStack(alignment: .top, spacing: 14) {
            Image(systemName: icon)
                .font(.system(size: 16, weight: .medium))
                .foregroundStyle(MeridianTheme.ink)
                .frame(width: 36, height: 36)
                .background(MeridianTheme.inset, in: RoundedRectangle(cornerRadius: 8))
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 7) {
                HStack(alignment: .firstTextBaseline) {
                    Text(title).font(.system(size: 13, weight: .semibold))
                    Spacer(minLength: 4)
                    MeridianStatus(text: connection, color: tint).fixedSize()
                }
                if modelPicker { providerControl }
                ForEach(details, id: \.self) { detail in
                    Text(detail).font(.system(size: 11)).foregroundStyle(MeridianTheme.secondary)
                        .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                }
            }
        }
        .padding(16).meridianSurface()
    }
}
