"""Profile ownership and logout tests, using only disposable directories."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dem_bot import wms_profile


class WmsProfileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.profile = self.directory / wms_profile.PROFILE_NAME

    def make_profile(self):
        self.profile.mkdir()
        (self.profile / "Local State").write_text("{}", encoding="utf-8")

    def test_thread_lease_prevents_two_logins_and_can_be_reacquired(self):
        with wms_profile.ProfileLease(self.directory):
            with self.assertRaises(wms_profile.ProfileBusy):
                with wms_profile.ProfileLease(self.directory):
                    self.fail("another login acquired an active profile")
        with wms_profile.ProfileLease(self.directory) as lease:
            self.assertEqual(lease.profile, self.profile)

    def test_os_lock_failure_releases_local_thread_lease(self):
        with patch.object(Path, "open", side_effect=PermissionError("test lock unavailable")):
            with self.assertRaises(wms_profile.ProfileBusy):
                wms_profile.ProfileLease(self.directory).acquire()
        with wms_profile.ProfileLease(self.directory):
            pass

    def test_busy_live_browser_is_never_attached_or_deleted(self):
        self.make_profile()
        with patch.object(wms_profile, "active_browser", return_value=True):
            with self.assertRaises(wms_profile.ProfileBusy):
                wms_profile.ProfileLease(self.directory).acquire()
        self.assertTrue(wms_profile.has_profile(self.directory))
        with wms_profile.ProfileLease(self.directory):
            pass

    def test_logout_revokes_profile_even_when_login_still_holds_lock(self):
        self.make_profile()
        self.assertTrue(wms_profile.has_profile(self.directory))
        with wms_profile.ProfileLease(self.directory):
            with self.assertRaises(wms_profile.ProfileBusy):
                wms_profile.clear_profile(self.directory)
            self.assertFalse(wms_profile.has_profile(self.directory))
            self.assertTrue((self.profile / "Local State").exists())
        # A future explicit login gets a clean profile. Silent recovery sees
        # has_profile=False first and cannot revive the logged-out session.
        with wms_profile.ProfileLease(self.directory) as lease:
            lease.prepare()
            self.assertFalse((self.profile / "Local State").exists())
            self.assertFalse(wms_profile.has_profile(self.directory))

    def test_retirement_precedes_failed_cleanup(self):
        self.make_profile()
        with patch.object(wms_profile.shutil, "rmtree"):
            wms_profile.clear_profile(self.directory)
        self.assertFalse(self.profile.exists())
        self.assertFalse(wms_profile.has_profile(self.directory))
        retired = list(self.directory.glob(".wms-logged-out-*"))
        self.assertEqual(len(retired), 1)
        self.assertTrue((retired[0] / "Local State").exists())

    def test_profile_with_pending_logout_is_not_reusable_after_recreation(self):
        self.make_profile()
        wms_profile.clear_profile(self.directory)
        self.make_profile()
        self.assertFalse(wms_profile.has_profile(self.directory))

    def test_new_launch_discards_only_stale_endpoint_not_cookies(self):
        self.make_profile()
        (self.profile / "DevToolsActivePort").write_text("invalid-old-endpoint", encoding="utf-8")
        with wms_profile.ProfileLease(self.directory) as lease:
            lease.prepare()
        self.assertTrue((self.profile / "Local State").exists())
        self.assertFalse((self.profile / "DevToolsActivePort").exists())

    def test_silent_prepare_cannot_clear_logout_racing_after_profile_check(self):
        self.make_profile()
        with wms_profile.ProfileLease(self.directory) as lease:
            self.assertTrue(wms_profile.has_profile(self.directory))
            with self.assertRaises(wms_profile.ProfileBusy):
                wms_profile.clear_profile(self.directory)
            with self.assertRaises(wms_profile.ProfileBusy):
                lease.prepare(allow_revoked=False)
        self.assertTrue(wms_profile.is_revoked(self.directory))
        self.assertFalse(wms_profile.has_profile(self.directory))

    def test_missing_profile_does_not_create_profile_on_silent_check(self):
        self.assertFalse(wms_profile.has_profile(self.directory))
        self.assertFalse(self.profile.exists())

    def test_profile_redirect_outside_data_directory_is_rejected(self):
        original = Path.resolve

        def redirected(path, *args, **kwargs):
            if path == self.profile:
                return self.directory.parent / "personal-chrome"
            return original(path, *args, **kwargs)

        with patch.object(Path, "resolve", redirected):
            with self.assertRaisesRegex(ValueError, "thư mục dữ liệu riêng"):
                wms_profile.ProfileLease(self.directory)


if __name__ == "__main__":
    unittest.main()
