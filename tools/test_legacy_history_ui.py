"""Exercise the API Key dialog and the opt-in local session recovery selection."""
import json
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://safe-code.local/"
BROWSER = os.environ.get("SAFECODE_TEST_BROWSER", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
BRIDGE = """
window.__safeCodeDesktop = true;
window.__safeCodeAcceptance = true;
window.__safeCodeConnectionAcceptance = true;
window.remaining = [];
window.restores = [];
window.chrome = {webview:{postMessage(m) {
  let result = {};
  switch (m.op) {
    case 'notice.state': result = {accepted:true}; break;
    case 'services.preferences': result = {enabled:false,confirmed:true}; break;
    case 'desktopKey.status': result = {configured:true,running:false}; break;
    case 'desktopKey.legacySessions': result = {context:'current-account', sessions:remaining}; break;
    case 'desktopKey.restoreLegacySessions':
      restores.push(m.args);
      remaining = remaining.filter(row => !m.args.ids.includes(row.id));
      result = {restored:m.args.ids.length,skipped:0}; break;
  }
  queueMicrotask(() => safeCodeNativeResponse({id:m.id,result}));
}}};
"""

with sync_playwright() as p:
    with p.chromium.launch(executable_path=BROWSER) as browser:
        for platform in ("windows", "macos"):
            page = browser.new_page(viewport={"width":740, "height":700})
            page.set_default_timeout(6000)
            page.add_init_script("window.__safeCodePlatform=" + json.dumps(platform) + ";" + BRIDGE)
            page.route(ORIGIN+"**", lambda r: r.fulfill(path=ROOT / r.request.url[len(ORIGIN):].split("?")[0]))
            page.goto(ORIGIN+"web/index.html")
            page.locator("#desktop-key-login").click()
            entry = page.locator("#legacy-history-entry")
            expect(page.locator("#desktop-key-dialog")).to_be_visible()
            expect(entry).to_be_hidden()
            page.locator("#desktop-key-close").click()
            page.evaluate("remaining=Array.from({length:7}, (_,i)=>({id:'session'+i,title:'旧会话 '+i,modified:1700000000000+i}))")
            page.locator("#desktop-key-login").click()
            entry.click()
            boxes = page.locator("#legacy-history-list input")
            expect(boxes).to_have_count(7)
            submit = page.locator("#legacy-history-restore")
            expect(submit).to_be_disabled()
            boxes.nth(1).check()
            boxes.nth(5).check()
            submit.click()
            expect(page.locator("#legacy-history-status")).to_contain_text("已恢复 2 个")
            expect(boxes).to_have_count(5)
            assert page.evaluate("restores") == [{"context":"current-account","ids":["session1","session5"]}]
            page.locator("#legacy-history-close").click()
            entry.click()
            expect(boxes).to_have_count(5)
            expect(submit).to_be_disabled()
            page.close()
            print(platform, "7 listed, 2 selected and restored, 5 remaining; empty state hidden")
