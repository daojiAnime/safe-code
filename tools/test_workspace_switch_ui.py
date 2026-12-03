"""Workspace phases, reduced motion and saved SSH profile switching through the normal UI."""
import argparse
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PROJECT_LINKS = {
    'VPS 推荐': 'https://www.rainyun.com/Agentom_',
    'QQ 群': 'https://qm.qq.com/q/Bzd5aqxW36',
    'GitHub': 'https://github.com/Muchuaner/safe-code',
}
BRIDGE = """
window.__safeCodeDesktop = true;
window.__safeCodeAcceptance = true;
window.__safeCodeConnectionAcceptance = true;
window.calls = [];
window.holdConnect = true;
window.failDisconnect = false;
window.holdList = false;
window.saved = [
  {host:'192.0.2.18', username:'dev', port:22},
  {host:'192.0.2.18', username:'dev', port:2222},
  {host:'198.51.100.24', username:'ops', port:22}
];
window.chrome = {webview:{postMessage({id,op,args}) {
  window.calls.push({op,args});
  let result = null, error;
  const reply = () => safeCodeNativeResponse({id,result,error});
  if(op === 'notice.state') result = {accepted:true};
  if(op === 'services.preferences') result = {enabled:false,diagnosticsEnabled:false,confirmed:true};
  if(op === 'login.servers') {
    result = window.saved;
    if(window.holdList) { window.finishList = reply; return; }
  }
  if(op === 'connection.disconnect' && window.failDisconnect) error = '请先安全卸载目录，再切换服务器。';
  if(op === 'connect') {
    window.finishConnect = issue => {
      if(issue) {error = issue; reply();return;}
      const server = {hostname:args.port === 2222 ? 'atlas-build' : args.username === 'ops' ? 'studio-dev' : 'atlas-dev',
        osId:'ubuntu',osVersion:'24.04',username:args.username,assignedIps:[args.host],observedEgressIp:args.host,
        systemLocale:'en_US.UTF-8',timezone:'America/New_York',statuses:{account:true,localization:true}};
      result={server};reply();
    };
    if(!window.holdConnect)window.finishConnect();
    return;
  }
  if(op==='deployment.settings.get')result={accountSaved:true,localeRegion:'us_ny'};
  if(op==='resources')result={cpuPercent:18.4,memoryUsedBytes:3.2*1024**3,memoryTotalBytes:8*1024**3,diskUsedBytes:26*1024**3,diskTotalBytes:80*1024**3};
  if(op==='metrics')result={latencyMs:32,lossPercent:0};
  if(op==='desktop.resolution.get')result={width:1280,height:800};
  if(op==='safeCodeApi.publicStatus')result=window.gatewayFixture??null;
  if(op==='ip.info')result={location:'美国 · 洛杉矶',city:'Los Angeles',regionCode:'us',score:86,geoSource:'fixture'};
  if(op==='environment.assess')result={riskScore:18,level:'low',message:'低风险'};
  if(op==='desktopKey.status')result={configured:false,running:false};
  if(op==='bridge.status')result={connected:false,running:false,configuration:''};
  queueMicrotask(reply);
}}};
"""


