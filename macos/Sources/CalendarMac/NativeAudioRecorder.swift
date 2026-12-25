import AVFoundation
import Combine
import Foundation

/// One microphone stream serves both ambient listening and push-to-talk.
/// No microphone device is opened or permission requested until a user starts it.
@MainActor
final class NativeAudioRecorder: ObservableObject {
    typealias Upload = @MainActor (Data, String, Date, UUID, SpeechLanguage) async throws -> Void

    private static let languageKey = "MeridianSpeechLanguage"
    private let defaults: UserDefaults
    @Published private(set) var language: SpeechLanguage
    @Published private(set) var supportedLanguages = Set(SpeechLanguage.allCases)
    @Published private(set) var isSpeaking = false

    @Published private(set) var isListening = false
    @Published private(set) var isPushToTalking = false
    @Published private(set) var isStarting = false
    @Published private(set) var isRecording = false
    @Published private(set) var isVoiceEnabled: Bool
    @Published private(set) var queuedCount = 0
    /// HTTP-accepted clips, not a claim that transcription has completed.
    @Published private(set) var acceptedCount = 0
    @Published private(set) var level: Float = 0
    @Published private(set) var errorMessage: String?
    @Published private(set) var warningMessage: String?
    @Published private(set) var voiceDisabledReason = "语音未启用"

    private let upload: Upload
    private let shouldRetry: (Error) -> Bool
    private var engine: AVAudioEngine?
    private var processor: NativeAudioProcessor?
    private var configurationObserver: NSObjectProtocol?
    private var activity: NSObjectProtocol?
    private var permissionTask: Task<Void, Never>?
    private var pttTimeout: Task<Void, Never>?
    private var resumeAfterSpeech: Task<Void, Never>?
    private var captureGeneration = UUID()
    private var permittedCallbacks = Set<UUID>()
    private var jobs: [NativeAudioSegment] = []
    private var uploadTask: Task<Void, Never>?
    private var uploadID: UUID?
    private var isShutDown = false

    init(
        upload: @escaping Upload,
        defaults: UserDefaults = .standard,
        voiceEnabled: Bool = false,
        shouldRetry: @escaping (Error) -> Bool = NativeAudioRecorder.isRetryableUpload
    ) {
        self.upload = upload
        self.defaults = defaults
        self.language = defaults.string(forKey: Self.languageKey).flatMap(SpeechLanguage.init(rawValue:)) ?? .zh
        self.isVoiceEnabled = voiceEnabled
        self.shouldRetry = shouldRetry
    }

    var canRecord: Bool { isVoiceEnabled && supportedLanguages.contains(language) && !isSpeaking }

    /// Allow preselection offline. Never fall back silently if an older node lacks English.
    func setAudioAvailability(_ audio: AudioStatus?) {
        let enabled = audio?.input == "browser" && audio?.enabled == true && audio?.available == true
        let languages = enabled ? (audio?.languages ?? [.zh]) : Set(SpeechLanguage.allCases)
        guard enabled != isVoiceEnabled || supportedLanguages != languages else { return }
        if warningMessage == voiceDisabledReason { warningMessage = nil }
        supportedLanguages = languages
        isVoiceEnabled = enabled
        voiceDisabledReason = enabled ? "当前服务不支持所选转写语言" : "语音未连接"
        if !enabled || !languages.contains(language) { stop(reason: voiceDisabledReason) }
    }

    func setLanguage(_ next: SpeechLanguage) {
        guard language != next, supportedLanguages.contains(next), !isPushToTalking else { return }
        processor?.setLanguage(next)
        language = next
        defaults.set(next.rawValue, forKey: Self.languageKey)
        if warningMessage == voiceDisabledReason { warningMessage = nil }
    }

    var canSpeak: Bool {
        !isShutDown && !isStarting && !isPushToTalking && (processor?.canPauseForSpeech ?? true)
    }

