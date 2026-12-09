"""Exercise the real Bash control flow with mocked service/build commands."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

OPS = Path(__file__).parents[1]
BASH = "C:/Program Files/Git/bin/bash.exe" if os.name == "nt" else shutil.which("bash")


@unittest.skipUnless(BASH and Path(BASH).exists(), "Bash required")
class ShellTests(unittest.TestCase):
    def run_bash(self, script):
        return subprocess.run([BASH, "-s"], input=script, text=True, capture_output=True, timeout=20)

    def test_missing_systemd_unit_is_allowed_but_bus_failure_is_not(self):
        source = (OPS / "ci-deploy-remote.sh").read_text()
        functions = source[source.index("unit_state() {"):source.index("report_unit() {")]
        for state, code, expected in [("LoadState=not-found", 1, 0), ("", 1, 1), ("LoadState=loaded", 0, 0)]:
            with self.subTest(state=state):
                result = self.run_bash(f"set -eu\nunit=test\nsystemctl() {{ echo '{state}'; return {code}; }}\n" + functions + "\nunit_state\n")
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_remote_status_reports_deployed_only_for_healthy_matching_release(self):
        source = (OPS / "ci-deploy-remote.sh").read_text()
        sha = "a" * 40
        fixtures = '''
systemctl() {
    printf '%s\\n' LoadState=loaded ActiveState=active SubState=exited ExecMainStatus=0
}
readlink() { echo "/srv/vault/releases/$RELEASE"; }
curl() { echo '{}'; }
jq() { cat >/dev/null; return "$HEALTH"; }
'''
        for release, health, expected in [(sha, 0, "deployed"), (sha, 1, "failed"), ("old", 0, "failed")]:
            with self.subTest(release=release, health=health):
                script = f"RELEASE={release}\nHEALTH={health}\n" + fixtures
                result = self.run_bash(script + f"\nset -- status {sha}\n" + source)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f"VAULT_RESULT={expected}", result.stdout)

    def test_activation_recovery(self):
        source = (OPS / "deploy.sh").read_text()
        definitions, main = source.split("\npreflight\n", 1)
        # Use a fixture current pointer without requiring Windows symlink rights.
        main = main.replace('[[ -L "${CURRENT}" ]]', '[[ -f "${CURRENT}" ]]')
        cases = {"success": 0, "health": 1, "activate": 1, "die": 1, "term": 143, "build": 1}
        for mode, expected in cases.items():
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(dir=OPS) as tmp:
                root = Path(tmp).as_posix()
                fixtures = r'''
SHARED="$TEST_ROOT/shared"
RELEASES="$TEST_ROOT/releases"
CURRENT="$TEST_ROOT/current"
mkdir -p "$SHARED" "$RELEASES/old" "$RELEASES/new"
touch "$RELEASES/old/.complete" "$CURRENT"
preflight() { :; }
flock() { :; }
readlink() { echo "$RELEASES/old"; }
git() { if [[ "$*" == *rev-parse* ]]; then echo new; fi; }
build_release() { [[ "$MODE" != build ]]; }
sudo() { return 1; } # Even journal access failure must not prevent rollback.
record_versions() { :; }
prune_releases() { :; }
activate() {
    echo "$1" >> "$TEST_ROOT/activated"
    if [[ "$1" == "$RELEASES/new" ]]; then
        [[ "$(cat "$SHARED/previous-release")" == "$RELEASES/old" ]] || exit 99
        case "$MODE" in
            activate) return 1;;
            die) die 'activation aborted';;
            term) kill -TERM $$;;
        esac
    fi
    ACTIVE="$1"
}
health_ok() { [[ "$MODE" != health || "$ACTIVE" == "$RELEASES/old" ]]; }
'''
                script = definitions + f"\nTEST_ROOT='{root}'\nMODE={mode}\n" + fixtures + "\npreflight\n" + main
                result = self.run_bash(script)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                activated = Path(tmp) / "activated"
                calls = activated.read_text().splitlines() if activated.exists() else []
                names = [line.rsplit("/", 1)[-1] for line in calls]
                self.assertEqual(names, [] if mode == "build" else ["new"] if mode == "success" else ["new", "old"])
                if mode not in {"build", "success"}:
                    self.assertIn("Rolled back and healthy", result.stdout)

    def test_remote_dispatch_guards_and_start(self):
        source = (OPS / "ci-deploy-remote.sh").read_text()
        cases = [("check", "clean", "checked", 0),
                 ("start", "clean", "running", 0),
                 ("start", "busy", "deferred", 0),
                 ("start", "newer", "superseded", 0),
                 ("start", "dirty", None, 1),
                 ("start", "branch", None, 1)]
        for operation, mode, expected, code in cases:
            with self.subTest(mode=mode, operation=operation), tempfile.TemporaryDirectory(dir=OPS) as tmp:
                root = Path(tmp).as_posix()
                fixtures = r'''
mkdir -p "$TEST_ROOT/repo" "$TEST_ROOT/shared"
touch "$TEST_ROOT/.env.server"
id() { echo vault; }
uv() { :; }
npm() { :; }
auto-embed() { :; }
docker() { :; }
curl() { echo '{}'; }
jq() { cat >/dev/null; }
flock() { [[ "$MODE" != busy ]]; }
timeout() { shift; "$@"; }
systemd-run() { :; }
readlink() { echo "$TEST_ROOT/releases/old"; }
sudo() { if [[ "$*" == *systemd-run* ]]; then echo "$*" > "$TEST_ROOT/started"; fi; }
systemctl() {
    if [[ "$1" == show ]]; then echo 'LoadState=not-found'; return 1; fi
}
git() {
    case "$1" in
        status) if [[ "$MODE" == dirty ]]; then echo '?? work.txt'; fi;;
        branch) if [[ "$MODE" == branch ]]; then echo feature; else echo main; fi;;
        rev-parse) if [[ "$MODE" == newer ]]; then echo newer; else echo "$TEST_SHA"; fi;;
    esac
}
'''
                sha = "a" * 40
                script = f"TEST_ROOT='{root}'\nMODE={mode}\nTEST_SHA={sha}\n" + fixtures
                script += f"\nset -- {operation} {sha}\n" + source.replace("/srv/vault", root)
                result = self.run_bash(script)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                if expected:
                    self.assertIn(f"VAULT_RESULT={expected}", result.stdout)
                started = Path(tmp) / "started"
                self.assertEqual(started.exists(), operation == "start" and mode == "clean")
                if started.exists():
                    command = started.read_text()
                    self.assertIn(f"vault-deploy-{sha}.service", command)
                    self.assertIn("--uid=vault", command)
                    self.assertIn("--property=KillMode=mixed", command)


if __name__ == "__main__":
    unittest.main()
