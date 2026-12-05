import SwiftUI

@main
struct SMonitorApp: App {
    var body: some Scene {
        WindowGroup {
            WebContainer()
                .ignoresSafeArea(.container, edges: .bottom)
        }
    }
}

/// The address of the web app, from Info.plist (set by the APP_SERVER_URL build setting).
enum AppConfig {
    static var serverURL: URL? {
        guard let text = Bundle.main.object(forInfoDictionaryKey: "AppServerURL") as? String,
              let url = URL(string: text.trimmingCharacters(in: .whitespaces)),
              url.scheme == "https", url.host != nil else { return nil }
        return url
    }
}

struct WebContainer: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> UINavigationController {
        let nav = UINavigationController(rootViewController: WebViewController(url: AppConfig.serverURL))
        nav.setNavigationBarHidden(true, animated: false)
        return nav
    }

    func updateUIViewController(_ controller: UINavigationController, context: Context) {}
}
