"""Find the host's GPUs and decide how a container gets one.

AMD, Intel and other open drivers: the render node goes in with --device.
NVIDIA's own driver: the Container Device Interface (CDI), which also brings
the driver's libraries. Nothing here needs root, and nothing is changed.
"""
import glob
import os
import re
import stat
import struct
from dataclasses import dataclass, field

from . import CemuError

VENDORS = {"0x1002": "amd", "0x8086": "intel", "0x10de": "nvidia"}
VENDOR_NAMES = {"amd": "AMD", "intel": "Intel", "nvidia": "NVIDIA", "other": "Other"}
CDI_DEVICE = "nvidia.com/gpu=all"
CDI_HELP = ("make one with: sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml "
            "(from the package nvidia-container-toolkit)")


@dataclass
class Gpu:
    vendor: str
    name: str
    node: str | None          # /dev/dri/renderD128, or None for NVIDIA without one
    pci: str | None = None
    driver: str | None = None
    primary: bool = False     # the one the host's own screen starts on
    access: str = "none"      # world, user, group, none or missing
    gid: int | None = None
    vram: int = 0
    cdi: bool = False

    @property
    def uses_cdi(self):
        return self.vendor == "nvidia" and self.driver not in ("nouveau", "nova")

    @property
    def usable(self):
        return self.cdi if self.uses_cdi else self.access in ("world", "user", "group")

    def problem(self):
        """Why this GPU cannot be shared, and what to do; None when it can."""
        if self.usable:
            return None
        if self.uses_cdi:
            return ("no CDI specification for NVIDIA was found", CDI_HELP)
        if self.access == "missing":
            return (f"{self.node} does not exist", "check that the GPU's driver is loaded")
        return (f"you may not open {self.node}",
                "join its group, then log in again: sudo usermod -aG render $USER")

    def as_dict(self):
        return {"vendor": self.vendor, "name": self.name, "render_node": self.node,
                "pci": self.pci, "driver": self.driver, "primary": self.primary,
                "access": self.access, "cdi": self.cdi, "usable": self.usable}


@dataclass
class GpuArgs:
    """What a container needs for the chosen GPU."""
    gpu: Gpu | None = None
    devices: list = field(default_factory=list)
    keep_groups: bool = False
    gids: list = field(default_factory=list)
    notes: list = field(default_factory=list)


