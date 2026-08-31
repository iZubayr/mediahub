"""Run the real deployment shell script against disposable local Git repos."""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess

import pytest


DEPLOY_SCRIPT = Path(__file__).resolve().parents[1] / "deploy.sh"
FAKE_PYTHON = r'''#!/bin/bash
set -uo pipefail
case "${2:-}" in
    pip) operation=pip ;;
    app.check_runtime) operation=runtime ;;
    app.restart_service)
        if [[ "${3:-}" == --check ]]; then operation=config; else operation=restart; fi
        ;;
    yt_dlp) operation=impersonation ;;
    app.check_webhook) operation=health ;;
    *) echo "Unexpected test Python invocation" >&2; exit 90 ;;
esac
printf '%s\n' "$operation" >> "$DEPLOY_TEST_CALLS"
if [[ "$operation" == impersonation ]]; then
    if [[ "${DEPLOY_TEST_NO_IMPERSONATION:-}" == 1 ]]; then
        printf 'No impersonation targets are available\n'
        exit 0
    fi
    printf 'Chrome-124 Linux curl_cffi\n'
    if [[ "${DEPLOY_TEST_LARGE_OUTPUT:-}" == 1 ]]; then
        # A grep -q consumer exits on the first line and breaks this producer.
        for ((index=0; index<128; index++)); do printf '%8192s\n' x; done
    fi
fi
if [[ "${DEPLOY_TEST_FAIL:-}" == "$operation" ]]; then exit 23; fi
if [[ "$operation" == health ]]; then
    [[ "${3:-}" == --expected-revision && "${4:-}" == "$DEPLOY_TEST_REVISION" ]] || exit 41
    [[ "$(cat app/build_revision.txt)" == "$DEPLOY_TEST_REVISION" ]] || exit 42
fi
exit 0
'''
FAKE_SLEEP = '#!/bin/bash\nprintf "sleep\\n" >> "$DEPLOY_TEST_CALLS"\n'