    /// Called immediately before speech synthesis, then on completion or cancellation.
    /// Keep the audio engine open but omit both speech and its short echo from capture.
    @discardableResult
    func setSpeaking(_ speaking: Bool) -> Bool {
        guard !isShutDown else { return false }
        if speaking {
            guard !isStarting, !isPushToTalking, processor?.pauseForSpeech() != false else { return false }
            resumeAfterSpeech?.cancel()
            resumeAfterSpeech = nil
            isSpeaking = true
            level = 0
        } else if isSpeaking, resumeAfterSpeech == nil {
            resumeAfterSpeech = Task { [weak self] in
                do { try await Task.sleep(nanoseconds: 400_000_000) } catch { return }
                guard let self, !Task.isCancelled else { return }
                self.processor?.resumeAfterSpeech()
                self.isSpeaking = false
                self.resumeAfterSpeech = nil
            }
        }
        return true
    }

    func setListening(_ enabled: Bool) {
        guard !isShutDown else { return }
        if enabled {
            guard allowStart() else { return }
            isListening = true
            ensureCapture()
        } else {
            isListening = false
            if !isPushToTalking { releaseCapture(flush: true) }
        }
    }

    func startPushToTalk() {
        guard !isShutDown, !isPushToTalking, allowStart() else { return }
        isPushToTalking = true
        // The processor serializes this boundary with microphone buffers. Old
        // passive samples are flushed once and never reused by the PTT clip.
        processor?.setMode(.ptt)
        ensureCapture()
        armPTTTimeoutIfNeeded()
    }

    func stopPushToTalk() {
        guard isPushToTalking else { return }
        isPushToTalking = false
        pttTimeout?.cancel()
        pttTimeout = nil
        if isListening {
            processor?.setMode(.passive)
        } else {
            // Also invalidates a pending permission request. Releasing the
            // button before permission arrives must never start the microphone.
            releaseCapture(flush: true)
        }
    }

    /// Explicit stop: release the microphone and discard pending uploads.
    /// Hiding a window or switching apps must not call this method.
    func stop(reason: String? = nil) {
        isListening = false
        isPushToTalking = false
        permittedCallbacks.removeAll()
        releaseCapture(flush: false)
        cancelUploads()
        if let reason { warningMessage = reason }
    }

    /// Call from applicationWillTerminate, before the process exits.
    func shutdown() {
        isShutDown = true
        resumeAfterSpeech?.cancel()
        stop()
    }

    private func allowStart() -> Bool {
        guard !isSpeaking else { return false }
        guard isVoiceEnabled, supportedLanguages.contains(language) else {
            warningMessage = voiceDisabledReason
            return false
        }
        errorMessage = nil
        warningMessage = nil
        return true
    }

    private var wantsCapture: Bool { isListening || isPushToTalking }

    private func ensureCapture() {
        guard engine == nil, permissionTask == nil, wantsCapture, isVoiceEnabled else { return }
        isStarting = true
        let generation = captureGeneration
        permissionTask = Task { [weak self] in
            let granted: Bool
            switch AVCaptureDevice.authorizationStatus(for: .audio) {
            case .authorized:
                granted = true
            case .notDetermined:
                granted = await withCheckedContinuation { continuation in
                    AVCaptureDevice.requestAccess(for: .audio) {
                        continuation.resume(returning: $0)
                    }
                }
            default:
                granted = false
            }
            guard let self, !Task.isCancelled, generation == self.captureGeneration,
                  self.wantsCapture, self.isVoiceEnabled, !self.isShutDown else { return }
            self.permissionTask = nil
            guard granted else {
                self.fail("未获得麦克风权限。请在系统设置 → 隐私与安全性 → 麦克风中允许本应用，再重新开启。")
                return
            }
            do {
                try self.openEngine(generation: generation)
                self.isStarting = false
                self.armPTTTimeoutIfNeeded()
            } catch {
                self.fail("无法启动麦克风：\(error.localizedDescription)")
            }
        }
    }