class Host:
    """The host's files; tests point `root` at a made-up tree."""

    def __init__(self, root="/", uid=None, gids=None):
        self.root = root
        self.uid = os.getuid() if uid is None else uid
        self.gids = set(os.getgroups()) | {os.getgid()} if gids is None else set(gids)

    def path(self, path):
        return os.path.join(self.root, path.lstrip("/"))

    def read(self, path):
        try:
            with open(self.path(path), encoding="utf-8", errors="replace") as handle:
                return handle.read().strip()
        except OSError:
            return ""

    # -- access -----------------------------------------------------------

    def access(self, path):
        """How this user may read and write a device: world, user, group, none, missing.

        It matters because the reason decides what works inside a container: a
        permission for everyone or for this user carries over by itself, one
        that comes from a group has to be kept on purpose.
        """
        try:
            info = os.stat(self.path(path))
        except OSError:
            return "missing"
        if info.st_mode & 0o006 == 0o006:
            return "world"
        if info.st_uid == self.uid and info.st_mode & 0o600 == 0o600:
            return "user"
        acl = self._acl(path)
        if self.uid in acl["users"]:
            return "user"
        if info.st_gid in self.gids and info.st_mode & 0o060 == 0o060:
            return "group"
        if self.gids & acl["groups"]:
            return "group"
        return "user" if self.uid == 0 else "none"

    def _acl(self, path):
        """Users and groups with read and write in a POSIX ACL."""
        found = {"users": set(), "groups": set()}
        try:
            raw = os.getxattr(self.path(path), "system.posix_acl_access")
        except (OSError, AttributeError):
            return found
        return parse_acl(raw)

    def gid(self, path):
        try:
            return os.stat(self.path(path)).st_gid
        except OSError:
            return None

    # -- detection --------------------------------------------------------

    def cdi_nvidia(self):
        for folder in ("/etc/cdi", "/var/run/cdi"):
            for file in sorted(glob.glob(self.path(folder) + "/*")):
                if not file.endswith((".yaml", ".yml", ".json")):
                    continue
                try:
                    with open(file, encoding="utf-8", errors="replace") as handle:
                        if re.search(r"nvidia\.com/gpu\b", handle.read(65536)):
                            return True
                except OSError:
                    continue
        return False

    def pci_name(self, vendor, device, vendor_id, device_id):
        """A readable name from the hwdata list, or the bare ids."""
        fallback = f"{VENDOR_NAMES[vendor]} GPU [{vendor_id[2:]}:{device_id[2:]}]"
        for file in ("/usr/share/hwdata/pci.ids", "/usr/share/misc/pci.ids"):
            try:
                handle = open(self.path(file), encoding="utf-8", errors="replace")
            except OSError:
                continue
            with handle:
                inside = False
                for line in handle:
                    if line.startswith(vendor_id[2:] + " "):
                        inside = True
                    elif inside and line.startswith("\t" + device_id[2:] + " "):
                        return f"{VENDOR_NAMES[vendor]} {line.strip()[4:].strip()}"
                    elif inside and line[:1] not in ("\t", "#", "\n"):
                        break
        return fallback

    def gpus(self):
        """Every GPU, best choice for `auto` first."""
        found, seen, cdi = [], set(), self.cdi_nvidia()
        for entry in sorted(glob.glob(self.path("/sys/class/drm") + "/renderD*"),
                            key=lambda p: int(re.sub(r"\D", "", os.path.basename(p)) or 0)):
            node = "/dev/dri/" + os.path.basename(entry)
            gpu = self._describe(os.path.join(entry, "device"), node, cdi)
            seen.add(gpu.pci)
            found.append(gpu)
        # NVIDIA's own driver only makes a render node when modesetting is on.
        for device in sorted(glob.glob(self.path("/sys/bus/pci/devices") + "/*")):
            if os.path.basename(device) in seen or _file(device, "vendor") != "0x10de" \
                    or not _file(device, "class").startswith("0x03") \
                    or _link(device, "driver") != "nvidia":
                continue
            found.append(self._describe(device, None, cdi))
        found.sort(key=lambda g: (not g.usable, not g.primary, g.vendor == "other",
                                  -g.vram, g.node or "~"))
        return found

    def _describe(self, device, node, cdi):
        real = os.path.realpath(device)
        vendor_id, device_id = _file(device, "vendor"), _file(device, "device")
        vendor = VENDORS.get(vendor_id, "other")
        driver = _link(device, "driver")
        pci = os.path.basename(real)
        if not re.fullmatch(r"[0-9a-f]{4,}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", pci):
            pci = None
        if vendor == "other":
            name = f"{driver or 'unknown'} GPU"
        else:
            name = self.pci_name(vendor, device, vendor_id, device_id)
        vram = _file(device, "mem_info_vram_total")
        return Gpu(vendor=vendor, name=name, node=node, pci=pci, driver=driver,
                   primary=_file(device, "boot_vga") == "1",
                   access=self.access(node) if node else "missing",
                   gid=self.gid(node) if node else None,
                   vram=int(vram) if vram.isdigit() else 0,
                   cdi=cdi and vendor == "nvidia")

    def selinux(self):
        """True on a host where SELinux is enforcing."""
        return self.read("/sys/fs/selinux/enforce") == "1"

    def selinux_allows_dri(self):
        return any(self.read(f"/sys/fs/selinux/booleans/{name}").startswith("1")
                   for name in ("container_use_dri_devices", "container_use_devices"))

    # -- choice -----------------------------------------------------------

    def choose(self, want):
        """The GPU for `auto`, `on`, a vendor, a render node or a PCI address."""
        if want == "off":
            return None
        gpus = self.gpus()
        if want in ("auto", "on"):
            matching = gpus
        elif want in ("amd", "intel", "nvidia"):
            matching = [g for g in gpus if g.vendor == want]
        else:
            matching = [g for g in gpus if want in (g.node, g.pci)
                        or g.node == "/dev/dri/" + want]
        if matching and matching[0].usable:
            return matching[0]
        if want == "auto":
            return None
        if not matching:
            have = ", ".join(g.node or g.vendor for g in gpus) or "none"
            what = "GPU" if want == "on" else f"GPU matching '{want}'"
            raise CemuError(f"this computer has no {what} (found: {have})",
                            "see `cemu gpu`, or use --gpu off for software rendering")
        problem, step = matching[0].problem()
        raise CemuError(f"{matching[0].name} cannot be shared: {problem}", step)

    def arguments(self, want, rootless_podman):
        """Devices and groups for the choice, with notes for the user."""
        gpu = self.choose(want)
        result = GpuArgs(gpu=gpu)
        if gpu is None:
            if want == "auto":
                blocked = [g for g in self.gpus() if g.problem()]
                if blocked:
                    problem, step = blocked[0].problem()
                    result.notes.append(f"{blocked[0].name} is not used: {problem}; {step}. "
                                        "The machine draws in software.")
                else:
                    result.notes.append("No GPU was found, so the machine draws in software.")
            return result
        if gpu.uses_cdi:
            result.devices.append(CDI_DEVICE)
            return result
        nodes = [gpu.node]
        if gpu.vendor == "amd" and self.access("/dev/kfd") in ("world", "user", "group"):
            nodes.append("/dev/kfd")
        for node in nodes:
            result.devices.append(node)
            if self.access(node) != "world":
                if rootless_podman:
                    result.keep_groups |= self.access(node) == "group"
                elif self.gid(node) not in result.gids:
                    result.gids.append(self.gid(node))
        others = [g for g in self.gpus() if g is not gpu and g.usable and g != gpu]
        if want in ("auto", "on") and others:
            result.notes.append(f"Using {gpu.name}. For another one: "
                                + " or ".join(f"--gpu {g.node or g.vendor}" for g in others))
        return result


def parse_acl(raw):
    """Read the kernel's binary ACL: a version, then tag, permission, id."""
    found = {"users": set(), "groups": set()}
    if len(raw) < 4 or struct.unpack_from("<I", raw)[0] != 2:
        return found
    entries = [struct.unpack_from("<HHI", raw, at) for at in range(4, len(raw) - 7, 8)]
    mask = next((perm for tag, perm, _ in entries if tag == 0x10), 7)
    for tag, perm, who in entries:
        if perm & mask & 6 == 6:
            if tag == 0x02:
                found["users"].add(who)
            elif tag == 0x08:
                found["groups"].add(who)
    return found


def is_device(path):
    try:
        return stat.S_ISCHR(os.stat(path).st_mode)
    except OSError:
        return False


def _file(folder, name):
    try:
        with open(os.path.join(folder, name), encoding="ascii", errors="replace") as handle:
            return handle.read().strip().lower()
    except OSError:
        return ""


def _link(folder, name):
    path = os.path.join(folder, name)
    return os.path.basename(os.path.realpath(path)) if os.path.islink(path) else None
