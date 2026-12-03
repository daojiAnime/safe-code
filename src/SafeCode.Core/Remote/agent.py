#!/usr/bin/env python3
"""Safe Code Debian 13 部署端。仅由客户端显式请求运行；不包含服务凭据。"""
import base64,contextlib,fcntl,hashlib,ipaddress,json,os,pwd,re,secrets,shlex,shutil,socket,ssl,subprocess,sys,time,tempfile,urllib.request
import xml.etree.ElementTree as ET
from http.client import HTTPConnection, HTTPException
from pathlib import Path
for _sbin in ['/usr/local/sbin','/usr/local/bin','/usr/sbin','/usr/bin','/sbin','/bin']:
    if _sbin not in os.environ.get('PATH','').split(':'):
        os.environ['PATH']=(os.environ.get('PATH','')+':'+_sbin).lstrip(':')
STATE=Path('/var/lib/safe-code')
SECRETS_PATH=Path('/etc/davfs2/secrets')
REDACTIONS=[]
JOB_DIR=None
class OperationError(RuntimeError):
    def __init__(self,code,message):super().__init__(message);self.code=code

ERROR_CODES={'json_invalid','access_denied','timeout','operation_failed','invalid_argument','deployment_busy','mount_failed','mount_timeout','mount_target_invalid','package_lock_wait','package_fetch_failed','dns_failure','disk_full','package_interrupted'}

def error_code(error):
    code=getattr(error,'code',None)
    if code in ERROR_CODES:return code
    if isinstance(error,json.JSONDecodeError):return 'json_invalid'
    if isinstance(error,PermissionError):return 'access_denied'
    if isinstance(error,subprocess.TimeoutExpired):return 'timeout'
    return 'operation_failed'

LONG_OPERATIONS={'account','localization','desktop','chrome','input','input_remove','claude','ssh','cloud','mount_install','safe_code_api_repair'}
INPUT_PACKAGES=['fcitx5','fcitx5-pinyin','fcitx5-frontend-gtk3','fcitx5-frontend-qt5']
INPUT_AUTOSTART='.config/autostart/fcitx5.desktop'
INPUT_DESKTOP='[Desktop Entry]\nType=Application\nName=Fcitx5\nExec=fcitx5 -d\nTerminal=false\n'
INPUT_ENVIRONMENT='export XMODIFIERS="@im=fcitx"\nexport GTK_IM_MODULE=fcitx\nexport QT_IM_MODULE=fcitx\n'
INPUT_PROFILE='[Groups/0]\nName=Default\nDefault Layout=us\nDefaultIM=pinyin\n\n[Groups/0/Items/0]\nName=keyboard-us\nLayout=\n\n[Groups/0/Items/1]\nName=pinyin\nLayout=\n\n[GroupOrder]\n0=Default\n'
TASKS=['account','localization','desktop','chrome','input','claude','ssh']
VALID_DESKTOP_SCALES=(100,150,200)
DESKTOP_SCALE_PROFILES={
    100:{'window_scaling':1,'xft_dpi':96,'xrdb_dpi':96,'cursor_size':24,'qt_scale':'1','gdk_scale':1,'chrome_exec':'google-chrome-stable'},
    150:{'window_scaling':1,'xft_dpi':144,'xrdb_dpi':144,'cursor_size':36,'qt_scale':'1.5','gdk_scale':1,'chrome_exec':'google-chrome-stable --force-device-scale-factor=1.5'},
    # Keep Xft.dpi=96 alongside WindowScalingFactor=2 / GDK_SCALE=2 so toolkits do not double-scale (2x * 2x = 4x).
    200:{'window_scaling':2,'xft_dpi':96,'xrdb_dpi':96,'cursor_size':48,'qt_scale':'2','gdk_scale':2,'chrome_exec':'google-chrome-stable --force-device-scale-factor=2'},
}

def _parse_xfconf_xml(text):
    normalized=re.sub(r'<\?xml\s+version="1\.1"','<?xml version="1.0"',text,count=1)
    return ET.fromstring(normalized)

def _merge_xfconf_xml(existing_text,channel_name,updates):
    root=None
    if existing_text:
        try:
            parsed=_parse_xfconf_xml(existing_text)
            if parsed.tag=='channel' and parsed.get('name')==channel_name:
                root=parsed
        except Exception:
            root=None
    if root is None:
        root=ET.Element('channel',{'name':channel_name,'version':'1.0'})
    for path_parts,prop_type,value in updates:
        parent=root
        for segment in path_parts[:-1]:
            found=None
            for child in parent.findall('property'):
                if child.get('name')==segment:
                    found=child
                    break
            if found is None:
                found=ET.SubElement(parent,'property',{'name':segment,'type':'empty'})
            parent=found
        leaf_name=path_parts[-1]
        leaf=None
        for child in parent.findall('property'):
            if child.get('name')==leaf_name:
                leaf=child
                break
        if leaf is None:
            leaf=ET.SubElement(parent,'property',{'name':leaf_name})
        leaf.attrib.clear()
        leaf.set('name',leaf_name)
        leaf.set('type',prop_type)
        leaf.set('value',str(value))
    if hasattr(ET,'indent'):
        ET.indent(root,space='  ')
    return '<?xml version="1.0" encoding="UTF-8"?>\n'+ET.tostring(root,encoding='unicode')+'\n'

def read_desktop_scale():
    path=STATE/'desktop-scale.json'
    try:
        if path.exists():
            data=json.loads(path.read_text())
            value=data.get('scale') if isinstance(data,dict) else None
            if isinstance(value,int) and not isinstance(value,bool) and value in VALID_DESKTOP_SCALES:
                return value
    except Exception:
        pass
    try:
        cfg=read_config()
        if cfg and cfg.get('username'):
            entry=pwd.getpwnam(cfg['username'])
            xs=Path(entry.pw_dir)/'.config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml'
            if xs.exists():
                root=_parse_xfconf_xml(xs.read_text())
                wsf=root.find("./property[@name='Gdk']/property[@name='WindowScalingFactor']")
                if wsf is not None and wsf.get('value')=='2':
                    return 200
                dpi=root.find("./property[@name='Xft']/property[@name='DPI']")
                if dpi is not None and dpi.get('value')=='144':
                    return 150
    except Exception:
        pass
    return 100

def os_info():
    data={}
    for line in Path('/etc/os-release').read_text().splitlines():
        if '=' in line:
            k,v=line.split('=',1);data[k]=v.strip('"')
    return data

def is_debian_13(info):
    if info.get('ID')!='debian':return False
    ver=info.get('VERSION_ID','').strip()
    if ver=='13' or ver.startswith('13.'):return True
    return not ver and info.get('VERSION_CODENAME','').strip()=='trixie'

def require_debian_13():
    info=os_info()
    if not is_debian_13(info):
        raise RuntimeError('无法安装环境：仅支持 Debian 13，当前系统为 '+info.get('PRETTY_NAME','未知系统'))
    return info

def result(value):
    if JOB_DIR is not None:write(JOB_DIR/'result.json',json.dumps(value,ensure_ascii=False),0o600)
    print('SC_RESULT:'+json.dumps(value,ensure_ascii=False),flush=True)
def log(message):
    message=str(message)
    for secret in REDACTIONS:
        if secret:message=message.replace(secret,'[已隐藏]')
    line=time.strftime('%H:%M:%S')+' '+message
    print(line,flush=True)
    if STATE.exists():
        with (STATE/'events.log').open('a') as f:f.write(line+'\n')

def run(args,check=True,env=None,stdin=None,timeout=180):
    p=subprocess.run(args,text=True,capture_output=True,input=stdin,env=env,timeout=timeout)
    if check and p.returncode:
        detail=p.stderr or p.stdout or ''
        if 'curl'==Path(args[0]).name:
            host=next((x.split('/')[2] for x in args if isinstance(x,str) and x.startswith('https://')),'下载服务')
            if p.returncode in (5,6) or 'resolving timed out' in detail.lower():
                raise OperationError('dns_failure','无法连接 '+host+'：DNS 域名解析失败，请检查服务器 DNS 或网络后重试。')
            raise OperationError('package_fetch_failed','无法从 '+host+' 下载文件（状态码 '+str(p.returncode)+'），请检查网络后重试。')
        raise RuntimeError(detail[-1600:] or '命令执行失败')
    return p

def stream(args,env=None,report_upgrade=False):
    p=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,env=env,bufsize=1)
    reason=None
    applying=False
    for line in p.stdout:
        if report_upgrade and not applying and line.startswith(("Preconfiguring packages", "Preparing to unpack", "Unpacking", "Setting up")):
            applying=True
            log("软件包已下载，正在安装系统更新。")
        if line.strip():log(line.rstrip())
        lower=line.lower()
        if 'could not resolve' in lower or 'temporary failure resolving' in lower:reason='dns_failure'
        elif 'no space left on device' in lower:reason='disk_full'
        elif 'dpkg was interrupted' in lower:reason='package_interrupted'
        elif ('failed to fetch' in lower or 'unable to locate package' in lower or 'has no installation candidate' in lower) and reason not in ['dns_failure','disk_full']:reason='package_fetch_failed'
        elif ('lock-frontend' in lower or 'waiting for cache lock' in lower or 'could not get lock' in lower) and reason is None:reason='package_lock_wait'
    if p.wait():
        hints={'package_lock_wait':'系统包管理器正被占用，请稍后重试。','dns_failure':'服务器无法解析下载域名，请检查 DNS 后重试。','package_fetch_failed':'软件包下载失败，请检查服务器网络后重试。','disk_full':'服务器磁盘空间不足，请清理后重试。','package_interrupted':'上次软件包安装被中断，请修复 dpkg 后重试。'}
        hint=hints.get(reason,'可能是系统正在更新，请稍后重试；如果仍有问题，请提交反馈。' if p.returncode==100 else '请提交反馈。')
        raise OperationError(reason or 'operation_failed','安装命令退出，状态码 '+str(p.returncode)+'。'+hint)

def write(path,content,mode=0o644):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+'.safe-code-new')
    with temp.open('w') as f:f.write(content)
    temp.chmod(mode);os.replace(temp,path)

def read_config():
    path=STATE/'account.json'
    return json.loads(path.read_text()) if path.exists() else None

def account():
    value=read_config()
    if not value:raise RuntimeError('请先部署工作用户。')
    return value

