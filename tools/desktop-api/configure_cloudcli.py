#!/usr/bin/env python3
"""Bind a CloudCLI project to the existing SafeCode Mac control tunnel."""

import argparse
from contextlib import contextmanager
import fcntl
import getpass
import hashlib
from http.client import HTTPConnection, HTTPException
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile

from desktop_gateway import (CLOUDCLI_CONFIG, CLOUDCLI_MODEL_ID, DEFAULT_CLOUDCLI_MODELS, DEFAULT_CLOUDCLI_PROJECT, CloudCliKeyRejected, GatewayError,
                             cloudcli_config, cloudcli_extended_context, cloudcli_requires_loopback,
                             cloudcli_web_login, cloudcli_web_origin, cloudcli_websocket,
                             load_cloudcli_config, verify_cloudcli_agent)
from host_control_mcp import ToolError, bridge_arguments, call_tool, mac_workspace_path


COMPONENT = '/opt/safe-code/desktop-api/host_control_mcp.py'
SERVER_NAME = 'safecode_host'
CLIENT_ID = re.compile(r'[a-f0-9]{20}')
MAX_SETTINGS_BYTES = 16 * 1024 * 1024
MANAGED_GATEWAY_STATE = Path('.local/state/safe-code-desktop-api')


def read_object(path, *, allow_missing=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if allow_missing:
            return None, {}
        raise
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
            raise ValueError('Configuration needs to be a regular file owned by the working account.')
        original = stream.read(MAX_SETTINGS_BYTES + 1)
    if len(original) > MAX_SETTINGS_BYTES:
        raise ValueError('CloudCLI configuration exceeds the supported file size.')
    data = json.loads(original)
    if not isinstance(data, dict):
        raise ValueError('CloudCLI configuration must contain a JSON object.')
    return original, data


def atomic_settings(path, value, expected):
    atomic_settings_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2)+'\n').encode('utf-8'), expected)


