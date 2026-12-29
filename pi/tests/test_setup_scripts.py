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


def _auto_update(tmp_path: Path, config_text: str | None):
    """What desk-check and desk-face run: an update nobody asked for by name."""
    dest = tmp_path / "opt"
    _seed_installed(dest)
    marker = tmp_path / "ran-install"
    tar = _make_tarball(tmp_path / "v2.tar.gz", "1234567890abcdef", install_body=f'touch "{marker.as_posix()}"\n')
    bin_dir = _make_bin(tmp_path)
    log = tmp_path / "curl.log"
    _fake_curl_for_update(bin_dir, {"main": tar}, log)
    config = tmp_path / "config.toml"
    if config_text is not None:
        config.write_text(config_text, encoding="utf-8")
    done = subprocess.run(
        [BASH, str(UPDATE_SH), "--auto", config.as_posix()],
        env=_env(bin_dir, DESK_DEST=dest.as_posix()),
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    return done.stdout, marker.exists(), log.exists(), dest


def test_auto_update_runs_in_practice_mode(tmp_path):
    out, installed, _, dest = _auto_update(tmp_path, "practice_mode = true\n")
    assert installed and "Installed." in out
    assert (dest / "branch").read_text().strip() == "main"


@pytest.mark.parametrize("config_text", [None, "", "[display]\npractice_mode = false\n", "not = = toml"])
def test_auto_update_runs_unless_real_locking_is_on(tmp_path, config_text):
    assert _auto_update(tmp_path, config_text)[1]


def test_auto_update_downloads_nothing_once_real_locking_is_on(tmp_path):
    out, installed, downloaded, dest = _auto_update(tmp_path, "practice_mode = false  # live\n")
    assert not installed and not downloaded
    assert "Real locking is on" in out and "sudo /opt/desk-presence/setup/update.sh" in out
    assert not (dest / "branch").exists()


@pytest.mark.parametrize("tool", ["desk-check", "desk-face"])
def test_guided_checks_only_update_automatically_in_practice(tool):
    script = (SETUP / tool).read_text(encoding="utf-8")
    assert 'update.sh --auto "$HOME/desk-presence/config.toml"' in script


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
    # Leave hands stamp and face_landmarker.task present so only the two missing model scripts run.
    (dest / "hands-venv").mkdir(parents=True)
    (dest / "hands-venv" / ".installed-3").write_text("", encoding="utf-8")
    (dest / "models").mkdir(parents=True)
    (dest / "models" / "face_landmarker.task").write_bytes(b"ok")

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
    (dest / "models").mkdir(parents=True, exist_ok=True)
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


# --- enable-v3-hardware.sh, PWM udev rule, systemd drop-in ---


ENABLE_V3_SH = SETUP / "enable-v3-hardware.sh"
V3_RULES = SETUP / "99-desk-presence-v3.rules"
V3_DROPIN = SETUP / "desk-presence-v3.conf"
BASE_SERVICE = SETUP / "desk-presence.service"


def _setup_v3_env(tmp_path: Path, *, uid: int = 0, boot_text: str = "dtparam=audio=on\n",
                  reload_exit: int = 0):
    bin_dir = _make_bin(tmp_path, uid=uid)
    log_file = tmp_path / "calls.log"
    _write_exec(bin_dir / "getent", 'exit 0')
    _write_exec(bin_dir / "groupadd", f'echo "groupadd $*" >> "{log_file.as_posix()}"')
    _write_exec(bin_dir / "usermod", f'echo "usermod $*" >> "{log_file.as_posix()}"')
    _write_exec(bin_dir / "udevadm", f'echo "udevadm $*" >> "{log_file.as_posix()}"\nexit {reload_exit}')
    _write_exec(bin_dir / "systemctl", f'echo "systemctl $*" >> "{log_file.as_posix()}"\nexit {reload_exit}')
    boot = tmp_path / "config.txt"
    boot.write_text(boot_text, encoding="utf-8", newline="\n")
    udev_dir = tmp_path / "udev" / "rules.d"
    systemd_dir = tmp_path / "systemd" / "system"
    return bin_dir, log_file, boot, udev_dir, systemd_dir


def test_enable_v3_hardware_requires_root(tmp_path):
    bin_dir, _, boot, udev_dir, systemd_dir = _setup_v3_env(tmp_path, uid=1000)
    done = subprocess.run(
        [BASH, str(ENABLE_V3_SH)],
        env=_env(
            bin_dir,
            DESK_BOOT_CONFIG=boot.as_posix(),
            DESK_UDEV_DIR=udev_dir.as_posix(),
            DESK_SYSTEMD_DIR=systemd_dir.as_posix(),
            DESK_SKIP_SYSTEMCTL="1",
        ),
        capture_output=True, text=True,
    )
    assert done.returncode == 1
    assert "sudo" in done.stdout
    assert not (udev_dir / "99-desk-presence-v3.rules").exists()
    assert not (systemd_dir / "desk-presence.service.d" / "v3-hardware.conf").exists()


def test_enable_v3_hardware_installs_rules_dropin_and_is_idempotent(tmp_path):
    bin_dir, log_file, boot, udev_dir, systemd_dir = _setup_v3_env(tmp_path)
    env = _env(
        bin_dir,
        SUDO_USER="alice",
        DESK_BOOT_CONFIG=boot.as_posix(),
        DESK_UDEV_DIR=udev_dir.as_posix(),
        DESK_SYSTEMD_DIR=systemd_dir.as_posix(),
        DESK_SKIP_SYSTEMCTL="1",
    )
    first = subprocess.run([BASH, str(ENABLE_V3_SH)], env=env, capture_output=True, text=True)
    assert first.returncode == 0, first.stderr + first.stdout

    expected_boot = boot.read_text(encoding="utf-8")
    # Servo board on the two-wire bus, ring on SPI (pin 19), sound on a USB card.
    assert "dtparam=i2c_arm=on" in expected_boot
    assert "dtparam=spi=on" in expected_boot and "core_freq_min=500" in expected_boot
    # Screen straight to the Pi on bus 6 (pins 15 and 16); touch powered from GPIO4 (pin 7).
    assert "dtoverlay=i2c6,baudrate=400000" in expected_boot
    assert "gpio=4=op,dh" in expected_boot
    assert "i2c_bus = 6 under [display]" in first.stdout
    for not_needed in ("pwm-2chan", "googlevoicehat-soundcard"):
        assert not_needed not in expected_boot
    assert "dtparam=audio=off" in expected_boot
    assert "dtparam=audio=on" not in expected_boot
    assert (boot.with_name("config.txt.before-v3")).read_text(encoding="utf-8") == "dtparam=audio=on\n"

    rules_dst = udev_dir / "99-desk-presence-v3.rules"
    dropin_dst = systemd_dir / "desk-presence.service.d" / "v3-hardware.conf"
    assert rules_dst.read_text(encoding="utf-8") == V3_RULES.read_text(encoding="utf-8")
    assert dropin_dst.read_text(encoding="utf-8") == V3_DROPIN.read_text(encoding="utf-8")

    # Running a second time must be idempotent and keep the original backup.
    second = subprocess.run([BASH, str(ENABLE_V3_SH)], env=env, capture_output=True, text=True)
    assert second.returncode == 0, second.stderr + second.stdout
    assert boot.read_text(encoding="utf-8") == expected_boot
    assert (boot.with_name("config.txt.before-v3")).read_text(encoding="utf-8") == "dtparam=audio=on\n"
    assert expected_boot.count("dtparam=i2c_arm=on") == 1
    assert expected_boot.count("dtparam=spi=on") == 1
    assert expected_boot.count("dtoverlay=i2c6") == 1
    assert expected_boot.count("gpio=4=") == 1
    assert expected_boot.count("core_freq_min=500") == 1
    assert expected_boot.count("dtparam=audio=off") == 1

    calls = log_file.read_text(encoding="utf-8")
    assert "usermod -aG gpio,i2c,spi,audio alice" in calls
    assert "udevadm" not in calls
    assert "systemctl" not in calls


def test_enable_v3_hardware_reloads_udev_and_systemd_best_effort(tmp_path):
    bin_dir, log_file, boot, udev_dir, systemd_dir = _setup_v3_env(tmp_path, reload_exit=1)
    env = _env(
        bin_dir,
        SUDO_USER="alice",
        DESK_BOOT_CONFIG=boot.as_posix(),
        DESK_UDEV_DIR=udev_dir.as_posix(),
        DESK_SYSTEMD_DIR=systemd_dir.as_posix(),
    )
    env.pop("DESK_SKIP_SYSTEMCTL", None)
    done = subprocess.run([BASH, str(ENABLE_V3_SH)], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr + done.stdout
    calls = log_file.read_text(encoding="utf-8")
    assert "udevadm control --reload-rules" in calls
    assert "udevadm trigger --subsystem-match=pwm" in calls
    assert "systemctl daemon-reload" in calls


def test_v3_pwm_udev_rule_and_systemd_dropin_contents():
    rules = V3_RULES.read_text(encoding="utf-8")
    assert 'KERNEL=="i2c-6", GROUP="i2c", MODE="0660"' in rules  # the version 3 screen's bus
    assert 'SUBSYSTEM=="pwm*"' in rules
    assert 'PROGRAM="/bin/sh -c ' in rules
    for token in ("gpio", "export", "unexport", "period", "duty_cycle", "enable", "0660", "0770", "g+x"):
        assert token in rules, token

    # Verify the embedded /bin/sh -c script parses cleanly and targets the right files.
    prefix = "PROGRAM=\"/bin/sh -c '"
    start = rules.index(prefix) + len(prefix)
    end = rules.rindex("'\"")
    inner = rules[start:end].replace('\\"', '"')
    syntax = subprocess.run([BASH, "-n", "-c", inner], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    # Run the embedded script with stubbed chgrp/chmod against a fake /sys/devices/.../pwmchip0.
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        chip = td_path / "devices" / "platform" / "pwm" / "pwmchip0"
        pwm0 = chip / "pwm0"
        pwm0.mkdir(parents=True)
        for name in ("export", "unexport", "npwm"):
            (chip / name).write_text("0", encoding="utf-8")
        for name in ("period", "duty_cycle", "enable"):
            (pwm0 / name).write_text("0", encoding="utf-8")
        log_file = td_path / "ops.log"
        bin_dir = _make_bin(td_path)
        _write_exec(bin_dir / "chgrp", f'echo "chgrp $*" >> "{log_file.as_posix()}"')
        _write_exec(bin_dir / "chmod", f'echo "chmod $*" >> "{log_file.as_posix()}"')
        rel_chip = "/devices/platform/pwm/pwmchip0"
        script = inner.replace("/sys%p", _bash_path(td_path) + rel_chip)
        run = subprocess.run([BASH, "-c", script], env=_env(bin_dir), capture_output=True, text=True)
        assert run.returncode == 0, run.stderr
        ops = log_file.read_text(encoding="utf-8")
        chip_p = _bash_path(td_path) + rel_chip
        assert f"chmod g+x {chip_p}" in ops
        assert f"chmod 0660 {chip_p}/export" in ops
        assert f"chmod 0660 {chip_p}/unexport" in ops
        assert f"chmod 0770 {chip_p}/pwm0" in ops
        for attr in ("period", "duty_cycle", "enable"):
            assert f"chmod 0660 {chip_p}/pwm0/{attr}" in ops
        assert "npwm" not in ops

    dropin = V3_DROPIN.read_text(encoding="utf-8")
    assert "[Service]" in dropin
    assert "ReadWritePaths=/sys/class/pwm" in dropin

    # Base non-V3 service sandbox must remain strict and untouched.
    base = BASE_SERVICE.read_text(encoding="utf-8")
    assert "ProtectSystem=strict" in base
    assert "NoNewPrivileges=yes" in base
    assert "RestrictAddressFamilies=AF_UNIX AF_NETLINK" in base
    assert "ReadWritePaths=__HOME__/desk-presence" in base
    assert "/sys/class/pwm" not in base


def test_v3_setup_files_have_lf_line_endings_in_git_blobs():
    repo_root = SETUP.parents[1]
    if not (repo_root / ".git").exists() or shutil.which("git") is None:
        pytest.skip("not inside a git checkout")
    paths = [
        "pi/setup/enable-v3-hardware.sh",
        "pi/setup/99-desk-presence-v3.rules",
        "pi/setup/desk-presence-v3.conf",
        "pi/setup/desk-body",
        "pi/setup/desk-ready",
    ]
    checked = 0
    for rel in paths:
        exists = subprocess.run(
            ["git", "-C", str(repo_root), "cat-file", "-e", f"HEAD:{rel}"],
            capture_output=True,
        )
        if exists.returncode != 0:
            # Before a new file's first commit, check the staged index blob if present, else working file.
            staged = subprocess.run(
                ["git", "-C", str(repo_root), "show", f":{rel}"],
                capture_output=True,
            )
            data = staged.stdout if staged.returncode == 0 else (repo_root / rel).read_bytes()
        else:
            data = subprocess.check_output(["git", "-C", str(repo_root), "show", f"HEAD:{rel}"])
        assert b"\r" not in data, f"CR byte found in {rel}"
        checked += 1
    assert checked == len(paths)
