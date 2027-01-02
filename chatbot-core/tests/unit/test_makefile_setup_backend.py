"""Regression tests for the Makefile setup-backend target."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
MAKEFILE_PATH = REPO_ROOT / "Makefile"


def _find_bash() -> str:
    """Return a usable bash executable for running Makefile shell recipes."""
    git_bash = Path(r"C:\Program Files\Git\usr\bin\bash.exe")
    if git_bash.exists():
        return str(git_bash)
    bash = shutil.which("bash")
    if bash:
        return bash
    pytest.skip("bash is required to execute Makefile setup-backend recipe")
    return ""


def _extract_setup_backend_recipe() -> str:
    """Extract the shell script from the Makefile's setup-backend target."""
    lines = MAKEFILE_PATH.read_text(encoding="utf-8").splitlines()
    recipe_lines = []
    in_target = False
    for line in lines:
        if line.startswith("setup-backend:"):
            in_target = True
            continue
        if in_target:
            if line.startswith("\t"):
                recipe_lines.append(line[1:])
            elif line.strip() == "":
                continue
            else:
                break

    assert recipe_lines, "Could not find setup-backend recipe in Makefile"
    # Join Makefile line continuations and strip leading '@'
    joined = "\n".join(recipe_lines)
    joined = joined.replace("\\\n", " ")
    if joined.lstrip().startswith("@"):
        joined = joined.lstrip()[1:]
    return joined


def _setup_fake_project(tmp_path: Path, pip_should_fail: bool = False) -> tuple[Path, Path]:
    """Create a temporary project dir with fake python3/venv/pip executables."""
    project_dir = tmp_path / "repo"
    chatbot_core = project_dir / "chatbot-core"
    chatbot_core.mkdir(parents=True)
    (chatbot_core / "requirements.txt").write_text("fastapi\n", encoding="utf-8")

    bin_dir = tmp_path / "fake_bin"
    bin_dir.mkdir()
    log_file = tmp_path / "calls.log"
    fail_flag = tmp_path / "pip_fail.flag"
    if pip_should_fail:
        fail_flag.write_text("1", encoding="utf-8")

    # Fake python3 that creates venv/bin/activate and venv/bin/pip
    python_script = bin_dir / "python3"
    python_script.write_text(
        "#!/bin/sh\n"
        f'echo "python3 $*" >> "{log_file.as_posix()}"\n'
        'if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then\n'
        '  venv_dir="$3"\n'
        '  mkdir -p "$venv_dir/bin"\n'
        '  cat > "$venv_dir/bin/activate" <<ACTIVATE_EOF\n'
        f'export PATH="{bin_dir.as_posix()}:$PATH"\n'
        "ACTIVATE_EOF\n"
        "  exit 0\n"
        "fi\n"
        "exit 1\n",
        encoding="utf-8",
    )
    python_script.chmod(0o755)

    # Fake pip that fails when fail_flag exists
    pip_script = bin_dir / "pip"
    pip_script.write_text(
        "#!/bin/sh\n"
        f'echo "pip $*" >> "{log_file.as_posix()}"\n'
        f'if [ -f "{fail_flag.as_posix()}" ]; then\n'
        '  echo "ERROR: simulated pip failure" >&2\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    pip_script.chmod(0o755)

    return project_dir, log_file


def _run_setup_backend(
    project_dir: Path, bin_dir: Path
) -> subprocess.CompletedProcess[str]:
    """Run the extracted setup-backend recipe in project_dir."""
    bash = _find_bash()
    recipe = _extract_setup_backend_recipe()
    recipe = recipe.replace("$(PYTHON)", "python3").replace(
        "$(REQUIREMENTS)", "requirements.txt"
    )
    env = os.environ.copy()
    bash_dir = Path(bash).parent.as_posix()
    env["PATH"] = f"{bin_dir.as_posix()}:{bash_dir}:{env.get('PATH', '')}"
    return subprocess.run(
        [bash, "-c", recipe],
        cwd=project_dir,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


class TestMakefileSetupBackend:
    """Regression tests for Issue #748: setup-backend incomplete venv recovery."""

    def test_fresh_successful_setup(self, tmp_path: Path):
        """Fresh setup creates venv, installs dependencies, and exits 0."""
        project_dir, log_file = _setup_fake_project(tmp_path, pip_should_fail=False)
        res = _run_setup_backend(project_dir, tmp_path / "fake_bin")

        assert res.returncode == 0
        assert (project_dir / "chatbot-core" / "venv").is_dir()
        calls = log_file.read_text(encoding="utf-8")
        assert "python3 -m venv venv" in calls
        assert "pip install -r requirements.txt" in calls

    def test_dependency_installation_failure_returns_nonzero(self, tmp_path: Path):
        """Failed pip install propagates non-zero exit code."""
        project_dir, _ = _setup_fake_project(tmp_path, pip_should_fail=True)
        res = _run_setup_backend(project_dir, tmp_path / "fake_bin")

        assert res.returncode != 0
        assert (project_dir / "chatbot-core" / "venv").is_dir()

    def test_retry_after_failed_installation_installs_dependencies(self, tmp_path: Path):
        """Retrying setup-backend after a failed pip install must install dependencies."""
        project_dir, log_file = _setup_fake_project(tmp_path, pip_should_fail=True)
        first = _run_setup_backend(project_dir, tmp_path / "fake_bin")
        assert first.returncode != 0

        # Clear failure condition and retry
        (tmp_path / "pip_fail.flag").unlink()
        log_file.write_text("", encoding="utf-8")

        second = _run_setup_backend(project_dir, tmp_path / "fake_bin")
        assert second.returncode == 0
        calls = log_file.read_text(encoding="utf-8")
        assert "pip install -r requirements.txt" in calls

    def test_existing_completed_setup_skips_reinstall(self, tmp_path: Path):
        """Subsequent run on a completed setup skips venv creation and pip install."""
        project_dir, log_file = _setup_fake_project(tmp_path, pip_should_fail=False)
        first = _run_setup_backend(project_dir, tmp_path / "fake_bin")
        assert first.returncode == 0

        log_file.write_text("", encoding="utf-8")
        second = _run_setup_backend(project_dir, tmp_path / "fake_bin")
        assert second.returncode == 0
        assert "Backend already set up." in second.stdout
        assert log_file.read_text(encoding="utf-8") == ""
