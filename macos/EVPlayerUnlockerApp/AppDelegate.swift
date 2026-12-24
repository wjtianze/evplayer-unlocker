import AppKit
import Darwin
import UniformTypeIdentifiers

/// Native macOS shell for EVPlayer Unlocker.
/// The window is built purely in code with AppKit; exporting is delegated to the
/// bundled Python engine (Contents/Resources/engine/EVPlayerUnlockerCLI), which
/// does the actual AES decryption and container verification.
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private var window: NSWindow!
    private var selectionLabel: NSTextField!
    private var outputField: NSTextField!
    private var ffmpegField: NSTextField!
    private var keysLabel: NSTextField!
    private var progressBar: NSProgressIndicator!
    private var logView: NSTextView!
    private var startButton: NSButton!
    private var stopButton: NSButton!
    private var lockable: [NSButton] = []

    private var files: [String] = []
    private var keyFile: String?
    private var child: Process?
    private var outPipe: Pipe?
    private var errPipe: Pipe?
    private var outData = Data()
    private var errData = Data()
    private var stopRequested = false
    private var busy = false

    private var appVersion: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) ?? "1.0.0"
    }

    // MARK: - Lifecycle

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        buildWindow()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        appendLog("EVPlayer Unlocker \(appVersion) — macOS 原生界面")
        appendLog("请先导入播放参数文件（JSON），或点击「准备 EVPlayer 副本」并用该副本播放已授权课程，再选择 .ev4a 视频或文件夹开始导出。")
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let child, child.isRunning { child.terminate() }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if busy {
            requestStop()
            return false
        }
        return true
    }

    // MARK: - Menu

    private func buildMenu() {
        let mainMenu = NSMenu()

        let appItem = NSMenuItem()
        mainMenu.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "关于 EVPlayer Unlocker", action: #selector(showAbout), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隐藏 EVPlayer Unlocker", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出 EVPlayer Unlocker", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        let editItem = NSMenuItem()
        mainMenu.addItem(editItem)
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu

        NSApp.mainMenu = mainMenu
    }

    @objc private func showAbout() {
        NSApp.activate(ignoringOtherApps: true)
        NSApp.orderFrontStandardAboutPanel(nil)
    }

    // MARK: - Window

    private func label(_ text: String, size: CGFloat = 13, weight: NSFont.Weight = .regular,
                       color: NSColor = .labelColor) -> NSTextField {
        let field = NSTextField(labelWithString: text)
        field.font = NSFont.systemFont(ofSize: size, weight: weight)
        field.textColor = color
        field.lineBreakMode = .byTruncatingMiddle
        field.translatesAutoresizingMaskIntoConstraints = false
        return field
    }

    private func button(_ title: String, action: Selector) -> NSButton {
        let control = NSButton(title: title, target: self, action: action)
        control.bezelStyle = .rounded
        control.translatesAutoresizingMaskIntoConstraints = false
        return control
    }

    private func textField(placeholder: String) -> NSTextField {
        let field = NSTextField(string: "")
        field.placeholderString = placeholder
        field.font = NSFont.systemFont(ofSize: 13)
        field.bezelStyle = .roundedBezel
        field.lineBreakMode = .byTruncatingMiddle
        field.translatesAutoresizingMaskIntoConstraints = false
        field.setContentHuggingPriority(.init(1), for: .horizontal)
        field.setContentCompressionResistancePriority(.init(1), for: .horizontal)
        return field
    }

    private func fieldRow(title: String, field: NSTextField, button: NSButton) -> NSStackView {
        let name = label(title, color: .secondaryLabelColor)
        name.alignment = .right
        name.widthAnchor.constraint(equalToConstant: 104).isActive = true
        let row = NSStackView(views: [name, field, button])
        row.orientation = .horizontal
        row.spacing = 8
        row.alignment = .centerY
        row.translatesAutoresizingMaskIntoConstraints = false
        return row
    }

    private func addFullWidth(_ view: NSView, to stack: NSStackView) {
        stack.addArrangedSubview(view)
        view.translatesAutoresizingMaskIntoConstraints = false
        view.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
    }

    private func buildWindow() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 780, height: 600),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "EVPlayer Unlocker \(appVersion)"
        window.minSize = NSSize(width: 680, height: 520)
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.center()

        let content = NSView()
        window.contentView = content

        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 10
        stack.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 20),
            stack.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -20),
            stack.topAnchor.constraint(equalTo: content.topAnchor, constant: 18),
            stack.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -18),
        ])

        let title = label("EVPlayer 视频导出", size: 20, weight: .bold)
        addFullWidth(title, to: stack)
        let subtitle = label("导入播放参数文件（JSON），或用「准备 EVPlayer 副本」播放已授权课程后，选择同一课程视频导出为 MP4。",
                             size: 13, color: .secondaryLabelColor)
        subtitle.maximumNumberOfLines = 2
        subtitle.lineBreakMode = .byWordWrapping
        subtitle.cell?.wraps = true
        addFullWidth(subtitle, to: stack)

        // Pickers
        let paramsButton = button("导入参数文件", action: #selector(chooseParams))
        let playerButton = button("准备 EVPlayer 副本", action: #selector(preparePlayer))
        let videosButton = button("选择视频", action: #selector(chooseVideos))
        let folderButton = button("选择文件夹", action: #selector(chooseFolder))
        let pickRow = NSStackView(views: [paramsButton, playerButton, videosButton, folderButton])
        pickRow.orientation = .horizontal
        pickRow.spacing = 8
        pickRow.alignment = .centerY
        addFullWidth(pickRow, to: stack)
        lockable.append(contentsOf: [paramsButton, playerButton, videosButton, folderButton])

        selectionLabel = label("尚未选择视频", color: .labelColor)
        addFullWidth(selectionLabel, to: stack)

        keysLabel = label("尚未导入播放参数（未导入时读取正在运行的 EVPlayer 副本）", color: .secondaryLabelColor)
        addFullWidth(keysLabel, to: stack)

        // Output folder
        outputField = textField(placeholder: "选择输出文件夹")
        let outButton = button("选择", action: #selector(chooseOutput))
        let outRow = fieldRow(title: "输出文件夹", field: outputField, button: outButton)
        addFullWidth(outRow, to: stack)
        lockable.append(outButton)

        // FFmpeg
        let bundledFfmpeg = bundledFfmpegPath()
        ffmpegField = textField(placeholder: "可选：ffmpeg 可执行文件（如 /opt/homebrew/bin/ffmpeg）")
        if let bundledFfmpeg { ffmpegField.stringValue = bundledFfmpeg }
        let ffButton = button("选择", action: #selector(chooseFfmpeg))
        let ffRow = fieldRow(title: bundledFfmpeg == nil ? "FFmpeg（可选）" : "FFmpeg（内置）", field: ffmpegField, button: ffButton)
        addFullWidth(ffRow, to: stack)
        lockable.append(ffButton)

        let hint = label(bundledFfmpeg == nil
                            ? "原文件保留，不覆盖同名结果。选择 FFmpeg 后会额外完整验证音视频；不选择时只验证 MP4 结构。"
                            : "原文件保留，不覆盖同名结果。默认使用内置 FFmpeg 完整验证音视频；清空该栏则只验证 MP4 结构。",
                         size: 12, color: .secondaryLabelColor)
        addFullWidth(hint, to: stack)

        // Progress
        progressBar = NSProgressIndicator()
        progressBar.style = .bar
        progressBar.isIndeterminate = false
        progressBar.minValue = 0
        progressBar.maxValue = 100
        progressBar.doubleValue = 0
        progressBar.translatesAutoresizingMaskIntoConstraints = false
        addFullWidth(progressBar, to: stack)

        // Log
        logView = NSTextView(frame: NSRect(x: 0, y: 0, width: 640, height: 200))
        logView.isEditable = false
        logView.isSelectable = true
        logView.isRichText = false
        logView.drawsBackground = true
        logView.backgroundColor = .textBackgroundColor
        logView.textColor = .labelColor
        logView.font = NSFont.systemFont(ofSize: 12)
        logView.textContainerInset = NSSize(width: 6, height: 6)
        logView.isVerticallyResizable = true
        logView.isHorizontallyResizable = false
        logView.autoresizingMask = [.width]
        logView.textContainer?.widthTracksTextView = true
        logView.isAutomaticQuoteSubstitutionEnabled = false
        logView.isAutomaticDashSubstitutionEnabled = false

        let scroll = NSScrollView()
        scroll.translatesAutoresizingMaskIntoConstraints = false
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.borderType = .bezelBorder
        scroll.documentView = logView
        scroll.setContentHuggingPriority(.init(1), for: .vertical)
        scroll.setContentCompressionResistancePriority(.init(1), for: .vertical)
        scroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 180).isActive = true
        addFullWidth(scroll, to: stack)

        // Action row
        startButton = button("开始导出", action: #selector(startExport))
        startButton.bezelColor = .controlAccentColor
        stopButton = button("停止", action: #selector(requestStop))
        stopButton.isEnabled = false
        let actionRow = NSStackView(views: [startButton, stopButton])
        actionRow.orientation = .horizontal
        actionRow.spacing = 8
        actionRow.alignment = .centerY
        addFullWidth(actionRow, to: stack)
    }

    // MARK: - Panels

    @objc private func chooseParams() {
        guard !busy else { return }
        let panel = NSOpenPanel()
        panel.title = "选择播放参数文件"
        panel.message = "选择包含播放参数（master 与 operations）的 JSON 文件"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        if let type = UTType(filenameExtension: "json") {
            panel.allowedContentTypes = [type]
        }
        guard panel.runModal() == .OK, let url = panel.url else { return }
        checkAndUseKeyFile(url.path)
    }

    @objc private func preparePlayer() {
        guard !busy else { return }
        guard let engine = engineURL() else {
            showAlert("缺少导出引擎", "应用内未找到导出引擎，请重新构建或安装 EVPlayer Unlocker。")
            return
        }
        let task = Process()
        task.executableURL = engine
        task.arguments = ["prepare-player", "--launch"]
        let pipe = Pipe()
        task.standardOutput = pipe
        task.standardError = pipe
        task.standardInput = FileHandle.nullDevice
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONUTF8"] = "1"
        environment["PYTHONIOENCODING"] = "utf-8"
        task.environment = environment
        appendLog("正在准备 EVPlayer 参数读取副本（原应用不会被修改）……")
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            let text = String(decoding: data, as: UTF8.self)
            DispatchQueue.main.async {
                for line in text.split(separator: "\n") where !line.isEmpty {
                    self?.appendLog(String(line))
                }
            }
        }
        task.terminationHandler = { [weak self] finished in
            pipe.fileHandleForReading.readabilityHandler = nil
            let rest = pipe.fileHandleForReading.readDataToEndOfFile()
            let text = String(decoding: rest, as: UTF8.self)
            DispatchQueue.main.async {
                for line in text.split(separator: "\n") where !line.isEmpty {
                    self?.appendLog(String(line))
                }
                if finished.terminationStatus == 0 {
                    self?.appendLog("EVPlayer 副本已启动。请在该窗口中打开课程并正常播放，然后回来点击“开始导出”。")
                } else {
                    self?.appendLog("准备 EVPlayer 副本失败，请查看上方日志。", isError: true)
                }
            }
        }
        do {
            try task.run()
        } catch {
            appendLog("启动失败：\(error.localizedDescription)", isError: true)
        }
    }

    @objc private func chooseVideos() {
        guard !busy else { return }
        let panel = NSOpenPanel()
        panel.title = "选择 EV4A 视频"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = true
        guard panel.runModal() == .OK else { return }
        let urls = panel.urls.filter { $0.pathExtension.lowercased() == "ev4a" }
        guard !urls.isEmpty else {
            showAlert("没有可导出的视频", "请选择扩展名为 .ev4a 的视频文件。")
            return
        }
        files = urls.map { $0.path }
        selectionLabel.stringValue = "已选择 \(files.count) 个视频"
        selectionLabel.toolTip = files.joined(separator: "\n")
        if outputField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            outputField.stringValue = urls[0].deletingLastPathComponent().appendingPathComponent("MP4导出").path
        }
    }

    @objc private func chooseFolder() {
        guard !busy else { return }
        let panel = NSOpenPanel()
        panel.title = "选择课程文件夹"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        files = [url.path]
        selectionLabel.stringValue = url.path
        if outputField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            let destination = url.deletingLastPathComponent().appendingPathComponent(url.lastPathComponent + "_MP4")
            outputField.stringValue = destination.path
        }
    }

    @objc private func chooseOutput() {
        guard !busy else { return }
        let panel = NSOpenPanel()
        panel.title = "选择输出文件夹"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        outputField.stringValue = url.path
    }

    @objc private func chooseFfmpeg() {
        guard !busy else { return }
        let panel = NSOpenPanel()
        panel.title = "选择 ffmpeg 可执行文件"
        panel.message = "选择 ffmpeg 可执行文件（例如 Homebrew 安装的 /opt/homebrew/bin/ffmpeg）"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        if FileManager.default.fileExists(atPath: "/opt/homebrew/bin") {
            panel.directoryURL = URL(fileURLWithPath: "/opt/homebrew/bin")
        }
        guard panel.runModal() == .OK, let url = panel.url else { return }
        ffmpegField.stringValue = url.path
    }

    // MARK: - Parameters

    private func engineURL() -> URL? {
        let manager = FileManager.default
        if let override = ProcessInfo.processInfo.environment["EVPLAYER_ENGINE"],
           manager.isExecutableFile(atPath: override) {
            return URL(fileURLWithPath: override)
        }
        if let resources = Bundle.main.resourceURL {
            let candidate = resources.appendingPathComponent("engine/EVPlayerUnlockerCLI")
            if manager.isExecutableFile(atPath: candidate.path) { return candidate }
        }
        return nil
    }

    private func bundledFfmpegPath() -> String? {
        guard let resources = Bundle.main.resourceURL else { return nil }
        let candidate = resources.appendingPathComponent("engine/ffmpeg")
        return FileManager.default.isExecutableFile(atPath: candidate.path) ? candidate.path : nil
    }

    private func checkAndUseKeyFile(_ path: String) {
        guard let engine = engineURL() else {
            showAlert("缺少导出引擎", "应用内未找到导出引擎，请重新构建或安装 EVPlayer Unlocker。")
            return
        }
        let check = Process()
        check.executableURL = engine
        check.arguments = ["check-keys", path]
        let pipe = Pipe()
        check.standardOutput = pipe
        check.standardError = pipe
        check.standardInput = FileHandle.nullDevice
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONUTF8"] = "1"
        environment["PYTHONIOENCODING"] = "utf-8"
        check.environment = environment
        do {
            try check.run()
        } catch {
            showAlert("无法验证播放参数", error.localizedDescription)
            return
        }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        check.waitUntilExit()
        let text = String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        let name = URL(fileURLWithPath: path).lastPathComponent
        if check.terminationStatus == 0 {
            keyFile = path
            keysLabel.stringValue = "已载入播放参数：\(name)（内容不显示）"
            keysLabel.textColor = .labelColor
            appendLog("已载入播放参数：\(name)（内容不显示）")
        } else {
            keyFile = nil
            keysLabel.stringValue = "尚未导入播放参数"
            keysLabel.textColor = .secondaryLabelColor
            let message = text.isEmpty ? "无法读取该文件。" : text
            appendLog("播放参数文件无效：\(message)", isError: true)
            showAlert("播放参数文件无效", message)
        }
    }

    // MARK: - Export

    @objc private func startExport() {
        guard !busy else { return }
        guard !files.isEmpty else {
            showAlert("请选择文件", "请先选择视频或文件夹。")
            return
        }
        let output = outputField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !output.isEmpty else {
            showAlert("请选择输出位置", "请先选择输出文件夹。")
            return
        }
        let ffmpeg = ffmpegField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        if !ffmpeg.isEmpty {
            var isDirectory: ObjCBool = false
            if !FileManager.default.fileExists(atPath: ffmpeg, isDirectory: &isDirectory) || isDirectory.boolValue {
                showAlert("FFmpeg 路径无效", "指定的 FFmpeg 不存在：\(ffmpeg)")
                return
            }
        }
        guard let engine = engineURL() else {
            showAlert("缺少导出引擎", "应用内未找到导出引擎，请重新构建或安装 EVPlayer Unlocker。")
            return
        }

        var arguments = ["export"] + files + ["--out-dir", output]
        if let keyFile {
            arguments += ["--key-file", keyFile]
        }
        if !ffmpeg.isEmpty { arguments += ["--ffmpeg", ffmpeg] }

        let task = Process()
        task.executableURL = engine
        task.arguments = arguments
        let stdout = Pipe()
        let stderr = Pipe()
        task.standardOutput = stdout
        task.standardError = stderr
        task.standardInput = FileHandle.nullDevice
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONUTF8"] = "1"
        environment["PYTHONIOENCODING"] = "utf-8"
        task.environment = environment

        child = task
        outPipe = stdout
        errPipe = stderr
        outData = Data()
        errData = Data()
        stopRequested = false
        setBusy(true)
        progressBar.doubleValue = 0
        if keyFile == nil {
            appendLog("开始导出……（未导入参数文件，将从正在运行的 EVPlayer 副本读取播放参数）")
        } else {
            appendLog("开始导出……")
        }

        stdout.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            DispatchQueue.main.async { self?.consume(data, isError: false) }
        }
        stderr.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            DispatchQueue.main.async { self?.consume(data, isError: true) }
        }
        task.terminationHandler = { [weak self] finished in
            stdout.fileHandleForReading.readabilityHandler = nil
            stderr.fileHandleForReading.readabilityHandler = nil
            let status = finished.terminationStatus
            // Never let a blocked pipe freeze the UI: recover shortly even if
            // some descendant still holds the output open.
            DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in
                guard let self, self.child === finished else { return }
                self.appendLog("导出进程已结束，正在恢复界面。", isError: false)
                self.finishExport(status: status)
            }
            let restOut = stdout.fileHandleForReading.readDataToEndOfFile()
            let restErr = stderr.fileHandleForReading.readDataToEndOfFile()
            DispatchQueue.main.async { [weak self] in
                guard let self, self.child === finished else { return }
                self.consume(restOut, isError: false)
                self.consume(restErr, isError: true)
                self.finishExport(status: status)
            }
        }
        do {
            try task.run()
        } catch {
            child = nil
            outPipe = nil
            errPipe = nil
            setBusy(false)
            appendLog("启动失败：\(error.localizedDescription)", isError: true)
            showAlert("无法启动导出", error.localizedDescription)
        }
    }

    @objc private func requestStop() {
        guard busy, let task = child, !stopRequested else { return }
        stopRequested = true
        stopButton.isEnabled = false
        appendLog("正在停止，请等待当前操作结束……")
        let pid = task.processIdentifier
        task.terminate()
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in
            guard let self, self.child === task, task.isRunning else { return }
            self.appendLog("停止请求未及时生效，正在发送中断信号……")
            task.interrupt()
            DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in
                guard let self, self.child === task, task.isRunning else { return }
                self.appendLog("导出进程仍未退出，正在强制结束。")
                kill(pid, SIGKILL)
                self.finishExport(status: -1)
            }
        }
    }

    private func consume(_ data: Data, isError: Bool) {
        if isError { errData.append(data) } else { outData.append(data) }
        while true {
            let buffer = isError ? errData : outData
            guard let newline = buffer.firstIndex(of: 0x0A) else { break }
            let lineData = buffer.subdata(in: buffer.startIndex..<newline)
            var remainder = buffer
            remainder.removeSubrange(buffer.startIndex...newline)
            if isError { errData = remainder } else { outData = remainder }
            handle(line: String(decoding: lineData, as: UTF8.self), isError: isError)
        }
    }

    private func handle(line rawLine: String, isError: Bool) {
        let line = rawLine.trimmingCharacters(in: CharacterSet(charactersIn: "\r"))
        if line.hasPrefix("PROGRESS ") {
            if let value = Double(line.dropFirst("PROGRESS ".count)) {
                progressBar.doubleValue = min(100, max(0, value))
            }
            return
        }
        if line.isEmpty { return }
        appendLog(line, isError: isError)
    }

    private func finishExport(status: Int32) {
        // Flush any trailing data without a newline.
        if !outData.isEmpty {
            appendLog(String(decoding: outData, as: UTF8.self), isError: false)
            outData = Data()
        }
        if !errData.isEmpty {
            appendLog(String(decoding: errData, as: UTF8.self), isError: true)
            errData = Data()
        }
        child = nil
        outPipe = nil
        errPipe = nil
        setBusy(false)
        if stopRequested {
            appendLog("已停止。")
        } else if status == 0 {
            progressBar.doubleValue = 100
            appendLog("处理结束。")
        } else {
            appendLog("导出未全部成功，请查看上方日志。", isError: true)
        }
        stopRequested = false
    }

    private func setBusy(_ value: Bool) {
        busy = value
        for control in lockable { control.isEnabled = !value }
        startButton.isEnabled = !value
        stopButton.isEnabled = value
    }

    // MARK: - Log and alerts

    private func appendLog(_ text: String, isError: Bool = false) {
        let line = text.hasSuffix("\n") ? text : text + "\n"
        let color: NSColor = isError ? .systemRed : .labelColor
        let attributed = NSAttributedString(string: line, attributes: [
            .font: NSFont.systemFont(ofSize: 12),
            .foregroundColor: color,
        ])
        logView.textStorage?.append(attributed)
        logView.scrollToEndOfDocument(nil)
    }

    private func showAlert(_ title: String, _ message: String) {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = message
        alert.alertStyle = .informational
        alert.addButton(withTitle: "好")
        if let window {
            alert.beginSheetModal(for: window)
        } else {
            alert.runModal()
        }
    }
}