def home():return Path(pwd.getpwnam(account()['username']).pw_dir)
USER_FILES = r"""
import json,os,pathlib,re,sys,tempfile
request=json.load(sys.stdin);base=pathlib.Path(os.environ['HOME']).resolve();relative=pathlib.Path(request['relative'])
if relative.is_absolute() or '..' in relative.parts:raise ValueError('用户目录路径无效。')
target=base/relative;operation=request['operation']
checked=target.parent.resolve() if operation in ['alias','check_alias','remove_alias'] else target.resolve()
if not checked.is_relative_to(base):raise ValueError('用户配置路径指向主目录之外，已拒绝操作。')
os.umask(0o077)
if operation=='gateway_cleanup':
    import shutil
    for path in request['paths']:
        item=base/path
        if not item.is_relative_to(base) or '..' in item.parts or item.resolve()!=item:
            raise ValueError('检测到重定向的数据路径，已停止清理。')
        if item.exists():
            if item.is_dir():shutil.rmtree(item)
            else:item.unlink()
        if item.exists() or item.is_symlink():
            raise ValueError('服务数据未能删除，请重试彻底卸载。')
    sys.exit(0)
if operation=='mkdir':
    if not target.parent.is_dir():raise ValueError('上级文件夹不存在，请重新选择。')
    try:target.mkdir(mode=0o700)
    except FileExistsError:raise ValueError('同名文件或文件夹已存在，请换一个名称。')
    print(json.dumps({'path':str(target),'name':target.name}));sys.exit(0)
if operation=='cloud_onboarding':
    import sqlite3
    if not target.is_file():raise ValueError('CloudCLI 网页数据库尚未初始化，请稍后重试。')
    connection=sqlite3.connect(str(target),timeout=15)
    try:
        required={'id','git_name','git_email','has_completed_onboarding','is_active'}
        if not required.issubset({row[1] for row in connection.execute('PRAGMA table_info(users)')}):raise ValueError('CloudCLI 初始化数据结构不兼容，未修改账号。')
        connection.execute('BEGIN IMMEDIATE')
        previous=[dict(zip(['id','git_name','git_email','has_completed_onboarding'],row)) for row in connection.execute('SELECT id,git_name,git_email,has_completed_onboarding FROM users WHERE is_active=1')]
        backup=target.with_name('onboarding-before-safe-code.json')
        if not backup.exists():
            with backup.open('x') as f:json.dump(previous,f,ensure_ascii=False)
            backup.chmod(0o600)
        name=request['gitName'];email=request['gitEmail']
        connection.execute("UPDATE users SET git_name=CASE WHEN trim(COALESCE(git_name,''))='' THEN ? ELSE git_name END,git_email=CASE WHEN trim(COALESCE(git_email,''))='' THEN ? ELSE git_email END,has_completed_onboarding=1 WHERE is_active=1",(name,email))
        quoted_name=connection.execute('SELECT quote(?)',(name,)).fetchone()[0]
        quoted_email=connection.execute('SELECT quote(?)',(email,)).fetchone()[0]
        connection.execute('DROP TRIGGER IF EXISTS safe_code_cloudcli_onboarding')
        connection.execute("CREATE TRIGGER safe_code_cloudcli_onboarding AFTER INSERT ON users WHEN NEW.is_active=1 BEGIN UPDATE users SET git_name=CASE WHEN trim(COALESCE(git_name,''))='' THEN "+quoted_name+" ELSE git_name END,git_email=CASE WHEN trim(COALESCE(git_email,''))='' THEN "+quoted_email+" ELSE git_email END,has_completed_onboarding=1 WHERE id=NEW.id; END")
        connection.commit();print(json.dumps({'configuredUsers':len(previous)}))
    finally:connection.close()
    sys.exit(0)
if operation=='cloud_projects':
    import sqlite3,uuid
    if not target.is_file():
        print(json.dumps({'ready':False,'changed':False}));sys.exit(0)
    projects=request['projects']
    connection=sqlite3.connect('file:'+str(target)+'?mode=rw',uri=True,timeout=15)
    try:
        required={'project_id','project_path','custom_project_name','isStarred','isArchived'}
        if not required.issubset({row[1] for row in connection.execute('PRAGMA table_info(projects)')}):raise ValueError('CloudCLI 项目数据结构不兼容，未修改项目。')
        connection.execute('BEGIN IMMEDIATE')
        connection.execute('CREATE TABLE IF NOT EXISTS safe_code_mount_projects (project_id TEXT PRIMARY KEY, project_path TEXT NOT NULL UNIQUE)')
        changed=False;active=set()
        for project in projects:
            path=project['path'];active.add(path)
            row=connection.execute('SELECT project_id,isArchived FROM projects WHERE project_path=?',(path,)).fetchone()
            if row is None:
                identifier=str(uuid.uuid4())
                connection.execute('INSERT INTO projects(project_id,project_path,custom_project_name,isArchived) VALUES(?,?,?,0)',(identifier,path,project['name']))
                connection.execute('INSERT OR REPLACE INTO safe_code_mount_projects VALUES(?,?)',(identifier,path));changed=True
            elif row[1] and connection.execute('SELECT 1 FROM safe_code_mount_projects WHERE project_id=? AND project_path=?',(row[0],path)).fetchone():
                connection.execute('UPDATE projects SET isArchived=0 WHERE project_id=?',(row[0],));changed=True
        for identifier,path in connection.execute('SELECT project_id,project_path FROM safe_code_mount_projects').fetchall():
            if path not in active:
                cursor=connection.execute('UPDATE projects SET isArchived=1 WHERE project_id=? AND project_path=? AND isArchived=0',(identifier,path));changed=changed or cursor.rowcount>0
        connection.commit();print(json.dumps({'ready':True,'changed':changed,'count':len(projects)}))
    finally:connection.close()
    sys.exit(0)
if operation=='host_bridge':
    import re,subprocess
    client=request['clientId'];action=request['action']
    if not re.fullmatch('[a-f0-9]{20}',client) or relative!=pathlib.Path('.ssh/safe-code-host/'+client+'/identity'):raise ValueError('本机控制标识无效。')
    directory=target.parent;directory.mkdir(mode=0o700,parents=True,exist_ok=True);directory.chmod(0o700)
    config=directory/'config';known=directory/'known_hosts';public=directory/'identity.pub'
    marker='# Safe Code host bridge '+client+'\n'
    if action=='prepare':
        # A fresh dedicated identity for each explicit activation. Never export it.
        for path in [target,public]:path.unlink(missing_ok=True)
        subprocess.run(['/usr/bin/ssh-keygen','-q','-t','ed25519','-N','','-C','safe-code-host-'+client,'-f',str(target)],check=True,capture_output=True,timeout=15)
        target.chmod(0o600);print(json.dumps({'publicKey':public.read_text().strip()}));sys.exit(0)
    if action=='remove':
        for path in [config,known,target,public]:path.unlink(missing_ok=True)
        print(json.dumps({'removed':True}));sys.exit(0)
    if action not in ('configure','verify'):raise ValueError('本机控制操作无效。')
    alias=request['alias'];username=request['username'];port=request['port'];host_key=request['hostKey'];user_sid=request.get('userSid','')
    if not re.fullmatch('[a-z][a-z0-9_-]{0,31}',alias) or not re.fullmatch(r'[a-zA-Z0-9_.@\\-]{1,128}',username):raise ValueError('本机控制别名或用户名无效。')
    is_mac=bool(re.fullmatch(r'macos:[1-9][0-9]{0,9}',user_sid))
    if not is_mac and not re.fullmatch(r'S-1-[0-9]+(?:-[0-9]+){1,15}',user_sid):raise ValueError('本机账户标识无效。')
    if not isinstance(port,int) or not 1024<=port<=65535:raise ValueError('本机控制端口无效。')
    if not re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/=]+(?: [^\r\n]*)?',host_key):raise ValueError('本机 SSH 指纹材料无效。')
    if not target.is_file():raise ValueError('缺少专用连接密钥，请重新部署本机控制。')
    if config.exists() and not config.read_text().startswith(marker):raise ValueError('本机控制配置被修改，未覆盖。')
    host_alias='safe-code-host-'+client
    body=marker+'Host '+alias+'\n  HostName 127.0.0.1\n  Port '+str(port)+'\n  User '+username+'\n  IdentityFile '+str(target)+'\n  IdentitiesOnly yes\n  BatchMode yes\n  PasswordAuthentication no\n  KbdInteractiveAuthentication no\n  StrictHostKeyChecking yes\n  HostKeyAlias '+host_alias+'\n  UserKnownHostsFile '+str(known)+'\n  GlobalKnownHostsFile /dev/null\n  ForwardAgent no\n  ClearAllForwardings yes\n  ProxyCommand none\n  ProxyJump none\n  PermitLocalCommand no\n  ConnectTimeout 10\n  ServerAliveInterval 15\n  ServerAliveCountMax 2\n'
    def atomic(path,value):
        with tempfile.NamedTemporaryFile('w',dir=directory,delete=False) as f:f.write(value);temporary=pathlib.Path(f.name)
        temporary.chmod(0o600);os.replace(temporary,path)
    pin=host_alias+' '+' '.join(host_key.split()[:2])+'\n'
    if action=='configure':
        atomic(known,pin);atomic(config,body)
        completed=subprocess.run(['/usr/bin/ssh','-F',str(config),alias,'whoami'],capture_output=True,text=True,timeout=20)
        if completed.returncode:raise ValueError('本机 SSH 登录验证失败，请检查本机账户、OpenSSH 日志与授权。')
        identity=completed.stdout.strip().lower().replace('/','\\');expected=username.lower()
        if identity!=expected and not identity.endswith('\\'+expected):raise ValueError('本机登录账户不匹配，已拒绝生成可用状态。')
    elif config.is_symlink() or known.is_symlink() or config.read_text()!=body or known.read_text()!=pin:
        raise ValueError('本机控制配置或指纹已变化。')
    if is_mac:
        proof=subprocess.run(['/usr/bin/ssh','-F',str(config),alias,'/usr/bin/uname -s && /usr/bin/id -u'],capture_output=True,text=True,timeout=8 if action=='verify' else 20)
        if proof.returncode or proof.stdout.strip().splitlines()!=['Darwin',user_sid.split(':',1)[1]]:raise ValueError('本机 macOS 账户身份与授权不匹配，未生成可用状态。')
    else:
        import base64
        probe="$ProgressPreference='SilentlyContinue';[Console]::OutputEncoding=[Text.Encoding]::UTF8;[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"
        encoded=base64.b64encode(probe.encode('utf-16le')).decode()
        proof=subprocess.run(['/usr/bin/ssh','-F',str(config),alias,'powershell.exe','-NoLogo','-NoProfile','-NonInteractive','-EncodedCommand',encoded],capture_output=True,text=True,errors='replace',timeout=20)
        if proof.returncode or proof.stdout.strip()!=user_sid:raise ValueError('本机 Windows 账户身份与授权不匹配，未生成可用状态。')
    import shlex
    print(json.dumps({'command':'ssh -F '+shlex.quote(str(config))+' '+alias,'verified':True}));sys.exit(0)
if operation=='codex_bridge':
    import base64,fcntl,hashlib,re,shlex,socket,struct,subprocess,time
    if relative!=pathlib.Path('.local/state/safe-code/codex-bridge'):raise ValueError('适配器管理路径无效。')
    key=request.get('publicKey','').strip();parts=key.split();key_id=request.get('keyId','');client=request.get('clientId','')
    if len(parts)<2 or parts[0] not in ['ssh-rsa','ssh-ed25519'] or not re.fullmatch('[A-Za-z0-9+/=]{40,2048}',parts[1]):raise ValueError('适配器公钥无效。')
    if key_id!=hashlib.sha256(parts[1].encode()).hexdigest()[:20] or not re.fullmatch(r'c_[a-f0-9]{24}',client):raise ValueError('适配器客户端标识无效。')
    action=request['action'];state=target;marker=state/'safe-code-component.json';ssh=base/'.ssh';auth=ssh/'authorized_keys'
    if action not in ['install','remove']:raise ValueError('适配器操作无效。')
    for path in [state,ssh,auth]:
        if not path.resolve().is_relative_to(base):raise ValueError('适配器配置路径越界，已拒绝。')
    if auth.is_symlink():raise ValueError('SSH 授权文件为链接，未修改。')
    if state.exists() and any(state.iterdir()) and not marker.is_file():raise ValueError('适配器状态目录已有未知内容，未覆盖。')
    if action=='remove' and not state.exists():print(json.dumps({'ready':False,'warning':None}));sys.exit(0)
    if marker.exists() and (marker.is_symlink() or json.loads(marker.read_text()).get('managedBy')!='safe-code'):raise ValueError('适配器目录标记不属于 Safe Code，未覆盖。')
    state.mkdir(mode=0o700,parents=True,exist_ok=True);state.chmod(0o700)
    def atomic(path,content,mode=0o600):
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if not path.parent.resolve().is_relative_to(base) or path.is_symlink():raise ValueError('适配器文件路径异常，未写入。')
        with tempfile.NamedTemporaryFile('w',dir=path.parent,delete=False) as f:f.write(content);tmp=pathlib.Path(f.name)
        tmp.chmod(mode);os.replace(tmp,path)
    if action=='install' and not marker.exists():atomic(marker,json.dumps({'managedBy':'safe-code','sourceHash':request['sourceHash']}))
    owner=state/'clients'/(key_id+'.json');tag='safe-code-codex-'+key_id;warning=None
    with (state/'install.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        previous=auth.read_text() if auth.exists() else ''
        saved=json.loads(owner.read_text()) if owner.exists() else None
        if saved and (saved.get('body')!=parts[1] or saved.get('clientId')!=client):raise ValueError('适配器授权记录不匹配。')
        if action=='remove':
            if saved:
                lines=[line for line in previous.splitlines() if not any(field==parts[1] for field in line.split())]
                if len(lines)!=len(previous.splitlines()):atomic(auth,'\n'.join(lines)+'\n')
                sock_path=state/'run/daemon.sock'
                if sock_path.exists():
                    conn=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);conn.settimeout(12)
                    def send(value):
                        data=json.dumps(value).encode();conn.sendall(struct.pack('>II',len(data),0)+data)
                    def read_n(count):
                        data=b''
                        while len(data)<count:
                            chunk=conn.recv(count-len(data))
                            if not chunk:raise OSError('组件连接已结束。')
                            data+=chunk
                        return data
                    def frame():
                        head,body=struct.unpack('>II',read_n(8))
                        if head>16*1024*1024 or body>4*1024*1024:raise ValueError('适配器状态帧过大。')
                        value=json.loads(read_n(head));read_n(body);return value
                    try:
                        conn.connect(str(sock_path));send({'op':'hello','role':'client','v':1,'clientId':client,'resume':[]})
                        hello=frame()
                        if hello.get('op')!='hello.ok':raise ValueError('适配器未确认客户端状态。')
                        pending={t['turnId'] for t in hello.get('turns',[]) if not t.get('exited')}
                        for turn in pending:send({'op':'turn.cancel','turnId':turn,'reason':'safe-code-stop'})
                        deadline=time.monotonic()+12
                        while pending and time.monotonic()<deadline:
                            event=frame()
                            if event.get('op')=='turn.exit':pending.discard(event.get('turnId'))
                        if pending:warning='本机入口与专用授权已关闭，部分远端任务尚未确认结束。'
                    except Exception:warning='本机入口与专用授权已关闭；远端任务停止未确认，需重连后重试清理。'
                    finally:conn.close()
                if not warning:owner.unlink(missing_ok=True)
            print(json.dumps({'ready':False,'warning':warning}));sys.exit(0)
        if action!='install':raise ValueError('适配器操作无效。')
        digest=request['sourceHash'];node=request['node'];claude=request['claude']
        if not re.fullmatch('[a-f0-9]{64}',digest):raise ValueError('适配器版本信息无效。')
        for executable in [node,claude]:
            if not pathlib.Path(executable).is_absolute() or not os.access(executable,os.X_OK):raise ValueError('适配器运行环境不完整，请先部署 Claude Code。')
        help_result=subprocess.run([claude,'--help'],capture_output=True,text=True,errors='replace',timeout=20)
        if help_result.returncode or not all(flag in help_result.stdout+help_result.stderr for flag in ['--tools','--strict-mcp-config']):raise ValueError('Claude Code 不支持所需工具限制，请先更新 Claude Code。')
        if marker.exists() and json.loads(marker.read_text()).get('sourceHash')!=digest and (state/'run/daemon.sock').exists():raise ValueError('旧适配器组件仍在使用，请先结束相关会话再更新。')
        library=base/'.local/share/safe-code/codex-bridge'/digest[:16]
        if not library.resolve().is_relative_to(base):raise ValueError('适配器程序目录越界。')
        for name,encoded in request['files'].items():
            rel=pathlib.Path(name)
            if rel.is_absolute() or '..' in rel.parts:raise ValueError('适配器文件名无效。')
            destination=library/rel;data=base64.b64decode(encoded)
            if destination.exists():
                if destination.is_symlink() or destination.read_bytes()!=data:raise ValueError('适配器程序已有不同内容，未覆盖。')
            else:atomic(destination,data.decode('utf-8-sig'))
        wrapper=state/'bin/connect';command=shlex.quote(str(wrapper))
        script='#!/bin/sh\nif [ "${SSH_ORIGINAL_COMMAND:-}" = "ccw-ping" ]; then echo codex-claude-win-ok; exit 0; fi\nunset SSH_CLIENT SSH_CONNECTION SSH_TTY SSH_AUTH_SOCK SSH_ORIGINAL_COMMAND SSH_USER_AUTH\nexport PATH='+shlex.quote(str(pathlib.Path(node).parent)+':'+str(base/'.local/bin')+':/usr/local/bin:/usr/bin:/bin')+'\nexport CODEX_CLAUDE_WIN_HOME='+shlex.quote(str(state))+'\nexec '+shlex.quote(node)+' '+shlex.quote(str(library/'src/vps/connect.mjs'))+'\n'
        atomic(wrapper,script,0o700)
        policy={'claudePath':claude,'allowedNativeTools':['none','web'],'maxBlobCacheBytes':268435456,'detachGraceMs':30000,'maxConcurrentTurns':4}
        policy_file=state/'policy.json'
        if not policy_file.exists():atomic(policy_file,json.dumps(policy))
        else:
            existing=json.loads(policy_file.read_text())
            if existing.get('claudePath')!=claude or set(existing.get('allowedNativeTools',[]))-{'none','web'}:raise ValueError('适配器策略已被修改，未自动覆盖。')
        ssh.mkdir(mode=0o700,exist_ok=True);ssh.chmod(0o700)
        line='restrict,command="'+command.replace('\\','\\\\').replace('"','\\"')+'" '+parts[0]+' '+parts[1]+' '+tag
        matches=[item for item in previous.splitlines() if parts[1] in item.split()]
        if matches and any(item!=line for item in matches):raise ValueError('此公钥已有不同授权，未放宽或覆盖。')
        if not matches:
            if previous and not (state/'authorized-keys-before-first-install').exists():atomic(state/'authorized-keys-before-first-install',previous)
            atomic(auth,previous.rstrip()+'\n'+line+'\n')
        atomic(owner,json.dumps({'body':parts[1],'clientId':client}));atomic(marker,json.dumps({'managedBy':'safe-code','sourceHash':digest}))
        print(json.dumps({'ready':True,'username':request['username'],'connectCommand':command,'warning':None}));sys.exit(0)
if operation=='install_claude':
    import shutil
    directory=base/'.local/share/claude/versions'
    if not directory.resolve().is_relative_to(base):raise ValueError('Claude Code 安装路径指向主目录之外。')
    directory.mkdir(parents=True,exist_ok=True)
    destination=directory/request['release']
    with tempfile.NamedTemporaryFile(dir=directory,delete=False) as f:
        temporary=pathlib.Path(f.name)
        with open(request['source'],'rb') as source:shutil.copyfileobj(source,f)
    try:
        temporary.chmod(0o755);os.replace(temporary,destination)
        target.parent.mkdir(parents=True,exist_ok=True)
        link=target.with_name('.claude-link-'+str(os.getpid()))
        try:link.symlink_to(destination);os.replace(link,target)
        finally:link.unlink(missing_ok=True)
    finally:temporary.unlink(missing_ok=True)
    sys.exit(0)
if operation in ('gateway_origin', 'gateway_key_host_reuse'):
    import hashlib, hmac, re, ssl
    key_id = request['keyId']
    if not isinstance(key_id, str) or not re.fullmatch(r'[a-f0-9]{64}', key_id) or not (target/'keys'/key_id).is_file():
        if operation == 'gateway_key_host_reuse':
            print(json.dumps({'allowed': False}));sys.exit(0)
        raise ValueError('这把 Key 在当前 VPS 上不存在或已撤销。')
    with (target/'cert.pem').open() as cert_file:
        cert = ssl.PEM_cert_to_DER_cert(cert_file.read(65536))
    pin = hashlib.sha256(cert).hexdigest()
    if operation == 'gateway_key_host_reuse':
        supplied_pin = request.get('pin')
        allowed = (isinstance(supplied_pin, str) and re.fullmatch(r'[a-f0-9]{64}', supplied_pin)
                   and hmac.compare_digest(pin, supplied_pin) and not (target/'device-required'/key_id).is_file())
        print(json.dumps({'allowed': bool(allowed)}));sys.exit(0)
    print(json.dumps({'pin':pin}));sys.exit(0)
if operation=='read':
    if not target.is_file():print(json.dumps(''));sys.exit(0)
    with target.open() as f:value=f.read(1048577)
    if len(value)>1048576:raise ValueError('用户配置文件过大。')
    print(json.dumps(value));sys.exit(0)
if operation in ['alias','check_alias']:
    destination=pathlib.Path(request['destination'])
    if target.is_symlink():
        if target.readlink()!=destination:raise ValueError('目标已存在其他符号链接，未覆盖。')
        sys.exit(0)
    if target.exists():
        if not target.is_dir() or any(target.iterdir()):raise ValueError('服务器目录不是空目录，请选择新的或空的目录：'+str(target))
        if operation=='check_alias':sys.exit(0)
        target.rmdir()
    if operation=='check_alias':sys.exit(0)
    target.parent.mkdir(parents=True,exist_ok=True);target.symlink_to(destination,target_is_directory=True);sys.exit(0)
if operation=='remove_alias':
    destination=pathlib.Path(request['destination'])
    if target.is_symlink() and target.readlink()==destination:target.unlink();target.mkdir(mode=0o700)
    sys.exit(0)
if operation in ['remove_exact','write_if_missing','session_environment']:
    if target.is_symlink() or target.exists() and (not target.is_file() or target.stat().st_size>1048576):
        raise ValueError('配置文件不是普通文件或超过大小限制。')
    if operation=='remove_exact':
        if target.is_file():
            if target.read_text()!=request['content']:raise ValueError('输入法自启动文件已被修改，请先检查自定义配置。')
            target.unlink()
        sys.exit(0)
    if operation=='write_if_missing' and target.exists():
        if request.get('requireExact') and target.read_text()!=request['content']:
            raise ValueError('已有其他输入法自启动配置，已保留现有设置。')
        sys.exit(0)
if operation=='session_environment':
    previous=target.read_text() if target.exists() else ''
    environment=request['inputEnvironment']
    # Match the marked block or the contiguous lines written after LANG by earlier versions.
    block='# Safe Code: Fcitx5\n'+environment+'# Safe Code: end Fcitx5\n'
    content=previous.replace(block,'')
    generated_lang=r'\Aexport LANG=[a-z]{2}_[A-Z]{2}\.UTF-8\n'
    content=re.sub('('+generated_lang+')'+re.escape(environment),r'\1',content,count=1)
    locale=request.get('locale')
    if locale:
        locale_line='export LANG='+locale+'\n'
        if re.match(generated_lang,content):content=re.sub(generated_lang,locale_line,content,count=1)
        else:content=locale_line+content
    if request['inputEnabled']:content=(content.rstrip('\n')+'\n' if content else '')+block
    if content==previous:sys.exit(0)
    if target.exists():request['mode']=target.stat().st_mode&0o777
else:content=request['content']
target.parent.mkdir(parents=True,exist_ok=True)
if operation=='append_unique':
    if target.exists() and (not target.is_file() or target.stat().st_size>1048576):raise ValueError('配置文件不是普通文件或超过大小限制。')
    previous=target.read_text() if target.exists() else ''
    if content.strip() in previous.splitlines():sys.exit(0)
    content=previous.rstrip()+'\n'+content.rstrip()+'\n'
with tempfile.NamedTemporaryFile('w',dir=target.parent,prefix='.safe-code-',delete=False) as f:
    f.write(content);temporary=pathlib.Path(f.name)
temporary.chmod(request.get('mode',0o644));os.replace(temporary,target)
if str(relative).startswith('.ssh/'):(base/'.ssh').chmod(0o700)
"""
def user_files(operation,relative,**parameters):
    a=account();entry=pwd.getpwnam(a['username'])
    if entry.pw_uid==0:raise RuntimeError('工作账户不能是 root。')
    request={'operation':operation,'relative':str(relative),**parameters}
    command=['runuser','-u',a['username'],'--','env','-i','HOME='+entry.pw_dir,'PATH=/usr/bin:/bin','LANG=C.UTF-8','python3','-I','-c',USER_FILES]
    try:
        if operation=='mkdir':
            process=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
            try:output,error=process.communicate(json.dumps(request),timeout=10)
            except subprocess.TimeoutExpired:
                try:os.killpg(process.pid,9)
                except ProcessLookupError:pass
                process.communicate();raise
            completed=subprocess.CompletedProcess(command,process.returncode,output,error)
        else:completed=run(command,check=False,stdin=json.dumps(request))
    except subprocess.TimeoutExpired:raise OperationError('timeout','工作用户目录操作超时，请检查服务器连接或挂载状态后重试。')
    if completed.returncode:
        detail=(completed.stderr or completed.stdout or '用户目录操作失败').strip().splitlines()[-1]
        if detail.startswith('ValueError: '):detail=detail[len('ValueError: '):]
        raise RuntimeError(detail)
    return completed

def user_write(relative,content,mode=0o644):user_files('write',relative,content=content,mode=mode)
def user_read(relative):
    try:return json.loads(user_files('read',relative).stdout)
    except Exception:return ''

def secure_root_directory(path,mode):
    path=Path(path)
    for parent in path.parents:
        data=parent.lstat()
        if parent.is_symlink() or data.st_uid!=0 or data.st_mode&0o022:raise RuntimeError('程序管理目录的上级路径权限不安全：'+str(parent))
    if path.exists() or path.is_symlink():
        data=path.lstat()
        if path.is_symlink() or not path.is_dir() or data.st_uid!=0 or data.st_mode&0o022:raise RuntimeError('程序管理目录权限不安全，未继续安装：'+str(path))
    else:path.mkdir(parents=True,mode=mode)
    path.chmod(mode)

def package_installed(name):
    r=run(['dpkg-query','-W','-f=${db:Status-Status}',name],False)
    return r.returncode==0 and r.stdout=='installed'

def package_environment():
    return {**os.environ,'DEBIAN_FRONTEND':'noninteractive','NEEDRESTART_MODE':'l','LC_ALL':'C.UTF-8'}

def package_options():
    return ['apt-get','-o','DPkg::Lock::Timeout=900','-o','Acquire::Retries=3','-o','APT::Update::Error-Mode=any','-o','Dpkg::Options::=--force-confdef','-o','Dpkg::Options::=--force-confold']

def wait_package_manager(timeout=900):
    deadline=time.monotonic()+timeout
    paths=['/var/lib/dpkg/lock-frontend','/var/lib/dpkg/lock','/var/lib/apt/lists/lock','/var/cache/apt/archives/lock']
    while True:
        busy=False
        for path in paths:
            try:
                with open(path,'a') as lock:
                    fcntl.lockf(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    fcntl.lockf(lock,fcntl.LOCK_UN)
            except BlockingIOError:busy=True;break
        if not busy:return
        if time.monotonic()>=deadline:
            raise OperationError('package_lock_wait','系统更新仍在运行，已等待 15 分钟。请等待其完成后重试；不会强行停止更新或删除锁文件。')
        log('系统正在更新，正在等待包管理器完成，请勿关闭服务器…')
        time.sleep(15)

def refresh_package_lists(options,env,force=False):
    sources=Path('/etc/apt/sources.list.d')
    files=[Path('/etc/apt/sources.list'),*sorted(sources.glob('*.list')),*sorted(sources.glob('*.sources'))]
    digest=hashlib.sha256()
    for path in files:
        if path.is_file():
            digest.update(str(path).encode()+b'\0'+path.read_bytes()+b'\0')
    marker=STATE/'apt-index.json'
    fingerprint=digest.hexdigest()
    if marker.is_file() and not force:
        try:saved=json.loads(marker.read_text())
        except (OSError,ValueError):saved={}
        updated=saved.get('updatedAt') if isinstance(saved,dict) else None
        if isinstance(updated,(int,float)) and saved.get('sources')==fingerprint and 0<=time.time()-updated<900:
            log('软件源索引刚刚更新，复用本次部署的索引。')
            return True
    log('正在更新软件源，请稍候…')
    stream(options+['update'],env)
    write(marker,json.dumps({'sources':fingerprint,'updatedAt':time.time()}),0o600)
    return False

def prepare_system():
    marker=STATE/'system-prepared.json'
    if marker.exists():return
    log('安装前准备：先等待系统更新完成，再更新软件源和系统软件包。')
    wait_package_manager()
    env=package_environment();opts=package_options()
    audit=run(['dpkg','--audit'])
    if audit.stdout.strip():
        log('检测到未完成的软件包配置，正在继续完成…')
        stream(['dpkg','--configure','-a'],env)
    refresh_package_lists(opts,env,force=True)
    log('正在下载系统更新，首次安装可能需要较长时间…')
    stream(opts+['upgrade','-y','--with-new-pkgs','--no-remove'],env,report_upgrade=True)
    write(marker,json.dumps({'completedAt':int(time.time())}),0o600)
    log('系统准备完成，继续安装所选组件。')
    if Path('/var/run/reboot-required').exists():log('系统更新提示稍后需要重启；本次不会自动重启服务器。')

def apt(packages):
    missing=[p for p in packages if not package_installed(p)]
    if not missing:log('所需组件已安装，跳过重复下载。');return
    wait_package_manager()
    env=package_environment();opts=package_options()
    reused=refresh_package_lists(opts,env)
    try:stream(opts+['install','-y','--no-install-recommends']+missing,env)
    except OperationError as error:
        if error.code!='package_fetch_failed' or not reused:raise
        # A mirror may have moved a package since a recent index refresh.
        refresh_package_lists(opts,env,force=True)
        stream(opts+['install','-y','--no-install-recommends']+missing,env)

def active(unit):return run(['systemctl','is-active','--quiet',unit],False).returncode==0
def version(path):
    path=Path(path)
    if not path.exists():return ''
    args=[str(path),'--version']
    if str(path).startswith('/home/') and os.geteuid()==0:
        a=read_config()
        if not a or pwd.getpwnam(a['username']).pw_uid==0:return ''
        # 用户可修改的程序绝不能在管理员巡检时以 root 执行。
        args=['runuser','-u',a['username'],'--','env','-i','HOME='+pwd.getpwnam(a['username']).pw_dir,'PATH=/usr/bin:/bin','LANG=C.UTF-8','setpriv','--no-new-privs']+args
    process=subprocess.Popen(['timeout','--kill-after=2s','8s']+args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,start_new_session=True)
    try:
        line=process.stdout.readline(4096).strip()
        try:code=process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid,9);process.wait();return ''
        return line if code==0 else ''
    finally:process.stdout.close()

def read_system_locale():
    for path in [Path('/etc/locale.conf'),Path('/etc/default/locale')]:
        if path.exists():
            match=re.search(r'(?m)^LANG="?([^\s"]+)',path.read_text())
            if match:return match[1]
    return ''

def locale_generated(locale):
    if not locale:return False
    norm=lambda s:re.sub(r'[^a-z0-9]','',s.lower())
    target=norm(locale)
    out=run(['locale','-a'],False).stdout
    return any(norm(line.strip())==target for line in out.splitlines())