    private func openEngine(generation: UUID) throws {
        let audioEngine = AVAudioEngine()
        let input = audioEngine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            throw NativeAudioFailure("没有可用的音频输入设备。")
        }
        let audioProcessor = try NativeAudioProcessor(
            inputFormat: format,
            mode: isPushToTalking ? .ptt : .passive,
            language: language,
            onSegment: { [weak self] segment in
                DispatchQueue.main.async {
                    guard let self, self.permittedCallbacks.contains(generation) else { return }
                    self.enqueue(segment)
                }
            },
            onLevel: { [weak self] value in
                DispatchQueue.main.async {
                    guard let self, generation == self.captureGeneration, self.isRecording, !self.isSpeaking else { return }
                    self.level = value
                }
            },
            onEmptyPTT: { [weak self] in
                DispatchQueue.main.async {
                    guard let self, self.permittedCallbacks.contains(generation) else { return }
                    self.warningMessage = "没有可上传的语音片段（录音过短或全程静音）。"
                }
            },
            onFailure: { [weak self] message in
                DispatchQueue.main.async {
                    guard let self, generation == self.captureGeneration else { return }
                    self.fail(message)
                }
            }
        )
        permittedCallbacks.insert(generation)
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            audioProcessor.consume(buffer)
        }
        do {
            audioEngine.prepare()
            try audioEngine.start()
        } catch {
            input.removeTap(onBus: 0)
            audioEngine.stop()
            audioProcessor.finish(flush: false) {}
            permittedCallbacks.remove(generation)
            throw error
        }
        engine = audioEngine
        processor = audioProcessor
        isRecording = true
        activity = ProcessInfo.processInfo.beginActivity(
            options: .userInitiatedAllowingIdleSystemSleep,
            reason: "桌面日程助手正在采集语音"
        )
        configurationObserver = NotificationCenter.default.addObserver(
            forName: .AVAudioEngineConfigurationChange, object: audioEngine, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                guard let self, generation == self.captureGeneration, self.isRecording else { return }
                self.fail("音频设备发生变化，录音已停止。请检查麦克风连接后重新开启。")
            }
        }
    }

    private func armPTTTimeoutIfNeeded() {
        guard isPushToTalking, isRecording, pttTimeout == nil else { return }
        pttTimeout = Task { [weak self] in
            do { try await Task.sleep(nanoseconds: 60_000_000_000) }
            catch { return }
            guard let self, self.isPushToTalking else { return }
            self.warningMessage = "主动录音达到 60 秒，已自动停止。"
            self.stopPushToTalk()
        }
    }

    private func releaseCapture(flush: Bool) {
        let finishedGeneration = captureGeneration
        captureGeneration = UUID()
        permissionTask?.cancel()
        permissionTask = nil
        pttTimeout?.cancel()
        pttTimeout = nil
        if let configurationObserver {
            NotificationCenter.default.removeObserver(configurationObserver)
            self.configurationObserver = nil
        }
        if let engine {
            engine.stop()
            engine.inputNode.removeTap(onBus: 0)
        }
        engine = nil
        if let processor {
            // finish enqueues its completion after all segment callbacks, so
            // a normal stop uploads its last clip before retiring its token.
            processor.finish(flush: flush) { [weak self] in
                DispatchQueue.main.async { self?.permittedCallbacks.remove(finishedGeneration) }
            }
        } else {
            permittedCallbacks.remove(finishedGeneration)
        }
        processor = nil
        if let activity { ProcessInfo.processInfo.endActivity(activity) }
        activity = nil
        isRecording = false
        isStarting = false
        level = 0
    }

    func enqueue(_ segment: NativeAudioSegment) {
        guard isVoiceEnabled, !isShutDown else { return }
        guard jobs.count + (uploadID == nil ? 0 : 1) < 3 else {
            fail("语音上传队列已满，录音已停止。未上传片段已丢弃，请检查连接后重新开启。")
            return
        }
        if segment.mode == .ptt, let index = jobs.firstIndex(where: { $0.mode == .passive }) {
            jobs.insert(segment, at: index)
        } else {
            jobs.append(segment)
        }
        updateQueueCount()
        drain()
    }

    private func drain() {
        guard uploadTask == nil, !jobs.isEmpty else { return }
        let job = jobs.removeFirst()
        let id = job.requestID
        uploadID = id
        updateQueueCount()
        uploadTask = Task { [weak self] in
            guard let self else { return }
            do {
                // The same WAV, language and UUID are retained across the single retry.
                // Backend request_id deduplication prevents duplicate items.
                for attempt in 0...1 {
                    try Task.checkCancellation()
                    do {
                        try await self.upload(job.wav, job.mode.rawValue, job.recordedAt, id, job.language)
                        break
                    } catch {
                        guard !Task.isCancelled, attempt == 0, self.shouldRetry(error) else { throw error }
                        try await Task.sleep(nanoseconds: 500_000_000)
                    }
                }
                guard !Task.isCancelled, self.uploadID == id else { return }
                self.acceptedCount += 1
            } catch {
                guard !Task.isCancelled, self.uploadID == id else { return }
                self.fail("语音上传失败，录音已停止：\(error.localizedDescription)")
                return
            }
            guard self.uploadID == id else { return }
            self.uploadTask = nil
            self.uploadID = nil
            self.updateQueueCount()
            self.drain()
        }
    }

    private func cancelUploads() {
        uploadTask?.cancel()
        uploadTask = nil
        uploadID = nil
        jobs.removeAll()
        updateQueueCount()
    }

    private func updateQueueCount() { queuedCount = jobs.count + (uploadID == nil ? 0 : 1) }

    private func fail(_ message: String) {
        stop()
        errorMessage = message
    }

    nonisolated private static func isRetryableUpload(_ error: Error) -> Bool {
        if let api = error as? CalendarAPIError, let status = api.statusCode {
            return status == 408 || status == 429 || status >= 500
        }
        guard let network = error as? URLError else { return false }
        return [.timedOut, .cannotFindHost, .cannotConnectToHost, .networkConnectionLost,
                .dnsLookupFailed, .notConnectedToInternet, .resourceUnavailable].contains(network.code)
    }
}

