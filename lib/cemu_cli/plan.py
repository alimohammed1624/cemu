"""What a machine is made of, and how that is written for each engine.

A Plan is the one description behind `create` and `compose`. It is kept as a
label on the container, so there is no database: when the container goes, so
does everything cemu knows about it. It must never hold a secret.
"""
import csv
import io
import ipaddress
import json
import os
import re
import socket
from dataclasses import asdict, dataclass, field, fields

from . import LABEL, CemuError

PREFIX = "cemu-"
CONTAINER_PORT = 7443
FIRST_PORT, LAST_PORT = 7443, 7942
KEY_PATH = "/etc/cemu/ts-authkey"


@dataclass
class Plan:
    name: str
    image: str
    engine: str = "podman"
    rootless: bool = True
    distro: str | None = None
    env: dict = field(default_factory=dict)
    listen: str = "127.0.0.1"
    port: int | None = None            # None with Tailscale: nothing is published
    gpu: str | None = None             # readable name, None for software rendering
    devices: list = field(default_factory=list)
    keep_groups: bool = False
    gids: list = field(default_factory=list)
    label_disable: bool = False
    caps: list = field(default_factory=list)
    share: str | None = None
    share_read_only: bool = False
    memory: str | None = None
    cpus: str | None = None
    shm_size: str = "1g"

    @property
    def container(self):
        return container_name(self.name)

    @property
    def volume(self):
        return self.container + "-home"

    @property
    def tailscale(self):
        return self.env.get("NETWORK") == "tailscale"

    def to_label(self):
        return json.dumps(asdict(self), separators=(",", ":"), sort_keys=True)

    @classmethod
    def from_label(cls, text):
        """Read a label back; tolerate other versions of cemu."""
        try:
            data = json.loads(text)
            known = {f.name for f in fields(cls)}
            return cls(**{k: v for k, v in data.items() if k in known})
        except (TypeError, ValueError, AttributeError):
            return None

    def full_env(self):
        """With the address on the host, which the machine cannot know by itself."""
        if self.port is None:
            return dict(self.env)
        return {**self.env, "CEMU_PUBLISHED": f"{url_host(self.listen)}:{self.port}"}

    # -- command line ------------------------------------------------------

    def ports(self):
        """(host address, host port, container port, protocol) to publish."""
        if self.port is None:
            return []
        # TCP carries the page, UDP on the same number the picture and sound.
        return [(self.listen, self.port, CONTAINER_PORT, protocol) for protocol in ("tcp", "udp")]

    def create_args(self):
        """Arguments for `podman create` or `docker create`, image included."""
        args = ["create", "--name", self.container, "--hostname", self.name,
                "--label", f"{LABEL}=machine", "--label", f"{LABEL}.plan={self.to_label()}",
                "--user", "0"]
        if self.engine == "podman" and self.rootless:
            args.append("--userns=keep-id:uid=1000,gid=1000")
        for key, value in sorted(self.full_env().items()):
            args += ["--env", f"{key}={value}"]
        for host, port, inside, protocol in self.ports():
            address = f"[{host}]" if ":" in host else host
            args += ["--publish", f"{address}:{port}:{inside}/{protocol}"]
        args += ["--mount", mount(type="volume", source=self.volume, target="/home")]
        if self.share:
            options = {"type": "bind", "source": self.share, "target": "/shared"}
            if self.share_read_only:
                options["readonly"] = "true"
            args += ["--mount", mount(**options)]
        for device in self.devices:
            args += ["--device", device]
        if self.keep_groups:
            args += ["--group-add", "keep-groups"]
        for gid in self.gids:
            args += ["--group-add", str(gid)]
        for cap in self.caps:
            args += ["--cap-add", cap]
        if self.label_disable:
            args += ["--security-opt", "label=disable"]
        args += ["--shm-size", self.shm_size]
        if self.memory:
            args += ["--memory", self.memory]
        if self.cpus:
            args += ["--cpus", self.cpus]
        return args + [self.image]

    # -- compose -----------------------------------------------------------

    def compose(self):
        """The same machine as a compose file."""
        q = lambda value: json.dumps(str(value), ensure_ascii=False).replace("$", "$$")  # noqa: E731
        out = [f"# The cemu machine '{self.name}' as a compose file, for {self.engine}.",
               f"# It uses the same home volume; remove the container {self.container} first.",
               "services:", f"  {q(self.name)}:", f"    image: {q(self.image)}",
               f"    container_name: {q(self.container)}", f"    hostname: {q(self.name)}",
               '    user: "0"']
        if self.engine == "podman" and self.rootless:
            out.append('    userns_mode: "keep-id:uid=1000,gid=1000"')
        env = self.full_env()
        if "TS_AUTHKEY_FILE" in env:
            out.insert(2, "# Put the Tailscale key in the file ts-authkey next to this one (mode 600).")
        out.append("    environment:")
        out += [f"      {key}: {q(value)}" for key, value in sorted(env.items())]
        if self.ports():
            out.append("    ports:")
            for host, port, inside, protocol in self.ports():
                address = f"[{host}]" if ":" in host else host
                out.append(f"      - {q(f'{address}:{port}:{inside}/{protocol}')}")
        out += ["    volumes:", "      - type: volume", "        source: home",
                "        target: /home"]
        if self.share:
            out += ["      - type: bind", f"        source: {q(self.share)}",
                    "        target: /shared"]
            if self.share_read_only:
                out.append("        read_only: true")
        if "TS_AUTHKEY_FILE" in env:
            out += ["      - type: bind", "        source: ./ts-authkey",
                    f"        target: {KEY_PATH}", "        read_only: true"]
        if self.devices:
            out.append("    devices:")
            out += [f"      - {q(d if '=' in d else f'{d}:{d}')}" for d in self.devices]
        groups = (["keep-groups"] if self.keep_groups else []) + [str(g) for g in self.gids]
        if groups:
            out += ["    group_add:"] + [f"      - {q(g)}" for g in groups]
        if self.caps:
            out += ["    cap_add:"] + [f"      - {q(c)}" for c in self.caps]
        if self.label_disable:
            out += ["    security_opt:", '      - "label=disable"']
        out.append(f"    shm_size: {q(self.shm_size)}")
        if self.memory:
            out.append(f"    mem_limit: {q(self.memory)}")
        if self.cpus:
            out.append(f"    cpus: {self.cpus}")
        out += ["    restart: unless-stopped", "volumes:", "  home:",
                f"    name: {q(self.volume)}"]
        return "\n".join(out) + "\n"


