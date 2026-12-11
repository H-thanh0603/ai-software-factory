"""Read-only inventory; does not run any provider executable or check accounts."""
import importlib.util
import json
import shutil
import sys

tools = {
    "git": ["git"],
    "codex": ["codex"],
    "antigravity_cli": ["agy"],
    "opencode": ["opencode"],
    "mistral_vibe": ["vibe"],
    "hermes": ["hermes"],
    "paradev_cli": ["paradev"],
}
found = {key: next((p for name in names if (p := shutil.which(name))), None)
         for key, names in tools.items()}
core = sys.version_info >= (3,10) and bool(found["git"]) and importlib.util.find_spec("sqlite3") is not None
print(json.dumps({"factory_local_ready": core, "python": sys.version.split()[0], "cli_paths": found,
                  "notes": ["null means not in PATH, not proof of no desktop app",
                            "No accounts, provider permissions, versions or quotas checked"]}, indent=2))
sys.exit(0 if core else 1)
