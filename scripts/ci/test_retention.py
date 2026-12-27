"""Exercise the publisher's retention command without GitHub or Docker access."""

import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import retention as r
from components import COMPONENTS, release_assets


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(UTC)
        self.versions = {f"2026-01-01-{i:08x}": f"{i:08x}" + "a" * 32 for i in range(21)}
        self.old, self.head = list(self.versions.values())[0], list(self.versions.values())[-1]
        self.tags = {f"native-{sha}": sha for sha in self.versions.values()}
        self.images = {name: [] for name in r.IMAGES}
        self.releases = []
        self.deleted = []
        for i, (version, sha) in enumerate(self.versions.items()):
            date = (self.now - timedelta(days=40 - i)).isoformat()
            self.releases.append(
                {
                    "id": i + 1,
                    "tag_name": f"native-{sha}",
                    "target_commitish": sha,
                    "published_at": date,
                    "updated_at": date,
                    "name": f"MatoLoop native packages {sha[:8]}",
                    "prerelease": True,
                    "draft": False,
                    "immutable": False,
                    "author": {"login": "github-actions[bot]"},
                    "assets": [{"name": a, "state": "uploaded"} for a in release_assets(sha)],
                }
            )
            for items in self.images.values():
                tags = [version, "develop"] if sha == self.head else [version]
                items.append(
                    {
                        "id": i + 1,
                        "name": f"sha256:{i:064x}",
                        "created_at": date,
                        "metadata": {"container": {"tags": tags}},
                    }
                )

    def plan(self):
        return [
            sha
            for _, sha, *_ in r.candidates(
                self.head, self.versions, self.tags, self.releases, self.images, self.now
            )
        ]

    def test_keep_twenty_and_all_recent_across_packages(self):
        self.assertEqual(self.plan(), [self.old])
        self.images["matoloop-agent"][0]["created_at"] = (self.now - r.AGE).isoformat()
        self.assertNotIn(self.old, self.plan())
        self.releases[1]["published_at"] = self.now.isoformat()
        self.assertEqual(self.plan(), [])

    def test_pins_stable_and_ambiguous_sets_protect_all_images(self):
        for tag in ("keep-office", next(iter(self.versions))):
            self.tags[tag] = self.old
            self.assertEqual(self.plan(), [])
            del self.tags[tag]
        for tag in ("latest", "develop", "custom"):
            labels = self.images["mato-loop"][0]["metadata"]["container"]["tags"]
            labels.append(tag)
            self.assertEqual(self.plan(), [])
            labels.pop()
        self.releases[0]["assets"].pop()
        self.assertEqual(self.plan(), [])

    def api(self, path, *args):
        if args == ("--method", "DELETE"):
            self.deleted.append(path)
            return
        if path.endswith("/branches/develop"):
            return {"commit": {"sha": self.head}}
        if path.endswith(f"/git/ref/tags/native-{self.old}"):
            return {"object": {"type": "commit", "sha": self.old}}
        rows = {
            f"{r.API}/tags": [{"name": t, "commit": {"sha": s}} for t, s in self.tags.items()],
            f"{r.API}/releases": self.releases,
            **{r.package_path(name): items for name, items in self.images.items()},
        }
        if path.endswith("/1"):
            return rows[path[:-2]][0]
        self.assertEqual(args, ("--paginate", "--slurp"))
        items = rows[path.removesuffix("?per_page=100")]
        return [items[:1], items[1:]]

    def run_prune(self, apply=True, revision=None):
        env = dict(
            GITHUB_ACTIONS="true",
            GITHUB_REPOSITORY=r.REPO,
            GITHUB_EVENT_NAME="push",
            GITHUB_REF="refs/heads/develop",
            GITHUB_SHA=self.head,
        )
        config = {
            "config": {
                "Labels": {
                    "org.opencontainers.image.revision": revision or self.old,
                    "org.opencontainers.image.version": next(iter(self.versions)),
                    "org.opencontainers.image.source": f"https://github.com/{r.REPO}",
                }
            }
        }
        with (
            patch.dict(os.environ, env),
            patch.object(r, "api", side_effect=self.api),
            patch.object(r, "history", return_value=self.versions),
            patch.object(r.time, "sleep"),
            patch.object(r.subprocess, "check_output", return_value=json.dumps(config)),
        ):
            r.prune(self.head, ["--apply"] if apply else [])

    def test_dry_run_and_digest_mismatch_never_delete(self):
        self.run_prune(apply=False)
        self.run_prune(revision=self.head)
        self.assertEqual(self.deleted, [])

    def test_age_floor_keeps_more_than_twenty_recent_releases(self):
        for i, release in enumerate(self.releases):
            release["published_at"] = (self.now - r.AGE + timedelta(minutes=i)).isoformat()
        self.assertEqual(self.plan(), [])

    def test_selective_release_keeps_older_native_target_without_pinning_expired_images(self):
        refs = dict.fromkeys(COMPONENTS, self.old)
        self.releases[-1]["assets"] = [{"name": name, "state": "uploaded"} for name in release_assets(self.head, refs)]
        self.run_prune()
        self.assertEqual(self.deleted, [f"{r.package_path(name)}/1" for name in r.IMAGES])

    def test_recheck_all_packages_before_first_delete(self):
        original = self.api
        path = f"{r.package_path('matoloop-server')}/1"

        def changed(endpoint, *args):
            item = original(endpoint, *args)
            if endpoint == path:
                item["metadata"]["container"]["tags"].append("latest")
            return item

        with patch.object(self, "api", changed), self.assertRaisesRegex(SystemExit, "Changed GHCR"):
            self.run_prune()
        self.assertEqual(self.deleted, [])

    def test_pull_requests_cannot_apply(self):
        with (
            patch.dict(os.environ, GITHUB_EVENT_NAME="pull_request"),
            patch.object(r, "api") as api,
        ):
            with self.assertRaisesRegex(SystemExit, "restricted"):
                r.prune(self.head, ["--apply"])
            api.assert_not_called()

    def test_delete_eligible_images_then_release_then_tag(self):
        self.images["matoloop-agent"].append({"metadata": {"container": {"tags": []}}})
        self.run_prune()
        self.assertEqual(
            self.deleted,
            [
                *(f"{r.package_path(name)}/1" for name in r.IMAGES),
                f"{r.API}/releases/1",
                f"{r.API}/git/refs/tags/native-{self.old}",
            ],
        )

    def test_changed_tags_or_incomplete_publication_stop_before_deletion(self):
        with patch.object(r, "git_tags", side_effect=[self.tags, {**self.tags, "pin": self.old}]):
            with self.assertRaisesRegex(SystemExit, "Git refs changed"):
                self.run_prune()
        self.images["matoloop-agent"].pop()
        with self.assertRaisesRegex(SystemExit, "Missing current"):
            self.run_prune()
        self.assertEqual(self.deleted, [])

    def test_api_denial_stops_before_removing_native_downloads(self):
        with patch.object(r, "delete", side_effect=PermissionError) as delete:
            with self.assertRaises(PermissionError):
                self.run_prune()
            delete.assert_called_once_with(f"{r.package_path('mato-loop')}/1")


if __name__ == "__main__":
    unittest.main(buffer=True)
