// macOS 通知器：把监控推送用<b>大窗口面板</b>展示，完整明细可见。
//
// <b>为什么不用横幅</b>：横幅只有一行，看不到榜单明细；
// 盯盘时需要的是「哪几只票、什么指标、多少数值」的完整清单。
//
// <b>架构</b>：
//   · daemon  常驻进程，按「监控分组」各托管一个置顶大窗口（LSUIElement，不占 Dock）
//   · client  每次推送把消息写入 inbox 并发 Darwin 通知，由 daemon 取用并显示
//   · 客户端发现 daemon 未运行时自动降级为横幅，保证消息不丢
//
// <b>用法</b>：
//     hk_notify daemon                      # 启动常驻面板（由 start_monitors 拉起）
//     hk_notify <标题> [副标题] [正文]        # 面板模式（默认）
//     hk_notify --banner <标题> [副标题] [正文]  # 只发横幅，不进面板
//     hk_notify --group <分组> <标题> [副标题] [正文]  # 指定窗口（分组名）
//     正文以 @ 开头时从文件读取（长清单用）
//
// 首次运行会弹出系统的「是否允许通知」授权框，同意后横幅降级路径才可用。
import AppKit
import Foundation
import UserNotifications

let INBOX_DIR = "/tmp/hk_notify_inbox"
let DAEMON_PID_FILE = INBOX_DIR + "/daemon.pid"
let DARWIN_NAME = "com.hikyuu.hk-notify.message"
// 面板宽度按实际推送正文的最长行（约 92 个显示字符）定，取 860 留余量，
// 既保证一行不折行，又不会盖住大半个屏幕
let PANEL_MAX_WIDTH: CGFloat = 860.0
let PANEL_MIN_HEIGHT: CGFloat = 240.0
let PANEL_MARGIN: CGFloat = 24.0
let BODY_FONT_SIZE: CGFloat = 13.0
// 默认分组：未显式指定分组的消息都进这个窗口
let DEFAULT_GROUP = "默认"

// ──────────────────────────────────────────────
//  消息模型

/// 正文行级颜色标记（由推送端在行首插入，渲染时去掉）
///
/// 用不可见控制字符，避免与业务文本冲突（需与 Python 侧保持一致）：
///   · MARK_BLACK 该行强制黑色（板块数据等背景信息）
///   · MARK_RED   该行强制红色
let MARK_BLACK = "\u{1}"
let MARK_RED = "\u{2}"

struct NotifyMsg: Codable {
    var title: String
    var subtitle: String
    var body: String
    var ts: String
    /// 所属监控分组：daemon 据此决定放进哪个窗口
    var group: String
    /// 消息级高亮开关：true 时本条消息里的个股按「是否首次出现」判色，
    /// 板块类监控传 false，整条消息保持常规文字色
    var highlight: Bool
}

/// 当前本地日期（yyyyMMdd）：用于台账按日失效
func currentDay() -> String {
    let f = DateFormatter()
    f.dateFormat = "yyyyMMdd"
    f.locale = Locale(identifier: "en_US_POSIX")
    return f.string(from: Date())
}

/// 从正文行提取股票代码（6 位数字），用于判断该股是否首次出现
///
/// 榜单行的格式是「序号. 代码 名称 ...」，序号本身也是数字，
/// 故先剥离「数字+点」的序号前缀，再取 6 位代码。
/// 取不到（如板块名、标题行）返回 nil，按常规文字色处理。
func extractStockCode(_ line: String) -> String? {
    var s = Substring(line)
    // 跳过前导空格
    while s.first == " " { s = s.dropFirst() }
    // 剥离序号前缀：「12. 」这种形式（数字 + 紧跟的点）
    var num = Substring(s)
    while let c = num.first, c.isNumber { num = num.dropFirst() }
    if num.first == "." {
        s = num.dropFirst()
        while s.first == " " { s = s.dropFirst() }
    }
    // 取连续的 6 位数字
    var digits = ""
    for ch in s {
        if ch.isNumber {
            digits.append(ch)
        } else if digits.isEmpty {
            continue
        } else {
            break
        }
        if digits.count == 6 { break }
    }
    return digits.count == 6 ? digits : nil
}

// ──────────────────────────────────────────────
//  个股出现台账
//
//  「只要股票出现过一次，就变黑色」是<b>跨窗口</b>的判定：
//  同一只票先出现在「换手率榜」，再出现在「量能四指标」时，
//  第二次也必须是黑色。故台账全局共享，不按窗口各自计数。

