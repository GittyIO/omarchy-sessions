import QtQuick
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "SessionsLogic.js" as Logic

BarWidget {
  id: root
  moduleName: "gittyio.sessions"

  readonly property string pluginDir: String(Qt.resolvedUrl(".")).replace(/^file:\/\//, "").replace(/\/+$/, "")
  readonly property string backendScript: pluginDir + "/sessions.py"
  property int liveCount: 0

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  function refreshLiveCount() {
    if (!liveProc.running) liveProc.running = true
  }

  Process {
    id: liveProc
    command: ["python3", root.backendScript, "live-count"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        try {
          var parsed = JSON.parse(text || "{}")
          var n = Number(parsed.liveCount)
          root.liveCount = isFinite(n) ? Math.max(0, Math.floor(n)) : 0
        } catch (e) {
          root.liveCount = 0
        }
      }
    }
  }

  Timer {
    interval: 10000
    repeat: true
    running: root.visible
    triggeredOnStart: true
    onTriggered: root.refreshLiveCount()
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "󰭹"
    labelText: root.liveCount > 0 ? Commons.I18n.formatNumber(root.liveCount) : ""
    fixedWidth: vertical ? -1 : (labelText !== "" ? -1 : slotSize)
    active: root.liveCount > 0
    activeColor: Commons.Color.accent
    useActiveColor: true
    tooltipText: Logic.cleanPlain(
      root.liveCount > 0
        ? strings.tn("bar.tooltipRunning", root.liveCount).arg(Commons.I18n.formatNumber(root.liveCount))
        : strings.t("bar.tooltipIdle"),
      120
    )
    onPressed: function(mouseButton) {
      if (!root.bar) return
      if (mouseButton === Qt.RightButton) {
        root.refreshLiveCount()
      } else {
        root.bar.run("omarchy-shell shell toggle gittyio.sessions '{}'")
      }
    }
  }
}