def check_workspace_layout(page, platform, widths):
    for width in widths:
        page.set_viewport_size({'width': width, 'height': 700})
        problems = page.evaluate("""() => {
          const problems = [];
          const rect = selector => document.querySelector(selector).getBoundingClientRect();
          const near = (a,b) => Math.abs(a-b) <= 1;
          const centerX = r => (r.left+r.right)/2;
          const centerY = r => (r.top+r.bottom)/2;
          const workspaceStyle = getComputedStyle(document.querySelector('#workspace-screen'));
          if (workspaceStyle.backgroundColor !== 'rgb(246, 246, 246)' ||
              getComputedStyle(document.querySelector('.connected-header')).borderTopColor !== 'rgb(220, 220, 220)') problems.push('neutral workspace surfaces');
          if (innerWidth>540) {
            for (const [left,right] of [['.ip-addresses','.network-top'],['.server-resources','.ip-intel'],['.connection-details-row','.environment-rating']]) {
              const a=rect(left), b=rect(right);
              if (!near(a.top,b.top)||!near(a.bottom,b.bottom)||!near(a.right,b.left)) problems.push(left);
            }
            for (const child of [1,2]) {
              if (!near(centerY(rect('.ip-address-row:nth-child('+child+')')),centerY(rect('.network-top > div:nth-child('+child+')')))) problems.push('address reading '+child);
            }
          } else if (rect('.connection-card').bottom>rect('.network-card').top) problems.push('stacked overview');
          const readings=[...document.querySelectorAll('.server-resources > div')];
          const actions=[...document.querySelectorAll('.connection-details-row button')];
          for (const [i,cell] of readings.entries()) {
            const label=cell.querySelector('dt').getBoundingClientRect(), meter=cell.querySelector('meter').getBoundingClientRect();
            if (!near(label.left,meter.left)||!near(label.left,actions[i].getBoundingClientRect().left)||
                !near(meter.width,rect('.server-resources meter').width)||!near(meter.bottom,rect('.server-resources meter').bottom)) problems.push('resource column '+i);
          }
          if (!near(rect('#server-ingress').left,readings[1].getBoundingClientRect().left)) problems.push('address value column');
          const network=document.querySelectorAll('.network-top > div,.ip-intel > div,.environment-rating');
          for (const row of network) {
            if (!near(row.firstElementChild.getBoundingClientRect().left,rect('.network-top .metric-label').left)||
                !near(row.lastElementChild.getBoundingClientRect().right,rect('.network-top strong').right)) problems.push('network value column');
          }
          if (!near(centerX(rect('.connection-details-row')),centerX(rect('#switch-server')))) problems.push('switch position');
          const rail=rect('.workspace-bottom');
          const entries=[...document.querySelectorAll('.gateway-statuses .gateway-status,#mount-guard-status,#services-entry')].map(e=>e.getBoundingClientRect()).filter(r=>r.height);
          for (const r of entries) {
            if (r.left<rail.left || r.right>rail.right || r.top<rail.top || r.bottom>rail.bottom) problems.push('footer overflow');
            if (innerWidth>=640 && !near(centerY(r),centerY(entries[0]))) problems.push('split footer');
          }
          if (innerWidth>=640 && rail.height>38) problems.push('empty footer row');
          const screen=document.querySelector('#workspace-screen');
          if (screen.scrollWidth>screen.clientWidth) problems.push('horizontal overflow');
          return problems;
        }""")
        assert not problems, (platform, width, problems)
    page.set_viewport_size({'width': 820, 'height': 700 if platform=='windows' else 660})


