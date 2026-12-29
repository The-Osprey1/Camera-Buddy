"""desk-secure closes the ways into the Pi without ever locking you out of it."""

import subprocess
from pathlib import Path

import pytest

from test_setup_scripts import BASH, SETUP, _bash_path, _env, _make_bin, _write_exec

SCRIPT = SETUP / "desk-secure"
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash")


class FakePi:
    """Stand-ins for the Pi's administrator, Connect and Wi-Fi commands, all writing to one log."""

    def __init__(self, tmp_path: Path, *, wifi="up", connect="yes", open_admin=True, password_works=True,
                 passwd_ok=True):
        self.tmp = tmp_path
        self.log = tmp_path / "calls.log"
        self.log.write_text("")
        self.sudoers = tmp_path / "sudoers.d"
        self.sudoers.mkdir()
        self.rule = self.sudoers / "010_pi-nopasswd"
        if open_admin:
            self.rule.write_text("# made by the imager\nbuddy ALL=(ALL) NOPASSWD: ALL\n")
        (self.sudoers / "010_proxy").write_text('Defaults:%sudo env_keep += "http_proxy"\n')
        self.net = tmp_path / "wlan"
        self.net.write_text(wifi)
        self.bin = _make_bin(tmp_path, uid=1000)
        log, rule, net = (_bash_path(p) for p in (self.log, self.rule, self.net))
        note = f'echo "$(basename "$0") $*" >> "{log}"\n'
        _write_exec(self.bin / "id", 'case "$*" in -u) echo "${FAKE_UID:-1000}";; -un) echo buddy;; esac')
        _write_exec(self.bin / "sudo", note + f'''
if [ "$*" = "-k -n true" ]; then [ -e "{rule}" ]; exit; fi
if [ "$1" = "-k" ] && [ $# -eq 1 ]; then exit 0; fi
if [ "$1" = "-v" ]; then exit {0 if password_works else 1}; fi
FAKE_UID=0 exec "$@"''')
        _write_exec(self.bin / "runuser", 'shift 3\nexec "$@"')
        _write_exec(self.bin / "passwd", note + f"exit {0 if passwd_ok else 1}")
        off = _bash_path(tmp_path / "connect-off")
        _write_exec(self.bin / "rpi-connect", note + f'''
if [ "$1" = off ]; then touch "{off}"; exit 0; fi
if [ -e "{off}" ]; then echo "Raspberry Pi Connect is not running, run rpi-connect on" >&2; exit 1; fi
echo "Signed in: {connect}"''')
        _write_exec(self.bin / "nmcli", note + f'[ "$3" = off ] && printf down > "{net}" || printf up > "{net}"')
        _write_exec(self.bin / "python3", f'[ "$(cat "{net}")" = up ] && echo wlan0; exit 0')

    def run(self, *args, answers=""):
        done = subprocess.run(
            [BASH, str(SCRIPT), *args], input=answers, capture_output=True, text=True, timeout=20,
            env=_env(self.bin, DESK_SUDOERS_DIR=_bash_path(self.sudoers), DESK_DEST=_bash_path(SETUP.parent), DESK_WAIT="0"),
        )
        return done.returncode, done.stdout + done.stderr

    @property
    def calls(self) -> str:
        return self.log.read_text()


def test_status_shows_what_is_open_and_changes_nothing(tmp_path):
    pi = FakePi(tmp_path)
    code, out = pi.run("status")
    assert code == 1
    assert "OPEN: Anyone who gets into the Pi is its administrator" in out
    assert "OPEN: Raspberry Pi Connect" in out
    assert "OPEN: On a network (wlan0)" in out
    assert pi.rule.exists() and "nmcli" not in pi.calls and "passwd" not in pi.calls and "off" not in pi.calls


def test_saying_no_changes_nothing(tmp_path):
    pi = FakePi(tmp_path)
    code, _ = pi.run(answers="\n\n\n")
    assert code == 1
    assert pi.rule.exists() and "nmcli" not in pi.calls and "passwd" not in pi.calls and "off" not in pi.calls


def test_saying_yes_closes_all_three(tmp_path):
    pi = FakePi(tmp_path)
    code, out = pi.run(answers="y\ny\ny\n")
    assert code == 0, out
    assert "passwd buddy" in pi.calls
    assert not pi.rule.exists() and (pi.sudoers / "010_pi-nopasswd.off").exists()
    assert (pi.sudoers / "010_proxy").exists()
    assert "rpi-connect off" in pi.calls
    assert "nmcli radio wifi off" in pi.calls
    assert "desk-secure wifi-on" in out  # how to get back in


def test_no_new_password_means_the_rule_stays(tmp_path):
    pi = FakePi(tmp_path, passwd_ok=False)
    _, out = pi.run(answers="y\nn\nn\n")
    assert pi.rule.exists()
    assert "nothing was changed" in out


def test_a_password_that_does_not_work_puts_the_rule_back(tmp_path):
    pi = FakePi(tmp_path, password_works=False)
    _, out = pi.run(answers="y\nn\nn\n")
    assert pi.rule.exists() and not (pi.sudoers / "010_pi-nopasswd.off").exists()
    assert "put back" in out


def test_everything_closed_asks_nothing(tmp_path):
    pi = FakePi(tmp_path, wifi="down", connect="no", open_admin=False)
    code, out = pi.run()
    assert code == 0
    assert "OPEN" not in out and out.count("CLOSED") == 3


def test_wifi_on_and_off(tmp_path):
    pi = FakePi(tmp_path, wifi="down")
    code, out = pi.run("wifi-on")
    assert code == 0 and "nmcli radio wifi on" in pi.calls
    assert "doesn't unlock" in out
    code, _ = pi.run("wifi-off")
    assert code == 0 and "nmcli radio wifi off" in pi.calls


def test_a_network_cable_is_named_after_wifi_goes_off(tmp_path):
    pi = FakePi(tmp_path)
    _write_exec(pi.bin / "python3", "echo eth0")
    code, out = pi.run("wifi-off")
    assert code == 1 and "eth0" in out


def test_install_puts_desk_secure_in_place():
    install = (SETUP / "install.sh").read_text(encoding="utf-8")
    assert "/opt/desk-presence/setup/desk-secure" in install
    assert "desk-secure" in install.split("for tool in ")[1].split(";")[0]
