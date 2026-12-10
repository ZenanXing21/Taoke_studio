"""Regression coverage for opening Studio on Windows when a port is in use."""
from contextlib import contextmanager
from http.client import HTTPConnection
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import server


@contextmanager
def run_service(service):
    with service:
        worker = threading.Thread(target=service.serve_forever, kwargs={"poll_interval": .01})
        worker.start()
        try:
            yield service.server_port
        finally:
            service.shutdown()
            worker.join()


class StartupTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        data = patch.object(server.m, "DATA", Path(directory.name))
        data.start()
        self.addCleanup(data.stop)

    def test_dotenv_defaults_to_server_directory_and_preserves_environment(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"ARK_MODEL": "injected"}, clear=True):
            directory = Path(folder)
            (directory / ".env").write_text(
                '# Settings\nARK_MODEL=file\nDEEPSEEK_API_KEY="test=#123" # comment\n'
                'STUDIO_TTS_URL=https://example.test/audio?version=1#fragment\n'
                'STUDIO_TTS_VOICE= # optional\n', encoding="utf-8-sig"
            )
            with patch.object(server.m, "HERE", directory):
                server.load_env_file()
            self.assertEqual(os.environ["ARK_MODEL"], "injected")
            self.assertEqual(os.environ["DEEPSEEK_API_KEY"], "test=#123")
            self.assertEqual(os.environ["STUDIO_TTS_URL"], "https://example.test/audio?version=1#fragment")
            self.assertEqual(os.environ["STUDIO_TTS_VOICE"], "")

    def test_malformed_dotenv_does_not_apply_partial_configuration(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, clear=True):
            config = Path(folder) / "studio.env"
            config.write_text("ARK_MODEL=test\nARK_API_KEY='example-token\n", encoding="utf-8")
            with self.assertRaises(OSError) as failure:
                server.load_env_file(config)
            self.assertIn("第 2 行", str(failure.exception))
            self.assertNotIn("example-token", str(failure.exception))
            self.assertNotIn("ARK_MODEL", os.environ)

    def test_successful_instance_is_reused(self):
        with run_service(server.StudioServer(("127.0.0.1", 0), server.StudioHandler)) as port:
            listener, actual_port = server.find_open_target([port])
            self.assertIsNone(listener)
            self.assertEqual(actual_port, port)

    def test_proxy_origin_is_optional_and_does_not_replace_loopback_host(self):
        public = "https://studio.example.test"
        for configured in ("", public, public + ":443"):
            with patch.dict(os.environ, {"STUDIO_PUBLIC_ORIGIN": configured}):
                service = server.StudioServer(("127.0.0.1", 0), server.StudioHandler)
            with run_service(service) as port, patch.object(server.StudioHandler, "mutate", return_value={}):
                loopback = f"127.0.0.1:{port}"
                for host, expected in (
                    ("studio.example.test", 200 if configured else 403),
                    ("Studio.Example.Test:443", 200 if configured else 403),
                    ("studio.example.test:8443", 403),
                    ("other.example.test", 403),
                ):
                    with self.subTest(configured=configured, host=host, method="GET"):
                        client = HTTPConnection("127.0.0.1", port, timeout=2)
                        try:
                            client.request("GET", "/api/health", headers={"Host": host})
                            response = client.getresponse()
                            self.assertEqual(response.status, expected)
                            response.read()
                        finally:
                            client.close()
                for host, origin, expected in (
                    (loopback, "http://" + loopback, 200),
                    (loopback, public, 200 if configured else 403),
                    (loopback, public + ".invalid", 403),
                    (loopback, "", 403),
                    ("studio.example.test", public, 200 if configured else 403),
                    ("studio.example.test", "http://studio.example.test", 403),
                    ("studio.example.test", "https://other.example.test", 403),
                    ("other.example.test", public, 403),
                ):
                    with self.subTest(configured=configured, host=host, origin=origin):
                        client = HTTPConnection("127.0.0.1", port, timeout=2)
                        try:
                            client.request("POST", "/api/check", b"{}" if expected == 200 else None, {
                                "Host": host, "Origin": origin, "Content-Type": "application/json",
                            })
                            response = client.getresponse()
                            self.assertEqual(response.status, expected)
                            response.read()
                        finally:
                            client.close()

    def test_published_container_port_accepts_only_loopback_hosts(self):
        with patch.dict(os.environ, {"STUDIO_HOST_PORT": "18766", "STUDIO_PUBLIC_ORIGIN": ""}):
            service = server.StudioServer(("0.0.0.0", 0), server.StudioHandler)
        with run_service(service) as port, patch.object(server.StudioHandler, "mutate", return_value={}):
            for host, want in (("localhost:18766", 200), ("company.example:18766", 403)):
                client = HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    client.request("POST", "/api/check", b"{}" if want == 200 else None, {
                        "Host": host, "Origin": "http://" + host, "Content-Type": "application/json",
                    })
                    response = client.getresponse()
                    self.assertEqual(response.status, want)
                    response.read()
                finally:
                    client.close()

    def test_intranet_http_accepts_only_the_configured_address_and_same_origin(self):
        lan = "10.1.2.3:8766"
        with patch.dict(os.environ, {"STUDIO_LAN_ORIGIN": "http://" + lan}):
            service = server.StudioServer(("127.0.0.1", 0), server.StudioHandler)
        with run_service(service) as port, patch.object(server.StudioHandler, "mutate", return_value={}):
            for host, origin, expected in ((lan, "http://" + lan, 200), (lan, "http://attacker.test", 403),
                                           ("10.1.2.4:8766", "http://10.1.2.4:8766", 403)):
                with self.subTest(host=host, origin=origin):
                    client = HTTPConnection("127.0.0.1", port, timeout=2)
                    try:
                        client.request("POST", "/api/check", b"{}" if expected == 200 else None, {
                            "Host": host, "Origin": origin, "Content-Type": "application/json",
                        })
                        response = client.getresponse()
                        self.assertEqual(response.status, expected)
                        response.read()
                    finally:
                        client.close()
        for rejected in ("http://203.0.113.1:8766", "http://10.1.2.3:8766/studio", "http://user@10.1.2.3:8766"):
            with self.subTest(rejected=rejected), patch.dict(os.environ, {"STUDIO_LAN_ORIGIN": rejected}):
                with self.assertRaises(OSError):
                    server.configured_lan_host()

    def test_occupied_unresponsive_port_has_a_reachable_fallback(self):
        with socket.socket() as foreign:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                foreign.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            foreign.bind(("127.0.0.1", 0))
            foreign.listen(1)
            occupied = foreign.getsockname()[1]
            listener, actual_port = server.find_open_target([occupied, 0])
            self.assertNotEqual(actual_port, occupied)
            with run_service(listener):
                self.assertTrue(server.studio_ready(actual_port))
                client = HTTPConnection("127.0.0.1", actual_port, timeout=2)
                try:
                    client.request("GET", "/")
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertIn(b"Studio", response.read())
                finally:
                    client.close()


if __name__ == "__main__":
    unittest.main()
