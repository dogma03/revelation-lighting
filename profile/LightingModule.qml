import QtQuick

ScreenLighting {
    id: deviceLight
    blocked: WidgetPrefs.presenting || WidgetPrefs.sessionLocked || Sys.telemetry.history.locked
    powerPaused: Modules.services?.holdingLights ?? false
    focusedOutput: SessionFeed.focused?.output || ""
    Component.onCompleted: Modules.lighting = deviceLight
}
