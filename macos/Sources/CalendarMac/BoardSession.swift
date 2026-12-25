import Foundation

/// The helper binds its own loopback port before returning its credentials.
/// Closing the lifetime pipe releases the SSH connections, also on app termination.
@MainActor
final class BoardSession {
    struct Endpoint {
        let url: URL
        let token: String
    }

    private let helper = Process()
    private let lifetime = Pipe()
    private var credentials: Endpoint?
    var endpoint: Endpoint? { helper.isRunning ? credentials : nil }

    func start(target: String, port: Int) async throws {
        guard let script = Bundle.main.url(forResource: "board-session", withExtension: "sh") else {
            throw CalendarAPIError(statusCode: nil, message: "应用缺少 SSH 连接组件，请重新构建 Meridian。")
        }
        let output = Pipe()
        helper.executableURL = URL(fileURLWithPath: "/bin/bash")
        helper.arguments = [script.path, target, String(port)]
        helper.standardInput = lifetime
        helper.standardOutput = output
        helper.standardError = FileHandle.nullDevice
        try helper.run()

        let data = await Task.detached {
            output.fileHandleForReading.readDataToEndOfFile()
        }.value
        let fields = String(decoding: data, as: UTF8.self).split(separator: "\n")
        guard fields.count == 2, let port = UInt16(fields[0]), port >= 1024,
              let url = URL(string: "http://127.0.0.1:\(port)") else {
            let code = helper.isRunning ? -1 : helper.terminationStatus
            let message: String
            switch code {
            case 4: message = "无法建立本机端口转发。"
            case 5: message = "无法读取开发板上的 Meridian 口令，请检查板端配置。"
            default: message = "SSH 未连接到 \(target)。请先确认开发板在线，再检查 SSH 公钥和主机指纹。可在终端运行 ssh \(target) 查看具体错误。"
            }
            throw CalendarAPIError(statusCode: nil, message: message)
        }
        credentials = Endpoint(url: url, token: String(fields[1]))
    }

    func close() {
        credentials = nil
        try? lifetime.fileHandleForWriting.close()
        if helper.isRunning { helper.terminate() }
    }
}
