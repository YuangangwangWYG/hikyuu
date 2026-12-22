// macOS 通知器：用真实的 bundle id 发通知，避免 osascript 的「匿名请求」问题。
//
// <b>为什么需要它</b>：osascript 发出的通知在系统里归属 Script Editor2，
// 且被标记为 hasAnonymousIdentifier（无真实 bundle 标识符），
// 通知中心会将其排除在展示管线之外 —— 只进历史列表，不弹横幅。
// 本程序自带 bundle id，走正规应用通道，横幅正常弹出。
//
// <b>关键</b>：UNUserNotificationCenter 的投递是异步的，
// 进程必须在横幅<b>真正呈现</b>之后才退出，否则请求还没送达就被杀掉。
// 故用 delegate 的 willPresent 回调作为「已呈现」的信号。
//
// 用法：
//     hk_notify <标题> [副标题] [正文]
//
// 首次运行会弹出系统的「是否允许通知」授权框，同意后即可。
import Foundation
import UserNotifications

final class Delegate: NSObject, UNUserNotificationCenterDelegate {
    /// 横幅呈现的回调
    let semaphore = DispatchSemaphore(value: 0)
    var presented = false

    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                willPresent notification: UNNotification,
                                withCompletionHandler completionHandler:
                                @escaping (UNNotificationPresentationOptions) -> Void) {
        presented = true
        completionHandler([.banner, .sound])
        semaphore.signal()
    }

    /// 授权请求的回调
    let authSemaphore = DispatchSemaphore(value: 0)
    var granted = false
    var authError: Error?

    func handleAuth(granted: Bool, error: Error?) {
        self.granted = granted
        self.authError = error
        authSemaphore.signal()
    }
}

let args = CommandLine.arguments
guard args.count >= 2 else {
    FileHandle.standardError.write("用法: hk_notify <标题> [副标题] [正文]\n".data(using: .utf8)!)
    exit(2)
}

let title = args[1]
let subtitle = args.count >= 3 ? args[2] : ""
let body = args.count >= 4 ? args[3] : ""

let delegate = Delegate()
let center = UNUserNotificationCenter.current()
center.delegate = delegate

// 1) 请求授权（已授权时回调立即返回，不会重复弹框）
// <b>超时给足</b>：首次运行会弹系统的授权框，用户可能过一会儿才点，
// 10 秒不够 —— 超时退出会被系统记成「拒绝」，之后永远弹不出来。
center.requestAuthorization(options: [.alert, .sound]) { granted, error in
    delegate.handleAuth(granted: granted, error: error)
}
if delegate.authSemaphore.wait(timeout: .now() + 120) == .timedOut {
    FileHandle.standardError.write("授权请求超时\n".data(using: .utf8)!)
    exit(1)
}
if let error = delegate.authError {
    FileHandle.standardError.write("授权请求失败: \(error)\n".data(using: .utf8)!)
    exit(1)
}
if !delegate.granted {
    FileHandle.standardError.write("未获得通知权限（需在系统设置 → 通知 → HK 监控通知 中允许）\n".data(using: .utf8)!)
    exit(1)
}

// 2) 投递通知
let content = UNMutableNotificationContent()
content.title = title
if !subtitle.isEmpty {
    content.subtitle = subtitle
}
if !body.isEmpty {
    content.body = body
}
// <b>中断级别必须是 timeSensitive</b>：
//   · passive（默认）只进通知中心列表，不弹横幅
//   · active / timeSensitive 才会弹横幅
// <b>注意</b>：timeSensitive 能穿透「完全静音」，
// 但<b>穿不过「勿扰模式→延迟投递」</b>（实测仍为 delay delivery），
// 那种情况下横幅一样不显示，必须先关掉勿扰模式。
content.interruptionLevel = .timeSensitive
// 用 nil trigger 表示立即投递
let request = UNNotificationRequest(identifier: UUID().uuidString,
                                    content: content, trigger: nil)
let addSemaphore = DispatchSemaphore(value: 0)
var addFailed = false
center.add(request) { addError in
    if addError != nil {
        addFailed = true
    }
    addSemaphore.signal()
}
// 等投递请求被系统接收（这才是真正的失败点）
if addSemaphore.wait(timeout: .now() + 5) == .timedOut {
    FileHandle.standardError.write("投递请求超时\n".data(using: .utf8)!)
    exit(1)
}
if addFailed {
    FileHandle.standardError.write("投递失败\n".data(using: .utf8)!)
    exit(1)
}

// 3) 等待横幅呈现
// <b>LSUIElement 的后台应用不会收到 willPresent 回调</b>（无前台 UI），
// 所以这里通常会超时 —— 那不是失败，系统已把通知交给通知中心，
// 呈现样式可在系统日志里看到（alertStyle:"alert"）。
// 有回调时说明是前台运行，直接等它即可。
_ = delegate.semaphore.wait(timeout: .now() + 1)
exit(0)
