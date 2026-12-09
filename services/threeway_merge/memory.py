"""Memory available to the retrieval worker, including shared container limits."""

import re
import sys
from pathlib import Path, PurePosixPath

import psutil


def _read(path):
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _mount_path(field):
    # mountinfo escapes whitespace and backslashes as octal sequences.
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), field)


def _memory_groups(membership, mountinfo):
    controllers = {}
    for line in membership.splitlines():
        fields = line.split(":", 2)
        if len(fields) == 3:
            if fields[0:2] == ["0", ""]:
                controllers["cgroup2"] = fields[2]
            elif "memory" in fields[1].split(","):
                controllers["cgroup"] = fields[2]

    for line in mountinfo.splitlines():
        mount, sep, options = line.partition(" - ")
        parts, opts = mount.split(), options.split()
        if not sep or len(parts) < 5 or len(opts) < 3 or opts[0] not in controllers:
            continue
        version = opts[0]
        if version == "cgroup" and "memory" not in opts[2].split(","):
            continue
        root = PurePosixPath(_mount_path(parts[3]))
        mountpoint = Path(_mount_path(parts[4]))
        path = PurePosixPath(controllers[version])
        # Some container namespaces report a path relative to the mounted subtree.
        if not path.is_absolute() or ".." in path.parts:
            relative = PurePosixPath(".")
        else:
            relative = path.relative_to(root if path.is_relative_to(root) else "/")
        current = mountpoint.joinpath(*relative.parts)
        while True:
            yield current, version
            if current == mountpoint:
                break
            current = current.parent


def _cgroup_memory(membership, mountinfo):
    tightest = {}
    for group, version in _memory_groups(membership, mountinfo):
        v2 = version == "cgroup2"
        cap = _read(group / ("memory.max" if v2 else "memory.limit_in_bytes"))
        if not cap.isdecimal() or (not v2 and int(cap) >= 2**60):
            continue  # v2 "max", absent memory controller or v1's unlimited sentinel
        used = _read(group / ("memory.current" if v2 else "memory.usage_in_bytes"))
        stat = {parts[0]: int(parts[1]) for line in _read(group / "memory.stat").splitlines()
                if len(parts := line.split()) == 2 and parts[1].isdecimal()}
        anon = stat.get("anon" if v2 else "total_rss")
        file = stat.get("file" if v2 else "total_cache")
        inactive = stat.get("inactive_file" if v2 else "total_inactive_file")
        dirty = stat.get("file_dirty" if v2 else "total_dirty")
        writeback = stat.get("file_writeback" if v2 else "total_writeback")
        snapshot = {"cgroup_limit_bytes": int(cap), "cgroup_free_bytes": 0,
                    "cgroup_reclaimable_bytes": 0, "cgroup_available_bytes": 0}
        if anon is not None:
            snapshot["cgroup_anon_bytes"] = anon
        if file is not None:
            snapshot["cgroup_file_bytes"] = file
        if used.isdecimal():
            usage = int(used)
            # Only clean, inactive file cache can yield space without writeback.
            # Missing counters get no credit. Charge any over-limit usage first.
            credit = 0
            if None not in (file, inactive, dirty, writeback):
                credit = max(0, min(usage, file, inactive) - dirty - writeback)
            snapshot.update(cgroup_current_bytes=usage, cgroup_free_bytes=max(0, int(cap) - usage),
                            cgroup_reclaimable_bytes=credit,
                            cgroup_available_bytes=max(0, int(cap) - usage + credit))
        if not tightest or snapshot["cgroup_available_bytes"] < tightest["cgroup_available_bytes"]:
            tightest = snapshot
    return tightest


def memory_snapshot():
    host_available = psutil.virtual_memory().available
    data = {"host_available_bytes": host_available, "rss_bytes": psutil.Process().memory_info().rss}
    if sys.platform.startswith("linux"):
        data.update(_cgroup_memory(_read(Path("/proc/self/cgroup")), _read(Path("/proc/self/mountinfo"))))
    data["available_bytes"] = min(host_available, data.get("cgroup_available_bytes", host_available))
    torch = sys.modules.get("torch")
    if torch is not None and torch.cuda.is_initialized():
        free, total = torch.cuda.mem_get_info()
        data.update(vram_free_bytes=free, vram_total_bytes=total,
                    vram_allocated_bytes=torch.cuda.memory_allocated(),
                    vram_peak_bytes=torch.cuda.max_memory_allocated())
    return data
