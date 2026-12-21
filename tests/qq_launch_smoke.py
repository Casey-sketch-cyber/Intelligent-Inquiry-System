"""用独立的离线 Edge 验证 QQ 图标点击与跳转，仅打开空白页。"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from inquiry import browser, icnet, runtime
from playwright.sync_api import sync_playwright


def main():
    edge = next(p for p in browser.EDGE_CANDIDATES if p.is_file())
    with tempfile.TemporaryDirectory(dir=runtime.TEMP_DIR) as tmp, sync_playwright() as pw:
        folder = Path(tmp)
        context = pw.chromium.launch_persistent_context(
            folder / "profile", executable_path=edge, headless=True, offline=True,
            downloads_path=folder / "downloads",
            args=["--disable-background-networking", f"--disk-cache-dir={folder / 'cache'}",
                  f"--crash-dumps-dir={folder / 'crashes'}"],
        )
        try:
            page = context.pages[0]
            row = {"index": 0, "company": "测试供应商", "qqs": [{"uin": "12345"}]}
            for dialog in (False, True):
                action = "document.querySelector('#qq_div').hidden=false" if dialog else "jump()"
                page.set_content(f"""
                    <script>
                      window.actions = [];
                      function jump() {{ window.open('about:blank', '_blank'); }}
                    </script>
                    <ul id="resultList"><li>
                      <div class="result_supply"><a class="result_goCompany">测试供应商</a></div>
                      <div class="result_askPrice">
                        <a class="qqicon" inthref="?uin=12345&amp;site=test"
                           onmouseenter="actions.push('hover')" onclick="actions.push('click');{action}">QQ</a>
                      </div>
                    </li></ul>
                    <div id="qq_div" hidden><button class="jixuqq"
                        onclick="actions.push('confirm');jump()">继续唤起QQ</button></div>
                """)
                guards = []
                try:
                    jump = icnet.launch_qq(page, row, timeout=4, before_launch=lambda: guards.append(True))
                finally:
                    actions = page.evaluate("actions")
                    print("二次确认" if dialog else "直接跳转", actions)
                assert actions == ["hover", "click"] + (["confirm"] if dialog else [])
                assert len(guards) == 1 + int(dialog)
                assert jump.url == "about:blank" and jump.opener() == page
                jump.close()
        finally:
            context.close()


if __name__ == "__main__":
    main()
