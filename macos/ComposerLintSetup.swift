import SwiftUI
import AppKit
import Foundation
import CryptoKit
import Darwin

struct SetupFailure: LocalizedError {
    let message: String
    var errorDescription: String? { message }
    init(_ message: String) { self.message = message }
}
struct Artifact: Decodable {
    let version: String
    let url: String
    let sha256: String
    let archive_root: String
    let executable: String
}
struct BootstrapPins: Decodable {
    let schema: Int
    let allowed_hosts: [String]
    let uv: Artifact
    let python: Artifact
}
struct SourceEntry: Codable {
    let sha256: String?
    let link: String?
}

func hashFile(_ url: URL) throws -> String {
    let handle = try FileHandle(forReadingFrom: url)
    defer { try? handle.close() }
    var hash = SHA256()
    while let data = try handle.read(upToCount: 1024 * 1024), !data.isEmpty { hash.update(data: data) }
    return hash.finalize().map { String(format: "%02x", $0) }.joined()
}
func safeDestination(_ url: URL) throws {
    guard url.path.hasPrefix("/"), !url.pathComponents.contains("..") else { throw SetupFailure("Choose an absolute installation folder.") }
    var current = url
    while current.path != "/" {
        if (try? current.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) == true {
            throw SetupFailure("Symbolic-link installation folders are refused: \(current.path)")
        }
        current.deleteLastPathComponent()
    }
}
func privateDirectory(_ url: URL) throws {
    try safeDestination(url)
    let fm = FileManager.default
    try fm.createDirectory(at: url, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
    let attributes = try fm.attributesOfItem(atPath: url.path)
    guard (attributes[.ownerAccountID] as? NSNumber)?.uint32Value == getuid(),
          ((attributes[.posixPermissions] as? NSNumber)?.intValue ?? 0o777) & 0o077 == 0 else {
        throw SetupFailure("Installation folder must be private and owned by you: \(url.path)")
    }
}

// HTTPS redirects are limited to the reviewed release service. TLS verification
// stays enabled; artifact identity is checked against the committed pins as well.
final class DownloadPolicy: NSObject, URLSessionTaskDelegate, URLSessionDownloadDelegate {
    let hosts: Set<String>
    let progress: (Int64, Int64) -> Void
    init(hosts: [String], progress: @escaping (Int64, Int64) -> Void) { self.hosts = Set(hosts); self.progress = progress }
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(request.url?.scheme == "https" && hosts.contains(request.url?.host ?? "") ? request : nil)
    }
    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didWriteData bytesWritten: Int64,
                    totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
        if totalBytesWritten > 200 * 1024 * 1024 { downloadTask.cancel() }
        progress(totalBytesWritten, totalBytesExpectedToWrite)
    }
    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {}
}

@MainActor final class SetupModel: ObservableObject {
    @Published var mode = "full"
    @Published var phase = "welcome"
    @Published var message = "Install ComposerLint for this user"
    @Published var details = ""
    @Published var log = ""
    @Published var busy = false
    @Published var completion = ""
    @Published var stage = 0
    @Published var connectSheetOpen = false
    @Published var selectedClient = "codex"
    @Published var connectClient = ""
    @Published var connectPhase = "idle"
    @Published var connectPlanID = ""
    @Published var connectConfigPath = ""
    @Published var connectBackupPath: String? = nil
    @Published var connectDiff = ""
    @Published var connectSummary = ""
    @Published var connectAlreadyConfigured = false
    @Published var connectStatusMessage = ""
    @Published var connectBanner = ""
    @Published var copiedMCPJSON = false
    @Published var copiedInstructions = false
    let root: URL
    let resources: URL
    let pins: BootstrapPins
    var job: Task<Void, Never>?
    var process: Process?
    var input: FileHandle?
    var source: URL?
    var bootstrapPython: URL?
    var installedPython: String?
    var connectProcess: Process?
    var connectInput: FileHandle?
    var connectBuffer = ""
    var planID = ""
    var prefix: URL?
    var outputBuffer = ""
    var logOffset: UInt64 = 0
    var lockFD: Int32 = -1
    var cancelled = false
    var backendStatus = ""

