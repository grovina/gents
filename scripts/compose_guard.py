"""What a box's own compose file may ask of the host.

The box writes the file and the host runs it with the host user's docker access, so a file that reaches outside the
box's own folders is a way out of the box. This is an allowlist: a setting it does not know is refused.

Pure apart from resolving symlinks: gent hands it the parsed `docker compose config` and the folders the box owns.
"""
import os
import re

TOP_KEYS = {"name", "services", "volumes", "networks"}
SERVICE_KEYS = {
    "build", "cap_drop", "command", "container_name", "cpus", "depends_on", "entrypoint", "env_file",
    "environment", "expose", "extra_hosts", "healthcheck", "hostname", "image", "init", "labels", "logging",
    "mem_limit", "mem_reservation", "memswap_limit", "network_mode", "networks", "pids_limit", "platform",
    "ports", "profiles", "pull_policy", "read_only", "restart", "security_opt", "shm_size", "stop_grace_period",
    "stop_signal", "tmpfs", "user", "volumes", "working_dir",
}
BUILD_KEYS = {"context", "dockerfile", "args", "target", "labels", "platforms"}
LOG_DRIVERS = {None, "", "json-file", "local", "journald"}

# `include:` and `extends:` pull in files that are read again at run time, after the check.
PULLS_IN = re.compile(r"""(?m)(^|[{,])\s*-?\s*["']?(include|extends)["']?\s*:""")


def within(path, roots):
    """Is `path`, with every symlink followed, one of `roots` or inside one?"""
    real = os.path.realpath(path)
    for root in roots:
        r = os.path.realpath(root)
        if real == r or real.startswith(r.rstrip(os.sep) + os.sep):
            return True
    return False


def pulls_in_files(text):
    return bool(PULLS_IN.search(text))


def violations(config, env_files, *, box, project, roots, networks=()):
    """Reasons to refuse, as sentences; empty when the file stays inside the box's folders.
    `config` is `docker compose config --format json` over every profile, `env_files` the paths its services name,
    `roots` the host folders the box owns, `networks` the external networks the host lets it join."""
    out = []
    own = (f"{box}-", f"{project}-")

    if config.get("name") != project:
        out.append(f"the project is named {config.get('name')!r}; it must be {project!r}")
    for key in config:
        if key not in TOP_KEYS and not key.startswith("x-"):
            out.append(f"top-level {key!r} is not allowed")

    volumes = config.get("volumes") or {}
    services = config.get("services") or {}

    for sname, svc in services.items():
        at = f"service {sname}:"
        for key in svc:
            if key not in SERVICE_KEYS and not key.startswith("x-"):
                out.append(f"{at} {key!r} is not allowed")

        mode = svc.get("network_mode")
        if mode and mode not in ("none", "bridge") and not (
                mode.startswith("service:") and mode.split(":", 1)[1] in services):
            out.append(f"{at} network_mode {mode!r} is not allowed")
        for opt in svc.get("security_opt") or []:
            if opt not in ("no-new-privileges", "no-new-privileges:true"):
                out.append(f"{at} security_opt {opt!r} is not allowed")
        cname = svc.get("container_name")
        if cname and not cname.startswith(own):
            out.append(f"{at} container_name {cname!r} must start with {own[0]!r}")
        driver = (svc.get("logging") or {}).get("driver")
        if driver not in LOG_DRIVERS:
            out.append(f"{at} logging driver {driver!r} is not allowed")

        for mount in svc.get("volumes") or []:
            kind, source = mount.get("type"), mount.get("source")
            if kind == "bind":
                if not source or not within(source, roots):
                    out.append(f"{at} mounts {os.path.realpath(source or '/')}, outside the box's folders")
            elif kind == "volume":
                if source and source not in volumes:
                    out.append(f"{at} volume {source!r} is not one the file declares")
            elif kind != "tmpfs":
                out.append(f"{at} mount type {kind!r} is not allowed")

        build = svc.get("build")
        if build:
            for key in build:
                if key not in BUILD_KEYS:
                    out.append(f"{at} build {key!r} is not allowed")
            context = build.get("context") or ""
            if "://" in context or not os.path.isabs(context) or not within(context, roots):
                out.append(f"{at} build context {context!r} is outside the box's folders")
            elif not within(os.path.join(context, build.get("dockerfile") or "Dockerfile"), roots):
                out.append(f"{at} dockerfile is outside the box's folders")
            # A built image is tagged with `image:`; any other name would replace an image the host runs elsewhere.
            if svc.get("image") and not svc["image"].startswith(own):
                out.append(f"{at} builds an image named {svc['image']!r}; the name must start with {own[0]!r}")

    for path in env_files:
        if not within(path, roots):
            out.append(f"env_file {os.path.realpath(path)} is outside the box's folders")

    for key, vol in volumes.items():
        vol = vol or {}
        extra = set(vol) - {"name", "labels", "driver"}
        if extra or vol.get("driver") not in (None, "", "local"):
            out.append(f"volume {key}: {', '.join(sorted(extra)) or 'its driver'} is not allowed")
        if vol.get("name", f"{project}_{key}") != f"{project}_{key}":
            out.append(f"volume {key}: the name {vol['name']!r} belongs to another project")

    for key, net in (config.get("networks") or {}).items():
        net = net or {}
        if net.get("external"):
            if net.get("name", key) not in networks:
                out.append(f"network {key}: joining {net.get('name', key)!r} is not allowed")
            continue
        extra = set(net) - {"name", "driver", "internal", "ipam", "labels"}
        if extra or net.get("driver") not in (None, "", "bridge") or net.get("ipam"):
            out.append(f"network {key}: only a plain bridge network is allowed")
        if net.get("name", f"{project}_{key}") != f"{project}_{key}":
            out.append(f"network {key}: the name {net['name']!r} belongs to another project")

    return out


READ_ONLY = {"config", "ps", "logs", "down", "stop", "kill", "rm", "images", "version", "ls", "top", "events"}
_TAKES_VALUE = {"--profile", "-p", "--project-name", "-f", "--file", "--env-file", "--project-directory",
                "--ansi", "--progress", "--parallel"}


def needs_check(args):
    """Does this `docker compose` command line start, build or enter anything? Only the commands known to only
    look or stop go unchecked, so a stack with a refused file can still be inspected and shut down."""
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a.startswith("-"):
            skip = a in _TAKES_VALUE
        else:
            return a not in READ_ONLY
    return False
