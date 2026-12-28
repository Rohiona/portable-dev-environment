"""Only the installation that owns the code may provide its rendering dependencies."""

from pathlib import Path
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prreview import react_locks as locks


def npm(**extra):
    packages = {"": {}, "node_modules/react": {"version": "18.3.1"},
                "node_modules/react-dom": {"version": "18.3.1"}, **extra}
    return json.dumps(dict(lockfileVersion=3, packages=packages)).encode()


def inspect(files):
    files = {"package-lock.json": npm(), "package.json": b"{}", "ui/view.tsx": b"...", **files}
    items = {k: (k, b"100644", len(v)) for k,v in files.items()}
    copied = {k:k for k in files if k.endswith(("package.json", ".tsx"))}
    return locks.collect(items, copied, lambda key, size: files[key])["ui"]


class LockData(unittest.TestCase):
    def test_payload_redaction(self):
        data = npm(**{"node_modules/unused": {"resolved": "https://example.invalid/not-exported"}})
        info = inspect({"package-lock.json":data})
        self.assertEqual(info, dict(lock="package-lock.json", directory=".",
                                    versions={"react":"18.3.1","react-dom":"18.3.1"}))

    def test_inner_lock_is_a_boundary_even_when_unusable(self):
        for changes in [
            {"ui/yarn.lock": b""},
            {"ui/pnpm-lock.yaml": b"", "ui/package-lock.json": npm()},
            {"ui/package-lock.json": b"not JSON"},
            {"ui/package-lock.json": b'{"lockfileVersion":1}'},
            {"ui/package-lock.json": b'{"lockfileVersion":3,"packages":{},"packages":{}}'},
            {"ui/package-lock.json": b'[' * 5000},
            {"ui/package.json": b"{}"},
            {"package.json": b'{"dependencies":{"react":"19.0.0"}}'},
        ]:
            with self.subTest(paths=list(changes)):
                self.assertIn("error", inspect(changes))

    def test_only_exact_unambiguous_registry_versions(self):
        for change in [
            {"node_modules/react": {"version":"^18.3.1"}},
            {"node_modules/react": {"version":"18.3.1", "link":True}},
            {"node_modules/react": {"version":"18.3.1", "name":"other"}},
            {"node_modules/react": {"version":"18.3.1", "resolved":"file:other"}},
            {"node_modules/react-dom/node_modules/react":{"version":"18.3.1"}},
            {"ui/node_modules/react":{"version":"18.3.1"}},
            {"node_modules/react-dom":None},
        ]:
            with self.subTest(change=change):
                self.assertIn("error", inspect({"package-lock.json":npm(**change)}))

    def test_no_read_for_irrelevant_links_or_excessive_files(self):
        items = {
            "other/package-lock.json": ("unused", b"100644", 3),
            "ui/package-lock.json": ("link", b"120000", 10),
            "lib/npm-shrinkwrap.json": ("big", b"100644", locks.MAX_LOCK + 1),
        }
        scopes = locks.collect(items, ["ui/view.tsx","lib/widget.ts"], lambda *args: self.fail())
        self.assertEqual(set(scopes), {"ui", "lib"})
        for record in scopes.values():
            self.assertIn("error",record)


if __name__ == "__main__":
    unittest.main()