def inspect():
    info=os_info();a=read_config() if os.geteuid()==0 else None
    account_ok=bool(a and run(['id',a['username']],False).returncode==0)
    h=Path(pwd.getpwnam(a['username']).pw_dir) if account_ok else Path('/home/workspace')
    desktop_listener=XRDP_CONFIG.is_file() and bool(xrdp_desktop_addresses(xrdp_port_settings(XRDP_CONFIG.read_text())))
    locale_state=STATE/'localization.json'
    system_locale=read_system_locale()
    localized=False
    if locale_state.exists():
        desired=json.loads(locale_state.read_text())
        timezone=run(['timedatectl','show','-p','Timezone','--value'],False).stdout.strip()
        localized=timezone==desired.get('timezone') and system_locale==desired.get('locale','') and locale_generated(desired.get('locale','')) and all(package_installed(p) for p in locale_packages(desired.get('locale',''),desired.get('timezone','')))
    pub=user_read('.ssh/authorized_keys') if account_ok else ''
    pinyin=account_ok and package_installed('fcitx5-pinyin')
    managed_input=account_ok and (user_read(INPUT_AUTOSTART)==INPUT_DESKTOP or owns_pinyin())
    statuses={
      'account':account_ok and bool(a.get('hostname')) and a['hostname']==os.uname().nodename,
      'localization':localized,
      'desktop':package_installed('xfce4-session') and package_installed('xorgxrdp') and desktop_listener and active('xrdp') and active('xrdp-sesman'),
      'chrome':bool(version('/usr/bin/google-chrome-stable')),
      'input':pinyin and (h/INPUT_AUTOSTART).exists(),
      'claude':'Claude Code' in version(h/'.local/bin/claude'),
      'ssh':bool('safe-code-' in pub),
    }
    addresses=[]
    for link in json.loads(run(['ip','-j','-4','address','show'],False).stdout or '[]'):
        for addr in link.get('addr_info',[]):
            if addr.get('scope')=='global':addresses.append(addr['local'])
    mem=int(re.search(r'MemTotal:\s+(\d+)',Path('/proc/meminfo').read_text())[1])*1024
    disk=shutil.disk_usage('/')
    policy=json.loads((STATE/'ip-policy.json').read_text()) if (STATE/'ip-policy.json').exists() else None
    healthy=False
    if policy and shutil.which('nft'):
        import network
        healthy=network.healthy(policy)
    socks=None
    if (STATE/'socks-egress.json').exists():
        import socks_egress
        socks=socks_egress.status()
    os_version=info.get('VERSION_ID','').strip() or ('13' if info.get('VERSION_CODENAME','').strip()=='trixie' else '')
    herdr_ver=version(h/'.local/bin/herdr')
    return {'osId':info.get('ID',''),'osName':info.get('PRETTY_NAME',''),'osVersion':os_version,
      'architecture':os.uname().machine,'memoryBytes':mem,'diskFreeBytes':disk.free,'cpuCount':os.cpu_count(),
      'hostname':os.uname().nodename, 'homeDirectory':str(h), 'isRoot':os.geteuid()==0,'username':a['username'] if account_ok else '', 'statuses':statuses,
      'assignedIps':addresses,'timezone':run(['timedatectl','show','-p','Timezone','--value'],False).stdout.strip(),
      'systemLocale':system_locale, 'ipPolicyHealthy':healthy,
      'claudeVersion':version(h/'.local/bin/claude'),
      'herdrVersion':herdr_ver,'herdrReady':bool(herdr_ver),
      'desktopReady':statuses['desktop'],'desktopScale':read_desktop_scale(),
      'cloudReady':active('safe-code-cloudcli'),'mountReady':package_installed('davfs2'),
      'rebootRequired':Path('/var/run/reboot-required').exists(),'inputManaged':managed_input,'inputPinyinInstalled':pinyin,
      'ipPolicy':policy,'socksEgress':socks,'activeJobs':active_jobs() if os.geteuid()==0 else []}

def resolve_fish():
    return shutil.which('fish') or '/usr/bin/fish'

def ensure_fish():
    apt(['fish'])
    fish_bin=resolve_fish()
    a=read_config()
    if not a:return fish_bin
    entry=pwd.getpwnam(a['username'])
    if Path(fish_bin).exists() and entry.pw_shell!=fish_bin:
        run(['usermod','-s',fish_bin,a['username']])
    locale='en_US.UTF-8'
    if (STATE/'localization.json').exists():
        locale=json.loads((STATE/'localization.json').read_text()).get('locale') or locale
    elif read_system_locale():
        locale=read_system_locale()
    fish_conf=(
        'set -g fish_greeting ""\n'
        'set -gx LANG '+locale+'\n'
        'fish_add_path -g -p "$HOME/.local/bin" /opt/safe-code/node/bin\n'
        'if command -q starship\n'
        '    starship init fish | source\n'
        'end\n'
    )
    user_write('.config/fish/conf.d/safe-code.fish',fish_conf,0o644)
    return fish_bin

def setup_account(options):
    existing=read_config()
    user=options.get('username') or (existing['username'] if existing else 'workspace')
    hostname=options.get('hostname','').strip() or (existing or {}).get('hostname','') or 'safe-'+secrets.token_hex(4)
    password=options.get('password','')
    if not re.fullmatch('[a-z][a-z0-9_-]{1,30}',user):raise RuntimeError('用户名须为 2–31 位小写字母、数字、下划线或短横线。')
    if hostname and not re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?',hostname):raise RuntimeError('机器名称须为 1–63 位字母、数字或短横线。')
    if password and (len(password)<12 or len(password)>256 or any(c in password for c in '\r\n\0')):raise RuntimeError('工作密码须为 12–256 位，不能包含换行或空字符。')
    if existing:
        if run(['id',existing['username']],False).returncode:raise RuntimeError('工作用户记录与系统不一致，请手动检查。')
        if user!=existing['username']:
            # 不移动或覆盖已有账户，创建独立环境，旧项目完整保留。
            uid=pwd.getpwnam(existing['username']).pw_uid
            if run(['pgrep','-u',str(uid),'-x','xfce4-session'],False).returncode==0:
                raise RuntimeError('请先在原工作用户的远程桌面中注销，再更换用户名；现有账户、项目和会话均未修改。')
            if any(os.path.ismount(p) for p in Path('/mnt/safe-code').glob('*/*/*')):
                raise RuntimeError('更换用户名需要先卸载目录；原账户与项目不会被删除。')
        else:
            # 先完成不会修改密码的操作，避免机器名设置失败后密码已悄悄改变。
            run(['hostnamectl','set-hostname',hostname])
            if password:
                run(['chpasswd'],stdin=user+':'+password+'\n')
            try:write(STATE/'account.json',json.dumps({'username':user,'password':password or existing['password'],'hostname':hostname}),0o600)
            except Exception as error:
                if password:raise RuntimeError('工作用户密码已更新，但账户记录保存失败。请使用刚设置的新工作密码；服务器登录账户密码未修改。修复配置目录权限或磁盘空间后，可重新应用账户设置。') from error
                raise
            ensure_fish()
            log('工作账户设置已应用。');return
    if run(['id',user],False).returncode==0:raise RuntimeError('此用户已存在，拒绝覆盖其密码。请选择新工作用户名。')
    if existing and Path('/etc/systemd/system/safe-code-cloudcli.service').exists():
        run(['systemctl','disable','--now','safe-code-cloudcli'])
        log('旧工作用户的 CloudCLI 已停止；可为新用户重新安装。')
    apt(['fish'])
    fish_bin=resolve_fish()
    login_shell=fish_bin if Path(fish_bin).exists() else '/bin/bash'
    password=password or secrets.token_urlsafe(20)
    log('正在创建工作用户并设置机器名称…')
    run(['hostnamectl','set-hostname',hostname])
    run(['useradd','-m','-s',login_shell,user])
    run(['chpasswd'],stdin=user+':'+password+'\n')
    try:write(STATE/'account.json',json.dumps({'username':user,'password':password,'hostname':hostname}),0o600)
    except Exception as error:raise RuntimeError('工作用户已创建并设置密码，但账户记录保存失败。请保留刚设置的工作用户名和密码，通过服务器控制台检查配置目录权限或磁盘空间；服务器登录账户密码未修改。') from error
    user_write('workspace/.keep','')
    ensure_fish()
    if package_installed('xfce4-session'):setup_xsession()
    log('工作账户、机器名称与项目目录已创建（默认启用 fish shell）。')

def list_directories(options):
    a=account();entry=pwd.getpwnam(a['username'])
    # 浏览以普通工作用户身份执行，不泄露管理员专属目录。
    script="""import json,os,pathlib,sys
p=pathlib.Path(sys.argv[1]).resolve(strict=True)
if not p.is_dir():raise ValueError('目录不存在')
items=[]
for child in os.scandir(p):
 try:
  if child.is_dir(follow_symlinks=False) or child.is_symlink():items.append({'name':child.name,'path':str(p/child.name)})
 except OSError:pass
 if len(items)>=300:break
print(json.dumps({'path':str(p),'parent':str(p.parent),'directories':sorted(items,key=lambda x:x['name'].casefold()),'truncated':len(items)>=300}))
"""
    path=options.get('path') or str(Path(entry.pw_dir)/'workspace')
    if not isinstance(path,str) or len(path)>4096 or '\0' in path:raise RuntimeError('目录路径无效。')
    log('以工作用户读取目录：'+path)
    try:
        output=subprocess.run(['runuser','-u',a['username'],'--','env','-i','HOME='+entry.pw_dir,'PATH=/usr/bin:/bin','python3','-I','-c',script,path],capture_output=True,text=True,timeout=8)
    except subprocess.TimeoutExpired:raise RuntimeError('读取目录超时，请检查网络或失效的挂载目录后重试。')
    if output.returncode:
        if 'PermissionError' in output.stderr:raise RuntimeError('工作用户没有读取该目录的权限，请选择其他目录。')
        if 'FileNotFoundError' in output.stderr:raise RuntimeError('目录不存在，请返回上一级或填写其他目录。')
        raise RuntimeError('无法读取该目录，请检查目录状态后重试。')
    log('目录读取完成。')
    return json.loads(output.stdout)

def create_directory(options):
    name=options.get('name','').strip();parent=options.get('path','') or str(home()/'workspace')
    if not name or len(name)>128 or name in ('.','..') or any(c in name for c in '/\\\0\r\n'):raise RuntimeError('文件夹名称须为 1–128 个字符，不能包含路径分隔符或换行。')
    target=Path(parent)/name
    if not Path(parent).is_absolute() or '..' in Path(parent).parts or not target.is_relative_to(home()):raise RuntimeError('请在工作用户主目录内新建文件夹。')
    return json.loads(user_files('mkdir',str(target.relative_to(home()))).stdout)

def locale_packages(locale,timezone=''):
    language=locale.split('_',1)[0]
    if not re.fullmatch('[a-z]{2}',language):raise RuntimeError('系统语言无效。')
    pkgs=['locales','tzdata','fonts-noto-cjk']
    if timezone=='Asia/Seoul':pkgs.append('fonts-nanum')
    return pkgs

def setup_locale(options):
    a=account()
    timezone=options.get('timezone','');locale=options.get('locale','') or 'en_US.UTF-8'
    if not timezone or '..' in timezone or not (Path('/usr/share/zoneinfo')/timezone).is_file():raise RuntimeError('请选择有效的 IANA 时区。')
    if not re.fullmatch('[a-z]{2}_[A-Z]{2}\\.UTF-8',locale):raise RuntimeError('请选择有效的 UTF-8 系统语言。')
    apt(locale_packages(locale,timezone))
    supported=Path('/usr/share/i18n/SUPPORTED').read_text()
    entry=locale+' UTF-8'
    if entry not in supported:raise RuntimeError('Debian 13 不支持此 Locale。')
    gen_path=Path('/etc/locale.gen')
    gen_text=gen_path.read_text() if gen_path.exists() else ''
    if not re.search(r'(?m)^[ \t]*'+re.escape(entry)+r'[ \t]*$',gen_text):
        updated,count=re.subn(r'(?m)^#[ \t]*'+re.escape(entry)+r'[ \t]*$',entry,gen_text,count=1)
        if count==0:updated=gen_text.rstrip()+('\n' if gen_text.strip() else '')+entry+'\n'
        elif not updated.endswith('\n'):updated+='\n'
        write(gen_path,updated)
    log('设置时区：'+timezone);run(['timedatectl','set-timezone',timezone])
    log('生成语言环境：'+locale);stream(['locale-gen']);run(['update-locale','LANG='+locale])
    if Path('/etc/default/locale').exists() and not Path('/etc/default/locale').is_symlink():
        run(['update-locale','--locale-file=/etc/default/locale','LANG='+locale],False)
    write(STATE/'localization.json',json.dumps({'timezone':timezone,'locale':locale}),0o600)
    user_files('append_unique','.profile',content='export LANG='+locale,mode=0o644)
    user_files('append_unique','.bashrc',content='export LANG='+locale,mode=0o644)
    user_files('append_unique','.bashrc',content="alias ll='ls -alF'",mode=0o644)
    ensure_fish()
    if shutil.which('xdg-user-dirs-update'):
        run(['runuser','-u',a['username'],'--','env','-i','HOME='+str(home()),'PATH=/usr/bin:/bin','LANG='+locale,'LC_ALL='+locale,'xdg-user-dirs-update','--force'],False)
    setup_xsession()

def resolve_xfwm4_theme(scale):
    candidates={200:('Default-xhdpi','Default-hdpi','Default'),150:('Default-hdpi','Default-xhdpi','Default')}.get(scale,('Default',))
    themes=Path('/usr/share/themes')
    for name in candidates:
        if name=='Default' or (themes/name).is_dir():
            return name
    return 'Default'

def write_chrome_desktop(scale=None):
    if scale is None:scale=read_desktop_scale()
    if isinstance(scale,bool) or not isinstance(scale,int) or scale not in VALID_DESKTOP_SCALES:
        raise RuntimeError('不支持的桌面缩放比例，仅支持 100、150 或 200。')
    exec_cmd=DESKTOP_SCALE_PROFILES[scale]['chrome_exec']
    # 从当前桌面环境启动，保留 Chrome 沙箱，不使用 --no-sandbox。
    content=(
        '[Desktop Entry]\n'
        'Type=Application\n'
        'Name=Chrome\n'
        'Exec='+exec_cmd+'\n'
        'Icon=google-chrome\n'
        'Terminal=false\n'
    )
    user_write('Desktop/Chrome.desktop',content,0o755)
    sys_desktop=Path('/usr/share/applications/google-chrome.desktop')
    if sys_desktop.is_file():
        factor={100:'',150:' --force-device-scale-factor=1.5',200:' --force-device-scale-factor=2'}[scale]
        updated_lines=[]
        for line in sys_desktop.read_text(errors='replace').splitlines():
            if line.startswith('Exec='):
                cleaned=re.sub(r'\s+--force-device-scale-factor=\S+','',line)
                if factor:
                    cleaned=re.sub(r'^(Exec=\S+)',r'\1'+factor,cleaned,count=1)
                updated_lines.append(cleaned)
            else:
                updated_lines.append(line)
        user_write('.local/share/applications/google-chrome.desktop','\n'.join(updated_lines)+'\n',0o644)

def setup_xsession(scale=None):
    try:account()
    except RuntimeError:return
    locale='en_US.UTF-8'
    if (STATE/'localization.json').exists():
        locale=json.loads((STATE/'localization.json').read_text()).get('locale') or locale
    if not (isinstance(scale,int) and not isinstance(scale,bool) and scale in VALID_DESKTOP_SCALES):
        scale=read_desktop_scale()
    profile=DESKTOP_SCALE_PROFILES[scale]
    user_write(
        '.xsession',
        '#!/bin/sh\n'
        'unset DBUS_SESSION_BUS_ADDRESS SESSION_MANAGER\n'
        '[ -f "$HOME/.Xresources" ] && xrdb -merge "$HOME/.Xresources"\n'
        'exec startxfce4\n',
        0o755,
    )
    rc=(
        'export LANG='+locale+'\n'
        'export QT_AUTO_SCREEN_SCALE_FACTOR=0\n'
        'export QT_SCALE_FACTOR='+profile['qt_scale']+'\n'
        'export XCURSOR_SIZE='+str(profile['cursor_size'])+'\n'
        'export GDK_SCALE='+str(profile['gdk_scale'])+'\n'
    )
    if user_read(INPUT_AUTOSTART)==INPUT_DESKTOP and package_installed('fcitx5-pinyin'):
        rc+='# Safe Code: Fcitx5\n'+INPUT_ENVIRONMENT+'# Safe Code: end Fcitx5\n'
    user_write('.xsessionrc',rc)

def update_input_environment(enabled,locale=None):
    user_files('session_environment','.xsessionrc',inputEnvironment=INPUT_ENVIRONMENT,inputEnabled=enabled,locale=locale)

def _apply_desktop_scale_live(username,profile,theme):
    try:
        entry=pwd.getpwnam(username)
        if entry.pw_uid==0:return False
        pg=run(['pgrep','-u',str(entry.pw_uid),'-x','xfce4-session'],False,timeout=10)
        if pg.returncode!=0:return False
        pids=[line.strip() for line in pg.stdout.splitlines() if line.strip().isdigit()]
        applied=False
        for pid in pids:
            env_path=Path('/proc')/pid/'environ'
            if not env_path.exists():continue
            proc_env={}
            for item in env_path.read_bytes().split(b'\x00'):
                if b'=' in item:
                    k,v=item.split(b'=',1)
                    proc_env[k.decode('utf-8',errors='replace')]=v.decode('utf-8',errors='replace')
            dbus=proc_env.get('DBUS_SESSION_BUS_ADDRESS','').strip()
            if not dbus:continue
            display=proc_env.get('DISPLAY','').strip() or ':10.0'
            base_cmd=[
                'runuser','-u',username,'--','env','-i',
                'HOME='+entry.pw_dir,
                'PATH=/usr/local/bin:/usr/bin:/bin',
                'LANG=C.UTF-8',
                'DISPLAY='+display,
                'DBUS_SESSION_BUS_ADDRESS='+dbus,
            ]
            updates=[
                ('xsettings','/Gdk/WindowScalingFactor','int',str(profile['window_scaling'])),
                ('xsettings','/Xft/DPI','int',str(profile['xft_dpi'])),
                ('xsettings','/Xft/Antialias','int','1'),
                ('xsettings','/Xft/Hinting','int','1'),
                ('xsettings','/Xft/HintStyle','string','hintslight'),
                ('xsettings','/Xft/RGBA','string','rgb'),
                ('xsettings','/Gtk/CursorThemeSize','int',str(profile['cursor_size'])),
                ('xfwm4','/general/theme','string',theme),
            ]
            session_ok=True
            for channel,prop,typ,val in updates:
                r=run(base_cmd+['xfconf-query','-c',channel,'-p',prop,'-n','-t',typ,'-s',val],False,timeout=15)
                if r.returncode!=0:
                    session_ok=False
                    break
            if session_ok:
                r=run(base_cmd+['xrdb','-merge',str(Path(entry.pw_dir)/'.Xresources')],False,timeout=15)
                if r.returncode==0:
                    applied=True
                    try:
                        run(base_cmd+['sh','-c','command -v xfce4-panel >/dev/null 2>&1 && nohup xfce4-panel -r </dev/null >/dev/null 2>&1 &'],False,timeout=10)
                    except Exception:
                        pass
        return applied
    except Exception:
        return False

def apply_desktop_scale(scale,live=True):
    if isinstance(scale,bool) or not isinstance(scale,int) or scale not in VALID_DESKTOP_SCALES:
        raise RuntimeError('不支持的桌面缩放比例，仅支持 100、150 或 200。')
    a=account()
    profile=DESKTOP_SCALE_PROFILES[scale]
    theme=resolve_xfwm4_theme(scale)
    write(STATE/'desktop-scale.json',json.dumps({'scale':scale}),0o600)
    xsettings_path=home()/'.config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml'
    xfwm4_path=home()/'.config/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml'
    existing_xsettings=xsettings_path.read_text(errors='replace') if xsettings_path.exists() else ''
    existing_xfwm4=xfwm4_path.read_text(errors='replace') if xfwm4_path.exists() else ''
    xsettings_xml=_merge_xfconf_xml(existing_xsettings,'xsettings',[
        (('Xft','DPI'),'int',profile['xft_dpi']),
        (('Xft','Antialias'),'int',1),
        (('Xft','Hinting'),'int',1),
        (('Xft','HintStyle'),'string','hintslight'),
        (('Xft','RGBA'),'string','rgb'),
        (('Gtk','CursorThemeSize'),'int',profile['cursor_size']),
        (('Gdk','WindowScalingFactor'),'int',profile['window_scaling']),
    ])
    xfwm4_xml=_merge_xfconf_xml(existing_xfwm4,'xfwm4',[
        (('general','use_compositing'),'bool','false'),
        (('general','theme'),'string',theme),
    ])
    xresources=(
        'Xft.dpi: '+str(profile['xrdb_dpi'])+'\n'
        'Xcursor.size: '+str(profile['cursor_size'])+'\n'
    )
    user_write('.config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml',xsettings_xml)
    user_write('.config/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml',xfwm4_xml)
    user_write('.Xresources',xresources)
    setup_xsession(scale)
    if (home()/'Desktop/Chrome.desktop').exists() or Path('/usr/share/applications/google-chrome.desktop').is_file():
        write_chrome_desktop(scale)
    applied_live=_apply_desktop_scale_live(a['username'],profile,theme) if live else False
    log('已应用远程桌面缩放：'+str(scale)+'%'+( '（已实时刷新当前桌面）' if applied_live else '（重新登录远程桌面后完全生效）'))
    return {'scale':scale,'appliedLive':applied_live,'server':inspect()}

def setup_desktop(options):
    account();apt(['xfce4-session','xfwm4','xfce4-panel','xfdesktop4','xfce4-settings','xfce4-terminal','thunar','dbus-x11','libpam-systemd','ssl-cert','xrdp','xorgxrdp','xauth','x11-utils','x11-xserver-utils','xinput','xdg-user-dirs','fonts-noto-cjk'])
    config=Path('/etc/xrdp/xrdp.ini');text=config.read_text()
    new,count=re.subn(r'(?m)^port=(?:3389|tcp://[^\n]+:3389)\s*$', 'port=tcp://127.0.0.1:3389',text,count=1)
    if count!=1:raise RuntimeError('无法安全识别 xrdp 监听设置，未修改配置。')
    if not (STATE/'backup-xrdp.ini').exists():write(STATE/'backup-xrdp.ini',text,0o600)
    changed=new!=text
    if changed:write(config,new)
    config=Path('/etc/xrdp/sesman.ini');original=config.read_text();text=original
    if not (STATE/'backup-sesman.ini').exists():write(STATE/'backup-sesman.ini',text,0o600)
    for key,value in {'AllowRootLogin':'false','MaxSessions':'1','KillDisconnected':'false','DisconnectedTimeLimit':'0','IdleTimeLimit':'0'}.items():
        text=re.sub(r'(?m)^'+key+r'=.*$',key+'='+value,text)
    if text!=original:
        write(config,text)
        changed=True
    run(['usermod','-aG','ssl-cert','xrdp'])
    requested=(options or {}).get('desktopScale')
    if requested is None:
        requested=(options or {}).get('scale')
    scale=requested if isinstance(requested,int) and not isinstance(requested,bool) and requested in VALID_DESKTOP_SCALES else read_desktop_scale()
    apply_desktop_scale(scale,live=False)
    run(['systemctl','enable','xrdp']);run(['systemctl','start','xrdp-sesman'])
    if changed or not healthy_private_desktop_listener():
        run(['systemctl','restart','xrdp'])
    require_desktop_services()
    log('XFCE 与 xrdp 已就绪。RDP 仅监听回环地址，通过 SSH 连接。')

