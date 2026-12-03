"""Check the gateway actually shown and requested when the directory is unavailable."""
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
REMOTE = "1" * 32
ORIGIN = "https://safe-code.local"
BROWSER = os.environ.get("SAFECODE_TEST_BROWSER", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

BRIDGE = """
window.calls = [];
window.directories = [];
const originalInterval = window.setInterval;
window.setInterval = function(callback, delay, ...rest) {
    if (delay === 30000) window.refreshDirectory = callback;
    return originalInterval.call(window, callback, delay, ...rest);
};
window.chrome = {webview: {postMessage(message) {
    const {action, gateway_target: target} = message.args || {};
    calls.push({action, target});
    const done = result => window.safeCodeNativeResponse({id:message.id, result});
    if (action === 'multi.list') directories.push(done);
    else if (action === 'list') queueMicrotask(() => done({enabled:true, keys:[], gatewayRevision:71}));
    else queueMicrotask(() => done({}));
}}};
"""


def check(browser, name, chosen):
    page = browser.new_page()
    try:
        page.route(ORIGIN + "/**", lambda route: route.fulfill(
            path=WEB / route.request.url.split("/")[-1].split("?")[0]))
        page.add_init_script(BRIDGE)
        page.goto(ORIGIN + "/gateway.html" + chosen)
        page.wait_for_function("window.directories?.length === 1")
        selector = page.locator("#gateway-selector")
        initial = selector.input_value()
        page.evaluate("directories.shift()({error:'目录暂不可用', status:503})")
        page.evaluate("refreshDirectory()")
        assert page.evaluate("directories.length") == 1, f"{name}: directory read did not retry, initial selection={initial}"
        assert initial == name
        directory = {"self":{"id":"self","name":"本地测试","online":True},
                     "children":[{"id":REMOTE, "name":"远端测试", "online":True, "scope":"manage"}]}
        page.evaluate("value => directories.shift()({value})", directory)
        expect(selector).to_have_value(name)
        expect(selector.locator("option:checked")).to_contain_text({
            REMOTE:"远端测试", "local":"本机网关", "all":"全部网关"}[name])
        if name == "all":
            expect(page.locator('.gateway-primary-actions')).to_be_hidden()
            expect(page.locator('.gateway-controls')).to_be_hidden()
            expect(page.locator('.mg-gear')).to_be_visible()
        assert page.evaluate("calls.some(row => row.action === 'list')") == (name != "all")
        if name == REMOTE:
            assert page.evaluate("id => calls.filter(row => row.action === 'list').every(row => row.target === id)", REMOTE)
            page.evaluate("refreshDirectory(); refreshDirectory()")
            page.evaluate("value => directories.pop()({value})", {**directory, "children":[]})
            page.evaluate("value => directories.shift()({value})", directory)
            expect(selector).to_have_value(name)
            expect(selector.locator("option:checked")).to_contain_text("授权已失效")
        if name == "all":
            expect(page.locator(".mg-panel")).to_contain_text("远端测试")
    finally:
        page.close()


def check_switching(browser):
    page = browser.new_page()
    other, summary = "2" * 32, "3" * 32
    directory = {"self": {"id": "self", "name": "主网关"}, "children": [
        {"id": REMOTE, "name": "甲", "scope": "manage"},
        {"id": other, "name": "乙", "scope": "manage"},
        {"id": summary, "name": "只读", "scope": "summary", "online": True},
    ]}
    try:
        page.route(ORIGIN + "/**", lambda route: route.fulfill(path=WEB / route.request.url.split("/")[-1]))
        page.add_init_script("""
          window.jobs = [];
          window.chrome = {webview: {postMessage({id,args}) {
            jobs.push({...args, answer: result => safeCodeNativeResponse({id,result})});
          }}};
          window.answerList = (target,note,details) => {
            const job = jobs.find(j => j.action === 'list' && j.gateway_target === target && j.details === details);
            job.answer({keys:[{id:'a'.repeat(64),enabled:true,note,requests:0,tokens:0}],waiting:0,concurrency:1,recent:[]});
          };
        """)
        page.goto(ORIGIN + "/gateway.html")
        page.evaluate("d => jobs.find(j=>j.action==='multi.list').answer({value:d})", directory)
        token = page.evaluate("performance.timeOrigin")
        select, rows = page.locator('#gateway-selector'), page.locator('#key-rows')
        select.select_option(REMOTE)
        page.wait_for_function("jobs.some(j=>j.gateway_target==='1'.repeat(32) && j.details===false)")
        select.select_option(other)
        page.wait_for_function("jobs.some(j=>j.gateway_target==='2'.repeat(32) && j.details===false)")
        page.evaluate("answerList('2'.repeat(32),'乙的密钥',false)")
        expect(rows).to_contain_text("乙的密钥")
        page.evaluate("answerList('1'.repeat(32),'迟到的甲',false);answerList(undefined,'迟到的主网关',true)")
        expect(rows).to_contain_text("乙的密钥")
        expect(rows).not_to_contain_text("迟到")
        assert page.evaluate("performance.timeOrigin") == token
        assert page.evaluate("jobs.filter(j=>j.action==='multi.list').length") == 1
        page.locator('[data-view=requests]').click()
        page.wait_for_function("jobs.some(j=>j.gateway_target==='2'.repeat(32) && j.details===true)")
        page.evaluate("answerList('2'.repeat(32),'乙的密钥',true)")
        expect(page.locator('#request-empty')).to_contain_text("暂无")
        select.select_option(summary)
        expect(page.locator('.mg-panel')).to_contain_text('只读')
        expect(page.locator('.gateway-primary-actions')).to_be_hidden()
        assert not page.evaluate("jobs.some(j=>j.gateway_target==='3'.repeat(32))")
        expect(rows).not_to_contain_text("乙的密钥")
        page.go_back()
        expect(select).to_have_value(other)
        expect(page.locator('.gateway-primary-actions')).to_be_visible()
        expect(rows).not_to_contain_text("乙的密钥")
        expect(page.locator('#create-key')).to_be_disabled()
        print('Switch, late replies, on-demand details, summary grants and back navigation passed')
    finally:
        page.close()


if __name__ == "__main__":
    with sync_playwright() as p:
        with p.chromium.launch(executable_path=BROWSER) as browser:
            for selected, fragment in [(REMOTE, "#gateway=" + REMOTE), ("all", "#gateways"), ("local", "")]:
                check(browser, selected, fragment)
                print(selected, "directory recovery passed")
            check_switching(browser)
