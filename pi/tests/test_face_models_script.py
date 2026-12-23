"""Verifies pi/setup/get-face-models.sh and pi/setup/desk-face offline with stubbed tools."""

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

SETUP = Path(__file__).resolve().parents[1] / "setup"
GET_FACE_MODELS_SH = SETUP / "get-face-models.sh"
DESK_FACE = SETUP / "desk-face"


def _find_bash() -> str | None:
    candidates = [shutil.which("bash")]
    if os.name == "nt":
        candidates.append(r"C:\Program Files\Git\bin\bash.exe")
    for candidate in candidates:
        if not candidate or not Path(candidate).exists():
            continue
        try:
            res = subprocess.run([candidate, "-c", "exit 0"], capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if res.returncode == 0:
            return candidate
    return None


BASH = _find_bash()


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _bash_path(path: Path) -> str:
    if os.name == "nt":
        out = subprocess.run(
            [BASH, "-c", 'command -v cygpath >/dev/null && cygpath -u "$1" || printf "%s" "$1"', "_", str(path)],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()
    return path.as_posix()


def _env(bin_dir: Path, **extra: str) -> dict[str, str]:
    env = dict(os.environ)
    pos_bin = _bash_path(bin_dir)
    bash_env = bin_dir.parent / ".bash_env"
    bash_env.write_text(
        f'case "$PATH" in "{pos_bin}:"*) ;; *) export PATH="{pos_bin}:$PATH" ;; esac\n',
        encoding="utf-8",
        newline="\n",
    )
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["BASH_ENV"] = bash_env.as_posix()
    env.update(extra)
    return env


def _fake_tools(bin_dir: Path, log_file: Path, *, uid: int = 0, bad_model: str = "", fail_model: str = "") -> None:
    _write_exec(bin_dir / "id", f'if [ "${{1:-}}" = "-u" ]; then echo {uid}; else command id "$@"; fi')
    _write_exec(
        bin_dir / "sha256sum",
        'IFS= read -r line || exit 1\n'
        'path="${line#*  }"\n'
        '[ -f "$path" ] && [ "$(cat "$path")" = "VALID" ]',
    )
    _write_exec(
        bin_dir / "curl",
        'out=""\nurl=""\n'
        'while [ $# -gt 0 ]; do\n'
        '  case "$1" in\n'
        '    -o) out="$2"; shift 2;;\n'
        '    http*) url="$1"; shift;;\n'
        '    *) shift;;\n'
        '  esac\n'
        'done\n'
        'name="$(basename "$out" .part)"\n'
        f'echo "$name" >> "{log_file.as_posix()}"\n'
        f'if [ -n "{fail_model}" ] && [ "$name" = "{fail_model}" ]; then exit 22; fi\n'
        f'if [ -n "{bad_model}" ] && [ "$name" = "{bad_model}" ]; then printf "CORRUPT" > "$out"; else printf "VALID" > "$out"; fi\n',
    )


def test_face_shell_scripts_use_lf_and_pinned_hashes():
    repo_root = Path(__file__).resolve().parents[2]
    for script in (GET_FACE_MODELS_SH, DESK_FACE):
        if os.name != "nt":
            raw = script.read_bytes()
            assert b"\r" not in raw, f"{script.name} contains CRLF"
        else:
            # Windows CI (actions/checkout with core.autocrlf=true) checks out LF blobs
            # as CRLF in the working tree; verify the committed/indexed git blob is LF.
            rel = script.relative_to(repo_root).as_posix()
            res = subprocess.run(
                ["git", "-C", str(repo_root), "show", f"HEAD:{rel}"],
                capture_output=True,
            )
            if res.returncode == 0:
                assert b"\r" not in res.stdout, f"git blob HEAD:{rel} contains CRLF"

    text = GET_FACE_MODELS_SH.read_text(encoding="utf-8")
    # Confirm every model entry has a 64-hex SHA-256 and pinned 40-hex commit URLs.
    hashes = re.findall(r"\b[0-9a-f]{64}\b", text)
    assert len(hashes) == 3
    commits = re.findall(r"/[0-9a-f]{40}/", text)
    assert len(commits) >= 2


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_face_shell_scripts_pass_bash_syntax_check(tmp_path):
    for script in (GET_FACE_MODELS_SH, DESK_FACE):
        # Strip CR if Windows autocrlf checked out CRLF so bash -n tests the script's syntax reliably.
        clean = tmp_path / script.name
        clean.write_bytes(script.read_bytes().replace(b"\r\n", b"\n"))
        res = subprocess.run([BASH, "-n", str(clean)], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_get_face_models_requires_root(tmp_path):
    bin_dir = tmp_path / "bin"
    _fake_tools(bin_dir, tmp_path / "curl.log", uid=1000)
    done = subprocess.run(
        [BASH, str(GET_FACE_MODELS_SH)],
        env=_env(bin_dir, DESK_MODELS_DIR=(tmp_path / "models").as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 1
    assert "sudo" in done.stdout


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_get_face_models_skips_valid_and_downloads_missing(tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    (models / "w600k_mbf.onnx").write_text("VALID", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    log = tmp_path / "curl.log"
    _fake_tools(bin_dir, log)
    done = subprocess.run(
        [BASH, str(GET_FACE_MODELS_SH)],
        env=_env(bin_dir, DESK_MODELS_DIR=models.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    downloaded = log.read_text().splitlines()
    assert "w600k_mbf.onnx" not in downloaded
    assert set(downloaded) == {
        "2.7_80x80_MiniFASNetV2.onnx",
        "4_0_0_80x80_MiniFASNetV1SE.onnx",
    }
    assert not list(models.glob("*.part"))


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_get_face_models_deletes_part_on_bad_checksum_or_curl_error(tmp_path):
    models = tmp_path / "models"
    bin_dir = tmp_path / "bin"
    _fake_tools(bin_dir, tmp_path / "curl.log", bad_model="2.7_80x80_MiniFASNetV2.onnx")
    done = subprocess.run(
        [BASH, str(GET_FACE_MODELS_SH)],
        env=_env(bin_dir, DESK_MODELS_DIR=models.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode != 0
    assert not (models / "2.7_80x80_MiniFASNetV2.onnx").exists()
    assert not (models / "2.7_80x80_MiniFASNetV2.onnx.part").exists()
    assert (models / "w600k_mbf.onnx").read_text() == "VALID"

    models2 = tmp_path / "models2"
    bin_dir2 = tmp_path / "bin2"
    _fake_tools(bin_dir2, tmp_path / "curl2.log", fail_model="w600k_mbf.onnx")
    done2 = subprocess.run(
        [BASH, str(GET_FACE_MODELS_SH)],
        env=_env(bin_dir2, DESK_MODELS_DIR=models2.as_posix()),
        capture_output=True, text=True,
    )
    assert done2.returncode != 0
    assert not (models2 / "w600k_mbf.onnx").exists()
    assert not (models2 / "w600k_mbf.onnx.part").exists()
