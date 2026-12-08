"""Build a deterministic native plugin archive. No install, git, network or license grant."""
from pathlib import Path
import gzip
import hashlib
import io
import tarfile

ROOT=Path(__file__).resolve().parents[1]
OUTPUT=ROOT/'dist'/'max-platform-0.1.15.tar.gz'

def build():
    sources=[]
    for name in ['__init__.py','plugin.yaml','pyproject.toml','README.md','PLAN.md','hermes_max','docs','deploy','examples','scripts','tests']:
        p=ROOT/name
        sources.extend([p] if p.is_file() else sorted(p.rglob('*')))
    files=[p for p in sources if p.is_file() and not p.is_symlink() and '__pycache__' not in p.parts and p.suffix not in {'.pyc','.sqlite3','.db','.log'}]
    OUTPUT.parent.mkdir(exist_ok=True)
    with OUTPUT.open('wb') as raw,gzip.GzipFile(filename='',fileobj=raw,mode='wb',mtime=0) as compressed,tarfile.open(fileobj=compressed,mode='w') as archive:
        for path in sorted(files):
            relative=path.relative_to(ROOT)
            if path.name.startswith('.env') or relative.is_absolute():raise ValueError('Unsafe package input')
            data=path.read_bytes()
            item=tarfile.TarInfo('max-platform/'+relative.as_posix())
            item.size=len(data);item.mtime=0;item.mode=0o644;item.uid=item.gid=0
            archive.addfile(item,io.BytesIO(data))
    digest=hashlib.sha256(OUTPUT.read_bytes()).hexdigest()
    OUTPUT.with_suffix(OUTPUT.suffix+'.sha256').write_text(digest+'  '+OUTPUT.name+'\n')
    print(str(OUTPUT));print('SHA256',digest);print('FILES',len(files))

if __name__=='__main__':build()
