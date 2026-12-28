// Finder entry point only. The browser starts SignBridgeHost directly over stdio.
import AppKit

let ro = Locale.preferredLanguages.first?.hasPrefix("ro") == true
let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""

func alert(_ title: String, _ message: String, _ buttons: [String], destructive: Bool = false) -> Bool {
    let dialog = NSAlert()
    dialog.messageText = title
    dialog.informativeText = message
    for label in buttons { dialog.addButton(withTitle: label) }
    if destructive {
        dialog.alertStyle = .warning
        dialog.buttons[1].hasDestructiveAction = true
    }
    // Return and Escape never authorize removal.
    dialog.buttons[0].keyEquivalent = "\r"
    dialog.window.standardWindowButton(.closeButton)?.isEnabled = true
    return dialog.runModal() == .alertSecondButtonReturn
}

func manage() {
    let hint = ro
        ? "Pentru a semna, apasă „Semnează” pe site-ul deschis în browser. SignBridge se va deschide automat."
        : "To sign, select Sign on the website in your browser. SignBridge will open automatically."
    let close = ro ? "Închide" : "Close"
    let remove = ro ? "Dezinstalează" : "Uninstall"
    guard Bundle.main.bundlePath == "/Applications/SignBridge.app" else {
        _ = alert("SignBridge \(version)", ro
            ? "Instalează SignBridge în Aplicații folosind pachetul .pkg."
            : "Use the .pkg installer to install SignBridge in Applications.", [close])
        return
    }
    guard alert("SignBridge \(version)", hint, [close, remove + "…"]) else { return }
    guard alert(ro ? "Dezinstalezi SignBridge?" : "Uninstall SignBridge?",
                ro ? "Aplicația și conexiunile cu browserele vor fi eliminate pentru toți utilizatorii acestui Mac. Extensiile rămân instalate."
                   : "This removes the app and its browser registrations for everyone on this Mac. Browser extensions stay installed.",
                [ro ? "Renunță" : "Cancel", remove], destructive: true) else { return }

    // Compiled constant, not a script loaded from the file system at runtime.
    let command = uninstallScript.replacingOccurrences(of: "\\", with: "\\\\")
                                 .replacingOccurrences(of: "\"", with: "\\\"")
    guard let script = NSAppleScript(source: "do shell script \"\(command)\" with administrator privileges") else {
        _ = alert("SignBridge", ro ? "Nu am putut porni dezinstalarea." : "Unable to start uninstallation.", [close])
        return
    }
    var error: NSDictionary?
    script.executeAndReturnError(&error)
    if let error = error {
        let code = (error[NSAppleScript.errorNumber] as? NSNumber)?.intValue
        if code == -128 { return }
        let message = code == 75
            ? (ro ? "Închide ferestrele de semnare și încearcă din nou." : "Close signing windows and try again.")
            : (ro ? "Dezinstalarea nu s-a finalizat. Contactează echipa de suport." : "Uninstallation did not finish. Contact support.")
        _ = alert("SignBridge", message, [close])
    } else {
        _ = alert(ro ? "SignBridge a fost dezinstalat." : "SignBridge was uninstalled.",
                  ro ? "Repornește browserele deschise." : "Restart any open browsers.", [close])
    }
}

let application = NSApplication.shared
application.setActivationPolicy(.regular)
application.activate(ignoringOtherApps: true)
manage()