def run(evidence=None):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('SAFECODE_TEST_BROWSER',
                                     '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'))
        for platform in ('windows', 'macos'):
            page = browser.new_page(viewport={'width': 820, 'height': 700}, device_scale_factor=1.5,
                                    reduced_motion='no-preference' if platform == 'windows' else 'reduce')
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))

            def files(route):
                prefix = 'https://safe-code.local/'
                path = ROOT / route.request.url.removeprefix(prefix).split('?')[0]
                if route.request.url.startswith(prefix) and path.is_file():
                    route.fulfill(path=path)
                elif route.request.url in PROJECT_LINKS.values():
                    route.fulfill(content_type='text/html', body='<title>Test destination</title>')
                else:
                    route.abort()

            def capture(name):
                if evidence:
                    evidence.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=evidence / (platform+'-'+name+'.png'))

            page.context.route('**/*', files)
            page.add_init_script('window.__safeCodePlatform="'+platform+'";'+BRIDGE)
            page.goto('https://safe-code.local/web/index.html')
            page.wait_for_function('window.safeCodeNativeReady')
            page.set_viewport_size({'width':360,'height':536})
            home=page.locator('#login-screen').get_by_role('navigation',name='项目与社区')
            expect(home.get_by_role('link')).to_have_count(3)
            capture('home')
            for name,url in PROJECT_LINKS.items():
                link=home.get_by_role('link',name=name,exact=True)
                expect(link).to_have_attribute('href',url)
                expect(page.locator('#workspace-screen .resource-link').filter(has_text=name)).to_have_attribute('href',url)
                with page.expect_popup() as opened:
                    if name=='GitHub':
                        link.focus()
                        link.press('Enter')
                    else:
                        link.click()
                popup=opened.value
                popup.wait_for_url(url)
                popup.close()
            assert not page.evaluate("calls.some(m=>m.op==='connect')")
            page.evaluate("document.querySelector('#restore-saved-login').hidden=false")
            page.set_viewport_size({'width':360,'height':500})
            assert page.locator('#back').bounding_box()['y']+page.locator('#back').bounding_box()['height']<=500
            page.evaluate("document.querySelector('#restore-saved-login').hidden=true")
            page.set_viewport_size({'width':820,'height':700})
            page.locator('#ip').fill('192.0.2.18')
            page.locator('#username').fill('dev')
            page.locator('#password').fill('fixture')
            page.locator('#connect').click()
            page.wait_for_function("calls.some(m=>m.op==='connect')")
            assert page.locator('#workspace-screen > :visible').evaluate_all('els=>els.map(e=>e.id)') == ['connection-progress']
            assert page.evaluate("calls.filter(m=>m.op==='window.resize').at(-1).args.layout") == 'connecting'
            page.set_viewport_size({'width':535,'height':106 if platform=='windows' else 66})
            page.wait_for_function("() => {const r=document.querySelector('#connection-progress').getBoundingClientRect();return r.top>=0 && r.bottom<=innerHeight}")
            page.evaluate("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
            capture('connecting')
            page.set_viewport_size({'width':820,'height':700 if platform=='windows' else 660})
            page.evaluate("window.motion=[];const animate=Element.prototype.animate;Element.prototype.animate=function(k,o){motion.push({step:this.classList.contains('step'),delay:o.delay,origin:k[0].transform});return animate.call(this,k,o);};finishConnect()")
            expect(page.locator('#workspace-hostname')).to_have_text('atlas-dev')
            expect(page.locator('#switch-server')).to_be_visible()
            page.wait_for_function("calls.some(m=>m.op==='metrics')")
            steps = page.evaluate("motion.filter(m=>m.step)")
            if platform == 'windows':
                assert len(steps)==7 and steps[0]['delay'] < steps[-1]['delay'] and steps[0]['origin']=='translateX(-14px)'
            else:
                assert not page.evaluate('motion')
            page.wait_for_timeout(490)
            if platform == 'windows':
                expect(page.locator('#public-gateway-runtime')).to_have_text('公网网关 · 状态不可用')
            else:
                expect(page.locator('#public-gateway-runtime')).to_be_hidden()
            check_workspace_layout(page, platform, (360, 420, 540, 541, 640, 740, 820, 1024))
            capture('deployment')
            long_readings = {'#server-ingress':'2001:db8:9abc:def0:1234:5678:9abc:def0',
                             '#ip-location':'美国 · 加利福尼亚州 · 洛杉矶',
                             '#rating-state':'多个位置来源存在分歧',
                             '#resource-disk':'1024.1 / 2048.0 G'}
            def set_readings(values):
                return page.evaluate("""values=>Object.fromEntries(Object.entries(values).map(([s,text])=>{
                  const e=document.querySelector(s), previous=e.textContent;
                  e.textContent=text;return [s,previous];
                }))""", values)
            previous = set_readings(long_readings)
            try:
                check_workspace_layout(page, platform, (360, 541, 660, 820))
            finally:
                set_readings(previous)
            page.locator('#maintenance-mode').click()
            page.wait_for_timeout(460)
            capture('maintenance')
            title=page.locator('.desktop-card h3').bounding_box()
            page.mouse.click(title['x']+title['width']/2,title['y']+title['height']/2)
            assert page.evaluate("calls.some(m=>m.op==='desktop')")
            page.locator('#desktop-resolution').click()
            expect(page.locator('#resolution-dialog')).to_be_visible()
            page.locator('#resolution-dialog .close').click()
            awaitable = page.locator('#server-switch-dialog')
            page.locator('#switch-server').click()
            expect(awaitable.locator('.server-option')).to_have_count(3)
            expect(awaitable.locator('.server-option').first).to_be_disabled()
            capture('picker')
            page.keyboard.press('Escape')
            expect(awaitable).to_be_hidden()
            assert not page.evaluate("calls.some(m=>m.op==='connection.disconnect')")
            page.evaluate("window.holdList=true")
            page.locator('#switch-server').click()
            page.locator('#server-switch-other').click()
            page.locator('#back').click()
            page.evaluate("finishList();window.holdList=false")
            expect(page.locator('#workspace-hostname')).to_have_text('atlas-dev')
            assert not page.evaluate("calls.some(m=>m.op==='connection.disconnect')")
            page.evaluate("window.failDisconnect=true")
            page.locator('#switch-server').click()
            awaitable.locator('.server-option').nth(1).click()
            expect(page.locator('#app-message-body')).to_contain_text('安全卸载')
            page.locator('#app-message-confirm').click()
            expect(page.locator('#workspace-hostname')).to_have_text('atlas-dev')
            page.evaluate("window.failDisconnect=false;window.holdConnect=false")
            page.evaluate("""window.gatewayFixture={enabled:true,installed:true,backend:'cloudcli',gatewayRevision:999,active:2,concurrency:4,waiting:1,
              subscription:{state:'available',windows:{five_hour:{used:12.5},seven_day:{used:86}}}}""")
            page.locator('#switch-server').click()
            awaitable.locator('.server-option').nth(1).click()
            expect(page.locator('#workspace-hostname')).to_have_text('atlas-build')
            if platform=='windows':
                quota=page.locator('#footer-claude-limits')
                expect(quota.locator('[data-limit=five_hour]')).to_have_text('87.5%')
                expect(quota.locator('[data-limit=seven_day]')).to_have_text('14%')
                for width in (360, 740, 1024):
                    page.set_viewport_size({'width':width,'height':700})
                    assert quota.evaluate("""q=>{
                      const rail=document.querySelector('.workspace-bottom').getBoundingClientRect();
                      const limits=[...q.children].filter(e=>!e.hidden).map(e=>e.getBoundingClientRect());
                      return limits.every(r=>r.width && r.left>=rail.left && r.right<=rail.right && r.bottom<=rail.bottom);
                    }"""), width
                page.set_viewport_size({'width':820,'height':700})
            args=page.evaluate("calls.filter(m=>m.op==='connect').at(-1).args")
            assert args['savedProfile'] and 'password' not in args and args['port']==2222
            page.locator('#switch-server').click()
            awaitable.locator('.server-option').filter(has_text='198.51.100.24').click()
            expect(page.locator('#workspace-hostname')).to_have_text('studio-dev')
            page.locator('#switch-server').click()
            page.locator('#server-switch-other').click()
            page.locator('#ip').fill('203.0.113.64'); page.locator('#username').fill('dev')
            page.locator('#password').fill('temporary-fixture')
            page.evaluate("window.holdConnect=true")
            page.locator('#connect').click()
            page.wait_for_function("calls.filter(m=>m.op==='connect').at(-1).args.host==='203.0.113.64'")
            page.evaluate("finishConnect('服务器暂不可达，请重试。')")
            expect(page.locator('#retry-connect')).to_be_visible()
            assert page.locator('#workspace-screen > :visible').count()==1
            page.locator('#retry-connect').click()
            page.wait_for_function("calls.filter(m=>m.op==='connect'&&m.args.host==='203.0.113.64').length===2")
            page.locator('#cancel-connect').click()
            page.evaluate("finishConnect()")
            expect(page.locator('#connection-progress-text')).to_have_text('已取消连接。')
            page.locator('#edit-connection').click()
            expect(page.locator('#login-screen')).to_be_visible()
            expect(page.locator('#back')).to_have_text('重新连接上一台服务器')
            page.evaluate('window.holdConnect=false')
            page.locator('#back').click()
            expect(page.locator('#workspace-hostname')).to_have_text('studio-dev')
            assert not errors, errors
            page.close()
        browser.close()


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--evidence',type=Path)
    run(parser.parse_args().evidence)
    print('Compact connection, entrance motion, saved profile selection, cancellation and retry passed on both UI paths.')
