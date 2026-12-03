"""检查更新阶段与下载错误分类，避免依赖真实网络或修改本机软件包。"""
import hashlib,importlib.util,io,json,socket,subprocess,tempfile,unittest,urllib.error
from pathlib import Path
from unittest.mock import patch,Mock
spec=importlib.util.spec_from_file_location('agent',Path(__file__).resolve().parents[1]/'src/SafeCode.Core/Remote/agent.py');a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)
class Installation(unittest.TestCase):
    def test_only_a_healthy_private_xrdp_listener_can_survive_reconfiguration(self):
        private='LISTEN 0 2 127.0.0.1:3389 0.0.0.0:* users:(("xrdp",pid=118,fd=7))'
        public=private.replace('127.0.0.1:3389','0.0.0.0:3389')
        with patch.object(a,'active',return_value=True), patch.object(a,'run') as query, \
             patch.object(a,'desktop_tls_fingerprint',return_value='A'*64) as tls:
            for listing in ('',public,private+'\n'+public,private.replace('"xrdp"','"other"')):
                query.return_value.stdout=listing
                self.assertFalse(a.healthy_private_desktop_listener())
            tls.assert_not_called()
            query.return_value.stdout=private
            self.assertTrue(a.healthy_private_desktop_listener())
            tls.assert_called_once_with('127.0.0.1')
            tls.side_effect=ConnectionRefusedError()
            self.assertFalse(a.healthy_private_desktop_listener())

    def test_public_desktop_config_preserves_loopback_and_is_idempotent(self):
        initial = ('[Globals]\nport=tcp://127.0.0.1:3389\nsecurity_layer=negotiate\n'
                   '[Xorg]\nport=-1\n')
        public, previous = a.public_desktop_config(initial, '8.8.8.8')
        self.assertIsNone(previous)
        self.assertIn('port=tcp://127.0.0.1:3389 tcp://8.8.8.8:3389', public)
        self.assertIn('security_layer=tls', public)
        self.assertTrue(public.endswith('[Xorg]\nport=-1\n'))
        self.assertEqual(a.public_desktop_config(public, '8.8.8.8'), (public, '8.8.8.8'))
        moved, previous = a.public_desktop_config(public, '9.9.9.9')
        self.assertEqual(previous, '8.8.8.8')
        self.assertNotIn('8.8.8.8', moved)

    def test_public_desktop_config_keeps_admin_listener_untouched(self):
        custom = '[Globals]\nport=tcp://10.1.2.3:3389\nsecurity_layer=tls\n'
        with self.assertRaisesRegex(RuntimeError, '自定义监听配置'):
            a.public_desktop_config(custom, '8.8.8.8')

    def test_manual_public_desktop_is_recognized_and_reused_without_writes(self):
        for listen in ('tcp://0.0.0.0:3389', '3389', 'tcp://192.0.2.24:3389'):
            with self.subTest(listen=listen), tempfile.TemporaryDirectory() as folder:
                root=Path(folder)
                config=root/'xrdp.ini'
                initial=f'[Globals]\n;port=tcp://127.0.0.1:3389\nport = {listen}\nsecurity_layer=negotiate\n[Xorg]\nport=-1\n'
                config.write_text(initial)
                self.assertTrue(a.xrdp_desktop_addresses(a.xrdp_port_settings(initial)))
                request=root/'request.json'
                request.write_text(json.dumps({'op':'desktop_public'}))
                with patch.object(a,'XRDP_CONFIG',config), patch.object(a,'active',return_value=True), \
                     patch.object(a,'public_desktop_address',return_value=('203.0.113.24','192.0.2.24')), \
                     patch.object(a,'desktop_tls_fingerprint',return_value='A'*64) as handshake, \
                     patch.object(a,'read_config',return_value={'username':'workspace'}), \
                     patch.object(a,'write') as write, patch.object(a,'secure_root_directory') as secure, \
                     patch.object(a,'setup_public_desktop') as setup, patch.object(a,'result') as result, \
                     patch.object(a,'require_debian_13'), patch.object(a.os,'geteuid',return_value=0), \
                     patch('sys.argv',['agent.py',str(request)]):
                    a.main()
                result.assert_called_once_with({'ip':'203.0.113.24','port':3389,'username':'workspace',
                                                'certificateFingerprint':'A'*64})
                handshake.assert_called_once_with('192.0.2.24')
                write.assert_not_called()
                secure.assert_not_called()
                setup.assert_not_called()
                self.assertEqual(config.read_text(),initial)

    def test_credentials_are_available_without_probing_or_configuring_xrdp(self):
        with tempfile.TemporaryDirectory() as folder:
            request=Path(folder)/'request.json'
            request.write_text(json.dumps({'op':'desktop_credentials'}))
            with patch.object(a,'public_desktop_address',return_value=('203.0.113.24','192.0.2.24')), \
                 patch.object(a,'read_config',return_value={'username':'workspace','password':'fixture-only'}), \
                 patch.object(a,'prepare_public_desktop') as prepare, patch.object(a,'desktop_tls_fingerprint') as probe, \
                 patch.object(a,'result') as result, patch.object(a,'require_debian_13'), \
                 patch.object(a.os,'geteuid',return_value=0), patch('sys.argv',['agent.py',str(request)]):
                a.main()
            result.assert_called_once_with({'ip':'203.0.113.24','port':3389,'username':'workspace','password':'fixture-only'})
            prepare.assert_not_called()
            probe.assert_not_called()

    def test_wildcard_listener_falls_back_if_only_the_loopback_probe_is_reachable(self):
        refusal=ConnectionRefusedError(111,'Connection refused')
        with patch.object(a,'desktop_tls_fingerprint',side_effect=[refusal,'A'*64]) as probe:
            self.assertEqual(a.public_desktop_fingerprint('192.0.2.24',loopback_fallback=True),'A'*64)
        self.assertEqual([call.args[0] for call in probe.call_args_list],['192.0.2.24','127.0.0.1'])

    def test_unreachable_xrdp_returns_a_desktop_listener_error(self):
        with patch.object(a,'desktop_tls_fingerprint',side_effect=ConnectionRefusedError(111,'Connection refused')):
            with self.assertRaises(a.OperationError) as failure:
                a.public_desktop_fingerprint('192.0.2.24',loopback_fallback=True)
        self.assertEqual(failure.exception.code,'rdp_listener_unreachable')

    def test_managed_rdp_listener_can_become_ready_after_restart(self):
        refusal=ConnectionRefusedError(111,'Connection refused')
        with patch.object(a,'desktop_tls_fingerprint',side_effect=[refusal,'A'*64]) as probe, \
             patch.object(a.time,'sleep') as wait:
            self.assertEqual(a.public_desktop_fingerprint('192.0.2.24',restarting=True),'A'*64)
        self.assertEqual([call.args[0] for call in probe.call_args_list],['192.0.2.24','192.0.2.24'])
        wait.assert_called_once_with(.5)

    def test_desktop_status_uses_the_active_global_ipv4_port(self):
        for text in ('[Globals]\n;port=tcp://127.0.0.1:3389\nport=3390\n',
                     '[Xorg]\nport=tcp://0.0.0.0:3389\n',
                     '[Globals]\nport=tcp://0.0.0.0:3389\nport=3390\n'):
            self.assertFalse(a.xrdp_desktop_addresses(a.xrdp_port_settings(text)))
        self.assertEqual(a.xrdp_desktop_addresses(a.xrdp_port_settings(
            '[Globals]\nport=tcp://127.0.0.1:3389,tcp://192.0.2.24:3389\n')),
            {'127.0.0.1','192.0.2.24'})

    def test_hostname_failure_never_changes_existing_password(self):
        previous={'username':'workspace','password':'old-fixture','hostname':'old-host'}
        calls=[]
        def run(args,*positional,**kwargs):
            calls.append(args)
            if args[0]=='hostnamectl':raise RuntimeError('fixture hostname failure')
            return Mock(returncode=0)
        with patch.object(a,'read_config',return_value=previous),patch.object(a,'run',side_effect=run),patch.object(a,'write') as save:
            with self.assertRaisesRegex(RuntimeError,'hostname failure'):a.setup_account({'password':'new-fixture-password','hostname':'new-host'})
            self.assertFalse(any(c[0]=='chpasswd' for c in calls));save.assert_not_called()
    def test_password_changed_but_record_failed_is_reported_explicitly(self):
        previous={'username':'workspace','password':'old-fixture','hostname':'old-host'}
        with patch.object(a,'read_config',return_value=previous),patch.object(a,'run',return_value=Mock(returncode=0)) as run,patch.object(a,'write',side_effect=OSError('fixture full disk')):
            with self.assertRaisesRegex(RuntimeError,'密码已更新，但账户记录保存失败'):a.setup_account({'password':'new-fixture-password','hostname':'new-host'})
            calls=[c.args[0][0] for c in run.call_args_list];self.assertLess(calls.index('hostnamectl'),calls.index('chpasswd'))
    def claude_download(self,target,content=b'official fixture',digest=None,architecture='aarch64'):
        digest=digest or hashlib.sha256(content).hexdigest()
        platform={'aarch64':'linux-arm64','x86_64':'linux-x64'}[architecture]
        urls=[]
        def fetch(url,timeout):
            urls.append(url)
            if url.endswith('/stable'):return io.BytesIO(b'2.1.311\n')
            if url.endswith('/manifest.json'):return io.BytesIO(json.dumps({'platforms':{platform:{'checksum':digest}}}).encode())
            return io.BytesIO(content)
        with patch.object(a,'log'),patch('platform.machine',return_value=architecture),patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect=fetch
            value=a.download_claude(target)
        self.assertEqual(urls, ['https://downloads.claude.ai/claude-code-releases/stable',
            'https://downloads.claude.ai/claude-code-releases/2.1.311/manifest.json',
            f'https://downloads.claude.ai/claude-code-releases/2.1.311/{platform}/claude'])
        return value
    def test_vps_download_uses_vps_architecture_and_checks_official_digest(self):
        for architecture in ('aarch64','x86_64'):
            with self.subTest(architecture=architecture), tempfile.TemporaryDirectory() as folder:
                target=Path(folder)/'download'
                release=self.claude_download(target,architecture=architecture)
                self.assertEqual(target.read_bytes(),b'official fixture')
                self.assertEqual(release,'2.1.311')
    def test_vps_download_bad_digest_removes_file(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(RuntimeError,'校验失败'):
                self.claude_download(Path(folder)/'download',digest='0'*64)
            self.assertEqual(list(Path(folder).iterdir()),[])
    def test_vps_dns_failure_returns_stable_code(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(a,'log'),patch('platform.machine',return_value='x86_64'),patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect=urllib.error.URLError(socket.gaierror('fixture'))
            with self.assertRaises(a.OperationError) as error:a.download_claude(Path(folder)/'download')
            self.assertEqual(error.exception.code,'dns_failure');self.assertIn('VPS',str(error.exception))
            self.assertEqual(list(Path(folder).iterdir()),[])
    def test_vps_download_stream_failure_removes_partial_file(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(a,'log'),patch('platform.machine',return_value='x86_64'):
            response=Mock();response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
            response.read.side_effect=[b'partial',TimeoutError()]
            manifest=json.dumps({'platforms':{'linux-x64':{'checksum':'0'*64}}}).encode()
            with patch('urllib.request.build_opener') as opener:
                opener.return_value.open.side_effect=[io.BytesIO(b'2.1.311'),io.BytesIO(manifest),response]
                with self.assertRaises(a.OperationError) as error:a.download_claude(Path(folder)/'download')
            self.assertEqual(error.exception.code,'timeout');self.assertEqual(list(Path(folder).iterdir()),[])
    def test_vps_does_not_follow_download_redirects(self):
        url='https://downloads.claude.ai/claude-code-releases/stable'
        redirect=urllib.error.HTTPError(url,302,'fixture redirect',{},None)
        with tempfile.TemporaryDirectory() as folder,patch.object(a,'log'),patch('platform.machine',return_value='x86_64'),patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect=redirect
            with self.assertRaises(a.OperationError) as error:a.download_claude(Path(folder)/'download')
            self.assertEqual(error.exception.code,'package_fetch_failed')
            opener.return_value.open.assert_called_once_with(url,timeout=45)
            redirect_handler=opener.call_args.args[0]
            self.assertIsNone(redirect_handler.redirect_request(None,None,302,'',{},'https://example.test/'))
            self.assertEqual(list(Path(folder).iterdir()),[])
    def test_install_only_passes_vps_verified_file_to_work_user(self):
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as staging:
            def fetch(target):
                self.assertEqual(Path(staging),target.parent)
                target.write_bytes(b'verified')
                return '2.1.311'
            def user_files(action,path,**options):
                if action=='install_claude':
                    source=Path(options['source'])
                    self.assertEqual((path,source.read_bytes(),options['release']),('.local/bin/claude',b'verified','2.1.311'))
                    self.assertEqual(source.stat().st_mode&0o777,0o444)
                    self.assertEqual(source.parent.stat().st_mode&0o777,0o755)
                else:self.assertEqual((action,path),('append_unique','.profile'))
            with patch.object(a,'account'),patch.object(a,'apt'),patch.object(a,'log'),patch.object(a,'ensure_herdr'),patch.object(a,'home',return_value=Path(workspace)),patch.object(a,'version',return_value='2.1.311'),patch.object(a.tempfile,'TemporaryDirectory',return_value=Mock(__enter__=Mock(return_value=staging),__exit__=Mock())),patch.object(a,'download_claude',side_effect=fetch) as download,patch.object(a,'user_files',side_effect=user_files) as install:
                a.setup_claude({'claudePayload':'/tmp/unapproved'})
            download.assert_called_once_with(Path(staging)/'claude')
            self.assertEqual(install.call_count,2)
    def test_dns_error_is_chinese_and_has_stable_code(self):
        p=subprocess.CompletedProcess([],6,'','curl: (6) Could not resolve host: claude.ai\n'*4)
        with patch.object(a.subprocess,'run',return_value=p):
            with self.assertRaises(a.OperationError) as error:a.run(['curl','-fsSL','https://claude.ai/install.sh'])
        self.assertEqual(error.exception.code,'dns_failure');self.assertIn('claude.ai',str(error.exception));self.assertIn('DNS 域名解析失败',str(error.exception));self.assertNotIn('curl:',str(error.exception))
    def test_download_denial_is_not_mislabeled_as_dns(self):
        with patch.object(a.subprocess,'run',return_value=subprocess.CompletedProcess([],22,'','curl: (22) 403')):
            with self.assertRaises(a.OperationError) as error:a.run(['curl','https://claude.ai/install.sh'])
        self.assertEqual(error.exception.code,'package_fetch_failed')
    def test_updates_finish_before_marker_and_repeat_is_skipped(self):
        with tempfile.TemporaryDirectory() as d,patch.object(a,'STATE',Path(d)),patch.object(a,'log'),patch.object(a,'wait_package_manager') as wait,patch.object(a,'run',return_value=Mock(stdout='')),patch.object(a,'stream') as stream:
            a.prepare_system();wait.assert_called_once();self.assertEqual([x.args[0][-1] if 'upgrade' not in x.args[0] else 'upgrade' for x in stream.call_args_list],['update','upgrade'])
            self.assertTrue((Path(d)/'system-prepared.json').exists());a.prepare_system();self.assertEqual(stream.call_count,2)
    def test_update_failure_never_marks_preparation_done(self):
        with tempfile.TemporaryDirectory() as d,patch.object(a,'STATE',Path(d)),patch.object(a,'log'),patch.object(a,'wait_package_manager'),patch.object(a,'run',return_value=Mock(stdout='')),patch.object(a,'stream',side_effect=a.OperationError('dns_failure','DNS')):
            with self.assertRaises(a.OperationError):a.prepare_system()
            self.assertFalse((Path(d)/'system-prepared.json').exists())
    def test_background_job_schedules_install_instead_of_copying_a_payload(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve();scripts=root/'scripts';scripts.mkdir()
            modules={'agent.py','network.py','socks_egress.py'}
            for module in modules:
                (scripts/module).write_text('# '+module)
            with patch.object(a,'STATE',root/'state'),patch.object(a,'__file__',str(scripts/'agent.py')),patch.object(a,'run') as start,patch.object(a,'download_claude') as download:
                result=a.start_job({'op':'claude','options':None,'background':True})
            directory=root/'state/jobs'/result['jobId'];request=json.loads((directory/'request.json').read_text())
            self.assertEqual(request,{'op':'claude','options':None,'background':False,'jobId':result['jobId']})
            self.assertEqual({p.name for p in directory.iterdir()},modules|{'request.json','metadata.json','output.log'})
            for module in modules:
                self.assertEqual((directory/module).read_text(),(scripts/module).read_text())
                self.assertEqual((directory/module).stat().st_mode&0o777,0o600)
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0][-2:],[str(directory/'agent.py'),str(directory/'request.json')])
            download.assert_not_called()

if __name__=='__main__':unittest.main()
