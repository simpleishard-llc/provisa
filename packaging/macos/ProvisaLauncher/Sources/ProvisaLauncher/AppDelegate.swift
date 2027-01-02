import AppKit
import Combine
import SwiftUI

@MainActor
@objc final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem?
    private var popover: NSPopover?
    private var setupWindow: NSWindow?
    private var statusService: ServiceStatus?

    private static var installBase: URL {
        if let saved = UserDefaults.standard.string(forKey: "provisaInstallDir"), !saved.isEmpty {
            return URL(fileURLWithPath: saved)
        }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".provisa")
    }

    private static var sentinel: URL { installBase.appendingPathComponent(".first-launch-complete") }
    private static var configFile: URL { installBase.appendingPathComponent("config.yaml") }

    func applicationDidFinishLaunching(_: Notification) {
        NSApp.setActivationPolicy(.accessory)
        Self.addToolDirectoriesToPath()
        if FileManager.default.fileExists(atPath: Self.sentinel.path) {
            // A completed install may carry a config written by an earlier release whose
            // shape predates keys the current CLI requires (e.g. `runtime:`), which makes
            // `provisa start` hang. Surface that instead of silently starting a broken config.
            if let (old, new) = staleConfig() {
                promptStaleConfig(old: old, new: new)
            } else {
                activateMenuBar()
            }
        } else {
            showSetupWizard()
        }
    }

    /// An app opened from Finder gets only the system directories on its PATH, and everything it
    /// runs inherits that. Docker Desktop, Homebrew and colima install `docker` in these.
    static func addToolDirectoriesToPath() {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let tools = ["/usr/local/bin", "/opt/homebrew/bin", home.appendingPathComponent(".docker/bin").path]
        // launchd gives every app a PATH.
        var path = ProcessInfo.processInfo.environment["PATH"]!.split(separator: ":").map(String.init)
        for dir in tools where !path.contains(dir) { path.append(dir) }
        setenv("PATH", path.joined(separator: ":"), 1)
    }

    // MARK: - Prior-release config detection

    /// The release baked into this bundle (Contents/Resources/VERSION), or nil for a dev build.
    private func bundleVersion() -> String? {
        guard let url = Bundle.main.resourceURL?.appendingPathComponent("VERSION"),
              let raw = try? String(contentsOf: url, encoding: .utf8) else { return nil }
        let v = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return v.isEmpty ? nil : v
    }

    /// The `version:` stamped into config.yaml, or nil if the file has no such key
    /// (a config written before the version stamp existed — i.e. an earlier release).
    private func configVersion() -> String? {
        guard let text = try? String(contentsOf: Self.configFile, encoding: .utf8) else { return nil }
        for line in text.split(whereSeparator: \.isNewline) {
            let t = line.trimmingCharacters(in: .whitespaces)
            if t.hasPrefix("version:") {
                return String(t.dropFirst("version:".count)).trimmingCharacters(in: .whitespaces)
            }
        }
        return nil
    }

    /// Returns (old, new) when an existing config was written by a different release than
    /// this bundle; nil when it matches, is absent, or the bundle carries no version (dev build).
    private func staleConfig() -> (old: String, new: String)? {
        guard let new = bundleVersion() else { return nil }
        guard FileManager.default.fileExists(atPath: Self.configFile.path) else { return nil }
        let old = configVersion()
        if old == new { return nil }
        return (old: old ?? "an earlier release", new: new)
    }

    private func promptStaleConfig(old: String, new: String) {
        NSApp.setActivationPolicy(.regular)
        let alert = NSAlert()
        alert.messageText = "Configuration from an earlier release"
        alert.informativeText = """
        Provisa found a configuration written by \(old). This version is \(new). \
        A configuration from an earlier release may not start correctly.

        Overwrite it with updated settings, or keep your current one?
        """
        alert.addButton(withTitle: "Overwrite…")   // .alertFirstButtonReturn (default)
        alert.addButton(withTitle: "Keep Current")
        NSApp.activate(ignoringOtherApps: true)

        if alert.runModal() == .alertFirstButtonReturn {
            try? FileManager.default.removeItem(at: Self.sentinel)
            try? FileManager.default.removeItem(at: Self.configFile)
            showSetupWizard()   // regenerates config.yaml via first-launch.sh
        } else {
            updateKeepingConfig()
        }
    }

    /// Keep Current: this release's files and images, with config.yaml left as it is.
    private func updateKeepingConfig() {
        let update = KeepCurrentUpdate(installDir: Self.installBase)
        // windowWillClose handles activateMenuBar() and setActivationPolicy
        let close: () -> Void = { [weak self] in self?.setupWindow?.close() }
        update.onDone = close
        // No close button: the menu bar's Start must not run while the script replaces the files.
        showWindow(
            NSHostingController(rootView: KeepCurrentView(update: update, onContinue: close)),
            title: "Provisa Update", size: NSSize(width: 480, height: 300),
            styleMask: [.titled, .miniaturizable]
        )
        update.run()
    }

    // MARK: - Setup wizard

    func showSetupWizard() {
        NSApp.setActivationPolicy(.regular)

        let view = SetupWizardView { [weak self] in
            self?.setupWindow?.close()
            // windowWillClose handles activateMenuBar() and setActivationPolicy
        }

        showWindow(
            NSHostingController(rootView: view),
            title: "Provisa Setup", size: NSSize(width: 720, height: 540),
            styleMask: [.titled, .closable, .miniaturizable]
        )
    }

    private func showWindow(
        _ content: NSViewController, title: String, size: NSSize, styleMask: NSWindow.StyleMask
    ) {
        let window = NSWindow(
            contentRect: NSRect(origin: .zero, size: size),
            styleMask: styleMask,
            backing: .buffered,
            defer: false
        )
        window.center()
        // Force dark aqua so native controls (radio labels, checkboxes) render in
        // light text against the wizard's dark gradient — otherwise a Light-mode host
        // draws them black and illegible.
        window.appearance = NSAppearance(named: .darkAqua)
        window.contentViewController = content
        window.title = title
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        setupWindow = window
    }

    // MARK: - Menu bar

    private func activateMenuBar() {
        let service = ServiceStatus()
        statusService = service
        service.startPolling()

        let bar = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem = bar

        if let button = bar.button {
            button.image = NSImage(
                systemSymbolName: "circle.fill",
                accessibilityDescription: "Provisa"
            )
            button.action = #selector(handleBarClick(_:))
            button.target = self
            // Keep button icon colour in sync with service status
            service.onStatusChange = { [weak button] running in
                button?.contentTintColor = running ? .systemGreen : .secondaryLabelColor
            }
        }

        let pop = NSPopover()
        pop.contentViewController = NSHostingController(
            rootView: StatusMenuView(
                status: service,
                onOpen:  { service.openUI() },
                onStart: { service.start() },
                onStop:  { service.stop() },
                onQuit:  { NSApp.terminate(nil) }
            )
        )
        pop.contentSize = NSSize(width: 260, height: 300)
        pop.behavior = .transient
        popover = pop
    }

    @objc private func handleBarClick(_ sender: NSStatusBarButton) {
        guard let pop = popover else { return }
        if pop.isShown {
            pop.performClose(sender)
        } else {
            pop.show(relativeTo: sender.bounds, of: sender, preferredEdge: .minY)
        }
    }
}

