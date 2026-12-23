import ActivityKit
import AppIntents
import SwiftUI
import WidgetKit

@main struct VoiceWidget: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: VoiceAttributes.self) { context in
            VStack(spacing: 10) {
                HStack {
                    Label("MatoLoop", systemImage: "waveform").font(.headline)
                    Spacer()
                    Text(context.state.status).font(.subheadline)
                }
                controls(context)
            }.padding()
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) { Text("MatoLoop").bold() }
                DynamicIslandExpandedRegion(.trailing) { Text(context.state.status).font(.subheadline) }
                DynamicIslandExpandedRegion(.bottom) { controls(context) }
            } compactLeading: {
                Image(systemName: "waveform")
            } compactTrailing: {
                microphone(context.state)
            } minimal: {
                microphone(context.state)
            }
        }
    }

    private func microphone(_ state: VoiceAttributes.ContentState) -> some View {
        Image(systemName: state.muted ? "mic.slash.fill" : "mic.fill")
            .foregroundStyle(state.muted ? Color.orange : Color.mint)
            .accessibilityLabel(state.status)
    }

    private func controls(_ context: ActivityViewContext<VoiceAttributes>) -> some View {
        let id = context.attributes.id
        let state = context.state
        return HStack {
            Button(intent: VoiceControlIntent(id, state.muted ? "unmute" : "mute")) {
                Label(state.muted ? "Mikrofon an" : "Stummschalten", systemImage: state.muted ? "mic.fill" : "mic.slash.fill")
                    .frame(minWidth: 44, minHeight: 34)
            }.tint(state.muted ? Color.orange : Color.secondary)
            Spacer()
            Button(intent: VoiceControlIntent(id, state.focus ? "unfocus" : "focus")) {
                Label(state.focus ? "Fokus ausschalten" : "Fokus einschalten", systemImage: state.focus ? "scope" : "viewfinder")
                    .frame(minWidth: 44, minHeight: 34)
            }.tint(state.focus ? Color.accentColor : Color.secondary)
            Spacer()
            Button(intent: VoiceControlIntent(id, "end")) {
                Label("Beenden", systemImage: "phone.down.fill").frame(minWidth: 44, minHeight: 34)
            }.tint(.red)
        }.buttonStyle(.borderedProminent).labelStyle(.iconOnly)
    }
}
