import AVFoundation
import UIKit

/// A foreground voice message, never a stream. The bridge owns it until retrieval or cancellation.
@MainActor final class VoiceRecording: NSObject, AVAudioRecorderDelegate {
    enum End: String { case limit, interrupted, error }
    let id: String
    let cookie: SessionCookie
    private let session: VoiceSession
    private let durationMS: Int
    private let url: URL
    private var recorder: AVAudioRecorder?
    private var deadline: Task<Void, Never>?
    private(set) var started = false
    var onEnd: ((End) -> Void)?

    // This directory belongs only to this process's recorder, never to the App Group.
    private static let directory: URL = {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent("VoiceMessages", isDirectory: true)
        try? FileManager.default.removeItem(at: directory) // Previous process terminated while recording.
        return directory
    }()

    init?(id: String, cookie: SessionCookie, durationMS: Int) {
        guard UUID(uuidString: id) != nil, durationMS > 0, let session = VoiceSession() else { return nil }
        self.id = id
        self.cookie = cookie
        self.session = session
        self.durationMS = min(durationMS, 300_000)
        url = Self.directory.appendingPathComponent(UUID().uuidString).appendingPathExtension("wav")
        super.init()
    }

    func start(in scene: UIWindowScene) throws {
        let manager = FileManager.default
        let protection: [FileAttributeKey: Any] = [.protectionKey: FileProtectionType.complete]
        try manager.createDirectory(at: Self.directory, withIntermediateDirectories: true, attributes: protection)
        try session.activate(recordingMessage: true)
        let recorder = try AVAudioRecorder(url: url, settings: [
            AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 16_000, AVNumberOfChannelsKey: 1,
            AVLinearPCMBitDepthKey: 16, AVLinearPCMIsFloatKey: false, AVLinearPCMIsBigEndianKey: false
        ])
        self.recorder = recorder
        recorder.delegate = self
        guard recorder.prepareToRecord() else { throw VoiceError.microphone }
        try manager.setAttributes(protection, ofItemAtPath: url.path)
        guard recorder.record(forDuration: Double(durationMS) / 1000), recorder.isRecording else { throw VoiceError.microphone }
        started = true
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(interrupt), name: UIScene.willDeactivateNotification, object: scene)
        for name in [AVAudioSession.interruptionNotification, AVAudioSession.routeChangeNotification,
                     AVAudioSession.mediaServicesWereLostNotification, AVAudioSession.mediaServicesWereResetNotification] {
            center.addObserver(self, selector: #selector(audioChanged(_:)), name: name, object: nil)
        }
        // The recorder's hard limit is independent of WebKit and the main-actor deadline.
        let duration = Double(durationMS) / 1000
        let remaining = max(0, cookie.expires?.timeIntervalSinceNow ?? duration)
        deadline = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(min(duration, remaining))) } catch { return }
            self?.finish(remaining < duration ? .error : .limit)
        }
    }

    @objc private nonisolated func audioChanged(_ note: Notification) {
        if note.name == AVAudioSession.routeChangeNotification {
            let reason = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
            guard reason == AVAudioSession.RouteChangeReason.oldDeviceUnavailable.rawValue ||
                    reason == AVAudioSession.RouteChangeReason.newDeviceAvailable.rawValue ||
                    reason == AVAudioSession.RouteChangeReason.noSuitableRouteForCategory.rawValue else { return }
        }
        DispatchQueue.main.async { [weak self] in self?.interrupt() }
    }

    @objc func interrupt() { finish(.interrupted) }

    nonisolated func audioRecorderDidFinishRecording(_ recorder: AVAudioRecorder, successfully flag: Bool) {
        DispatchQueue.main.async { [weak self] in self?.finish(flag ? .limit : .error) }
    }

    nonisolated func audioRecorderEncodeErrorDidOccur(_ recorder: AVAudioRecorder, error: Error?) {
        DispatchQueue.main.async { [weak self] in self?.finish(.error) }
    }

    func finish(_ reason: End? = nil) {
        guard let recorder else { return }
        self.recorder = nil
        deadline?.cancel()
        NotificationCenter.default.removeObserver(self)
        recorder.delegate = nil
        recorder.stop()
        session.release()
        if let reason { onEnd?(reason) }
    }

    func discard() {
        finish()
        session.release() // Also release a reservation cancelled during the permission prompt.
        try? FileManager.default.removeItem(at: url)
    }

    func wavBase64() throws -> String {
        // Canonical 44-byte WAV header, even if the recorder wrote extra chunks or padded its last buffer.
        let file = try AVAudioFile(forReading: url, commonFormat: .pcmFormatInt16, interleaved: true)
        guard file.processingFormat.sampleRate == 16_000, file.processingFormat.channelCount == 1,
              file.length > 0 else { throw VoiceError.invalid }
        let frames = AVAudioFrameCount(min(file.length, Int64(durationMS * 16)))
        guard let buffer = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: frames)
        else { throw VoiceError.invalid }
        try file.read(into: buffer, frameCount: frames)
        guard buffer.frameLength == frames, let samples = buffer.int16ChannelData?[0] else { throw VoiceError.invalid }
        let size = frames * 2
        var wav = Data("RIFF".utf8)
        wav.reserveCapacity(44 + Int(size))
        func append<T: FixedWidthInteger>(_ n: T) { withUnsafeBytes(of: n.littleEndian) { wav.append(contentsOf: $0) } }
        append(size + 36)
        wav.append(contentsOf: "WAVEfmt ".utf8)
        append(UInt32(16)); append(UInt16(1)); append(UInt16(1))
        append(UInt32(16_000)); append(UInt32(32_000)); append(UInt16(2)); append(UInt16(16))
        wav.append(contentsOf: "data".utf8)
        append(size)
        wav.append(contentsOf: UnsafeRawBufferPointer(start: samples, count: Int(size)))
        return wav.base64EncodedString()
    }
}
