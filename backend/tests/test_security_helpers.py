import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from security_helpers import LogoFetchError, public_addresses, safe_frontend_file, fetch_public_url


class SecurityTests(unittest.TestCase):
    def test_private_dns_is_blocked(self):
        for ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1"):
            with self.subTest(ip=ip), patch("socket.getaddrinfo", return_value=[(socket.AF_INET, 1, 6, "", (ip, 80))]):
                with self.assertRaises(LogoFetchError):
                    public_addresses("example.test", 80)

    def test_mixed_dns_is_blocked(self):
        answers = [(socket.AF_INET, 1, 6, "", (ip, 80)) for ip in ("8.8.8.8", "127.0.0.1")]
        with patch("socket.getaddrinfo", return_value=answers):
            with self.assertRaises(LogoFetchError):
                public_addresses("example.test", 80)

    def test_disallowed_url_fails_without_network(self):
        for url in ("file:///etc/passwd", "http://localhost:8080", "https://user:pass@example.com"):
            with self.subTest(url=url), patch("socket.getaddrinfo") as dns:
                with self.assertRaises(LogoFetchError):
                    fetch_public_url(url)
                dns.assert_not_called()

    def test_file_containment(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "build"
            root.mkdir()
            (root / "index.html").write_text("ok")
            (base / "secret.txt").write_text("secret")
            self.assertEqual(safe_frontend_file(root, "index.html"), root / "index.html")
            self.assertIsNone(safe_frontend_file(root, "missing"))
            with self.assertRaises(ValueError):
                safe_frontend_file(root, "../secret.txt")
            (root / "escape").symlink_to(base / "secret.txt")
            with self.assertRaises(ValueError):
                safe_frontend_file(root, "escape")


if __name__ == "__main__":
    unittest.main()
