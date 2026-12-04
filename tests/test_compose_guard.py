#!/usr/bin/env python3
"""Tests for scripts/compose_guard.py. Run: python3 tests/test_compose_guard.py"""
import importlib.util
import os
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "compose_guard", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "compose_guard.py"))
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "repo")
        self.data = os.path.join(self.tmp.name, "data")
        os.makedirs(self.repo)
        os.makedirs(self.data)

    def config(self, **svc):
        service = {"image": "postgres:18", "volumes": [{"type": "bind", "source": self.data, "target": "/d"}]}
        service.update(svc)
        return {"name": "demo", "services": {"db": service},
                "volumes": {"socket": {"name": "demo_socket"}},
                "networks": {"default": {"name": "demo_default", "ipam": {}}}}

    def check(self, config, env_files=(), networks=()):
        return guard.violations(config, env_files, box="demo", project="demo",
                                roots=[self.repo, self.data], networks=networks)

    def refused(self, config, text, **kw):
        found = self.check(config, **kw)
        self.assertTrue(any(text in v for v in found), f"{text!r} not in {found}")


class Allowed(Base):
    def test_an_ordinary_stack(self):
        c = self.config(network_mode="none", restart="unless-stopped", container_name="demo-db",
                        build={"context": self.repo, "dockerfile": "Dockerfile"}, image="demo-db")
        c["x-logging"] = {}
        self.assertEqual(self.check(c, env_files=[os.path.join(self.data, "db.env")]), [])

    def test_a_listed_external_network(self):
        c = self.config()
        c["networks"]["house"] = {"name": "house_default", "external": True}
        self.assertEqual(self.check(c, networks=["house_default"]), [])
        self.refused(c, "joining 'house_default'")


class Refused(Base):
    def test_mounts_outside_the_box(self):
        for source in ("/", "/var/run/docker.sock", os.path.join(self.repo, "..")):
            self.refused(self.config(volumes=[{"type": "bind", "source": source, "target": "/h"}]), "outside")

    def test_a_symlink_that_leaves_the_box(self):
        link = os.path.join(self.repo, "innocent")
        os.symlink("/etc", link)
        self.refused(self.config(volumes=[{"type": "bind", "source": link, "target": "/h"}]), "mounts /etc")

    def test_a_sibling_folder_with_the_same_prefix(self):
        self.refused(self.config(volumes=[{"type": "bind", "source": self.repo + "-other", "target": "/h"}]),
                     "outside")

    def test_powers(self):
        for key, value in (("privileged", True), ("pid", "host"), ("cap_add", ["SYS_ADMIN"]),
                           ("devices", ["/dev/sda"]), ("volumes_from", ["container:gent-x"]),
                           ("post_start", [{}]), ("provider", {}), ("a_setting_from_next_year", 1)):
            self.refused(self.config(**{key: value}), f"{key!r} is not allowed")
        self.refused(self.config(network_mode="host"), "network_mode 'host'")
        self.refused(self.config(network_mode="container:gent-x"), "network_mode")
        self.refused(self.config(security_opt=["seccomp=unconfined"]), "security_opt")

    def test_reaching_other_projects(self):
        c = self.config()
        c["name"] = "other"
        self.refused(c, "must be 'demo'")
        c = self.config()
        c["volumes"]["socket"] = {"name": "gent-x-home"}
        self.refused(c, "another project")
        c = self.config()
        c["volumes"]["socket"] = {"name": "demo_socket", "driver_opts": {"type": "none", "device": "/"}}
        self.refused(c, "driver_opts")
        c = self.config()
        c["volumes"]["socket"] = {"name": "demo_socket", "external": True}
        self.refused(c, "external")
        c = self.config()
        c["networks"]["default"] = {"name": "demo_default", "ipam": {"config": [{"subnet": "192.168.1.0/24"}]}}
        self.refused(c, "plain bridge")
        self.refused(self.config(container_name="gent-demo"), "container_name")

    def test_builds(self):
        self.refused(self.config(build={"context": "/home"}), "build context")
        self.refused(self.config(build={"context": "https://example.com/x.git"}), "build context")
        self.refused(self.config(build={"context": self.repo, "dockerfile": "/etc/passwd"}), "dockerfile")
        self.refused(self.config(build={"context": self.repo, "additional_contexts": {}}), "additional_contexts")
        self.refused(self.config(build={"context": self.repo}, image="ghcr.io/esphome/esphome:stable"),
                     "builds an image named")

    def test_host_files_by_other_doors(self):
        self.refused(self.config(), "env_file", env_files=["/etc/environment"])
        c = self.config()
        c["secrets"] = {"k": {"file": "/etc/shadow"}}
        self.refused(c, "top-level 'secrets'")


class Text(unittest.TestCase):
    def test_include_and_extends_are_seen(self):
        for text in ("include:\n  - x.yaml\n", "services:\n  a:\n    extends:\n      file: x\n",
                     "services:\n  a: {extends: {service: b}}\n", '"include": [x]\n'):
            self.assertTrue(guard.pulls_in_files(text), text)
        self.assertFalse(guard.pulls_in_files("# the dump includes: files\nservices:\n  a:\n    image: x\n"))


class Commands(unittest.TestCase):
    def test_what_gets_checked(self):
        for args in (["up", "-d"], ["--profile", "backup", "run", "--rm", "backup"], ["build", "api"],
                     ["exec", "db", "sh"], ["--profile", "*", "start", "daemon"]):
            self.assertTrue(guard.needs_check(args), args)
        for args in (["ps"], ["--profile", "*", "config", "--format", "json"], ["stop", "backend"], ["down"], []):
            self.assertFalse(guard.needs_check(args), args)


if __name__ == "__main__":
    unittest.main()
