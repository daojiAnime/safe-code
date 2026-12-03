#!/usr/bin/env python3
"""Exercise the real unprivileged directory helper in a temporary home."""
import importlib.util,json,os,subprocess,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch

root=Path(__file__).resolve().parent.parent
spec=importlib.util.spec_from_file_location('agent',root/'src/SafeCode.Core/Remote/agent.py')
agent=importlib.util.module_from_spec(spec);spec.loader.exec_module(agent)
class Targets(unittest.TestCase):
    def test_mount_target_code_reaches_remote_protocol(self):
        self.assertEqual(agent.error_code(agent.OperationError('mount_target_invalid','fixture')),'mount_target_invalid')
        self.assertEqual(agent.error_code(agent.OperationError('mount_failed','fixture')),'mount_failed')
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.base=Path(self.temp.name).resolve();self.home=self.base/'home';self.home.mkdir();self.destination=self.base/'managed';self.destination.mkdir()
    def helper(self,operation,relative,**kwargs):
        request={'operation':operation,'relative':relative,**kwargs}
        p=subprocess.run([sys.executable,'-I','-c',agent.USER_FILES],input=json.dumps(request),text=True,capture_output=True,env={**os.environ,'HOME':str(self.home)})
        if p.returncode:raise RuntimeError(p.stderr.strip().splitlines()[-1])
        return p
    def test_preflight_does_not_create_or_remove_directories(self):
        (self.home/'empty').mkdir()
        for name in ['empty','missing/subdir']:self.helper('check_alias',name,destination=str(self.destination))
        self.assertTrue((self.home/'empty').is_dir());self.assertFalse((self.home/'missing').exists())
    def test_nonempty_is_preserved(self):
        target=self.home/'project';target.mkdir();(target/'source.txt').write_text('keep')
        with self.assertRaisesRegex(RuntimeError,'服务器目录不是空目录'):self.helper('check_alias','project',destination=str(self.destination))
        self.assertEqual((target/'source.txt').read_text(),'keep')
    def test_managed_alias_can_be_validated_and_removed(self):
        self.helper('alias','shared',destination=str(self.destination));self.helper('check_alias','shared',destination=str(self.destination))
        self.helper('remove_alias','shared',destination=str(self.destination));self.assertTrue((self.home/'shared').is_dir());self.assertFalse((self.home/'shared').is_symlink())
    def test_foreign_symlink_is_preserved(self):
        (self.home/'shared').symlink_to(self.destination)
        with self.assertRaisesRegex(RuntimeError,'其他符号链接'):self.helper('check_alias','shared',destination=str(self.base/'other'))
        self.assertTrue((self.home/'shared').is_symlink())
    def test_parent_symlink_outside_home_is_rejected(self):
        (self.home/'outside').symlink_to(self.destination)
        with self.assertRaisesRegex(RuntimeError,'主目录之外'):self.helper('check_alias','outside/child',destination=str(self.destination))
    def test_invalid_target_does_not_remove_existing_mounts(self):
        target=self.home/'project';target.mkdir();(target/'source').write_text('keep')
        with patch.object(agent,'account',return_value={'username':'fixture'}),patch.object(agent,'home',return_value=self.home),patch.object(agent,'package_installed',return_value=True),patch.object(agent,'log'),patch.object(agent,'STATE',self.base),patch.object(agent,'user_files',side_effect=self.helper),patch.object(agent,'remove_mounts') as remove,patch.object(agent,'run',return_value=subprocess.CompletedProcess([],0,'127.0.0.1:12345','')):
            with self.assertRaises(agent.OperationError) as raised:agent.apply_mounts({'clientId':'a'*20,'port':12345,'username':'safecode','password':'b'*48,'mappings':[{'remote':str(target)}]})
            self.assertEqual(raised.exception.code,'mount_target_invalid')
            remove.assert_not_called()
    def test_create_empty_folder_and_reject_existing_without_touching_files(self):
        value=json.loads(self.helper('mkdir','Project-2026 中文').stdout);self.assertEqual(value['path'],str(self.home/'Project-2026 中文'));self.assertEqual(list(Path(value['path']).iterdir()),[])
        with self.assertRaisesRegex(RuntimeError,'同名'):self.helper('mkdir','Project-2026 中文')
    def test_create_folder_rejects_escape_and_path_as_name(self):
        with patch.object(agent,'home',return_value=self.home),patch.object(agent,'user_files',side_effect=self.helper):
            for name in ['../outside','a/b','..','a\\b']:
                with self.assertRaises(RuntimeError):agent.create_directory({'path':str(self.home),'name':name})
            value=agent.create_directory({'path':str(self.home),'name':'new-empty'});self.assertTrue(Path(value['path']).is_dir())
            (self.home/'link').symlink_to(self.destination)
            with self.assertRaises(RuntimeError):agent.create_directory({'path':str(self.home/'link'),'name':'escape'})
    def test_mount_cleanup_failure_does_not_hide_mount_failure(self):
        target=self.home/'project';target.mkdir()
        responses=[{'clientId':'a'*20,'paths':[]},RuntimeError('cleanup busy')]
        def remove(_options):
            value=responses.pop(0)
            if isinstance(value,Exception):raise value
            return value
        mounts=[];secrets=self.base/'secrets'
        def mount(args,**kwargs):
            mounts.append(args);return subprocess.CompletedProcess(args,1,'','mount failed: fixture')
        with patch.object(agent,'account',return_value={'username':'fixture'}),patch.object(agent,'home',return_value=self.home),patch.object(agent,'package_installed',return_value=True),patch.object(agent,'log'),patch.object(agent,'STATE',self.base),patch.object(agent,'SECRETS_PATH',secrets),patch.object(agent,'user_files',return_value=subprocess.CompletedProcess([],0,'','')),patch.object(agent,'remove_mounts',side_effect=remove),patch.object(agent,'mounted_paths',return_value=set()),patch.object(agent,'secure_root_directory'),patch.object(agent,'run',return_value=subprocess.CompletedProcess([],0,'127.0.0.1:12345','')),patch.object(agent.subprocess,'run',side_effect=mount),patch.object(agent.pwd,'getpwnam',return_value=type('Entry',(),{'pw_uid':1000,'pw_gid':1000})()):
            with self.assertRaises(agent.OperationError) as raised:agent.apply_mounts({'clientId':'a'*20,'port':12345,'username':'safecode','password':'b'*48,'mappings':[{'remote':str(target)}]})
            self.assertEqual(raised.exception.code,'mount_failed')
            self.assertIn('mount failed: fixture',str(raised.exception))
            self.assertIn('cleanup busy',str(raised.exception))
            self.assertEqual(len(mounts),1)

    def test_failed_new_mount_restores_previous_record_and_credentials(self):
        client='a'*20;target=self.home/'new-project';target.mkdir()
        old_target=self.base/'mnt/old/m0';old_target.mkdir(parents=True)
        alias=self.home/'shared';alias.mkdir()
        state=self.base/'state';state.mkdir(exist_ok=True)
        record=state/('mount-'+client+'.json')
        record.write_text(json.dumps({'paths':[str(old_target)],'urls':['http://127.0.0.1:41000/m0/'],'aliases':[str(alias)]}))
        config=state/('mount-'+client)/'davfs2.conf';config.parent.mkdir(parents=True,exist_ok=True);config.write_text('fixture')
        secrets=self.base/'davfs2.secrets'
        secrets.write_text('# safe-code-'+client+'\nhttp://127.0.0.1:41000/m0/ safecode '+'c'*48+'\n')
        calls=[]
        def remove(_options):
            if record.exists():record.unlink()
            if secrets.exists():
                lines=[line for line in secrets.read_text().splitlines() if line!='# safe-code-'+client and '41000' not in line]
                secrets.write_text('\n'.join(lines)+'\n')
            return {'clientId':client,'paths':[]}
        def mount(target,url,config,uid,gid):
            calls.append((str(target),url))
            if '42000' in url:raise agent.OperationError('mount_failed','new mount failed')
        with patch.object(agent,'account',return_value={'username':'fixture'}),patch.object(agent,'home',return_value=self.home),patch.object(agent,'package_installed',return_value=True),patch.object(agent,'log'),patch.object(agent,'STATE',state),patch.object(agent,'SECRETS_PATH',secrets),patch.object(agent,'user_files',return_value=subprocess.CompletedProcess([],0,'','')),patch.object(agent,'remove_mounts',side_effect=remove),patch.object(agent,'mounted_paths',return_value=set()),patch.object(agent,'secure_root_directory'),patch.object(agent,'mount_davfs',side_effect=mount),patch.object(agent,'run',return_value=subprocess.CompletedProcess([],0,'127.0.0.1:42000','')),patch.object(agent.pwd,'getpwnam',return_value=type('Entry',(),{'pw_uid':1000,'pw_gid':1000})()):
            with self.assertRaises(agent.OperationError) as raised:agent.apply_mounts({'clientId':client,'port':42000,'username':'safecode','password':'d'*48,'mappings':[{'remote':str(target)}]})
            self.assertEqual(raised.exception.code,'mount_failed')
        restored=json.loads(record.read_text())
        self.assertEqual(restored['aliases'],[str(alias)])
        self.assertEqual(restored['paths'],[str(old_target)])
        self.assertIn('41000',secrets.read_text())
        self.assertIn((str(old_target),'http://127.0.0.1:41000/m0/'),calls)

    def test_busy_unmount_restores_only_removed_paths_with_their_original_urls(self):
        from types import SimpleNamespace
        client='b'*20
        targets=[str(self.destination/name) for name in ('p0','p1','p2')]
        aliases=[str(self.home/name) for name in ('first','second','third')]
        urls=['http://127.0.0.1:41000/m'+str(index)+'/' for index in range(3)]
        # The first mapping is already missing. The third can unmount, the second is busy.
        old={'paths':targets[1:],'aliases':aliases,'urls':urls,'targets':targets}
        record=self.base/('mount-'+client+'.json')
        record.write_text(json.dumps(old))
        mounted=set(targets[1:])
        def unmount(args,**kwargs):
            target=args[-1]
            if target==targets[1]:return subprocess.CompletedProcess(args,32,'','target is busy')
            mounted.remove(target)
            return subprocess.CompletedProcess(args,0,'','')
        def restore(target,url,*args):
            self.assertEqual((target,url),(targets[2],urls[2]))
            mounted.add(target)
        with patch.object(agent,'STATE',self.base),patch.object(agent,'log'),patch.object(agent,'account',return_value={'username':'fixture'}),patch.object(agent.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=1000,pw_gid=1000)),patch.object(agent.os.path,'ismount',side_effect=mounted.__contains__),patch.object(agent.subprocess,'run',side_effect=unmount),patch.object(agent.time,'sleep'),patch.object(agent,'mount_channel_alive',return_value=True),patch.object(agent,'mount_holders',return_value=[]),patch.object(agent,'mount_davfs',side_effect=restore) as restored,patch.object(agent,'user_files') as alias:
            with self.assertRaisesRegex(RuntimeError,'target is busy'):agent.remove_mounts({'clientId':client})
        self.assertEqual(mounted,set(targets[1:]))
        self.assertEqual(json.loads(record.read_text()),old)
        restored.assert_called_once()
        alias.assert_not_called()

    def test_partial_legacy_mount_uses_saved_alias_mapping(self):
        client='c'*20
        aliases=[str(self.home/'first'),str(self.home/'second')]
        targets=['/mnt/safe-code/fixture/'+client+'/m'+str(i) for i in range(2)]
        urls=['http://127.0.0.1:41000/m'+str(i)+'/' for i in range(2)]
        (self.base/('mount-project-paths-'+client+'.json')).write_text(json.dumps(dict(zip(aliases,targets))))
        with patch.object(agent,'STATE',self.base),patch.object(agent,'account',return_value={'username':'fixture'}):
            rows=agent.recorded_mounts(client,{'aliases':aliases,'paths':targets[1:],'urls':urls})
        self.assertEqual(rows,list(zip(aliases,targets,urls)))

    def test_unmount_retries_transient_busy_then_succeeds(self):
        busy=subprocess.CompletedProcess([],32,'','umount: /mnt/x: target is busy')
        done=subprocess.CompletedProcess([],0,'','')
        with patch.object(agent.subprocess,'run',side_effect=[busy,done]) as fake,patch.object(agent.time,'sleep'):
            agent.unmount_target('/mnt/x','http://127.0.0.1:41000/m0/')
        self.assertEqual(fake.call_count,2)
        self.assertEqual(fake.call_args.args[0],['umount','/mnt/x'])
    def test_unmount_names_holder_processes_when_channel_is_alive(self):
        busy=subprocess.CompletedProcess([],32,'','umount: /mnt/x/m0: target is busy')
        with patch.object(agent.subprocess,'run',return_value=busy) as fake,patch.object(agent.time,'sleep'),patch.object(agent,'mount_channel_alive',return_value=True),patch.object(agent,'mount_holders',return_value=[(4321,'code-server','/mnt/x/m0')]):
            with self.assertRaisesRegex(RuntimeError,'4321 code-server'):agent.unmount_target('/mnt/x/m0','http://127.0.0.1:41000/m0/')
        self.assertEqual(fake.call_count,3)
        self.assertNotEqual(fake.call_args.args[0][0],'pkill')
    def test_unmount_forces_detached_mount_after_channel_lost(self):
        calls=[]
        def fake(args,**kwargs):
            calls.append(args)
            if args[:3]==['umount','-i','-l']:return subprocess.CompletedProcess(args,0,'','')
            if args[0]=='pkill':return subprocess.CompletedProcess(args,0,'','')
            return subprocess.CompletedProcess(args,32,'','umount: /mnt/x/m0: target is busy')
        with patch.object(agent.subprocess,'run',side_effect=fake),patch.object(agent.time,'sleep'),patch.object(agent,'mount_channel_alive',return_value=False),patch.object(agent.os.path,'ismount',return_value=False):
            agent.unmount_target('/mnt/x/m0','http://127.0.0.1:41000/m0/')
        self.assertIn(['umount','-i','-l','/mnt/x/m0'],calls)
        self.assertIn(['pkill','-f','mount\\.davfs.*/mnt/x/m0'],calls)
    def test_unmount_forces_after_hung_umount_with_live_channel(self):
        calls=[]
        def fake(args,**kwargs):
            calls.append(args)
            if args[0]=='umount' and len(args)==2:raise subprocess.TimeoutExpired(args,45)
            return subprocess.CompletedProcess(args,0,'','')
        with patch.object(agent.subprocess,'run',side_effect=fake),patch.object(agent.time,'sleep'),patch.object(agent,'mount_channel_alive',return_value=True),patch.object(agent.os.path,'ismount',return_value=False):
            agent.unmount_target('/mnt/x/m0','http://127.0.0.1:41000/m0/')
        self.assertIn(['umount','-i','-l','/mnt/x/m0'],calls)
        self.assertEqual(sum(1 for args in calls if args[0]=='umount' and len(args)==2),1)
    def test_force_unmount_falls_back_when_helper_keeps_mount_busy(self):
        calls=[]
        def fake(args,**kwargs):
            calls.append(args)
            if args[0]=='fusermount3':return subprocess.CompletedProcess(args,0,'','')
            return subprocess.CompletedProcess(args,32,'','umount: /mnt/x/m0: target is busy')
        mounted=[True,False]
        with patch.object(agent.subprocess,'run',side_effect=fake),patch.object(agent.os.path,'ismount',side_effect=lambda path:mounted.pop(0)):
            released,detail=agent.force_unmount('/mnt/x/m0')
        self.assertTrue(released)
        self.assertEqual(calls,[['umount','-i','-l','/mnt/x/m0'],['fusermount3','-u','-z','/mnt/x/m0']])
        self.assertIn('target is busy',detail)
    def test_stale_davfs_falls_back_to_channel_url(self):
        calls=[]
        def fake(args,**kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args,1,'','')
        with patch.object(agent.subprocess,'run',side_effect=fake):
            agent.stop_stale_davfs('/mnt/x/m0','http://127.0.0.1:41000/m0/')
        self.assertEqual(len(calls),2)
        self.assertIn('41000',calls[1][2])
    def test_remove_mounts_unmounts_newest_first_with_matching_urls(self):
        client='a'*20;state=self.base/'state';state.mkdir(exist_ok=True)
        aliases=[str(self.home/'first'),str(self.home/'second')]
        (state/('mount-'+client+'.json')).write_text(json.dumps({'paths':['/mnt/x/m0','/mnt/x/p1'],'targets':['/mnt/x/m0','/mnt/x/p1'],'urls':['http://127.0.0.1:41000/m0/','http://127.0.0.1:41000/m1/'],'aliases':aliases}))
        seen=[]
        with patch.object(agent,'STATE',state),patch.object(agent,'SECRETS_PATH',self.base/'missing-secrets'),patch.object(agent,'home',return_value=self.home),patch.object(agent,'user_files',return_value=subprocess.CompletedProcess([],0,'','')),patch.object(agent.os.path,'ismount',return_value=True),patch.object(agent,'unmount_target',side_effect=lambda target,url:seen.append((target,url))):
            agent.remove_mounts({'clientId':client,'syncProjects':False})
        self.assertEqual(seen,[('/mnt/x/p1','http://127.0.0.1:41000/m1/'),('/mnt/x/m0','http://127.0.0.1:41000/m0/')])
        self.assertFalse((state/('mount-'+client+'.json')).exists())

if __name__=='__main__':unittest.main()