final class CodeLedger {
    static let shared = CodeLedger()

    /// 已经出现过的个股代码
    private var seen: Set<String> = []
    /// 台账所属的交易日（yyyyMMdd）：跨日自动清空
    private var day: String = ""

    /// 切到新的交易日时清空台账
    ///
    /// 面板常驻跨日运行，若不清空，明日首批出现的股票会被误判为「出现过」而全部标黑。
    /// 与 Python 侧榜单指纹的按日失效保持一致。
    private func rolloverIfNeeded() {
        let today = currentDay()
        guard !today.isEmpty, today != day else { return }
        day = today
        seen.removeAll()
    }

    /// 取出正文中「此前未出现过」的个股代码（不改变已见集合）
    func freshCodes(in body: String) -> Set<String> {
        rolloverIfNeeded()
        var fresh: Set<String> = []
        guard !body.isEmpty else { return fresh }
        for rawLine in body.components(separatedBy: "\n") {
            var line = rawLine
            if line.hasPrefix(MARK_BLACK) || line.hasPrefix(MARK_RED) {
                line.removeFirst()
            }
            guard let code = extractStockCode(line) else { continue }
            if !seen.contains(code) {
                fresh.insert(code)
            }
        }
        return fresh
    }

    /// 登记已出现的个股代码
    func mark(_ codes: Set<String>) {
        rolloverIfNeeded()
        seen.formUnion(codes)
    }
}

// ──────────────────────────────────────────────
//  面板窗口
//
//  每个分组一个独立窗口：不同监控的榜单互不干扰，
//  单独关闭其中一个不影响其余监控。

final class NotifyPanel {
    /// 一条推送及其判色结果
    struct Entry {
        let msg: NotifyMsg
        let arrived: Date
        /// 本条消息里「首次出现」的个股代码：这些行标红，其余标黑
        let freshCodes: Set<String>
    }

    let group: String
    private var window: NSWindow!
    private var textView: NSTextView!
    private var scrollView: NSScrollView!
    private var entries: [Entry] = []
    /// 用户是否已自行移动过窗口：移动过就不再由管理器重排位置
    private var userMoved = false
    /// 管理器正在设置位置：此时的 didMove 事件不算用户移动
    private var settingFrame = false
    /// 刷新重入保护
    private var refreshing = false

    init(group: String) {
        self.group = group
    }

