#!/usr/bin/env python3
"""
Tests for what the device says about its software and Wi-Fi network. No device needed:

  python3 -m unittest bluepilot.backend.system.test_identity
"""

import unittest

from bluepilot.backend.system import identity


def wpa(**status):
    return lambda command: status if command == "STATUS" else {}


class BrokenParams:
    def get(self, key):
        raise KeyError(key)


class TestWifiName(unittest.TestCase):
    def test_plain_name(self):
        self.assertEqual(identity.get_wifi_ssid(wpa(wpa_state="COMPLETED", ssid="Garage WiFi")), "Garage WiFi")

    def test_iphone_hotspot_apostrophe(self):
        ssid = r"Sam\xe2\x80\x99s iPhone"
        self.assertEqual(identity.get_wifi_ssid(wpa(wpa_state="COMPLETED", ssid=ssid)), "Sam\u2019s iPhone")

    def test_escaped_backslash_and_quote(self):
        self.assertEqual(identity.decode_ssid(r'a\\b\"c'), 'a\\b"c')

    def test_odd_escape_is_kept_rather_than_failing(self):
        self.assertEqual(identity.decode_ssid("tail\\"), "tail\\")

    def test_hidden_or_missing_name(self):
        self.assertIsNone(identity.get_wifi_ssid(wpa(wpa_state="COMPLETED", ssid=r"\x00\x00\x00")))
        self.assertIsNone(identity.get_wifi_ssid(wpa(wpa_state="COMPLETED")))

    def test_not_connected(self):
        self.assertIsNone(identity.get_wifi_ssid(wpa(wpa_state="SCANNING", ssid="Old")))

    def test_wifi_daemon_not_answering(self):
        def timeout(command):
            raise TimeoutError
        self.assertIsNone(identity.get_wifi_ssid(timeout))


class TestDescribe(unittest.TestCase):
    def test_fields(self):
        params = {"GitCommit": b"abc123\n", "GitBranch": "bp-7.0", "GitRemote": ""}
        self.assertEqual(identity.describe(params, wpa(wpa_state="COMPLETED", ssid="Home")), {
            "git_commit": "abc123", "git_branch": "bp-7.0", "git_remote": None, "wifi_ssid": "Home"})

    def test_unreadable_params_do_not_raise(self):
        self.assertIsNone(identity.describe(BrokenParams(), wpa())["git_commit"])


if __name__ == "__main__":
    unittest.main()
