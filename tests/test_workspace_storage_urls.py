import os
import unittest
from unittest.mock import patch

from app.services.workspace_storage_urls import workspace_storage_download_url, workspace_storage_public_url


class WorkspaceStorageDownloadTests(unittest.TestCase):
    public = "https://storage.example"
    direct = "https://192.0.2.3"

    def test_worker_preserves_signed_path_and_query(self):
        suffix = "/storage/v1/object/sign/media/a%2Fb%20c.png?token=a%2Bb%3D&v=1"
        with patch.dict(os.environ, {"WORKSPACE_STORAGE_PUBLIC_URL": self.public + "/", "SUPABASE_URL": self.direct + "/"}):
            self.assertEqual(workspace_storage_download_url("https://STORAGE.EXAMPLE:443" + suffix), self.direct + suffix)

    def test_published_links_keep_the_public_domain(self):
        suffix = "/storage/v1/object/sign/media/file%2Fname?token=a%2Bb%3D"
        with patch.dict(os.environ, {"WORKSPACE_STORAGE_PUBLIC_URL": self.public, "SUPABASE_URL": self.direct}):
            self.assertEqual(workspace_storage_public_url(self.direct + suffix), self.public + suffix)
            self.assertEqual(workspace_storage_public_url(self.public + suffix), self.public + suffix)
            provider = "https://provider.example" + suffix
            self.assertEqual(workspace_storage_public_url(provider), provider)

    def test_only_the_configured_https_storage_origin_is_routed(self):
        with patch.dict(os.environ, {"WORKSPACE_STORAGE_PUBLIC_URL": self.public, "SUPABASE_URL": self.direct}):
            for url in (
                "https://storage.example.evil.test/storage/v1/object/public/a",
                "https://storage.example:9443/storage/v1/object/public/a",
                "https://storage.example@third.example/storage/v1/object/public/a",
                "http://storage.example/storage/v1/object/public/a",
                self.public + "/rest/v1/table",
                self.direct + "/storage/v1/object/public/a",
            ):
                with self.subTest(url=url):
                    self.assertEqual(workspace_storage_download_url(url), url)

    def test_other_services_and_insecure_destinations_keep_original_url(self):
        url = self.public + "/storage/v1/object/public/media/f.png"
        for public, direct in (("", self.direct), (self.public, ""), (self.public, "http://192.0.2.3")):
            with self.subTest(public=public, direct=direct), patch.dict(os.environ, {
                "WORKSPACE_STORAGE_PUBLIC_URL": public, "SUPABASE_URL": direct,
            }):
                self.assertEqual(workspace_storage_download_url(url), url)
