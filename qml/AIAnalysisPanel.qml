import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Drawer {
    id: panel
    edge: Qt.RightEdge
    width: Math.min(800, parent ? parent.width * 0.82 : 800)
    height: parent ? parent.height : 760
    modal: false
    property var bridge: aiBridge
    function recordId(combo) {
        return combo.currentIndex >= 0 && bridge.records[combo.currentIndex] ? bridge.records[combo.currentIndex].id : ""
    }
    function fillConfig() {
        var c = bridge.config
        profileName.text = bridge.activeProfile
        apiUrl.text = c.url || ""
        modelName.text = c.model || ""
        apiKey.text = ""
        headers.text = ""
        timeout.value = c.timeout || 60
        outputLimit.value = c.max_tokens || 2000
    }
    onOpened: { appController.refreshSessionRecords(); fillConfig() }
    background: Rectangle { color: Theme.color("#1c2434"); border.color: Theme.color("#485675") }
    palette.windowText: Theme.color("#e0e8f7")
    palette.text: Theme.color("#e0e8f7")
    palette.placeholderText: Theme.color("#9bacc5")
    palette.base: Theme.color("#131b2a")
    palette.button: Theme.color("#34445e")
    palette.buttonText: Theme.color("#e0e8f7")
    palette.highlight: Theme.color("#4575c8")
    Connections { target: panel.bridge; function onFocusRequested() { panel.close() } }
    ColumnLayout {
        anchors.fill: parent; anchors.margins: 18; spacing: 10
        RowLayout {
            Layout.fillWidth: true
            Label { text: qsTr("AI 性能分析"); font.pixelSize: 21; font.bold: true; Layout.fillWidth: true }
            Button { text: qsTr("关闭"); onClicked: panel.close() }
        }
        Label { Layout.fillWidth: true; text: Theme.displayText(panel.bridge.status); textFormat: Text.PlainText; wrapMode: Text.Wrap; color: Theme.color("#a9c8f0") }
        TabBar {
            id: tabs; Layout.fillWidth: true
            TabButton { text: qsTr("分析数据") }
            TabButton { text: qsTr("结果与追问") }
            TabButton { text: qsTr("API 设置") }
            TabButton { text: qsTr("本地历史") }
        }
        StackLayout {
            currentIndex: tabs.currentIndex; Layout.fillHeight: true; Layout.fillWidth: true
            ScrollView {
                clip: true; contentWidth: availableWidth
                ColumnLayout {
                    width: parent.width; spacing: 10
                    Label { text: qsTr("当前记录") }
                    ComboBox { id: record; Layout.fillWidth: true; model: panel.bridge.records; textRole: "name"; enabled: !panel.bridge.busy; onActivated: panel.bridge.invalidate() }
                    ComboBox { id: mode; Layout.fillWidth: true; model: [qsTr("整份记录分析"), qsTr("指定区间分析"), qsTr("版本对比")]; enabled: !panel.bridge.busy; onActivated: panel.bridge.invalidate() }
                    ComboBox { id: baseline; Layout.fillWidth: true; visible: mode.currentIndex === 2; model: panel.bridge.records; textRole: "name"; enabled: !panel.bridge.busy; onActivated: panel.bridge.invalidate() }
                    Label { visible: mode.currentIndex === 2; text: qsTr("上方为当前版本，下方为基准版本。请核对设备、画质与场景是否一致。"); wrapMode: Text.Wrap; Layout.fillWidth: true }
                    RowLayout {
                        visible: mode.currentIndex === 1
                        Label { text: qsTr("开始秒") }
                        TextField { id: start; text: "0"; Layout.preferredWidth: 90; enabled: !panel.bridge.busy; onTextEdited: panel.bridge.invalidate() }
                        Label { text: qsTr("结束秒") }
                        TextField { id: end; text: "60"; Layout.preferredWidth: 90; enabled: !panel.bridge.busy; onTextEdited: panel.bridge.invalidate() }
                    }
                    CheckBox { id: images; text: qsTr("附带当前记录的截图（区间内前 3 张，需要模型支持图片）"); enabled: !panel.bridge.busy; onToggled: panel.bridge.invalidate() }
                    Label { text: qsTr("日志片段（可选，仅发送你手动粘贴的内容）") }
                    TextArea { id: log; Layout.fillWidth: true; Layout.preferredHeight: 75; wrapMode: TextEdit.Wrap; selectByMouse: true; enabled: !panel.bridge.busy; onTextChanged: panel.bridge.invalidate(); placeholderText: qsTr("不要粘贴密码或令牌") }
                    Button {
                        text: qsTr("生成发送预览"); enabled: !panel.bridge.busy
                        onClicked: panel.bridge.prepare(panel.recordId(record), ["full", "interval", "compare"][mode.currentIndex], panel.recordId(baseline), Number(start.text), Number(end.text), images.checked, log.text)
                    }
                    Label { Layout.fillWidth: true; wrapMode: Text.Wrap; text: qsTr("下方为将发送的摘要。统计口径、极值窗口与对比差值在本地计算；不发送原始数据库。"); color: Theme.color("#9ab0cd") }
                    TextArea { Layout.fillWidth: true; Layout.preferredHeight: 260; readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText; text: panel.bridge.previewText; placeholderText: qsTr("请先生成预览") }
                    Repeater {
                        model: panel.bridge.attachments
                        delegate: ColumnLayout {
                            required property var modelData
                            Label { text: qsTr("待发送截图 · ") + modelData.seconds.toFixed(2) + qsTr(" 秒") }
                            Image { source: modelData.image; Layout.preferredWidth: 240; Layout.preferredHeight: 140; fillMode: Image.PreserveAspectFit }
                        }
                    }
                }
            }
            ColumnLayout {
                ScrollView {
                    Layout.fillWidth: true; Layout.fillHeight: true; clip: true
                    TextArea { readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText; text: panel.bridge.answer; placeholderText: qsTr("发送分析后，结论显示在这里。") }
                }
                Label { text: qsTr("本地证据 · 点击返回原始记录的对应曲线区间"); color: Theme.color("#a9c8f0") }
                ScrollView {
                    Layout.fillWidth: true; Layout.preferredHeight: 105; clip: true; contentWidth: availableWidth
                    ColumnLayout {
                        width: parent.width
                        Repeater {
                            model: panel.bridge.evidence
                            delegate: Button {
                                required property var modelData
                                Layout.fillWidth: true
                                text: modelData.id + " · " + modelData.metric + " · " + modelData.start.toFixed(1) + "–" + modelData.end.toFixed(1) + qsTr(" 秒 · ") + Theme.displayText(modelData.description)
                                onClicked: panel.bridge.focus(modelData.id)
                            }
                        }
                    }
                }
                TextArea { id: question; Layout.fillWidth: true; Layout.preferredHeight: 65; wrapMode: TextEdit.Wrap; selectByMouse: true; placeholderText: qsTr("追问，例如：这段掉帧还需要补充什么证据？"); enabled: !panel.bridge.busy }
                RowLayout {
                    Button { text: qsTr("发送追问"); enabled: panel.bridge.ready && panel.bridge.answer.length > 0 && question.text.trim().length > 0; onClicked: { panel.bridge.send(question.text); question.text = "" } }
                    Button { text: qsTr("导出分享报告"); enabled: !panel.bridge.busy && panel.bridge.answer.length > 0; onClicked: panel.bridge.exportReport() }
                }
            }
            ScrollView {
                clip: true; contentWidth: availableWidth
                ColumnLayout {
                    width: parent.width; spacing: 9; enabled: !panel.bridge.busy
                    Label { text: qsTr("已保存的配置") }
                    ComboBox { Layout.fillWidth: true; model: panel.bridge.profiles; currentIndex: panel.bridge.profiles.indexOf(panel.bridge.activeProfile); onActivated: { panel.bridge.chooseProfile(currentText); panel.fillConfig() } }
                    TextField { id: profileName; Layout.fillWidth: true; placeholderText: qsTr("配置名称，例如：公司模型 / 本地模型"); selectByMouse: true }
                    TextField { id: apiUrl; Layout.fillWidth: true; placeholderText: qsTr("API Base URL，例如 https://你的服务/v1"); selectByMouse: true }
                    TextField { id: apiKey; Layout.fillWidth: true; placeholderText: qsTr("API Key（已有配置留空则保留；本地模型可为空）"); echoMode: TextInput.Password; selectByMouse: true }
                    TextField { id: modelName; Layout.fillWidth: true; placeholderText: qsTr("模型名称"); selectByMouse: true }
                    Label { Layout.fillWidth: true; wrapMode: Text.Wrap; text: qsTr("支持 Chat Completions 兼容接口。远程地址需 HTTPS；本地模型允许 HTTP。配置由当前 Windows 账号加密保存密钥。"); color: Theme.color("#a9c8f0") }
                    Label { text: qsTr("自定义请求头 JSON（留空保留；输入 {} 清除）") }
                    TextArea { id: headers; Layout.fillWidth: true; Layout.preferredHeight: 75; wrapMode: TextEdit.Wrap; selectByMouse: true; placeholderText: "{}" }
                    RowLayout {
                        Label { text: qsTr("超时（秒）") }
                        SpinBox { id: timeout; from: 5; to: 180; value: 60; editable: true }
                        Label { text: qsTr("输出上限") }
                        SpinBox { id: outputLimit; from: 128; to: 16000; value: 2000; stepSize: 128; editable: true }
                    }
                    RowLayout {
                        Button { text: qsTr("保存配置"); onClicked: { panel.bridge.saveProfile(profileName.text, apiUrl.text, apiKey.text, modelName.text, headers.text, timeout.value, outputLimit.value); apiKey.text = ""; headers.text = "" } }
                        Button { text: qsTr("测试已保存配置"); enabled: panel.bridge.activeProfile.length > 0; onClicked: panel.bridge.testConnection() }
                        Button { text: qsTr("删除当前配置"); enabled: panel.bridge.activeProfile.length > 0; onClicked: panel.bridge.deleteProfile() }
                    }
                    Label { text: qsTr("测试连接仅发送简短问候，可能产生少量 API 费用。"); color: Theme.color("#a9c8f0") }
                }
            }
            ScrollView {
                clip: true; contentWidth: availableWidth
                ColumnLayout {
                    width: parent.width
                    Label { text: qsTr("本地分析历史（最近 100 份）") }
                    Repeater {
                        model: panel.bridge.history
                        delegate: Button {
                            required property var modelData
                            Layout.fillWidth: true; text: modelData.name; enabled: !panel.bridge.busy
                            onClicked: { panel.bridge.openHistory(modelData.id); tabs.currentIndex = 1 }
                        }
                    }
                }
            }
        }
        Label { Layout.fillWidth: true; text: qsTr("发送至：") + (panel.bridge.config.url || qsTr("请先配置 API")) + "  ·  " + (panel.bridge.config.model || ""); textFormat: Text.PlainText; wrapMode: Text.Wrap; color: Theme.color("#a9c8f0") }
        RowLayout {
            Button { text: qsTr("确认预览并发送分析"); enabled: panel.bridge.ready && panel.bridge.answer.length === 0; onClicked: { panel.bridge.send(""); tabs.currentIndex = 1 } }
            Button { text: qsTr("取消本次请求"); visible: panel.bridge.busy; onClicked: panel.bridge.cancel() }
            BusyIndicator { running: panel.bridge.busy; visible: running; Layout.preferredWidth: 28; Layout.preferredHeight: 28 }
        }
    }
}
