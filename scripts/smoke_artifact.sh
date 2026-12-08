#!/usr/bin/env bash
# Unpack and verify only in this task's disposable scratch home.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARCHIVE="$(realpath "${1:-$ROOT/dist/max-platform-0.1.15.tar.gz}")"
SCRATCH="${MAX_TEST_SCRATCH:-${TMPDIR:-${XDG_CACHE_HOME:-$HOME/.cache}/hermes}/max-platform-tests}"
mkdir -p "$SCRATCH"
RUN="$(mktemp -d "$SCRATCH/artifact-smoke.XXXXXXXX")"
trap 'rm -rf -- "$RUN"' EXIT
python - "$ARCHIVE" "$RUN" <<'PY'
import hashlib,pathlib,sys,tarfile
archive=pathlib.Path(sys.argv[1]);target=pathlib.Path(sys.argv[2])
expected=archive.with_suffix(archive.suffix+'.sha256').read_text().split()[0]
actual=hashlib.sha256(archive.read_bytes()).hexdigest()
if actual!=expected:raise SystemExit('Archive checksum mismatch')
with tarfile.open(archive,'r:gz') as data:
 for member in data.getmembers():
  p=pathlib.PurePosixPath(member.name)
  if not member.isfile() or p.is_absolute() or '..' in p.parts or p.parts[0]!='max-platform':raise SystemExit('Unsafe archive member')
 data.extractall(target,filter='data')
print('VERIFIED_ARCHIVE_SHA256',actual)
PY
bash "$RUN/max-platform/scripts/run_tests.sh"
