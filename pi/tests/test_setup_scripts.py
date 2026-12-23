"""Runs setup/update.sh, get-models.sh, and firstboot.sh against fake folders and stubs."""

import io
import os
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SETUP = Path(__file__).resolve().parents[1] / "setup"
UPDATE_SH = SETUP / "update.sh"
GET_MODELS_SH = SETUP / "get-models.sh"
FIRSTBOOT_SH = SETUP / "firstboot.sh"
GET_HANDS_SH = SETUP / "get-hands.sh"

def _find_bash() -> str | None:
    candidates = [shutil.which("bash")]
    if os.name == "nt":
        candidates.append(r"C:\Program Files\Git\bin\bash.exe")
    for candidate in candidates:
        if not candidate or not Path(candidate).exists():
            continue
        try:
            # Skip non-functional launchers such as Windows' unconfigured WSL bash.exe.
            res = subprocess.run([candidate, "-c", "exit 0"], capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if res.returncode == 0:
            return candidate
    return None


BASH = _find_bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash")


def _write_exec(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _make_bin(tmp_path: Path, uid: int = 0) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _write_exec(bin_dir / "id", f'if [ "${{1:-}}" = "-u" ]; then echo {uid}; else command id "$@"; fi')
    # Ensure update.sh's python3 invocation uses this Python (Windows may only have python or a Store stub).
    py = Path(sys.executable).as_posix()
    _write_exec(bin_dir / "python3", f'exec "{py}" "$@"')
    return bin_dir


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
    # Git Bash prepends /usr/bin ahead of Windows PATH entries; BASH_ENV keeps stubs first.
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


def _make_tarball(
    tar_path: Path,
    commit: str,
    *,
    app_text: str = "print('v2')\n",
    install_body: str = 'echo "Restart the Pi"\n',
    include_expected: bool = True,
) -> Path:
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path, "w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": commit}) as tf:
        if include_expected:
            files = {
                "repo-main/pi/desk_presence/app.py": app_text,
                "repo-main/pi/setup/install.sh": "#!/bin/bash\n" + install_body,
            }
        else:
            files = {"repo-main/README.md": "missing pi folder\n"}
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            tf.addfile(info, io.BytesIO(data))
    return tar_path


def _seed_installed(dest: Path, app_text: str = "print('v1')\n", install_body: str = 'echo "old"\n') -> None:
    (dest / "desk_presence").mkdir(parents=True, exist_ok=True)
    (dest / "setup").mkdir(parents=True, exist_ok=True)
    (dest / "desk_presence" / "app.py").write_text(app_text, encoding="utf-8", newline="\n")
    (dest / "setup" / "install.sh").write_text("#!/bin/bash\n" + install_body, encoding="utf-8", newline="\n")


def _fake_curl_for_update(bin_dir: Path, tarballs: dict[str, Path], log_file: Path) -> None:
    lines = ['out=""', 'url=""', 'while [ $# -gt 0 ]; do', '  case "$1" in',
             '    -o) out="$2"; shift 2;;', '    http*) url="$1"; shift;;', '    *) shift;;',
             '  esac', 'done', f'echo "$url" >> "{log_file.as_posix()}"']
    for branch, tar_path in tarballs.items():
        lines.append(f'if [[ "$url" == */heads/{branch}.tar.gz ]]; then cp "{tar_path.as_posix()}" "$out"; exit 0; fi')
    lines.append("exit 22")
    _write_exec(bin_dir / "curl", "\n".join(lines))


# --- update.sh ---