def write_executable(path: Path, contents: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8", newline="\n")
    path.chmod(0o755)


@pytest.fixture(scope="module")
def bash_executable():
    candidates = []
    if os.name == "nt":
        candidates.append(str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/bin/bash.exe"))
    candidates.append(shutil.which("bash"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            result = subprocess.run([candidate, "--version"], capture_output=True, text=True, timeout=10)
            if result.returncode == 0 and "GNU bash" in result.stdout:
                return candidate
    pytest.skip("Deployment integration tests require Bash (Git Bash on Windows)")


@dataclass
class DeploymentSandbox:
    source: Path
    checkout: Path
    calls_file: Path
    environment: dict[str, str]
    bash: str
    git_executable: str

    def git(self, *arguments: str, cwd: Path | None = None) -> str:
        result = subprocess.run(
            [self.git_executable, *arguments], cwd=cwd or self.checkout,
            env=self.environment, capture_output=True, text=True, timeout=20,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.strip()

    def commit(self, directory: Path, message: str) -> str:
        self.git("add", ".", cwd=directory)
        self.git("commit", "-m", message, cwd=directory)
        return self.git("rev-parse", "HEAD", cwd=directory)

    def publish(self, contents: str, *, script: str | None = None) -> str:
        (self.source / "payload.txt").write_text(contents, encoding="utf-8")
        if script is not None:
            write_executable(self.source / "deploy.sh", script)
        return self.commit(self.source, contents)

    def run(self, *arguments: str, bootstrap: bool = False, **variables: str) -> subprocess.CompletedProcess:
        environment = {
            **self.environment,
            "MEDIAHUB_DEPLOY_DIR": self.checkout.as_posix(),
            "DEPLOY_TEST_CALLS": self.calls_file.as_posix(),
            "DEPLOY_TEST_REVISION": arguments[-1] if arguments else self.git("rev-parse", "HEAD", cwd=self.source),
            **variables,
        }
        if bootstrap:
            environment["DEPLOY_REVISION"] = arguments[-1]
            command = [self.bash, "-c", '''set -euo pipefail
export PATH="$DEPLOY_TEST_BIN:$PATH"
git fetch origin main
git show "${DEPLOY_REVISION}:deploy.sh" | bash -s -- "$DEPLOY_REVISION"
''']
        else:
            command = [self.bash, "-c", '''export PATH="$DEPLOY_TEST_BIN:$PATH"
exec bash ./deploy.sh "$@"
''', "deployment-test", *arguments]
        return subprocess.run(
            command, cwd=self.checkout, env=environment,
            capture_output=True, text=True, timeout=30,
        )

    @property
    def calls(self) -> list[str]:
        return self.calls_file.read_text().splitlines() if self.calls_file.exists() else []


@pytest.fixture
def deployment(tmp_path, bash_executable, request):
    git_executable = shutil.which("git")
    if git_executable is None:
        pytest.skip("Deployment integration tests require Git")
    environment = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("GIT_", "ALWAYSDATA_"))
        and key.upper() not in {"BASH_ENV", "ENV", "CDPATH"}
    }
    environment.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ALLOW_PROTOCOL": "file",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "Deployment tests",
        "GIT_AUTHOR_EMAIL": "deployment@example.invalid",
        "GIT_COMMITTER_NAME": "Deployment tests",
        "GIT_COMMITTER_EMAIL": "deployment@example.invalid",
    })
    source, checkout, fake_bin = (tmp_path / name for name in ("origin", "checkout", "test-bin"))
    source.mkdir()
    sandbox = DeploymentSandbox(source, checkout, tmp_path / "calls.txt", environment, bash_executable, git_executable)
    sandbox.git("init", "--initial-branch=main", cwd=source)
    sandbox.git("config", "core.autocrlf", "false", cwd=source)
    script = getattr(request, "param", None) or DEPLOY_SCRIPT.read_text(encoding="utf-8")
    write_executable(source / "deploy.sh", script)
    (source / ".gitignore").write_text(".venv/\napp/build_revision.txt*\n", encoding="utf-8")
    (source / "payload.txt").write_text("initial\n", encoding="utf-8")
    (source / "requirements.txt").write_text("# test fixture: never install dependencies\n", encoding="utf-8")
    (source / "app").mkdir()
    (source / "app/.keep").touch()
    sandbox.commit(source, "Initial deployment")
    sandbox.git("clone", str(source), str(checkout), cwd=tmp_path)
    sandbox.git("config", "core.autocrlf", "false")
    write_executable(checkout / ".venv/bin/python", FAKE_PYTHON)
    write_executable(fake_bin / "sleep", FAKE_SLEEP)
    # Bash PATH uses colons; a Windows drive prefix must become /c/... first.
    bin_for_bash = fake_bin.as_posix()
    if os.name == "nt":
        bin_for_bash = "/" + bin_for_bash[0].lower() + bin_for_bash[2:]
    environment["DEPLOY_TEST_BIN"] = bin_for_bash
    environment["PATH"] = str(fake_bin) + os.pathsep + environment.get("PATH", "")
    return sandbox


def test_deploy_updates_to_main_and_writes_verified_revision(deployment):
    revision = deployment.publish("new release")
    result = deployment.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert deployment.git("rev-parse", "HEAD") == revision
    assert (deployment.checkout / "app/build_revision.txt").read_text().strip() == revision
    assert "restart" in deployment.calls and deployment.calls[-1] == "health"


def test_deploy_uses_requested_commit_when_main_has_advanced(deployment):
    revision = deployment.publish("requested release")
    deployment.publish("later release")
    result = deployment.run(revision)
    assert result.returncode == 0, result.stdout + result.stderr
    assert deployment.git("rev-parse", "HEAD") == revision
    assert (deployment.checkout / "payload.txt").read_text() == "requested release"


@pytest.mark.parametrize("state", ["unstaged", "staged", "ahead"])
def test_deploy_rejects_local_changes_before_install_or_restart(deployment, state):
    (deployment.checkout / "payload.txt").write_text("local changes", encoding="utf-8")
    if state == "staged":
        deployment.git("add", "payload.txt")
    elif state == "ahead":
        deployment.commit(deployment.checkout, "Local commit")
    result = deployment.run()
    assert result.returncode != 0
    assert "pip" not in deployment.calls and "restart" not in deployment.calls
    assert (deployment.checkout / "payload.txt").read_text() == "local changes"


def test_deploy_executes_updated_script_after_fast_forward(deployment):
    updated = DEPLOY_SCRIPT.read_text(encoding="utf-8").replace(
        "#!/bin/bash", '#!/bin/bash\nprintf "fresh-script\\n" >> "$DEPLOY_TEST_CALLS"', 1,
    )
    revision = deployment.publish("updated script", script=updated)
    result = deployment.run(revision)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fresh-script" in deployment.calls
    assert deployment.calls.index("fresh-script") < deployment.calls.index("pip")


@pytest.mark.parametrize(
    "deployment", ['#!/bin/bash\necho "STALE SCRIPT RAN" >&2\nexit 77\n'],
    indirect=True, ids=["legacy-server-script"],
)
def test_workflow_bootstrap_never_executes_stale_server_script(deployment):
    revision = deployment.publish("fixed deploy script", script=DEPLOY_SCRIPT.read_text(encoding="utf-8"))
    result = deployment.run(revision, bootstrap=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "STALE SCRIPT RAN" not in result.stdout + result.stderr
    assert deployment.git("rev-parse", "HEAD") == revision


@pytest.mark.parametrize("prepared_state", ["wrong-revision", "dirty"])
def test_prepared_deploy_checks_revision_and_clean_tree(deployment, prepared_state):
    revision = deployment.git("rev-parse", "HEAD")
    if prepared_state == "wrong-revision":
        revision = "0" * 40
    else:
        (deployment.checkout / "payload.txt").write_text("local changes", encoding="utf-8")
    result = deployment.run("--prepared", revision)
    assert result.returncode != 0
    assert "pip" not in deployment.calls and "restart" not in deployment.calls


@pytest.mark.parametrize("stage", ["config", "pip", "runtime", "impersonation", "restart", "health"])
def test_deploy_propagates_install_preflight_restart_and_health_failure(deployment, stage):
    result = deployment.run(DEPLOY_TEST_FAIL=stage)
    assert result.returncode != 0, result.stdout + result.stderr
    assert stage in deployment.calls
    if stage in {"config", "pip", "runtime", "impersonation"}:
        assert "restart" not in deployment.calls
    if stage == "restart":
        assert "health" not in deployment.calls
    if stage == "health":
        assert deployment.calls.count("health") == 6


def test_deploy_requires_available_impersonation_target(deployment):
    result = deployment.run(DEPLOY_TEST_NO_IMPERSONATION="1")
    assert result.returncode != 0
    assert "impersonation" in deployment.calls and "restart" not in deployment.calls


def test_deploy_consumes_impersonation_output_without_broken_pipe(deployment):
    result = deployment.run(DEPLOY_TEST_LARGE_OUTPUT="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "restart" in deployment.calls and deployment.calls[-1] == "health"


def test_deploy_does_not_restart_if_revision_marker_cannot_be_written(deployment):
    (deployment.checkout / "app/build_revision.txt").mkdir()
    result = deployment.run()
    assert result.returncode != 0
    assert "restart" not in deployment.calls