extension AppDelegate: NSWindowDelegate {
    func windowWillClose(_ notification: Notification) {
        guard let w = notification.object as? NSWindow, w === setupWindow else { return }
        guard statusItem == nil else { return }
        activateMenuBar()
        NSApp.setActivationPolicy(.accessory)
    }
}

// MARK: - Keep Current

/// Brings a completed install to this release without touching its settings: first-launch.sh, which
/// replaces the runtime, compose files and images, then `provisa start`, which replaces the
/// containers that still run an old image.
@MainActor
final class KeepCurrentUpdate: ObservableObject {
    enum Phase: Equatable {
        case updating, starting, done
        case failed(String)
    }

    @Published private(set) var phase: Phase = .updating
    /// The script's latest message.
    @Published private(set) var message = ""
    var onDone: () -> Void = {}

    private let installDir: URL
    private let cli: URL
    private let runner = ScriptRunner()
    private var watching: Set<AnyCancellable> = []

    init(installDir: URL, cli: URL = URL(fileURLWithPath: "/usr/local/bin/provisa")) {
        self.installDir = installDir
        self.cli = cli
    }

    func run() {
        phase = .updating
        message = ""
        // On a completed install the script reads only the directory; the rest of a SetupConfig is
        // a new setup's choices.
        let config = SetupConfig()
        config.installDir = installDir
        let script = InstallState()
        watching = []
        script.$log
            .compactMap { Self.lines(of: $0).last { $0.hasPrefix("[provisa]") } }
            .sink { [weak self] in self?.message = String($0.dropFirst("[provisa]".count)) }
            .store(in: &watching)
        // On the next turn of the main queue: isComplete is published before hasFailed is set.
        script.$isComplete.filter { $0 }
            .receive(on: DispatchQueue.main)
            .sink { [weak self] _ in
                if script.hasFailed {
                    self?.phase = .failed(Self.reason(in: script.log))
                } else {
                    self?.start()
                }
            }
            .store(in: &watching)
        runner.run(config: config, state: script)
    }

