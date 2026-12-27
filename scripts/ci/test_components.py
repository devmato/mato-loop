"""Exercise component publication without registry access or publishing anything."""

import importlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import components as c

native = importlib.import_module("native-assets")
OLD, HEAD = "a" * 40, "b" * 40
BASE = dict.fromkeys(c.COMPONENTS, OLD)


class ComponentTests(unittest.TestCase):
    def setUp(self):
        self.releases = {OLD: c.release_assets(OLD, BASE)}
        self.enterContext(patch.object(c, "published", self.releases.get))

    def test_select_keeps_last_complete_bridge_until_both_components_change(self):
        with (patch.object(c, "git", lambda command, *_: f"native-{OLD}" if command == "describe" else OLD),
              patch.object(c.subprocess, "run"), patch.object(c, "unchanged") as same):
            same.return_value = True
            self.assertEqual(c.select(HEAD), BASE)
            same.side_effect = lambda new, previous, key: key == "agent"
            self.assertEqual(c.select(HEAD), {**BASE, "desktop": HEAD, "web": HEAD})
            same.side_effect = None
            same.return_value = False
            self.assertEqual(c.select(HEAD), dict.fromkeys(c.COMPONENTS, HEAD))

    def test_skip_packages_but_keep_native_desktop_tests(self):
        with (patch.object(c, "select", return_value=BASE), patch.object(c, "target", return_value={}),
              patch("builtins.print") as output):
            native.plan(HEAD, "develop")
        output.assert_any_call("packages=false")
        jobs = json.loads(output.call_args.args[0].removeprefix("matrix="))["include"]
        self.assertEqual([(job["target"], job["desktop"], job["agent"]) for job in jobs],
                         [("linux-x64", False, False), ("windows-x64", False, False)])

    def test_agent_only_and_release_promotion(self):
        refs = {**BASE, "agent": HEAD}
        self.assertEqual(native.required(HEAD, refs, "develop"), {
            (HEAD, platform): {"agent"} for platform in c.DEVELOP_TARGETS
        })
        self.releases[HEAD] = c.release_assets(HEAD, refs)
        self.assertEqual(native.required(HEAD, refs, "release"), {
            (HEAD, c.MAC): {"agent"}, (OLD, c.MAC): {"agent", "desktop"},
        })
        self.releases[OLD].remove(f"matoloop-desktop-{OLD}.json")
        with self.assertRaisesRegex(SystemExit, "incomplete"):
            native.required(HEAD, refs, "release")

    def test_backend_only_publication_creates_just_a_manifest_and_retry_reuses_it(self):
        data = {"backend": HEAD, **{key: {"revision": OLD} for key in BASE}}
        with (tempfile.TemporaryDirectory() as root, patch.object(c, "select", return_value=BASE),
              patch.object(c, "manifest", return_value=data),
              patch.dict(os.environ, MATOLOOP_COMPONENTS=json.dumps(data), GITHUB_REPOSITORY="owner/name"),
              patch.object(c.subprocess, "run") as run):
            native.publish(Path(root), HEAD, "develop")
            self.assertEqual(run.call_args.args[0][:4], ["gh", "release", "create", f"native-{HEAD}"])
            self.assertEqual(json.loads((Path(root) / c.marker(BASE)).read_text()), data)
            self.releases[HEAD] = {c.marker(BASE)}
            native.publish(Path(root), HEAD, "develop")
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
