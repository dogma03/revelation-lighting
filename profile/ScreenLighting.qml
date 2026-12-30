import QtQuick
import Quickshell
import Quickshell.Io

// Share the colour source across all keyboards and every bar.
QtObject {
    id: light
    required property bool blocked
    required property string focusedOutput
    property bool powerPaused: false
    readonly property bool allowed: WidgetPrefs.keyboardLight && !blocked && !powerPaused && !WidgetPrefs.ultraSaving
    readonly property bool wallpaper: WidgetPrefs.lightStyle === "wallpaper"
    readonly property bool followFocus: allowed && WidgetPrefs.lightFromScreen && !WidgetPrefs.lightOutput && Quickshell.screens.length > 1
    readonly property var display: {
        if (!allowed || !WidgetPrefs.lightFromScreen) return null
        const screens = Quickshell.screens
        if (WidgetPrefs.lightOutput)
            return screens.find(s => s.name === WidgetPrefs.lightOutput) || null
        return screens.find(s => s.name === focusedOutput) || Ui.focusedScreen || screens[0] || null
    }
    // Follow successful wallpaper applications, including rotation and reuse
    // of the same filtered PNG slot. Palette-only changes leave this file alone.
    readonly property Loader background: Loader {
        active: light.allowed && light.wallpaper
        sourceComponent: WallpaperFrame {
            follow: true
            onLoadedChanged: if (loaded) Qt.callLater(light.sync)
        }
    }
    readonly property var image: {
        const frame = background.item
        if (!frame?.loaded) return null
        const info = frame.info
        if (info) return {path:info.file, revision:info.revision || "", ascii:info.ascii}
        // Older profiles may only have the path of the original image.
        return Modules.wallpaper?.current ? {path:Modules.wallpaper.current} : null
    }
    readonly property string output: WidgetPrefs.lightFromScreen ? display?.name || "" : WidgetPrefs.lightStyle
    readonly property string config: !allowed || !output || (wallpaper && !image) ? "" : JSON.stringify({
        openrgb: WidgetPrefs.lightUseOpenRGB || undefined,
        allKeyboards: WidgetPrefs.lightAllKeyboards,
        output, width:WidgetPrefs.lightFromScreen ? Math.round(display?.width || 1920) : undefined,
        color:WidgetPrefs.lightStyle === "palette" ? WidgetPrefs.lightColors(Theme.accent, Theme.wal.scheme)[WidgetPrefs.lightSlot] : undefined,
        wallpaper:wallpaper ? image : undefined,
        calibration:preview || WidgetPrefs.lightCalibration,
        style:WidgetPrefs.lightStyle, tempo:WidgetPrefs.lightTempo, brightness:WidgetPrefs.lightBrightness,
        brighten:WidgetPrefs.lightBrighten, start:WidgetPrefs.lightServer, eco:WidgetPrefs.savingPower
    })
    property var reply: null
    property bool stopping: false
    property bool started: false
    property string submitted: ""
    property bool ready: false
    property var preview: null
    readonly property var persisted: WidgetPrefs.lightCalibration
    onPersistedChanged: if (preview) preview = null
    readonly property Timer revert: Timer {
        interval: 1900
        onTriggered: light.preview = null
    }
    readonly property string code: allowed && WidgetPrefs.lightLayout ? KbLayout.activeCode : ""
    property string previousCode: ""
    onCodeChanged: {
        const previous = previousCode
        previousCode = code
        // No cue on initial layout discovery, unlocking or enabling the option.
        if (previous && code && previous !== code)
            flash("layout", code === "RU" ? "#ae68ff" : code === "US" ? "#36caff" : appColor(code))
    }
    readonly property Connections notifications: Connections {
        target: Modules.notifications
        ignoreUnknownSignals: true
        enabled: light.allowed && WidgetPrefs.lightNotifications
        function onToastShown(token) { light.flash("notice",light.appColor(token)) }
    }
    function appColor(token) {
        if (/telegram|ayugram|kotatogram/.test(token)) return "#2aabee"
        if (/discord|vesktop|webcord|legcord/.test(token)) return "#5865f2"
        if (/whatsapp/.test(token)) return "#25d366"
        if (/signal/.test(token)) return "#3a76f0"
        if (/spotify/.test(token)) return "#1ed760"
        if (/firefox/.test(token)) return "#ff7139"
        if (/steam/.test(token)) return "#66c0f4"
        if (/slack/.test(token)) return "#e01e5a"
        if (!token || token === "revelationshell") return String(Theme.accent)
        // Unknown apps keep their own stable hue, without opening icon files.
        let hash = 0
        for (const c of token.slice(0,128)) hash = (hash*31+c.charCodeAt(0))%360
        return String(Qt.hsla(hash/360,0.84,0.60,1))
    }
    function flash(event,color) {
        if (!allowed || !config || !started || stopping || !job.running || reply?.state !== "sync") return
        job.write(JSON.stringify({event,color})+"\n")
    }

    Component.onCompleted: { ready = true; sync() }
    onConfigChanged: if (ready) {
        // Source changes can temporarily clear the old display or image.
        // Only privacy, power and the master switch need an immediate stop.
        if (allowed) Qt.callLater(sync)
        else sync()
    }

    function sync() {
        // Keep the SDK connection while the small frame descriptor loads.
        // Its first read (including a missing file) schedules another sync.
        if (allowed && wallpaper && !background.item?.loaded) return
        if (!config) {
            retry.stop()
            reply = null
            preview = null
            if (job.running && started && !stopping) {
                stopping = true
                job.write("stop\n")
                deadline.restart()
            }
        } else if (!job.running) {
            retry.stop()
            job.running = true
        } else if (started && !stopping && config !== submitted) {
            submitted = config
            if (reply?.output !== output) reply = null
            job.write(config+"\n")
        }
    }

    function status(action) {
        if (!WidgetPrefs.keyboardLight) return '{"state":"off"}'
        if (blocked) return '{"state":"private"}'
        if (WidgetPrefs.ultraSaving || powerPaused) return '{"state":"power"}'
        if (!config && wallpaper) {
            if (!background.item?.loaded) return '{"state":"starting"}'
            if (action === "retry") background.item.source.reload()
            return '{"state":"wallpaper"}'
        }
        if (!config) return '{"state":"display"}'
        if (action === "retry") {
            if (started && !stopping && job.running) job.write("retry\n")
            else sync()
        } else if (action.startsWith("preview-") && action.length < 180 && reply?.state === "sync") {
            try {
                preview = WidgetPrefs.tuning(JSON.parse(action.slice(8)))
                revert.restart()
            } catch (e) {}
        } else if (action === "test-notice" && WidgetPrefs.lightNotifications) {
            flash("notice",appColor("telegram"))
        } else if (action === "test-layout" && WidgetPrefs.lightLayout) {
            flash("layout",code === "RU" ? "#36caff" : "#ae68ff")
        }
        return JSON.stringify(reply || {state:"starting",output})
    }

    readonly property Timer retry: Timer {
        interval: 10000
        onTriggered: if (light.config) light.sync()
    }
    readonly property Timer deadline: Timer {
        interval: 4500
        onTriggered: if (light.stopping && light.job.running) light.job.running = false
    }
    readonly property Process job: Process {
        command: ["python3","-IB",Quickshell.shellPath("scripts/keyboard-light.py")]
        stdinEnabled: true
        onStarted: { light.started = true; light.sync() }
        stdout: SplitParser {
            onRead: line => {
                if (!light.allowed || light.stopping) return
                try {
                    const data = JSON.parse(line)
                    if (data.output === light.output) light.reply = data
                } catch (error) { light.reply = {state:"error"} }
            }
        }
        onExited: {
            const planned = light.stopping
            light.deadline.stop()
            light.stopping = false
            light.submitted = ""
            light.started = false
            light.reply = null
            if (!light.config) return
            if (planned) Qt.callLater(light.sync)
            else {
                light.reply = {state:"error"}
                light.retry.restart()
            }
        }
    }
}