    func setup() {
        let style: NSWindow.StyleMask = [.titled, .closable, .resizable, .fullSizeContentView]
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 900, height: 600),
                          styleMask: style, backing: .buffered, defer: false)
        window.title = "HK 监控 · \(group)"
        window.titlebarAppearsTransparent = true
        window.isReleasedWhenClosed = false
        // 普通窗口层级：可以放在其他应用（如 IDE）后面，不抢焦点也不遮挡工作
        window.level = .normal
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        window.hidesOnDeactivate = false
        window.isMovable = true
        // 面板不吃掉点击：用户要能直接操作下面的应用
        window.ignoresMouseEvents = false

        // 用户拖动窗口后不再由管理器重排位置
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(onMoved),
                           name: NSWindow.didMoveNotification, object: window)
        center.addObserver(self, selector: #selector(onResized),
                           name: NSWindow.didEndLiveResizeNotification, object: window)

        scrollView = NSScrollView(frame: NSRect(x: 0, y: 0, width: 900, height: 600))
        scrollView.hasVerticalScroller = true
        scrollView.autohidesScrollers = true
        scrollView.drawsBackground = false

        textView = NSTextView(frame: NSRect(x: 0, y: 0, width: 900, height: 600))
        textView.isEditable = false
        textView.isSelectable = true
        textView.drawsBackground = false
        textView.textContainerInset = NSSize(width: 12, height: 10)
        textView.autoresizingMask = [.width]
        textView.font = NSFont.monospacedSystemFont(ofSize: BODY_FONT_SIZE, weight: .regular)
        textView.textContainer?.widthTracksTextView = true
        scrollView.documentView = textView

        let content = NSView(frame: NSRect(x: 0, y: 0, width: 900, height: 600))
        content.addSubview(scrollView)
        scrollView.autoresizingMask = [.width, .height]
        window.contentView = content

        NotificationCenter.default.addObserver(
            self, selector: #selector(refresh),
            name: NSWindow.didResizeNotification, object: window)
    }

    /// 用户拖动了窗口：记住这个位置，之后刷新不再重排
    @objc private func onMoved() {
        if !settingFrame {
            userMoved = true
        }
    }

    /// 用户调整了窗口大小：宽度由用户决定，不再强制改回标准宽度
    @objc private func onResized() {
        if !settingFrame {
            userMoved = true
        }
    }

    /// 窗口是否已被用户挪过（挪过就不再由管理器定位）
    var isUserPositioned: Bool {
        return userMoved
    }

    func append(_ msg: NotifyMsg) {
        // 判色结果在入队时就定下来并随 Entry 一起保存：
        // 若在渲染时才登记已见代码，窗口尺寸变化触发的重绘会把原本标红的行变黑。
        let fresh = msg.highlight ? CodeLedger.shared.freshCodes(in: msg.body) : []
        entries.insert(Entry(msg: msg, arrived: Date(), freshCodes: fresh), at: 0)
        if entries.count > 200 {
            entries.removeLast(entries.count - 200)
        }
        CodeLedger.shared.mark(fresh)
        refresh()
    }

    /// 渲染面板内容
    ///
    /// 颜色规则：
    ///   · 板块数据（highlight=false）→ 一律黑色
    ///   · 个股数据：本条消息中<b>首次出现</b>的股票标红，已出现过的标黑
    ///     （「首次出现」按全局台账判定，跨窗口共享，不随时间恢复）
    @objc private func refresh() {
        // resizeToFit 会改窗口尺寸并触发 didResize → refresh，需防重入
        if refreshing {
            return
        }
        refreshing = true
        defer { refreshing = false }

        let content = NSMutableAttributedString()
        for (i, e) in entries.enumerated() {
            let m = e.msg
            if i > 0 {
                content.append(NSAttributedString(string: "\n"))
                content.append(NSAttributedString(string: String(repeating: "─", count: 64) + "\n",
                                                attributes: [.foregroundColor: NSColor.separatorColor]))
            }
            // 标题与副标题随正文一起判色：本条有新股则标题也标红
            let hasNew = !e.freshCodes.isEmpty
            let headColor: NSColor = hasNew ? .systemRed : .labelColor

            let head = "【\(m.ts)】\(m.title)\n"
            content.append(NSAttributedString(string: head, attributes: [
                .font: NSFont.systemFont(ofSize: 15, weight: .bold),
                .foregroundColor: headColor]))
            if !m.subtitle.isEmpty {
                let subColor: NSColor = hasNew ? .systemRed : .secondaryLabelColor
                content.append(NSAttributedString(string: m.subtitle + "\n", attributes: [
                    .font: NSFont.systemFont(ofSize: 12),
                    .foregroundColor: subColor]))
            }
            appendBody(content, body: m.body, freshCodes: e.freshCodes, msgHighlight: m.highlight)
        }
        textView.textStorage?.setAttributedString(content)
        textView.scrollRangeToVisible(NSRange(location: 0, length: 0))
        resizeToFit()
    }

    /// 追加正文，逐行判色
    ///
    /// 行首的 MARK_BLACK 强制该行黑色（板块数据）；
    /// 其余行按「该股票是否首次出现」判色：
    ///   · 首次出现 → 红色
    ///   · 出现过   → 黑色
    /// msgHighlight 为 false（板块类消息）时全部黑色。
    private func appendBody(_ content: NSMutableAttributedString,
                            body: String, freshCodes: Set<String>, msgHighlight: Bool) {
        let bodyFont = NSFont.monospacedSystemFont(ofSize: BODY_FONT_SIZE, weight: .regular)
        if body.isEmpty {
            content.append(NSAttributedString(string: "（无明细）\n", attributes: [
                .font: bodyFont, .foregroundColor: NSColor.labelColor]))
            return
        }
        for rawLine in body.components(separatedBy: "\n") {
            var line = rawLine
            var forcedBlack = false
            if line.hasPrefix(MARK_BLACK) {
                line.removeFirst()
                forcedBlack = true
            } else if line.hasPrefix(MARK_RED) {
                line.removeFirst()
            }

            var color = NSColor.labelColor
            if msgHighlight && !forcedBlack, let code = extractStockCode(line),
               freshCodes.contains(code) {
                color = .systemRed
            }
            content.append(NSAttributedString(string: line + "\n", attributes: [
                .font: bodyFont, .foregroundColor: color]))
        }
    }

    /// 正文实际占用的高度（用 layoutManager 的 usedRect 精确测量）
    ///
    /// 必须先确定宽度再测量：文本容器宽度变化会触发重新折行，
    /// 高度也随之改变，否则拿到的仍是上一宽度的结果。
    private func measuredContentHeight() -> CGFloat {
        guard let lm = textView.layoutManager, let tc = textView.textContainer else { return 0 }
        lm.ensureLayout(for: tc)
        return lm.usedRect(for: tc).height
    }

    /// 面板尺寸：宽度取满可用宽度（上限 PANEL_MAX_WIDTH），高度按实际排版撑开
    ///
    /// 只改尺寸，不改位置 —— 位置由用户拖动决定。
    /// 用户拖过窗口后，高度变化以<b>左上角</b>为锚点（AppKit 的 frame 原点在左下角，
    /// 直接改高度会让顶边上移，视觉上像是窗口自己动了）。
    private func resizeToFit() {
        guard let s = NSScreen.main else { return }
        let vf = s.visibleFrame

        var frame = window.frame
        let oldHeight = frame.size.height
        // 用户手动调过宽度就保留其宽度，否则用标准宽度
        if !userMoved {
            frame.size.width = min(PANEL_MAX_WIDTH, vf.width - PANEL_MARGIN * 2)
        }
        // 先落宽度，让文本按最终宽度折行
        settingFrame = true
        window.setFrame(frame, display: false)

        let height = preferredHeight()
        // 以左上角为锚点：高度变化时同步补偿原点，视觉位置保持不变
        var newFrame = window.frame
        newFrame.size.height = height
        if userMoved {
            newFrame.origin.y += oldHeight - height
        }
        window.setFrame(newFrame, display: true)
        settingFrame = false
    }

    /// 本窗口想要的高度（按实际排版测量，超出屏幕则截断）
    func preferredHeight() -> CGFloat {
        guard let s = NSScreen.main else { return PANEL_MIN_HEIGHT }
        let vf = s.visibleFrame
        let inset = textView.textContainerInset.height * 2
        let need = measuredContentHeight() + inset + 24
        return min(vf.height - PANEL_MARGIN * 2, max(PANEL_MIN_HEIGHT, need))
    }

    /// 设置窗口位置（不改尺寸：高度由内容自适应决定）
    func setOrigin(_ origin: NSPoint) {
        settingFrame = true
        window.setFrameOrigin(origin)
        settingFrame = false
    }

    /// 窗口当前的实际尺寸
    func currentHeight() -> CGFloat {
        return window.frame.height
    }

    func currentWidth() -> CGFloat {
        return window.frame.width
    }

    func show() {
        // 用 orderFront 而非 orderFrontRegardless：后者会强制提到最前，
        // 即使 level 为 .normal 也会压在其他应用上面。
        window.orderFront(nil)
    }
}

