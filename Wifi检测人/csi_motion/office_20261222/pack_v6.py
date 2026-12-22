"""Build a self-contained, read-only Python zipapp with calibrated link thresholds."""
import shutil
import tempfile
import zipapp
from replay_v6 import ROOT


def main():
    with tempfile.TemporaryDirectory() as temp:
        target = ROOT/'csi_v6.pyz'
        for name in ('walking_v6.py','run_v6.py'):
            shutil.copyfile(ROOT.parent/'dashboard'/name, temp+'/'+name)
        shutil.copyfile(ROOT/'v6_thresholds.json', temp+'/v6_thresholds.json')
        zipapp.create_archive(temp,target=target,interpreter='/usr/bin/env python3',main='run_v6:main')


if __name__=='__main__':
    main()
