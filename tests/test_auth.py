import sys
import types
import unittest
from pathlib import Path

# Permite ejecutar pruebas de autenticación incluso si aiohttp no está instalado localmente
if "aiohttp" not in sys.modules:
    try:
        import aiohttp  # noqa: F401
    except ImportError:
        fake_aiohttp = types.ModuleType("aiohttp")
        fake_web = types.SimpleNamespace(
            Application=object,
            AppRunner=object,
            TCPSite=object,
            Request=object,
            Response=object,
            StreamResponse=object,
            FileResponse=object,
            WebSocketResponse=object,
            WSMsgType=types.SimpleNamespace(TEXT=1),
            json_response=lambda *a, **kw: None,
        )
        fake_aiohttp.web = fake_web
        sys.modules["aiohttp"] = fake_aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from remote_radio_galvarino import RotatingAuthManager  # noqa: E402


class TestRotatingAuthManager(unittest.TestCase):
    def test_password_format_and_valid_login(self):
        auth = RotatingAuthManager(rotation_seconds=60)
        pwd, rem, total = auth.get_status()
        self.assertEqual(len(pwd), 9)
        self.assertEqual(pwd[4], "-")
        self.assertEqual(total, 60)
        self.assertGreaterEqual(rem, 0)

        # Acepta sin guion y en minúsculas
        token, err, status = auth.verify_and_create_session(
            pwd.replace("-", "").lower(), "192.168.1.10"
        )
        self.assertEqual(status, 200)
        self.assertIsNone(err)
        self.assertIsNotNone(token)
        self.assertTrue(auth.is_valid_token(token))

    def test_rotation_invalidates_previous_password(self):
        auth = RotatingAuthManager(rotation_seconds=60)
        old_pwd, _, _ = auth.get_status()
        new_pwd = auth.rotate_now()
        self.assertNotEqual(old_pwd, new_pwd)

        token, err, status = auth.verify_and_create_session(old_pwd, "192.168.1.11")
        self.assertIsNone(token)
        self.assertEqual(status, 401)
        self.assertIsNotNone(err)

    def test_rate_limit_blocks_after_five_failures(self):
        auth = RotatingAuthManager(rotation_seconds=60)
        ip = "192.168.1.55"
        for _ in range(5):
            _, _, status = auth.verify_and_create_session("XXXX-0000", ip)
            self.assertEqual(status, 401)

        token, _, status = auth.verify_and_create_session("XXXX-0000", ip)
        self.assertIsNone(token)
        self.assertEqual(status, 429)

    def test_revoke_all_sessions(self):
        auth = RotatingAuthManager(rotation_seconds=60)
        pwd, _, _ = auth.get_status()
        t1, _, _ = auth.verify_and_create_session(pwd, "192.168.1.20")
        t2, _, _ = auth.verify_and_create_session(pwd, "192.168.1.21")
        self.assertEqual(auth.active_session_count(), 2)
        revoked = auth.revoke_all_sessions()
        self.assertEqual(revoked, 2)
        self.assertFalse(auth.is_valid_token(t1))
        self.assertFalse(auth.is_valid_token(t2))


if __name__ == "__main__":
    unittest.main()