// ──────────────────────────────────────────────
//  daemon

/// 按分组管理面板窗口：每个监控分组一个独立窗口
final class PanelManager {
    static let shared = PanelManager()

    private var panels: [String: NotifyPanel] = [:]
    /// 分组的固定次序（决定窗口在屏幕上的纵向位置）
    private var order: [String] = []

    private init() {}

    func panel(for group: String) -> NotifyPanel {
        if let p = panels[group] {
            return p
        }
        let p = NotifyPanel(group: group)
        p.setup()
        panels[group] = p
        order.append(group)
        return p
    }

    func append(_ msg: NotifyMsg) {
        let group = msg.group.isEmpty ? DEFAULT_GROUP : msg.group
        let panel = self.panel(for: group)
        panel.append(msg)
        relayout()
    }

    /// 统一排布所有窗口：右上角起，自上而下按各窗口实际高度依次堆叠，互不遮挡
    ///
    /// <b>用户拖过的窗口不再重排</b>：位置以用户为准，只更新内容高度。
    /// 未拖过的窗口按内容高度自上而下排列，只调整纵向位置，不改高度。
    private func relayout() {
        guard let s = NSScreen.main, !order.isEmpty else { return }
        let vf = s.visibleFrame
        let available = vf.height - PANEL_MARGIN * 2

        // 用户已挪动的窗口不参与排布：它们的位置固定
        let movable = order.filter { !(panels[$0]?.isUserPositioned ?? false) }
        guard !movable.isEmpty else {
            for g in order {
                panels[g]?.show()
            }
            return
        }

        // 按各窗口当前实际高度自上而下排列（不缩放，改了会与内容高度脱节）
        var y = vf.maxY - PANEL_MARGIN
        for g in movable {
            guard let p = panels[g] else { continue }
            let h = min(p.currentHeight(), available)
            y -= h
            p.setOrigin(NSPoint(x: vf.maxX - p.currentWidth() - PANEL_MARGIN, y: y))
            p.show()
            y -= PANEL_MARGIN
        }
        // 已挪动的窗口只保持显示，不改位置
        for g in order where !movable.contains(g) {
            panels[g]?.show()
        }
    }
}

