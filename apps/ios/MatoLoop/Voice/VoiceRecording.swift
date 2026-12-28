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
    private var reader: AVAudioFile?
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
        reader = nil
        session.release() // Also release a reservation cancelled during the permission prompt.
        try? FileManager.default.removeItem(at: url)
    }

    // Only the recorder's own closed file is readable. Keep each JSON reply at most 128 KiB of Base64.
    func readPCM() throws -> (base64: String, done: Bool) {
        guard started, recorder == nil else { throw VoiceError.invalid }
        if reader == nil {
            reader = try AVAudioFile(forReading: url, commonFormat: .pcmFormatInt16, interleaved: false)
        }
        guard let file = reader, file.processingFormat.sampleRate == 16_000,
              file.processingFormat.channelCount == 1 else { throw VoiceError.invalid }
        let limit = min(file.length, Int64(durationMS * 16))
        let position = file.framePosition
        guard position >= 0, position < limit,
              let buffer = AVAudioPCMBuffer(pcmFormat: file.processingFormat,
                                            frameCapacity: AVAudioFrameCount(min(49_152, limit - position)))
        else { throw VoiceError.invalid }
        try file.read(into: buffer)
        // A short read isn't a failed recording. The frontend sizes the WAV from actual samples.
        if buffer.frameLength == 0, position > 0 { return ("", true) }
        guard buffer.frameLength > 0, let samples = buffer.int16ChannelData?[0] else { throw VoiceError.invalid }
        let bytes = withExtendedLifetime(buffer) { Data(bytes: samples, count: Int(buffer.frameLength) * 2) }
        return (bytes.base64EncodedString(), file.framePosition >= limit)
    }
}
