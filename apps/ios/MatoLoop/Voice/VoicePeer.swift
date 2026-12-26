import AVFoundation
import LiveKitWebRTC

/// Single-use, audio-only media path. Signalling and all conversation controls stay with MatoLoop.
@MainActor final class VoicePeer: NSObject, LKRTCPeerConnectionDelegate {
    // The platform-default driver ignores advanced ducking. The AudioEngine driver lets
    // VoiceSession manage AVAudioSession and gates both hardware directions before SDP.
    private static let factory: LKRTCPeerConnectionFactory = {
        LKRTCInitializeSSL()
        let factory = LKRTCPeerConnectionFactory(audioDeviceModuleType: .audioEngine, bypassVoiceProcessing: false,
                                                 encoderFactory: nil, decoderFactory: nil, audioProcessingModule: nil)
        factory.audioDeviceModule.isAdvancedDuckingEnabled = true
        return factory
    }()

    private static func enableAudio(_ enabled: Bool) -> Bool {
        let availability = LKRTCAudioEngineAvailability(isInputAvailable: ObjCBool(enabled),
                                                       isOutputAvailable: ObjCBool(enabled))
        return factory.audioDeviceModule.setEngineAvailability(availability) == 0
    }

    private let constraints = LKRTCMediaConstraints(mandatoryConstraints: nil, optionalConstraints: nil)
    private let peer: LKRTCPeerConnection
    private let microphone: LKRTCAudioTrack
    private var stopped = false
    private var active = false
    private var lost = false
    var onConnection: ((Bool) -> Void)?
    var failed: Bool { stopped || lost || [.disconnected, .failed, .closed].contains(peer.connectionState) }
    var connected: Bool { !lost && !stopped && peer.connectionState == .connected }
    var running: Bool { active && connected && Self.factory.audioDeviceModule.isEngineRunning }

    init(attempt: UUID) throws {
        guard Self.enableAudio(false) else { throw VoiceError.microphone }
        let configuration = LKRTCConfiguration()
        configuration.sdpSemantics = .unifiedPlan
        guard let peer = Self.factory.peerConnection(with: configuration, constraints: constraints, delegate: nil)
        else { throw VoiceError.invalid }
        self.peer = peer
        let source = Self.factory.audioSource(with: constraints)
        microphone = Self.factory.audioTrack(with: source, trackId: attempt.uuidString)
        super.init()
        microphone.isEnabled = false
        peer.delegate = self
        guard peer.add(microphone, streamIds: ["voice"]) != nil else { stop(); throw VoiceError.invalid }
    }

    func offer() async throws -> String {
        let description: LKRTCSessionDescription = try await withCheckedThrowingContinuation { continuation in
            peer.offer(for: constraints) { description, error in
                if let description, error == nil { continuation.resume(returning: description) }
                else { continuation.resume(throwing: VoiceError.invalid) }
            }
        }
        guard !stopped else { throw VoiceError.lost }
        try await peer.setLocalDescription(description)
        guard !stopped else { throw VoiceError.lost }
        return description.sdp
    }

    /// Both phone and CarPlay can offer WebRTC before the server selects PCM.
    static func negotiated(_ candidate: VoicePeer?, answer: String?) async throws -> VoicePeer? {
        guard let answer else { candidate?.stop(); return nil }
        guard let candidate else { throw VoiceError.invalid }
        try await candidate.answer(answer)
        return candidate
    }

    private func answer(_ sdp: String) async throws {
        guard !stopped, sdp.utf8.count <= 65_536, sdp.hasPrefix("v=0"), !sdp.contains("\0"),
              !sdp.lowercased().contains("sctp") else { throw VoiceError.invalid }
        let media = sdp.split(whereSeparator: \.isNewline).filter { $0.hasPrefix("m=") }
        guard media.count == 1, media[0].hasPrefix("m=audio ") else { throw VoiceError.invalid }
        try await peer.setRemoteDescription(LKRTCSessionDescription(type: .answer, sdp: sdp))
        guard !failed else { throw VoiceError.lost }
    }

    func start(muted: Bool) throws {
        guard !stopped, connected else { throw VoiceError.lost }
        guard Self.enableAudio(true) else { throw VoiceError.microphone }
        active = true
        setMuted(muted)
    }

    func setMuted(_ muted: Bool) {
        microphone.isEnabled = active && !muted && connected
    }

    func stop() {
        guard !stopped else { return }
        stopped = true
        onConnection = nil
        microphone.isEnabled = false
        peer.delegate = nil
        active = false
        _ = Self.enableAudio(false)
        peer.close()
    }

    nonisolated func peerConnection(_: LKRTCPeerConnection, didChange state: LKRTCPeerConnectionState) {
        guard state != .new && state != .connecting else { return }
        DispatchQueue.main.async { [weak self] in
            guard let self, !self.stopped else { return }
            // A disconnect during answer installation is final, even before VoiceCall attaches.
            if state != .connected { self.lost = true }
            self.onConnection?(!self.failed)
        }
    }

    nonisolated func peerConnection(_: LKRTCPeerConnection, didOpen channel: LKRTCDataChannel) { channel.close() }
    nonisolated func peerConnection(_: LKRTCPeerConnection, didChange _: LKRTCSignalingState) {}
    nonisolated func peerConnection(_: LKRTCPeerConnection, didChange _: LKRTCIceConnectionState) {}
    nonisolated func peerConnection(_: LKRTCPeerConnection, didChange _: LKRTCIceGatheringState) {}
    nonisolated func peerConnection(_: LKRTCPeerConnection, didAdd _: LKRTCMediaStream) {}
    nonisolated func peerConnection(_: LKRTCPeerConnection, didRemove _: LKRTCMediaStream) {}
    nonisolated func peerConnection(_: LKRTCPeerConnection, didGenerate _: LKRTCIceCandidate) {}
    nonisolated func peerConnection(_: LKRTCPeerConnection, didRemove _: [LKRTCIceCandidate]) {}
    nonisolated func peerConnectionShouldNegotiate(_: LKRTCPeerConnection) {}
}
