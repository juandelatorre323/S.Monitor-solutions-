import SwiftUI

@main
struct SMonitorApp: App {
    var body: some Scene {
        WindowGroup {
            WebContainer()
                .ignoresSafeArea(.container, edges: .bottom)
                // Links to the web app (universal links) open here instead of in Safari.
                .onContinueUserActivity(NSUserActivityTypeBrowsingWeb) { activity in
                    if let url = activity.webpageURL { AppRouter.shared.open(url) }
                }
                .onOpenURL { url in AppRouter.shared.open(url) }
        }
    }
}

enum AppConfig {
    /// The address of the web app, from Info.plist (set by the APP_SERVER_URL build setting).
    static var serverURL: URL? {
        guard let text = Bundle.main.object(forInfoDictionaryKey: "AppServerURL") as? String,
              let url = URL(string: text.trimmingCharacters(in: .whitespaces)),
              url.scheme == "https", url.host != nil else { return nil }
        return url
    }

    /// This build's version, e.g. "1.0". The web app sees it in the user agent.
    static var version: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "1.0"
    }
}

/// Sends links to the main web view, including ones that arrive before it has loaded.
final class AppRouter {
    static let shared = AppRouter()
    weak var web: WebViewController? {
        didSet { if let url = pending, web != nil { pending = nil; open(url) } }
    }
    private var pending: URL?

    func open(_ url: URL) {
        // smonitor://path opens that page of the web app; https links must be for the web app's site.
        var target = url
        if url.scheme == "smonitor", let base = AppConfig.serverURL {
            let path = (url.host.map { "/" + $0 } ?? "") + url.path
            var parts = URLComponents(url: base, resolvingAgainstBaseURL: false)
            parts?.path = path.isEmpty ? "/" : path
            parts?.query = url.query
            guard let built = parts?.url else { return }
            target = built
        }
        guard target.host?.lowercased() == AppConfig.serverURL?.host?.lowercased() else { return }
        guard let web else { pending = target; return }
        web.show(target)
    }
}

struct WebContainer: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UINavigationController {
        let page = WebViewController(url: AppConfig.serverURL)
        AppRouter.shared.web = page
        let nav = UINavigationController(rootViewController: page)
        nav.setNavigationBarHidden(true, animated: false)
        return nav
    }

    func updateUIViewController(_ controller: UINavigationController, context: Context) {}
}
