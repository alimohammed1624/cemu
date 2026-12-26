import os
import shutil
import struct
import tempfile
import unittest

import support  # noqa: F401
from cemu_cli import CemuError
from cemu_cli.gpu import CDI_DEVICE, Host, parse_acl
from cemu_cli.gpucheck import parse_vaapi, parse_vulkan


class GpuTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cemu-unit-")
        self.addCleanup(shutil.rmtree, self.root)
        self.host = Host(self.root)

    def write(self, path, text="", mode=0o666):
        full = os.path.join(self.root, path.lstrip("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as handle:
            handle.write(text)
        os.chmod(full, mode)

    def card(self, node, pci, vendor, driver, boot=None, vram=None, mode=0o666):
        """One PCI GPU, as the kernel shows it; no node for NVIDIA without modesetting."""
        device = f"/sys/devices/pci0000:00/{pci}"
        self.write(f"{device}/vendor", vendor + "\n")
        self.write(f"{device}/device", "0x1234\n")
        self.write(f"{device}/class", "0x030000\n")
        if boot is not None:
            self.write(f"{device}/boot_vga", f"{boot}\n")
        if vram:
            self.write(f"{device}/mem_info_vram_total", f"{vram}\n")
        os.makedirs(f"{self.root}/sys/drivers/{driver}", exist_ok=True)
        os.symlink(f"{self.root}/sys/drivers/{driver}", f"{self.root}{device}/driver")
        os.makedirs(f"{self.root}/sys/bus/pci/devices", exist_ok=True)
        os.symlink(self.root + device, f"{self.root}/sys/bus/pci/devices/{pci}")
        if node:
            os.makedirs(f"{self.root}/sys/class/drm/{node}")
            os.symlink(self.root + device, f"{self.root}/sys/class/drm/{node}/device")
            self.write(f"/dev/dri/{node}", mode=mode)

    def amd(self, node="renderD128", pci="0000:03:00.0", **more):
        self.card(node, pci, "0x1002", "amdgpu", **more)

    def test_none(self):
        found = self.host.arguments("auto", True)
        self.assertIsNone(found.gpu)
        self.assertEqual(found.devices, [])
        self.assertIn("software", found.notes[0])
        with self.assertRaisesRegex(CemuError, "no GPU"):
            self.host.arguments("on", True)

    def test_amd_with_compute(self):
        self.amd()
        self.write("/dev/kfd")
        found = self.host.arguments("auto", True)
        self.assertEqual(found.devices, ["/dev/dri/renderD128", "/dev/kfd"])
        self.assertFalse(found.keep_groups)

    def test_amd_without_access_to_compute(self):
        self.amd()
        self.write("/dev/kfd", mode=0)
        self.assertEqual(Host(self.root, uid=4242, gids=[4242]).arguments("auto", True).devices,
                         ["/dev/dri/renderD128"])

    def test_intel_gets_no_compute_node(self):
        self.card("renderD128", "0000:00:02.0", "0x8086", "i915", boot=1)
        self.write("/dev/kfd")
        self.assertEqual(self.host.arguments("intel", True).devices, ["/dev/dri/renderD128"])
        with self.assertRaisesRegex(CemuError, "matching 'amd'"):
            self.host.arguments("amd", True)

    def test_nvidia_without_cdi(self):
        self.card(None, "0000:01:00.0", "0x10de", "nvidia")
        with self.assertRaises(CemuError) as caught:
            self.host.arguments("nvidia", True)
        self.assertIn("nvidia-ctk cdi generate", caught.exception.hint)
        found = self.host.arguments("auto", True)
        self.assertIsNone(found.gpu)
        self.assertIn("nvidia-ctk", found.notes[0])

    def test_nvidia_with_cdi(self):
        self.card(None, "0000:01:00.0", "0x10de", "nvidia")
        self.write("/etc/cdi/nvidia.yaml", "kind: nvidia.com/gpu\n")
        self.assertEqual(self.host.arguments("auto", True).devices, [CDI_DEVICE])

    def test_other_cdi_files_do_not_count(self):
        self.card(None, "0000:01:00.0", "0x10de", "nvidia")
        self.write("/etc/cdi/other.yaml", "kind: example.com/card\n")
        self.assertIsNone(self.host.arguments("auto", True).gpu)

    def test_nvidia_with_open_driver_uses_its_node(self):
        self.card("renderD128", "0000:01:00.0", "0x10de", "nouveau")
        self.assertEqual(self.host.arguments("nvidia", True).devices, ["/dev/dri/renderD128"])

    def test_several(self):
        self.amd("renderD128", "0000:0c:00.0", boot=0, vram=512)
        self.amd("renderD129", "0000:03:00.0", boot=1, vram=1 << 34)
        self.card(None, "0000:01:00.0", "0x10de", "nvidia", boot=0)
        self.assertEqual(self.host.choose("auto").node, "/dev/dri/renderD129")
        for name in ("renderD128", "/dev/dri/renderD128", "0000:0c:00.0"):
            self.assertEqual(self.host.choose(name).node, "/dev/dri/renderD128", name)
        found = self.host.arguments("auto", True)
        self.assertIn("--gpu /dev/dri/renderD128", found.notes[0])
        self.assertEqual(self.host.arguments("off", True).devices, [])

    def test_group_only(self):
        self.amd(mode=0o060)
        gid = os.stat(f"{self.root}/dev/dri/renderD128").st_gid
        member = Host(self.root, uid=4242, gids=[gid])
        self.assertEqual(member.access("/dev/dri/renderD128"), "group")
        self.assertTrue(member.arguments("auto", True).keep_groups)
        docker = member.arguments("auto", False)
        self.assertEqual((docker.keep_groups, docker.gids), (False, [gid]))
        stranger = Host(self.root, uid=4242, gids=[4242])
        with self.assertRaises(CemuError) as caught:
            stranger.arguments("amd", True)
        self.assertIn("usermod -aG render", caught.exception.hint)

    def test_acl(self):
        entry = lambda tag, perm, who=0xFFFFFFFF: struct.pack("<HHI", tag, perm, who)  # noqa: E731
        head = struct.pack("<I", 2)
        raw = head + entry(1, 6) + entry(2, 6, 1000) + entry(8, 6, 44) + entry(0x10, 6)
        self.assertEqual(parse_acl(raw), {"users": {1000}, "groups": {44}})
        masked = head + entry(2, 6, 1000) + entry(0x10, 4)
        self.assertEqual(parse_acl(masked)["users"], set())
        self.assertEqual(parse_acl(b""), {"users": set(), "groups": set()})

    def test_name_from_hwdata(self):
        self.amd()
        self.write("/usr/share/hwdata/pci.ids",
                   "1001  Wrong\n\t1234  No\n1002  AMD/ATI\n\t0001  A\n\t1234  Radeon Test\n")
        self.assertEqual(self.host.gpus()[0].name, "AMD Radeon Test")

    def test_parsers(self):
        text = ("Devices:\nGPU0:\n\tdeviceType = PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU\n"
                "\tdeviceName = Radeon\n\tdriverName = radv\nGPU1:\n"
                "\tdeviceType = PHYSICAL_DEVICE_TYPE_CPU\n\tdeviceName = llvmpipe (LLVM)\n")
        self.assertEqual([g["hardware"] for g in parse_vulkan(text)], [True, False])
        self.assertEqual(parse_vaapi("VAProfileH264Main : VAEntrypointVLD\n"
                                     "VAProfileH264High : VAEntrypointEncSlice\n"
                                     "VAProfileHEVCMain10 : VAEntrypointEncSlice\n"), ["H.264", "HEVC"])


if __name__ == "__main__":
    unittest.main()
