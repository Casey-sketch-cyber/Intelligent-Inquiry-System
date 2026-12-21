"""通过隐藏的离线 Edge 读取真实 Windows UIA 控件。只操作自建测试页，不接触 QQ 或系统剪贴板。"""
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from inquiry import browser, isolation, qq, runtime
from playwright.sync_api import sync_playwright


def fixture_window(context):
    processes = context.browser.new_browser_cdp_session().send("SystemInfo.getProcessInfo")["processInfo"]
    pid = next(proc["id"] for proc in processes if proc["type"] == "browser")
    handles = []

    def collect(hwnd, _):
        if (qq.win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                and qq.win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_1"):
            handles.append(hwnd)
        return True

    qq.win32gui.EnumWindows(collect, None)
    hwnd, = handles
    assert not qq.win32gui.IsWindowVisible(hwnd)
    return qq.auto.ControlFromHandle(hwnd)


def exercise(context):
    page = context.pages[0]
    page.set_content("""
        <style>.is-empty:before {content:attr(data-placeholder);color:gray;position:absolute}</style>
        <div id="box" contenteditable role="textbox" class="ExEditor-qq-msg-editor is-empty"
             data-placeholder="按住 Win + Alt，使用语音输入文字"><p><br></p></div>
        <button class="send-msg">本地测试</button>
        <script>
          window.submitted = [];
          const editor = document.getElementById("box");
          editor.oninput = () => editor.classList.remove("is-empty");
          document.querySelector("button").onclick = () => {
            submitted.push(Array.from(editor.children, paragraph => paragraph.textContent));
            editor.innerHTML = "<p><br></p>";
            editor.classList.add("is-empty");
          };
        </script>
    """)
    box = page.locator("#box")
    box.focus()
    win = fixture_window(context)
    for _ in range(20):
        editor = qq.editor_of(win)
        if editor is not None and editor.HasKeyboardFocus:
            break
        time.sleep(.1)
    assert editor is not None and editor.HasKeyboardFocus
    print("空框原始读数", repr(qq.editor_text(editor)))
    message = "测试料号 100 个\n第二行"
    committed = Mock()

    def simulate_paste(data, paste_keys):
        assert data == message
        paste_keys(1)
        return 2

    def simulate_keys(*args, **kwargs):
        box.fill(message)
        time.sleep(.2)

    def no_desktop(*args, **kwargs):
        raise AssertionError("离线用例禁止操作系统桌面")

    # 只允许 UIA Invoke 操作本进程创建的隐藏网页。用页面内写入代替 Ctrl+V。
    with (patch.object(qq, "current_chat_name", return_value="测试会话"),
          patch.object(qq, "activate", return_value=True),
          patch.object(qq, "ensure_foreground"), patch.object(qq, "verify_supplier"),
          patch.object(qq, "human_click", return_value=False),
          patch.object(qq.auto, "GetFocusedControl", side_effect=no_desktop),
          patch.object(qq.auto, "Click", side_effect=no_desktop),
          patch.object(qq.auto, "SendKeys", side_effect=simulate_keys) as keys,
          patch.object(qq.clipboard, "check"), patch.object(qq.clipboard, "paste", side_effect=simulate_paste)):
        qq._paste_and_send(win, "测试会话", message, "文字", "测试公司", before_send=committed)
        committed.assert_called_once()
        keys.assert_called_once()
        assert page.evaluate("submitted") == [message.split("\n")]
        assert qq._editor_empty(qq.editor_of(win))
        # 系统按键接口由测试替身接收，仅向隐藏页面注入解码的文字。
        literal = "器件测试 {Enter} 100 个"
        def simulate_unicode(events):
            data = b"".join(e.union.ki.wScan.to_bytes(2, "little") for e in events[::2])
            page.keyboard.insert_text(data.decode("utf-16-le"))
            time.sleep(.2)
            return len(events)

        box.focus()
        time.sleep(.2)
        with (patch.object(isolation, "ENABLED", True), patch.object(isolation, "MODE", "worker"),
              patch.object(isolation, "ALLOW_SEND", True), patch.object(qq.win32api, "GetAsyncKeyState", return_value=0),
              patch.object(qq.clipboard, "paste", side_effect=no_desktop),
              patch.object(qq.clipboard, "check", side_effect=no_desktop),
              patch.object(qq, "_send_unicode_events", side_effect=simulate_unicode) as direct):
            qq._paste_and_send(win, "测试会话", literal, "文字", "测试公司", before_send=committed)
            direct.assert_called_once()
            keys.assert_called_once()
            assert committed.call_count == 2
            assert page.evaluate("submitted") == [message.split("\n"), [literal]]
            assert qq._editor_empty(qq.editor_of(win))
            print("禁用剪贴板、单次模拟输入、正文读回及提交核验通过")
        box.evaluate("e => {e.innerHTML='<p>用户草稿</p>'; e.focus()}")
        time.sleep(.2)
        try:
            qq._require_paste_target(win, "测试会话")
        except qq.DraftChanged:
            pass
        else:
            raise AssertionError("错误接受了带有空标记的真实草稿")
        assert box.inner_text() == "用户草稿"
        print("语音提示、焦点、多行读回、按钮调用、清空核验与草稿保护通过")


def main():
    edge = next(p for p in browser.EDGE_CANDIDATES if p.is_file())
    with tempfile.TemporaryDirectory(dir=runtime.TEMP_DIR) as folder, sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            folder, executable_path=edge, headless=True, offline=True,
            args=["--force-renderer-accessibility", "--disable-background-networking",
                  f"--disk-cache-dir={folder}/cache", f"--crash-dumps-dir={folder}/crashes"])
        try:
            exercise(context)
        finally:
            context.close()


if __name__ == "__main__":
    main()
