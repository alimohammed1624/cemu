"""Look for what is missing, and name the package that has it."""
import os
import shutil
from concurrent.futures import ThreadPoolExecutor

from .engine import Engine
from .gpu import CDI_HELP, Host

FAMILIES = {
    "arch": ("sudo pacman -S", {"newuidmap": "shadow"}),
    "debian": ("sudo apt install", {"newuidmap": "uidmap", "docker": "docker.io"}),
    "fedora": ("sudo dnf install", {"newuidmap": "shadow-utils", "docker": "moby-engine"}),
    "suse": ("sudo zypper install", {"newuidmap": "shadow"}),
}
PACKAGES = {"podman": "podman", "docker": "docker", "newuidmap": "shadow", "pasta": "passt",
            "xdg-open": "xdg-utils", "nvidia-ctk": "nvidia-container-toolkit"}


def family(os_release):
    values = dict(line.split("=", 1) for line in os_release.splitlines() if "=" in line)
    names = (values.get("ID", "") + " " + values.get("ID_LIKE", "")).replace('"', "").split()
    for name in names:
        if name in ("ubuntu", "rhel", "centos"):
            name = "debian" if name == "ubuntu" else "fedora"
        if name in FAMILIES:
            return name
        if "suse" in name:
            return "suse"
    return None


def install_hint(program, distro):
    command, special = FAMILIES.get(distro, (None, {}))
    package = special.get(program, PACKAGES.get(program, program))
    return f"{command} {package}" if command else f"install the package {package}"


def examine(host=None):
    """A list of {check, state, detail, fix}; state is ok, note or missing."""
    host = host or Host()
    distro = family(host.read("/etc/os-release"))
    found = []

    def add(check, state, detail, fix=None):
        found.append({"check": check, "state": state, "detail": detail, "fix": fix})

    with ThreadPoolExecutor(2) as pool:
        names = ("podman", "docker")
        problems = dict(zip(names, pool.map(lambda name: Engine(name).works(thorough=True), names)))
    any_works = None in problems.values()
    for name, problem in problems.items():
        if problem is None:
            version = Engine(name).run("--version", check=False).stdout.strip()
            add(name, "ok", version)
        else:
            fix = install_hint(name, distro)
            if problem != "not installed":
                fix = ("sudo systemctl start docker, or join the group docker"
                       if name == "docker" else "try: podman info")
            add(name, "note" if any_works or name == "docker" else "missing", problem, fix)
    if problems["podman"] is None and os.geteuid() != 0:
        import pwd
        try:
            who = pwd.getpwuid(os.getuid()).pw_name
        except KeyError:
            who = str(os.getuid())
        for file in ("/etc/subuid", "/etc/subgid"):
            if not any(line.split(":")[0] in (who, str(os.getuid()))
                       for line in host.read(file).splitlines()):
                add(file, "missing", f"no ids for {who}, which rootless Podman needs",
                    f"sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 {who}")
        for program in ("newuidmap", "pasta"):
            if not shutil.which(program):
                add(program, "missing", "needed by rootless Podman", install_hint(program, distro))

    gpus = host.gpus()
    if not gpus:
        add("GPU", "note", "none found; machines draw in software")
    for gpu in gpus:
        problem = gpu.problem()
        if problem is None:
            add("GPU", "ok", f"{gpu.name} ({gpu.node or 'CDI'})")
        else:
            fix = problem[1]
            if gpu.uses_cdi and not shutil.which("nvidia-ctk"):
                fix = f"{install_hint('nvidia-ctk', distro)}, then {CDI_HELP.split(' (')[0][15:]}"
            add("GPU", "note", f"{gpu.name}: {problem[0]}", fix)
    if host.selinux():
        add("SELinux", "ok" if host.selinux_allows_dri() else "note",
            "enforcing" if host.selinux_allows_dri() else
            "enforcing; machines with a GPU run without SELinux's separation",
            None if host.selinux_allows_dri() else "sudo setsebool -P container_use_dri_devices 1")

    if not shutil.which("xdg-open"):
        add("xdg-open", "note", "`cemu open` can only print the address",
            install_hint("xdg-open", distro))
    for other in emulators():
        add("Cemu emulator", "note", f"{other} is the Wii U emulator, not this program",
            "the earlier one in PATH wins; run this one by its full path if needed")
    return found


def emulators():
    """Other programs named cemu or Cemu in PATH: the Wii U emulator, most likely."""
    ours = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "..", "cemu"))
    found = []
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        for name in ("cemu", "Cemu"):
            path = os.path.join(folder or ".", name)
            if os.path.isfile(path) and os.access(path, os.X_OK) \
                    and os.path.realpath(path) != ours and path not in found:
                found.append(path)
    return found
