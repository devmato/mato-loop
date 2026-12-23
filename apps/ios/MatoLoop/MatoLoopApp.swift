import SwiftUI

@main struct MatoLoopApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    var body: some Scene {
        WindowGroup { MatoLoopRoot() }
    }
}

@MainActor private struct MatoLoopRoot: View {
    @Environment(\.scenePhase) private var scenePhase
    @ObservedObject private var assistant = AssistantIntentRouter.shared
    @ObservedObject private var push = Push.shared
    @State private var instance = InstanceStore.current
    @State private var showingSettings = false
    @State private var destination: WebDestination?

    var body: some View {
        VStack(spacing: 0) {
            if let instance {
                InstanceContent(instance: instance, destination: $destination) { name in
                    if name == "settings" { showingSettings = true }
                }.id(instance.storeID)
            } else {
                NavigationStack { ConnectionForm(instance: nil, connect: replace) }
            }
        }
        .sheet(isPresented: $showingSettings) {
            NavigationStack {
                ConnectionForm(instance: instance, connect: replace)
                    .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Schließen") { showingSettings = false } } }
            }
        }
        .sheet(item: $push.approvalConfirmation) { approval in
            NavigationStack {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        Text(approval.title).font(.headline)
                        Text(approval.body).font(.body.monospaced()).textSelection(.enabled)
                        Button(approval.label, role: approval.action == "deny" ? .destructive : nil) {
                            Task { await push.confirm(approval) }
                        }.buttonStyle(.borderedProminent)
                    }.frame(maxWidth: .infinity, alignment: .leading).padding()
                }
                .navigationTitle("Freigabe prüfen")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Abbrechen") { push.approvalConfirmation = nil } } }
            }
        }
        .task(id: scenePhase) {
            guard scenePhase == .active else { return }
            await push.activate()
            await ShareAccess.refresh()
        }
        .onChange(of: scenePhase) { _, phase in
            guard phase == .background else { return }
            push.approvalConfirmation = nil
            assistant.cancelConversation()
            if case .conversation = destination { destination = nil }
        }
        .onChange(of: assistant.pending, initial: true) { _, route in
            guard let route else { return }
            switch route.destination {
            case let .session(id): openSession(id)
            case .newChat:
                showingSettings = false
                destination = .page("/?new")
            case let .conversation(request):
                guard assistant.conversationID == request.runId else { assistant.acknowledge(route.id); return }
                showingSettings = false
                destination = .conversation(request, expires: Date().addingTimeInterval(15))
            }
            assistant.acknowledge(route.id)
        }
        .onChange(of: push.pending, initial: true) { _, route in
            guard let route else { return }
            showingSettings = false
            destination = .page(route.path)
            push.acknowledge(route.id)
        }
    }

    private func openSession(_ id: UUID) {
        showingSettings = false
        destination = .page("/?session=\(id.uuidString.lowercased())")
    }

    private func replace(_ next: Instance) async {
        ShareAccess.clear()
        if let old = instance {
            VoiceCall.current?.stop()
            CarPlayAccess.disable()
            await push.disconnect()
            _ = try? await APIClient(origin: old.origin).post("/api/auth/logout", body: [:])
            SessionCookie.save(nil, for: old)
        }
        destination = nil
        ShareAccess.clear()
        InstanceStore.current = next
        instance = next
        showingSettings = false
    }
}

@MainActor private struct InstanceContent: View {
    @StateObject private var client: WebClient
    @Binding private var destination: WebDestination?
    private let present: (String) -> Void

    init(instance: Instance, destination: Binding<WebDestination?>, present: @escaping (String) -> Void) {
        _client = StateObject(wrappedValue: WebClient(instance))
        _destination = destination
        self.present = present
    }

    var body: some View {
        ZStack {
            webContent
                .opacity(client.failed ? 0 : 1)
                .accessibilityHidden(client.failed)
            if client.failed {
                ContentUnavailableView {
                    Label("Server nicht erreichbar", systemImage: "wifi.slash")
                } description: {
                    Text("Prüfe deine Verbindung oder deine Serveradresse.")
                } actions: {
                    Button("Erneut versuchen") { client.retry() }.buttonStyle(.borderedProminent)
                    Button("Serveradresse ändern") { present("settings") }
                }
            }
        }
        .onAppear { client.present = present }
        .onChange(of: destination, initial: true) { _, target in
            if let target { client.load(target); destination = nil }
        }
        .onDisappear { if InstanceStore.current != client.instance { client.detach() } }
    }

    @ViewBuilder private var webContent: some View {
        if UIDevice.current.userInterfaceIdiom == .pad {
            GeometryReader { available in
                GeometryReader { full in
                    let keyboardInset = full.size.height - available.size.height
                    // Treat a shallow keyboard inset as an overlay rather than resizing the whole web UI.
                    // Keep the normal layout for the docked onscreen keyboard.
                    WebPane(client: client)
                        .frame(height: keyboardInset <= 80 ? full.size.height : available.size.height)
                }
                .ignoresSafeArea(.keyboard, edges: .bottom)
            }
        } else {
            // PhoneWebContainer handles the keyboard and leaves the top inset to the page.
            WebPane(client: client)
                .ignoresSafeArea()
        }
    }
}

@MainActor private struct ConnectionForm: View {
    let instance: Instance?
    let connect: (Instance) async -> Void
    @State private var address: String
    @State private var checking = false
    @State private var error = ""
    @State private var confirmChange = false

    init(instance: Instance?, connect: @escaping (Instance) async -> Void) {
        self.instance = instance
        self.connect = connect
        _address = State(initialValue: instance?.origin.absoluteString ?? "")
    }

    var body: some View {
        Form {
            Section {
                TextField("https://matoloop.example", text: $address)
                    .textContentType(.URL).keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                    .accessibilityLabel("Serveradresse")
                Button(instance == nil ? "Verbinden" : "Server wechseln") {
                    if instance == nil { validate() } else { confirmChange = true }
                }
                .disabled(checking || address.isEmpty || (instance != nil && Instance.origin(from: address) == instance?.origin))
                if checking { ProgressView("Verbindung wird geprüft …") }
                if !error.isEmpty { Text(error).foregroundStyle(.red) }
            } header: { Text("Eigene MatoLoop-Instanz") } footer: {
                Text("Gib die HTTPS-Adresse ohne zusätzlichen Pfad ein. Die Instanz darf im Heimnetz oder per VPN erreichbar sein.")
            }
        }
        .navigationTitle("Serververbindung")
        .interactiveDismissDisabled(checking)
        .confirmationDialog("Server wechseln?", isPresented: $confirmChange, titleVisibility: .visible) {
            Button("Server wechseln") { validate() }
        } message: { Text("Du meldest dich an der neuen Instanz neu an.") }
    }

    private func validate() {
        guard !checking else { return }
        guard let origin = Instance.origin(from: address) else {
            error = "Gib eine gültige HTTPS-Serveradresse ohne Pfad und Zugangsdaten ein."
            return
        }
        error = ""
        checking = true
        Task {
            defer { checking = false }
            do { await connect(try await APIClient.connect(to: origin)) }
            catch APIClient.Failure.incompatible, APIClient.Failure.http(404) {
                self.error = "Hier wurde keine kompatible MatoLoop-Instanz gefunden. Prüfe die Adresse und die Serverversion."
            } catch {
                self.error = "Der Server ist über diese Adresse nicht erreichbar. Prüfe Netzwerk, VPN und HTTPS-Zertifikat."
            }
        }
    }
}
