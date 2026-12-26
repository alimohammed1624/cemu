"""Start a machine when the computer starts.

Docker has restart policies. For Podman this writes a small systemd unit that
starts the existing container. It is not a Quadlet file on purpose: Quadlet
makes a new container each time, which would lose everything installed in the
machine outside /home.
"""
import os
import shutil
import subprocess

from . import CemuError

MARK = "# Made by cemu. Remove with: cemu autostart NAME --off"


def _systemctl(*args):
    scope = [] if os.geteuid() == 0 else ["--user"]
    try:
        return subprocess.run(["systemctl", *scope, *args], capture_output=True, text=True)
    except OSError:
        raise CemuError("systemctl was not found",
                        "start the machine from your own startup files: cemu start NAME") from None


def unit_path(container):
    if os.geteuid() == 0:
        folder = "/etc/systemd/system"
    else:
        config = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        folder = os.path.join(config, "systemd/user")
    return os.path.join(folder, container + ".service")


def unit_text(container, podman):
    return f"""{MARK}
[Unit]
Description=cemu machine {container}

[Service]
Type=oneshot
RemainAfterExit=yes
ExecCondition={podman} container exists {container}
ExecStart={podman} start {container}
ExecStop={podman} stop --ignore {container}
TimeoutStartSec=120

[Install]
WantedBy={'multi-user.target' if os.geteuid() == 0 else 'default.target'}
"""


def _ours(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.readline().strip() == MARK
    except OSError:
        return False


def is_on(machine):
    if machine.engine.name == "docker":
        return machine.restart_policy in ("always", "unless-stopped")
    return _ours(unit_path(machine.container))


def turn_on(machine):
    """Returns a note for the user, or None."""
    if machine.engine.name == "docker":
        machine.engine.run("update", "--restart", "unless-stopped", machine.id)
        return None
    path = unit_path(machine.container)
    if os.path.lexists(path) and not _ours(path):
        raise CemuError(f"{path} exists and is not cemu's", "move it away first")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(unit_text(machine.container, shutil.which("podman") or "/usr/bin/podman"))
    _systemctl("daemon-reload")
    done = _systemctl("enable", "--now", machine.container + ".service")
    if done.returncode:
        os.unlink(path)
        _systemctl("daemon-reload")
        raise CemuError("systemd refused: " + (done.stderr.strip().splitlines() or ["?"])[-1],
                        "see: systemctl --user status")
    if os.geteuid() != 0 and not lingers():
        return "It starts when you log in. To start it with the computer: loginctl enable-linger"
    return None


def turn_off(machine):
    if machine.engine.name == "docker":
        machine.engine.run("update", "--restart", "no", machine.id)
        return
    path = unit_path(machine.container)
    if _ours(path):
        # Without --now: the machine keeps running until somebody stops it.
        _systemctl("disable", machine.container + ".service")
        os.unlink(path)
        _systemctl("daemon-reload")


def lingers():
    return os.path.exists(f"/var/lib/systemd/linger/{_login()}")


def _login():
    import pwd
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return ""
