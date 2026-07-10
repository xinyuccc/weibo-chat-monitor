import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(
    os.name != "nt" or shutil.which("powershell.exe") is None,
    reason="The Skill wrapper is Windows PowerShell specific",
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WRAPPER = PROJECT_ROOT / "skills" / "operate-weibo-chat-monitor" / "scripts" / "invoke.ps1"


def _invoke(*arguments, cwd=None, env=None, wrapper=WRAPPER):
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(wrapper),
            *map(str, arguments),
        ],
        cwd=cwd or PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )


def _fake_python_action(tmp_path, action):
    capture_path = tmp_path / "captured.json"
    (tmp_path / action).write_text(
        "import json, pathlib, sys\n"
        "pathlib.Path('captured.json').write_text("
        "json.dumps(sys.argv[1:]), encoding='utf-8')\n",
        encoding="utf-8",
    )
    return capture_path


def test_runtime_can_be_selected_by_parameter_or_environment():
    direct = _invoke("-Executable", sys.executable, "-Action", "status")
    assert direct.returncode == 0
    assert "Runtime: packaged executable" in direct.stdout

    environment = os.environ.copy()
    environment["WEIBO_MONITOR_EXE"] = sys.executable
    selected_by_environment = _invoke("-Action", "status", env=environment)
    assert selected_by_environment.returncode == 0
    assert "Runtime: packaged executable" in selected_by_environment.stdout


def test_standalone_install_reports_how_to_select_an_executable(tmp_path):
    standalone_script = tmp_path / "isolated" / "skill" / "scripts" / "invoke.ps1"
    standalone_script.parent.mkdir(parents=True)
    shutil.copy2(WRAPPER, standalone_script)
    environment = os.environ.copy()
    environment.pop("WEIBO_MONITOR_EXE", None)

    result = _invoke(
        "-Action",
        "status",
        cwd=tmp_path,
        env=environment,
        wrapper=standalone_script,
    )

    assert result.returncode != 0
    assert "Pass -Executable" in result.stderr
    assert "WEIBO_MONITOR_EXE" in result.stderr
    assert "standalone Skill installation" in result.stderr


def test_run_defaults_to_local_capture_without_ai_flags(tmp_path):
    capture_path = _fake_python_action(tmp_path, "run")
    result = _invoke(
        "-Executable",
        sys.executable,
        "-Action",
        "run",
        "-ConfirmWrite",
        "WRITE",
        cwd=tmp_path,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(capture_path.read_text(encoding="utf-8")) == ["--no-summary"]


def test_run_summary_requires_external_processing_confirmation(tmp_path):
    _fake_python_action(tmp_path, "run")
    result = _invoke(
        "-Executable",
        sys.executable,
        "-Action",
        "run",
        "-EnableSummary",
        "-ConfirmWrite",
        "WRITE",
        cwd=tmp_path,
    )

    assert result.returncode != 0
    assert "AI features send private chat content" in result.stderr


def test_run_notification_has_independent_gate_and_forwards_opt_ins(tmp_path):
    missing_summary = _invoke(
        "-Executable",
        sys.executable,
        "-Action",
        "run",
        "-Notify",
        "-ConfirmWrite",
        "WRITE",
        cwd=tmp_path,
    )
    assert missing_summary.returncode != 0
    assert "-Notify requires -EnableSummary" in missing_summary.stderr

    missing_notify_confirmation = _invoke(
        "-Executable",
        sys.executable,
        "-Action",
        "run",
        "-EnableSummary",
        "-Notify",
        "-ConfirmWrite",
        "WRITE",
        "-ConfirmExternalProcessing",
        "PROCESS",
        cwd=tmp_path,
    )
    assert missing_notify_confirmation.returncode != 0
    assert "Webhook notification sends generated summaries" in missing_notify_confirmation.stderr

    capture_path = _fake_python_action(tmp_path, "run")
    allowed = _invoke(
        "-Executable",
        sys.executable,
        "-Action",
        "run",
        "-EnableSummary",
        "-Notify",
        "-ConfirmWrite",
        "WRITE",
        "-ConfirmExternalProcessing",
        "PROCESS",
        "-ConfirmNotify",
        "NOTIFY",
        cwd=tmp_path,
    )
    assert allowed.returncode == 0, allowed.stderr
    assert json.loads(capture_path.read_text(encoding="utf-8")) == [
        "--summary",
        "--notify",
    ]


def test_manual_summary_markdown_is_an_explicit_opt_in(tmp_path):
    capture_path = _fake_python_action(tmp_path, "summary")
    default_result = _invoke(
        "-Executable",
        sys.executable,
        "-Action",
        "summary",
        "-ConfirmExternalProcessing",
        "PROCESS",
        "-ConfirmWrite",
        "WRITE",
        cwd=tmp_path,
    )
    assert default_result.returncode == 0, default_result.stderr
    assert json.loads(capture_path.read_text(encoding="utf-8")) == [
        "--range",
        "today",
    ]

    capture_path = _fake_python_action(tmp_path, "summary")
    file_result = _invoke(
        "-Executable",
        sys.executable,
        "-Action",
        "summary",
        "-SaveFile",
        "-ConfirmExternalProcessing",
        "PROCESS",
        "-ConfirmWrite",
        "WRITE",
        cwd=tmp_path,
    )
    assert file_result.returncode == 0, file_result.stderr
    assert json.loads(capture_path.read_text(encoding="utf-8")) == [
        "--range",
        "today",
        "--save-file",
    ]
