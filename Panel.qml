import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons
import qs.Ui

Panel {
  id: root
  moduleName: "giaodn.up"
  manageIpc: false

  property var anchorItem: null
  property var hostWidget: null
  readonly property var host: hostWidget
  readonly property var barIdentity: hostWidget || root
  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property color dim: Qt.darker(foreground, 1.4)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property string status: host ? host.status : "offline"
  readonly property bool muted: host ? host.muted === true : false
  readonly property bool showJoin: host ? host.showJoin === true : false
  readonly property bool showLeave: host ? host.showLeave === true : false
  readonly property bool canTriggerJoin: host ? host.canTriggerJoin === true : false
  readonly property bool canTriggerLeave: host ? host.canTriggerLeave === true : false
  readonly property bool joining: host ? host.joining === true : false
  readonly property bool leaving: host ? host.leaving === true : false
  readonly property bool joined: host ? host.joined === true : false
  readonly property bool activity: host ? host.activity === true : false
  readonly property string joinError: host ? host.joinError : ""
  readonly property string leaveError: host ? host.leaveError : ""
  property bool leaveArmed: false
  readonly property string detail: {
    if (status === "empty") return strings.t("panel.nobody")
    if (status === "locked") return strings.t("panel.locked")
    if (status === "code") return strings.t("panel.code")
    if (status === "signin") return strings.t("panel.signin")
    if (status === "item") return strings.t("panel.item")
    if (status === "away") return strings.t("panel.away")
    if (status !== "up") return strings.t("panel.offline")
    return muted ? strings.t("panel.freshMuted") : strings.t("panel.fresh")
  }

  function toggleMute() {
    if (host) host.toggleMute()
  }

  function requestJoin() {
    if (host) host.requestJoin()
  }

  function armLeave() {
    if (!canTriggerLeave || leaving) return
    leaveArmed = true
  }

  function confirmLeave() {
    if (!leaveArmed || !canTriggerLeave || !host) return
    leaveArmed = false
    host.requestLeave()
  }

  function cancelLeave() {
    leaveArmed = false
  }

  onOpenedChanged: if (!opened) leaveArmed = false
  onCanTriggerLeaveChanged: if (!canTriggerLeave) leaveArmed = false

  function submitCode() {
    if (!host) return
    host.submitCode(codeField.text)
    codeField.text = ""
  }

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  KeyboardPanel {
    id: panel
    anchorItem: root.anchorItem
    owner: root.barIdentity
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(320))
    contentHeight: panel.fittedContentHeight(content.implicitHeight)

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      blocked: codeField.activeFocus
      readonly property bool muted: root.muted
      readonly property color dim: root.dim
      function toggleMute() { root.toggleMute() }
      onCloseRequested: root.close()
      onTextKey: function(text) {
        if (text === "m" || text === "M") root.toggleMute()
        else if (text === "j" || text === "J") root.requestJoin()
        else if (text === "l" || text === "L") root.armLeave()
      }

      ColumnLayout {
        id: content
        anchors.fill: parent
        spacing: Style.space(8)

        PanelHero {
          id: hero
          Layout.fillWidth: true
          title: strings.t("title")
          foreground: root.foreground
          fontFamily: root.fontFamily
          trailingControl: Component {
            PanelActionButton {
              iconText: keyCatcher.muted ? "\u{f075f}" : "\u{f057e}"
              tooltipText: keyCatcher.muted ? strings.t("panel.unmute") : strings.t("panel.mute")
              foreground: keyCatcher.muted ? keyCatcher.dim : hero.foreground
              hoverColor: hero.foreground
              fontFamily: hero.fontFamily
              bordered: true
              onClicked: keyCatcher.toggleMute()
            }
          }
        }

        PlainText {
          Layout.fillWidth: true
          wrapMode: Text.WordWrap
          text: root.detail
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        Button {
          id: joinButton
          Layout.fillWidth: true
          visible: root.showJoin
          enabled: root.canTriggerJoin
          opacity: root.canTriggerJoin ? 1.0 : 0.6
          bordered: true
          iconText: root.joining ? "\u{f0450}" : (root.joined ? "\u{f012c}" : "\u{f0014}")
          iconSpinning: root.joining
          text: root.joining
            ? strings.t("panel.joining")
            : (root.joined ? strings.t("panel.joined") : strings.t("panel.join"))
          tooltipText: root.joined ? strings.t("panel.joinedHint") : strings.t("panel.joinHint")
          foreground: root.joined || !root.canTriggerJoin ? root.dim : root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.bodySmall
          onClicked: root.requestJoin()
        }

        PlainText {
          Layout.fillWidth: true
          visible: root.joinError.length > 0
          wrapMode: Text.WordWrap
          text: root.joinError
          color: root.urgent
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        TextField {
          id: codeField
          Layout.fillWidth: true
          visible: root.status === "code"
          password: true
          placeholderText: strings.t("panel.codeHint")
          foreground: root.foreground
          font.family: root.fontFamily
          onAccepted: root.submitCode()
        }

        Flickable {
          id: list
          Layout.fillWidth: true
          visible: root.status === "up"
          implicitHeight: Math.min(listCol.implicitHeight, Style.space(520))
          contentWidth: width
          contentHeight: listCol.implicitHeight
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          interactive: contentHeight > height + 1

          ColumnLayout {
            id: listCol
            width: list.width
            spacing: Style.space(8)

            Repeater {
              model: root.status === "up" && root.host ? root.host.rows : []

              RowLayout {
                id: person
                required property var modelData
                Layout.fillWidth: true
                spacing: Style.space(8)

                PlainText {
                  Layout.fillWidth: true
                  text: person.modelData.name
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  font.bold: person.modelData.point === true
                  elide: Text.ElideRight
                }

                PlainText {
                  text: root.host ? root.host.formatTime(person.modelData.time, root.host.timeFormat) : ""
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  visible: text.length > 0
                }
              }
            }
          }
        }

        PlainText {
          Layout.fillWidth: true
          visible: root.leaveError.length > 0
          wrapMode: Text.WordWrap
          text: root.leaveError
          color: root.urgent
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        Button {
          id: leaveButton
          Layout.fillWidth: true
          visible: root.showLeave && !root.leaveArmed
          enabled: root.canTriggerLeave
          opacity: root.canTriggerLeave ? 1.0 : 0.6
          bordered: true
          iconText: root.leaving ? "\u{f0450}" : "\u{f0208}"
          iconSpinning: root.leaving
          text: root.leaving ? strings.t("panel.leaving") : strings.t("panel.leave")
          tooltipText: root.activity ? strings.t("panel.leaveActivityHint") : strings.t("panel.leaveHint")
          foreground: root.canTriggerLeave ? root.foreground : root.dim
          fontFamily: root.fontFamily
          fontSize: Style.font.bodySmall
          onClicked: root.armLeave()
        }

        PlainText {
          Layout.fillWidth: true
          visible: root.leaveArmed
          wrapMode: Text.WordWrap
          text: root.activity ? strings.t("panel.leaveConfirmActivity") : strings.t("panel.leaveConfirm")
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
        }

        RowLayout {
          Layout.fillWidth: true
          visible: root.leaveArmed
          spacing: Style.space(8)

          Button {
            Layout.fillWidth: true
            bordered: true
            text: strings.t("panel.stay")
            foreground: root.foreground
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            onClicked: root.cancelLeave()
          }

          Button {
            Layout.fillWidth: true
            bordered: true
            iconText: "\u{f0208}"
            text: strings.t("panel.leaveNow")
            foreground: root.urgent
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            onClicked: root.confirmLeave()
          }
        }
      }
    }
  }
}
