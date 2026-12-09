// CameraTether native front end (phase 1): entry point.

import AppKit

// a write to a closed socket must never kill the app
signal(SIGPIPE, SIG_IGN)

let app = NSApplication.shared
let delegate = AppDelegate()
app.setActivationPolicy(.regular)
app.delegate = delegate
app.run()
