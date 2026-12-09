Snap __VERSION__ -- for Intel Macs
==================================
Snap is the new name of CameraTether. Same app, same camera engine
(__ENGINE__), same settings.

INSTALL
  Drag Snap onto the Applications folder in this window, then delete the
  old CameraTether app from Applications.
  First launch: System Settings > Privacy & Security > "Open Anyway",
  then your password. If macOS asks about the Desktop folder, click OK.

NEW IN __VERSION__
  - Settings: boxes sized to what they hold, nothing cut off; the session
    folder name shows when Settings opens; the KEYS column lines up.
  - Snap has a new internal app ID, so its window settings (colours, pins,
    keys, startup choices) start fresh once, and macOS asks once more about
    the local network. Session folders and the engine's settings are kept.
  - An Apple Silicon version (macOS 14 or newer).

FROM 5.6.0: SLIMMER WIRELESS PANE, MUCH BIGGER SETTINGS
  Wireless pane
  - Slimmer, and it can be tucked away like the other panels: the pin
    button at its top. Tucked away, it slides out when the pointer
    touches the right edge of the window, so full-screen previews are
    really full screen. View > Pin / Tuck Away the Wireless Pane.
  - Shows the state, device + camera, the counts, the device's battery
    (or "not reported by the device" -- TetherGallery may not publish
    it), "last heard" when it goes quiet, BRING IN, NEW SESSION (which
    also clears the device, after asking) and Settings...
  - Stars stay in Snap: nothing is sent to the device and the iPad's
    Likes / Rejects no longer change Snap. X no longer does anything.
  Settings (Cmd-,) now has tabs
  - GENERAL: where sessions go, the session folder name ({date} {time}
    {job}), a job name, prefixes for file names, SAVE TO / RAW VIEW at
    startup, show new shots, filmstrip side, camera screen review and
    how long, battery / card warning levels, where stars are written
    (XMP, inside the file, or both), asking before quitting, copying
    rated RAWs on quit, reopening the last mode, log detail, Open Log,
    Copy Report (plain text, no file or folder names).
  - APPEARANCE: the colours, type and toolbar settings as before.
  - WIRELESS: address, recent devices, auto-connect, what to do with
    shots already on the device, timing, the full status and the
    device messages, Copy Report.
  - TIMELAPSE: default interval and folder, export defaults.
  - KEYS: change any single-key shortcut.

FROM 5.5.0
  Your device runs TetherGallery; Snap recognises it by itself. New
  shots arrive within about a second, full size, in the Snap session.
  InstaTether devices still work as before.