def url_host(listen):
    """Where this computer's own browser finds a listening address."""
    if listen in ("0.0.0.0", "::"):
        return "127.0.0.1" if listen == "0.0.0.0" else "[::1]"
    return f"[{listen}]" if ":" in listen else listen


def mount(**options):
    """--mount is read as CSV, so a folder's name may hold a comma or a colon."""
    text = io.StringIO()
    csv.writer(text, lineterminator="").writerow(f"{k}={v}" for k, v in options.items())
    return text.getvalue()


# -- checking what the user gave -----------------------------------------------

def clean_name(text):
    """The machine's name; `cemu-x`, as Podman shows it, means `x`."""
    name = text.removeprefix(PREFIX)
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?", name):
        raise CemuError(f"'{text}' cannot be a machine name",
                        "use up to 40 small letters, digits and hyphens, such as my-desktop", 2)
    return name


def container_name(name):
    return PREFIX + name


def check_resolution(text):
    match = re.fullmatch(r"(\d{3,4})[xX](\d{3,4})", text)
    if not match or not all(320 <= int(n) for n in match.groups()):
        raise CemuError(f"'{text}' is not a screen size", "write it like 1920x1080", 2)
    return f"{int(match[1])}x{int(match[2])}"


def check_memory(text):
    if not re.fullmatch(r"[1-9]\d*[bkmg]?", text.lower()):
        raise CemuError(f"'{text}' is not an amount of memory", "write it like 8g or 512m", 2)
    return text.lower()


def check_cpus(text):
    if not re.fullmatch(r"\d+(\.\d+)?", text) or float(text) <= 0:
        raise CemuError(f"'{text}' is not a number of processors", "write it like 4 or 1.5", 2)
    return text


def check_image(text):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*", text):
        raise CemuError(f"'{text}' is not an image name", "for example localhost/cemu:arch", 2)
    return text