func run_daemon() {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)

    // 记录 pid，供客户端判断 daemon 是否存活
    try? FileManager.default.createDirectory(atPath: INBOX_DIR, withIntermediateDirectories: true)
    try? "\(ProcessInfo.processInfo.processIdentifier)".write(toFile: DAEMON_PID_FILE,
                                                             atomically: true, encoding: .utf8)

    // 启动时补上历史消息
    load_pending { msg in
        DispatchQueue.main.async { PanelManager.shared.append(msg) }
    }

    // 监听 Darwin 通知
    CFNotificationCenterAddObserver(CFNotificationCenterGetDarwinNotifyCenter(),
                                    Unmanaged.passUnretained(PanelManager.shared).toOpaque(),
                                    { _, observer, _, _, _ in
                                        guard let obs = observer else { return }
                                        let mgr = Unmanaged<PanelManager>.fromOpaque(obs).takeUnretainedValue()
                                        load_pending { msg in
                                            DispatchQueue.main.async { mgr.append(msg) }
                                        }
                                    },
                                    DARWIN_NAME as CFString, nil,
                                    .deliverImmediately)

    // 定时兜底轮询（Darwin 通知可能丢）
    Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { _ in
        load_pending { msg in
            DispatchQueue.main.async { PanelManager.shared.append(msg) }
        }
    }

    // 退出信号
    let term = DispatchSource.makeSignalSource(signal: SIGTERM)
    term.setEventHandler { NSApp.terminate(nil) }
    term.resume()
    let int = DispatchSource.makeSignalSource(signal: SIGINT)
    int.setEventHandler { NSApp.terminate(nil) }
    int.resume()

    app.run()
}

/// 读取 inbox 里尚未消费的消息（消费后删除文件）
func load_pending(_ handler: (NotifyMsg) -> Void) {
    guard let files = try? FileManager.default.contentsOfDirectory(atPath: INBOX_DIR) else { return }
    let msgs = files.filter { $0.hasSuffix(".json") }.sorted()
    for f in msgs {
        let path = INBOX_DIR + "/" + f
        guard let data = FileManager.default.contents(atPath: path),
              let msg = try? JSONDecoder().decode(NotifyMsg.self, from: data) else {
            try? FileManager.default.removeItem(atPath: path)
            continue
        }
        try? FileManager.default.removeItem(atPath: path)
        handler(msg)
    }
}

/// daemon 是否存活
func daemon_alive() -> Bool {
    guard let s = try? String(contentsOfFile: DAEMON_PID_FILE, encoding: .utf8),
          let pid = Int(s.trimmingCharacters(in: .whitespacesAndNewlines)) else { return false }
    return kill(pid_t(pid), 0) == 0
}

/// 等待 daemon 就绪
///
/// daemon 刚被拉起时，pid 文件可能还没写或进程尚未就绪；
/// 此时直接降级为横幅会造成「同一条推送既弹横幅又进面板」的重复。
/// 故这里短暂等待，避免误降级。
func wait_for_daemon(timeout: TimeInterval) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if daemon_alive() {
            return true
        }
        usleep(200_000)
    }
    return daemon_alive()
}

// ──────────────────────────────────────────────
//  客户端

