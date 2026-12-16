import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import QtQuick
import QtQuick.Controls
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "SessionsLogic.js" as Logic

Item {
  id: root

  readonly property string pluginId: "gittyio.sessions"
  readonly property string pluginDir: String(Qt.resolvedUrl(".")).replace(/^file:\/\//, "").replace(/\/+$/, "")
  readonly property string backendScript: pluginDir + "/sessions.py"
  readonly property string launcherScript: pluginDir + "/launch-session.sh"
  readonly property string homeDir: Quickshell.env("HOME")

  property string pendingFocusAddress: ""

  property bool opened: false
  property bool loading: false
  property var allSessions: []
  property var filteredSessions: []
  property var availableTags: []
  property var workspaces: []
  property string chosenWorkspace: ""
  property int liveCount: 0
  property real nowMs: Date.now()

  property string filterMode: "all" // all | codex | claude | agy | running | pinned | archived
  property string tagFilter: ""
  property string searchQuery: ""
  property int minAgeDays: 0 // 0 | 7 | 14 | 30
  property int selectedIndex: 0
  property string selectedKey: ""

  // Multi-select / bulk archive state
  property bool selectMode: false
  property var selectedKeysMap: ({})
  property int selectedKeysCount: 0
  property int selectionAnchorIndex: -1

  // Inline editing states in the right detail pane
  property bool renameOpen: false
  property bool tagInputOpen: false
  property bool copiedFeedback: false

  // Theme tokens matching Omarchy's menu/clipboard overlay surface
  readonly property color background: Commons.Color.menu.background
  readonly property color foreground: Commons.Color.menu.text
  readonly property color mutedText: Commons.Color.muted
  readonly property color accent: Commons.Color.accent
  readonly property color border: Commons.Color.menu.border
  readonly property var borderSpec: Border.surfaceSpec("menu", "border", border, Math.max(1, Style.space(2)))
  readonly property color scrim: Commons.Color.menu.scrim
  readonly property color selectedBackground: Commons.Color.menu.selectedBackground
  readonly property color selectedText: Commons.Color.menu.selectedText
  readonly property bool isLightSurface: background.hslLightness > 0.5
  readonly property int cornerRadius: Style.cornerRadius
  readonly property string fontFamily: Style.font.menuFamily
  readonly property int contentMargin: Style.spacing.panelPadding
  readonly property int cardWidth: Math.min(Style.space(980), Math.max(Style.space(640), panel.width - Style.gapsOut * 4))
  readonly property int cardHeight: Math.min(Style.space(660), Math.max(Style.space(420), panel.height - Style.gapsOut * 4))

  readonly property var currentSession: (selectedIndex >= 0 && selectedIndex < filteredSessions.length)
    ? filteredSessions[selectedIndex]
    : null
  readonly property string activeWorkspace: chosenWorkspace || workspaces[0] || homeDir

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  function sessionKey(session) {
    if (!session) return ""
    return String(session.provider || "") + ":" + String(session.id || "")
  }

  function providerIconUrl(provider) {
    if (provider === "codex") return Qt.resolvedUrl("assets/codex.svg")
    if (provider === "claude") return Qt.resolvedUrl("assets/claude.svg")
    return Qt.resolvedUrl(root.isLightSurface ? "assets/agy-light.svg" : "assets/agy.svg")
  }

  function providerLabel(provider) {
    return strings.t("provider." + provider)
  }

  function formattedTimestamp(ms) {
    var val = Number(ms || 0)
    if (!val || val <= 0) return ""
    var loc = Qt.locale(Commons.I18n.formatLocale)
    return loc.toString(new Date(val), "ddd MMM d, HH:mm")
  }

  function relativeTime(ms) {
    var loc = Qt.locale(Commons.I18n.formatLocale)
    return Logic.formatRelativeTime(
      ms,
      root.nowMs,
      function(k) { return strings.t(k) },
      function(k, n) { return strings.tn(k, n) },
      function(n) { return Commons.I18n.formatNumber(n) },
      loc
    )
  }

  onSelectedKeyChanged: {
    root.renameOpen = false
    root.tagInputOpen = false
    root.copiedFeedback = false
    if (typeof contextFlickable !== "undefined" && contextFlickable) {
      contextFlickable.contentY = 0
    }
  }

  function open(payloadJson) {
    focusDispatchTimer.stop()
    root.pendingFocusAddress = ""
    root.exitSelectMode()
    root.opened = true
    root.renameOpen = false
    root.tagInputOpen = false
    root.copiedFeedback = false
    root.nowMs = Date.now()
    root.refreshSessions()
    Qt.callLater(function() {
      searchField.forceActiveFocus()
      searchField.selectAll()
    })
  }

  function close() {
    root.exitSelectMode()
    root.renameOpen = false
    root.tagInputOpen = false
    picker.visible = false
    root.opened = false
  }

  function toggle() {
    if (root.opened) root.close()
    else root.open("{}")
  }

  function refreshSessions() {
    root.loading = true
    root.nowMs = Date.now()
    if (listProc.running) listProc.running = false
    listProc.running = true
  }

  function applyFilters(preserveKey) {
    var keyToKeep = preserveKey !== undefined ? preserveKey : root.selectedKey
    var next = Logic.filterSessions(
      root.allSessions,
      root.filterMode,
      root.tagFilter,
      root.searchQuery,
      root.minAgeDays,
      root.nowMs
    )
    root.filteredSessions = next
    root.availableTags = Logic.collectTags(root.allSessions)

    if (root.selectedKeysCount > 0) {
      var visibleSet = ({})
      for (var v = 0; v < next.length; v++) {
        visibleSet[root.sessionKey(next[v])] = true
      }
      var pruned = ({})
      var changed = false
      for (var k in root.selectedKeysMap) {
        if (root.selectedKeysMap[k] && visibleSet[k]) {
          pruned[k] = true
        } else if (root.selectedKeysMap[k]) {
          changed = true
        }
      }
      if (changed) root.setSelectedKeysMap(pruned)
    }

    var nextIdx = 0
    if (keyToKeep) {
      for (var i = 0; i < next.length; i++) {
        if (root.sessionKey(next[i]) === keyToKeep) {
          nextIdx = i
          break
        }
      }
    }
    if (next.length === 0) {
      root.selectedIndex = -1
      root.selectedKey = ""
    } else {
      root.selectedIndex = Math.max(0, Math.min(nextIdx, next.length - 1))
      root.selectedKey = root.sessionKey(next[root.selectedIndex])
      Qt.callLater(function() {
        if (sessionList.count > 0 && root.selectedIndex >= 0) {
          sessionList.positionViewAtIndex(root.selectedIndex, ListView.Contain)
        }
      })
    }
  }

  function selectIndex(idx) {
    if (root.filteredSessions.length === 0) return
    var clamped = Math.max(0, Math.min(idx, root.filteredSessions.length - 1))
    root.selectedIndex = clamped
    root.selectedKey = root.sessionKey(root.filteredSessions[clamped])
    root.renameOpen = false
    root.tagInputOpen = false
    root.copiedFeedback = false
    sessionList.positionViewAtIndex(clamped, ListView.Contain)
  }

  function moveSelection(delta) {
    if (root.filteredSessions.length === 0) return
    var count = root.filteredSessions.length
    var base = root.selectedIndex
    var next
    if (base < 0) {
      next = delta >= 0 ? 0 : (count - 1)
    } else {
      next = ((base + delta) % count + count) % count
    }
    root.selectIndex(next)
  }

  function setFilterMode(mode) {
    root.filterMode = mode
    if (mode === "archived") root.tagFilter = ""
    root.applyFilters(root.selectedKey)
  }

  function toggleTagFilter(tag) {
    root.tagFilter = (root.tagFilter === tag) ? "" : tag
    if (root.filterMode === "archived" && root.tagFilter !== "") root.filterMode = "all"
    root.applyFilters(root.selectedKey)
  }

  function cycleMinAge() {
    var steps = [0, 7, 14, 30]
    var idx = steps.indexOf(root.minAgeDays)
    root.minAgeDays = steps[(idx + 1) % steps.length]
    root.nowMs = Date.now()
    root.applyFilters(root.selectedKey)
  }

  function resetMinAge() {
    if (root.minAgeDays !== 0) {
      root.minAgeDays = 0
      root.applyFilters(root.selectedKey)
    }
  }

  function ageFilterLabel() {
    if (root.minAgeDays <= 0) return strings.t("filter.ageAny")
    return strings.t("filter.ageDays").arg(Commons.I18n.formatNumber(root.minAgeDays))
  }

  function setSelectedKeysMap(nextMap) {
    var count = 0
    for (var k in nextMap) {
      if (nextMap[k]) count++
    }
    root.selectedKeysMap = nextMap
    root.selectedKeysCount = count
  }

  function enterSelectMode() {
    root.selectMode = true
    root.renameOpen = false
    root.tagInputOpen = false
  }

  function exitSelectMode() {
    root.selectMode = false
    root.selectionAnchorIndex = -1
    root.setSelectedKeysMap({})
  }

  function toggleSelectMode() {
    if (root.selectMode) {
      root.exitSelectMode()
    } else {
      root.enterSelectMode()
      mainContainer.forceActiveFocus()
    }
  }

  function toggleRowChecked(idx) {
    if (idx < 0 || idx >= root.filteredSessions.length) return
    var key = root.sessionKey(root.filteredSessions[idx])
    if (!key) return
    if (!root.selectMode) root.enterSelectMode()
    var next = Object.assign({}, root.selectedKeysMap)
    if (next[key]) delete next[key]
    else next[key] = true
    root.setSelectedKeysMap(next)
    root.selectionAnchorIndex = idx
  }

  function selectRangeTo(idx) {
    if (idx < 0 || idx >= root.filteredSessions.length) return
    if (!root.selectMode) root.enterSelectMode()
    var anchor = (root.selectionAnchorIndex >= 0 && root.selectionAnchorIndex < root.filteredSessions.length)
      ? root.selectionAnchorIndex
      : (root.selectedIndex >= 0 && root.selectedIndex < root.filteredSessions.length ? root.selectedIndex : idx)
    var start = Math.min(anchor, idx)
    var end = Math.max(anchor, idx)
    var next = Object.assign({}, root.selectedKeysMap)
    for (var i = start; i <= end; i++) {
      var key = root.sessionKey(root.filteredSessions[i])
      if (key) next[key] = true
    }
    root.setSelectedKeysMap(next)
    root.selectionAnchorIndex = idx
  }

  function selectAllFiltered() {
    if (!root.selectMode) root.enterSelectMode()
    var keys = Logic.collectBulkSelectableKeys(root.filteredSessions)
    var next = ({})
    for (var i = 0; i < keys.length; i++) {
      next[keys[i]] = true
    }
    root.setSelectedKeysMap(next)
  }

  function clearBulkSelection() {
    root.setSelectedKeysMap({})
    root.selectionAnchorIndex = -1
  }

  function bulkSetArchived(archiveFlag) {
    if (metaProc.running) return
    var keys = []
    for (var k in root.selectedKeysMap) {
      if (root.selectedKeysMap[k]) keys.push(k)
    }
    if (keys.length === 0) return
    metaProc.command = [
      "python3",
      root.backendScript,
      "bulk-set-meta",
      "--keys-json",
      JSON.stringify(keys),
      "--archive",
      archiveFlag ? "true" : "false"
    ]
    root.exitSelectMode()
    metaProc.running = true
  }

  function activateSession(session, forceNewTerminal) {
    if (!session) return
    if (!Logic.isValidProvider(session.provider) || !Logic.isValidSessionId(session.id)) return
    var focusAddr = (!forceNewTerminal && session.running && Logic.isValidWindowAddress(session.windowAddress))
      ? session.windowAddress
      : ""
    var provider = session.provider
    var sessionId = session.id
    var workspace = String(session.workspace || "")
    root.close()
    if (focusAddr) {
      // Defer focus until after the exclusive-keyboard layer-shell overlay unmaps
      // so Hyprland does not race focus restoration against the target window.
      root.pendingFocusAddress = focusAddr
      focusDispatchTimer.restart()
    } else {
      Quickshell.execDetached([root.launcherScript, "resume", provider, sessionId, workspace])
    }
  }

  function startNewSession(provider) {
    if (!Logic.isValidProvider(provider)) return
    root.close()
    Quickshell.execDetached([root.launcherScript, "new", provider, root.activeWorkspace])
  }

  function copySessionId(session) {
    if (!session || !Logic.isValidSessionId(session.id)) return
    Quickshell.execDetached([root.launcherScript, "copy", session.id])
    root.copiedFeedback = true
    copiedResetTimer.restart()
  }

  function mutateMeta(session, extraArgs) {
    if (!session || !Logic.isValidProvider(session.provider) || !Logic.isValidSessionId(session.id)) return
    if (metaProc.running) return
    var cmd = ["python3", root.backendScript, "set-meta", "--provider", session.provider, "--id", session.id]
    for (var i = 0; i < extraArgs.length; i++) cmd.push(String(extraArgs[i]))
    metaProc.command = cmd
    metaProc.running = true
  }

  function togglePin(session) {
    if (!session) return
    root.mutateMeta(session, ["--pin", session.pinned ? "false" : "true"])
  }

  function toggleArchive(session) {
    if (!session) return
    root.mutateMeta(session, ["--archive", session.archived ? "false" : "true"])
  }

  function beginRename() {
    if (!root.currentSession) return
    root.tagInputOpen = false
    root.renameOpen = true
    renameField.text = String(root.currentSession.nickname || "")
    Qt.callLater(function() {
      renameField.forceActiveFocus()
      renameField.selectAll()
    })
  }

  function commitRename() {
    if (!root.currentSession) return
    var nextName = Logic.cleanPlain(renameField.text, 120)
    root.renameOpen = false
    root.mutateMeta(root.currentSession, ["--nickname", nextName])
    Qt.callLater(function() { searchField.forceActiveFocus() })
  }

  function beginAddTag() {
    if (!root.currentSession) return
    root.renameOpen = false
    root.tagInputOpen = true
    tagField.text = ""
    Qt.callLater(function() { tagField.forceActiveFocus() })
  }

  function commitAddTag() {
    if (!root.currentSession) return
    var cleanTag = Logic.normalizeTag(tagField.text)
    root.tagInputOpen = false
    tagField.text = ""
    if (cleanTag) {
      root.mutateMeta(root.currentSession, ["--add-tag", cleanTag])
    }
    Qt.callLater(function() { searchField.forceActiveFocus() })
  }

  function removeTag(session, tag) {
    if (!session) return
    var cleanTag = Logic.normalizeTag(tag)
    if (!cleanTag) return
    if (root.tagFilter === cleanTag) root.tagFilter = ""
    root.mutateMeta(session, ["--remove-tag", cleanTag])
  }

  function handleGlobalKey(event) {
    if (picker.visible) {
      if (event.key === Qt.Key_Escape) {
        picker.dismiss()
        event.accepted = true
      }
      return
    }
    if (root.renameOpen) {
      if (event.key === Qt.Key_Escape) {
        root.renameOpen = false
        Qt.callLater(function() { searchField.forceActiveFocus() })
        event.accepted = true
      }
      return
    }
    if (root.tagInputOpen) {
      if (event.key === Qt.Key_Escape) {
        root.tagInputOpen = false
        Qt.callLater(function() { searchField.forceActiveFocus() })
        event.accepted = true
      }
      return
    }

    var ctrl = !!(event.modifiers & Qt.ControlModifier)
    if (event.key === Qt.Key_Escape) {
      if (root.selectMode) {
        root.exitSelectMode()
      } else if (root.searchQuery.length > 0) {
        root.searchQuery = ""
        searchField.text = ""
        root.applyFilters(root.selectedKey)
      } else if (root.tagFilter.length > 0) {
        root.tagFilter = ""
        root.applyFilters(root.selectedKey)
      } else if (root.minAgeDays > 0) {
        root.minAgeDays = 0
        root.applyFilters(root.selectedKey)
      } else {
        root.close()
      }
      event.accepted = true
    } else if (event.key === Qt.Key_Space && !searchField.activeFocus) {
      if (root.selectedIndex >= 0 && root.selectedIndex < root.filteredSessions.length) {
        root.toggleRowChecked(root.selectedIndex)
        event.accepted = true
      }
    } else if (ctrl && event.key === Qt.Key_A && root.selectMode) {
      root.selectAllFiltered()
      event.accepted = true
    } else if (event.key === Qt.Key_Down || (ctrl && event.key === Qt.Key_J)) {
      root.moveSelection(1)
      event.accepted = true
    } else if (event.key === Qt.Key_Up || (ctrl && event.key === Qt.Key_K)) {
      root.moveSelection(-1)
      event.accepted = true
    } else if (event.key === Qt.Key_PageDown) {
      root.selectIndex(root.selectedIndex + 6)
      event.accepted = true
    } else if (event.key === Qt.Key_PageUp) {
      root.selectIndex(root.selectedIndex - 6)
      event.accepted = true
    } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
      if (root.currentSession) {
        root.activateSession(root.currentSession, !!(event.modifiers & Qt.ShiftModifier))
        event.accepted = true
      }
    } else if (ctrl && event.key === Qt.Key_P) {
      root.togglePin(root.currentSession)
      event.accepted = true
    } else if (ctrl && event.key === Qt.Key_R) {
      root.beginRename()
      event.accepted = true
    } else if (ctrl && event.key === Qt.Key_E) {
      root.toggleArchive(root.currentSession)
      event.accepted = true
    } else if (ctrl && event.key === Qt.Key_F) {
      searchField.forceActiveFocus()
      searchField.selectAll()
      event.accepted = true
    }
  }

  Timer {
    id: copiedResetTimer
    interval: 1600
    repeat: false
    onTriggered: root.copiedFeedback = false
  }

  Timer {
    id: focusDispatchTimer
    interval: 60
    repeat: false
    onTriggered: {
      var addr = root.pendingFocusAddress
      root.pendingFocusAddress = ""
      if (Logic.isValidWindowAddress(addr)) {
        Quickshell.execDetached([root.launcherScript, "focus", addr])
      }
    }
  }

  Process {
    id: listProc
    command: ["python3", root.backendScript, "list"]
    onExited: function() {
      root.loading = false
    }
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        root.loading = false
        try {
          var parsed = JSON.parse(text || "{}")
          if (Array.isArray(parsed.sessions)) {
            root.allSessions = parsed.sessions
          }
          var count = Number(parsed.liveCount)
          root.liveCount = isFinite(count) ? Math.max(0, Math.floor(count)) : 0
          if (Array.isArray(parsed.workspaces) && parsed.workspaces.length > 0) {
            root.workspaces = parsed.workspaces
          }
        } catch (e) {
          // Keep last known sessions on transient parse error
        }
        root.applyFilters(root.selectedKey)
      }
    }
  }

  Process {
    id: metaProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.refreshSessions()
    }
  }

  OverlayWindow {
    id: panel
    shown: root.opened
    WlrLayershell.namespace: "gittyio-sessions"

    onContentRevealedChanged: {
      if (contentRevealed && root.opened && !root.renameOpen && !root.tagInputOpen) {
        searchField.forceActiveFocus()
        searchField.selectAll()
      }
    }

    Rectangle {
      anchors.fill: parent
      color: root.scrim
      opacity: root.opened ? 1 : 0
      Behavior on opacity {
        NumberAnimation {
          duration: Style.duration(root.opened ? 180 : 120)
          easing.type: Easing.OutCubic
        }
      }
    }

    MouseArea {
      anchors.fill: parent
      onClicked: root.close()
    }

    BorderSurface {
      id: card
      width: root.cardWidth
      height: root.cardHeight
      radius: root.cornerRadius
      anchors.centerIn: parent
      color: root.background
      borderSpec: root.borderSpec
      padding: root.contentMargin

      opacity: root.opened ? 1 : 0
      scale: root.opened ? 1 : 0.97
      Behavior on opacity {
        NumberAnimation {
          duration: Style.duration(root.opened ? 180 : 120)
          easing.type: Easing.OutCubic
        }
      }
      Behavior on scale {
        NumberAnimation {
          duration: Style.duration(root.opened ? 180 : 120)
          easing.type: Easing.Bezier
          easing.bezierCurve: Style.easeOut
        }
      }

      MouseArea {
        anchors.fill: parent
        onClicked: {}
      }

      Item {
        id: mainContainer
        anchors.fill: parent
        anchors.topMargin: card.contentTopInset
        anchors.rightMargin: card.contentRightInset
        anchors.bottomMargin: card.contentBottomInset
        anchors.leftMargin: card.contentLeftInset

        Keys.priority: Keys.BeforeItem
        Keys.onPressed: function(event) { root.handleGlobalKey(event) }

        Rectangle {
          id: picker
          anchors.fill: parent
          z: 20
          color: root.background
          visible: false
          property var listing: ({})
          property bool choosing: false
          property bool failed: false

          function browse(path, choose) {
            if (folders.running) return
            choosing = choose
            failed = false
            folderField.forceActiveFocus()
            folderField.text = path
            folders.command = ["python3", root.backendScript, "folders", "--path=" + path]
            folders.running = true
          }

          function dismiss() {
            visible = false
            searchField.forceActiveFocus()
          }

          Process {
            id: folders
            stdout: StdioCollector {
              waitForEnd: true
              onStreamFinished: {
                if (!picker.visible) return
                var result = {}
                try { result = JSON.parse(text) } catch (e) {}
                if (!result.path) {
                  picker.failed = true
                  folderField.forceActiveFocus()
                  return
                }
                if (picker.choosing) {
                  root.chosenWorkspace = result.path
                  picker.dismiss()
                  return
                }
                picker.listing = result
                folderField.text = result.path
                folderList.positionViewAtBeginning()
                folderField.forceActiveFocus()
                folderField.selectAll()
              }
            }
          }

          MouseArea { anchors.fill: parent }

          PlainText {
            id: pickerHeading
            text: strings.t("workspace.title")
            font.bold: true
          }

          TextField {
            id: folderField
            anchors.top: pickerHeading.bottom
            anchors.topMargin: Style.spacing.md
            anchors.left: parent.left
            anchors.right: browseButton.left
            anchors.rightMargin: Style.spacing.sm
            height: Style.space(34)
            foreground: root.foreground
            accent: root.accent
            readOnly: folders.running
            placeholderText: strings.t("workspace.placeholder")
            onAccepted: picker.browse(text, true)
          }

          Button {
            id: browseButton
            anchors.right: parent.right
            anchors.top: folderField.top
            height: folderField.height
            bordered: true
            text: strings.t("workspace.browse")
            onClicked: picker.browse(folderField.text, false)
          }

          Row {
            id: navigation
            anchors.top: folderField.bottom
            anchors.topMargin: Style.spacing.md
            spacing: Style.spacing.sm
            Button {
              text: strings.t("workspace.up")
              bordered: true
              onClicked: picker.browse(picker.listing.parent || root.homeDir, false)
            }
            Button {
              text: strings.t("workspace.home")
              bordered: true
              onClicked: picker.browse(root.homeDir, false)
            }
            Button {
              text: strings.t("workspace.known")
              bordered: true
              onClicked: {
                if (folders.running) return
                picker.listing = { folders: root.workspaces }
                picker.failed = false
                folderList.positionViewAtBeginning()
              }
            }
          }

          ListView {
            id: folderList
            anchors.top: navigation.bottom
            anchors.bottom: pickerFooter.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.topMargin: Style.spacing.md
            anchors.bottomMargin: Style.spacing.md
            clip: true
            model: picker.listing.folders || []
            ScrollBar.vertical: ScrollBar {}
            delegate: Rectangle {
              required property string modelData
              width: folderList.width
              height: Style.space(34)
              radius: root.cornerRadius / 2
              color: folderMouse.containsMouse ? root.selectedBackground : "transparent"
              PlainText {
                anchors.fill: parent
                anchors.leftMargin: Style.spacing.md
                verticalAlignment: Text.AlignVCenter
                elide: Text.ElideMiddle
                text: "󰉋  " + (picker.listing.path ? modelData.split("/").pop() : modelData)
                color: folderMouse.containsMouse ? root.selectedText : root.foreground
              }
              MouseArea {
                id: folderMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: picker.browse(modelData, false)
              }
            }
          }

          Row {
            id: pickerFooter
            anchors.bottom: parent.bottom
            anchors.right: parent.right
            spacing: Style.spacing.sm
            Button {
              text: strings.t("action.cancel")
              bordered: true
              onClicked: picker.dismiss()
            }
            Button {
              text: strings.t("workspace.choose")
              selected: true
              onClicked: picker.browse(folderField.text, true)
            }
          }

          PlainText {
            anchors.left: parent.left
            anchors.right: pickerFooter.left
            anchors.verticalCenter: pickerFooter.verticalCenter
            elide: Text.ElideRight
            color: picker.failed ? root.accent : root.mutedText
            text: picker.failed ? strings.t("workspace.error") : strings.t("workspace.hint")
          }
        }

        // 0. PLUGIN TITLE HEADER: Friendly name + plugin ID badge + live count + close
        Item {
          id: headerBar
          anchors.top: parent.top
          anchors.left: parent.left
          anchors.right: parent.right
          height: Style.space(26)

          Row {
            id: headerTitleRow
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.spacing.md

            PlainText {
              text: "󰭹"
              color: root.accent
              font.pixelSize: Style.font.icon
              anchors.verticalCenter: parent.verticalCenter
            }

            PlainText {
              text: strings.t("title")
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.title
              font.bold: true
              anchors.verticalCenter: parent.verticalCenter
            }

            Rectangle {
              radius: Math.max(2, root.cornerRadius / 2)
              color: Style.normalFillFor(root.foreground, root.accent)
              border.width: Style.normalBorderWidth
              border.color: Util.alpha(root.border, 0.22)
              height: pluginIdLabel.implicitHeight + Style.space(4)
              width: pluginIdLabel.implicitWidth + Style.space(10)
              anchors.verticalCenter: parent.verticalCenter

              PlainText {
                id: pluginIdLabel
                anchors.centerIn: parent
                text: root.pluginId
                color: root.mutedText
                font.family: Style.font.family
                font.pixelSize: Style.font.caption
              }
            }
          }

          Row {
            id: headerRightRow
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.spacing.sm

            Rectangle {
              visible: root.liveCount > 0
              radius: Math.max(2, root.cornerRadius / 2)
              color: root.filterMode === "running"
                ? Util.alpha(root.accent, 0.28)
                : Util.alpha(root.accent, 0.16)
              border.width: root.filterMode === "running" ? Style.normalBorderWidth : 0
              border.color: Util.alpha(root.accent, 0.5)
              height: liveHeaderRow.implicitHeight + Style.space(4)
              width: liveHeaderRow.implicitWidth + Style.space(12)
              anchors.verticalCenter: parent.verticalCenter

              Row {
                id: liveHeaderRow
                anchors.centerIn: parent
                spacing: Style.space(5)

                Rectangle {
                  width: Style.space(6)
                  height: Style.space(6)
                  radius: width / 2
                  color: root.accent
                  anchors.verticalCenter: parent.verticalCenter
                }

                PlainText {
                  text: strings.tn("header.running", root.liveCount)
                    .arg(Commons.I18n.formatNumber(root.liveCount))
                  color: root.accent
                  font.pixelSize: Style.font.caption
                  font.bold: true
                  anchors.verticalCenter: parent.verticalCenter
                }
              }

              MouseArea {
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: root.setFilterMode(root.filterMode === "running" ? "all" : "running")
              }
            }

            Button {
              height: Style.space(24)
              iconText: "󰅖"
              tooltipText: strings.t("action.close")
              horizontalPadding: Style.spacing.sm
              verticalPadding: Style.spacing.xxs
              anchors.verticalCenter: parent.verticalCenter
              onClicked: root.close()
            }
          }
        }

        // 1. TOP ACTION BAR: Search + Workspace selector + New session buttons + Refresh
        Item {
          id: topBar
          anchors.top: headerBar.bottom
          anchors.topMargin: Style.spacing.md
          anchors.left: parent.left
          anchors.right: parent.right
          height: Style.space(34)

          TextField {
            id: searchField
            anchors.left: parent.left
            anchors.right: actionsRow.left
            anchors.rightMargin: Style.spacing.md
            anchors.top: parent.top
            anchors.bottom: parent.bottom
            foreground: root.foreground
            accent: root.accent
            placeholderText: strings.t("search.placeholder")
            onTextChanged: {
              root.searchQuery = text
              root.applyFilters(root.selectedKey)
            }
            Keys.onPressed: function(event) {
              var ctrl = !!(event.modifiers & Qt.ControlModifier)
              if (event.key === Qt.Key_Down || event.key === Qt.Key_Up
                  || event.key === Qt.Key_PageDown || event.key === Qt.Key_PageUp
                  || event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                  || event.key === Qt.Key_Escape
                  || (ctrl && (event.key === Qt.Key_J || event.key === Qt.Key_K
                      || event.key === Qt.Key_P || event.key === Qt.Key_R
                      || event.key === Qt.Key_E
                      || (root.selectMode && event.key === Qt.Key_A)))) {
                root.handleGlobalKey(event)
              }
            }
          }

          Row {
            id: actionsRow
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.bottom: parent.bottom
            spacing: Style.spacing.sm

            Button {
              height: parent.height
              bordered: true
              iconText: "󰉋"
              text: {
                var path = Logic.shortWorkspace(root.activeWorkspace, root.homeDir)
                return path.length > 22 ? "…" + path.slice(-21) : path
              }
              tooltipText: Logic.cleanPlain(strings.t("workspace.tooltip") + ": " + root.activeWorkspace, 140)
              fontSize: Style.font.bodySmall
              onClicked: {
                picker.listing = {}
                picker.visible = true
                picker.browse(root.activeWorkspace, false)
              }
            }

            Button {
              height: parent.height
              bordered: true
              text: strings.t("action.newClaude")
              fontSize: Style.font.bodySmall
              onClicked: root.startNewSession("claude")
            }

            Button {
              height: parent.height
              bordered: true
              text: strings.t("action.newCodex")
              fontSize: Style.font.bodySmall
              onClicked: root.startNewSession("codex")
            }

            Button {
              height: parent.height
              bordered: true
              text: strings.t("action.newAgy")
              fontSize: Style.font.bodySmall
              onClicked: root.startNewSession("agy")
            }

            Button {
              height: parent.height
              bordered: true
              iconText: "󰑐"
              iconSpinning: root.loading
              tooltipText: strings.t("action.refresh")
              onClicked: root.refreshSessions()
            }
          }
        }

        // 2. FILTER CHIP BAR (Providers / States + Dynamic custom tags + Match count)
        Item {
          id: filterBar
          anchors.top: topBar.bottom
          anchors.topMargin: Style.spacing.lg
          anchors.left: parent.left
          anchors.right: parent.right
          height: Style.space(28)

          Flickable {
            anchors.left: parent.left
            anchors.right: filterRightRow.left
            anchors.rightMargin: Style.spacing.md
            anchors.top: parent.top
            anchors.bottom: parent.bottom
            contentWidth: filterRow.implicitWidth
            contentHeight: height
            clip: true
            flickableDirection: Flickable.HorizontalFlick

            Row {
              id: filterRow
              height: parent.height
              spacing: Style.spacing.xs

              Repeater {
                model: [
                  { key: "all", label: strings.t("filter.all") },
                  { key: "claude", label: strings.t("filter.claude") },
                  { key: "codex", label: strings.t("filter.codex") },
                  { key: "agy", label: strings.t("filter.agy") },
                  { key: "running", label: strings.t("filter.running") },
                  { key: "pinned", label: strings.t("filter.pinned") },
                  { key: "archived", label: strings.t("filter.archived") }
                ]

                delegate: Button {
                  required property var modelData
                  height: filterBar.height
                  text: modelData.label
                  fontSize: Style.font.bodySmall
                  horizontalPadding: Style.spacing.lg
                  verticalPadding: Style.spacing.xs
                  selected: root.filterMode === modelData.key
                  bordered: root.filterMode !== modelData.key
                  onClicked: root.setFilterMode(modelData.key)
                }
              }

              Rectangle {
                visible: root.availableTags.length > 0
                width: Style.normalBorderWidth
                height: filterBar.height - Style.space(8)
                anchors.verticalCenter: parent.verticalCenter
                color: Util.alpha(root.border, 0.3)
              }

              Repeater {
                model: root.availableTags
                delegate: Button {
                  required property var modelData
                  height: filterBar.height
                  text: "#" + Logic.cleanPlain(modelData.name, 24)
                  fontSize: Style.font.bodySmall
                  horizontalPadding: Style.spacing.lg
                  verticalPadding: Style.spacing.xs
                  selected: root.tagFilter === modelData.name
                  bordered: root.tagFilter !== modelData.name
                  onClicked: root.toggleTagFilter(modelData.name)
                }
              }
            }
          }

          Row {
            id: filterRightRow
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.spacing.sm

            Button {
              height: filterBar.height
              iconText: "󰥔"
              text: root.ageFilterLabel()
              tooltipText: strings.t("filter.ageTooltip")
              fontSize: Style.font.bodySmall
              horizontalPadding: Style.spacing.md
              verticalPadding: Style.spacing.xs
              selected: root.minAgeDays > 0
              bordered: root.minAgeDays === 0
              onClicked: root.cycleMinAge()
              onRightClicked: root.resetMinAge()
            }

            Button {
              height: filterBar.height
              iconText: root.selectMode ? "󰄲" : "󰄱"
              text: strings.t("action.select")
              tooltipText: strings.t("action.selectTooltip")
              fontSize: Style.font.bodySmall
              horizontalPadding: Style.spacing.md
              verticalPadding: Style.spacing.xs
              selected: root.selectMode
              bordered: !root.selectMode
              onClicked: root.toggleSelectMode()
            }

            PlainText {
              id: countLabel
              anchors.verticalCenter: parent.verticalCenter
              text: strings.tn("search.count", root.filteredSessions.length)
                .arg(Commons.I18n.formatNumber(root.filteredSessions.length))
              color: root.mutedText
              font.pixelSize: Style.font.bodySmall
            }
          }
        }

        Rectangle {
          id: topDivider
          anchors.top: filterBar.bottom
          anchors.topMargin: Style.spacing.lg
          anchors.left: parent.left
          anchors.right: parent.right
          height: Style.normalBorderWidth
          color: Util.alpha(root.border, 0.25)
        }

        // 2b. BULK ACTION BAR (shown only in Select Mode)
        Rectangle {
          id: bulkActionBar
          visible: root.selectMode
          anchors.top: topDivider.bottom
          anchors.topMargin: Style.spacing.md
          anchors.left: parent.left
          anchors.right: parent.right
          height: visible ? Style.space(34) : 0
          radius: root.cornerRadius
          color: Util.alpha(root.accent, 0.1)
          border.width: Style.normalBorderWidth
          border.color: Util.alpha(root.accent, 0.3)

          PlainText {
            anchors.left: parent.left
            anchors.leftMargin: Style.spacing.lg
            anchors.verticalCenter: parent.verticalCenter
            text: strings.tn("bulk.selectedCount", root.selectedKeysCount)
              .arg(Commons.I18n.formatNumber(root.selectedKeysCount))
            color: root.foreground
            font.pixelSize: Style.font.bodySmall
            font.bold: true
          }

          Row {
            anchors.right: parent.right
            anchors.rightMargin: Style.spacing.md
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.spacing.xs

            Button {
              height: Style.space(26)
              selected: true
              enabled: root.selectedKeysCount > 0
              opacity: enabled ? 1.0 : 0.45
              iconText: "󰀼"
              text: (root.filterMode === "archived" ? strings.t("bulk.unarchive") : strings.t("bulk.archive"))
                .arg(Commons.I18n.formatNumber(root.selectedKeysCount))
              fontSize: Style.font.bodySmall
              horizontalPadding: Style.spacing.md
              verticalPadding: Style.spacing.xs
              onClicked: root.bulkSetArchived(root.filterMode !== "archived")
            }

            Button {
              height: Style.space(26)
              bordered: true
              text: strings.t("bulk.selectAll")
              tooltipText: strings.t("bulk.selectAllTooltip")
              fontSize: Style.font.bodySmall
              horizontalPadding: Style.spacing.md
              verticalPadding: Style.spacing.xs
              onClicked: root.selectAllFiltered()
            }

            Button {
              height: Style.space(26)
              bordered: true
              enabled: root.selectedKeysCount > 0
              opacity: enabled ? 1.0 : 0.45
              text: strings.t("bulk.clear")
              fontSize: Style.font.bodySmall
              horizontalPadding: Style.spacing.md
              verticalPadding: Style.spacing.xs
              onClicked: root.clearBulkSelection()
            }

            Button {
              height: Style.space(26)
              bordered: true
              text: strings.t("action.cancel")
              fontSize: Style.font.bodySmall
              horizontalPadding: Style.spacing.md
              verticalPadding: Style.spacing.xs
              onClicked: root.exitSelectMode()
            }
          }
        }

        // 3. TWO-PANE BODY (Left: Session List | Right: Detail & Context Preview)
        Item {
          id: bodyArea
          anchors.top: root.selectMode ? bulkActionBar.bottom : topDivider.bottom
          anchors.topMargin: Style.spacing.lg
          anchors.bottom: footerDivider.top
          anchors.bottomMargin: Style.spacing.md
          anchors.left: parent.left
          anchors.right: parent.right

          // LEFT PANE: Session List
          Item {
            id: leftPane
            anchors.top: parent.top
            anchors.bottom: parent.bottom
            anchors.left: parent.left
            width: Math.round(parent.width * 0.46)
            clip: true

            ListView {
              id: sessionList
              anchors.fill: parent
              anchors.rightMargin: Style.spacing.lg
              model: root.filteredSessions
              clip: true
              spacing: Style.space(4)
              boundsBehavior: Flickable.StopAtBounds

              delegate: Rectangle {
                id: sessionRow
                required property int index
                required property var modelData

                readonly property bool isSelected: index === root.selectedIndex
                readonly property bool isChecked: root.selectedKeysCount > 0 && !!root.selectedKeysMap[root.sessionKey(modelData)]
                readonly property string rowTitle: Logic.displayTitle(modelData)
                readonly property string wsShort: Logic.shortWorkspace(modelData.workspace, root.homeDir)

                width: ListView.view.width
                height: rowCol.implicitHeight + Style.space(16)
                radius: root.cornerRadius
                color: isSelected
                  ? root.selectedBackground
                  : (isChecked
                      ? Util.alpha(root.accent, 0.12)
                      : (rowMouse.containsMouse ? Style.hoverFillFor(root.foreground, root.accent) : "transparent"))
                border.width: (isSelected || isChecked) ? Style.normalBorderWidth : 0
                border.color: isSelected
                  ? Util.alpha(root.accent, 0.4)
                  : (isChecked ? Util.alpha(root.accent, 0.35) : "transparent")

                Behavior on color { ColorAnimation { duration: Style.duration(110) } }

                Column {
                  id: rowCol
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.leftMargin: Style.space(10)
                  anchors.rightMargin: Style.space(10)
                  spacing: Style.space(3)

                  // Row line 1: provider icon + running dot + pin + title + time
                  Item {
                    width: parent.width
                    height: Math.max(Style.space(18), titleText.implicitHeight)

                    Row {
                      id: leftMeta
                      anchors.left: parent.left
                      anchors.verticalCenter: parent.verticalCenter
                      spacing: Style.space(6)

                      Rectangle {
                        visible: root.selectMode
                        width: Style.space(15)
                        height: Style.space(15)
                        radius: Math.max(2, root.cornerRadius / 3)
                        color: sessionRow.isChecked ? root.accent : "transparent"
                        border.width: Style.normalBorderWidth
                        border.color: sessionRow.isChecked ? root.accent : Util.alpha(root.border, 0.55)
                        anchors.verticalCenter: parent.verticalCenter

                        PlainText {
                          visible: sessionRow.isChecked
                          anchors.centerIn: parent
                          text: "󰄬"
                          color: root.selectedText
                          font.pixelSize: Style.font.caption
                          font.bold: true
                        }
                      }

                      Image {
                        width: Style.space(15)
                        height: Style.space(15)
                        source: root.providerIconUrl(sessionRow.modelData.provider)
                        sourceSize.width: Style.space(30)
                        sourceSize.height: Style.space(30)
                        fillMode: Image.PreserveAspectFit
                        smooth: true
                        anchors.verticalCenter: parent.verticalCenter
                      }

                      Rectangle {
                        visible: !!sessionRow.modelData.running
                        width: Style.space(7)
                        height: Style.space(7)
                        radius: width / 2
                        color: root.accent
                        anchors.verticalCenter: parent.verticalCenter
                      }

                      PlainText {
                        visible: !!sessionRow.modelData.pinned
                        text: "󰐃"
                        font.pixelSize: Style.font.caption
                        color: root.accent
                        anchors.verticalCenter: parent.verticalCenter
                      }
                    }

                    PlainText {
                      id: titleText
                      anchors.left: leftMeta.right
                      anchors.leftMargin: Style.space(6)
                      anchors.right: timeText.left
                      anchors.rightMargin: Style.space(6)
                      anchors.verticalCenter: parent.verticalCenter
                      text: sessionRow.rowTitle
                      color: sessionRow.isSelected ? root.selectedText : root.foreground
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.body
                      font.bold: sessionRow.isSelected || !!sessionRow.modelData.running
                      elide: Text.ElideRight
                      wrapMode: Text.NoWrap
                    }

                    PlainText {
                      id: timeText
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      text: root.relativeTime(sessionRow.modelData.updatedAtMs)
                      color: root.mutedText
                      font.pixelSize: Style.font.caption
                    }
                  }

                  // Row line 2: snippet (if available)
                  PlainText {
                    visible: !!sessionRow.modelData.snippet
                    width: parent.width
                    text: String(sessionRow.modelData.snippet || "")
                    color: root.mutedText
                    font.pixelSize: Style.font.bodySmall
                    elide: Text.ElideRight
                    maximumLineCount: 1
                  }

                  // Row line 3: workspace + custom tags
                  Row {
                    width: parent.width
                    spacing: Style.space(6)
                    clip: true

                    PlainText {
                      visible: sessionRow.wsShort.length > 0
                      text: sessionRow.wsShort
                      color: root.mutedText
                      opacity: 0.85
                      font.pixelSize: Style.font.caption
                    }

                    Repeater {
                      model: Array.isArray(sessionRow.modelData.tags) ? sessionRow.modelData.tags.slice(0, 3) : []
                      delegate: Rectangle {
                        required property string modelData
                        radius: Math.max(2, root.cornerRadius / 2)
                        color: Util.alpha(root.accent, 0.14)
                        height: tagBadgeText.implicitHeight + Style.space(2)
                        width: tagBadgeText.implicitWidth + Style.space(8)
                        anchors.verticalCenter: parent.verticalCenter

                        PlainText {
                          id: tagBadgeText
                          anchors.centerIn: parent
                          text: "#" + modelData
                          color: root.accent
                          font.pixelSize: Style.font.caption
                        }
                      }
                    }
                  }
                }

                MouseArea {
                  id: rowMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onClicked: function(mouse) {
                    mainContainer.forceActiveFocus()
                    var ctrl = !!(mouse.modifiers & Qt.ControlModifier)
                    var shift = !!(mouse.modifiers & Qt.ShiftModifier)
                    if (shift) {
                      var prevAnchor = root.selectionAnchorIndex >= 0 ? root.selectionAnchorIndex : root.selectedIndex
                      root.selectIndex(sessionRow.index)
                      if (root.selectionAnchorIndex < 0) root.selectionAnchorIndex = prevAnchor
                      root.selectRangeTo(sessionRow.index)
                    } else if (ctrl || root.selectMode) {
                      root.selectIndex(sessionRow.index)
                      root.toggleRowChecked(sessionRow.index)
                    } else {
                      root.selectIndex(sessionRow.index)
                    }
                  }
                  onDoubleClicked: function(mouse) {
                    if (root.selectMode || (mouse.modifiers & (Qt.ControlModifier | Qt.ShiftModifier))) return
                    root.selectIndex(sessionRow.index)
                    root.activateSession(sessionRow.modelData, false)
                  }
                }
              }
            }

            // Empty list state
            Column {
              visible: root.filteredSessions.length === 0 && !root.loading
              anchors.centerIn: parent
              width: parent.width - Style.space(24)
              spacing: Style.spacing.md

              PlainText {
                anchors.horizontalCenter: parent.horizontalCenter
                text: "󰭹"
                font.pixelSize: Style.font.displayLarge
                color: root.mutedText
                opacity: 0.7
              }

              PlainText {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                text: root.allSessions.length === 0 ? strings.t("empty.none") : strings.t("empty.noMatches")
                color: root.mutedText
                font.pixelSize: Style.font.body
              }
            }
          }

          // Vertical divider between panes
          Rectangle {
            id: paneDivider
            anchors.left: leftPane.right
            anchors.top: parent.top
            anchors.bottom: parent.bottom
            width: Style.normalBorderWidth
            color: Util.alpha(root.border, 0.25)
          }

          // RIGHT PANE: Selected Session Detail & Recent Context
          Item {
            id: rightPane
            anchors.top: parent.top
            anchors.bottom: parent.bottom
            anchors.left: paneDivider.right
            anchors.leftMargin: Style.spacing.xl
            anchors.right: parent.right
            clip: true

            PlainText {
              visible: !root.currentSession
              anchors.centerIn: parent
              width: parent.width - Style.space(24)
              horizontalAlignment: Text.AlignHCenter
              wrapMode: Text.WordWrap
              text: strings.t("empty.selectPrompt")
              color: root.mutedText
            }

            Column {
              id: detailTop
              visible: !!root.currentSession
              anchors.top: parent.top
              anchors.left: parent.left
              anchors.right: parent.right
              spacing: Style.spacing.md

              // Provider + Live / Pinned / Archived badges
              Row {
                width: parent.width
                spacing: Style.spacing.sm

                Image {
                  width: Style.space(18)
                  height: Style.space(18)
                  source: root.currentSession ? root.providerIconUrl(root.currentSession.provider) : ""
                  sourceSize.width: Style.space(36)
                  sourceSize.height: Style.space(36)
                  fillMode: Image.PreserveAspectFit
                  smooth: true
                  anchors.verticalCenter: parent.verticalCenter
                }

                PlainText {
                  text: root.currentSession ? root.providerLabel(root.currentSession.provider) : ""
                  color: root.foreground
                  font.pixelSize: Style.font.bodySmall
                  font.bold: true
                  anchors.verticalCenter: parent.verticalCenter
                }

                Rectangle {
                  visible: !!(root.currentSession && root.currentSession.running)
                  radius: Math.max(2, root.cornerRadius / 2)
                  color: Util.alpha(root.accent, 0.2)
                  height: runningBadgeTxt.implicitHeight + Style.space(4)
                  width: runningBadgeTxt.implicitWidth + Style.space(12)
                  anchors.verticalCenter: parent.verticalCenter

                  PlainText {
                    id: runningBadgeTxt
                    anchors.centerIn: parent
                    text: (root.currentSession && root.currentSession.hyprWorkspace)
                      ? strings.t("badge.runningWorkspace").arg(String(root.currentSession.hyprWorkspace))
                      : strings.t("badge.running")
                    color: root.accent
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }
                }

                Rectangle {
                  visible: !!(root.currentSession && root.currentSession.pinned)
                  radius: Math.max(2, root.cornerRadius / 2)
                  color: Style.hoverFillFor(root.foreground, root.accent)
                  height: pinnedBadgeTxt.implicitHeight + Style.space(4)
                  width: pinnedBadgeTxt.implicitWidth + Style.space(10)
                  anchors.verticalCenter: parent.verticalCenter

                  PlainText {
                    id: pinnedBadgeTxt
                    anchors.centerIn: parent
                    text: strings.t("badge.pinned")
                    color: root.foreground
                    font.pixelSize: Style.font.caption
                  }
                }

                Rectangle {
                  visible: !!(root.currentSession && root.currentSession.archived)
                  radius: Math.max(2, root.cornerRadius / 2)
                  color: Style.hoverFillFor(root.foreground, root.accent)
                  height: archivedBadgeTxt.implicitHeight + Style.space(4)
                  width: archivedBadgeTxt.implicitWidth + Style.space(10)
                  anchors.verticalCenter: parent.verticalCenter

                  PlainText {
                    id: archivedBadgeTxt
                    anchors.centerIn: parent
                    text: strings.t("badge.archived")
                    color: root.mutedText
                    font.pixelSize: Style.font.caption
                  }
                }
              }

              // Session Title (nickname or raw title)
              PlainText {
                width: parent.width
                text: root.currentSession ? Logic.displayTitle(root.currentSession) : ""
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.heading
                font.bold: true
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                elide: Text.ElideRight
              }

              PlainText {
                visible: !!(root.currentSession && root.currentSession.nickname && root.currentSession.title && root.currentSession.nickname !== root.currentSession.title)
                width: parent.width
                text: root.currentSession
                  ? strings.t("detail.originalTitle").arg(String(root.currentSession.title || ""))
                  : ""
                color: root.mutedText
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
              }

              // Inline Rename Bar
              Row {
                visible: root.renameOpen
                width: parent.width
                spacing: Style.spacing.sm

                TextField {
                  id: renameField
                  width: Math.max(Style.space(160), parent.width - renameSaveBtn.implicitWidth - renameCancelBtn.implicitWidth - Style.spacing.sm * 2)
                  height: Style.space(30)
                  foreground: root.foreground
                  accent: root.accent
                  placeholderText: strings.t("detail.renamePlaceholder")
                  onAccepted: root.commitRename()
                  Keys.onEscapePressed: {
                    root.renameOpen = false
                    Qt.callLater(function() { searchField.forceActiveFocus() })
                  }
                }

                Button {
                  id: renameSaveBtn
                  height: Style.space(30)
                  selected: true
                  text: strings.t("action.save")
                  fontSize: Style.font.bodySmall
                  onClicked: root.commitRename()
                }

                Button {
                  id: renameCancelBtn
                  height: Style.space(30)
                  bordered: true
                  text: strings.t("action.cancel")
                  fontSize: Style.font.bodySmall
                  onClicked: {
                    root.renameOpen = false
                    Qt.callLater(function() { searchField.forceActiveFocus() })
                  }
                }
              }

              // Primary & Secondary Action Buttons
              Flow {
                width: parent.width
                spacing: Style.spacing.sm

                Button {
                  selected: true
                  iconText: (root.currentSession && root.currentSession.running && Logic.isValidWindowAddress(root.currentSession.windowAddress))
                    ? "󰖯"
                    : "󰐊"
                  text: (root.currentSession && root.currentSession.running && Logic.isValidWindowAddress(root.currentSession.windowAddress))
                    ? strings.t("action.focusWindow")
                    : strings.t("action.resume")
                  fontSize: Style.font.bodySmall
                  onClicked: root.activateSession(root.currentSession, false)
                }

                Button {
                  visible: !!(root.currentSession && root.currentSession.running && Logic.isValidWindowAddress(root.currentSession.windowAddress))
                  bordered: true
                  iconText: "󰆍"
                  text: strings.t("action.resumeNewTerminal")
                  fontSize: Style.font.bodySmall
                  onClicked: root.activateSession(root.currentSession, true)
                }

                Button {
                  bordered: true
                  iconText: "󰐃"
                  text: (root.currentSession && root.currentSession.pinned) ? strings.t("action.unpin") : strings.t("action.pin")
                  fontSize: Style.font.bodySmall
                  onClicked: root.togglePin(root.currentSession)
                }

                Button {
                  bordered: true
                  iconText: "󰏫"
                  text: strings.t("action.rename")
                  fontSize: Style.font.bodySmall
                  onClicked: root.beginRename()
                }

                Button {
                  bordered: true
                  iconText: "󰀼"
                  text: (root.currentSession && root.currentSession.archived) ? strings.t("action.unarchive") : strings.t("action.archive")
                  fontSize: Style.font.bodySmall
                  onClicked: root.toggleArchive(root.currentSession)
                }

                Button {
                  bordered: true
                  iconText: root.copiedFeedback ? "󰄬" : "󰆏"
                  text: root.copiedFeedback ? strings.t("action.copied") : strings.t("action.copyId")
                  fontSize: Style.font.bodySmall
                  onClicked: root.copySessionId(root.currentSession)
                }
              }

              // Metadata Summary Row
              Flow {
                width: parent.width
                spacing: Style.spacing.lg

                PlainText {
                  visible: !!(root.currentSession && root.currentSession.workspace)
                  text: "󰉋 " + (root.currentSession ? Logic.shortWorkspace(root.currentSession.workspace, root.homeDir) : "")
                  color: root.mutedText
                  font.pixelSize: Style.font.bodySmall
                }

                PlainText {
                  visible: !!(root.currentSession && root.currentSession.gitBranch)
                  text: "󰘬 " + (root.currentSession ? String(root.currentSession.gitBranch || "") : "")
                  color: root.mutedText
                  font.pixelSize: Style.font.bodySmall
                }

                PlainText {
                  visible: !!(root.currentSession && Number(root.currentSession.count || 0) > 0)
                  text: {
                    if (!root.currentSession) return ""
                    var c = Number(root.currentSession.count || 0)
                    var key = root.currentSession.countKind === "steps" ? "detail.steps" : "detail.turns"
                    return strings.tn(key, c).arg(Commons.I18n.formatNumber(c))
                  }
                  color: root.mutedText
                  font.pixelSize: Style.font.bodySmall
                }

                PlainText {
                  visible: !!(root.currentSession && root.currentSession.updatedAtMs)
                  text: root.currentSession ? root.formattedTimestamp(root.currentSession.updatedAtMs) : ""
                  color: root.mutedText
                  font.pixelSize: Style.font.bodySmall
                }
              }

              // Tags Editor Strip
              Flow {
                width: parent.width
                spacing: Style.spacing.xs

                Repeater {
                  model: (root.currentSession && Array.isArray(root.currentSession.tags)) ? root.currentSession.tags : []
                  delegate: Button {
                    required property string modelData
                    text: "#" + Logic.cleanPlain(modelData, 24) + " ×"
                    fontSize: Style.font.caption
                    horizontalPadding: Style.spacing.md
                    verticalPadding: Style.spacing.xs
                    bordered: true
                    onClicked: root.removeTag(root.currentSession, modelData)
                  }
                }

                Button {
                  visible: !root.tagInputOpen
                  text: strings.t("action.addTag")
                  fontSize: Style.font.caption
                  horizontalPadding: Style.spacing.md
                  verticalPadding: Style.spacing.xs
                  bordered: true
                  onClicked: root.beginAddTag()
                }
              }

              // Inline Tag Input
              Row {
                visible: root.tagInputOpen
                width: parent.width
                spacing: Style.spacing.sm

                TextField {
                  id: tagField
                  width: Math.max(Style.space(160), parent.width - tagSaveBtn.implicitWidth - tagCancelBtn.implicitWidth - Style.spacing.sm * 2)
                  height: Style.space(28)
                  foreground: root.foreground
                  accent: root.accent
                  placeholderText: strings.t("detail.tagPlaceholder")
                  onAccepted: root.commitAddTag()
                  Keys.onEscapePressed: {
                    root.tagInputOpen = false
                    Qt.callLater(function() { searchField.forceActiveFocus() })
                  }
                }

                Button {
                  id: tagSaveBtn
                  height: Style.space(28)
                  selected: true
                  text: strings.t("action.save")
                  fontSize: Style.font.caption
                  onClicked: root.commitAddTag()
                }

                Button {
                  id: tagCancelBtn
                  height: Style.space(28)
                  bordered: true
                  text: strings.t("action.cancel")
                  fontSize: Style.font.caption
                  onClicked: {
                    root.tagInputOpen = false
                    Qt.callLater(function() { searchField.forceActiveFocus() })
                  }
                }
              }

              Rectangle {
                width: parent.width
                height: Style.normalBorderWidth
                color: Util.alpha(root.border, 0.2)
              }

              PlainText {
                text: strings.t("detail.recentContext")
                color: root.mutedText
                font.pixelSize: Style.font.caption
                font.bold: true
              }
            }

            // Scrollable Recent Context Messages
            Flickable {
              id: contextFlickable
              visible: !!root.currentSession
              anchors.top: detailTop.bottom
              anchors.topMargin: Style.spacing.sm
              anchors.bottom: parent.bottom
              anchors.left: parent.left
              anchors.right: parent.right
              contentWidth: width
              contentHeight: messagesCol.implicitHeight
              clip: true
              boundsBehavior: Flickable.StopAtBounds

              Column {
                id: messagesCol
                width: parent.width
                spacing: Style.spacing.sm

                PlainText {
                  visible: !root.currentSession || !Array.isArray(root.currentSession.recentMessages) || root.currentSession.recentMessages.length === 0
                  width: parent.width
                  text: strings.t("detail.noPreview")
                  color: root.mutedText
                  font.pixelSize: Style.font.bodySmall
                  wrapMode: Text.WordWrap
                }

                Repeater {
                  model: (root.currentSession && Array.isArray(root.currentSession.recentMessages)) ? root.currentSession.recentMessages : []
                  delegate: Rectangle {
                    required property var modelData
                    width: messagesCol.width
                    height: msgCol.implicitHeight + Style.space(14)
                    radius: Math.max(2, root.cornerRadius / 2)
                    color: modelData.role === "user"
                      ? Style.hoverFillFor(root.foreground, root.accent)
                      : Util.alpha(root.foreground, 0.03)
                    border.width: Style.normalBorderWidth
                    border.color: Util.alpha(root.border, 0.16)

                    Column {
                      id: msgCol
                      anchors.left: parent.left
                      anchors.right: parent.right
                      anchors.verticalCenter: parent.verticalCenter
                      anchors.leftMargin: Style.space(10)
                      anchors.rightMargin: Style.space(10)
                      spacing: Style.space(3)

                      PlainText {
                        text: modelData.role === "user"
                          ? strings.t("detail.roleUser")
                          : (modelData.role === "summary" ? strings.t("detail.roleSummary") : strings.t("detail.roleAssistant"))
                        color: modelData.role === "user" ? root.accent : root.mutedText
                        font.pixelSize: Style.font.caption
                        font.bold: true
                      }

                      PlainText {
                        width: parent.width
                        text: String(modelData.text || "")
                        color: root.foreground
                        font.pixelSize: Style.font.bodySmall
                        wrapMode: Text.WordWrap
                      }
                    }
                  }
                }
              }
            }
          }
        }

        // 4. FOOTER KEYBOARD HINTS
        Rectangle {
          id: footerDivider
          anchors.bottom: footerText.top
          anchors.bottomMargin: Style.spacing.sm
          anchors.left: parent.left
          anchors.right: parent.right
          height: Style.normalBorderWidth
          color: Util.alpha(root.border, 0.2)
        }

        PlainText {
          id: footerText
          anchors.bottom: parent.bottom
          anchors.left: parent.left
          anchors.right: parent.right
          text: strings.t("footer.hints")
          color: root.mutedText
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }
      }
    }
  }
}
