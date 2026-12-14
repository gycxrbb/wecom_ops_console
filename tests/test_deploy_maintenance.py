import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts/deploy'))
from maintenance import DAY, expired_archives, locked, removable_image

IMAGE='sha256:'+'a'*64


class ImageRetentionTests(unittest.TestCase):
    def test_only_exact_untagged_unreferenced_image_is_eligible(self):
        self.assertTrue(removable_image({'Id':IMAGE,'RepoTags':None},IMAGE,set(),set()))
        for info in [{'Id':'sha256:'+'b'*64},{'Id':IMAGE,'RepoTags':['wecom-ops-console:rollback-b85d526']},
                     {'Id':IMAGE,'RepoDigests':['other@sha256:'+'f'*64]}]:
            self.assertFalse(removable_image(info,IMAGE,set(),set()))

    def test_protected_and_stopped_container_images_are_retained(self):
        self.assertFalse(removable_image({'Id':IMAGE},IMAGE,{IMAGE},set()))
        self.assertFalse(removable_image({'Id':IMAGE},IMAGE,set(),{IMAGE}))


@unittest.skipUnless(os.name=='posix' and os.geteuid()==0,'root-owned Linux retention fixture')
class FilesystemRetentionTests(unittest.TestCase):
    def test_archive_policy_protects_latest_two_rollback_and_unrelated_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            now=time.time()
            def create(commit, age):
                path=root/(commit+'-'+'f'*32)
                path.mkdir()
                file=path/'release.tar'
                file.write_bytes(b'fixture')
                for item in (path,file):
                    os.utime(str(item),(now-age*DAY,now-age*DAY))
                return path
            current=create('a'*40,9)
            previous=create('b'*40,15)
            newest=create('c'*40,1)
            expired=create('d'*40,12)
            recent=create('e'*40,3)
            unrelated=root/'user-uploads'
            unrelated.mkdir()
            unsafe=create('1'*40,12)
            (unsafe/'extra.txt').write_text('keep')
            result=expired_archives(root,{'commit':'a'*40,'previous_commit':'b'*40},now)
            self.assertEqual(result,[expired])
            self.assertTrue(all(p.exists() for p in [current,previous,newest,recent,unsafe,unrelated]))

    def test_shared_release_lock_prevents_maintenance(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'lock'
            with locked(path,shared=True):
                with self.assertRaises(BlockingIOError):
                    with locked(path):
                        self.fail('Maintenance acquired an active release lock')


if __name__=='__main__': unittest.main()