def test_update_requires_root(tmp_path):
    bin_dir = _make_bin(tmp_path, uid=1000)
    done = subprocess.run(
        [BASH, str(UPDATE_SH)],
        env=_env(bin_dir, DESK_DEST=(tmp_path / "opt").as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 1
    assert "sudo" in done.stdout


def test_update_offline_keeps_installed_version(tmp_path):
    dest = tmp_path / "opt"
    _seed_installed(dest)
    (dest / "version").write_text("old1234\n", encoding="utf-8")
    bin_dir = _make_bin(tmp_path)
    log = tmp_path / "curl.log"
    _fake_curl_for_update(bin_dir, {}, log)
    done = subprocess.run(
        [BASH, str(UPDATE_SH)],
        env=_env(bin_dir, DESK_DEST=dest.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 0
    assert "Couldn't reach GitHub" in done.stdout
    assert (dest / "version").read_text().strip() == "old1234"


def test_update_damaged_tarball_keeps_installed_version(tmp_path):
    dest = tmp_path / "opt"
    _seed_installed(dest)
    (dest / "version").write_text("old1234\n", encoding="utf-8")
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(b"not a gzip archive")
    bin_dir = _make_bin(tmp_path)
    _fake_curl_for_update(bin_dir, {"main": bad}, tmp_path / "curl.log")
    done = subprocess.run(
        [BASH, str(UPDATE_SH)],
        env=_env(bin_dir, DESK_DEST=dest.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 0
    assert "damaged" in done.stdout
    assert (dest / "version").read_text().strip() == "old1234"


def test_update_missing_pi_folder_keeps_installed_version(tmp_path):
    dest = tmp_path / "opt"
    _seed_installed(dest)
    (dest / "version").write_text("old1234\n", encoding="utf-8")
    tar = _make_tarball(tmp_path / "nope.tar.gz", "abcdef1234567890", include_expected=False)
    bin_dir = _make_bin(tmp_path)
    _fake_curl_for_update(bin_dir, {"main": tar}, tmp_path / "curl.log")
    done = subprocess.run(
        [BASH, str(UPDATE_SH)],
        env=_env(bin_dir, DESK_DEST=dest.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 0
    assert "expected pi folder" in done.stdout
    assert (dest / "version").read_text().strip() == "old1234"


def test_update_installs_and_stamps_branch_and_version(tmp_path):
    dest = tmp_path / "opt"
    _seed_installed(dest)
    marker = tmp_path / "ran-install"
    tar = _make_tarball(
        tmp_path / "v2.tar.gz",
        "1234567890abcdef",
        app_text="print('v2')\n",
        install_body=f'touch "{marker.as_posix()}"\necho "Restart the Pi to finish."\n',
    )
    bin_dir = _make_bin(tmp_path)
    _fake_curl_for_update(bin_dir, {"main": tar}, tmp_path / "curl.log")
    done = subprocess.run(
        [BASH, str(UPDATE_SH)],
        env=_env(bin_dir, DESK_DEST=dest.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    assert marker.exists()
    assert "Restart the Pi" in done.stdout
    assert "Installed." in done.stdout
    assert (dest / "branch").read_text().strip() == "main"
    assert (dest / "version").read_text().strip() == "1234567"


def test_update_failed_install_exits_nonzero_without_restamping(tmp_path):
    dest = tmp_path / "opt"
    _seed_installed(dest)
    (dest / "version").write_text("old1234\n", encoding="utf-8")
    tar = _make_tarball(
        tmp_path / "broken.tar.gz",
        "9999999aaaaaaaaa",
        app_text="print('v2')\n",
        install_body='echo "boom"\nexit 2\n',
    )
    bin_dir = _make_bin(tmp_path)
    _fake_curl_for_update(bin_dir, {"main": tar}, tmp_path / "curl.log")
    done = subprocess.run(
        [BASH, str(UPDATE_SH)],
        env=_env(bin_dir, DESK_DEST=dest.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 1
    assert "boom" in done.stdout
    assert (dest / "version").read_text().strip() == "old1234"


def test_update_falls_back_to_main_when_branch_deleted(tmp_path):
    dest = tmp_path / "opt"
    _seed_installed(dest, app_text="print('same')\n", install_body='echo "same"\n')
    (dest / "branch").write_text("old-feature\n", encoding="utf-8")
    tar = _make_tarball(
        tmp_path / "main.tar.gz",
        "deadbeef12345678",
        app_text="print('same')\n",
        install_body='echo "same"\n',
    )
    bin_dir = _make_bin(tmp_path)
    log = tmp_path / "curl.log"
    _fake_curl_for_update(bin_dir, {"main": tar}, log)
    done = subprocess.run(
        [BASH, str(UPDATE_SH)],
        env=_env(bin_dir, DESK_DEST=dest.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    urls = log.read_text().splitlines()
    assert urls[0].endswith("/heads/old-feature.tar.gz")
    assert urls[1].endswith("/heads/main.tar.gz")
    assert "up to date (version deadbee)" in done.stdout
    assert (dest / "branch").read_text().strip() == "main"
    assert (dest / "version").read_text().strip() == "deadbee"


def test_update_skips_install_when_up_to_date(tmp_path):
    dest = tmp_path / "opt"
    marker = tmp_path / "ran-install"
    install_body = f'touch "{marker.as_posix()}"\n'
    _seed_installed(dest, app_text="print('same')\n", install_body=install_body)
    tar = _make_tarball(
        tmp_path / "same.tar.gz",
        "cafebabe00001111",
        app_text="print('same')\n",
        install_body=install_body,
    )
    bin_dir = _make_bin(tmp_path)
    _fake_curl_for_update(bin_dir, {"main": tar}, tmp_path / "curl.log")
    done = subprocess.run(
        [BASH, str(UPDATE_SH)],
        env=_env(bin_dir, DESK_DEST=dest.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    assert not marker.exists()
    assert "up to date (version cafebab)" in done.stdout
    assert (dest / "version").read_text().strip() == "cafebab"


# --- get-models.sh ---


def _fake_models_tools(bin_dir: Path, log_file: Path, *, bad_model: str = "", fail_model: str = "") -> None:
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


def test_get_models_requires_root(tmp_path):
    bin_dir = _make_bin(tmp_path, uid=1000)
    done = subprocess.run(
        [BASH, str(GET_MODELS_SH)],
        env=_env(bin_dir, DESK_MODELS_DIR=(tmp_path / "models").as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 1
    assert "sudo" in done.stdout


def test_get_models_skips_valid_and_downloads_missing(tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    existing = models / "face_detection_yunet_2023mar.onnx"
    existing.write_text("VALID", encoding="utf-8")
    bin_dir = _make_bin(tmp_path)
    log = tmp_path / "curl.log"
    _fake_models_tools(bin_dir, log)
    done = subprocess.run(
        [BASH, str(GET_MODELS_SH)],
        env=_env(bin_dir, DESK_MODELS_DIR=models.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    downloaded = log.read_text().splitlines()
    assert "face_detection_yunet_2023mar.onnx" not in downloaded
    assert set(downloaded) == {
        "face_detection_yunet_2022mar.onnx",
        "face_recognition_sface_2021dec.onnx",
        "face_antispoof_minifas.onnx",
    }
    for name in [*downloaded, "face_detection_yunet_2023mar.onnx"]:
        assert (models / name).read_text() == "VALID"
    assert not list(models.glob("*.part"))


def test_get_models_deletes_part_on_bad_checksum(tmp_path):
    models = tmp_path / "models"
    bin_dir = _make_bin(tmp_path)
    _fake_models_tools(bin_dir, tmp_path / "curl.log", bad_model="face_antispoof_minifas.onnx")
    done = subprocess.run(
        [BASH, str(GET_MODELS_SH)],
        env=_env(bin_dir, DESK_MODELS_DIR=models.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode != 0
    assert "face_antispoof_minifas.onnx" in done.stdout
    assert not (models / "face_antispoof_minifas.onnx").exists()
    assert not (models / "face_antispoof_minifas.onnx.part").exists()
    assert (models / "face_recognition_sface_2021dec.onnx").read_text() == "VALID"


def test_get_models_deletes_part_on_curl_failure(tmp_path):
    models = tmp_path / "models"
    bin_dir = _make_bin(tmp_path)
    _fake_models_tools(bin_dir, tmp_path / "curl.log", fail_model="face_recognition_sface_2021dec.onnx")
    done = subprocess.run(
        [BASH, str(GET_MODELS_SH)],
        env=_env(bin_dir, DESK_MODELS_DIR=models.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode != 0
    assert "face_recognition_sface_2021dec.onnx" in done.stdout
    assert not (models / "face_recognition_sface_2021dec.onnx").exists()
    assert not (models / "face_recognition_sface_2021dec.onnx.part").exists()


# --- firstboot.sh ---


def _setup_firstboot(tmp_path: Path, *, user_exists: bool = True, online: bool = True,
                     ntp_sync: bool = True, install_exit: int = 0) -> tuple[Path, Path, Path, Path, Path]:
    boot = tmp_path / "bootfs"
    pi_dir = boot / "desk-presence"
    setup_dir = pi_dir / "setup"
    setup_dir.mkdir(parents=True)
    script = setup_dir / "firstboot.sh"
    shutil.copy2(FIRSTBOOT_SH, script)
    record = tmp_path / "record.log"
    _write_exec(
        setup_dir / "install.sh",
        f'echo "INSTALL user=$SUDO_USER pwd=$PWD" >> "{record.as_posix()}"\nexit {install_exit}\n',
    )
    home = tmp_path / "home" / "alice"
    home.mkdir(parents=True)
    home_posix = _bash_path(home)
    bin_dir = _make_bin(tmp_path)
    getent_passwd = (
        f'if [ "$2" = "alice" ]; then echo "alice:x:1000:1000:Alice:{home_posix}:/bin/bash"; exit 0; fi\n'
        'exit 2\n'
        if user_exists else "exit 2\n"
    )
    getent_hosts = "exit 0\n" if online else "exit 2\n"
    _write_exec(
        bin_dir / "getent",
        'case "$1" in\n'
        '  passwd)\n'
        f'    if [ $# -eq 1 ]; then echo "alice:x:1000:1000:Alice:{home_posix}:/bin/bash"; exit 0; fi\n'
        f'    {getent_passwd};;\n'
        f'  hosts) {getent_hosts};;\n'
        'esac\n',
    )
    _write_exec(bin_dir / "timedatectl", f'echo "{"yes" if ntp_sync else "no"}"')
    _write_exec(bin_dir / "apt-get", f'echo "APT $*" >> "{record.as_posix()}"')
    _write_exec(bin_dir / "chown", f'echo "CHOWN $*" >> "{record.as_posix()}"')
    _write_exec(bin_dir / "shutdown", f'echo "SHUTDOWN $*" >> "{record.as_posix()}"')
    _write_exec(bin_dir / "sleep", "exit 0")
    done_file = tmp_path / "state" / "firstboot-done"
    apt_wait = tmp_path / "apt-conf" / "90desk-presence-firstboot"
    apt_wait.parent.mkdir(parents=True)
    return script, boot, bin_dir, done_file, apt_wait


def _run_firstboot(script: Path, bin_dir: Path, done_file: Path, apt_wait: Path, *args: str, **extra_env: str):
    env_vars = {
        "DESK_FIRSTBOOT_DONE": done_file.as_posix(),
        "DESK_APT_WAIT": apt_wait.as_posix(),
        "DESK_NET_TRIES": "3",
        "DESK_TIME_TRIES": "2",
    }
    env_vars.update(extra_env)
    return subprocess.run(
        [BASH, str(script), *args],
        env=_env(bin_dir, **env_vars),
        capture_output=True, text=True,
    )


def test_firstboot_skips_when_done_marker_exists(tmp_path):
    script, boot, bin_dir, done_file, apt_wait = _setup_firstboot(tmp_path)
    done_file.parent.mkdir(parents=True)
    done_file.write_text("", encoding="utf-8")
    done = _run_firstboot(script, bin_dir, done_file, apt_wait, "alice")
    assert done.returncode == 0
    assert "Already set up" in (boot / "desk-presence-setup.log").read_text()
    assert not (tmp_path / "record.log").exists()


def test_firstboot_fails_cleanly_when_user_missing(tmp_path):
    script, boot, bin_dir, done_file, apt_wait = _setup_firstboot(tmp_path, user_exists=False)
    done = _run_firstboot(script, bin_dir, done_file, apt_wait, "bob")
    assert done.returncode == 1
    assert "no user account 'bob'" in (boot / "desk-presence-setup.log").read_text()
    assert not done_file.exists()


def test_firstboot_fails_cleanly_when_offline(tmp_path):
    script, boot, bin_dir, done_file, apt_wait = _setup_firstboot(tmp_path, online=False)
    done = _run_firstboot(script, bin_dir, done_file, apt_wait, "alice")
    assert done.returncode == 1
    assert "no internet" in (boot / "desk-presence-setup.log").read_text()
    assert not done_file.exists()


def test_firstboot_happy_path_installs_and_schedules_reboot(tmp_path):
    script, boot, bin_dir, done_file, apt_wait = _setup_firstboot(tmp_path)
    done = _run_firstboot(script, bin_dir, done_file, apt_wait, "alice")
    log = (boot / "desk-presence-setup.log").read_text()
    assert done.returncode == 0, log
    assert "All done." in log
    assert done_file.exists()
    assert not apt_wait.exists()
    assert (tmp_path / "home" / "alice" / "Camera-Buddy" / "pi" / "setup" / "install.sh").exists()
    record = (tmp_path / "record.log").read_text()
    assert "APT update" in record
    assert "full-upgrade" in record
    assert "INSTALL user=alice" in record
    assert "SHUTDOWN -r +1" in record


def test_firstboot_stops_when_install_fails(tmp_path):
    script, boot, bin_dir, done_file, apt_wait = _setup_firstboot(tmp_path, install_exit=1)
    done = _run_firstboot(script, bin_dir, done_file, apt_wait, "alice")
    log = (boot / "desk-presence-setup.log").read_text()
    assert done.returncode == 1
    assert "install.sh stopped with an error" in log
    assert not done_file.exists()
    assert apt_wait.exists()
    record = (tmp_path / "record.log").read_text()
    assert "SHUTDOWN" not in record


def test_firstboot_logs_context_and_refuses_low_disk(tmp_path):
    script, boot, bin_dir, done_file, apt_wait = _setup_firstboot(tmp_path)
    _write_exec(
        bin_dir / "df",
        'printf "Filesystem 1048576-blocks Used Available Capacity Mounted on\\n/dev/root 30000 29488 512 99%% /\\n"',
    )
    done = _run_firstboot(script, bin_dir, done_file, apt_wait, "alice", DESK_MIN_FREE_MB="1024")
    log = (boot / "desk-presence-setup.log").read_text()
    assert done.returncode == 1
    assert "System: arch=" in log and "os=" in log and "free_root=512 MB\n" in log
    assert "not enough free disk space on / (512 MB free, need at least 1024 MB)" in log
    assert not done_file.exists()
    assert not apt_wait.exists()
    assert not (tmp_path / "record.log").exists()


def test_firstboot_accepts_disk_at_threshold_and_skips_bad_df(tmp_path):
    script, boot, bin_dir, done_file, apt_wait = _setup_firstboot(tmp_path)
    _write_exec(
        bin_dir / "df",
        'printf "Filesystem 1048576-blocks Used Available Capacity Mounted on\\n/dev/root 30000 29488 512 99%% /\\n"',
    )
    done = _run_firstboot(script, bin_dir, done_file, apt_wait, "alice", DESK_MIN_FREE_MB="512")
    log = (boot / "desk-presence-setup.log").read_text()
    assert done.returncode == 0, log
    assert "free_root=512 MB\n" in log
    assert "All done." in log

    sub = tmp_path / "bad-df"
    script2, boot2, bin_dir2, done_file2, apt_wait2 = _setup_firstboot(sub)
    _write_exec(bin_dir2 / "df", "exit 1")
    done2 = _run_firstboot(script2, bin_dir2, done_file2, apt_wait2, "alice", DESK_MIN_FREE_MB="999999")
    log2 = (boot2 / "desk-presence-setup.log").read_text()
    assert done2.returncode == 0, log2
    assert "free_root=unknown\n" in log2
    assert "All done." in log2


# --- get-hands.sh ---


def test_get_hands_reports_missing_python3_venv(tmp_path):
    bin_dir = _make_bin(tmp_path)
    _write_exec(bin_dir / "uname", 'echo aarch64')
    _write_exec(
        bin_dir / "python3",
        'if [[ "${1:-}" == "-c" && "${2:-}" == *"ensurepip"* ]]; then exit 1; fi\n'
        'if [[ "${1:-}" == "-c" ]]; then exit 0; fi\n'
        'if [[ "${1:-}" == "-V" ]]; then echo "Python 3.13.0"; exit 0; fi\n'
        'exit 1',
    )
    _write_exec(
        bin_dir / "sha256sum",
        'IFS= read -r line || exit 1\npath="${line#*  }"\n[ -f "$path" ]',
    )
    _write_exec(
        bin_dir / "curl",
        'out=""\nwhile [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2;; *) shift;; esac; done\n'
        'printf "MODEL" > "$out"',
    )
    venv = tmp_path / "hands-venv"
    models = tmp_path / "models"
    done = subprocess.run(
        [BASH, str(GET_HANDS_SH)],
        env=_env(bin_dir, DESK_HANDS_VENV=venv.as_posix(), DESK_MODELS_DIR=models.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode != 0
    assert "python3-venv" in done.stdout
    assert not venv.exists()


def test_update_repairs_missing_models_even_when_code_unchanged(tmp_path):
    dest = tmp_path / "opt"
    _seed_installed(dest, app_text="print('same')\n", install_body='echo "same"\n')
    ran_log = tmp_path / "ran.log"
    for script_name in ("get-models.sh", "get-hands.sh", "get-objects.sh"):
        _write_exec(dest / "setup" / script_name, f'echo "{script_name}" >> "{ran_log.as_posix()}"')
    # Leave hands stamp present so only the two missing model scripts should run.
    (dest / "hands-venv").mkdir(parents=True)
    (dest / "hands-venv" / ".installed-3").write_text("", encoding="utf-8")

    tar_path = tmp_path / "same.tar.gz"
    with tarfile.open(tar_path, "w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": "1234567890"}) as tf:
        files = {
            "repo-main/pi/desk_presence/app.py": (dest / "desk_presence" / "app.py").read_text(encoding="utf-8"),
        }
        for name in ("install.sh", "get-models.sh", "get-hands.sh", "get-objects.sh"):
            files[f"repo-main/pi/setup/{name}"] = (dest / "setup" / name).read_text(encoding="utf-8")
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            tf.addfile(info, io.BytesIO(data))

    bin_dir = _make_bin(tmp_path)
    _fake_curl_for_update(bin_dir, {"main": tar_path}, tmp_path / "curl.log")
    done = subprocess.run(
        [BASH, str(UPDATE_SH)],
        env=_env(bin_dir, DESK_DEST=dest.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    assert "up to date" in done.stdout
    assert ran_log.read_text(encoding="utf-8").splitlines() == ["get-models.sh", "get-objects.sh"]

    # Now create the remaining model files; second run must invoke none of the scripts.
    (dest / "models").mkdir(parents=True)
    (dest / "models" / "face_detection_yunet_2023mar.onnx").write_bytes(b"ok")
    (dest / "models" / "object_detection_nanodet_2022nov.onnx").write_bytes(b"ok")
    ran_log.write_text("", encoding="utf-8")
    done2 = subprocess.run(
        [BASH, str(UPDATE_SH)],
        env=_env(bin_dir, DESK_DEST=dest.as_posix()),
        capture_output=True, text=True,
    )
    assert done2.returncode == 0, done2.stderr + done2.stdout
    assert ran_log.read_text(encoding="utf-8") == ""