func post_message(title: String, subtitle: String, body: String,
                  group: String, highlight: Bool) -> Bool {
    try? FileManager.default.createDirectory(atPath: INBOX_DIR, withIntermediateDirectories: true)
    let msg = NotifyMsg(title: title, subtitle: subtitle, body: body,
                        ts: DateFormatter.localizedString(from: Date(),
                                                         dateStyle: .none, timeStyle: .short),
                        group: group, highlight: highlight)
    let data = try? JSONEncoder().encode(msg)
    guard let data = data else { return false }
    let name = String(format: "%@-%@.json", msg.ts.replacingOccurrences(of: ":", with: ""),
                      String(UUID().uuidString.prefix(8)))
    do {
        try data.write(to: URL(fileURLWithPath: INBOX_DIR + "/" + name))
    } catch {
        return false
    }
    CFNotificationCenterPostNotification(CFNotificationCenterGetDarwinNotifyCenter(),
                                         CFNotificationName(DARWIN_NAME as CFString),
                                         nil, nil, true)
    return true
}

/// 横幅模式（daemon 不可用时的降级路径）
func send_banner(title: String, subtitle: String, body: String) {
    final class D: NSObject, UNUserNotificationCenterDelegate {
        let sem = DispatchSemaphore(value: 0)
        func userNotificationCenter(_ c: UNUserNotificationCenter,
                                    willPresent n: UNNotification,
                                    withCompletionHandler h:
                                    @escaping (UNNotificationPresentationOptions) -> Void) {
            h([.banner, .sound])
            sem.signal()
        }
    }
    let d = D()
    let center = UNUserNotificationCenter.current()
    center.delegate = d
    center.requestAuthorization(options: [.alert, .sound]) { granted, error in
        guard granted, error == nil else {
            FileHandle.standardError.write("未获得通知权限\n".data(using: .utf8)!)
            exit(1)
        }
        let content = UNMutableNotificationContent()
        content.title = title
        if !subtitle.isEmpty { content.subtitle = subtitle }
        if !body.isEmpty { content.body = body }
        content.interruptionLevel = .timeSensitive
        let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        center.add(req) { _ in
            _ = d.sem.wait(timeout: .now() + 3)
            exit(0)
        }
        _ = d.sem.wait(timeout: .now() + 5)
        exit(0)
    }
    _ = d.sem.wait(timeout: .now() + 120)
    exit(0)
}

// ──────────────────────────────────────────────
//  入口

let argv = CommandLine.arguments
guard argv.count >= 2 else {
    FileHandle.standardError.write("用法: hk_notify daemon | [--banner] [--group 分组] [--no-highlight] <标题> [副标题] [正文]\n".data(using: .utf8)!)
    exit(2)
}

if argv[1] == "daemon" {
    run_daemon()
    exit(0)
}

var rest = Array(argv.dropFirst())
var banner = false
var group = DEFAULT_GROUP
var highlight = true

// 选项可以出现在任意位置（正文里也可能有以 -- 开头的行），
// 故先取出所有选项，再把剩余的位置参数当作 标题/副标题/正文。
var positional: [String] = []
var i = 0
while i < rest.count {
    let a = rest[i]
    if a == "--banner" {
        banner = true
    } else if a == "--no-highlight" {
        // 板块类消息：不做红色高亮，始终常规文字色
        highlight = false
    } else if a == "--group" {
        i += 1
        guard i < rest.count else {
            FileHandle.standardError.write("--group 缺少分组名\n".data(using: .utf8)!)
            exit(2)
        }
        group = rest[i]
    } else if a.hasPrefix("--group=") {
        group = String(a.dropFirst("--group=".count))
    } else if a == "--" {
        // 显式结束选项，其后全是位置参数
        positional.append(contentsOf: rest[(i + 1)...])
        break
    } else {
        positional.append(a)
    }
    i += 1
}
rest = positional

guard let title = rest.first else {
    FileHandle.standardError.write("缺少标题\n".data(using: .utf8)!)
    exit(2)
}
let subtitle = rest.count >= 2 ? rest[1] : ""
var body = rest.count >= 3 ? rest[2] : ""
if body.hasPrefix("@") {
    // 正文从文件读取（长清单用）
    let p = String(body.dropFirst())
    body = (try? String(contentsOfFile: p, encoding: .utf8)) ?? "(读取正文失败)"
}

if banner {
    send_banner(title: title, subtitle: subtitle, body: body)
    exit(0)
}

// 面板模式：daemon 未就绪时短暂等待，避免误降级成横幅造成重复推送
if !wait_for_daemon(timeout: 3.0) {
    send_banner(title: title, subtitle: subtitle, body: body)
    exit(0)
}
if post_message(title: title, subtitle: subtitle, body: body,
                group: group, highlight: highlight) {
    exit(0)
}
send_banner(title: title, subtitle: subtitle, body: body)