    private func start() {
        phase = .starting
        let log = installDir.appendingPathComponent(".logs/start.log")
        do {
            try FileManager.default.createDirectory(
                at: log.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data().write(to: log)
            let output = try FileHandle(forWritingTo: log)
            let proc = Process()
            proc.executableURL = cli
            proc.arguments = ["start"]
            proc.standardOutput = output
            proc.standardError = output
            proc.terminationHandler = { p in
                let status = p.terminationStatus
                Task { @MainActor [weak self] in self?.started(status: status, log: log) }
            }
            try proc.run()
        } catch {
            phase = .failed("Provisa could not be started: \(error.localizedDescription)")
        }
    }

    private func started(status: Int32, log: URL) {
        if status == 0 {
            phase = .done
            onDone()
            return
        }
        do {
            phase = .failed(Self.reason(in: try String(contentsOf: log, encoding: .utf8)))
        } catch {
            phase = .failed("Provisa could not be started (status \(status)).")
        }
    }

    /// The end of a command's output, where it says why it stopped.
    private static func reason(in output: String) -> String {
        lines(of: output)
            .filter { !$0.hasPrefix("PROGRESS:") }
            .suffix(4)
            .map { $0.replacingOccurrences(of: "[provisa] ", with: "") }
            .joined(separator: "\n")
    }

    /// The lines that hold text, without terminal colours.
    private static func lines(of output: String) -> [String] {
        output
            .replacingOccurrences(of: "\u{1B}\\[[0-9;]*m", with: "", options: .regularExpression)
            .split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
    }
}

struct KeepCurrentView: View {
    @ObservedObject var update: KeepCurrentUpdate
    let onContinue: () -> Void

    var body: some View {
        VStack(spacing: 16) {
            switch update.phase {
            case .failed(let reason):
                Label("The update stopped", systemImage: "xmark.circle.fill")
                    .font(.title2.bold())
                    .foregroundStyle(.red)
                ScrollView {
                    Text(reason)
                        .font(.callout)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                Text("Your settings and data are unchanged. Until the update finishes, Provisa may not start, or may run the earlier release.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                HStack {
                    Button("Continue Anyway", action: onContinue)
                    Spacer()
                    Button("Try Again", action: update.run)
                        .keyboardShortcut(.defaultAction)
                }
            case .updating, .starting, .done:
                Spacer()
                ProgressView()
                Text(update.phase == .updating ? "Updating Provisa" : "Starting Provisa")
                    .font(.title2.bold())
                Text(update.phase == .updating ? update.message : "This may take a minute.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                Spacer()
                Text("Your settings stay as they are.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(24)
        .frame(width: 480, height: 300)
    }
}