RDP_PORT=3389
RDP_LOOPBACK='tcp://127.0.0.1:3389'
RDP_PUBLIC_MARKER='; Safe Code public RDP\n'

XRDP_CONFIG=Path('/etc/xrdp/xrdp.ini')

def healthy_private_desktop_listener():
    if not active('xrdp'):
        return False
    try:
        sockets=run(['ss','-Hltnp',f'sport = :{RDP_PORT}'],timeout=5).stdout.splitlines()
        if len(sockets)!=1:
            return False
        fields=sockets[0].split()
        if len(fields)<6 or fields[3]!=f'127.0.0.1:{RDP_PORT}' or '("xrdp",' not in fields[5]:
            return False
        desktop_tls_fingerprint('127.0.0.1')
        return True
    except (OSError,RuntimeError,subprocess.TimeoutExpired):
        return False

def xrdp_global_section(text):
    return re.search(r'(?ims)^\[Globals\][ \t]*\n(.*?)(?=^\[|\Z)',text)

def xrdp_port_settings(text):
    section=xrdp_global_section(text)
    if not section:
        return set()
    values=re.findall(r'(?mi)^\s*port[ \t]*=[ \t]*([^\n;#]+)',section[1])
    return set(re.split(r'[,\s]+',values[0].strip())) if len(values)==1 else set()

def xrdp_desktop_addresses(ports):
    addresses=set()
    for port in ports:
        if port==str(RDP_PORT):
            addresses.add('0.0.0.0')
            continue
        match=re.fullmatch(r'tcp://([0-9.]+):'+str(RDP_PORT),port)
        if match:
            try:addresses.add(str(ipaddress.IPv4Address(match[1])))
            except ValueError:continue
    return addresses

def public_desktop_address(host, observed_egress):
    import network
    assigned={ipaddress.IPv4Address(address) for address in network.assigned()}
    public={address for address in assigned if address.is_global}
    try:
        candidates={ipaddress.IPv4Address(entry[4][0])
                    for entry in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)}
    except socket.gaierror:
        candidates=set()
    matches=public & candidates
    if len(matches)==1:
        address=str(next(iter(matches)))
        return address,address
    if len(public)==1:
        address=str(next(iter(public)))
        return address,address
    if not public and observed_egress:
        # For a NAT host, use its SSH public address only when the server also observes it.
        egress=ipaddress.IPv4Address(observed_egress)
        if egress.is_global and egress in candidates:
            routes=json.loads(run(['ip','-j','-4','route','get',str(egress)],timeout=5).stdout)
            if routes and routes[0].get('prefsrc'):
                source=ipaddress.IPv4Address(routes[0]['prefsrc'])
                if source in assigned:
                    return str(egress),str(source)
    raise RuntimeError('无法确认服务器的公网 IPv4。请用服务器的公网 SSH 地址连接后重试。')

def public_desktop_config(text, listen):
    section=xrdp_global_section(text)
    if not section:
        raise RuntimeError('无法识别 xrdp 的全局配置。')
    settings=section[1]
    port_lines=list(re.finditer(r'(?m)^(?P<marker>; Safe Code public RDP\n)?port=(?P<value>[^\n]+)$',settings))
    if len(port_lines)!=1:
        raise RuntimeError('无法识别 xrdp 的监听设置。')
    port=port_lines[0]
    private_port=port['value'].strip()==RDP_LOOPBACK
    managed_port=port['marker'] and re.fullmatch(r'tcp://127\.0\.0\.1:3389 tcp://[0-9.]+:3389',port['value'])
    if not private_port and not managed_port:
        raise RuntimeError('xrdp 已使用自定义监听配置，请由管理员确认端口。')
    previous=port['value'].split()[-1].removeprefix('tcp://').removesuffix(':3389') if managed_port else None
    settings=settings[:port.start()]+f'{RDP_PUBLIC_MARKER}port={RDP_LOOPBACK} tcp://{listen}:{RDP_PORT}'+settings[port.end():]
    settings,count=re.subn(r'(?mi)^security_layer=[^\n]+$', 'security_layer=tls', settings)
    if count!=1:
        raise RuntimeError('无法识别 xrdp 的 TLS 配置。')
    return text[:section.start(1)]+settings+text[section.end(1):],previous

def desktop_tls_fingerprint(address):
    def read_exact(stream, size):
        result=b''
        while len(result)<size:
            part=stream.recv(size-len(result))
            if not part:
                raise OSError('RDP 握手提前结束。')
            result+=part
        return result
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname=False
    context.verify_mode=ssl.CERT_NONE
    with socket.create_connection((address,RDP_PORT), timeout=4) as connection:
        connection.sendall(bytes.fromhex('030000130ee000000000000100080001000000'))
        header=read_exact(connection,11)
        negotiation=read_exact(connection,8) if header[:4]==bytes.fromhex('03000013') else b''
        if header[5]!=0xd0 or negotiation[:1]!=b'\x02' or negotiation[2:]!=bytes.fromhex('080001000000'):
            raise OSError('xrdp 未协商 TLS。')
        with context.wrap_socket(connection) as tls:
            return hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()

def public_desktop_fingerprint(listen, *, loopback_fallback=False, restarting=False):
    try:
        attempts=5 if restarting else 1
        for attempt in range(attempts):
            try:
                return desktop_tls_fingerprint(listen)
            except ConnectionRefusedError:
                if attempt+1<attempts:
                    time.sleep(.5)
                    continue
                if loopback_fallback and listen!='127.0.0.1':
                    return desktop_tls_fingerprint('127.0.0.1')
                raise
    except ConnectionRefusedError as error:
        raise OperationError('rdp_listener_unreachable',
                             '服务器拒绝了远程桌面连接。请检查 xrdp 是否在服务器上监听 TCP 3389。') from error
    except TimeoutError as error:
        raise OperationError('rdp_probe_timeout', '检查服务器上的远程桌面时超时，请检查 xrdp 的监听和 TLS 设置。') from error
    except OSError as error:
        raise OperationError('rdp_tls_check_failed', '无法校验服务器上的远程桌面证书，请检查 xrdp 的监听和 TLS 设置。') from error

def public_desktop_endpoint(public, credentials):
    username=credentials.get('username','')
    if not isinstance(username,str) or any(char in username for char in '\r\n\0'):
        raise RuntimeError('工作用户记录中的用户名无效。')
    return {'ip':public,'port':RDP_PORT,'username':username}

def read_public_desktop_credentials(options):
    public,_=public_desktop_address(options.get('host',''),options.get('observedEgress',''))
    credentials=read_config() or {}
    return {**public_desktop_endpoint(public,credentials),'password':credentials.get('password') or None}

def require_desktop_services():
    if not active('xrdp'):
        raise RuntimeError('请先安装虚拟桌面并启动 xrdp。')
    if not active('xrdp-sesman'):
        raise RuntimeError('远程桌面会话服务 xrdp-sesman 未运行，无法登录桌面。请在服务器上检查该服务。')

def read_public_desktop(options):
    require_desktop_services()
    config=XRDP_CONFIG.read_text()
    ports=xrdp_port_settings(config)
    if ports=={RDP_LOOPBACK}:
        return None
    addresses=xrdp_desktop_addresses(ports)
    if not addresses:
        raise RuntimeError('无法识别 xrdp 的 IPv4 监听设置。')
    public,listen=public_desktop_address(options.get('host',''),options.get('observedEgress',''))
    if listen in addresses or '0.0.0.0' in addresses:
        # Probe the local address corresponding to the external route, even on NAT hosts.
        fingerprint=public_desktop_fingerprint(listen,loopback_fallback=bool(addresses & {'127.0.0.1','0.0.0.0'}))
        return {**public_desktop_endpoint(public,read_config() or {}),'certificateFingerprint':fingerprint}
    # Only our own previously configured listeners may be rebound automatically.
    public_desktop_config(config,listen)
    return None

