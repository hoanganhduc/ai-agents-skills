#!/bin/bash -p
set -euo pipefail

# The shared runner validates the command and selects a trusted interpreter.
test -n "${AAS_RUNTIME_COMMAND_PATH:-}" && test -n "${AAS_RUNTIME_PYTHON:-}" || {
  printf 'Use the managed run_skill.sh launcher for Zenodo.\n' >&2
  exit 127
}
exec "$AAS_RUNTIME_PYTHON" -I -B -c '
import os, stat, sys, types
from pathlib import Path
root = Path(os.environ["AAS_RUNTIME_COMMAND_PATH"]).parent
for name in ("zenodo_package", "zenodo_api", "zenodo_submit"):
    path = root / (name + ".py")
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
                    or info.st_mode & 0o022 or (info.st_uid and info.st_nlink != 1)):
                raise OSError()
            source = stream.read()
    except OSError:
        print("Zenodo requires trusted managed helpers", file=sys.stderr)
        sys.exit(127)
    module = types.ModuleType(name)
    module.__file__ = str(path)
    sys.modules[name] = module
    exec(compile(source, str(path), "exec"), module.__dict__)
sys.argv[0] = str(path)
sys.exit(module.main())
' "$@"
