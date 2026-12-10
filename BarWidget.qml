import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

// Who is up on the Nextup position list. A local reader writes the list.
// This widget only shows it.
BarWidget {
  id: root
  moduleName: "giaodn.up"

  property var board: ({
    status: "offline",
    name: "",
    label: "",
    time: "",
    rows: [],
    canJoin: false,
    canLeave: false,
    joined: false,
    join: null,
    leave: null
  })

  readonly property string stateBase: {
    var home = Quickshell.env("HOME")
    var stateHome = Quickshell.env("XDG_STATE_HOME")
    return stateHome && stateHome.length > 0 ? stateHome : (home + "/.local/state")
  }
  readonly property string stateDir: stateBase + "/omarchy/giaodn.up"
  readonly property string statePath: stateBase + "/omarchy/giaodn.up.json"
  readonly property string quietPath: stateBase + "/omarchy/notifications/quiet.json"
  readonly property string mutePath: stateDir + "/mute.json"
  readonly property string joinPath: stateDir + "/join"
  readonly property string leavePath: stateDir + "/leave"
  readonly property string rotationSound: fileUrlPath(Qt.resolvedUrl("rotation.wav"))
  property string lastTop: ""
  property bool muted: false
  property bool muteDirRequested: false
  property bool joining: false
  property string pendingJoinId: ""
  property string joinError: ""
  property bool joinDirRequested: false
  property bool leaving: false
  property string pendingLeaveId: ""
  property string leaveError: ""
  property bool leaveDirRequested: false

  readonly property string codePath: stateDir + "/code"

  function setMuted(value) {
    var next = value === true
    if (muted === next) return
    muted = next
    muteFile.setText(Model.serializeMute(next))
  }

  function toggleMute() {
    setMuted(!muted)
  }

  function joinErrorText(info) {
    if (!info) return strings.t("panel.joinFailed")
    if (info.message && info.message.length > 0) return info.message
    if (info.status === "disallowed") return strings.t("panel.joinDisallowed")
    if (info.status === "hold") return strings.t("panel.joinHold")
    if (info.status === "locked") return strings.t("panel.locked")
    if (info.status === "code") return strings.t("panel.code")
    if (info.status === "signin") return strings.t("panel.signin")
    if (info.status === "item") return strings.t("panel.item")
    return strings.t("panel.joinFailed")
  }

  function leaveErrorText(info) {
    if (!info) return strings.t("panel.leaveFailed")
    if (info.message && info.message.length > 0) return info.message
    if (info.status === "disallowed") return strings.t("panel.leaveDisallowed")
    if (info.status === "locked") return strings.t("panel.locked")
    if (info.status === "code") return strings.t("panel.code")
    if (info.status === "signin") return strings.t("panel.signin")
    if (info.status === "item") return strings.t("panel.item")
    return strings.t("panel.leaveFailed")
  }

  function requestLeave() {
    if (!canTriggerLeave) return
    var id = String(Date.now())
    var body = Model.serializeJoinRequest(id)
    if (!body) return
    pendingLeaveId = id
    leaving = true
    leaveError = ""
    leaveFile.setText(body)
    leaveTimeout.restart()
  }

  function requestJoin() {
    if (!canTriggerJoin) return
    var id = String(Date.now())
    var body = Model.serializeJoinRequest(id)
    if (!body) return
    pendingJoinId = id
    joining = true
    joinError = ""
    joinFile.setText(body)
    joinTimeout.restart()
  }

  function submitCode(code) {
    if (!code || code.length < 4 || code.length > 12) return
    for (var i = 0; i < code.length; i++) {
      var letter = code.charAt(i)
      var ok = (letter >= "0" && letter <= "9") || (letter >= "A" && letter <= "Z") || (letter >= "a" && letter <= "z")
      if (!ok) return
    }
    codeFile.setText(code)
  }

  readonly property string status: board.status
  readonly property var rows: board.rows
  readonly property bool canJoin: board.canJoin === true
  readonly property bool canLeave: board.canLeave === true
  readonly property bool joined: board.joined === true
  readonly property bool showJoin: (status === "up" || status === "empty") && (canJoin || joined)
  readonly property bool showLeave: status === "up" && (canLeave || joined)
  readonly property bool canTriggerJoin: Model.joinAllowed(board, joining)
  readonly property bool canTriggerLeave: Model.leaveAllowed(board, leaving)
  // shell.json timeFormat. HHmm prints 1501. HH:mm prints 15:01. h:mma prints 3:01pm.
  readonly property string timeFormat: {
    var value = settings ? settings.timeFormat : ""
    return value !== undefined && value !== null && String(value).length > 0 ? String(value) : "HHmm"
  }
  function formatTime(value, pattern) {
    return Model.formatTime(value, pattern || timeFormat)
  }
  readonly property string barLabel: {
    if (status === "up") return strings.t("bar.name").arg(board.label)
    if (status === "empty") return strings.t("bar.nobody")
    if (status === "locked") return strings.t("bar.locked")
    if (status === "code") return strings.t("bar.code")
    if (status === "signin") return strings.t("bar.signin")
    if (status === "item") return strings.t("bar.item")
    return strings.t("bar.offline")
  }
  readonly property string tip: {
    var pattern = timeFormat
    if (opened) return ""
    var body = ""
    if (status === "up") {
      var lines = []
      for (var i = 0; i < rows.length; i++) {
        var row = rows[i]
        var when = formatTime(row.time, pattern)
        if (when.length > 0) lines.push(strings.t("tooltip.upTime").arg(row.name).arg(when))
        else lines.push(strings.t("tooltip.up").arg(row.name))
      }
      body = lines.join("\n")
    } else if (status === "empty") body = strings.t("tooltip.nobody")
    else if (status === "locked") body = strings.t("tooltip.locked")
    else if (status === "code") body = strings.t("tooltip.code")
    else if (status === "signin") body = strings.t("tooltip.signin")
    else if (status === "item") body = strings.t("tooltip.item")
    else if (status === "away") body = strings.t("tooltip.away")
    else body = strings.t("tooltip.offline")
    if (muted) return body + "\n" + strings.t("tooltip.muted")
    return body
  }

  readonly property bool opened: panelLoader.item ? panelLoader.item.opened === true : false
  readonly property bool popoutSwitchClosing: panelLoader.item ? panelLoader.item.popoutSwitchClosing === true : false

  function open() { if (panelLoader.item) panelLoader.item.open() }
  function close() { if (panelLoader.item) panelLoader.item.close() }
  function closeForPopoutSwitch() {
    if (panelLoader.item) panelLoader.item.closeForPopoutSwitch()
  }

  function fileUrlPath(url) {
    var text = String(url)
    if (text.indexOf("file://") === 0) text = text.slice(7)
    try { text = decodeURIComponent(text) } catch (e) {}
    return text
  }

  function doNotDisturb() {
    var raw = quietFile.text()
    if (!raw || raw.length > 4096) return false
    try {
      var data = JSON.parse(raw)
      return !!(data && data.dnd === true)
    } catch (e) {
      return false
    }
  }

  function playRotation() {
    if (muted || doNotDisturb() || !rotationSound) return
    Util.execArgv([
      "paplay",
      "--client-name", "Up",
      "--stream-name", "Up",
      rotationSound
    ])
  }

  function refresh() {
    var next = Model.board(stateFile.text(), Date.now())
    var top = Model.topName(next)
    if (Model.shouldChime(lastTop, top, muted, doNotDisturb())) playRotation()
    if (top) lastTop = top
    if (joining && pendingJoinId) {
      if (next.join && next.join.id === pendingJoinId) {
        joining = false
        pendingJoinId = ""
        joinTimeout.stop()
        joinError = next.join.ok ? "" : joinErrorText(next.join)
      } else if (next.joined === true) {
        joining = false
        pendingJoinId = ""
        joinTimeout.stop()
        joinError = ""
      }
    } else if (next.joined === true) {
      joinError = ""
    }
    if (leaving && pendingLeaveId) {
      if (next.leave && next.leave.id === pendingLeaveId) {
        leaving = false
        pendingLeaveId = ""
        leaveTimeout.stop()
        leaveError = next.leave.ok ? "" : leaveErrorText(next.leave)
      } else if (next.status === "up" && next.joined !== true) {
        leaving = false
        pendingLeaveId = ""
        leaveTimeout.stop()
        leaveError = ""
      }
    } else if (next.joined !== true) {
      leaveError = ""
    }
    board = next
  }

  function injectPanel() {
    var target = panelLoader.item
    if (!target) return
    if ("bar" in target) target.bar = root.bar
    if ("settings" in target) target.settings = root.settings
    if ("anchorItem" in target) target.anchorItem = button
    if ("hostWidget" in target) target.hostWidget = root
  }

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  Process {
    id: muteDirProc
    command: ["mkdir", "-p", "-m", "700", root.stateDir]
    onExited: function(code) {
      if (code === 0) muteFile.setText(Model.serializeMute(root.muted))
    }
  }

  FileView {
    id: muteFile
    path: root.mutePath
    watchChanges: true
    atomicWrites: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.muted = Model.parseMute(text())
    onLoadFailed: root.muted = false
    onSaveFailed: {
      if (!root.muteDirRequested) {
        root.muteDirRequested = true
        muteDirProc.running = true
      }
    }
  }

  FileView {
    id: quietFile
    path: root.quietPath
    watchChanges: true
    printErrors: false
  }

  Process {
    id: joinDirProc
    command: ["mkdir", "-p", "-m", "700", root.stateDir]
    onExited: function(code) {
      if (code === 0 && root.pendingJoinId) {
        var body = Model.serializeJoinRequest(root.pendingJoinId)
        if (body) joinFile.setText(body)
      }
    }
  }

  Process {
    id: leaveDirProc
    command: ["mkdir", "-p", "-m", "700", root.stateDir]
    onExited: function(code) {
      if (code === 0 && root.pendingLeaveId) {
        var body = Model.serializeJoinRequest(root.pendingLeaveId)
        if (body) leaveFile.setText(body)
      }
    }
  }

  FileView {
    id: leaveFile
    path: root.leavePath
    watchChanges: false
    atomicWrites: true
    printErrors: false
    onSaveFailed: {
      if (!root.leaveDirRequested) {
        root.leaveDirRequested = true
        leaveDirProc.running = true
      }
    }
  }

  Timer {
    id: leaveTimeout
    interval: 25000
    repeat: false
    onTriggered: {
      if (root.leaving) {
        root.leaving = false
        root.pendingLeaveId = ""
        root.leaveError = strings.t("panel.leaveTimeout")
      }
    }
  }

  FileView {
    id: joinFile
    path: root.joinPath
    watchChanges: false
    atomicWrites: true
    printErrors: false
    onSaveFailed: {
      if (!root.joinDirRequested) {
        root.joinDirRequested = true
        joinDirProc.running = true
      }
    }
  }

  Timer {
    id: joinTimeout
    interval: 25000
    repeat: false
    onTriggered: {
      if (root.joining) {
        root.joining = false
        root.pendingJoinId = ""
        root.joinError = strings.t("panel.joinTimeout")
      }
    }
  }

  FileView {
    id: codeFile
    path: root.codePath
    watchChanges: false
    printErrors: false
  }

  FileView {
    id: stateFile
    path: root.statePath
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.refresh()
    onLoadFailed: root.refresh()
  }

  Timer {
    interval: 5000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  onBarChanged: injectPanel()
  onSettingsChanged: injectPanel()

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Loader {
    id: panelLoader
    active: true
    source: Qt.resolvedUrl("Panel.qml")
    visible: false
    onLoaded: {
      root.injectPanel()
      Qt.callLater(root.injectPanel)
    }
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.muted ? "\u{f075f}" : "\u{f007}"
    labelText: root.vertical ? "" : root.barLabel
    slotSize: root.vertical ? Style.bar.statusSlot : Style.bar.statusSlot + labelWidth.advanceWidth + Style.space(4)
    active: root.status === "up"
    dimmed: root.status !== "up"
    tooltipText: root.tip

    onPressed: function(b) {
      if (b === Qt.LeftButton && panelLoader.item) panelLoader.item.toggle()
      else if (b === Qt.RightButton || b === Qt.MiddleButton) root.toggleMute()
    }

    TextMetrics {
      id: labelWidth
      font.family: root.bar ? root.bar.fontFamily : Style.font.family
      font.pixelSize: Style.bar.iconFont
      text: root.barLabel
    }
  }
}
