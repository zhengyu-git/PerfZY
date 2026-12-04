import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

Rectangle {
    id: page
    objectName: "weakNetworkPage"
    color: Theme.content
    readonly property var network: appController.weakNetwork
    property string nativeId: ""
    property int editingIndex: -1

    function loadProfile(value) {
        if (!value) return
        sceneName.text = value.name || ""
        nativeId = value.native_id || ""
        upDelay.text = String(value.up.delay_ms)
        downDelay.text = String(value.down.delay_ms)
        upJitter.text = String(value.up.jitter_ms)
        downJitter.text = String(value.down.jitter_ms)
        upLoss.text = String(value.up.loss_percent)
        downLoss.text = String(value.down.loss_percent)
        upRate.text = String(value.up.rate_kbps)
        downRate.text = String(value.down.rate_kbps)
        protocolBox.currentIndex = ["all", "tcp", "udp"].indexOf(value.protocol || "all")
        peers.text = (value.peers || []).join(", ")
    }

    function editedProfile() {
        return {
            name: sceneName.text, native_id: nativeId,
            up: { delay_ms: Number(upDelay.text), jitter_ms: Number(upJitter.text),
                  loss_percent: Number(upLoss.text), rate_kbps: Number(upRate.text) },
            down: { delay_ms: Number(downDelay.text), jitter_ms: Number(downJitter.text),
                    loss_percent: Number(downLoss.text), rate_kbps: Number(downRate.text) },
            protocol: ["all", "tcp", "udp"][protocolBox.currentIndex], peers: peers.text
        }
    }

    Connections {
        target: page.network
        function onSelectionChanged() {
            if (page.editingIndex < 0) {
                presetBox.currentIndex = 0
                page.loadProfile(page.network.presets[0])
            }
        }
    }
    Component.onCompleted: loadProfile(network.presets[0])

    FileDialog {
        id: importDialog
        title: qsTr("导入弱网方案")
        nameFilters: [qsTr("弱网方案 (*.json)")]
        onAccepted: page.network.importPlan(selectedFile)
    }
    FileDialog {
        id: exportDialog
        title: qsTr("导出弱网方案")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "json"
        nameFilters: [qsTr("弱网方案 (*.json)")]
        onAccepted: page.network.exportPlan(selectedFile)
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 20
        spacing: 12

        RowLayout {
            Layout.fillWidth: true
            Text { text: qsTr("弱网场景测试"); color: Theme.text; font.pixelSize: 20; font.weight: Font.DemiBold }
            Item { Layout.fillWidth: true }
            CaptureButton { text: qsTr("检测连接"); enabled: !page.network.busy && page.network.platform !== ""; onClicked: page.network.probe() }
            CaptureButton { text: qsTr("记录目录"); onClicked: page.network.openFolder() }
        }
        Text { Layout.fillWidth: true; text: Theme.displayText(page.network.guide); color: Theme.muted; font.pixelSize: 12; wrapMode: Text.Wrap }
        RowLayout {
            visible: page.network.platform === "android"
            Text { text: qsTr("手机 DNS"); color: Theme.text; font.pixelSize: 12 }
            CaptureTextField { Layout.preferredWidth: 180; text: page.network.dns; enabled: !page.network.busy; onEditingFinished: page.network.setDns(text) }
        }

        ScrollView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: availableWidth
            ColumnLayout {
                width: parent.width
                spacing: 14
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: editor.implicitHeight + 28
                    color: Theme.sidebar
                    radius: 8
                    border.color: Theme.border
                    ColumnLayout {
                        id: editor
                        anchors.fill: parent
                        anchors.margins: 14
                        spacing: 10
                        enabled: !page.network.busy
                        RowLayout {
                            Layout.fillWidth: true
                            Text { text: qsTr("场景预设"); color: Theme.text; font.pixelSize: 13 }
                            CaptureComboBox {
                                id: presetBox
                                Layout.fillWidth: true
                                model: page.network.presets
                                translateLabels: true
                                textRole: "name"
                                onActivated: function(index) { page.loadProfile(page.network.presets[index]); page.editingIndex = -1 }
                            }
                            CaptureButton {
                                text: qsTr("删除预设")
                                visible: page.network.platform !== "ios"
                                enabled: presetBox.currentIndex >= 6
                                onClicked: page.network.deletePreset(page.network.presets[presetBox.currentIndex].id)
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            Text { text: qsTr("场景名称"); color: Theme.text; font.pixelSize: 13 }
                            CaptureTextField { id: sceneName; Layout.fillWidth: true; maximumLength: 100; placeholderText: qsTr("例如 登录时高延迟") }
                        }
                        GridLayout {
                            visible: page.network.platform !== "ios"
                            Layout.fillWidth: true
                            columns: 5
                            columnSpacing: 10
                            rowSpacing: 8
                            Text { text: "" }
                            Text { text: qsTr("附加延迟 / ms"); color: Theme.muted; font.pixelSize: 12 }
                            Text { text: qsTr("抖动 ± ms"); color: Theme.muted; font.pixelSize: 12 }
                            Text { text: qsTr("丢包 / %"); color: Theme.muted; font.pixelSize: 12 }
                            Text { text: qsTr("带宽 / Kbps"); color: Theme.muted; font.pixelSize: 12 }
                            Text { text: qsTr("上行"); color: Theme.text; font.pixelSize: 13 }
                            CaptureTextField { id: upDelay; Layout.fillWidth: true; Layout.preferredWidth: 100; text: "0"; validator: DoubleValidator { bottom: 0; top: 10000; notation: DoubleValidator.StandardNotation } }
                            CaptureTextField { id: upJitter; Layout.fillWidth: true; Layout.preferredWidth: 100; text: "0"; validator: DoubleValidator { bottom: 0; top: 10000; notation: DoubleValidator.StandardNotation } }
                            CaptureTextField { id: upLoss; Layout.fillWidth: true; Layout.preferredWidth: 100; text: "0"; validator: DoubleValidator { bottom: 0; top: 100; notation: DoubleValidator.StandardNotation } }
                            CaptureTextField { id: upRate; Layout.fillWidth: true; Layout.preferredWidth: 100; text: "0"; validator: DoubleValidator { bottom: 0; top: 10000000; notation: DoubleValidator.StandardNotation } }
                            Text { text: qsTr("下行"); color: Theme.text; font.pixelSize: 13 }
                            CaptureTextField { id: downDelay; Layout.fillWidth: true; Layout.preferredWidth: 100; text: "0"; validator: DoubleValidator { bottom: 0; top: 10000; notation: DoubleValidator.StandardNotation } }
                            CaptureTextField { id: downJitter; Layout.fillWidth: true; Layout.preferredWidth: 100; text: "0"; validator: DoubleValidator { bottom: 0; top: 10000; notation: DoubleValidator.StandardNotation } }
                            CaptureTextField { id: downLoss; Layout.fillWidth: true; Layout.preferredWidth: 100; text: "0"; validator: DoubleValidator { bottom: 0; top: 100; notation: DoubleValidator.StandardNotation } }
                            CaptureTextField { id: downRate; Layout.fillWidth: true; Layout.preferredWidth: 100; text: "0"; validator: DoubleValidator { bottom: 0; top: 10000000; notation: DoubleValidator.StandardNotation } }
                        }
                        Text {
                            visible: page.network.platform !== "ios"
                            Layout.fillWidth: true
                            text: qsTr("延迟为单向附加值，双向各 150 ms 会增加约 300 ms 往返时间。带宽填 0 表示不限速。")
                            color: Theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap
                        }
                        RowLayout {
                            visible: page.network.platform !== "ios"
                            Layout.fillWidth: true
                            CaptureComboBox { id: protocolBox; Layout.preferredWidth: 130; model: ["TCP + UDP", "TCP", "UDP"] }
                            CaptureTextField { id: peers; Layout.fillWidth: true; placeholderText: qsTr("远端 IP / 网段，可选，多个用逗号分隔") }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            Text { text: qsTr("持续秒数"); color: Theme.text; font.pixelSize: 13 }
                            CaptureTextField { id: seconds; Layout.preferredWidth: 90; text: "30"; validator: DoubleValidator { bottom: 0.1; top: 3600; notation: DoubleValidator.StandardNotation } }
                            Item { Layout.fillWidth: true }
                            CaptureButton { text: qsTr("保存为预设"); visible: page.network.platform !== "ios"; onClicked: page.network.savePreset(page.editedProfile()) }
                            CaptureButton {
                                objectName: "weakNetworkAddStage"
                                text: page.editingIndex >= 0 ? qsTr("保存阶段") : qsTr("加入方案")
                                tone: "primary"
                                onClicked: {
                                    if (page.editingIndex >= 0) page.network.updateStage(page.editingIndex, page.editedProfile(), Number(seconds.text))
                                    else page.network.addStage(page.editedProfile(), Number(seconds.text))
                                    page.editingIndex = -1
                                }
                            }
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    Text { text: qsTr("执行顺序"); color: Theme.text; font.pixelSize: 14; font.weight: Font.DemiBold }
                    Item { Layout.fillWidth: true }
                    Text { text: qsTr("循环"); color: Theme.text; font.pixelSize: 12 }
                    SpinBox { from: 1; to: 100; value: page.network.repeat; enabled: !page.network.busy; onValueModified: page.network.setRepeat(value) }
                    Text { text: Theme.displayText(page.network.planDuration); color: Theme.muted; font.pixelSize: 12 }
                    CaptureButton { text: qsTr("导入"); enabled: !page.network.busy; onClicked: importDialog.open() }
                    CaptureButton { text: qsTr("导出"); onClicked: exportDialog.open() }
                }
                Repeater {
                    model: page.network.stages
                    delegate: Rectangle {
                        required property var modelData
                        required property int index
                        Layout.fillWidth: true
                        implicitHeight: stageRow.implicitHeight + 20
                        color: Theme.sidebar
                        radius: 8
                        border.color: Theme.border
                        RowLayout {
                            id: stageRow
                            anchors.fill: parent; anchors.margins: 10; spacing: 8
                            ColumnLayout {
                                Layout.fillWidth: true
                                Text { Layout.fillWidth: true; text: (index + 1) + ". " + Theme.displayText(modelData.profile.name) + " · " + modelData.seconds + qsTr(" 秒"); color: Theme.text; font.pixelSize: 13; elide: Text.ElideRight }
                                Text { Layout.fillWidth: true; text: Theme.english ? modelData.summary.split("；").map(function(part) { return Theme.displayText(part) }).join(" · ") : modelData.summary; color: Theme.muted; font.pixelSize: 11; wrapMode: Text.Wrap }
                            }
                            CaptureButton { text: "↑"; enabled: !page.network.busy && index > 0; onClicked: page.network.moveStage(index, -1) }
                            CaptureButton { text: "↓"; enabled: !page.network.busy && index < page.network.stages.length - 1; onClicked: page.network.moveStage(index, 1) }
                            CaptureButton {
                                text: qsTr("编辑"); enabled: !page.network.busy
                                onClicked: { page.loadProfile(modelData.profile); seconds.text = String(modelData.seconds); page.editingIndex = index }
                            }
                            CaptureButton { text: qsTr("删除"); enabled: !page.network.busy; onClicked: { page.network.removeStage(index); page.editingIndex = -1 } }
                        }
                    }
                }
                Text { visible: page.network.stages.length === 0; text: qsTr("添加场景后开始运行。"); color: Theme.muted; font.pixelSize: 13 }

                Text { text: qsTr("运行记录"); color: Theme.text; font.pixelSize: 14; font.weight: Font.DemiBold }
                Repeater {
                    model: page.network.events
                    delegate: Text {
                        required property var modelData
                        Layout.fillWidth: true
                        text: (modelData.time || "") + "  " + Theme.displayText(modelData.message || modelData.title || "")
                        color: modelData.type === "error" ? Theme.red : Theme.muted
                        font.pixelSize: 12; wrapMode: Text.Wrap
                    }
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: runState.implicitHeight + 24
            color: Theme.sidebar; radius: 8; border.color: Theme.border
            ColumnLayout {
                id: runState
                anchors.fill: parent; anchors.margins: 12; spacing: 8
                Text { Layout.fillWidth: true; text: Theme.displayText(page.network.message); color: Theme.text; font.pixelSize: 13; wrapMode: Text.Wrap }
                Text { visible: page.network.running; text: Theme.displayText(page.network.progressText); color: Theme.blue; font.pixelSize: 12 }
                Text {
                    visible: page.network.running && page.network.platform !== "ios"
                    Layout.fillWidth: true
                    text: qsTr("已匹配 ") + (page.network.stats.matched || 0) + qsTr(" 包 · 丢弃 ") + (page.network.stats.dropped || 0) + qsTr(" 包 · 排队 ") + (page.network.stats.queue_size || 0) + qsTr(" 包")
                          + ((page.network.stats.matched || 0) === 0 ? qsTr(" · 等待目标网络流量") : "")
                    color: Theme.muted; font.pixelSize: 12; wrapMode: Text.Wrap
                }
                RowLayout {
                    Layout.fillWidth: true
                    CaptureButton {
                        objectName: "weakNetworkStart"
                        text: qsTr("开始方案"); tone: "primary"
                        enabled: !page.network.busy && !page.network.hasRecovery && page.network.stages.length > 0 && page.network.platform !== ""
                        onClicked: page.network.start()
                    }
                    CaptureButton { text: qsTr("下一阶段"); enabled: page.network.running; onClicked: page.network.skip() }
                    CaptureButton { objectName: "weakNetworkStop"; text: qsTr("停止并恢复网络"); tone: "danger"; enabled: page.network.busy; onClicked: page.network.stop() }
                    CaptureButton { text: qsTr("恢复上次网络"); visible: page.network.hasRecovery && !page.network.busy; onClicked: page.network.recover() }
                    Item { Layout.fillWidth: true }
                    CaptureButton { text: qsTr("查看本次报告"); enabled: !page.network.busy && page.network.hasReport; onClicked: page.network.openReport() }
                }
            }
        }
    }
}
