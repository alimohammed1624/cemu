"""The real check: ask Vulkan and VA-API inside the machine what they run on."""
import re

SOFTWARE = ("llvmpipe", "lavapipe", "softpipe", "swrast", "swiftshader")


def parse_vulkan(text):
    """Devices in `vulkaninfo --summary`."""
    found = []
    for block in re.split(r"^GPU\d+:\s*$", text, flags=re.M)[1:]:
        values = dict(re.findall(r"^\s*(\w+)\s*=\s*(.+?)\s*$", block, flags=re.M))
        name = values.get("deviceName", "unknown")
        software = values.get("deviceType", "").endswith("_CPU") \
            or any(word in name.lower() for word in SOFTWARE)
        found.append({"name": name, "driver": values.get("driverName"), "hardware": not software})
    return found


def parse_vaapi(text):
    """Codecs that `vainfo` can encode."""
    codecs = []
    for profile in re.findall(r"VAProfile(\w+?)\s*:\s*VAEntrypointEncSlice", text):
        codec = next((label for start, label in (("H264", "H.264"), ("HEVC", "HEVC"),
                                                 ("AV1", "AV1"), ("VP9", "VP9"), ("VP8", "VP8"))
                      if profile.startswith(start)), profile)
        if codec not in codecs:
            codecs.append(codec)
    return codecs


def inspect_machine(machine):
    """What the machine reports, and what its desktop user can really use."""
    report = (machine.report() or {}).get("gpu") or {}
    if not isinstance(report, dict):
        report = {}
    result = {"machine": machine.name, "given": machine.plan.gpu,
              "devices": machine.plan.devices, "reported": report,
              "vulkan": None, "encoders": None, "hardware": False, "problem": None}
    vulkan = machine.execute("cemu-run", "vulkaninfo", "--summary", timeout=60)
    if vulkan.returncode in (126, 127) or "not found" in vulkan.stderr and not vulkan.stdout:
        result["problem"] = "vulkaninfo is not installed in the machine"
    else:
        result["vulkan"] = parse_vulkan(vulkan.stdout)
        result["hardware"] = any(gpu["hardware"] for gpu in result["vulkan"])
        if not result["hardware"]:
            lines = [l for l in (vulkan.stderr + vulkan.stdout).splitlines()
                     if "ERROR" in l or "denied" in l]
            result["problem"] = "Vulkan only finds software rendering" if result["vulkan"] \
                else "Vulkan finds no GPU" + (f": {lines[0].strip()[:200]}" if lines else "")
    node = next((d for d in machine.plan.devices if "/renderD" in d), None) \
        or report.get("render_node")
    if node:
        video = machine.execute("cemu-run", "vainfo", "--display", "drm", "--device", node,
                                timeout=60)
        if video.returncode == 0:
            result["encoders"] = parse_vaapi(video.stdout)
    return result