private struct NativeAudioFailure: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

enum NativeAudioMode: String { case passive, ptt }

struct NativeAudioSegment {
    let wav: Data
    let mode: NativeAudioMode
    let language: SpeechLanguage
    let recordedAt: Date
    let requestID = UUID()
}

/// Runs converter and segment state on one serial queue, off the UI/audio thread.
/// At most 32 tap buffers may wait, bounding memory if conversion falls behind.
final class NativeAudioProcessor: @unchecked Sendable {
    private let queue = DispatchQueue(label: "ambient-calendar.native-audio", qos: .userInitiated)
    private let slots = DispatchSemaphore(value: 32)
    private let lifecycleLock = NSLock()
    private var acceptsBuffers = true
    private let converter: AVAudioConverter
    private let outputFormat: AVAudioFormat
    private let onSegment: (NativeAudioSegment) -> Void
    private let onLevel: (Float) -> Void
    private let onEmptyPTT: () -> Void
    private let onFailure: (String) -> Void
    private var stopped = false
    private var pausedForSpeech = false
    private var mode: NativeAudioMode
    private var language: SpeechLanguage
    private var samples: [Float] = []
    private var preRoll: [Float] = []
    private var preRollStart: Date?
    private var recordedAt: Date?
    private var silentSamples = 0
    private var voicedSamples = 0
    private var pttHadSpeech = false
    private var levelSamples = 0
    private static let rate = 16_000
    private static let maxSamples = rate * 30