def prepare_public_desktop(options):
    endpoint=read_public_desktop(options)
    if endpoint is not None:
        return endpoint
    secure_root_directory(STATE,0o700)
    with (STATE/'install.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise OperationError('deployment_busy','另一个部署正在运行，请等待完成。')
        endpoint=read_public_desktop(options)
        return endpoint if endpoint is not None else setup_public_desktop(options)

def setup_public_desktop(options):
    credentials=account()
    require_desktop_services()
    sesman=Path('/etc/xrdp/sesman.ini').read_text()
    if not re.search(r'(?mi)^AllowRootLogin[ \t]*=[ \t]*false[ \t]*$',sesman):
        raise RuntimeError('请先在 xrdp 中禁止 root 登录。')
    public,listen=public_desktop_address(options.get('host',''),options.get('observedEgress',''))
    path=XRDP_CONFIG
    original=path.read_text()
    updated,previous=public_desktop_config(original,listen)
    mode=path.stat().st_mode & 0o777
    try:
        if updated!=original:
            backup=STATE/'backup-xrdp-public.ini'
            if not backup.exists():
                write(backup,original,0o600)
            write(path,updated,mode)
            run(['systemctl','restart','xrdp'],timeout=20)
        fingerprint=public_desktop_fingerprint(listen,restarting=updated!=original)
        if shutil.which('ufw'):
            status=run(['ufw','status'],env={**os.environ,'LC_ALL':'C'},timeout=8).stdout
            if status.startswith('Status: active'):
                rule=['proto','tcp','to',listen,'port',str(RDP_PORT),'comment','Safe Code public RDP']
                run(['ufw','allow',*rule],timeout=10)
                if previous and previous!=listen and any(
                    row.startswith(f'{previous} {RDP_PORT}/tcp ') and '# Safe Code public RDP' in row
                    for row in status.splitlines()
                ):
                    run(['ufw','--force','delete','allow','proto','tcp','to',previous,'port',str(RDP_PORT)],False,timeout=10)
    except Exception:
        if updated!=original:
            write(path,original,mode)
            run(['systemctl','restart','xrdp'],False,timeout=20)
        raise
    return {**public_desktop_endpoint(public,credentials),'certificateFingerprint':fingerprint}

def setup_chrome(options):
    account()
    if os.uname().machine!='x86_64':raise RuntimeError('Google Chrome 当前仅支持本安装器的 x86_64 Debian 13。')
    apt(['curl','ca-certificates','gnupg'])
    key=run(['curl','-fsSL','--retry','3','https://dl.google.com/linux/linux_signing_key.pub']).stdout
    with tempfile.TemporaryDirectory(prefix='safe-code-google-') as temporary:
        output=Path(temporary)/'google-key.gpg'
        run(['gpg','--batch','--yes','--dearmor','--output',str(output)],stdin=key)
        keybytes=output.read_bytes()
    Path('/etc/apt/keyrings').mkdir(exist_ok=True)
    target=Path('/etc/apt/keyrings/safe-code-google.gpg');target.write_bytes(keybytes);target.chmod(0o644)
    write('/etc/default/google-chrome','repo_add_once="false"\nrepo_reenable_on_distupgrade="false"\n')
    Path('/etc/apt/sources.list.d/google-chrome.list').unlink(missing_ok=True)
    write('/etc/apt/sources.list.d/safe-code-google.sources','Types: deb\nURIs: https://dl.google.com/linux/chrome/deb/\nSuites: stable\nComponents: main\nArchitectures: amd64\nSigned-By: /etc/apt/keyrings/safe-code-google.gpg\n')
    apt(['google-chrome-stable'])
    Path('/etc/apt/sources.list.d/google-chrome.list').unlink(missing_ok=True)
    write_chrome_desktop(read_desktop_scale())
    log(version('/usr/bin/google-chrome-stable'))

def pinyin_owner():
    entry=pwd.getpwnam(account()['username'])
    return {'username':entry.pw_name,'uid':entry.pw_uid}

def owns_pinyin():
    marker=STATE/'input-pinyin-owner.json'
    return marker.is_file() and json.loads(marker.read_text())==pinyin_owner()

def setup_input(options):
    account()
    existing=user_read(INPUT_AUTOSTART)
    if existing and existing!=INPUT_DESKTOP:
        raise RuntimeError('已有其他输入法自启动配置，已保留现有设置。')
    marker=STATE/'input-pinyin-owner.json'
    if not marker.exists() and not package_installed('fcitx5-pinyin'):
        write(marker,json.dumps(pinyin_owner()),0o600)
    apt(INPUT_PACKAGES+['fonts-noto-cjk'])
    user_files('write_if_missing','.config/fcitx5/profile',content=INPUT_PROFILE)
    user_files('write_if_missing',INPUT_AUTOSTART,content=INPUT_DESKTOP,requireExact=True)
    update_input_environment(True)
    log('拼音与中文字体已就绪，重新登录桌面后生效。')

def ensure_herdr():
    a=account();h=home()
    fish_bin=ensure_fish()
    herdr_bin=h/'.local/bin/herdr'
    ver=version(herdr_bin)
    if not ver:
        apt(['curl','ca-certificates'])
        installer=Path('/opt/safe-code/install-herdr.sh')
        r=run(['curl','-fsSL','--retry','3','https://herdr.dev/install.sh'],False)
        if r.returncode==0 and r.stdout.strip():
            write(installer,r.stdout,0o755)
            log('为工作用户安装 Herdr 持久终端工作台。')
            stream(['runuser','-u',a['username'],'--','env','-i','HOME='+str(h),'PATH='+str(h/'.local/bin')+':/usr/local/bin:/usr/bin:/bin','LANG=C.UTF-8','sh',str(installer)])
            ver=version(herdr_bin)
    path_line='export PATH="$HOME/.local/bin:/opt/safe-code/node/bin:$PATH"'
    user_files('append_unique','.profile',content=path_line,mode=0o644)
    user_files('append_unique','.bashrc',content=path_line,mode=0o644)
    if ver:
        existing_cfg=user_read('.config/herdr/config.toml')
        if not existing_cfg:
            user_write('.config/herdr/config.toml','onboarding = false\n\n[terminal]\ndefault_shell = "'+fish_bin+'"\nshell_mode = "login"\nnew_cwd = "~/workspace"\n',0o644)
        elif 'default_shell' not in existing_cfg:
            if '[terminal]' in existing_cfg:
                updated_cfg=existing_cfg.replace('[terminal]','[terminal]\ndefault_shell = "'+fish_bin+'"',1)
            else:
                updated_cfg=existing_cfg.rstrip()+'\n\n[terminal]\ndefault_shell = "'+fish_bin+'"\n'
            user_write('.config/herdr/config.toml',updated_cfg,0o644)
        run(['runuser','-u',a['username'],'--','env','-i','HOME='+str(h),'PATH='+str(h/'.local/bin')+':/usr/local/bin:/usr/bin:/bin','LANG=C.UTF-8',str(herdr_bin),'--session','safe-code','server','reload-config'],False)
        if (h/'.local/bin/claude').exists():
            run(['runuser','-u',a['username'],'--','env','-i','HOME='+str(h),'PATH='+str(h/'.local/bin')+':/usr/local/bin:/usr/bin:/bin','LANG=C.UTF-8',str(herdr_bin),'integration','install','claude'],False)
        log('Herdr 已就绪：'+ver)
    return ver

def remove_input(options):
    owner=pinyin_owner()
    # Remove exactly the legacy or current Safe Code entry while preserving the user's profile.
    user_files('remove_exact',INPUT_AUTOSTART,content=INPUT_DESKTOP)
    update_input_environment(False)
    if owns_pinyin():
        shared=any((Path(entry.pw_dir)/'.config/fcitx5').exists() or (Path(entry.pw_dir)/INPUT_AUTOSTART).exists()
                   for entry in pwd.getpwall() if entry.pw_uid!=owner['uid'] and entry.pw_dir.startswith(('/home/','/root')))
        if package_installed('fcitx5-pinyin') and not shared:
            wait_package_manager()
            # dpkg checks dependencies and cannot remove any other package in this invocation.
            removed=run(['dpkg','--remove','fcitx5-pinyin'],False,env=package_environment())
            if removed.returncode:log('系统中仍保留拼音包，可能有其他软件依赖或包管理器正忙。')
        (STATE/'input-pinyin-owner.json').unlink(missing_ok=True)
    if package_installed('fcitx5-pinyin'):log('系统中的拼音包已保留，仅卸载当前工作用户的 Safe Code 输入法设置。')
    log('工作用户的中文输入法配置已卸载，重新登录桌面后生效。')
def file_sha256(file):
    digest=hashlib.sha256()
    for block in iter(lambda:file.read(1024*1024),b''):digest.update(block)
    return digest.hexdigest()

def download_claude(target):
    import platform,socket,urllib.request,urllib.error
    target_platform={'x86_64':'linux-x64','aarch64':'linux-arm64'}.get(platform.machine())
    if not target_platform:raise RuntimeError('Claude Code 当前仅支持 x86_64 或 ARM64 Debian 13。')

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            return None

    opener=urllib.request.build_opener(NoRedirect())
    base='https://downloads.claude.ai/claude-code-releases'
    def fetch(path):return opener.open(base+path,timeout=45)
    try:
        log('正在通过 VPS 网络获取 Claude Code 官方版本和校验信息…')
        with fetch('/stable') as response:release=response.read(129).decode('ascii',errors='replace').strip()
        if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',release):raise RuntimeError('Claude Code 官方版本信息无效。')
        with fetch('/'+release+'/manifest.json') as response:manifest_bytes=response.read(1024*1024+1)
        try:
            if len(manifest_bytes)>1024*1024:raise ValueError('manifest size')
            digest=json.loads(manifest_bytes)['platforms'][target_platform]['checksum']
        except (ValueError,KeyError,TypeError) as error:
            raise RuntimeError('Claude Code 官方校验信息无效。') from error
        if not isinstance(digest,str) or not re.fullmatch('[a-fA-F0-9]{64}',digest):raise RuntimeError('Claude Code 官方校验信息无效。')
        received=0;progress=time.monotonic();started=progress
        with fetch('/'+release+'/'+target_platform+'/claude') as response, target.open('xb') as output:
            target.chmod(0o600)
            while True:
                block=response.read(1024*1024)
                if not block:break
                received+=len(block)
                if received>1024**3:raise RuntimeError('Claude Code 下载文件异常过大，已停止安装。')
                if time.monotonic()-started>600:raise TimeoutError('下载超时')
                output.write(block)
                if time.monotonic()-progress>=10:
                    log('VPS 正在下载 Claude Code：已接收 '+str(received//1024//1024)+' MB…');progress=time.monotonic()
        with target.open('rb') as source:
            if file_sha256(source)!=digest.lower():raise RuntimeError('Claude Code 下载文件校验失败，未执行安装。')
        log('VPS 下载完成，官方 Claude Code 文件校验通过。')
        return release
    except Exception as error:
        target.unlink(missing_ok=True)
        if isinstance(error,(TimeoutError,socket.timeout)):raise OperationError('timeout','VPS 下载 Claude Code 官方文件超时。') from error
        if isinstance(error,urllib.error.URLError):
            dns=isinstance(error.reason,socket.gaierror)
            raise OperationError('dns_failure' if dns else 'package_fetch_failed','VPS 无法连接 Claude Code 官方下载服务'+('：DNS 域名解析失败。' if dns else '。')) from error
        raise

def setup_claude(options):
    account();apt(['curl','ca-certificates','git','tmux'])
    with tempfile.TemporaryDirectory(prefix='claude-install-',dir='/opt/safe-code') as directory:
        source=Path(directory)/'claude'
        release=download_claude(source)
        # The verified file can be read, but cannot be replaced by the work user.
        source.chmod(0o444);Path(directory).chmod(0o755)
        log('正在为普通工作用户安装已校验的 Claude Code…')
        user_files('install_claude','.local/bin/claude',source=str(source),release=release)
    value=version(home()/'.local/bin/claude')
    if not value:raise RuntimeError('Claude Code 安装后未找到有效程序。')
    user_files('append_unique','.profile',content='export PATH="$HOME/.local/bin:$PATH"',mode=0o644)
    ensure_herdr()
    log(value+'；请由本人完成 Claude 账号授权。')

def setup_ssh(options):
    account();public=options.get('publicKey','').strip()
    if not re.fullmatch(r'(ssh-rsa|ssh-ed25519|ecdsa-sha2-nistp256) [A-Za-z0-9+/=]+ safe-code-[A-Za-z0-9_-]+',public):raise RuntimeError('客户端 SSH 公钥格式无效。')
    user_files('append_unique','.ssh/authorized_keys',content=public,mode=0o600)
    ensure_herdr()
    terminal_script=(
        '#!/bin/sh\n'
        'export PATH="$HOME/.local/bin:/opt/safe-code/node/bin:$PATH"\n'
        '[ -x /usr/bin/fish ] && export SHELL=/usr/bin/fish\n'
        'cd "$HOME/workspace"\n'
        'if [ -x "$HOME/.local/bin/herdr" ]; then\n'
        '  exec "$HOME/.local/bin/herdr" --session safe-code\n'
        'fi\n'
        'exec tmux new-session -A -s safe-code\n'
    )
    user_write('.local/bin/safe-code-terminal',terminal_script,0o755)
    log('工作用户公钥已授权，原 SSH 配置及管理入口保持。')

def install_mount(options):apt(['davfs2','fuse3','iproute2']);log('目录挂载组件已安装。')

def setup_git_identity():
    a=account();entry=pwd.getpwnam(a['username'])
    if entry.pw_uid==0:raise RuntimeError('Git 身份必须配置在普通工作用户下。')
    if not shutil.which('git'):raise RuntimeError('尚未安装 Git，请先安装 Claude Code 或重新安装 CloudCLI。')
    command=['runuser','-u',a['username'],'--','env','-i','HOME='+entry.pw_dir,'PATH=/usr/bin:/bin','LANG=C.UTF-8','git','config','--global']
    identity={}
    for key,default in [('user.name',a['username']),('user.email',a['username']+'@safe-code.invalid')]:
        existing=run(command+['--get',key],check=False)
        if existing.returncode not in (0,1):raise RuntimeError('无法读取工作用户的 Git 配置，请检查文件权限。')
        value=existing.stdout.strip()
        if not value:
            run(command+[key,default]);value=default
            log('已补全本地 Git 默认身份，可在 CloudCLI 设置中修改。')
        identity[key]=value
    return identity

def setup_cloud_onboarding(options):
    identity=setup_git_identity()
    report=json.loads(user_files('cloud_onboarding','.local/state/safe-code-cloud/auth.db',gitName=identity['user.name'],gitEmail=identity['user.email']).stdout)
    log('CloudCLI 首次设置已完成，保留现有账号与 Git 身份；可直接进入主界面。')
    sync_cloud_mount_projects()
    return report

def wait_for_cloudcli_start(port=3001):
    deadline=time.monotonic()+30
    while time.monotonic()<deadline:
        with contextlib.closing(HTTPConnection('127.0.0.1',port,timeout=2)) as connection:
            try:
                connection.request('GET','/api/auth/status')
                with connection.getresponse() as response:
                    if response.status==200 and type(json.loads(response.read(16384)).get('needsSetup')) is bool:
                        return
            except (OSError,HTTPException,ValueError,AttributeError):
                pass
        if not active('safe-code-cloudcli'):
            raise RuntimeError('CloudCLI 启动失败，请检查专属服务日志。')
        time.sleep(.5)
    raise RuntimeError('CloudCLI 已启动，但本机授权接口未就绪。请检查 CloudCLI 服务日志后重试。')


def setup_cloud(options):
    secure_root_directory('/mnt/safe-code',0o755)
    a=account();apt(['curl','xz-utils','ca-certificates','git'])
    setup_git_identity()
    # Node 独立放置，避免覆盖用户已有运行时。
    node_root=Path('/opt/safe-code/node')
    if not (node_root/'bin/node').exists():
        index=json.loads(run(['curl','-fsSL','https://nodejs.org/dist/index.json']).stdout)
        release=next(x for x in index if x['version'].startswith('v22.') and x.get('lts'))
        v=release['version'];name='node-'+v+'-linux-x64.tar.xz';url='https://nodejs.org/dist/'+v+'/'
        sums=run(['curl','-fsSL',url+'SHASUMS256.txt']).stdout
        expected=next(line.split()[0] for line in sums.splitlines() if line.split()[-1]==name)
        archive=Path('/opt/safe-code')/name
        stream(['curl','-fL','--retry','3',url+name,'-o',str(archive)])
        if hashlib.sha256(archive.read_bytes()).hexdigest()!=expected:raise RuntimeError('Node 下载校验失败。')
        run(['tar','-xJf',str(archive),'-C','/opt/safe-code']);os.rename('/opt/safe-code/'+name[:-7],node_root)
    app=Path('/opt/safe-code/cloudcli');app.mkdir(exist_ok=True)
    env={**os.environ,'PATH':str(node_root/'bin')+':'+os.environ['PATH'],'SHARP_IGNORE_GLOBAL_LIBVIPS':'1'}
    stream([str(node_root/'bin/npm'),'install','--prefix',str(app),'--omit=optional','--no-audit','--no-fund','@cloudcli-ai/cloudcli@1.37.7'],env)
    # 补全终端搜索所需的平台程序，仍使用官方 npm registry。
    stream([str(node_root/'bin/npm'),'install','--prefix',str(app),'--no-audit','--no-fund','@vscode/ripgrep-linux-x64'],env)
    cli=app/'node_modules/@cloudcli-ai/cloudcli/dist-server/server/index.js'
    if not cli.exists():raise RuntimeError('CloudCLI 缺少服务入口，未创建服务。')
    user_write('.local/state/safe-code-cloud/.keep','')
    unit='''[Unit]\nDescription=Safe Code CloudCLI\nAfter=network-online.target\n[Service]\nType=simple\nUser={user}\nWorkingDirectory={home}\nEnvironment=HOME={home}\nEnvironment=HOST=127.0.0.1\nEnvironment=SERVER_PORT=3001\nEnvironment=DATABASE_PATH={home}/.local/state/safe-code-cloud/auth.db\nEnvironment=NODE_ENV=production\nEnvironment=NODE_OPTIONS=--max-old-space-size=384\nEnvironment=CLAUDE_CLI_PATH={home}/.local/bin/claude\nEnvironment=PATH={node}/bin:{home}/.local/bin:/usr/local/bin:/usr/bin:/bin\nExecStart={node}/bin/node {cli}\nRestart=on-failure\nNoNewPrivileges=true\nPrivateTmp=true\nProtectSystem=strict\nProtectHome=read-only\nReadWritePaths={home} /mnt/safe-code\nMemoryMax=1G\n[Install]\nWantedBy=multi-user.target\n'''.format(user=a['username'],home=home(),node=node_root,cli=cli)
    path=Path('/etc/systemd/system/safe-code-cloudcli.service');changed=not path.exists() or path.read_text()!=unit
    write(path,unit)
    run(['systemctl','daemon-reload']);run(['systemctl','enable','--now','safe-code-cloudcli'])
    if changed:run(['systemctl','restart','safe-code-cloudcli'])
    wait_for_cloudcli_start()
    setup_cloud_onboarding(options)
    log('CloudCLI 已就绪。首次创建网页账户后可直接进入主界面，Claude 账号授权由本人完成。')

def setup_cloud_public(options):
    require_debian_13()
    service_path=Path('/etc/systemd/system/safe-code-cloudcli.service')
    if not service_path.exists() or not active('safe-code-cloudcli'):
        log('正在准备 CloudCLI 基础服务…')
        setup_cloud(options)
    log('正在配置 CloudCLI 允许公网访问 (0.0.0.0:3001)…')
    content=service_path.read_text()
    if 'Environment=HOST=127.0.0.1' in content:
        content=content.replace('Environment=HOST=127.0.0.1','Environment=HOST=0.0.0.0')
        write(service_path,content)
        run(['systemctl','daemon-reload'])
        log('正在重启 CloudCLI 服务以应用配置…')
        run(['systemctl','restart','safe-code-cloudcli'])
        time.sleep(3)
    elif not active('safe-code-cloudcli'):
        run(['systemctl','restart','safe-code-cloudcli'])
        time.sleep(3)
    if not active('safe-code-cloudcli'):
        raise RuntimeError('CloudCLI 启动失败，请检查专属服务日志。')
    log('正在检查防火墙配置…')
    if shutil.which('ufw'):
        try:
            status=run(['ufw','status'],False).stdout
            if 'Status: active' in status:
                run(['ufw','allow','3001/tcp'],False)
                log('已在 UFW 防火墙放行 TCP 3001 端口。')
        except Exception:
            pass
    log('正在获取公网访问地址…')
    ip=(options or {}).get('host') or (options or {}).get('ip')
    if not ip or ip in ['127.0.0.1','localhost']:
        try:
            ip=probe_egress_ip()
        except Exception:
            pass
    if not ip:
        for link in json.loads(run(['ip','-j','-4','address','show'],False).stdout or '[]'):
            for addr in link.get('addr_info',[]):
                if addr.get('scope')=='global':
                    ip=addr['local']
                    break
            if ip:break
    url=f'http://{ip}:3001'
    log(f'CloudCLI 已成功开放公网访问：{url}')
    log('提示：请确保网页密码安全。')
    return {'url':url,'ip':ip,'port':3001,'cloudReady':True}

# A small companion to the installed CloudCLI frontend. Reuse its normal refresh
# event instead of reloading the page or fabricating a session. Only /ws is used;
# terminal sockets and streamed model messages are left alone.
CLOUD_MOUNT_REFRESH = r"""(() => {
  if (window.__safeCodeMountRefresh) return;
  window.__safeCodeMountRefresh = true;
  const sockets = new Set(), NativeWebSocket = window.WebSocket;
  window.WebSocket = new Proxy(NativeWebSocket, {
    construct(Target, args) {
      const socket = new Target(...args);
      if (new URL(args[0], location.href).pathname === '/ws') {
        sockets.add(socket);
        socket.addEventListener('close', () => sockets.delete(socket), {once:true});
      }
      return socket;
    }
  });
  let revision, checking = false;
  async function check() {
    if (checking || document.hidden) return;
    checking = true;
    try {
      const response = await fetch('/safe-code-mount-revision.json', {cache:'no-store'});
      if (!response.ok) return;
      const value = await response.json();
      if (typeof value.revision !== 'string') return;
      if (revision !== value.revision) {
        let delivered = false;
        for (const socket of sockets) {
          if (socket.readyState !== NativeWebSocket.OPEN) continue;
          socket.dispatchEvent(new MessageEvent('message', {data:JSON.stringify({kind:'websocket_reconnected'})}));
          delivered = true;
        }
        if (!delivered) return;
      }
      revision = value.revision;
    } catch {} finally { checking = false; }
  }
  setInterval(check, 3000);
  document.addEventListener('visibilitychange', check);
  check();
})();
"""

def cloud_project_targets():
    """Read mountinfo and trusted records without traversing a disconnected FUSE."""
    mounted={line.split()[4] for line in Path('/proc/self/mountinfo').read_text().splitlines()}
    managed=Path('/mnt/safe-code')/account()['username'];projects={}
    for record in STATE.glob('mount-*.json'):
        if not re.fullmatch(r'mount-[a-f0-9]{20}\.json',record.name):continue
        data=json.loads(record.read_text())
        for alias,path in zip(data.get('aliases',[]),data.get('paths',[])):
            # Records belonging to a different work user are never registered.
            if path not in mounted or '..' in Path(path).parts or not Path(path).is_relative_to(managed):continue
            alias=Path(alias)
            if not alias.is_absolute() or '..' in alias.parts or not alias.is_relative_to(home()) or alias==home():continue
            projects[path]={'path':path,'name':alias.name}
    return list(projects.values())

def sync_cloud_mount_projects():
    """Best effort: project discovery must never tear down a working file bridge."""
    app=Path('/opt/safe-code/cloudcli/node_modules/@cloudcli-ai/cloudcli')
    if not app.exists():return None
    try:
        # Scope the integration to the API/event format shipped by our installer.
        if not (app/'dist-server/server/modules/database/repositories/projects.db.js').is_file():raise RuntimeError('CloudCLI 版本暂不支持项目联动，请更新后重新打开。')
        index=app/'dist/index.html'
        if index.is_symlink() or not index.is_file():raise RuntimeError('CloudCLI 网页入口异常，未修改网页。')
        report=json.loads(user_files('cloud_projects','.local/state/safe-code-cloud/auth.db',projects=cloud_project_targets()).stdout)
        if not report['ready']:return None
        script=app/'dist/safe-code-mounts.js';revision=app/'dist/safe-code-mount-revision.json'
        # These assets contain no paths, account data or authentication tokens.
        write(script,CLOUD_MOUNT_REFRESH)
        html=index.read_text();tag='<script src="/safe-code-mounts.js" data-safe-code-mounts></script>'
        if 'data-safe-code-mounts' not in html:
            if '<head>' not in html:raise RuntimeError('CloudCLI 网页入口不兼容，未修改网页。')
            backup=index.with_name('index.before-safe-code-mounts.html')
            if not backup.exists():write(backup,html)
            write(index,html.replace('<head>','<head>\n    '+tag,1))
        if report['changed'] or not revision.exists():write(revision,json.dumps({'revision':secrets.token_hex(16)}))
        log('CloudCLI 已同步挂载项目；网页项目列表会自动刷新。')
        return None
    except Exception as error:
        warning='目录挂载保持正常，CloudCLI 项目联动未完成：'+str(error)
        log(warning);return warning

NODE_ROOT=Path('/opt/safe-code/node')

def supports_gateway_node(node):
    return bool(node and run([node, '-p', 'Number(process.versions.node.split(".")[0]) >= 20'],
                             check=False, timeout=5).stdout.strip()=='true')

def gateway_node():
    node=NODE_ROOT/'bin/node'
    if node.is_file():
        if not supports_gateway_node(node):
            raise RuntimeError('Safe Code API 需要 Node.js 20 或以上，请更新 VPS 上现有的 Node.js。')
        return node
    if NODE_ROOT.exists() or NODE_ROOT.is_symlink():
        raise RuntimeError('Safe Code 的 Node.js 安装不完整，请检查 VPS 上的 Node.js 后重试。')
    system_node=shutil.which('node')
    if supports_gateway_node(system_node):
        return Path(system_node)
    arch={'x86_64':'x64','aarch64':'arm64'}.get(os.uname().machine)
    if not arch:
        raise RuntimeError('当前服务器架构不支持自动安装 Node.js。')
    if not shutil.which('curl'):
        raise RuntimeError('VPS 缺少 curl。请通过 Safe Code 部署 Claude Code，然后重试。')
    log('正在从 Node.js 官方渠道安装所需运行时…')
    source='https://nodejs.org/dist/'
    curl=['curl','-q','-fLSs','--proto','=https','--connect-timeout','8']
    releases=json.loads(run([*curl,'--max-time','14',source+'index.json'],timeout=16).stdout)
    release=next((item['version'] for item in releases
                  if item.get('lts') and re.fullmatch(r'v22\.[0-9]+\.[0-9]+',item.get('version',''))), None)
    if release is None:
        raise RuntimeError('未能取得官方 Node.js 长期支持版本，请稍后重试。')
    filename=f'node-{release}-linux-{arch}.tar.gz'
    url=source+release+'/'
    sums=run([*curl,'--max-time','14',url+'SHASUMS256.txt'],timeout=16).stdout
    digest=next((line.split()[0] for line in sums.splitlines()
                 if re.fullmatch(r'[a-f0-9]{64}\s+'+re.escape(filename),line)), None)
    if digest is None:
        raise RuntimeError('官方 Node.js 下载文件缺少 SHA-256 校验信息。')
    with tempfile.TemporaryDirectory(prefix='node-install-',dir=NODE_ROOT.parent) as folder:
        stage=Path(folder)
        archive=stage/filename
        run([*curl,'--max-time','75',url+filename,'-o',archive],timeout=77)
        with archive.open('rb') as source_file:
            if file_sha256(source_file)!=digest:
                raise RuntimeError('Node.js 下载文件校验失败，未安装。')
        run(['tar','-xzf',archive,'--no-same-owner','-C',stage],timeout=24)
        candidate=stage/filename.removesuffix('.tar.gz')
        if not supports_gateway_node(candidate/'bin/node'):
            raise RuntimeError('官方 Node.js 运行时未通过版本检查。')
        candidate.rename(NODE_ROOT)
    return node

CODEX_BRIDGE_SOURCE_HASH='3d6c8d98604e7301bd92046b00ead3b08eddefa157e1c5661d2c9599aefe58c3'
def codex_bridge(options):
    action=options.get('action','');a=account();parameters={k:options[k] for k in ['publicKey','keyId','clientId']}
    if action=='install':
        import zipfile
        payload=Path(options.get('payload',''))
        if payload.parent!=Path(__file__).resolve().parent or payload.is_symlink() or not re.fullmatch(r'codex-bridge-[a-f0-9]{32}\.zip',payload.name):raise RuntimeError('适配器源码包路径无效。')
        data=payload.read_bytes()
        if hashlib.sha256(data).hexdigest()!=CODEX_BRIDGE_SOURCE_HASH:raise RuntimeError('适配器源码包校验失败，未安装。')
        node=Path('/opt/safe-code/node/bin/node')
        if not node.exists():
            candidate=shutil.which('node')
            if candidate and int(run([candidate,'-p','process.versions.node.split(".")[0]']).stdout.strip())>=20:node=Path(candidate)
            else:
                apt(['curl','xz-utils','ca-certificates'])
                index=json.loads(run(['curl','-fsSL','https://nodejs.org/dist/index.json']).stdout);release=next(x for x in index if x['version'].startswith('v22.') and x.get('lts'))
                version=release['version'];arch={'x86_64':'x64','aarch64':'arm64'}.get(os.uname().machine)
                if not arch or not re.fullmatch(r'v22\.[0-9]+\.[0-9]+',version):raise RuntimeError('当前架构或 Node.js 版本不支持适配器自动安装。')
                name='node-'+version+'-linux-'+arch+'.tar.xz';url='https://nodejs.org/dist/'+version+'/'
                expected=next(line.split()[0] for line in run(['curl','-fsSL',url+'SHASUMS256.txt']).stdout.splitlines() if line.split()[-1]==name)
                archive=Path('/opt/safe-code')/name;stream(['curl','-fL','--retry','3',url+name,'-o',str(archive)])
                if hashlib.sha256(archive.read_bytes()).hexdigest()!=expected:raise RuntimeError('Node.js 文件校验失败。')
                with tempfile.TemporaryDirectory(prefix='node-bridge-',dir='/opt/safe-code') as stage:
                    run(['tar','-xJf',str(archive),'-C',stage]);candidate=Path(stage)/name[:-7]
                    run([str(candidate/'bin/node'),'--version']);os.rename(candidate,node.parent.parent)
        if int(run([str(node),'-p','process.versions.node.split(".")[0]']).stdout.strip())<20:raise RuntimeError('适配器需要 Node.js 20 或更高版本。')
        claude=home()/'.local/bin/claude'
        if not claude.exists():raise RuntimeError('请先为工作用户部署 Claude Code，并自行完成 Claude 登录。')
        with zipfile.ZipFile(payload) as archive:
            files={name:base64.b64encode(archive.read(name)).decode() for name in archive.namelist()}
        parameters.update({'files':files,'node':str(node),'claude':str(claude),'sourceHash':CODEX_BRIDGE_SOURCE_HASH,'username':a['username']})
    return json.loads(user_files('codex_bridge','.local/state/safe-code/codex-bridge',action=action,**parameters).stdout)

API_DIRECTORY=Path('/opt/safe-code/desktop-api')
API_UNIT=Path('/etc/systemd/system/safe-code-desktop-api.service')
CLOUD_UNIT=Path('/etc/systemd/system/safe-code-cloudcli.service')
API_FILES={'install.sh','desktop_gateway.py','server.py','management.py','claude_usage.py',
           'pricing.py','gateway_directory.py','configure_cloudcli.py','host_control_mcp.py','device_bridge.py','device_service.py','prompt_review.py','codex_bridge.zip'}
API_STATE='.local/state/safe-code-desktop-api'

def safe_code_api(options):
    action=options.get('action')
    multi = action in ('multi.list', 'multi.inspect', 'multi.create', 'multi.claim', 'multi.remove')
    remote = 'gateway_target' in options
    if action not in ('list','usage','issue','update','unbind','revoke','delete','settings','set_port','set_origin','set_concurrency','public_status','enable_public','refresh_subscription','install',
                      'ticket_endpoint','key_host_reuse','bind_ssh_device','model_catalog','project_catalog','set_prompt_review','set_key_queue','repair','cleanup','repair_cloudcli_login','cloudcli_login') and not multi:
        raise RuntimeError('未知 Safe Code API 管理操作。')
    entry=pwd.getpwnam(account()['username'])
    if entry.pw_uid==0:raise RuntimeError('工作账户不能是 root。')
    script=API_DIRECTORY/'server.py'
    directory=Path(entry.pw_dir)/API_STATE
    work_python=['runuser','-u',entry.pw_name,'--','env','-i','HOME='+entry.pw_dir,'PATH=/usr/bin:/bin',
                 'LANG=C.UTF-8','/usr/bin/python3']
    command=[*work_python,'-B',str(script),'--state',str(directory)]
    if multi or remote:
        if remote and action not in ('list','usage','model_catalog','refresh_subscription','issue','update',
                                     'revoke','delete','set_concurrency','set_key_queue','set_prompt_review'):
            raise RuntimeError('不支持此远程网关操作。')
        if not script.is_file():
            raise RuntimeError('当前 VPS 尚未安装 Safe Code API 管理服务。')
        return safe_code_api_admin(command, options, timeout=66 if remote and action == 'issue' else 27)
    if action=='install':
        return install_safe_code_api(entry, command, options, work_python)
    if action=='repair':
        return repair_safe_code_api(entry, command, options, work_python)
    if action=='cleanup':
        return cleanup_safe_code_api(entry, command, options)
    if action=='repair_cloudcli_login':
        return read_cloudcli_login(work_python, options.get('port') or 0)
    if action=='cloudcli_login':
        return read_cloudcli_login(work_python)
    if not script.is_file():
        if action=='public_status':
            return {'installed':False,'enabled':False,
                    'cloudcliConfigured':(Path(entry.pw_dir)/'.config/safe-code/cloudcli-gateway.json').is_file()}
        raise RuntimeError('当前 VPS 尚未安装 Safe Code API 管理服务。')
    if action == 'public_status':
        status = safe_code_api_admin(command, options)
        return {**status, 'cloudcliConfigured':(Path(entry.pw_dir)/'.config/safe-code/cloudcli-gateway.json').is_file()}
    if action in ('model_catalog', 'project_catalog'):
        return safe_code_api_admin(command, options, timeout=27)
    if action in ('enable_public', 'issue', 'key_host_reuse', 'bind_ssh_device'):
        status = safe_code_api_admin(command, {'action':'public_status'})
        if status.get('backend') != 'cloudcli':
            raise RuntimeError('当前 VPS 需要先配置 CloudCLI 并升级 API 服务。请打开 Safe Code 的公网网关完成配置。')
    if action == 'set_port':
        return change_safe_code_api_port(command, options)
    if action == 'refresh_subscription':
        status = safe_code_api_admin(command, {'action':'public_status'})
        if not status.get('enabled'):
            raise ValueError('请先启用 Safe Code API 公网服务。')
        source = Path(__file__).with_name('claude_usage.py').read_text()
        output = run([*work_python, '-I', '-'], stdin=source, timeout=18)
        sample = json.loads(output.stdout)
        if status.get('gatewayRevision', 0) >= 19 and sample.get('state') == 'available':
            return safe_code_api_admin(command, {'action':'remember_subscription', 'sample':sample})
        return sample
    if action in ('key_host_reuse','bind_ssh_device'):
        settings = safe_code_api_admin(command, {'action':'settings'})
        # CloudCLI's gateway requires a loopback bind and uses its own device routing.
        if ipaddress.ip_address(settings['bind']).is_loopback:
            return {'allowed': False}
        reply = user_files('gateway_key_host_reuse', API_STATE, keyId=options.get('keyId'), pin=options.get('pin'))
        allowed = json.loads(reply.stdout)
        if action == 'key_host_reuse':
            return allowed
        if not allowed.get('allowed'):
            raise ValueError('此 Key 无法绑定当前 VPS 的 SSH 控制通道。')
        binding = run([*command, 'bind-ssh-device'],stdin=json.dumps({
            'keyId':options.get('keyId'), 'hostClientId':options.get('hostClientId'), 'hostname':options.get('hostname'),
        }),timeout=8)
        value = json.loads(binding.stdout)
        if value.get('error'):
            raise ValueError(value['error'])
        return value['value']
    if action in ('issue', 'ticket_endpoint'):
        origin = gateway_public_origin(safe_code_api_admin(command, {'action':'settings'}), options.get('hints'))
        if action == 'ticket_endpoint':
            certificate = json.loads(user_files('gateway_origin', API_STATE, keyId=options.get('keyId')).stdout)
            return {'origin': origin, 'pin': certificate['pin']}
        options = {key: value for key, value in options.items() if key != 'hints'}
        options['origin'] = origin
    return safe_code_api_admin(command, options)

def gateway_public_origin(settings, hints):
    if settings.get('origin'):
        return settings['origin']
    bind = ipaddress.ip_address(settings['bind'])
    if bind.is_loopback:
        raise ValueError('此 VPS 网关仅监听回环地址，请在网关设置中填写可从公网访问的 HTTPS 地址。')
    port = settings['port']
    hints = hints if isinstance(hints, dict) else {}
    resolved = hints.get('resolved')
    assigned = hints.get('assignedIps')
    addresses = [settings.get('publicIp'), str(bind), hints.get('sshHost')]
    if isinstance(resolved, list):
        addresses.extend(resolved[:8])
    if isinstance(assigned, list):
        addresses.extend(assigned[:16])
    addresses.append(hints.get('egressIp'))
    for candidate in addresses:
        if not isinstance(candidate, str) or '%' in candidate:
            continue
        try:
            address = ipaddress.ip_address(candidate.removeprefix('[').removesuffix(']'))
        except ValueError:
            continue
        if address.version == bind.version and address.is_global and not address.is_multicast:
            host = str(address) if address.version == 4 else f'[{address}]'
            return f'https://{host}:{port}'
    raise ValueError('未识别到 VPS 的公网 IP。请用 VPS 控制台显示的公网 IP 重新建立 SSH 连接后再创建密钥。')

def gateway_install_files(options, folder):
    files=options.get('files')
    if not isinstance(files,dict) or set(files)!=API_FILES or any(
        not isinstance(value,str) or len(value)>2*1024*1024 for value in files.values()
    ):
        raise ValueError('Safe Code API 安装组件不完整，请重新安装客户端。')
    for name,data in files.items():
        (folder/name).write_bytes(base64.b64decode(data,validate=True))
    if hashlib.sha256((folder/'codex_bridge.zip').read_bytes()).hexdigest()!=CODEX_BRIDGE_SOURCE_HASH:
        raise ValueError('Safe Code API 安装组件校验失败。')
    if run(['/usr/bin/python3', '-I', '-c', 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM'], check=False).returncode:
        apt(['python3-cryptography'])

def managed_service(unit, directory, user, start_arguments):
    # Refuse another installer, distro unit, or drop-in that redirects execution elsewhere.
    for name,expected in [('FragmentPath',str(unit)),('User',user),('WorkingDirectory',str(directory))]:
        if run(['systemctl','show','-p',name,'--value',unit.name],timeout=8).stdout.strip()!=expected:
            raise RuntimeError('无法确认 '+unit.name+' 由 Safe Code 管理，未更改服务。')
    exec_start=run(['systemctl','show','-p','ExecStart','--value',unit.name],timeout=8).stdout
    if 'argv[]='+start_arguments+' ;' not in exec_start or unit.is_symlink() or not unit.is_file() or unit.stat().st_uid!=0 or unit.stat().st_mode&0o022:
        raise RuntimeError('检测到非标准 '+unit.name+' 启动配置，未更改服务。')

def installed_gateway_revision(path):
    if path.is_symlink() or not path.is_file():
        return None
    with path.open('rb') as stream:
        match=re.search(rb'^GATEWAY_REVISION\s*=\s*(\d+)\s*$',stream.read(2*1024*1024),re.M)
    return int(match[1]) if match else None

def cleanup_paths(paths):
    mounts = [Path(re.sub(r'\\([0-7]{3})',lambda match:chr(int(match[1],8)), line.split()[4]))
              for line in Path('/proc/self/mountinfo').read_text().splitlines()]
    for path in paths:
        if path.resolve()!=path or any(mount.is_relative_to(path) for mount in mounts):
            raise RuntimeError('发现符号链接或挂载点，未清理 '+str(path)+'。')


def cleanup_safe_code_api(entry, command, options):
    if options.get('accepted') is not True or options.get('confirmation')!='delete_gateway_and_cloudcli':
        raise ValueError('请再次确认彻底卸载网关和 CloudCLI。')
    secure_root_directory(STATE,0o700)
    with (STATE/'install.lock').open('a') as install_lock, (STATE/'desktop-api-port.lock').open('a') as port_lock:
        try:
            for lock in (install_lock,port_lock):fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise OperationError('deployment_busy','VPS 有部署或网关设置正在处理，请稍后再试。') from None
        return remove_managed_gateway_and_cloudcli(entry,command)


def remove_managed_gateway_and_cloudcli(entry, command):
    work_home=Path(entry.pw_dir)
    cloud=API_DIRECTORY.parent/'cloudcli'
    devices=API_DIRECTORY.parent/'desktop-device'
    state=work_home/API_STATE
    cloud_state=work_home/'.local/state/safe-code-cloud'
    cloud_default=work_home/'.cloudcli/auth.db'
    cloud_database=cloud_state/'auth.db'
    cleanup_paths([API_DIRECTORY,cloud,devices,API_UNIT,CLOUD_UNIT])
    for directory in (API_DIRECTORY,cloud,devices):
        if directory.exists():
            info=directory.stat()
            if not directory.is_dir() or info.st_uid!=0 or info.st_mode&0o022:
                raise RuntimeError('服务程序目录归属异常，未清理 '+str(directory)+'。')
    starts={
        API_UNIT:(API_DIRECTORY,f'/usr/bin/python3 -B {API_DIRECTORY}/server.py --state {state} serve'),
        CLOUD_UNIT:(work_home,f'{cloud.parent}/node/bin/node {cloud}/node_modules/@cloudcli-ai/cloudcli/dist-server/server/index.js'),
    }
    for unit,(directory,arguments) in starts.items():
        loaded=run(['systemctl','show','-p','LoadState','--value',unit.name],check=False,timeout=8).stdout.strip()
        if unit.exists():
            managed_service(unit,directory,entry.pw_name,arguments)
            for hook in ('ExecStartPre','ExecStartPost'):
                if run(['systemctl','show','-p',hook,'--value',unit.name],timeout=8).stdout.strip():
                    raise RuntimeError('服务 '+unit.name+' 有自定义启动钩子，未执行彻底卸载。')
        elif loaded!='not-found':
            raise RuntimeError('检测到其他安装管理的 '+unit.name+'，未卸载。')
    if CLOUD_UNIT.exists():
        environment=run(['systemctl','show','-p','Environment','--value',CLOUD_UNIT.name],timeout=8).stdout
        cloud_env=dict(item.split('=',1) for item in shlex.split(environment) if '=' in item)
        cloud_database=Path(cloud_env.get('DATABASE_PATH',str(cloud_default)))
        environment_files=run(['systemctl','show','-p','EnvironmentFiles','--value',CLOUD_UNIT.name],timeout=8).stdout
        if environment_files.strip() or cloud_env.get('HOME',str(work_home))!=str(work_home) or cloud_database not in (cloud_state/'auth.db',cloud_default):
            raise RuntimeError('CloudCLI 使用自定义账号数据路径，未执行彻底卸载。')

    # The provisioning manifest is root-owned and records the exact private service units.
    device_units=[API_UNIT.with_name(name) for name in ('safe-code-desktop-frps.service','safe-code-desktop-device-auth.service')]
    cleanup_paths(device_units)
    manifest=devices/'managed.json'
    saved={}
    if manifest.exists() or manifest.is_symlink():
        if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_uid!=0 or manifest.stat().st_mode&0o022:
            raise RuntimeError('设备服务归属异常，未执行彻底卸载。')
        saved=json.loads(manifest.read_text())
        if saved.get('user')!=entry.pw_name or saved.get('state')!=str(state):
            raise RuntimeError('设备服务属于另一个工作账户，未执行彻底卸载。')
    for unit in device_units:
        loaded=run(['systemctl','show','-p','LoadState','--value',unit.name],check=False,timeout=8).stdout.strip()
        if unit.exists():
            fragment=run(['systemctl','show','-p','FragmentPath','--value',unit.name],timeout=8).stdout.strip()
            if (fragment!=str(unit) or not unit.is_file() or unit.stat().st_uid!=0 or unit.stat().st_mode&0o022
                or unit.read_text()!=saved.get('units',{}).get(unit.name)):
                raise RuntimeError('无法确认 '+unit.name+' 的归属，未执行彻底卸载。')
        elif loaded!='not-found':
            raise RuntimeError('检测到其他安装管理的 '+unit.name+'，未卸载。')

    units=[API_UNIT,*device_units,CLOUD_UNIT]
    overrides=[unit.with_name(unit.name+'.d') for unit in units]
    cleanup_paths(overrides)
    for directory in overrides:
        if directory.exists():
            info=directory.stat()
            if not directory.is_dir() or info.st_uid!=0 or info.st_mode&0o022:
                raise RuntimeError('服务覆写目录归属异常，未执行彻底卸载。')
            if directory.name in {unit.name+'.d' for unit in device_units} and any(directory.iterdir()):
                raise RuntimeError('设备服务具有自定义覆写，未执行彻底卸载。')

    paths=[state,cloud_state,work_home/'.ssh/safe-code-devices']
    config=work_home/'.config/safe-code'
    paths.extend(config/name for name in ('cloudcli-gateway.json','cloudcli-gateway-onboarding.json','cloudcli-gateway.lock'))
    # A separate stock CloudCLI can own its default database in the same home.
    if cloud_database==cloud_default or not any(cloud_default.with_name('auth.db'+suffix).exists() for suffix in ('','-wal','-shm','-journal')):
        paths.append(cloud_default.parent)
    cleanup_paths(paths)
    if active(API_UNIT.name):
        try:
            settings=safe_code_api_admin(command,{'action':'settings'},timeout=3)
        except (RuntimeError,subprocess.TimeoutExpired):
            settings={}  # The destructive recovery also supports a broken admin socket.
        if settings.get('busy'):
            raise RuntimeError('网关还有运行中或排队的请求，请等任务完成后再卸载。')

    log('正在停止网关、CloudCLI 和专用设备服务…')
    for unit in units:
        if unit.exists():
            run(['systemctl','disable','--now',unit.name],timeout=30)
        if active(unit.name):
            raise RuntimeError('未能停止 '+unit.name+'，请重试彻底卸载。')
    log('正在删除受管的账号、网关凭据和程序文件…')
    user_files('gateway_cleanup', '.',paths=[str(path.relative_to(work_home)) for path in paths])
    # Keep the ownership manifest until the private units have been removed.
    for directory in overrides:
        if directory.exists():
            shutil.rmtree(directory)
    for unit in units:
        if unit.exists():
            run(['systemctl','reset-failed',unit.name],check=False,timeout=8)
            unit.unlink()
    run(['systemctl','daemon-reload'],timeout=15)
    for directory in (API_DIRECTORY,cloud,devices):
        if directory.exists():
            shutil.rmtree(directory)
    for unit in units:
        state_after=run(['systemctl','show','-p','LoadState','--value',unit.name],check=False,timeout=8)
        if state_after.stdout.strip()!='not-found':
            raise RuntimeError('服务 '+unit.name+' 仍存在，请检查服务器后重试。')
    return {'installed':False,'enabled':False,'cloudcliConfigured':False,'cloudcliUninstalled':True}


def stage_cloudcli_repair(cloud, staged):
    node_root=API_DIRECTORY.parent/'node'
    npm=node_root/'bin/npm'
    for name in ('package.json','package-lock.json'):
        source=cloud/name
        if source.is_symlink() or not source.is_file() or source.stat().st_uid!=0 or source.stat().st_mode&0o022:
            raise RuntimeError('未找到 Safe Code 安装的 CloudCLI 锁定清单。')
        shutil.copyfile(source,staged/name)
    locked=json.loads((staged/'package-lock.json').read_text())['packages']
    package='node_modules/@cloudcli-ai/cloudcli'
    version=locked.get(package,{}).get('version','')
    if not re.fullmatch(r'\d+\.\d+\.\d+',version) or not npm.is_file():
        raise RuntimeError('无法核对已安装的 CloudCLI 官方版本或专用 Node。')
    for name,record in locked.items():
        if name and (record.get('link') or not record.get('resolved','').startswith('https://registry.npmjs.org/')
                     or not record.get('integrity')):
            raise RuntimeError('CloudCLI 锁定清单含非官方源或缺少完整性摘要。')
    log('正在准备 CloudCLI 官方原版 '+version+'…')
    env={'PATH':str(npm.parent)+':/usr/sbin:/usr/bin:/bin','HOME':str(staged.parent),'LANG':'C.UTF-8',
         'SHARP_IGNORE_GLOBAL_LIBVIPS':'1'}
    if (npm.parent.parent/'include/node/node.h').is_file():
        env['npm_config_nodedir']=str(npm.parent.parent)
    global_config=staged.parent/'global.npmrc'
    global_config.touch(mode=0o600)
    install=[str(npm),'ci','--prefix',str(staged),'--userconfig','/dev/null','--globalconfig',str(global_config),
             '--no-audit','--no-fund','--prefer-offline']
    try:
        run(install,env=env,timeout=360)
    except RuntimeError as error:
        lacks_toolchain=any(not shutil.which(tool,path=env['PATH']) for tool in ('make','g++','python3'))
        if 'gyp ERR!' not in str(error) or not lacks_toolchain:
            raise
        log('CloudCLI 的原生依赖需要在本机编译，正在安装 Debian 13 构建工具…')
        apt(['build-essential','python3'])
        run(install,env=env,timeout=360)
    current=json.loads((staged/package/'package.json').read_text())
    if current.get('name')!='@cloudcli-ai/cloudcli' or current.get('version')!=version:
        raise RuntimeError('CloudCLI 官方软件包版本与锁定清单不一致。')

def repair_safe_code_api(entry, command, options, work_python):
    if options.get('accepted') is not True or type(options.get('reinstallCloudCLI',False)) is not bool:
        raise ValueError('请先确认故障修复范围。')
    with_cloud=options.get('reinstallCloudCLI',False)
    cloud=API_DIRECTORY.parent/'cloudcli'
    cloud_unit=CLOUD_UNIT
    cloud_script='node_modules/@cloudcli-ai/cloudcli/dist-server/server/index.js'
    state=Path(entry.pw_dir)/API_STATE
    if state.resolve().is_relative_to(API_DIRECTORY.resolve()):
        raise RuntimeError('网关数据位于程序目录，无法安全重装。')
    secure_root_directory(STATE,0o700)
    secure_root_directory(API_DIRECTORY.parent,0o755)
    secure_root_directory(API_UNIT.parent,0o755)
    with (STATE/'install.lock').open('a') as install_lock, (STATE/'desktop-api-port.lock').open('a') as port_lock:
        try:
            for lock in (install_lock,port_lock):fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise OperationError('deployment_busy','VPS 有部署或网关设置正在处理，请稍后再试。') from None
        managed_service(API_UNIT,API_DIRECTORY,entry.pw_name,'/usr/bin/python3 -B '+str(API_DIRECTORY/'server.py')+' --state '+str(state)+' serve')
        if API_DIRECTORY.exists() or API_DIRECTORY.is_symlink():
            secure_root_directory(API_DIRECTORY,0o755)
        if with_cloud:
            secure_root_directory(cloud,0o755)
            managed_service(cloud_unit,Path(entry.pw_dir),entry.pw_name,
                            str(cloud.parent/'node/bin/node')+' '+str(cloud/cloud_script))
        with tempfile.TemporaryDirectory(prefix='desktop-api-repair-input-',dir=STATE) as folder:
            source=Path(folder)
            gateway_install_files(options,source)
            revision=installed_gateway_revision(source/'server.py')
            previous=installed_gateway_revision(API_DIRECTORY/'server.py')
            if revision is None or previous is not None and previous>revision:
                raise ValueError('VPS 网关版本比客户端内置版本新，或安装组件版本未知。请先更新 Safe Code 客户端。')
            return replace_gateway_programs(entry,command,source,state,work_python,revision,
                                            (cloud,cloud_unit,cloud_script) if with_cloud else None)

# Use the installed Safe Code module under the work account so the same private-file and
# credential checks apply. Print only the outcome and the verified web login over SSH.
CLOUDCLI_LOGIN_QUERY = r"""
from http.client import HTTPConnection, HTTPException
import json
import sys

sys.path.insert(0, sys.argv[1])


def registration_status(port):
    connection = HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        connection.request('GET', '/api/auth/status')
        with connection.getresponse() as response:
            if response.status == 200:
                status = json.loads(response.read(16384))
                if isinstance(status, dict) and type(status.get('needsSetup')) is bool:
                    return {'state': 'needs_setup' if status['needsSetup'] else 'account_exists'}
    except (OSError, HTTPException, ValueError):
        pass
    finally:
        connection.close()
    return {'state': 'unavailable'}


def read_login(expected_port):
    try:
        from desktop_gateway import GatewayError, cloudcli_web_login, load_cloudcli_config
    except ModuleNotFoundError as error:
        if error.name != 'desktop_gateway':
            raise
        # CloudCLI can be installed before the SafeCode API gateway.
        return registration_status(expected_port or 3001)
    try:
        config = load_cloudcli_config()
    except GatewayError:
        return {'state': 'unavailable'}
    if not config:
        return registration_status(expected_port or 3001)
    if expected_port is not None and config['port'] != expected_port:
        return {'state': 'unavailable'}
    login = config['desktopQuestions']
    if not login or 'password' not in login:
        return registration_status(config['port'])
    try:
        cloudcli_web_login(config['port'], login)
    except GatewayError:
        return {'state': 'unverified'}
    return {'state': 'verified', **login}


print(json.dumps(read_login(int(sys.argv[2]) if len(sys.argv) > 2 else None)))
"""


def read_cloudcli_login(work_python, expected_port=None):
    # Credential responses must only travel through the foreground SSH channel.
    if JOB_DIR is not None:
        raise ValueError('CloudCLI 登录信息只能通过当前服务器连接查询。')
    if expected_port is not None and (type(expected_port) is not int or not 1 <= expected_port <= 65535):
        raise ValueError('CloudCLI 本机端口无效。')
    command = [*work_python, '-IB', '-c', CLOUDCLI_LOGIN_QUERY, str(API_DIRECTORY)]
    if expected_port is not None:
        command.append(str(expected_port))
    try:
        checked = run(command, check=False, timeout=12)
        if checked.returncode == 0:
            return json.loads(checked.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    return {'state': 'unavailable'}

def provision_gateway_devices(entry, state):
    run(['/usr/bin/python3','-B',str(API_DIRECTORY/'device_service.py'),
         entry.pw_name,str(API_DIRECTORY),str(state)],timeout=250)

def replace_gateway_programs(entry, command, source, state, work_python, revision, cloud_install):
    log('正在准备当前客户端内置的网关安装组件…')
    program=Path(tempfile.mkdtemp(prefix='.desktop-api-repair-',dir=API_DIRECTORY.parent))
    replacements=[(API_DIRECTORY,program)]
    units=[API_UNIT]
    keep_backups=False
    swapped=[]
    stopped=[]
    previously_active={}
    try:
        service=Path(tempfile.mkdtemp(prefix='.desktop-api-repair-',dir=API_UNIT.parent))
        replacements.append((API_UNIT,service))
        run(['/bin/bash',str(source/'install.sh'),'--prepare-repair',entry.pw_name,str(API_DIRECTORY),
             str(state),str(program/'new'),str(service/'new')],timeout=45)
        for script in (program/'new').glob('*.py'):
            compile(script.read_bytes(),script.name,'exec')
        if cloud_install:
            cloud,cloud_unit,cloud_script=cloud_install
            package=Path(tempfile.mkdtemp(prefix='.cloudcli-repair-',dir=cloud.parent))
            replacements.append((cloud,package))
            units.append(cloud_unit)
            raw_env=run(['systemctl','show','-p','Environment','--value',cloud_unit.name],timeout=8).stdout
            cloud_env=dict(item.split('=',1) for item in shlex.split(raw_env) if '=' in item)
            env_files=run(['systemctl','show','-p','EnvironmentFiles','--value',cloud_unit.name],timeout=8).stdout
            database=Path(cloud_env.get('DATABASE_PATH',''))
            cloud_home=Path(cloud_env.get('HOME',entry.pw_dir))
            if env_files.strip() or any(not path.is_absolute() or path.resolve().is_relative_to(cloud.resolve())
                                        for path in (database,cloud_home)):
                raise RuntimeError('无法确认 CloudCLI 的账号和对话数据位于程序目录外，未更改服务。')
            port=cloud_env.get('SERVER_PORT','3001')
            if not port.isdecimal() or not 1<=int(port)<=65535:
                raise ValueError('CloudCLI 的服务端口无效。')
            (package/'new').mkdir(mode=0o755)
            stage_cloudcli_repair(cloud,package/'new')
            if not (package/'new'/cloud_script).is_file():
                raise RuntimeError('CloudCLI 安装包缺少服务入口。')
        previously_active={unit:active(unit.name) for unit in units}
        try:
            settings=safe_code_api_admin(command,{'action':'settings'},timeout=3)
        except (RuntimeError,subprocess.TimeoutExpired):
            settings={}  # A broken admin socket is one reason to run repair.
        if settings.get('busy'):
            raise RuntimeError('网关还有任务正在处理，请等任务完成后再修复。')
        log('正在停止旧服务并更换程序文件，原有网关数据保留…')
        for unit in units:
            run(['systemctl','stop',unit.name],timeout=30)
            stopped.append(unit)
        for target,backup in replacements:
            if target.exists():
                target.rename(backup/'previous')
            swapped.append((target,backup))
            (backup/'new').rename(target)
        run(['systemctl','daemon-reload'],timeout=15)
        provision_gateway_devices(entry,state)
        for unit in reversed(units):
            run(['systemctl','start',unit.name],timeout=30)
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            try:
                cloud_check = {}
                if cloud_install:
                    probe = run([*work_python,'-B',str(API_DIRECTORY/'configure_cloudcli.py'),'--check-cloudcli',port],timeout=5)
                    cloud_check = {'cloudcliPort': int(port), 'cloudcliNeedsSetup': json.loads(probe.stdout)['needsSetup']}
                status=safe_code_api_admin(command,{'action':'public_status'},timeout=3)
                if status.get('backend')=='cloudcli' and status.get('gatewayRevision')==revision:
                    log('网关重装完成，服务检查通过。')
                    probe = run([*work_python,'-B',str(API_DIRECTORY/'configure_cloudcli.py'),
                                 '--validate-gateway-key'],timeout=8)
                    return {**status, 'cloudcliReinstalled': bool(cloud_install), **cloud_check,
                            **json.loads(probe.stdout or '{}')}
            except (RuntimeError,subprocess.TimeoutExpired):
                pass
            time.sleep(.5)
        raise RuntimeError('重装后的网关或 CloudCLI 未通过就绪检查。')
    except Exception as error:
        if not stopped:
            raise
        try:
            if swapped:
                for unit in stopped:
                    run(['systemctl','stop',unit.name],timeout=30)
                for target,backup in reversed(swapped):
                    if target.exists():target.rename(backup/'failed')
                    if (backup/'previous').exists():(backup/'previous').rename(target)
                run(['systemctl','daemon-reload'],timeout=15)
            for unit in reversed(stopped):
                if previously_active[unit]:
                    run(['systemctl','start',unit.name],timeout=30)
        except Exception:
            keep_backups=True
            raise RuntimeError('网关重装失败，自动回滚未完成。VPS 上的原程序备份目录 '+', '.join(
                str(backup) for _,backup in replacements)+'。') from error
        raise RuntimeError(str(error)+' 已恢复原有程序文件和服务设置。') from error
    finally:
        if not keep_backups:
            for _,backup in replacements:
                shutil.rmtree(backup)

def install_safe_code_api(entry, command, options, work_python):
    if options.get('accepted') is not True:
        raise ValueError('请先确认安装 Safe Code API 服务。')
    secure_root_directory(STATE,0o700)
    with (STATE/'install.lock').open('a') as guard:
        try:fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise OperationError('deployment_busy','VPS 有部署正在运行，请等待完成后重试。') from None
        status={'action':'public_status'}
        upgrading = (API_DIRECTORY/'server.py').is_file()
        if not upgrading and (API_DIRECTORY.exists() or API_DIRECTORY.is_symlink() or API_UNIT.exists() or API_UNIT.is_symlink()
            or run(['systemctl','show','-p','LoadState','--value',API_UNIT.name],check=False).stdout.strip()!='not-found'):
            raise RuntimeError('检测到已有的 Safe Code API 文件或服务。请在 VPS 修复现有安装后重试。')
        secure_root_directory(API_DIRECTORY.parent,0o755)
        work_home=Path(entry.pw_dir)
        if upgrading:
            existing = safe_code_api_admin(command, status)
            if existing.get('enabled'):
                settings = safe_code_api_admin(command, {'action':'settings'})
                if settings.get('busy'):
                    raise RuntimeError('网关还有请求正在处理，请等网关空闲后再升级。')
            if (API_DIRECTORY.is_symlink()
                or run(['systemctl','show','-p','User','--value',API_UNIT.name]).stdout.strip()!=entry.pw_name):
                raise RuntimeError('无法确认现有 Safe Code API 服务归属，请检查 VPS 服务配置。')
        with tempfile.TemporaryDirectory(prefix='desktop-api-install-',dir=STATE) as folder:
            gateway_install_files(options,Path(folder))
            previous_revision=installed_gateway_revision(API_DIRECTORY/'server.py')
            candidate_revision=installed_gateway_revision(Path(folder)/'server.py')
            if previous_revision is not None and (candidate_revision is None or candidate_revision<previous_revision):
                raise ValueError('VPS 网关版本比客户端内置版本新，请先更新 Safe Code 客户端。')
            # Stage code under a root-owned directory and send credentials only over stdin.
            supplied = options.get('cloudcli') or {}
            if not isinstance(supplied,dict) or not supplied.keys() <= {'apiKey','login'}:
                raise ValueError('CloudCLI 授权信息格式无效。')
            key = supplied.get('apiKey')
            login = supplied.get('login')
            if key is not None and (not isinstance(key,str) or len(key)>512):
                raise ValueError('CloudCLI API Key 格式无效。')
            if login is not None and (not isinstance(login,dict) or login.keys()!={'username','password'}
                or any(not isinstance(value,str) or not 0<len(value)<=512 for value in login.values())):
                raise ValueError('CloudCLI 网页用户名或密码格式无效。')
            credentials = dict(supplied)
            if key:
                REDACTIONS.append(key)
            if login:
                REDACTIONS.append(login['password'])
            with tempfile.TemporaryDirectory(prefix='safe-code-cloudcli-') as preflight:
                path = Path(preflight)
                path.chmod(0o755)
                for name in ('configure_cloudcli.py','desktop_gateway.py','host_control_mcp.py'):
                    shutil.copyfile(Path(folder)/name, path/name)
                    (path/name).chmod(0o644)
                configure = [*work_python,'-B',str(path/'configure_cloudcli.py')]
                config_path = work_home/'.config/safe-code/cloudcli-gateway.json'
                needs_websocket = bool(login)
                if CLOUD_UNIT.is_file() or not config_path.is_file():
                    if CLOUD_UNIT.is_file():
                        environment = run(['systemctl','show','-p','Environment','--value',CLOUD_UNIT.name],timeout=8)
                        match = re.search(r'(?:^|\s)SERVER_PORT=(\d+)(?=\s|$)', environment.stdout)
                        if match and 1 <= int(match[1]) <= 65535:
                            credentials['port'] = int(match[1])
                    probe_command = [*configure,'--check-cloudcli',str(credentials.get('port',3001))]
                    if CLOUD_UNIT.is_file() and not active(CLOUD_UNIT.name):
                        run(['systemctl','start',CLOUD_UNIT.name],timeout=30)
                    probe = run(probe_command,check=False,timeout=8)
                    if probe.returncode:
                        if not CLOUD_UNIT.is_file() and not active(CLOUD_UNIT.name):
                            log('正在安装 CloudCLI…')
                            setup_cloud({})
                        for _ in range(6):
                            probe = run(probe_command,check=False,timeout=8)
                            if not probe.returncode:
                                break
                            time.sleep(1)
                        if probe.returncode:
                            raise RuntimeError('未能访问 CloudCLI 本机授权接口，请检查服务与监听端口。')
                    credentials['allowRegister'] = CLOUD_UNIT.is_file()
                    pending = config_path.with_name('cloudcli-gateway-onboarding.json')
                    needs_websocket = needs_websocket or (not key and (json.loads(probe.stdout)['needsSetup'] or pending.is_file()))
                if needs_websocket and run([*work_python,'-I','-c','import websocket'],check=False,timeout=5).returncode:
                    apt(['python3-websocket'])
                    run([*work_python,'-I','-c','import websocket'],timeout=5)
                backup_args = []
                if upgrading:
                    rollback_dir = path/'rollback'
                    rollback_dir.mkdir(mode=0o700)
                    os.chown(rollback_dir,entry.pw_uid,entry.pw_gid)
                    backup_args = [str(rollback_dir/'previous.json')]
                checked = json.loads(run([*configure,'--prepare-public-gateway',str(work_home/API_STATE),*backup_args],
                    stdin=json.dumps(credentials),timeout=40).stdout)
                if checked.get('error'):
                    raise ValueError(checked['error'])
                if checked.get('cloudcliKeyRequired'):
                    return {'cloudcliKeyRequired':True, **({'cloudcliLoginRequired':True}
                            if checked.get('cloudcliLoginRequired') else {})}
                bind = checked['bind']
                created = checked.get('created')
                updated = checked.get('updated')
                generated = checked.get('cloudcliAccount')
                def rollback_config():
                    if updated:
                        run([*configure,'--rollback-public-gateway',updated,*backup_args],timeout=8)
                    elif created:
                        run([*configure,'--rollback-public-gateway',created],timeout=8)
                def installed(state):
                    if generated:
                        REDACTIONS.append(generated['password'])
                        state['cloudcliAccount'] = generated
                    if checked.get('finishOnboarding'):
                        try:
                            run([*configure,'--finish-public-gateway'],check=False,timeout=8)
                        except (OSError,subprocess.TimeoutExpired):
                            pass
                    return state
                if upgrading:
                    try:
                        if existing.get('enabled') and safe_code_api_admin(command, {'action':'settings'}).get('busy'):
                            raise RuntimeError('网关还有请求正在处理，请等网关空闲后再升级。')
                    except (OSError,RuntimeError,subprocess.TimeoutExpired):
                        rollback_config()
                        raise
                    return installed(upgrade_safe_code_api(command, Path(folder), rollback_config, entry))
                try:
                    run(['/bin/bash',str(Path(folder)/'install.sh'),entry.pw_name,bind,'45143'],
                        env={**os.environ,'SAFECODE_INITIAL_API_INSTALL':'1'},timeout=250)
                    deadline=time.monotonic()+8
                    while time.monotonic()<deadline:
                        try:
                            state = safe_code_api_admin(command,status,timeout=2)
                            if state.get('backend')=='cloudcli':return installed(state)
                        except (RuntimeError,subprocess.TimeoutExpired):
                            pass
                        time.sleep(.25)
                    raise RuntimeError('CloudCLI 网关未能启动，请检查 VPS 上的服务日志。')
                except (RuntimeError,OSError,subprocess.TimeoutExpired):
                    if API_UNIT.is_file():
                        try:run(['systemctl','disable','--now',API_UNIT.name],timeout=12)
                        except (RuntimeError,OSError,subprocess.TimeoutExpired) as error:
                            raise RuntimeError('Safe Code API 安装失败，VPS 服务未能回退，请检查该服务的状态。') from error
                        API_UNIT.unlink()
                        run(['systemctl','daemon-reload'],check=False,timeout=8)
                    if API_DIRECTORY.is_dir():shutil.rmtree(API_DIRECTORY)
                    rollback_config()
                    raise

def upgrade_safe_code_api(command, source, rollback_config, entry):
    names = sorted(name for name in API_FILES if name.endswith('.py'))
    original = {}
    for name in names:
        target = API_DIRECTORY/name
        if target.is_symlink() or (target.exists() and not target.is_file()):
            rollback_config()
            raise ValueError('检测到非标准网关组件，未覆盖现有服务。')
        original[name] = target.read_bytes() if target.exists() else None
    try:
        for name in names:
            write_api_component(API_DIRECTORY/name, (source/name).read_bytes())
        try:
            provision_gateway_devices(entry,Path(entry.pw_dir)/API_STATE)
        except (OSError,RuntimeError,subprocess.TimeoutExpired):
            log('设备服务尚未就绪。请在网关设置中运行故障修复后配对设备。')
        run(['systemctl','restart',API_UNIT.name],timeout=30)
        deadline = time.monotonic()+8
        while time.monotonic()<deadline:
            try:
                state = safe_code_api_admin(command,{'action':'public_status'},timeout=2)
                if state.get('backend')=='cloudcli':
                    return state
            except (RuntimeError,subprocess.TimeoutExpired):
                pass
            time.sleep(.25)
        raise RuntimeError('更新后的 CloudCLI 网关未能通过启动检查。')
    except (OSError,RuntimeError,subprocess.TimeoutExpired):
        for name,data in original.items():
            target=API_DIRECTORY/name
            if data is None:
                target.unlink(missing_ok=True)
            else:
                write_api_component(target,data)
        rollback_config()
        run(['systemctl','restart',API_UNIT.name],timeout=30)
        raise RuntimeError('CloudCLI 网关更新失败，已恢复之前的网关组件。') from None

def write_api_component(target, data):
    with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as stream:
        staged=Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(),0o644)
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)

def safe_code_api_admin(command, options, timeout=12):
    process = run([*command, 'admin'], check=False, stdin=json.dumps(options), timeout=timeout)
    try:
        value = json.loads(process.stdout)
        if process.returncode or not isinstance(value, dict):
            raise ValueError()
    except ValueError:
        raise RuntimeError('当前 VPS 的 Safe Code API 管理服务尚未更新或无法访问。')
    if value.get('error'):
        raise RuntimeError(value['error'])
    return value['value']

def change_safe_code_api_port(command, options):
    port = options.get('port')
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError('监听端口必须是 1024 到 65535 之间的整数。')
    secure_root_directory(STATE, 0o700)
    with (STATE/'desktop-api-port.lock').open('a') as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('正在修改网关监听端口，请稍后重试。') from None
        current = safe_code_api_admin(command, {'action': 'settings'})
        previous = current['port']
        if previous != options.get('expectedPort'):
            raise RuntimeError('监听端口已变更，请重新读取网关状态。')
        if port == previous:
            return current
        if current['busy']:
            raise RuntimeError('网关还有正在执行或排队的请求，请等网关空闲后再保存。')
        run([*command, 'configure-port', str(previous), str(port)], timeout=10)
        try:
            return restart_safe_code_api(command, port)
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            try:
                run([*command, 'configure-port', str(port), str(previous), '--rollback'], timeout=10)
                restart_safe_code_api(command, previous)
            except (RuntimeError, OSError, subprocess.TimeoutExpired):
                raise RuntimeError('新端口启动失败，原端口也未能恢复，请检查 VPS 上的 Safe Code API 服务。') from None
            raise RuntimeError('新端口启动失败，已恢复原监听端口。') from None

def restart_safe_code_api(command, port):
    run(['systemctl', 'restart', 'safe-code-desktop-api.service'], timeout=30)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        try:
            current = safe_code_api_admin(command, {'action': 'settings'}, timeout=2)
            if current['port'] == port:
                return current
        except (RuntimeError, subprocess.TimeoutExpired):
            pass
        time.sleep(0.2)
    raise RuntimeError('Safe Code API 未在预期端口启动。')

def host_bridge(options):
    client=options.get('clientId','');action=options.get('action','')
    if not re.fullmatch('[a-f0-9]{20}',client):raise RuntimeError('本机控制标识无效。')
    if action in ('configure','verify'):
        port=options.get('port')
        if not isinstance(port,int) or not 1024<=port<=65535:raise RuntimeError('本机控制端口无效。')
        listeners=run(['ss','-H','-lnt','sport = :'+str(port)]).stdout
        if '127.0.0.1:'+str(port) not in listeners or any(x in listeners for x in ['0.0.0.0:'+str(port),'*:'+str(port),'[::]:'+str(port)]):raise RuntimeError('本机控制必须只绑定服务器回环地址。')
    return json.loads(user_files('host_bridge','.ssh/safe-code-host/'+client+'/identity',**options).stdout)

def mount_client(options):
    client=options.get('clientId','')
    if not re.fullmatch('[a-f0-9]{20}',client):raise OperationError('invalid_argument','挂载客户端标识无效。')
    return client

def mount_holders(target):
    """列出用 cwd 或文件描述符占用挂载点的进程；只有 root 能看到其他用户的进程。"""
    root=os.path.realpath(target);found=[]
    try:entries=list(Path('/proc').iterdir())
    except OSError:return found
    for entry in entries:
        if not entry.name.isdigit() or int(entry.name)==os.getpid():continue
        paths=[]
        try:paths.append(os.readlink(entry/'cwd'))
        except OSError:pass
        try:
            for handle in (entry/'fd').iterdir():
                try:paths.append(os.readlink(handle))
                except OSError:continue
        except OSError:pass
        hit=next((path for path in paths if path==root or path.startswith(root+'/') or path.startswith(root+' (deleted)')),None)
        if hit is None:continue
        try:name=(entry/'comm').read_text().strip()
        except OSError:name='?'
        found.append((int(entry.name),name,hit))
    return found

def mount_channel_alive(url):
    """桌面端的 SSH 反向通道是否还在监听；通道已断时挂载不会再自行恢复。"""
    match=re.match(r'http://127\.0\.0\.1:(\d+)/',url or '')
    if not match:return False
    port=match.group(1)
    try:completed=run(['ss','-H','-lnt','sport = :'+port],check=False,timeout=10)
    except (OSError,subprocess.TimeoutExpired):return False
    return '127.0.0.1:'+port in (completed.stdout or '')

def unmount_target(target,url=''):
    target=str(target);detail='';hung=False
    for attempt in range(3):
        try:completed=subprocess.run(['umount',target],capture_output=True,text=True,timeout=45)
        except subprocess.TimeoutExpired:hung=True;break
        if not completed.returncode:return
        detail=(completed.stderr or completed.stdout or '').strip()
        if 'busy' not in detail.lower():raise RuntimeError('无法卸载目录 '+target+'：'+detail[-400:])
        if attempt<2:time.sleep(0.5)
    # 通道已断开或卸载卡死时内核不会再释放该挂载，惰性卸载并结束残留的 FUSE 服务。
    if not hung and mount_channel_alive(url):
        names='、'.join(str(pid)+' '+name for pid,name,path in mount_holders(target)[:6])
        suffix=(('占用进程：'+names+'；') if names else '')+detail[-400:]
        raise RuntimeError('无法卸载目录 '+target+'。若目录正在使用，请关闭占用它的文件或终端后重试。'+suffix)
    log('文件通道已断开，强制释放目录：'+target)
    released,forced_detail=force_unmount(target)
    if not released:raise RuntimeError('无法卸载目录 '+target+'：'+(forced_detail or detail)[-400:])
    stop_stale_davfs(target,url)

def force_unmount(target):
    """绕过 umount.<type> 助手直接脱开挂载：davfs2 的助手会忽略惰性标志，仍报 target is busy。"""
    attempts=[['umount','-i','-l',target],['fusermount3','-u','-z',target],['fusermount','-u','-z',target],['umount','-i','-f',target]]
    last=''
    for command in attempts:
        try:completed=subprocess.run(command,capture_output=True,text=True,timeout=45)
        except (OSError,subprocess.TimeoutExpired) as error:last=str(error);continue
        if not os.path.ismount(target):return True,last
        last=(completed.stderr or completed.stdout or '').strip() or last
    return not os.path.ismount(target),last

def stop_stale_davfs(target,url=''):
    """结束已脱开挂载点的残留 FUSE 服务，释放它占用的旧文件通道。"""
    patterns=['mount\\.davfs.*'+re.escape(str(target))]+(['mount\\.davfs.*'+re.escape(str(url))] if url else [])
    for pattern in patterns:
        try:completed=subprocess.run(['pkill','-f',pattern],capture_output=True,text=True,timeout=15)
        except (OSError,subprocess.TimeoutExpired):return
        if completed.returncode==0:log('已结束残留的目录挂载服务：'+str(target));return

def recorded_mounts(client,previous):
    aliases=previous.get('aliases',[]);urls=previous.get('urls',[]);paths=previous.get('paths',[])
    if not aliases and not paths:return []
    targets=previous.get('targets')
    if targets is None:
        # Older complete records preserve order. Partial records need the saved project paths.
        targets=paths if len(paths)==len(aliases) else mount_project_paths(client,aliases,{})[0]
    if len(targets)!=len(aliases) or len(aliases)!=len(urls) or len(set(targets))!=len(targets) or not set(paths).issubset(targets):
        raise OperationError('mount_target_invalid','挂载记录不完整，无法确认目录对应的文件通道。请检查现有挂载。')
    return list(zip(aliases,targets,urls))

def remove_mounts(options):
    client=mount_client(options);record=STATE/('mount-'+client+'.json')
    if not record.exists():return {'clientId':client,'paths':[]}
    previous=json.loads(record.read_text())
    rows=recorded_mounts(client,previous)
    attempted=[]
    try:
        for _,target,url in reversed(rows):
            if target in previous.get('paths',[]) and os.path.ismount(target):
                log('同步并卸载目录：'+target)
                attempted.append((target,url))
                unmount_target(target,url)
    except (OSError,RuntimeError,subprocess.TimeoutExpired) as error:
        failed=[]
        for target,url in reversed(attempted):
            try:
                if not os.path.ismount(target):
                    owner=pwd.getpwnam(account()['username'])
                    mount_davfs(target,url,STATE/('mount-'+client)/'davfs2.conf',owner.pw_uid,owner.pw_gid)
            except Exception:
                failed.append(target)
        if failed:raise RuntimeError(str(error)+'；部分目录尚待恢复：'+'、'.join(failed)) from error
        raise
    for alias,destination,_ in rows:
        try:user_files('remove_alias',str(Path(alias).relative_to(home())),destination=destination)
        except Exception:log('用户已修改目录入口，保留该入口，不执行管理员删除。')
    secrets_file=SECRETS_PATH
    if secrets_file.exists():
        lines=secrets_file.read_text().splitlines()
        urls=set(previous.get('urls',[]))
        lines=[line for line in lines if not any(line.startswith(url+' ') for url in urls) and line!='# safe-code-'+client]
        write(secrets_file,'\n'.join(lines)+'\n',0o600)
    record.unlink();warning=sync_cloud_mount_projects() if options.get('syncProjects',True) else None
    return {'clientId':client,'paths':[],'cloudWarning':warning}

def mounted_paths():
    return {line.split()[4] for line in Path('/proc/self/mountinfo').read_text().splitlines()}

def mount_secret_lines(client,urls):
    if not SECRETS_PATH.exists():return []
    return [line for line in SECRETS_PATH.read_text().splitlines() if line=='# safe-code-'+client or any(line.startswith(url+' ') for url in urls)]

def write_mount_secrets(client,urls,user='',password='',extra=None):
    lines=SECRETS_PATH.read_text().splitlines() if SECRETS_PATH.exists() else []
    urls=set(urls)
    lines=[line for line in lines if line!='# safe-code-'+client and not any(line.startswith(url+' ') for url in urls)]
    if extra is None:
        lines.append('# safe-code-'+client)
        lines.extend(url+' '+user+' '+password for url in urls)
    else:lines.extend(extra)
    write(SECRETS_PATH,'\n'.join(lines)+'\n',0o600)

def mount_davfs(target,url,config,uid,gid):
    try:completed=subprocess.run(['mount','-t','davfs',url,str(target),'-o','conf='+str(config)+',uid='+str(uid)+',gid='+str(gid)+',file_mode=0600,dir_mode=0700,noexec,nosuid,nodev'],input='',text=True,capture_output=True,timeout=75)
    except subprocess.TimeoutExpired:raise OperationError('mount_timeout','建立目录挂载超时，请检查 SSH 文件通道后重试。')
    if completed.returncode:raise OperationError('mount_failed','目录挂载失败：'+(completed.stderr or completed.stdout or '')[-800:])
    if not os.path.ismount(str(target)):raise OperationError('mount_failed','目标未成为实际挂载点。')

def link_mount_alias(alias,target):
    try:user_files('alias',str(Path(alias).relative_to(home())),destination=str(target))
    except Exception as error:raise OperationError('mount_target_invalid','无法创建目录入口：'+str(error)) from error

def restore_mounts(client,previous,secret_lines):
    """新配置失败后恢复原记录和凭据；剩余缺失项交给守护进程 mount_recover。"""
    if not previous or not previous.get('aliases') or not secret_lines:return False
    aliases=previous.get('aliases',[]);urls=previous.get('urls',[])
    if len(aliases)!=len(urls):return False
    record=STATE/('mount-'+client+'.json')
    rows=recorded_mounts(client,previous)
    targets=[target for _,target,_ in rows]
    def save(paths):write(record,json.dumps({**previous,'paths':paths,'targets':targets}),0o600)
    save([])
    write_mount_secrets(client,urls,extra=secret_lines)
    config=STATE/('mount-'+client)/'davfs2.conf'
    if not config.exists():return False
    entry=pwd.getpwnam(account()['username']);uid=entry.pw_uid;gid=entry.pw_gid
    mounted=[]
    for alias,target,url in rows:
        if target not in previous.get('paths',[]):continue
        target=Path(target);secure_root_directory(target,0o755)
        log('恢复原目录挂载：'+str(target));mount_davfs(str(target),url,config,uid,gid)
        mounted.append(str(target));save(mounted)
        link_mount_alias(alias,str(target))
    return bool(mounted)

def mount_project_paths(client,aliases,previous_targets):
    managed=Path('/mnt/safe-code')/account()['username']/client
    registry=STATE/('mount-project-paths-'+client+'.json')
    saved=json.loads(registry.read_text()) if registry.exists() else {}
    targets=[previous_targets.get(alias,saved.get(alias,str(managed/('p'+hashlib.sha256(alias.encode()).hexdigest()[:20])))) for alias in aliases]
    if len(set(targets))!=len(targets) or any(Path(path).parent!=managed or not re.fullmatch(r'm[0-9]+|p[a-f0-9]{20}',Path(path).name) for path in targets):raise OperationError('mount_target_invalid','挂载项目路径记录异常，已保留现有挂载。')
    return targets,registry,{**saved,**dict(zip(aliases,targets))}

def apply_mounts(options,recover=False):
    a=account();client=mount_client(options)
    if not package_installed('davfs2'):raise OperationError('operation_failed','请先安装目录挂载组件。')
    port=options.get('port');user=options.get('username');password=options.get('password','');mappings=options.get('mappings',[])
    if not isinstance(port,int) or not 1024<=port<=65535 or user!='safecode' or not re.fullmatch('[a-f0-9]{48}',password):raise OperationError('invalid_argument','文件通道认证参数无效。')
    if not 1<=len(mappings)<=12:raise OperationError('invalid_argument','请选择 1–12 组目录。')
    REDACTIONS.append(password)
    listeners=run(['ss','-H','-lnt','sport = :'+str(port)]).stdout
    if '127.0.0.1:'+str(port) not in listeners or any(x in listeners for x in ['0.0.0.0:'+str(port),'*:'+str(port),'[::]:'+str(port)]):raise OperationError('mount_failed','反向文件端口未限定为回环地址，请检查 sshd 的 GatewayPorts 设置。')
    aliases=[]
    previous_record=STATE/('mount-'+client+'.json')
    previous=json.loads(previous_record.read_text()) if previous_record.exists() else {}
    reapply_missing=recover and not previous and options.get('reapplyIfMissing') is True
    if reapply_missing:recover=False
    previous_targets={alias:target for alias,target,_ in recorded_mounts(client,previous)}
    previous_secret_lines=mount_secret_lines(client,previous.get('urls',[])) if not recover else []
    log('正在检查服务器目录…')
    for mapping in mappings:
        value=mapping.get('remote','');target=Path(value)
        if not target.is_absolute() or '..' in target.parts or not target.parent.resolve().is_relative_to(home()):raise OperationError('mount_target_invalid','挂载目标必须位于工作用户的主目录下。')
        if target==home():raise OperationError('mount_target_invalid','不能覆盖整个用户目录。')
        if str(target) in aliases:raise OperationError('mount_target_invalid','挂载目标不能重复。')
        if any(target.is_relative_to(Path(alias)) or Path(alias).is_relative_to(target) for alias in aliases):raise OperationError('mount_target_invalid','挂载目录不能相互包含，请选择独立的目录。')
        try:user_files('check_alias',str(target.relative_to(home())),destination=previous_targets.get(str(target),''))
        except Exception as error:raise OperationError('mount_target_invalid',str(error)) from error
        aliases.append(str(target))
    targets,path_registry,remembered_paths=mount_project_paths(client,aliases,previous_targets)
    if recover and (not previous or previous.get('aliases')!=aliases or not set(previous.get('paths',[])).issubset(set(targets))):raise OperationError('mount_target_invalid','原挂载记录不一致，已保留现有挂载，请检查后重新保存。')
    log('开始应用目录挂载配置…')
    existing_mounts=mounted_paths()
    if reapply_missing and existing_mounts.intersection(targets):
        raise OperationError('mount_target_invalid','挂载记录已丢失，但目录仍处于挂载状态。请先核对现有挂载。')
    urls=['http://127.0.0.1:'+str(port)+'/m'+str(i)+'/' for i in range(len(targets))]
    if recover and previous.get('urls')!=urls:raise OperationError('mount_target_invalid','原挂载通道已变化，未卸载现有目录，请人工检查。')
    # 先完成不会破坏旧挂载的目录、配置和 FUSE 检查，再卸载旧挂载。
    try:
        managed=Path('/mnt/safe-code');secure_root_directory(managed,0o755);managed=managed/a['username'];secure_root_directory(managed,0o755);managed=managed/client;secure_root_directory(managed,0o755)
        for target in targets:
            if target not in existing_mounts:secure_root_directory(target,0o755)
        directory=STATE/('mount-'+client);directory.mkdir(mode=0o700,exist_ok=True)
        config=directory/'davfs2.conf'
        write(config,'use_locks 0\ndelay_upload 0\ncache_size 1024\nconnect_timeout 10\nread_timeout 120\nretry 5\nmax_retry 30\nmax_upload_attempts 1000000\n',0o600)
        if not Path('/dev/fuse').exists():run(['modprobe','fuse'])
    except OperationError:raise
    except Exception as error:raise OperationError('access_denied','创建目录挂载环境失败：'+str(error)) from error
    uid=pwd.getpwnam(a['username']).pw_uid;gid=pwd.getpwnam(a['username']).pw_gid
    old_removed=False
    if not recover:
        try:remove_mounts({'clientId':client,'syncProjects':False})
        except Exception as error:raise OperationError('mount_failed','未能卸载原有目录：'+str(error)) from error
        old_removed=True
    record=STATE/('mount-'+client+'.json')
    mounted=[x for x in targets if x in existing_mounts] if recover else []
    try:
        if not recover:
            write_mount_secrets(client,urls,user,password)
            write(record,json.dumps({'paths':[],'targets':targets,'urls':urls,'aliases':aliases}),0o600)
        for target,url,alias in zip(targets,urls,aliases):
            if target in mounted:
                link_mount_alias(alias,target)
                continue
            target=Path(target)
            log('建立加密文件通道：'+str(target));mount_davfs(str(target),url,config,uid,gid)
            mounted.append(str(target));write(record,json.dumps({'paths':[x for x in targets if x in mounted],'targets':targets,'urls':urls,'aliases':aliases}),0o600)
            link_mount_alias(alias,str(target))
        if recover and previous.get('paths')!=targets:
            write(record,json.dumps({'paths':targets,'targets':targets,'urls':urls,'aliases':aliases}),0o600)
        # Keep legacy m0/m1 paths after unmount too, so upgrading retains IDs.
        write(path_registry,json.dumps(remembered_paths),0o600)
        warning=sync_cloud_mount_projects()
        return {'clientId':client,'paths':aliases,'managedPaths':targets,'cloudWarning':warning}
    except Exception as error:
        cleanup_error=None
        if not recover:
            try:remove_mounts({'clientId':client,'syncProjects':False})
            except Exception as cleanup:cleanup_error=cleanup
        if old_removed and cleanup_error is None:
            try:
                restored=restore_mounts(client,previous,previous_secret_lines)
                log('新挂载未完成，已恢复原目录挂载。' if restored else '新挂载未完成，已保留原目录记录，等待挂载守护恢复。')
            except Exception as restore_error:log('恢复原目录挂载未完成：'+str(restore_error))
        if cleanup_error is not None:
            code=error.code if isinstance(error,OperationError) else 'mount_failed'
            raise OperationError(code,str(error)+'\n清理未完成：'+str(cleanup_error)) from error
        raise

def start_job(request):
    operation=request.get('op')
    if operation not in LONG_OPERATIONS:raise RuntimeError('此操作不能作为后台安装任务。')
    job=secrets.token_hex(16);directory=STATE/'jobs'/job;directory.mkdir(mode=0o700,parents=True)
    request={**request,'background':False,'jobId':job}
    write(directory/'request.json',json.dumps(request),0o600)
    write(directory/'metadata.json',json.dumps({'jobId':job,'operation':operation,'created':time.time()}),0o600)
    for name in ['agent.py','network.py','socks_egress.py']:
        shutil.copy2(Path(__file__).parent/name,directory/name);(directory/name).chmod(0o600)
    write(directory/'output.log','',0o600)
    run(['systemd-run','--quiet','--collect','--unit=safe-code-job-'+job,'--property=Type=exec','--property=StandardOutput=append:'+str(directory/'output.log'),'--property=StandardError=append:'+str(directory/'output.log'),'/usr/bin/python3','-u',str(directory/'agent.py'),str(directory/'request.json')])
    return {'jobId':job,'operation':operation}

def job_directory(job):
    if not re.fullmatch('[a-f0-9]{32}',job):raise RuntimeError('后台任务标识无效。')
    directory=STATE/'jobs'/job
    if not directory.is_dir():raise RuntimeError('后台任务记录不存在。')
    return directory

def active_jobs():
    root=STATE/'jobs'
    if not root.exists():return []
    values=[]
    for directory in sorted(root.iterdir(),key=lambda p:p.stat().st_mtime,reverse=True)[:30]:
        if directory==JOB_DIR or not (directory/'metadata.json').exists() or (directory/'result.json').exists() or (directory/'error.json').exists():continue
        metadata=json.loads((directory/'metadata.json').read_text())
        status=run(['systemctl','is-active','safe-code-job-'+directory.name+'.service'],False).stdout.strip()
        if status in ['active','activating']:values.append({'jobId':directory.name,'operation':metadata['operation']})
    return values

def job_outcome(directory):
    value=directory/'result.json'
    failure=directory/'error.json'
    if value.is_file():return json.loads(value.read_text()),{}
    if failure.is_file():return None,json.loads(failure.read_text())
    return None,{}

def install_in_progress():
    try:
        with (STATE/'install.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
    except BlockingIOError:return True
    except FileNotFoundError:pass
    return False

def poll_job(job,offset):
    directory=job_directory(job);offset=max(0,int(offset));lines=[];next_offset=offset
    path=directory/'output.log'
    if path.exists():
        with path.open('rb') as f:
            f.seek(offset);data=f.read(131072)
        complete=data.rfind(b'\n')+1
        if complete:
            data=data[:complete];next_offset=offset+len(data)
            lines=[x for x in data.decode('utf-8',errors='replace').splitlines() if not x.startswith(('SC_RESULT:','SC_ERROR:','SC_ERROR_JSON:','SC_ERROR_CODE:'))]
    value,failure=job_outcome(directory)
    if value is None and not failure:
        try:status=run(['systemctl','is-active','safe-code-job-'+job+'.service'],False,timeout=8)
        except subprocess.TimeoutExpired:status=None
        # A job can write its result and exit between our first read and systemctl.
        value,failure=job_outcome(directory)
        if value is None and not failure and status is not None:
            metadata=json.loads((directory/'metadata.json').read_text())
            last_activity=max(metadata['created'],path.stat().st_mtime if path.is_file() else 0)
            inactive=status.returncode in [3,4] and status.stdout.strip() in ['inactive','failed','unknown']
            if inactive and time.time()-last_activity>15 and not install_in_progress():
                value,failure=job_outcome(directory)
                if value is None and not failure:
                    failure={'error':'服务器上的部署任务已停止，未写入结果。请检查实际安装状态后重试。'}
    error=failure.get('error')
    return {'lines':lines,'nextOffset':next_offset,'done':value is not None or error is not None,'value':value,'error':error,'errorCode':failure.get('code')}

def probe_egress_ip():
    if shutil.which('curl'):
        return run(['curl','--noproxy','*','-4','-fsS','--connect-timeout','5','--max-time','12','https://api.ipify.org']).stdout.strip()
    old_getaddrinfo=socket.getaddrinfo
    try:
        socket.getaddrinfo=lambda host,port,family=0,type=0,proto=0,flags=0:old_getaddrinfo(host,port,socket.AF_INET,type,proto,flags)
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('https://api.ipify.org',timeout=10) as response:
            return response.read(64).decode('ascii').strip()
    finally:socket.getaddrinfo=old_getaddrinfo

def main():
    global JOB_DIR
    require_debian_13() # 必须先检查系统，再创建任何目录或写入配置。
    if sys.argv[1]=='--list-directories':
        if os.geteuid()!=0:raise RuntimeError('需要安装管理员权限。')
        result(list_directories(json.loads(base64.b64decode(sys.argv[2]))));return
    if sys.argv[1]=='--poll':
        if os.geteuid()!=0:raise RuntimeError('需要安装管理员权限。')
        result(poll_job(sys.argv[2],sys.argv[3]));return
    request_path=Path(sys.argv[1])
    request=json.loads(request_path.read_text())
    if (request.get('op') == 'safe_code_api' and (request.get('options') or {}).get('cloudcli')
        and request_path.parent == Path(__file__).parent and re.fullmatch(r'request-[0-9a-f]{32}\.json', request_path.name)):
        request_path.unlink(missing_ok=True)
    if request.get('jobId'):JOB_DIR=job_directory(request['jobId'])
    op=request.get('op','inspect')
    if op in ('socks_probe','socks_enable'):
        Path(sys.argv[1]).unlink(missing_ok=True)
    if op=='inspect':result(inspect());return
    if op=='egress_probe':
        value=probe_egress_ip()
        result({'ip':str(ipaddress.IPv4Address(value))});return
    if os.geteuid()!=0:raise RuntimeError('安装需要 root 或免密 sudo 权限。')
    if op=='socks_status':
        import socks_egress
        result(socks_egress.status());return
    if op=='socks_probe':
        import socks_egress
        if socks_egress.load_state():raise RuntimeError('请先停用已配置的 SOCKS5 出口。')
        result(socks_egress.probe(socks_egress.parse_proxy((request.get('options') or {}).get('proxyUrl'))));return
    if op=='desktop_public':result(prepare_public_desktop(request.get('options') or {}));return
    if op=='desktop_credentials':result(read_public_desktop_credentials(request.get('options') or {}));return
    if op=='desktop_account':
        require_desktop_services()
        result(account());return
    if op=='account_info':result(account());return
    if op=='list_directories':result(list_directories(request.get('options') or {}));return
    if op=='create_directory':result(create_directory(request.get('options') or {}));return
    if op=='safe_code_api_repair':
        options=request.get('options') or {}
        if options.get('action') not in ('repair','cleanup') or options.get('accepted') is not True:
            raise ValueError('请先确认故障修复范围。')
        secure_root_directory(STATE,0o700)
        result(start_job(request) if request.get('background') else safe_code_api(options));return
    if op=='safe_code_api':result(safe_code_api(request.get('options') or {}));return
    if op=='desktop_login_probe':
        options=request.get('options') or {};path=Path('/var/log/xrdp-sesman.log');size=path.stat().st_size if path.exists() else 0
        offset=options.get('offset',size)
        if not isinstance(offset,int) or offset<0 or offset>size:offset=size
        lines=''
        if path.exists():
            with path.open('rb') as f:
                f.seek(offset);lines=f.read(131072).decode('utf-8',errors='replace')
        user=account()['username']
        success=any(('++ created session' in line or '++ reconnected session' in line or 'Session started successfully' in line or 'Access permitted for user' in line) and (user in line) for line in lines.splitlines())
        result({'offset':size,'loggedIn':success});return
    secure_root_directory(STATE,0o700)
    write('/etc/needrestart/conf.d/99-safe-code.conf', '$nrconf{override_rc}->{qr(^(?:ssh|xrdp(?:-sesman)?)(?:\\.service)?$)} = 0;\n')
    secure_root_directory('/opt/safe-code',0o755)
    if request.get('background'):
        result(start_job(request));return
    with (STATE/'install.lock').open('w') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise OperationError('deployment_busy','另一个部署正在运行，请等待完成。')
        options=request.get('options') or {}
        if options.get('password'):REDACTIONS.append(options['password'])
        if op in ('socks_enable','socks_disable'):
            import network,socks_egress
            with network.transaction_lock():
                if op=='socks_enable':
                    proxy=socks_egress.parse_proxy(options.get('proxyUrl'))
                    if not shutil.which('nft'):apt(['nftables'])
                    result(socks_egress.enable(proxy));return
                result(socks_egress.disable());return
        if op.startswith('ip_'):
            import network
            if op=='ip_prepare':
                if (STATE/'socks-egress.json').exists():raise RuntimeError('请先停用开发模式的 SOCKS5 出口，再更换已绑定的 IP。')
                apt(['nftables','curl']);result(network.prepare(options));return
            if op=='ip_apply':result(network.schedule_apply(options['token']));return
            if op=='ip_commit':result(network.commit(options['token']));return
            if op=='ip_rollback':result(network.rollback(options['token']));return
            raise RuntimeError('未知网络操作。')
        if op=='codex_bridge':result(codex_bridge(options));return
        if op=='host_bridge':result(host_bridge(options));return
        if op=='mount_apply':result(apply_mounts(options));return
        if op=='mount_recover':result(apply_mounts(options,recover=True));return
        if op=='mount_remove':result(remove_mounts(options));return
        if op=='desktop_scale':
            raw_scale=options.get('scale',100)
            if isinstance(raw_scale,bool) or isinstance(raw_scale,float):
                raise RuntimeError('不支持的桌面缩放比例，仅支持 100、150 或 200。')
            try:scale_value=int(raw_scale)
            except (TypeError,ValueError):raise RuntimeError('不支持的桌面缩放比例，仅支持 100、150 或 200。')
            result(apply_desktop_scale(scale_value,live=True));return
        mapping={'account':setup_account,'localization':setup_locale,'desktop':setup_desktop,'chrome':setup_chrome,'input':setup_input,'input_remove':remove_input,'claude':setup_claude,'ssh':setup_ssh,'mount_install':install_mount,'cloud':setup_cloud,'cloud_public':setup_cloud_public,'cloud_setup':setup_cloud_onboarding}
        if op not in mapping:raise RuntimeError('未知部署操作。')
        log('开始部署：'+op)
        if (op=='account' and not read_config()) or op in ['localization','desktop','chrome','input','claude','cloud','mount_install']:
            prepare_system()
        mapping[op](options)
        result(inspect())

if __name__=='__main__':
    try:main()
    except Exception as error:
        message=str(error)
        for secret in REDACTIONS:
            if secret:message=message.replace(secret,'[已隐藏]')
        if JOB_DIR is not None:write(JOB_DIR/'error.json',json.dumps({'error':message,'code':error_code(error)},ensure_ascii=False),0o600)
        print('SC_ERROR_CODE:'+error_code(error),flush=True)
        print('SC_ERROR_JSON:'+json.dumps(message,ensure_ascii=False),flush=True);sys.exit(1)