def atomic_settings_bytes(path, value, expected):
    original, _ = read_object(path, allow_missing=True)
    if original != expected:
        raise ValueError('Configuration changed during setup. Run the setup again.')
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as target:
        staged = Path(target.name)
        try:
            os.fchmod(target.fileno(), 0o600)
            target.write(value)
            target.flush()
            os.fsync(target.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def mcp_entry(target):
    roots = target.get('projectWorkspaces')
    scope = [roots[0], '--managed-project'] if roots else [target['workspace']]
    return {
        'type': 'stdio',
        'command': '/usr/bin/python3',
        'args': ['-I', '-B', COMPONENT, '--client-id', target['clientId'], '--workspace', *scope],
    }


def project_servers(settings, project, *, create=False):
    projects = settings.setdefault('claudeProjects', {}) if create else settings.get('claudeProjects', {})
    entry = projects.setdefault(project, {}) if create else projects.get(project, {})
    return entry.setdefault('mcpServers', {}) if create else entry.get('mcpServers', {})


def select_host(home, requested):
    if requested is not None:
        bridge_arguments(requested)
        return requested
    active = []
    for path in (home/'.ssh/safe-code-host').glob('*'):
        if CLIENT_ID.fullmatch(path.name):
            try:
                bridge_arguments(path.name)
            except ToolError:
                continue
            active.append(path.name)
    if len(active) != 1:
        raise ValueError('Enable SafeCode 本机远程控制. If several clients are configured, use --client-id to select one.')
    return active[0]


def cloudcli_auth_request(path, payload=None, token=None, *, port=3001):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer '+token
    connection = HTTPConnection('127.0.0.1', port, timeout=6)
    try:
        connection.request('GET' if payload is None else 'POST', path,
                           None if payload is None else json.dumps(payload), headers)
        with connection.getresponse() as response:
            value = json.loads(response.read(32768))
            if response.status != 200 or not isinstance(value, dict):
                raise ValueError()
            return value
    except (OSError, HTTPException, ValueError):
        raise ValueError('CloudCLI 未能完成账户授权，请检查服务状态后重试。') from None
    finally:
        connection.close()


def cloudcli_needs_setup(port=3001):
    status = cloudcli_auth_request('/api/auth/status', port=port)
    if type(status.get('needsSetup')) is not bool:
        raise ValueError('CloudCLI 未返回有效的首次配置状态。')
    return status['needsSetup']


GATEWAY_KEY_NAME = 'Safe Code Gateway'


def saved_gateway_key(pending_path, original, record, credentials, token, port):
    key = record.get('apiKey')
    if key:
        try:
            verify_cloudcli_agent({'apiKey': key, 'port': port})
            return key
        except CloudCliKeyRejected:
            pass
    created = cloudcli_auth_request('/api/settings/api-keys', {'keyName': GATEWAY_KEY_NAME},
                                    token, port=port)
    key = created.get('apiKey', {}).get('apiKey')
    if not isinstance(key, str) or not re.fullmatch(r'[!-~]{16,512}', key):
        raise ValueError('CloudCLI 未返回有效的新网关 Key，请检查 CloudCLI 版本后重试。')
    atomic_settings(pending_path, {**record, **credentials, 'apiKey': key}, original)
    verify_cloudcli_agent({'apiKey': key, 'port': port})
    return key


def authorize_cloudcli(pending_path, credentials, port, *, existing_login=None, configured_key=None, allow_register=True):
    credentials_from_request = credentials
    original, record = read_object(pending_path, allow_missing=True)
    needs_setup = cloudcli_needs_setup(port)
    if needs_setup and not allow_register:
        raise ValueError('请先在现有 CloudCLI 网页完成首次注册，再启用网关。')
    manual = credentials is not None or existing_login is not None
    if credentials is None and existing_login:
        credentials = existing_login
    if credentials is None and original is not None:
        credentials = {name: record[name] for name in ('username', 'password')}
        manual = record.get('manual') is True
        cloudcli_websocket()
        if needs_setup and manual:
            credentials = None
    if credentials is None:
        if not needs_setup:
            return None, None, False
        credentials = {'username': 'safecode-'+secrets.token_hex(4),
                       'password': secrets.token_urlsafe(24)}
        manual = False
    cloudcli_websocket()
    if needs_setup and manual:
        raise ValueError('CloudCLI 尚未注册。请先在网页上注册，再提交网页登录信息；也可以清空输入让 SafeCode 创建账号。')
    if not all(credentials.get(name) == record.get(name) for name in ('username', 'password')):
        record = {**credentials, 'manual': manual}
        if needs_setup:
            atomic_settings(pending_path, record, original)
            original, _ = read_object(pending_path)
    if needs_setup:
        login = cloudcli_auth_request('/api/auth/register', credentials, port=port)
        token = login.get('token')
        if (login.get('success') is not True or not isinstance(token, str)
                or login.get('user', {}).get('username') != credentials['username']):
            raise ValueError('CloudCLI 未确认新账户，请重试网关安装。')
    else:
        try:
            token = cloudcli_web_login(port, credentials)
        except GatewayError:
            if credentials_from_request is None:
                return None, None, False
            raise ValueError('CloudCLI 网页登录未通过，请检查用户名和密码后重试。') from None
    # A verified login for the same saved account can retain its working
    # upstream key. For an API-only configuration the key owner is unknown.
    if (configured_key and not record.get('apiKey') and existing_login and not needs_setup
            and existing_login.get('username') == credentials['username']):
        record = {**record, 'apiKey': configured_key}
    key = saved_gateway_key(pending_path, original, record, credentials, token, port)
    return key, credentials, not manual


def save_public_gateway_config(path, config, original, backup):
    if backup is not None and original is not None:
        atomic_settings_bytes(backup, original, None)
    atomic_settings(path, config, original)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return {'created': digest if original is None else None,
            **({'updated': digest} if backup is not None and original is not None else {})}


def rollback_public_gateway_config(path, digest, backup=None):
    with setup_lock(path.parent):
        original, _ = read_object(path, allow_missing=True)
        if original is None or hashlib.sha256(original).hexdigest() != digest:
            return
        if backup is None:
            path.unlink()
        else:
            saved, _ = read_object(backup)
            atomic_settings_bytes(path, saved, original)


def prepare_public_gateway(home, state, options, backup=None):
    """Verify saved credentials and use CloudCLI's loopback API to authorize new ones."""
    config_path = home/CLOUDCLI_CONFIG
    pending_path = config_path.with_name('cloudcli-gateway-onboarding.json')
    _, listener = read_object(state/'config.json', allow_missing=True)
    credentials = options.get('login')
    if credentials is not None and (not isinstance(credentials, dict)
            or credentials.keys() != {'username', 'password'}
            or any(not isinstance(value, str) or not 0 < len(value) <= 512 for value in credentials.values())):
        raise ValueError('请填写有效的 CloudCLI 网页用户名和密码。')
    with setup_lock(config_path.parent):
        original, original_config = read_object(config_path, allow_missing=True)
        config = load_cloudcli_config(home)
        questions = config['desktopQuestions'] if config else None
        trusted_ingress = config and cloudcli_requires_loopback(config)
        bind = listener.get('bind', '127.0.0.1' if trusted_ingress else '0.0.0.0')
        direct = not ipaddress.ip_address(bind).is_loopback
        if direct and trusted_ingress and (not credentials or config['hostControl'] or 'tokenFile' in (questions or {})):
            raise ValueError('公网直连需要启用 Desktop 工具审批，且不能绑定共享的工作站。')
        port = options.get('port', config['port'] if config else 3001)
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('CloudCLI 的本机监听端口无效。')
        if config and not options.get('apiKey') and credentials is None:
            try:
                verify_cloudcli_agent({**config, 'port': port})
                if direct and config['desktopToolApprovals']:
                    try:
                        cloudcli_web_login(port, questions)
                    except GatewayError:
                        return {'cloudcliKeyRequired': True, 'cloudcliLoginRequired': True}
                    cloudcli_websocket()
                saved = (save_public_gateway_config(config_path, {**original_config, 'port': port}, original, backup)
                         if port != config['port'] else {'created': None})
                return {'bind': bind, **saved, 'cloudcliAccount': None}
            except CloudCliKeyRejected:
                pass
        key = options.get('apiKey')
        if key and credentials is not None:
            raise ValueError('请选择一种 CloudCLI 授权方式。')
        show_account = False
        supplied_login = None
        if not key:
            existing_login = questions if questions and 'password' in questions else None
            key, supplied_login, show_account = authorize_cloudcli(pending_path, credentials, port,
                existing_login=existing_login, configured_key=config['apiKey'] if config and port==config['port'] else None,
                allow_register=options.get('allowRegister', True))
            if not key:
                return {'cloudcliKeyRequired': True}
        if config is None:
            project = home/DEFAULT_CLOUDCLI_PROJECT
            if not project.resolve().is_relative_to(home):
                raise ValueError('CloudCLI 项目目录必须位于 VPS 工作账户的主目录内。')
            project.mkdir(mode=0o700, parents=True, exist_ok=True)
            config = {'projectPath': str(project), 'port': port, 'models': list(DEFAULT_CLOUDCLI_MODELS)}
        config.update(apiKey=key, port=port)
        if supplied_login and not (questions and 'tokenFile' in questions):
            config['desktopQuestions'] = supplied_login
            if direct or original is None:
                config['desktopToolApprovals'] = True
        try:
            config = cloudcli_config(config)
        except ValueError:
            raise ValueError('CloudCLI API Key 或网关配置格式无效。') from None
        if not supplied_login:
            verify_cloudcli_agent(config)
            if direct and config['desktopToolApprovals']:
                try:
                    cloudcli_web_login(port, config['desktopQuestions'])
                except GatewayError:
                    return {'cloudcliKeyRequired': True, 'cloudcliLoginRequired': True}
                cloudcli_websocket()
        saved = save_public_gateway_config(config_path, {**original_config, **config}, original, backup)
    return {'bind': bind, **saved, 'cloudcliAccount': supplied_login if show_account else None,
            'finishOnboarding': supplied_login is not None}


@contextmanager
def setup_lock(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = directory.lstat()
    if mode.st_uid != os.getuid() or mode.st_mode & 0o077 or not stat.S_ISDIR(mode.st_mode):
        raise ValueError('The SafeCode configuration directory needs to be private to the working account.')
    fd = os.open(directory/'cloudcli-gateway.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def configure(args, home, config_path):
    original_config, old_config = read_object(config_path, allow_missing=True)
    origin = cloudcli_web_origin(args.web_origin if args.web_origin is not None else old_config.get('webOrigin'))
    default_project = home/DEFAULT_CLOUDCLI_PROJECT
    project = args.project or default_project
    if not project.is_absolute():
        raise ValueError('Use an absolute CloudCLI project directory on the VPS.')
    if args.project is None:
        project.mkdir(parents=True, mode=0o700, exist_ok=True)
    project = project.resolve(strict=True)
    if not project.is_dir() or not os.access(project, os.R_OK | os.X_OK):
        raise ValueError('The CloudCLI project directory must be accessible by the working account.')
    roots = list(dict.fromkeys([args.workspace, *args.allow_workspace]))
    if not 1 <= len(roots) <= 16 or any(not mac_workspace_path(root) or len(root) > 512
                                      or any(ord(char) < 32 for char in root) for root in roots):
        raise ValueError('Use an absolute folder on the Mac, such as /Users/example/Desktop.')
    models = list(dict.fromkeys(args.models))
    if not 1 <= args.port <= 65535 or not 1 <= len(models) <= 32 or any(not CLOUDCLI_MODEL_ID.fullmatch(model) or model.endswith('[1m]') for model in models):
        raise ValueError('Provide valid CloudCLI port and explicit Claude model IDs.')
    previous = old_config.get('hostControl')
    prior_project = old_config.get('projectPath')
    client = select_host(home, args.client_id)
    # Retain the previous identity field for session lookup across a workspace reconfiguration.
    legacy_workspace = (previous.get('workspace') if isinstance(previous, dict) and previous.get('clientId') == client
                        and prior_project == str(project) else None)
    target = {'clientId': client, 'workspace': legacy_workspace or roots[0], 'projectWorkspaces': roots}
    if args.allow_ssh_shell:
        target['allowSshShell'] = True
    if args.device_name:
        if len(args.device_name) > 100 or any(ord(char) < 32 for char in args.device_name):
            raise ValueError('Use a short device name.')
        target['deviceName'] = args.device_name
    for root in roots:
        result = call_tool(client, root, 'list_files', {'path': '.'})
        if not isinstance(result.get('entries'), list):
            raise ValueError('The existing Mac connection could not read a selected workspace.')
    key = getpass.getpass('CloudCLI API Key: ').strip() or old_config.get('apiKey', '')
    if not isinstance(key, str) or not re.fullmatch(r'[\x21-\x7e]{16,512}', key):
        raise ValueError('Enter the CloudCLI API Key generated in CloudCLI settings.')
    config = {'apiKey': key, 'port': args.port, 'projectPath': str(project), 'models': models, 'hostControl': target}
    if origin:
        config['webOrigin'] = origin
    extended = args.long_context_models
    if extended is None:
        extended = [model for model in old_config.get('extendedContextModels', []) if model in models]
    if cloudcli_extended_context(extended, models):
        config['extendedContextModels'] = extended
    if credentials := desktop_questions(args.desktop_questions, args.port, old_config):
        config['desktopQuestions'] = credentials
    set_desktop_tool_approvals(config, args.desktop_tool_approvals, old_config.get('desktopToolApprovals', False))
    claude_path = home/'.claude.json'
    original_claude, claude = read_object(claude_path)
    servers = project_servers(claude, str(project), create=True)
    expected = mcp_entry(target)
    current = servers.get(SERVER_NAME)
    is_old = prior_project == str(project) and isinstance(previous, dict) and current == mcp_entry(previous)
    if current is not None and current != expected and not is_old:
        raise ValueError('This CloudCLI project already has a different server named safecode_host.')
    if prior_project and prior_project != str(project) and isinstance(previous, dict):
        prior_servers = project_servers(claude, prior_project)
        if prior_servers.get(SERVER_NAME) == mcp_entry(previous):
            del prior_servers[SERVER_NAME]
    if args.allow_ssh_shell:
        servers.pop(SERVER_NAME, None)
    else:
        servers[SERVER_NAME] = expected
    atomic_settings(claude_path, claude, original_claude)
    try:
        atomic_settings(config_path, config, original_config)
    except Exception:
        # Restore only our own unchanged edit if the gateway settings failed.
        if original_claude is not None:
            new_original, new_claude = read_object(claude_path)
            if new_claude == claude:
                atomic_settings(claude_path, json.loads(original_claude), new_original)
        raise


def disable(home, config_path):
    original_config, config = read_object(config_path, allow_missing=True)
    if original_config is None:
        return
    target = config.get('hostControl')
    project = config.get('projectPath')
    claude_path = home/'.claude.json'
    if isinstance(target, dict) and isinstance(project, str):
        original, claude = read_object(claude_path, allow_missing=True)
        servers = project_servers(claude, project)
        if servers.get(SERVER_NAME) == mcp_entry(target):
            del servers[SERVER_NAME]
            atomic_settings(claude_path, claude, original)
    if read_object(config_path)[0] != original_config:
        raise ValueError('Gateway configuration changed during setup.')
    config_path.unlink()


def desktop_questions(enabled, port, config):
    if enabled is None:
        return config.get('desktopQuestions')
    if not enabled:
        return None
    cloudcli_websocket()
    username = input('CloudCLI web username: ').strip()
    password = getpass.getpass('CloudCLI web password: ')
    if not 0 < len(username) <= 512 or not 0 < len(password) <= 512:
        raise ValueError('Enter the existing CloudCLI web account credentials.')
    credentials = {'username': username, 'password': password}
    cloudcli_web_login(port, credentials)
    return credentials


def set_desktop_tool_approvals(config, enabled, previous=False):
    if enabled is True and not config.get('desktopQuestions'):
        raise ValueError('Enable the authenticated CloudCLI connection with --desktop-questions first.')
    if (previous if enabled is None else enabled) and config.get('desktopQuestions'):
        config['desktopToolApprovals'] = True
    else:
        config.pop('desktopToolApprovals', None)


def update_gateway_capabilities(path, args):
    original, config = read_object(path, allow_missing=True)
    port = config.get('port', 3001)
    if original is None or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Configure the CloudCLI gateway before enabling optional capabilities.')
    if args.long_context_models is not None:
        config['extendedContextModels'] = cloudcli_extended_context(args.long_context_models, config['models'])
    if args.desktop_questions is not None:
        credentials = desktop_questions(args.desktop_questions, port, config)
        if credentials is None:
            config.pop('desktopQuestions', None)
        else:
            config['desktopQuestions'] = credentials
    set_desktop_tool_approvals(config, args.desktop_tool_approvals, config.get('desktopToolApprovals', False))
    _, listener = read_object(path.parents[2]/MANAGED_GATEWAY_STATE/'config.json', allow_missing=True)
    if (listener.get('bind') is not None and not ipaddress.ip_address(listener['bind']).is_loopback
            and cloudcli_requires_loopback(config)):
        raise ValueError('公网直连网关需要启用 Desktop 工具审批，且不能绑定共享工作站或使用令牌文件。'
                         '请在 Safe Code 网关设置中授权，或使用 --desktop-questions --desktop-tool-approvals。未保存配置。')
    atomic_settings(path, config, original)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--disable', action='store_true', help='remove the CloudCLI binding')
    parser.add_argument('--project', type=Path, help='CloudCLI project directory on the VPS')
    parser.add_argument('--workspace', help='absolute path to the selected folder on the Mac')
    parser.add_argument('--allow-workspace', action='append', default=[], help='additional authorized Mac folder, repeat as needed')
    parser.add_argument('--allow-ssh-shell', action='store_true',
                        help='use the existing SafeCode SSH connection for authorized Mac projects')
    parser.add_argument('--device-name', help='display label for the selected Mac')
    parser.add_argument('--client-id', help='the existing SafeCode host control ID, if several exist')
    parser.add_argument('--port', type=int, default=3001, help='CloudCLI loopback listener port')
    parser.add_argument('--web-origin', help='external HTTPS origin of CloudCLI for conversation links')
    parser.add_argument('--desktop-questions', action=argparse.BooleanOptionalAction, default=None,
                        help='answer CloudCLI questions natively in Claude Desktop')
    parser.add_argument('--desktop-tool-approvals', action=argparse.BooleanOptionalAction, default=None,
                        help='use CloudCLI standard permissions and ask for one-time approvals in Claude Desktop')
    long_context = parser.add_mutually_exclusive_group()
    long_context.add_argument('--long-context-model', dest='long_context_models', action='append',
                              help='an allowed Claude model with verified 1M context access, repeat as needed')
    long_context.add_argument('--clear-long-context-models', dest='long_context_models', action='store_const', const=[],
                              help='remove 1M context capabilities from the gateway catalog')
    parser.add_argument('--model', dest='models', action='append', help='allowed Claude model ID; repeat for several')
    args = parser.parse_args()
    if not os.getuid():
        parser.error('run this command as the CloudCLI working account')
    capabilities_only = (args.desktop_questions is not None or args.desktop_tool_approvals is not None
                         or args.long_context_models is not None) and not (args.workspace or args.models)
    if not args.disable and not capabilities_only and not (args.workspace and args.models):
        parser.error('--workspace and at least one --model are required')
    home = Path.home()
    config_path = home/'.config/safe-code/cloudcli-gateway.json'
    try:
        with setup_lock(config_path.parent):
            if args.disable:
                disable(home, config_path)
            elif capabilities_only:
                update_gateway_capabilities(config_path, args)
            else:
                configure(args, home, config_path)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ToolError, GatewayError) as error:
        # Do not emit JSON decoder input, secrets, paths, or subprocess output.
        expected = type(error) in (ValueError, ToolError) or isinstance(error, GatewayError)
        parser.exit(1, (str(error) if expected else 'Unable to update the CloudCLI gateway configuration.')+'\n')
    print('CloudCLI backend disabled. Reopen or restart the SafeCode gateway to apply.' if args.disable
          else 'CloudCLI backend configured. Reopen or restart the SafeCode gateway to apply.')


if __name__ == '__main__':
    if len(sys.argv) in (2, 3) and sys.argv[1] == '--check-cloudcli' and os.getuid():
        try:
            port = int(sys.argv[2]) if len(sys.argv) == 3 else 3001
            if not 1 <= port <= 65535:
                raise ValueError()
            print(json.dumps({'needsSetup': cloudcli_needs_setup(port)}))
        except ValueError:
            sys.exit(1)
    elif len(sys.argv) == 2 and sys.argv[1] == '--finish-public-gateway' and os.getuid():
        config_path = Path.home()/CLOUDCLI_CONFIG
        with setup_lock(config_path.parent):
            config_path.with_name('cloudcli-gateway-onboarding.json').unlink(missing_ok=True)
    elif len(sys.argv) in (3, 4) and sys.argv[1] == '--rollback-public-gateway' and os.getuid():
        rollback_public_gateway_config(Path.home()/CLOUDCLI_CONFIG, sys.argv[2],
                                       Path(sys.argv[3]) if len(sys.argv) == 4 else None)
    elif len(sys.argv) == 2 and sys.argv[1] == '--validate-gateway-key' and os.getuid():
        try:
            config = load_cloudcli_config()
            if config is not None:
                verify_cloudcli_agent(config)
                login = config['desktopQuestions']
                if config['desktopToolApprovals'] and login and 'password' in login:
                    try:
                        cloudcli_web_login(config['port'], login)
                    except GatewayError:
                        print(json.dumps({'cloudcliKeyRequired': True, 'cloudcliLoginRequired': True}))
        except CloudCliKeyRejected:
            print(json.dumps({'cloudcliKeyRequired': True}))
        except GatewayError as error:
            print(json.dumps({'cloudcliBackendError': str(error)}))
    elif len(sys.argv) in (3, 4) and sys.argv[1] == '--prepare-public-gateway' and os.getuid():
        try:
            backup = Path(sys.argv[3]) if len(sys.argv) == 4 else None
            print(json.dumps(prepare_public_gateway(Path.home(), Path(sys.argv[2]), json.load(sys.stdin), backup)))
        except (ValueError, GatewayError) as error:
            print(json.dumps({'error': str(error)}))
        except (OSError, KeyError, TypeError, AttributeError):
            print(json.dumps({'error': '无法准备 CloudCLI 网关，请检查工作账户和配置文件的权限。'}))
    else:
        main()