    init(inputFormat: AVAudioFormat, mode: NativeAudioMode, language: SpeechLanguage,
         onSegment: @escaping (NativeAudioSegment) -> Void,
         onLevel: @escaping (Float) -> Void,
         onEmptyPTT: @escaping () -> Void,
         onFailure: @escaping (String) -> Void) throws {
        guard let target = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16_000,
                                         channels: 1, interleaved: false),
              let converter = AVAudioConverter(from: inputFormat, to: target) else {
            throw NativeAudioFailure("无法将麦克风格式转换为 16 kHz 单声道。")
        }
        self.outputFormat = target
        self.converter = converter
        self.mode = mode
        self.language = language
        self.onSegment = onSegment
        self.onLevel = onLevel
        self.onEmptyPTT = onEmptyPTT
        self.onFailure = onFailure
    }

    func consume(_ input: AVAudioPCMBuffer) {
        lifecycleLock.lock()
        let accepting = acceptsBuffers
        lifecycleLock.unlock()
        guard accepting else { return }
        // Audio tap memory is borrowed and must be copied before this returns.
        guard slots.wait(timeout: .now()) == .success else {
            lifecycleLock.lock()
            let firstFailure = acceptsBuffers
            acceptsBuffers = false
            lifecycleLock.unlock()
            if firstFailure {
                queue.async { [self] in
                    guard !stopped else { return }
                    stopped = true
                    onFailure("音频处理来不及完成，录音已停止。请关闭占用资源的应用后重试。")
                }
            }
            return
        }
        guard let copy = AVAudioPCMBuffer(pcmFormat: input.format, frameCapacity: input.frameLength) else {
            slots.signal()
            return
        }
        copy.frameLength = input.frameLength
        let source = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: input.audioBufferList))
        let destination = UnsafeMutableAudioBufferListPointer(copy.mutableAudioBufferList)
        for index in 0..<min(source.count, destination.count) {
            guard let from = source[index].mData, let to = destination[index].mData else { continue }
            let size = min(source[index].mDataByteSize, destination[index].mDataByteSize)
            memcpy(to, from, Int(size))
            destination[index].mDataByteSize = size
        }
        let start = Date(timeIntervalSinceNow: -Double(input.frameLength) / input.format.sampleRate)
        queue.async { [self] in
            defer { slots.signal() }
            guard !stopped, !pausedForSpeech else { return }
            convert(copy, startedAt: start)
        }
    }

    func setMode(_ newMode: NativeAudioMode) {
        queue.async { [self] in
            guard !stopped, mode != newMode else { return }
            flush()
            if mode == .ptt && !pttHadSpeech { onEmptyPTT() }
            mode = newMode
            pttHadSpeech = false
            resetSegment()
        }
    }

    func setLanguage(_ newLanguage: SpeechLanguage) {
        queue.async { [self] in
            guard !stopped, language != newLanguage else { return }
            // An explicit switch ends the previous ambient clip on its original language.
            flush()
            language = newLanguage
        }
    }

    var canPauseForSpeech: Bool {
        queue.sync { !stopped && mode == .passive && voicedSamples == 0 }
    }

    func pauseForSpeech() -> Bool {
        queue.sync {
            guard !stopped, mode == .passive, voicedSamples == 0 else { return false }
            pausedForSpeech = true
            resetSegment()
            converter.reset()
            return true
        }
    }

    func resumeAfterSpeech() {
        queue.async { [self] in pausedForSpeech = false }
    }

    func finish(flush shouldFlush: Bool, completion: @escaping () -> Void) {
        lifecycleLock.lock()
        acceptsBuffers = false
        lifecycleLock.unlock()
        queue.async { [self] in
            if !stopped && shouldFlush {
                flush()
                if mode == .ptt && !pttHadSpeech { onEmptyPTT() }
            }
            stopped = true
            resetSegment()
            converter.reset()
            completion()
        }
    }

    private func convert(_ input: AVAudioPCMBuffer, startedAt: Date) {
        let capacity = AVAudioFrameCount(ceil(Double(input.frameLength) * 16_000 / input.format.sampleRate)) + 64
        guard let output = AVAudioPCMBuffer(pcmFormat: outputFormat, frameCapacity: capacity) else { return }
        var supplied = false
        var conversionError: NSError?
        let status = converter.convert(to: output, error: &conversionError) { _, inputStatus in
            if supplied { inputStatus.pointee = .noDataNow; return nil }
            supplied = true
            inputStatus.pointee = .haveData
            return input
        }
        guard status != .error, conversionError == nil else {
            stopped = true
            onFailure("麦克风音频转换失败：\(conversionError?.localizedDescription ?? "未知错误")")
            return
        }
        guard output.frameLength > 0, let data = output.floatChannelData?[0] else { return }
        let converted = UnsafeBufferPointer(start: data, count: Int(output.frameLength))
        // 20 ms energy windows; each sample is consumed exactly once.
        for offset in stride(from: 0, to: converted.count, by: 320) {
            let end = min(offset + 320, converted.count)
            let frame = Array(converted[offset..<end]).map { $0.isFinite ? $0 : 0 }
            push(frame, at: startedAt.addingTimeInterval(Double(offset) / 16_000))
        }
    }

    private func push(_ frame: [Float], at time: Date) {
        guard !frame.isEmpty else { return }
        let rms = sqrt(frame.reduce(Float(0)) { $0 + $1 * $1 } / Float(frame.count))
        let voiced = rms >= 0.012
        levelSamples += frame.count
        if levelSamples >= 1_600 {
            levelSamples = 0
            onLevel(min(1, rms * 4))
        }
        if mode == .passive, samples.isEmpty, !voiced {
            if preRoll.isEmpty { preRollStart = time }
            preRoll.append(contentsOf: frame)
            if preRoll.count > 3_200 {
                let removed = preRoll.count - 3_200
                preRoll.removeFirst(removed)
                preRollStart = preRollStart?.addingTimeInterval(Double(removed) / 16_000)
            }
            return
        }
        if samples.isEmpty {
            recordedAt = preRollStart ?? time
            samples.append(contentsOf: preRoll)
            preRoll.removeAll(keepingCapacity: true)
            preRollStart = nil
        }
        var offset = 0
        while offset < frame.count {
            let take = min(frame.count - offset, Self.maxSamples - samples.count)
            if samples.isEmpty { recordedAt = time.addingTimeInterval(Double(offset) / 16_000) }
            samples.append(contentsOf: frame[offset..<(offset + take)])
            if voiced { voicedSamples += take; silentSamples = 0 }
            else { silentSamples += take }
            offset += take
            if samples.count == Self.maxSamples { flush() }
        }
        if mode == .passive && (silentSamples >= 16_000 || (samples.count >= 240_000 && silentSamples >= 3_200)) {
            flush()
        }
    }

    private func flush() {
        // Ignore silence and clicks/taps shorter than 80 ms of voiced samples.
        if samples.count >= 1_600, voicedSamples >= 1_280, let recordedAt {
            if mode == .ptt { pttHadSpeech = true }
            onSegment(NativeAudioSegment(wav: Self.encodeWAV(samples), mode: mode, language: language, recordedAt: recordedAt))
        }
        resetSegment()
    }

    private func resetSegment() {
        samples.removeAll(keepingCapacity: true)
        preRoll.removeAll(keepingCapacity: true)
        preRollStart = nil
        recordedAt = nil
        silentSamples = 0
        voicedSamples = 0
    }

    /// RIFF PCM: little endian, one channel, 16 kHz, 16-bit, <= 30 s.
    private static func encodeWAV(_ samples: [Float]) -> Data {
        let byteCount = UInt32(samples.count * 2)
        var data = Data(capacity: 44 + Int(byteCount))
        func text(_ value: String) { data.append(contentsOf: value.utf8) }
        func u16(_ value: UInt16) {
            data.append(UInt8(truncatingIfNeeded: value))
            data.append(UInt8(truncatingIfNeeded: value >> 8))
        }
        func u32(_ value: UInt32) {
            u16(UInt16(truncatingIfNeeded: value))
            u16(UInt16(truncatingIfNeeded: value >> 16))
        }
        text("RIFF"); u32(36 + byteCount); text("WAVE"); text("fmt ")
        u32(16); u16(1); u16(1); u32(16_000); u32(32_000); u16(2); u16(16)
        text("data"); u32(byteCount)
        for sample in samples {
            let clamped = min(1, max(-1, sample.isFinite ? sample : 0))
            let integer = Int16((clamped * (clamped < 0 ? 32_768 : 32_767)).rounded())
            u16(UInt16(bitPattern: integer))
        }
        return data
    }
}
