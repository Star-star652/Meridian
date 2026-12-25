import AVFoundation
import Foundation

/// Runs on synthetic PCM only. Never opens the microphone, the network or the app.
@MainActor
@main
struct NativeAudioChecks {
    static func main() async throws {
        try VoiceResponseChecks.run()
        let domain = "MeridianAudioChecks-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: domain)!
        defer { defaults.removePersistentDomain(forName: domain) }
        var uploads: [(UUID, SpeechLanguage)] = []
        let recorder = NativeAudioRecorder(upload: { _, _, _, id, language in
            uploads.append((id, language))
            if uploads.count == 1 { throw URLError(.timedOut) }
        }, defaults: defaults)
        defer { recorder.shutdown() }
        let legacy = try status(#"{"input":"browser","enabled":true,"available":true}"#)
        let bilingual = try status(#"{"input":"browser","enabled":true,"available":true,"languages":["zh","en","other"]}"#)
        precondition(legacy.languages == [.zh] && bilingual.languages == [.zh, .en])
        precondition(!recorder.canRecord && recorder.language == .zh)
        recorder.setAudioAvailability(bilingual)
        recorder.setLanguage(.en)
        let restored = NativeAudioRecorder(upload: { _, _, _, _, _ in }, defaults: defaults)
        precondition(restored.language == .en)
        restored.setAudioAvailability(legacy)
        precondition(!restored.canRecord && restored.language == .en)
        restored.setLanguage(.zh)
        precondition(restored.canRecord)
        restored.setLanguage(.en)
        precondition(restored.language == .zh)
        restored.shutdown()

        let segments = try capture()
        precondition(segments.map(\.language) == [.zh, .en, .en, .zh])
        precondition(segments.map(\.mode) == [.passive, .passive, .ptt, .passive])
        precondition(segments.allSatisfy { $0.wav.starts(with: Data("RIFF".utf8)) })
        recorder.enqueue(segments[1])
        recorder.setLanguage(.zh)
        recorder.enqueue(segments[0])
        for _ in 0..<150 where recorder.queuedCount != 0 {
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        precondition(recorder.queuedCount == 0 && recorder.acceptedCount == 2)
        precondition(uploads.map { $0.0 } == [segments[1].requestID, segments[1].requestID, segments[0].requestID])
        precondition(uploads.map { $0.1 } == [.en, .en, .zh])

        precondition(recorder.canSpeak && recorder.setSpeaking(true))
        precondition(recorder.isSpeaking && !recorder.canRecord)
        recorder.setSpeaking(false)
        precondition(recorder.isSpeaking && !recorder.canRecord)
        try await Task.sleep(nanoseconds: 100_000_000)
        precondition(recorder.setSpeaking(true))
        try await Task.sleep(nanoseconds: 450_000_000)
        precondition(recorder.isSpeaking && !recorder.canRecord)
        recorder.setSpeaking(false)
        for _ in 0..<100 where recorder.isSpeaking {
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        precondition(!recorder.isSpeaking && recorder.canRecord)
        print("Native speech language, capture boundaries, retry and echo checks passed")
    }

    static func status(_ json: String) throws -> AudioStatus {
        try JSONDecoder().decode(AudioStatus.self, from: Data(json.utf8))
    }

    static func capture() throws -> [NativeAudioSegment] {
        let format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16_000, channels: 1, interleaved: false)!
        func buffer(_ value: Float, _ count: AVAudioFrameCount) -> AVAudioPCMBuffer {
            let audio = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: count)!
            audio.frameLength = count
            audio.floatChannelData![0].initialize(repeating: value, count: Int(count))
            return audio
        }
        let speech = buffer(0.08, 3_200)
        let silence = buffer(0, 18_000)
        var result: [NativeAudioSegment] = []
        let processor = try NativeAudioProcessor(inputFormat: format, mode: .passive, language: .zh,
                                                 onSegment: { result.append($0) }, onLevel: { _ in },
                                                 onEmptyPTT: { fatalError("Empty PTT") },
                                                 onFailure: { fatalError($0) })
        processor.consume(speech)
        precondition(!processor.pauseForSpeech())
        processor.setLanguage(.en)
        processor.consume(speech)
        processor.setMode(.ptt)
        precondition(!processor.pauseForSpeech())
        processor.consume(speech)
        processor.setMode(.passive)
        precondition(processor.pauseForSpeech())
        processor.consume(speech) // Simulated loudspeaker output must never become a clip.
        processor.consume(silence)
        processor.resumeAfterSpeech()
        processor.setLanguage(.zh)
        processor.consume(speech)
        processor.consume(silence)
        let finished = DispatchSemaphore(value: 0)
        processor.finish(flush: true) { finished.signal() }
        precondition(finished.wait(timeout: .now() + 5) == .success)
        return result
    }
}