def check_word(text, what):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", text):
        raise CemuError(f"'{text}' is not a {what}", "use letters, digits, dots and hyphens", 2)
    return text


def check_listen(text):
    try:
        return str(ipaddress.ip_address("127.0.0.1" if text == "localhost" else text.strip("[]")))
    except ValueError:
        raise CemuError(f"'{text}' is not an IP address",
                        "use 127.0.0.1, 0.0.0.0 for every network, or one address of this computer",
                        2) from None


def is_local(address):
    return ipaddress.ip_address(address).is_loopback


# Asking for these is nearly always a slip, and the machine's user has sudo.
SYSTEM = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/opt", "/proc", "/root",
          "/run", "/sbin", "/sys", "/usr", "/var")
SYSTEM_BUT_FINE = ("/run/media", "/var/home", "/var/mnt", "/var/tmp", "/var/srv")
SECRETS = (".ssh", ".gnupg", ".aws", ".kube", ".password-store")
SECRET_PARENTS = (".config", ".local", ".local/share", ".mozilla")


def share_danger(path, home):
    """Why sharing this folder is a bad idea, or None."""
    home = os.path.realpath(home)
    if path == "/":
        return "that is this whole computer"
    if path == home or home.startswith(path + "/"):
        return "that holds all your files, with your keys and browser logins"
    for name in SECRETS:
        if path == f"{home}/{name}" or path.startswith(f"{home}/{name}/"):
            return "that holds your keys"
    if path in [f"{home}/{name}" for name in SECRET_PARENTS]:
        return "that holds programs' settings and logins"
    inside = lambda parents: any(path == p or path.startswith(p + "/") for p in parents)  # noqa: E731
    if inside(SYSTEM) and not path.startswith(home + "/") and not inside(SYSTEM_BUT_FINE):
        return "that belongs to this computer's system"
    return None


def check_share(text, yes, home=None):
    """(folder, read only) for DIR[:ro]."""
    read_only = text.endswith(":ro")
    folder = text.removesuffix(":ro").removesuffix(":rw") or "."
    path = os.path.realpath(os.path.expanduser(folder))
    if not os.path.isdir(path):
        raise CemuError(f"there is no folder {path}", f"make it first: mkdir -p '{path}'", 2)
    if not os.access(path, os.R_OK | os.X_OK):
        raise CemuError(f"you may not read {path}", "choose a folder of your own", 2)
    if re.search(r"[\x00-\x1f\x7f]", path):
        raise CemuError("that folder's name has control characters in it", "rename it first", 2)
    danger = share_danger(path, home or os.path.expanduser("~"))
    if danger and not yes:
        raise CemuError(f"sharing {path} gives the machine access to it: {danger}",
                        "share a smaller folder, or add --yes if you mean it", 2)
    return path, read_only


# -- ports -----------------------------------------------------------------------

def port_is_free(address, port):
    """Free for both TCP (the page) and UDP (the picture and sound)."""
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        with socket.socket(family, kind) as probe:
            if kind == socket.SOCK_STREAM:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((address, port))
            except OSError as error:
                if error.errno in (99, 101):      # not an address of this computer
                    raise CemuError(f"{address} is not an address of this computer",
                                    "see your addresses with: ip address", 2) from None
                return False
    return True


def pick_port(address, wanted, taken, free=port_is_free):
    """The port asked for, or the first free one that no machine has claimed."""
    if wanted is not None:
        if not 1 <= wanted <= 65535:
            raise CemuError(f"{wanted} is not a port", "use a number from 1024 to 65535", 2)
        if wanted in taken:
            raise CemuError(f"port {wanted} belongs to the machine '{taken[wanted]}'",
                            "choose another, or leave out --port", 2)
        if wanted < 1024 and os.geteuid() != 0:
            raise CemuError(f"port {wanted} needs administrator rights",
                            "use a number from 1024 to 65535", 2)
        if not free(address, wanted):
            raise CemuError(f"port {wanted} is in use", "choose another, or leave out --port", 2)
        return wanted
    for port in range(FIRST_PORT, LAST_PORT + 1):
        if port not in taken and free(address, port):
            return port
    raise CemuError(f"no free port between {FIRST_PORT} and {LAST_PORT}", "give one with --port")
