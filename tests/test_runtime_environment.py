import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import owned_files as files
import release_owner
import runtime_environment as runtime


class RuntimeEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='pennix-runtime-test-');self.home=Path(self.temp.name)
        self.env=patch.dict(os.environ,{'HOME':str(self.home),'XDG_STATE_HOME':str(self.home/'state'),
            'XDG_DATA_HOME':str(self.home/'data'),'UV_PYTHON':'untrusted','UV_INDEX_URL':'https://invalid.test'})
        self.env.start();self.addCleanup(self.temp.cleanup);self.addCleanup(self.env.stop)
        self.source=self.home/'source';self.source.mkdir();(self.source/'VERSION').write_text('1.0.0\n')
        (self.source/'pennix').write_text('#!/bin/sh\nexit 0\n');(self.source/'pennix').chmod(0o700)
        for name in ['scripts','references','config','templates']:(self.source/name).mkdir()
        (self.source/'references/runtime-requirements.txt').write_text('fixed fixture lock\n')
        self.calls=[]
        def execute(command,**kwargs):
            self.calls.append((command,kwargs))
            if '-m' in command and 'venv' in command:
                target=Path(command[-1]);(target/'bin').mkdir(parents=True)
                (target/'bin/python').write_text('fixture interpreter '+str(len(self.calls)))
            if 'pip' in command:
                lock=Path(command[command.index('--python')+1]).parent.parent/'.lock'
                lock.write_text('');lock.chmod(0o666)
            return SimpleNamespace(returncode=0)
        self.run=patch.object(runtime.subprocess,'run',side_effect=execute);self.run.start();self.addCleanup(self.run.stop)

    def test_private_runtime_pins_python_hashes_and_ignores_external_uv_configuration(self):
        runtime.prepare(self.source)
        self.assertTrue(runtime.verify(self.source))
        self.assertEqual((self.source/'.runtime/.lock').stat().st_mode & 0o777,0o600)
        commands=[c for c,k in self.calls]
        self.assertIn('--copies',commands[0]);self.assertIn('--without-pip',commands[0])
        self.assertIn('--require-hashes',commands[1]);self.assertIn('--no-python-downloads',commands[1])
        self.assertIn('https://pypi.org/simple',commands[1])
        for _,kwargs in self.calls:
            self.assertNotIn('UV_INDEX_URL',kwargs['env']);self.assertNotIn('UV_PYTHON',kwargs['env'])
        count=len(self.calls);runtime.prepare(self.source);self.assertEqual(len(self.calls),count)
        (self.source/'.runtime/bin/python').write_text('changed')
        with self.assertRaises(runtime.RuntimeError):runtime.verify(self.source)

    def test_reentry_receipt_failure_restores_previous_runtime_and_active_identity(self):
        release_owner.install(self.source)
        current=(self.home/'.local/bin/pennix').resolve().parent
        manifest=current/runtime.MANIFEST
        record=files.read_json(manifest);record['python']='0'*64
        files.replace(manifest,files.json_bytes(record),files.read(manifest,private=True))
        receipt=release_owner._receipt_path()
        value=files.read_json(receipt);value['digest']=release_owner._installed_digest(current)
        files.replace(receipt,files.json_bytes(value),files.read(receipt,private=True))
        old=release_owner._installed_digest(current)
        original=files.replace
        def fail(path,*args,**kwargs):
            if path==receipt:raise OSError('injected receipt failure')
            return original(path,*args,**kwargs)
        with patch.object(files,'replace',side_effect=fail):
            with self.assertRaisesRegex(OSError,'injected'):release_owner.install(self.source)
        self.assertEqual(release_owner._installed_digest(current),old)
        self.assertEqual(release_owner._active_target(self.home/'.local/bin/pennix',current.parent),current)

    def test_same_release_recovery_after_rename_partial_build_and_sealed_build(self):
        release_owner.install(self.source)
        entry = self.home / ".local/bin/pennix"
        current = entry.resolve().parent
        manifest = current / runtime.MANIFEST
        for stop in ("before-rename", "partial-build", "before-manifest", "before-receipt"):
            with self.subTest(stop=stop):
                record = files.read_json(manifest)
                record["python"] = "0" * 64
                files.replace(manifest, files.json_bytes(record), files.read(manifest, private=True))
                receipt = release_owner._receipt_path()
                previous = files.read_json(receipt)
                previous["digest"] = release_owner._installed_digest(current)
                files.replace(receipt, files.json_bytes(previous), files.read(receipt, private=True))
                replace = os.replace
                write = files.replace
                runner = runtime.subprocess.run.side_effect

                def cut_rename(source, destination, *args, **kwargs):
                    if stop == "before-rename" and Path(destination).name == ".runtime-previous":
                        raise KeyboardInterrupt
                    return replace(source, destination, *args, **kwargs)

                def cut_build(command, **kwargs):
                    if stop == "partial-build" and "pip" in command:
                        raise KeyboardInterrupt
                    return runner(command, **kwargs)

                def cut_write(path, content, before, *args, **kwargs):
                    if content is not None and (stop == "before-manifest" and path == manifest
                                                or stop == "before-receipt" and path == receipt):
                        raise KeyboardInterrupt
                    return write(path, content, before, *args, **kwargs)

                with patch.object(os, "replace", side_effect=cut_rename), \
                        patch.object(files, "replace", side_effect=cut_write), \
                        patch.object(runtime.subprocess, "run", side_effect=cut_build):
                    with self.assertRaises(KeyboardInterrupt):
                        release_owner.install(self.source)
                self.assertEqual(release_owner.transaction_status()["operation"], "runtime")
                self.assertEqual(entry.resolve().parent, current)
                self.assertEqual(release_owner.install(self.source), "current 1.0.0")
                self.assertEqual(release_owner.transaction_status(), {"state": "idle"})
                self.assertEqual(release_owner._active_target(entry, current.parent), current)
                self.assertFalse((current / ".runtime-previous").exists())
        self.assertEqual(len(list(current.parent.parent.glob("runtime-interrupted-*"))), 1)

    def test_internal_venv_links_are_allowed_but_external_targets_and_writable_files_are_rejected(self):
        root=self.source/'.runtime';(root/'bin').mkdir(parents=True)
        executable=root/'bin/python';executable.write_text('interpreter');executable.chmod(0o700)
        link=root/'bin/python3';link.symlink_to('python')
        self.assertTrue(runtime.digest(root))
        executable.chmod(0o720)
        with self.assertRaisesRegex(runtime.RuntimeError,'权限'):runtime.digest(root)
        executable.chmod(0o700);link.unlink();link.symlink_to('/usr/bin/python3')
        with self.assertRaisesRegex(runtime.RuntimeError,'外部链接'):runtime.digest(root)


if __name__=='__main__':unittest.main()
