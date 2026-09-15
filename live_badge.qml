import Quickshell
import Quickshell.Wayland
import QtQuick

ShellRoot {
    property string corner: Quickshell.env("BADGE_CORNER") || "top-right"

    PanelWindow {
        anchors {
            top: corner.startsWith("top")
            bottom: corner.startsWith("bottom")
            left: corner.endsWith("left")
            right: corner.endsWith("right")
        }
        margins {
            top: 24
            bottom: 24
            left: 24
            right: 24
        }

        implicitWidth: 116
        implicitHeight: 40
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay

        // Empty input region: clicks pass straight through to whatever is below.
        mask: Region {}

        Rectangle {
            anchors.fill: parent
            radius: height / 2
            color: "#e0121212"
            border.color: "#ff3b30"
            border.width: 2

            Row {
                anchors.centerIn: parent
                spacing: 7

                Rectangle {
                    width: 12
                    height: 12
                    radius: 6
                    color: "#ff3b30"
                    anchors.verticalCenter: parent.verticalCenter

                    SequentialAnimation on opacity {
                        loops: Animation.Infinite
                        NumberAnimation { to: 0.1; duration: 650 }
                        NumberAnimation { to: 1.0; duration: 650 }
                    }
                }

                Text {
                    text: "LIVE"
                    color: "#ffffff"
                    font.bold: true
                    font.pixelSize: 14
                    font.letterSpacing: 2
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
        }
    }
}
