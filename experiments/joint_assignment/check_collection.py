"""Replay the two sealed collection studies using their original cold-start constructor."""
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from .compare_collection import ARCHIVE, read, require, sha

BASE_COMMIT = 'd6718bab853adc1ac7d39f25765eb09589e49154'
CONSTRUCTOR = 'models/routing/model_6/alns/construction.py'


def main():
    project = Path(__file__).resolve().parents[2]
    studies = [('audit_collection','m6_partial_20261217'),
               ('recheck_collection','m6_partial_repeat_20261217')]
    # V5 doesn't call the new pooled-van cold start, but the experiment
    # fingerprints the entire M6 tree. Replay an isolated copy of those bytes.
    code = read(ARCHIVE.parent/studies[0][1]/'plan.json')['source'][CONSTRUCTOR]
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for folder in ('tools','models','experiments'):
            shutil.copytree(project/folder,root/folder,ignore=shutil.ignore_patterns('__pycache__'))
        for folder in ('data','output'):
            (root/folder).symlink_to(project/folder,target_is_directory=True)
        path = root/CONSTRUCTOR
        if sha(path)!=code:
            path.write_bytes(subprocess.check_output(
                ['git','show',BASE_COMMIT+':'+CONSTRUCTOR],cwd=project))
        require(sha(path)==code, CONSTRUCTOR)
        for module,name in studies:
            subprocess.run([sys.executable,'-m','experiments.joint_assignment.'+module,
                            'output/experiments/'+name,'--check'],cwd=root,check=True)


if __name__=='__main__':
    main()