    init() {
        umask(0o077)
        resources = Bundle.main.resourceURL!
        let args = CommandLine.arguments
        if let index = args.firstIndex(of: "--data-root"), args.count > index + 1 {
            root = URL(fileURLWithPath: args[index + 1], isDirectory: true)
        } else {
            root = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/ComposerLint", isDirectory: true)
        }
        // A build missing its reviewed pins cannot run setup.
        do {
            pins = try JSONDecoder().decode(BootstrapPins.self, from: Data(contentsOf: resources.appendingPathComponent("bootstrap-pins.json")))
        } catch { fatalError("Invalid application resources; rebuild from reviewed source: \(error)") }
        check()
    }
    func append(_ text: String) {
        log += text
        if log.count > 60000 { log = String(log.suffix(60000)) }
    }
    func check() {
        if phase == "welcome" { stage = 0 }
        var system = utsname(); uname(&system)
        let machine = withUnsafePointer(to: &system.machine) {
            $0.withMemoryRebound(to: CChar.self, capacity: 256) { String(cString: $0) }
        }
        guard machine == "arm64", getuid() != 0 else {
            phase = "unsupported"; message = "Use a native Apple Silicon Mac and a normal user account."; return
        }
        message = "Ready to install on Apple Silicon"
        details = "Python \(pins.python.version) and uv \(pins.uv.version) will be verified in a private folder. Existing system tools, scores, exports and client settings stay unchanged.\n\nInstallation location:\n\(root.path)\n\nOnly macOS Apple Silicon is supported. This app is not Developer ID signed or notarized. macOS may block its first launch; see the release instructions for Apple's per-app Open Anyway procedure."
    }
    func review() {
        phase = "bootstrapReview"
        message = "Review private tools and source preparation"
        stage = 1
        details = "Approve private prerequisite setup and source preparation:\n\nPython \(pins.python.version)\n\(pins.python.url)\nSHA-256: \(pins.python.sha256)\n\nuv \(pins.uv.version)\n\(pins.uv.url)\nSHA-256: \(pins.uv.sha256)\n\nOnly missing archives are downloaded from the official Astral GitHub releases and verified before extraction. Verified private copies are reused. No Homebrew, system Python changes, shell-profile changes or administrator helper.\n\nComposerLint source and Skills will be copied from this app into a stable private folder under:\n\(root.path)\n\nYou will review and approve the separate dependency and official renderer plan before installation."
    }
    func acquireLock() throws {
        try privateDirectory(root)
        let setup = root.appendingPathComponent("setup", isDirectory: true)
        try privateDirectory(setup)
        let lock = setup.appendingPathComponent("graphical.lock")
        try safeDestination(lock)
        lockFD = Darwin.open(lock.path, O_CREAT | O_RDWR | O_NOFOLLOW, 0o600)
        guard lockFD >= 0, flock(lockFD, LOCK_EX | LOCK_NB) == 0 else {
            if lockFD >= 0 { close(lockFD); lockFD = -1 }
            throw SetupFailure("Another graphical setup is running. Wait for it to finish.")
        }
    }
    func releaseLock() { if lockFD >= 0 { close(lockFD); lockFD = -1 } }
    func start() {
        cancelled = false; busy = true; phase = "running"; log = ""; completion = ""; backendStatus = ""
        stage = 1
        job = Task { [self] in
            do {
                try acquireLock()
                source = try await prepareSource()
                let uv = try await bootstrap(pins.uv, name: "uv")
                let python = try await bootstrap(pins.python, name: "Python")
                bootstrapPython = python
                try Task.checkCancellation()
                let uvVersion = try await execute(uv, ["--version"])
                guard uvVersion.contains("uv \(pins.uv.version) ") else { throw SetupFailure("Private uv identity changed.") }
                let pythonVersion = try await execute(python, ["-I", "-B", "-c", "import platform; print(platform.python_version(), platform.machine())"])
                guard pythonVersion.trimmingCharacters(in: .whitespacesAndNewlines) == "\(pins.python.version) arm64" else {
                    throw SetupFailure("Private Python version/architecture does not match the reviewed pin.")
                }
                let installations = root.appendingPathComponent("setup/installations", isDirectory: true)
                try privateDirectory(installations)
                var environment = sanitizedEnvironment()
                environment["PATH"] = uv.deletingLastPathComponent().path + ":/usr/bin:/bin:/usr/sbin:/sbin"
                message = "Checking the installation plan…"; outputBuffer = ""; prefix = nil; logOffset = 0
                let polling = Task { [weak self] in
                    while !Task.isCancelled {
                        try? await Task.sleep(nanoseconds: 500_000_000)
                        if Task.isCancelled { break }
                        self?.readBackendLog()
                    }
                }
                defer { polling.cancel(); readBackendLog() }
                let status = try await backend(python, ["-I", "-B", source!.appendingPathComponent("tools/setup_composerlint.py").path,
                    "--json", "--mode", mode, "--installation-base", installations.path], environment)
                try Task.checkCancellation()
                guard status == 0 && backendStatus == "complete" else {
                    throw SetupFailure("\(backendStatus.isEmpty ? "Installation stopped" : backendStatus). Inspect the details below and retry. The previous working installation is preserved.")
                }
                phase = "complete"; message = "ComposerLint installation verified"
                stage = 4
            } catch {
                if cancelled || error is CancellationError {
                    phase = "cancelled"; message = "Setup cancelled. Retained verified work can be reused on retry."
                } else { fail(error) }
            }
            input = nil; process = nil; busy = false; releaseLock()
        }
    }
    func sanitizedEnvironment() -> [String: String] {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        return ["HOME": home, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": NSTemporaryDirectory(), "PYTHONDONTWRITEBYTECODE": "1"]
    }
    func verifySource(_ directory: URL, _ entries: [String: SourceEntry]) throws {
        for (name, entry) in entries {
            guard !name.hasPrefix("/"), !name.split(separator: "/").contains("..") else { throw SetupFailure("Unsafe bundled source path.") }
            let target = directory.appendingPathComponent(name)
            if let link = entry.link {
                guard try FileManager.default.destinationOfSymbolicLink(atPath: target.path) == link else { throw SetupFailure("Source discovery link changed: \(name)") }
            } else {
                guard (try target.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) != true,
                      try hashFile(target) == entry.sha256 else { throw SetupFailure("Source integrity check failed: \(name)") }
            }
        }
        let enumerator = FileManager.default.enumerator(at: directory, includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey])!
        for case let file as URL in enumerator {
            let values = try file.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
            if values.isRegularFile == true || values.isSymbolicLink == true {
                let relative = String(file.path.dropFirst(directory.path.count + 1))
                guard entries[relative] != nil else { throw SetupFailure("Unexpected source file: \(relative)") }
            }
        }
    }
    func prepareSource() async throws -> URL {
        try Task.checkCancellation(); message = "Verifying ComposerLint source…"
        let manifest = resources.appendingPathComponent("source-manifest.json")
        let entries = try JSONDecoder().decode([String: SourceEntry].self, from: Data(contentsOf: manifest))
        let id = String(try hashFile(manifest).prefix(16))
        let target = root.appendingPathComponent("setup/sources/\(id)", isDirectory: true)
        let bundled = resources.appendingPathComponent("Source", isDirectory: true)
        try verifySource(bundled, entries)
        try privateDirectory(target.deletingLastPathComponent())
        if !FileManager.default.fileExists(atPath: target.path) {
            try FileManager.default.copyItem(at: bundled, to: target)
        }
        try safeDestination(target); try verifySource(target, entries)
        return target
    }
    func bootstrap(_ artifact: Artifact, name: String) async throws -> URL {
        try Task.checkCancellation()
        let base = root.appendingPathComponent("setup/bootstrap/\(artifact.sha256)", isDirectory: true)
        try privateDirectory(base)
        let archive = base.appendingPathComponent("archive.tar.gz")
        if !FileManager.default.fileExists(atPath: archive.path) {
            message = "Downloading \(name) \(artifact.version)…"
            guard let url = URL(string: artifact.url), url.scheme == "https", pins.allowed_hosts.contains(url.host ?? "") else { throw SetupFailure("Unreviewed bootstrap URL.") }
            let delegate = DownloadPolicy(hosts: pins.allowed_hosts) { [weak self] bytes, expected in
                Task { @MainActor in
                    self?.message = "Downloading \(name): \(bytes / 1024 / 1024) MB" + (expected > 0 ? " of \(expected / 1024 / 1024) MB" : "")
                }
            }
            let configuration = URLSessionConfiguration.ephemeral
            configuration.timeoutIntervalForResource = 900
            let session = URLSession(configuration: configuration, delegate: delegate, delegateQueue: nil)
            defer { session.invalidateAndCancel() }
            let (temporary, response) = try await session.download(from: url)
            defer { try? FileManager.default.removeItem(at: temporary) }
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  pins.allowed_hosts.contains(response.url?.host ?? ""),
                  try hashFile(temporary) == artifact.sha256 else { throw SetupFailure("\(name) download/hash check failed. No executable was installed.") }
            try safeDestination(archive)
            try FileManager.default.moveItem(at: temporary, to: archive)
            append("Verified download: \(artifact.url)\nStored: \(archive.path)\n")
        }
        guard try hashFile(archive) == artifact.sha256 else { throw SetupFailure("Retained \(name) archive changed; refusing automatic re-pinning.") }
        let extracted = base.appendingPathComponent("files", isDirectory: true)
        let receipt = base.appendingPathComponent("files.json")
        if FileManager.default.fileExists(atPath: receipt.path) {
            let records = try JSONDecoder().decode([String: String].self, from: Data(contentsOf: receipt))
            guard records.count > 0 else { throw SetupFailure("Empty bootstrap integrity receipt.") }
            guard try bootstrapInventory(extracted) == records else { throw SetupFailure("Private \(name) files changed. Use a fresh setup location; existing evidence is preserved.") }
            append("Reusing verified private \(name) \(artifact.version).\n")
        } else {
            message = "Extracting verified \(name)…"
            // BSD tar retains its default path/link safety. Only a pinned archive
            // with reviewed top-level paths can reach this extraction step.
            let listing = try await execute(URL(fileURLWithPath: "/usr/bin/tar"), ["-tzf", archive.path])
            guard listing.split(separator: "\n").allSatisfy({ line in
                let parts = line.split(separator: "/")
                return !line.hasPrefix("/") && parts.first == Substring(artifact.archive_root) && !parts.contains("..")
            }) else { throw SetupFailure("Unsafe bootstrap archive paths.") }
            if FileManager.default.fileExists(atPath: extracted.path) { try FileManager.default.removeItem(at: extracted) }
            try privateDirectory(extracted)
            _ = try await execute(URL(fileURLWithPath: "/usr/bin/tar"), ["-xzf", archive.path, "-C", extracted.path])
            let records = try bootstrapInventory(extracted)
            try JSONEncoder().encode(records).write(to: receipt, options: .atomic)
        }
        try Task.checkCancellation()
        return extracted.appendingPathComponent(artifact.executable)
    }
    func bootstrapInventory(_ directory: URL) throws -> [String: String] {
        try safeDestination(directory)
        // Normalize both sides: Foundation can represent /private/tmp as /tmp.
        let canonicalRoot = directory.resolvingSymlinksInPath().standardizedFileURL.path
        var records: [String: String] = [:]
        let iterator = FileManager.default.enumerator(at: directory, includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey])!
        for case let file as URL in iterator {
            let name = String(file.path.dropFirst(directory.path.count + 1))
            let values = try file.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
            if values.isSymbolicLink == true {
                let resolved = file.resolvingSymlinksInPath().standardizedFileURL.path
                guard resolved.hasPrefix(canonicalRoot + "/") else { throw SetupFailure("Bootstrap link escapes its private directory: \(file.path)") }
                records[name] = "link:" + (try FileManager.default.destinationOfSymbolicLink(atPath: file.path))
            } else if values.isRegularFile == true { records[name] = try hashFile(file) }
        }
        return records
    }
    func execute(_ executable: URL, _ arguments: [String]) async throws -> String {
        try Task.checkCancellation()
        let p = Process(); p.executableURL = executable; p.arguments = arguments; p.environment = sanitizedEnvironment()
        let pipe = Pipe(); p.standardOutput = pipe; p.standardError = pipe; p.standardInput = FileHandle.nullDevice
        process = p
        let result: (Int32, String) = try await withCheckedThrowingContinuation { continuation in
            DispatchQueue.global().async {
                do {
                    try p.run()
                    let data = pipe.fileHandleForReading.readDataToEndOfFile()
                    p.waitUntilExit()
                    continuation.resume(returning: (p.terminationStatus, String(decoding: data, as: UTF8.self)))
                } catch { continuation.resume(throwing: error) }
            }
        }
        process = nil; try Task.checkCancellation()
        guard result.0 == 0 else { throw SetupFailure("\(executable.lastPathComponent) failed: \(result.1.suffix(2000))") }
        return result.1
    }
    func backend(_ executable: URL, _ arguments: [String], _ environment: [String: String]) async throws -> Int32 {
        let p = Process(); p.executableURL = executable; p.arguments = arguments; p.environment = environment
        let stdout = Pipe(); let stderr = Pipe(); let stdin = Pipe()
        p.standardOutput = stdout; p.standardError = stderr; p.standardInput = stdin
        process = p; input = stdin.fileHandleForWriting
        return try await withCheckedThrowingContinuation { continuation in
            DispatchQueue.global().async {
                do {
                    try p.run()
                    let group = DispatchGroup()
                    for (pipe, json) in [(stdout, true), (stderr, false)] {
                        group.enter()
                        DispatchQueue.global().async {
                            while true {
                                let data = pipe.fileHandleForReading.availableData
                                if data.isEmpty { break }
                                let text = String(decoding: data, as: UTF8.self)
                                Task { @MainActor in
                                    if json { self.receive(text) } else { self.append(text) }
                                }
                            }
                            group.leave()
                        }
                    }
                    p.waitUntilExit(); group.wait()
                    Task { @MainActor in continuation.resume(returning: p.terminationStatus) }
                } catch { continuation.resume(throwing: error) }
            }
        }
    }
    func receive(_ text: String) {
        outputBuffer += text
        while let newline = outputBuffer.firstIndex(of: "\n") {
            let line = String(outputBuffer[..<newline]); outputBuffer.removeSubrange(...newline)
            do {
                let object = try JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any] ?? [:]
                guard object["protocol"] as? Int == 1 else { throw SetupFailure("Unsupported setup protocol.") }
                switch object["type"] as? String {
                case "plan":
                    planID = object["plan_id"] as? String ?? ""
                    details = object["description"] as? String ?? ""
                    prefix = URL(fileURLWithPath: object["prefix"] as! String)
                    phase = "installReview"; message = "Review the installation plan"
                    stage = 2
                case "progress": message = object["message"] as? String ?? "Working…"
                case "complete":
                    backendStatus = "complete"
                    let python = object["python"] as! String
                    installedPython = python
                    completion = "Command:\n\(python)\n\nArguments:\n-B -m composerlint.server"
                    completion += "\n\nSkills/source folder:\n\(source!.path)\n\nConnect automatically using Quick Connect above (supports Codex, Claude Desktop, Gemini CLI, Cursor, Kimi Code, and WorkBuddy), or paste these details into any MCP-compatible client. Restart or reconnect your client, start a fresh session, and verify version 0.2.0 and 18 tools. Authoritative Skills: composer-import, composer-review, composer-edit.\n\nNo AI client settings are changed without your approval. Preserve any intentional export/data overrides."
                case "error": backendStatus = object["message"] as? String ?? "Setup failed"; append(backendStatus + "\n")
                case "cancelled": backendStatus = "Cancelled"
                default: throw SetupFailure("Unknown setup protocol event.")
                }
            } catch { backendStatus = error.localizedDescription; cancel() }
        }
    }
    func approveInstallation() {
        guard phase == "installReview", !planID.isEmpty else { return }
        do {
            let data = try JSONSerialization.data(withJSONObject: ["action": "approve", "plan_id": planID])
            try input?.write(contentsOf: data + Data([10]))
            phase = "running"; message = "Starting approved installation…"
            stage = 3
        } catch { fail(error); cancel() }
    }
    func readBackendLog() {
        guard let prefix, let handle = try? FileHandle(forReadingFrom: prefix.appendingPathComponent("setup.log")) else { return }
        defer { try? handle.close() }
        do {
            try handle.seek(toOffset: logOffset)
            if let data = try handle.read(upToCount: 256 * 1024), !data.isEmpty { logOffset += UInt64(data.count); append(String(decoding: data, as: UTF8.self)) }
        } catch { append("Could not read setup log: \(error.localizedDescription)\n") }
    }
    func cancel() {
        cancelled = true; message = "Cancelling safely…"
        job?.cancel()
        if let process, process.isRunning { process.interrupt() }
    }
    func fail(_ error: Error) { phase = "error"; message = error.localizedDescription; append("\n\(message)\n") }
    func copyInstructions() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(completion, forType: .string)
        copiedInstructions = true
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            self?.copiedInstructions = false
        }
    }
    func saveLog() {
        let panel = NSSavePanel(); panel.nameFieldStringValue = "ComposerLint-setup-log.txt"
        if panel.runModal() == .OK, let url = panel.url { try? log.write(to: url, atomically: true, encoding: .utf8) }
    }
    let clientChoices: [(id: String, title: String)] = [
        ("codex", "Codex"),
        ("claude-desktop", "Claude Desktop"),
        ("gemini-cli", "Gemini CLI"),
        ("cursor", "Cursor"),
        ("kimi-code", "Kimi Code"),
        ("workbuddy", "WorkBuddy"),
    ]
    var connectClientTitle: String {
        clientChoices.first(where: { $0.id == connectClient })?.title ?? connectClient
    }
    func copyMCPJSON() {
        guard let installed = installedPython else { return }
        let payload: [String: Any] = [
            "mcpServers": [
                "composerlint": [
                    "command": installed,
                    "args": ["-B", "-m", "composerlint.server"],
                ]
            ]
        ]
        if let data = try? JSONSerialization.data(withJSONObject: payload, options: [.prettyPrinted, .sortedKeys]),
           let text = String(data: data, encoding: .utf8) {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text + "\n", forType: .string)
            copiedMCPJSON = true
            connectBanner = "Copied standard MCP JSON (works with DeepSeek-powered clients and any MCP-compatible app)."
            Task { [weak self] in
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                self?.copiedMCPJSON = false
            }
        }
    }
    func beginConnect(client: String) {
        guard let py = bootstrapPython, let installed = installedPython, let src = source else { return }
        cleanupConnectProcess()
        connectClient = client
        connectPhase = "loading"
        connectPlanID = ""
        connectConfigPath = ""
        connectBackupPath = nil
        connectDiff = ""
        connectSummary = ""
        connectAlreadyConfigured = false
        connectStatusMessage = "Preparing connection preview…"
        connectBuffer = ""
        connectSheetOpen = true
        let helper = src.appendingPathComponent("tools/connect_client.py").path
        let p = Process()
        p.executableURL = py
        p.arguments = ["-I", "-B", helper, "--json", "--client", client, "--python", installed, "--source", src.path]
        var env = sanitizedEnvironment()
        let hostEnv = ProcessInfo.processInfo.environment
        for key in ["CODEX_HOME", "KIMI_CODE_HOME", "CODEBUDDY_CONFIG_DIR"] {
            if let value = hostEnv[key], !value.isEmpty { env[key] = value }
        }
        p.environment = env
        let stdout = Pipe(); let stderr = Pipe(); let stdin = Pipe()
        p.standardOutput = stdout; p.standardError = stderr; p.standardInput = stdin
        connectProcess = p; connectInput = stdin.fileHandleForWriting
        DispatchQueue.global().async {
            do {
                try p.run()
                let group = DispatchGroup()
                for (pipe, isJSON) in [(stdout, true), (stderr, false)] {
                    group.enter()
                    DispatchQueue.global().async {
                        while true {
                            let data = pipe.fileHandleForReading.availableData
                            if data.isEmpty { break }
                            let text = String(decoding: data, as: UTF8.self)
                            Task { @MainActor in
                                if isJSON { self.receiveConnect(text) } else { self.append(text) }
                            }
                        }
                        group.leave()
                    }
                }
                p.waitUntilExit(); group.wait()
                Task { @MainActor in
                    if self.connectPhase == "loading" || self.connectPhase == "applying" {
                        self.connectPhase = "error"
                        self.connectStatusMessage = "Connection helper exited unexpectedly (code \(p.terminationStatus))."
                    }
                    self.connectProcess = nil; self.connectInput = nil
                }
            } catch {
                Task { @MainActor in
                    self.connectPhase = "error"
                    self.connectStatusMessage = error.localizedDescription
                    self.connectProcess = nil; self.connectInput = nil
                }
            }
        }
    }
    func receiveConnect(_ text: String) {
        connectBuffer += text
        while let newline = connectBuffer.firstIndex(of: "\n") {
            let line = String(connectBuffer[..<newline]); connectBuffer.removeSubrange(...newline)
            do {
                let object = try JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any] ?? [:]
                guard object["protocol"] as? Int == 1 else { throw SetupFailure("Unsupported connect protocol.") }
                switch object["type"] as? String {
                case "plan":
                    connectPlanID = object["plan_id"] as? String ?? ""
                    connectConfigPath = object["config_path"] as? String ?? ""
                    connectBackupPath = object["backup_path"] as? String
                    connectDiff = object["diff"] as? String ?? ""
                    connectSummary = object["summary"] as? String ?? ""
                    connectAlreadyConfigured = object["already_configured"] as? Bool ?? false
                    connectPhase = "review"
                    connectStatusMessage = connectAlreadyConfigured
                        ? "\(connectClientTitle) is already configured for this installation."
                        : "Review exact file changes before approving."
                case "complete":
                    let already = object["already_configured"] as? Bool ?? false
                    let backup = object["backup_path"] as? String
                    let notes = object["notes"] as? [String] ?? []
                    connectBackupPath = backup
                    connectPhase = "complete"
                    var msg = already
                        ? "\(connectClientTitle) was already up to date. No files were modified."
                        : "Connected ComposerLint to \(connectClientTitle)."
                    if let backup { msg += "\nBackup saved at: \(backup)" }
                    if !notes.isEmpty { msg += "\n\n" + notes.joined(separator: "\n") }
                    connectStatusMessage = msg
                    connectBanner = already
                        ? "\(connectClientTitle) is already connected."
                        : "Connected to \(connectClientTitle). Restart \(connectClientTitle) to load ComposerLint."
                case "cancelled":
                    connectPhase = "cancelled"
                    connectStatusMessage = object["message"] as? String ?? "Cancelled; no client files were modified."
                    connectSheetOpen = false
                case "error":
                    connectPhase = "error"
                    connectStatusMessage = object["message"] as? String ?? "Connection failed."
                default:
                    throw SetupFailure("Unknown connect protocol event.")
                }
            } catch {
                connectPhase = "error"
                connectStatusMessage = error.localizedDescription
                cleanupConnectProcess()
            }
        }
    }
    func approveConnect() {
        guard connectPhase == "review", !connectPlanID.isEmpty else { return }
        do {
            let data = try JSONSerialization.data(withJSONObject: ["action": "approve", "plan_id": connectPlanID])
            try connectInput?.write(contentsOf: data + Data([10]))
            connectPhase = "applying"
            connectStatusMessage = "Applying approved changes…"
        } catch {
            connectPhase = "error"
            connectStatusMessage = error.localizedDescription
        }
    }
    func cancelConnect() {
        if let input = connectInput, connectPhase == "review" {
            if let data = try? JSONSerialization.data(withJSONObject: ["action": "cancel"]) {
                try? input.write(contentsOf: data + Data([10]))
            }
        }
        cleanupConnectProcess()
        connectSheetOpen = false
    }
    func cleanupConnectProcess() {
        if let p = connectProcess, p.isRunning { p.interrupt() }
        connectProcess = nil; connectInput = nil
    }
}

