#!/usr/bin/env python3
"""Bootstrap entry; must not import the CLI or its not-yet-installed dependencies."""
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
import release_owner

if __name__ == "__main__":
    try:
        if not sys.argv[1:]:
            result = release_owner.install(Path(__file__).resolve().parents[1])
        elif sys.argv[1:] == ["uninstall", "--yes"]:
            result = release_owner.uninstall()
        elif sys.argv[1:2] == ["recover"] and len(sys.argv) >= 3:
            options = sys.argv[3:]
            if options in ([], ["--retain-previous"]):
                action = "retain-previous" if options else "release-recover"
                command = ["paseo-plugins", action, "--confirm", sys.argv[2]]
            elif (len(options) == 4 and options[0] == "--config" and Path(options[1]).is_absolute()
                  and options[2] == "--step" and options[3] in {
                      "pnpm:adopt", "codex-cli:upgrade", "copilot-cli:upgrade", "aoe:upgrade"}):
                resolution = "completed" if options[3] == "pnpm:adopt" else "not-started"
                command = ["recover", "--transaction", sys.argv[2], *options, "--resolve", resolution]
            else:
                raise release_owner.ReleaseError("recover requires an exact supported step and configuration")
            releases, entry = release_owner._locations()
            active = release_owner._active_target(entry, releases)
            if active is None:
                raise release_owner.ReleaseError("缺少可核验的活动发行；保留原事务")
            release_owner.runtime_environment.verify(active)
            python = active / ".runtime/bin/python"
            raise SystemExit(subprocess.run([python, "-E", "-B", str(Path(__file__).with_name("pennix.py")),
                *command, "--json"], check=False).returncode)
        else:
            raise release_owner.ReleaseError("usage: install_tool.py [uninstall --yes | recover TRANSACTION]")
        print(result)
    except (OSError, ValueError, release_owner.ReleaseError) as error:
        print(f"pennix install: {error}", file=sys.stderr)
        raise SystemExit(2)
