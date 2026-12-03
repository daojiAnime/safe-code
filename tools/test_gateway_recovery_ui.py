"""Exercise the shared gateway recovery UI without server or credential access."""
import json
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BROWSER = os.getenv('SAFECODE_TEST_BROWSER', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
screenshots = os.getenv('SAFECODE_RECOVERY_SCREENSHOTS')

FIXTURE = '''
window.__safeCodeDesktop=true;
window.__safeCodeAcceptance=true;
window.__safeCodeConnectionAcceptance=true;
window.calls=[];
window.cloudReady=true;
window.gateway={installed:false,enabled:false,cloudcliConfigured:false,bundledGatewayRevision:59};
window.chrome={webview:{postMessage(m){
  calls.push(m);
  let result=null,error;
  if(m.op==='services.preferences')result={enabled:false,confirmed:true};
  if(m.op==='notice.state')result={accepted:true};
  if(m.op==='connect')result={server:{osVersion:'24.04',cloudReady,statuses:{account:true},assignedIps:[]}};
  if(m.op==='safeCodeApi.publicStatus')result=gateway;
  if(m.op==='safeCodeApi.install'){
    if(!m.args.cloudcli)result={cloudcliKeyRequired:true};
    else if(m.args.cloudcli.login?.password==='wrong-fixture-password')error='CloudCLI 网页登录未通过，请检查用户名和密码后重试。';
    else result=gateway={...gateway,installed:true,backend:'cloudcli',cloudcliConfigured:true,gatewayRevision:59};
  }
  if(m.op==='safeCodeApi.enablePublic')result=gateway={...gateway,enabled:true};
  if(m.op==='safeCodeApi.repair'){
    if(m.args.cleanup){
      cloudReady=false;
      result=gateway={installed:false,enabled:false,cloudcliConfigured:false,cloudcliUninstalled:true};
    }else result={...gateway,cloudcliKeyRequired:true};
  }
  queueMicrotask(()=>window.safeCodeNativeResponse({id:m.id,result,error}));
}}};
'''


ORIGIN = 'https://safe-code.local/'


def serve(route):
    if route.request.url.startswith(ORIGIN):
        path = ROOT / route.request.url.removeprefix(ORIGIN).split('?', 1)[0]
        if path.is_file():
            route.fulfill(path=str(path))
            return
    route.abort()


def screenshot(page, platform, name):
    if screenshots:
        folder = Path(screenshots)
        folder.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(folder / f'{platform}-{name}.png'), animations='disabled')


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(executable_path=BROWSER, headless=True)
    for platform in ('macos', 'windows'):
        page = browser.new_page(viewport={'width': 740, 'height': 700}, device_scale_factor=2)
        page.set_default_timeout(7500)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.add_init_script('window.__safeCodePlatform='+json.dumps(platform)+';'+FIXTURE)
        page.route('**/*', serve)
        page.goto(ORIGIN+'web/index.html')
        page.wait_for_function('window.safeCodeNativeReady')
        page.locator('#ip').fill('192.0.2.42')
        page.locator('#username').fill('root')
        page.locator('#password').fill('fixture')
        page.locator('#connect').click()
        page.locator('#maintenance-mode').click()
        page.locator('#claude-desktop-manage').click()
        enable = page.locator('#safe-code-api-enable')
        enable.click()
        username = page.locator('#safe-code-cloudcli-username')
        password = page.locator('#safe-code-cloudcli-password')
        expect(username).to_be_visible()
        username.fill('demo-cloudcli')
        password.fill('fixture-password')
        screenshot(page, platform, 'cloudcli-login')
        password.fill('wrong-fixture-password')
        enable.click()
        expect(page.locator('#safe-code-api-progress')).to_contain_text('网页登录未通过')
        expect(password).to_be_empty()
        expect(enable).to_be_enabled()
        mode = page.locator('#safe-code-cloudcli-auth-mode')
        mode.select_option('key')
        expect(password).to_be_hidden()
        expect(password).to_be_empty()
        expect(page.locator('#safe-code-cloudcli-api-key')).to_be_visible()
        mode.select_option('login')
        username.fill('demo-cloudcli')
        password.fill('fixture-password')
        enable.click()
        expect(enable).to_have_text('已启用')
        expect(password).to_be_empty()
        assert page.evaluate("calls.filter(m=>m.op==='safeCodeApi.install').at(-1).args.cloudcli")=={
            'login': {'username': 'demo-cloudcli', 'password': 'fixture-password'}}

        repair = page.locator('#safe-code-api-repair')
        repair.click()
        expect(page.locator('#gateway-repair-cloudcli')).to_be_enabled()
        page.locator('#gateway-repair-start').click()
        expect(page.locator('#gateway-repair-status')).to_contain_text('重新授权 CloudCLI')
        page.locator('#gateway-repair-back').click()
        expect(enable).to_have_text('重新授权')
        expect(username).to_be_visible()

        repair.click()
        page.locator('#gateway-repair-cleanup').check()
        expect(page.locator('#gateway-repair-cloudcli')).to_be_disabled()
        screenshot(page, platform, 'cleanup-option')
        page.locator('#gateway-repair-start').click()
        expect(page.locator('#app-message-title')).to_have_text('确认彻底卸载')
        screenshot(page, platform, 'cleanup-confirm')
        page.locator('#app-message-cancel').click()
        assert not page.evaluate("calls.some(m=>m.op==='safeCodeApi.repair'&&m.args.cleanup)")
        page.locator('#gateway-repair-start').click()
        page.locator('#app-message-confirm').click()
        expect(page.locator('#gateway-repair-status')).to_have_text('两个服务和受管数据已卸载。')
        page.locator('#gateway-repair-back').click()
        expect(enable).to_have_text('启用')
        expect(username).to_be_hidden()
        assert page.evaluate("calls.filter(m=>m.op==='safeCodeApi.repair'&&m.args.cleanup).length") == 1
        assert not errors, errors
        page.close()