FROM 5.4.5
  Wireless Mode talks to the device directly, never through a proxy set
  on this Mac (a proxy answered instead of the device: "a different web
  page"). If the device's live connection still doesn't work, Snap reads
  its page every 1.5 s instead (shots still come in; stars / selects then
  only come from the device). If it still can't connect, DEVICE MESSAGES
  says what answered instead (page title, redirect, socket.io answer).

FROM 5.4.4
  Wireless Mode finds the device's port by itself: type just the IP and
  Snap tries 8000, 80, 5000, 8080, 8888, 3000 until it finds InstaTether
  (or paste the whole address from the iPad's address bar -- with its
  :number it uses exactly that). If it can't find it, the pane lists what
  each port gave.

FROM 5.4.3
  Wireless Mode connects even when the device's own page is broken:
  after its "Remove Stars" (Advanced panel) the device can't show its
  page (HTTP 500 -- an existing iPad page keeps working, a fresh load
  fails) until something is starred. Snap now repairs that by itself with
  the device's own star commands (marks unchanged), then connects. If
  something else is wrong, the pane gives the HTTP code.

FROM 5.4.2
  Wireless Mode fix: the app is now signed (ad hoc), which recent macOS
  needs before it will let an app onto the local network -- 5.4.0/5.4.1
  were blocked without asking. Install this one over the old one (drag to
  Applications, Replace), open it, "Open Anyway" again, then W > CONNECT:
  macOS asks "Snap would like to find devices on your local network" ->
  Allow. Snap then appears under Privacy & Security > Local Network.
  If it still can't connect, the pane now says why in plain words
  (blocked by macOS / name not found / no answer / InstaTether not
  running on that port).

FROM 5.4.1
  CLEAR THE DEVICE (Wireless pane, NEW SESSION): one button for the
  device page's "Remove Stars" + "Erase all images and reset" -- asks
  first, then erases the device's shots, stars and selects. "Also start
  a new Snap session" (ticked by default) makes a new Snap folder too.
  Snap keeps the shots it already has. (It also fixes up the device's
  star lists, which its own Remove Stars leaves broken until something
  is starred again.)

NEW IN 5.4: WIRELESS MODE (INSTATETHER)
  WIRELESS (toolbar, W, or View > Wireless Mode, Option-Cmd-I) receives
  the shots from your InstaTether device over Wi-Fi, as if the camera were
  on the cable: each shot arrives full size in the photo view and
  filmstrip and is saved in the Snap session under the camera's file
  name. Zoom, focus check, stars, RAW view of what's here... all as usual.
  - Type the device's address (e.g. instatether.local, or its IP address;
    add :port if it isn't 8000) and press CONNECT. Snap remembers it and
    goes straight back to it next time; recent devices are one click.
  - The first time, macOS asks whether Snap may find devices on your
    local network: click Allow (System Settings > Privacy & Security >
    Local Network, if you missed it).
  - Shots already on the device when you connect aren't pulled in unless
    you click BRING IN THE EARLIER SHOTS. If the Wi-Fi drops, Snap keeps
    trying; shots taken meanwhile come in when it's back.
  - Stars & selects stay in step with the device's page (the iPad):
    rating a shot here stars it there; a star or ✓ there gives it 1 star
    here (each way can be switched off). X marks the shot on screen as a
    select (✓) on the device; selects show a green ✓ on their thumbnails.
  - Only JPEGs travel; RAW files stay on the camera's card. The camera
    can't be fired or set from Snap over Wi-Fi (that needs the cable).
  - The device itself is not changed in any way; its own page still works
    on the iPad at the same time.
  - Wireless and TimeLapse Mode take turns (one at a time).

FROM 5.3: TIMELAPSE MODE
  Everything in Snap works as before. TIMELAPSE (toolbar, T, or View >
  TimeLapse Mode, Option-Cmd-T) adds the TIMELAPSE pane on the right of
  the photo; the frames come in like any shot (photo view, filmstrip).
  - INTERVAL: every N seconds / minutes / hours. TEST SHOT times the
    camera; Snap then knows the shortest interval it can keep up with.
  - WORK IT OUT FOR ME: video length + frame rate + how long you'll
    shoot -> the interval and the stop time.
  - SCHEDULE: start right away or at a set time; stop when you say, after
    N frames, after N hours, or at a set time; optionally only during set
    hours (up to 4 windows, chosen days; past midnight is fine).
  - START TIMELAPSE / PAUSE / RESUME / STOP, a countdown ring to the next
    frame, frames / running time / time per frame / missed.
  - Each timelapse gets its own folder (Snap TimeLapse <date time> - <name>)
    where Snap saves its sessions, or a folder you CHOOSE. Frames from the
    camera's memory are named TL_000001...; any SAVE TO mode works.
  - While a timelapse is taking frames, Snap's own SHOOT, bracket, live
    view, SAVE TO and START NEW SESSION wait (it says so). PAUSE and they
    work again (those shots go into Snap's session as usual). Camera
    settings changed meanwhile are set between two frames.
  - Disk space is watched (it pauses itself before the disk is full) and
    the camera battery too. If Snap or the Mac stops in the middle, the
    next launch offers to carry on (after a crash it carries on by itself
    after 45 seconds).
  - REVIEW & EXPORT (button in the pane, or Option-Cmd-E): play a
    timelapse, keep every 2nd / 3rd... frame, a range (I / O), or type the
    video length you want; export ProRes 422 / 422 HQ, H.265, H.264 (4K,
    HD or full size, optional 16:9 crop and deflicker) or a numbered JPEG
    sequence. Also imports a folder of photos the camera shot by itself.
    Frames are never changed or deleted. Videos need macOS 11 or newer
    (older Macs: JPEG sequences only); JPEG sequences work on any Mac.

FROM 5.2
  BRACKET (B), REFERENCE (P, Option-Cmd-R), battery / card warnings.

FROM 5.1
  Shutter speeds as the camera shows them; ALL CAMERA SETTINGS list;
  OVERLAY (drop a PNG; O; View menu).

KEYS
  Space shoot   Left/Right browse   1-4 stars, 0 clear   C focus check
  R RAW view    O overlay   B bracket on/off   P pin reference
  T TimeLapse Mode (review window: Space play, Left/Right step, I / O range)
  W Wireless Mode   (all single keys can be changed: Settings > KEYS)
  F full screen   Esc reset zoom
  L live view (A focus, Z / shift-Z zoom, G grid)
  Double-click the photo: 100% > 200% > fit.

BACKUP
  "Start Snap in Terminal (backup).command" on this disk image runs the
  camera engine and opens the old browser window if the app won't open.