struct SetupView: View {
    @ObservedObject var model: SetupModel
    private let accent = Color(red: 0.30, green: 0.78, blue: 0.66)
    private let steps = [
        ("Choose your setup", "Full experience or text analysis"),
        ("Prepare tools", "Review private Python and uv tools"),
        ("Review installation", "Approve the complete plan"),
        ("Install & verify", "Install official packages, then run checks"),
        ("Connect Your AI Client", "Connect automatically or copy MCP setup")
    ]
    private var title: String {
        switch model.phase {
        case "welcome": return "Make room for your next idea."
        case "bootstrapReview": return "Your tools. Your permission."
        case "installReview": return "Review before we install."
        case "complete": return "ComposerLint is ready."
        case "cancelled": return "Pick up where you left off."
        case "error", "unsupported": return "Let's resolve this first."
        default: return "Setting things up for you."
        }
    }
    private var subtitle: String {
        switch model.phase {
        case "welcome": return "A guided installation for your music workspace."
        case "bootstrapReview": return "Nothing is downloaded until you approve the plan below."
        case "installReview": return "Your tools are verified. Check the packages, official renderer and destinations."
        case "complete": return "One final connection, then bring your score to the conversation."
        case "cancelled", "error": return "Verified work is retained. Review the details before retrying."
        default: return "Follow the real installation stages. You can cancel safely."
        }
    }
    private var interrupted: Bool { ["error", "cancelled", "unsupported"].contains(model.phase) }
    private var icon: NSImage {
        NSImage(contentsOf: model.resources.appendingPathComponent("ComposerLint.icns")) ?? NSApplication.shared.applicationIconImage
    }
    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 20) {
                Image(nsImage: icon).resizable().frame(width: 72, height: 72)
                    .shadow(color: .black.opacity(0.25), radius: 8, y: 4)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 4) {
                    Text("ComposerLint").font(.title2.bold())
                    Text("SETUP · APPLE SILICON").font(.system(size: 10, weight: .semibold)).tracking(1.3).foregroundStyle(.white.opacity(0.68))
                }
                VStack(alignment: .leading, spacing: 20) {
                    ForEach(steps.indices, id: \.self) { index in
                        HStack(alignment: .top, spacing: 11) {
                            ZStack {
                                Circle().fill(index <= model.stage ? accent.opacity(index == model.stage ? 1 : 0.22) : Color.white.opacity(0.09))
                                if index < model.stage {
                                    Image(systemName: "checkmark").font(.system(size: 11, weight: .bold))
                                } else if index == model.stage && interrupted {
                                    Image(systemName: "pause.fill").font(.system(size: 10, weight: .bold))
                                } else { Text(String(index + 1)).font(.system(size: 11, weight: .semibold)) }
                            }.frame(width: 26, height: 26)
                                .foregroundStyle(index == model.stage ? Color(red: 0.04, green: 0.18, blue: 0.21) : .white)
                            VStack(alignment: .leading, spacing: 3) {
                                Text(steps[index].0).font(.system(size: 13, weight: index == model.stage ? .bold : .medium))
                                Text(steps[index].1).font(.system(size: 11)).foregroundStyle(.white.opacity(0.64)).fixedSize(horizontal: false, vertical: true)
                            }
                        }.opacity(index > model.stage ? 0.55 : 1)
                            .accessibilityElement(children: .ignore)
                            .accessibilityLabel("Step \(index + 1): \(steps[index].0), \(index < model.stage ? "complete" : index == model.stage ? "current" : "pending")")
                    }
                }.padding(.top, 6)
                Spacer(minLength: 12)
                VStack(alignment: .leading, spacing: 6) {
                    Label("Local by design", systemImage: "lock.shield").font(.system(size: 12, weight: .semibold))
                    Text("Your scores stay yours. No AI client settings are changed without your approval.")
                        .font(.system(size: 11)).foregroundStyle(.white.opacity(0.75)).fixedSize(horizontal: false, vertical: true)
                }.padding(12).frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
            }.padding(24).frame(width: 256).foregroundStyle(.white)
                .background(LinearGradient(colors: [Color(red: 0.06, green: 0.13, blue: 0.23), Color(red: 0.06, green: 0.25, blue: 0.28)], startPoint: .topLeading, endPoint: .bottomTrailing))
            VStack(alignment: .leading, spacing: 18) {
                HStack {
                    Text(model.phase == "complete" ? "SETUP COMPLETE" : "STEP \(model.stage + 1) OF 5")
                        .font(.system(size: 11, weight: .bold)).tracking(1.2)
                        .foregroundStyle(model.phase == "complete" ? Color.accentColor : .secondary)
                    Spacer()
                    Text("v0.2.0").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary)
                        .padding(.horizontal, 8).padding(.vertical, 3)
                        .background(Color.primary.opacity(0.06), in: Capsule())
                }
                VStack(alignment: .leading, spacing: 6) {
                    Text(title).font(.system(size: 27, weight: .bold, design: .rounded)).fixedSize(horizontal: false, vertical: true)
                    Text(subtitle).font(.subheadline).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        if model.phase == "welcome" {
                            VStack(alignment: .leading, spacing: 12) {
                                Text("Choose your installation").font(.headline)
                                modeCard("full", title: "Full experience", subtitle: "Notation, analysis and verified editing", symbol: "music.note.list")
                                modeCard("text", title: "Text analysis only", subtitle: "Musical analysis without notation viewer", symbol: "text.alignleft")
                            }
                            VStack(alignment: .leading, spacing: 10) {
                                Text("Before you begin").font(.headline)
                                Label(model.message, systemImage: "checkmark.circle.fill")
                                    .font(.subheadline).foregroundStyle(Color.accentColor)
                                Text("Private Python \(model.pins.python.version) and uv \(model.pins.uv.version) tools will be downloaded after your approval.")
                                    .font(.subheadline).foregroundStyle(.secondary)
                                Divider().opacity(0.4)
                                Text("Installation folder").font(.caption.bold()).foregroundStyle(.secondary)
                                Text(model.root.path).font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary).textSelection(.enabled)
                            }.padding(16).frame(maxWidth: .infinity, alignment: .leading)
                                .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
                                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.primary.opacity(0.08), lineWidth: 1))
                            Label("Not Developer ID signed or notarized. First launch may require Apple's per-app Open Anyway approval. See the release instructions.", systemImage: "info.circle")
                                .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                        } else if model.phase == "complete" {
                            HStack(alignment: .center, spacing: 12) {
                                Image(systemName: "checkmark.seal.fill").font(.title3).foregroundStyle(accent)
                                Text(model.message).font(.headline).textSelection(.enabled)
                            }.padding(14).frame(maxWidth: .infinity, alignment: .leading)
                                .background(accent.opacity(0.10), in: RoundedRectangle(cornerRadius: 12))
                                .overlay(RoundedRectangle(cornerRadius: 12).stroke(accent.opacity(0.28), lineWidth: 1))
                            VStack(alignment: .leading, spacing: 12) {
                                Label("Quick Connect", systemImage: "link.circle.fill").font(.headline).foregroundStyle(Color.accentColor)
                                Text("Choose your AI client to preview the exact config diff, back up any existing file, and approve before writing.")
                                    .font(.subheadline).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                                HStack(spacing: 10) {
                                    Picker("Client", selection: $model.selectedClient) {
                                        ForEach(model.clientChoices, id: \.id) { choice in
                                            Text(choice.title).tag(choice.id)
                                        }
                                    }.labelsHidden().pickerStyle(.menu).frame(width: 190)
                                    Button("Connect…") { model.beginConnect(client: model.selectedClient) }
                                        .buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
                                    Button {
                                        model.copyMCPJSON()
                                    } label: {
                                        if model.copiedMCPJSON {
                                            Label("Copied!", systemImage: "checkmark")
                                        } else {
                                            Label("Copy MCP JSON", systemImage: "doc.on.doc")
                                        }
                                    }.buttonStyle(.bordered)
                                }
                                Text("Copy MCP JSON works for DeepSeek-powered clients and any MCP-compatible app.")
                                    .font(.caption).foregroundStyle(.secondary)
                                if !model.connectBanner.isEmpty {
                                    Label(model.connectBanner, systemImage: "checkmark.circle.fill")
                                        .font(.caption).foregroundStyle(Color.accentColor)
                                        .padding(.top, 2)
                                }
                            }.padding(18).frame(maxWidth: .infinity, alignment: .leading)
                                .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
                                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.accentColor.opacity(0.35), lineWidth: 1.25))
                            DisclosureGroup("Manual configuration") {
                                VStack(alignment: .leading, spacing: 10) {
                                    Text(model.completion)
                                        .font(.system(size: 11.5, design: .monospaced))
                                        .lineSpacing(3.5).frame(maxWidth: .infinity, alignment: .leading)
                                        .textSelection(.enabled)
                                    HStack {
                                        Spacer()
                                        Button {
                                            model.copyInstructions()
                                        } label: {
                                            if model.copiedInstructions {
                                                Label("Copied!", systemImage: "checkmark")
                                            } else {
                                                Label("Copy Manual Instructions", systemImage: "doc.on.doc")
                                            }
                                        }.buttonStyle(.bordered).controlSize(.small)
                                    }
                                }.padding(12).frame(maxWidth: .infinity, alignment: .leading)
                                    .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
                                    .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08), lineWidth: 1))
                                    .padding(.top, 6)
                            }.font(.subheadline.weight(.medium))
                        } else {
                            HStack(alignment: .center, spacing: 12) {
                                if model.busy && model.phase != "installReview" { ProgressView().controlSize(.small) }
                                else { Image(systemName: interrupted ? "exclamationmark.circle.fill" : "list.bullet.clipboard").foregroundStyle(interrupted ? .orange : Color.accentColor) }
                                Text(model.message).font(.headline).textSelection(.enabled)
                            }.padding(14).frame(maxWidth: .infinity, alignment: .leading)
                                .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
                                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.primary.opacity(0.08), lineWidth: 1))
                            Text(model.details)
                                .font(.system(size: 12, design: model.phase == "installReview" ? .monospaced : .default))
                                .lineSpacing(4).padding(16).frame(maxWidth: .infinity, alignment: .leading)
                                .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
                                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.primary.opacity(0.08), lineWidth: 1))
                                .textSelection(.enabled)
                        }
                        if !model.log.isEmpty {
                            DisclosureGroup("Installation details and errors") {
                                ScrollView { Text(model.log).font(.system(.caption, design: .monospaced)).frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled) }
                                    .frame(height: 180).padding(10)
                                    .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
                                    .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08), lineWidth: 1))
                                    .padding(.top, 4)
                            }.font(.caption)
                        }
                    }.padding(.trailing, 8)
                }
                Divider()
                actions
            }.padding(28).frame(minWidth: 570, maxWidth: .infinity)
                .background(Color(nsColor: .windowBackgroundColor))
        }.frame(minWidth: 880, minHeight: 700).tint(Color(red: 0.08, green: 0.49, blue: 0.42))
            .sheet(isPresented: $model.connectSheetOpen) {
                ConnectSheetView(model: model)
            }
    }
    private func modeCard(_ value: String, title: String, subtitle: String, symbol: String) -> some View {
        Button { model.mode = value } label: {
            HStack(spacing: 14) {
                Image(systemName: symbol).font(.title2).frame(width: 30)
                VStack(alignment: .leading, spacing: 4) {
                    Text(title).font(.headline)
                    Text(subtitle).font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Image(systemName: model.mode == value ? "checkmark.circle.fill" : "circle").foregroundStyle(model.mode == value ? Color.accentColor : .secondary)
            }.padding(16).frame(maxWidth: .infinity, alignment: .leading)
                .background(model.mode == value ? Color.accentColor.opacity(0.08) : Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 14))
                .overlay(RoundedRectangle(cornerRadius: 14).stroke(model.mode == value ? Color.accentColor : Color.secondary.opacity(0.20), lineWidth: model.mode == value ? 1.5 : 1))
        }.buttonStyle(.plain).accessibilityValue(model.mode == value ? "Selected" : "Not selected")
    }
    private var actions: some View {
        HStack(spacing: 10) {
            if model.phase == "welcome" {
                Button("Close") { NSApplication.shared.terminate(nil) }
                Spacer()
                Button("Review Setup") { model.review() }.buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
            } else if model.phase == "bootstrapReview" {
                Button("Back") { model.phase = "welcome"; model.check() }
                Spacer()
                Button("Approve Prerequisites") { model.start() }.buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
            } else if model.phase == "installReview" {
                Button("Cancel") { model.cancel() }.disabled(model.cancelled)
                Spacer()
                Button("Approve Installation") { model.approveInstallation() }.buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
            } else if model.phase == "complete" {
                Menu("More") {
                    Button("Show Source Folder") { if let source = model.source { NSWorkspace.shared.open(source) } }
                    Button("Check / Run Again") { model.phase = "welcome"; model.check() }
                }
                Spacer()
                Button("Done") { NSApplication.shared.terminate(nil) }.buttonStyle(.bordered)
            } else if interrupted {
                Menu("Help") {
                    Button("Save Log…") { model.saveLog() }
                    Button("Manual Instructions") { NSWorkspace.shared.open(URL(string: "https://github.com/kyc-212/ComposerLint/blob/main/docs/INSTALL.md")!) }
                }
                Button("Close") { NSApplication.shared.terminate(nil) }
                Spacer()
                if model.phase != "unsupported" { Button("Retry") { model.phase = "welcome"; model.check() }.buttonStyle(.borderedProminent) }
            } else {
                Text("Verified work can be reused on retry.").font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("Cancel") { model.cancel() }.disabled(model.cancelled)
            }
        }.controlSize(.large)
    }
}
struct ConnectSheetView: View {
    @ObservedObject var model: SetupModel
    private var headerIcon: String {
        switch model.connectPhase {
        case "complete": return "checkmark.seal.fill"
        case "error": return "exclamationmark.triangle.fill"
        default: return "doc.text.magnifyingglass"
        }
    }
    private var headerColor: Color {
        switch model.connectPhase {
        case "complete": return Color(red: 0.08, green: 0.49, blue: 0.42)
        case "error": return .red
        default: return Color.accentColor
        }
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 10) {
                Image(systemName: headerIcon).font(.title2).foregroundStyle(headerColor)
                Text("Connect to \(model.connectClientTitle)").font(.title2.bold())
            }
            Text(model.connectStatusMessage)
                .font(.subheadline).foregroundStyle(model.connectPhase == "error" ? .red : .secondary)
                .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            if model.connectPhase == "loading" || model.connectPhase == "applying" {
                HStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text(model.connectStatusMessage).font(.caption).foregroundStyle(.secondary)
                }.padding(12).frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
            } else if model.connectPhase == "review" {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        Text(model.connectSummary)
                            .font(.system(size: 11.5, design: .monospaced))
                            .lineSpacing(3.5).padding(12).frame(maxWidth: .infinity, alignment: .leading)
                            .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
                            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08), lineWidth: 1))
                            .textSelection(.enabled)
                        if !model.connectDiff.isEmpty {
                            Text("Proposed config diff").font(.caption.bold()).foregroundStyle(.secondary)
                            VStack(alignment: .leading, spacing: 2) {
                                ForEach(Array(model.connectDiff.split(separator: "\n", omittingEmptySubsequences: false).enumerated()), id: \.offset) { _, rawLine in
                                    let line = String(rawLine)
                                    let isAdd = line.hasPrefix("+") && !line.hasPrefix("+++")
                                    let isDel = line.hasPrefix("-") && !line.hasPrefix("---")
                                    let isHunk = line.hasPrefix("@@")
                                    Text(line.isEmpty ? " " : line)
                                        .font(.system(size: 11, design: .monospaced))
                                        .foregroundStyle(isAdd ? Color.green : isDel ? Color.red : isHunk ? Color.accentColor : Color.primary)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .padding(.horizontal, 6).padding(.vertical, 1)
                                        .background(isAdd ? Color.green.opacity(0.10) : isDel ? Color.red.opacity(0.10) : Color.clear)
                                }
                            }.padding(8).frame(maxWidth: .infinity, alignment: .leading)
                                .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
                                .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.10), lineWidth: 1))
                                .textSelection(.enabled)
                        }
                    }
                }.frame(minHeight: 220, maxHeight: 380)
            }
            Divider()
            HStack {
                if model.connectPhase == "review" && !model.connectAlreadyConfigured {
                    Button("Cancel") { model.cancelConnect() }
                    Spacer()
                    Button("Approve & Apply") { model.approveConnect() }
                        .buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
                } else {
                    Spacer()
                    Button("Done") { model.cancelConnect() }.buttonStyle(.borderedProminent)
                }
            }.controlSize(.large)
        }.padding(24).frame(width: 640)
    }
}
final class AppDelegate: NSObject, NSApplicationDelegate {
    var model: SetupModel?
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if model?.busy == true { model?.cancel(); return .terminateCancel }
        return .terminateNow
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}
#if !SETUP_CORE_TEST
@main struct ComposerLintSetupApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var model = SetupModel()
    var body: some Scene {
        WindowGroup("ComposerLint Setup") {
            SetupView(model: model).onAppear { delegate.model = model; NSApp.activate(ignoringOtherApps: true) }
        }.defaultSize(width: 940, height: 740)
    }
}
#endif
