import UIKit
import WebKit

/// Shows the web app. Handles what a plain web view doesn't: confirm/alert dialogs, the
/// Print buttons (window.print), pages opened in a new tab, CSV downloads, links to other
/// sites (opened in Safari), pull to refresh and an offline screen.
final class WebViewController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler,
                               WKDownloadDelegate {
    private let startURL: URL?
    private var configuration: WKWebViewConfiguration?
    private(set) var webView: WKWebView!
    private let errorView = UIStackView()
    private let errorLabel = UILabel()
    private var downloadFile: URL?
    private let isPopup: Bool

    /// The main screen.
    init(url: URL?) {
        startURL = url
        isPopup = false
        super.init(nibName: nil, bundle: nil)
    }

    /// A page the site opened in a new tab (e.g. "Print pass"). WebKit supplies the configuration.
    init(popupConfiguration: WKWebViewConfiguration) {
        startURL = nil
        configuration = popupConfiguration
        isPopup = true
        super.init(nibName: nil, bundle: nil)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        let config = configuration ?? WebViewController.makeConfiguration()
        if configuration == nil {
            // Popups share the opener's content controller, so the handler is added once.
            config.userContentController.add(WeakHandler(self), name: "print")
        }
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = true
        webView.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(webView)
        NSLayoutConstraint.activate([
            webView.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            webView.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            webView.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: view.trailingAnchor),
        ])
        let refresh = UIRefreshControl()
        refresh.addTarget(self, action: #selector(reload), for: .valueChanged)
        webView.scrollView.refreshControl = refresh
        buildErrorView()

        if isPopup {
            navigationItem.rightBarButtonItem = UIBarButtonItem(barButtonSystemItem: .done, target: self,
                                                                action: #selector(close))
            navigationItem.leftBarButtonItem = UIBarButtonItem(image: UIImage(systemName: "printer"),
                                                               style: .plain, target: self,
                                                               action: #selector(printPage))
        } else if let url = startURL {
            webView.load(URLRequest(url: url))
            checkServerSupportsThisVersion(url)
        } else {
            showError("This build has no server address. Set APP_SERVER_URL to the app's https address and build again.",
                      retry: false)
        }
    }

    static func makeConfiguration() -> WKWebViewConfiguration {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()          // keeps sign-ins between launches
        // The web app reads this to know it's in the app and which version (timeclock/native.py).
        config.applicationNameForUserAgent = "SMonitorApp/\(AppConfig.version)"
        // window.print() does nothing in a web view: send it to the app instead.
        let script = WKUserScript(
            source: "window.print = function () { window.webkit.messageHandlers.print.postMessage(document.title); };",
            injectionTime: .atDocumentStart, forMainFrameOnly: true)
        config.userContentController.addUserScript(script)
        return config
    }

    /// Load a page of the web app (from a universal link) in the main view.
    func show(_ url: URL) {
        loadViewIfNeeded()                             // a link can arrive before the screen is shown
        if presentedViewController != nil { dismiss(animated: false) }
        hideError()
        webView.load(URLRequest(url: url))
    }

    /// Ask the web app whether it still supports this version (GET /app/config) and, if not,
    /// point the user to TestFlight for the latest build.
    private func checkServerSupportsThisVersion(_ base: URL) {
        var request = URLRequest(url: base.appendingPathComponent("app/config"))
        request.setValue("SMonitorApp/\(AppConfig.version)", forHTTPHeaderField: "User-Agent")
        request.cachePolicy = .reloadIgnoringLocalCacheData
        URLSession.shared.dataTask(with: request) { [weak self] data, response, _ in
            guard let data, (response as? HTTPURLResponse)?.statusCode == 200,
                  let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  json["supported"] as? Bool == false else { return }
            let message = json["update_message"] as? String ?? "Please install the latest version from TestFlight."
            DispatchQueue.main.async { self?.showUpdateNeeded(message) }
        }.resume()
    }

    private func showUpdateNeeded(_ message: String) {
        let alert = UIAlertController(title: "Update needed", message: message, preferredStyle: .alert)
        if let testflight = URL(string: "itms-beta://"), UIApplication.shared.canOpenURL(testflight) {
            alert.addAction(UIAlertAction(title: "Open TestFlight", style: .default) { _ in
                UIApplication.shared.open(testflight)
            })
        }
        alert.addAction(UIAlertAction(title: "Later", style: .cancel))
        presentDialog(alert) {}
    }

    // MARK: - Actions

    @objc private func reload() {
        hideError()
        if webView.url == nil, let url = startURL {
            webView.load(URLRequest(url: url))
        } else {
            webView.reload()
        }
        webView.scrollView.refreshControl?.endRefreshing()
    }

    @objc private func close() { dismiss(animated: true) }

    @objc private func printPage() {
        let controller = UIPrintInteractionController.shared
        let info = UIPrintInfo(dictionary: nil)
        info.jobName = webView.title ?? "S.Monitor"
        info.outputType = .general
        controller.printInfo = info
        controller.printFormatter = webView.viewPrintFormatter()
        if let item = navigationItem.leftBarButtonItem, isPopup {
            controller.present(from: item, animated: true, completionHandler: nil)
        } else {
            controller.present(from: CGRect(x: view.bounds.midX, y: view.bounds.midY, width: 1, height: 1),
                               in: view, animated: true, completionHandler: nil)
        }
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "print" else { return }
        // The message may come from a popup sharing this configuration: print the page that asked.
        if let popup = presentedViewController as? UINavigationController,
           let page = popup.viewControllers.first as? WebViewController,
           message.webView === page.webView {
            page.printPage()
        } else {
            printPage()
        }
    }

    // MARK: - Navigation

    private func isOwnSite(_ url: URL) -> Bool {
        guard let host = url.host?.lowercased() else { return false }
        if let own = startURL?.host?.lowercased() ?? webView.url?.host?.lowercased(), host == own { return true }
        // Cloudflare Access sign-in pages, if the site is protected by Access.
        return host.hasSuffix(".cloudflareaccess.com")
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if ["tel", "mailto", "sms"].contains(url.scheme ?? "") {
            UIApplication.shared.open(url)
            return decisionHandler(.cancel)
        }
        if action.targetFrame?.isMainFrame != false, url.scheme == "https", !isOwnSite(url), startURL != nil {
            UIApplication.shared.open(url)            // other websites open in Safari
            return decisionHandler(.cancel)
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let disposition = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition")
        if disposition?.lowercased().hasPrefix("attachment") == true || !response.canShowMIMEType {
            return decisionHandler(.download)          // e.g. CSV exports
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        hideError()
        if isPopup { title = webView.title }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        let code = (error as NSError).code
        if code == NSURLErrorCancelled || code == 102 { return }   // 102: a download took over the load
        showError("Can't reach the time clock.\n\(error.localizedDescription)", retry: true)
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { webView.reload() }

    // MARK: - New tabs and dialogs

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        let page = WebViewController(popupConfiguration: configuration)
        let nav = UINavigationController(rootViewController: page)
        nav.modalPresentationStyle = .pageSheet
        page.loadViewIfNeeded()
        present(nav, animated: true)
        return page.webView                            // WebKit loads the new page into it
    }

    func webViewDidClose(_ webView: WKWebView) {
        if isPopup { dismiss(animated: true) }
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler() })
        presentDialog(alert, otherwise: completionHandler)
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "Cancel", style: .cancel) { _ in completionHandler(false) })
        alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler(true) })
        presentDialog(alert) { completionHandler(false) }
    }

    private func presentDialog(_ alert: UIAlertController, otherwise: @escaping () -> Void) {
        guard viewIfLoaded?.window != nil, presentedViewController == nil else { return otherwise() }
        present(alert, animated: true)
    }

    // MARK: - Downloads

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let file = dir.appendingPathComponent(suggestedFilename.isEmpty ? "export.csv" : suggestedFilename)
        downloadFile = file
        completionHandler(file)
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let file = downloadFile else { return }
        let share = UIActivityViewController(activityItems: [file], applicationActivities: nil)
        share.popoverPresentationController?.sourceView = view
        share.popoverPresentationController?.sourceRect = CGRect(x: view.bounds.midX, y: view.bounds.midY,
                                                                 width: 1, height: 1)
        present(share, animated: true)
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        showError("The download didn't finish.\n\(error.localizedDescription)", retry: false)
    }

    // MARK: - Offline screen

    private func buildErrorView() {
        errorLabel.numberOfLines = 0
        errorLabel.textAlignment = .center
        errorLabel.font = .preferredFont(forTextStyle: .body)
        let button = UIButton(type: .system)
        button.setTitle("Try again", for: .normal)
        button.titleLabel?.font = .preferredFont(forTextStyle: .headline)
        button.addTarget(self, action: #selector(reload), for: .touchUpInside)
        errorView.axis = .vertical
        errorView.spacing = 16
        errorView.addArrangedSubview(errorLabel)
        errorView.addArrangedSubview(button)
        errorView.isHidden = true
        errorView.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(errorView)
        NSLayoutConstraint.activate([
            errorView.centerYAnchor.constraint(equalTo: view.centerYAnchor),
            errorView.leadingAnchor.constraint(equalTo: view.layoutMarginsGuide.leadingAnchor),
            errorView.trailingAnchor.constraint(equalTo: view.layoutMarginsGuide.trailingAnchor),
        ])
    }

    private func showError(_ message: String, retry: Bool) {
        errorLabel.text = message
        errorView.arrangedSubviews.last?.isHidden = !retry
        errorView.isHidden = false
        webView.isHidden = webView.url == nil
    }

    private func hideError() {
        errorView.isHidden = true
        webView.isHidden = false
    }
}

/// WKUserContentController keeps a strong reference to its handlers; this avoids a retain cycle.
private final class WeakHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(_ target: WKScriptMessageHandler) { self.target = target }
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(controller, didReceive: message)
    }
}
