from datetime import timedelta
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from cutbridge.assets import (BACKGROUND_KINDS, JOB_GRACE, LOST, PublicHTTPSConnection, download_asset, download_job_state, finish_download, open_public, publishing,
                              resolve_public, run_download, validate_url)
from cutbridge.bridge import Bridge, file_lock, read_json, timestamp, utc_now, write_json
from cutbridge.schemas import ToolError


class FakeResponse:
    def __init__(self, body=b"media bytes", status=200, headers=None):
        self.body = io.BytesIO(body)
        self.status = status
        self.headers = headers or {"Content-Length": str(len(body)), "Content-Type": "video/mp4"}
        self.closed = False

    def getheader(self, name):
        return self.headers.get(name)

    def read(self, size):
        return self.body.read(size)

    def read1(self, size):
        return self.read(size)

    def close(self):
        self.closed = True


def fake_connection():
    connection = Mock()
    connection.sock = None
    return connection


class AssetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.arguments = {"url": "https://assets.example.org/clip.mp4", "destination": str(self.directory / "clip.mp4"),
                          "source": "User-provided source", "author": "Artist", "license": "Rights not verified",
                          "credits": "Artist - Song", "user_selected": True}

    def leftovers(self):
        """Hidden temporary or partial files; a finished or failed download leaves none."""
        return [path.name for path in self.directory.iterdir() if path.name.startswith(".")]

    def test_download_records_supplied_metadata_without_verifying_rights(self):
        response = FakeResponse()
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), response)):
            result = download_asset(self.arguments)
        self.assertEqual(Path(result["path"]).read_bytes(), b"media bytes")
        metadata = json.loads(Path(result["metadata_path"]).read_text(encoding="utf-8"))
        self.assertTrue(metadata["user_selected"])
        self.assertFalse(metadata["license_verified"])
        self.assertEqual(metadata["credits"], "Artist - Song")
        self.assertEqual(len(metadata["sha256"]), 64)
        self.assertTrue(response.closed)
        self.assertEqual(self.leftovers(), [])

    def test_private_credentials_and_non_https_urls_are_rejected(self):
        urls = ["http://example.org/file", "https://user:password@example.org/file", "https://127.0.0.1/file",
                "https://10.0.0.1/file", "https://169.254.169.254/file", "https://[::1]/file",
                "https://224.0.0.1/file", "https://localhost/file", "https://example.org:8443/file",
                "https://example.org/\r\nInjected: value", "https://[fe80::1%25eth0]/file"]
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ToolError):
                validate_url(url)

    def test_mixed_public_private_dns_is_rejected(self):
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
                     (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.0.1", 443))]
        with patch("cutbridge.assets.socket.getaddrinfo", return_value=addresses):
            with self.assertRaises(ToolError):
                resolve_public("assets.example.org", 1)

    def test_connection_pins_checked_ip_and_preserves_tls_hostname(self):
        raw = Mock()
        context = Mock()
        with patch("cutbridge.assets.ssl.create_default_context", return_value=context):
            connection = PublicHTTPSConnection("assets.example.org", ["93.184.216.34"], 1)
        with patch("cutbridge.assets.socket.create_connection", return_value=raw) as connect:
            connection.connect()
        self.assertEqual(connect.call_args.args[0], ("93.184.216.34", 443))
        context.wrap_socket.assert_called_once_with(raw, server_hostname="assets.example.org")

    def test_redirect_to_private_address_is_rejected_before_second_request(self):
        first = FakeResponse(b"", status=302, headers={"Location": "https://127.0.0.1/private"})
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), first)) as request:
            with self.assertRaises(ToolError):
                download_asset(self.arguments)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_public_redirect_is_downloaded_and_recorded(self):
        first = FakeResponse(b"", status=302, headers={"Location": "https://cdn.example.org/actual.mp4"})
        second = FakeResponse()
        with patch("cutbridge.assets.open_public", side_effect=[(fake_connection(), first), (fake_connection(), second)]):
            result = download_asset(self.arguments)
        self.assertEqual(result["download_url"], "https://cdn.example.org/actual.mp4")
        self.assertEqual(result["source_url"], self.arguments["url"])

    def test_stream_size_limit_cleans_partial_files(self):
        response = FakeResponse(b"0123456789", headers={"Content-Type": "video/mp4"})
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), response)):
            with self.assertRaises(ToolError):
                download_asset({**self.arguments, "max_bytes": 4})
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_incomplete_response_cleans_partial_files(self):
        response = FakeResponse(b"short", headers={"Content-Length": "100", "Content-Type": "video/mp4"})
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), response)):
            with self.assertRaises(ToolError):
                download_asset(self.arguments)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_timeout_cleans_partial_files(self):
        response = FakeResponse()
        response.read = Mock(side_effect=socket.timeout("network stalled"))
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), response)):
            with self.assertRaisesRegex(ToolError, "timed out"):
                download_asset(self.arguments)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_server_errors_and_html_are_not_saved(self):
        for response in (FakeResponse(status=403), FakeResponse(headers={"Content-Type": "text/html"})):
            with self.subTest(status=response.status), patch("cutbridge.assets.open_public", return_value=(fake_connection(), response)):
                with self.assertRaises(ToolError):
                    download_asset(self.arguments)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_existing_output_is_preserved(self):
        destination = Path(self.arguments["destination"])
        destination.write_bytes(b"keep")
        with patch("cutbridge.assets.open_public") as request:
            with self.assertRaises(ToolError):
                download_asset(self.arguments)
        request.assert_not_called()
        self.assertEqual(destination.read_bytes(), b"keep")

    def test_racing_writer_is_never_overwritten(self):
        destination = Path(self.arguments["destination"])
        response = FakeResponse()
        read = response.read

        def racing_read(size):
            destination.write_bytes(b"other writer")
            return read(size)

        response.read = racing_read
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), response)):
            with self.assertRaises(ToolError):
                download_asset(self.arguments)
        self.assertEqual(destination.read_bytes(), b"other writer")
        self.assertEqual(self.leftovers(), [])

    def test_download_runs_as_job_without_connector(self):
        bridge = Bridge(self.directory / "bridge")
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), FakeResponse())):
            receipt = bridge.call("cutbridge_download_asset", self.arguments)
            bridge._downloads[receipt["job_id"]].join(timeout=30)
            self.assertFalse(bridge._downloads[receipt["job_id"]].is_alive())
        result = bridge.job_status(receipt["job_id"])
        self.assertEqual(result["state"], "completed")
        self.assertFalse(result["result"]["license_verified"])

    def test_peer_process_bridge_can_poll_live_download(self):
        home = self.directory / "bridge"
        owner, peer = Bridge(home), Bridge(home)
        release, started = threading.Event(), threading.Event()

        def delayed_download(arguments):
            started.set()
            release.wait(timeout=2)
            return {"path": arguments["destination"]}

        with patch("cutbridge.assets.download_asset", side_effect=delayed_download):
            receipt = owner.call("cutbridge_download_asset", self.arguments)
            self.assertTrue(started.wait(timeout=1))
            try:
                self.assertEqual(peer.job_status(receipt["job_id"])["state"], "running")
            finally:
                release.set()
                owner._downloads[receipt["job_id"]].join(timeout=2)
        self.assertEqual(peer.job_status(receipt["job_id"])["state"], "completed")

    def test_trickling_stream_checks_absolute_deadline(self):
        response = FakeResponse(headers={"Content-Type": "video/mp4"})
        response.read1 = Mock(return_value=b"a")
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), response)), patch("cutbridge.assets.time.monotonic", side_effect=[0, 0, 1, 61]):
            with self.assertRaisesRegex(ToolError, "timed out"):
                download_asset(self.arguments)
        self.assertEqual(response.read1.call_count, 1)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_interrupted_local_download_is_not_replayed(self):
        from cutbridge.bridge import write_json
        bridge = Bridge(self.directory / "bridge")
        job_id = "f" * 32
        write_json(bridge.home / "responses" / f"{job_id}.json", {"id": job_id, "state": "running", "kind": "asset_download"})
        self.assertEqual(bridge.job_status(job_id)["state"], "failed")
        self.assertEqual(list((bridge.home / "requests").glob("*.json")), [])


class HardeningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name).resolve()
        self.arguments = {"url": "https://assets.example.org/clip.mp4", "destination": str(self.directory / "clip.mp4"),
                          "source": "User-provided source", "author": "Artist", "license": "Rights not verified",
                          "credits": "Artist - Song"}

    def download(self, body=b"media bytes", headers=None, arguments=None, status=200):
        response = FakeResponse(body, status=status, headers=headers)
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), response)):
            return download_asset(arguments or self.arguments)

    def names(self):
        return sorted(path.name for path in self.directory.iterdir())

    def test_destination_names_outside_the_allowlist_are_refused_before_any_request(self):
        for name in ("run.cmd", "x.dll", "x.pth", "x.lnk", "x.ps1", "x.json", "x.bat", "noextension", "a.mp3:evil.dll", ".cutbridge.json"):
            with self.subTest(name=name), patch("cutbridge.assets.open_public") as request:
                with self.assertRaises(ToolError):
                    download_asset({**self.arguments, "destination": str(self.directory / name)})
                request.assert_not_called()
        self.assertEqual(self.names(), [])

    def test_destination_parent_is_resolved_through_links(self):
        real = self.directory / "real"
        real.mkdir()
        link = self.directory / "link"
        try:
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True)
            else:
                os.symlink(real, link)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("cannot create a link or junction here")
        result = self.download(arguments={**self.arguments, "destination": str(link / "clip.mp4")})
        self.assertEqual(Path(result["path"]), real / "clip.mp4")
        self.assertTrue((real / "clip.mp4").is_file())

    def test_non_media_content_types_are_refused_without_leaving_files(self):
        for content_type in ("text/plain", "text/css", "application/json", "application/zip", "text/html; charset=utf-8"):
            with self.subTest(content_type=content_type), self.assertRaises(ToolError):
                self.download(headers={"Content-Type": content_type})
        self.assertEqual(self.names(), [])

    def test_octet_stream_and_subtitle_text_are_accepted(self):
        self.download(headers={"Content-Type": "application/octet-stream"})
        subtitles = {**self.arguments, "destination": str(self.directory / "cc.srt")}
        self.download(b"1\n00:00:01,000 --> 00:00:02,000\nhi\n", headers={"Content-Type": "text/plain"}, arguments=subtitles)
        self.assertEqual(self.names(), ["cc.srt", "cc.srt.cutbridge.json", "clip.mp4", "clip.mp4.cutbridge.json"])

    def test_first_bytes_reveal_pages_json_archives_and_programs(self):
        bodies = (b"<!DOCTYPE html><html>", b'  {"error": "denied", "code": 403}', b"[1, 2, 3, 4, 5, 6, 7, 8, 9]", b"PK\x03\x04" + b"\0" * 20,
                  b"MZ" + b"\x90" * 30, b"\xef\xbb\xbf<html>" + b"x" * 20, b"<a/>")
        for body in bodies:
            with self.subTest(body=body[:8]), self.assertRaises(ToolError):
                self.download(body, headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(self.names(), [])

    def test_real_media_headers_pass_the_sniff(self):
        for body in (b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\0" * 8, b"\0\0\0\x18ftypmp42" + b"\0" * 12, b"\xff\xfb\x90\x00" + b"\0" * 20, b"ID3\x04" + b"\0" * 20):
            with self.subTest(body=body[:6]):
                (self.directory / "clip.mp4").unlink(missing_ok=True)
                (self.directory / "clip.mp4.cutbridge.json").unlink(missing_ok=True)
                self.assertEqual(self.download(body)["bytes"], len(body))

    def test_signed_query_values_never_reach_the_sidecar_or_the_result(self):
        url = "https://assets.example.org/clip.mp4?id=7&X-Amz-Signature=SECRETSIG&token=SECRETTOKEN&Expires=999&name=song"
        redirect = FakeResponse(b"", status=302, headers={"Location": "https://cdn.example.org/a.mp4?sig=SECRETREDIRECT&part=2"})
        final = FakeResponse()
        with patch("cutbridge.assets.open_public", side_effect=[(fake_connection(), redirect), (fake_connection(), final)]) as request:
            result = download_asset({**self.arguments, "url": url})
        self.assertIn("SECRETSIG", request.call_args_list[0].args[0])  # the real request still carries it
        text = json.dumps(result) + Path(result["metadata_path"]).read_text(encoding="utf-8")
        for secret in ("SECRETSIG", "SECRETTOKEN", "SECRETREDIRECT", "999"):
            self.assertNotIn(secret, text)
        self.assertIn("id=7", result["source_url"])
        self.assertIn("name=song", result["source_url"])
        self.assertIn("X-Amz-Signature=REDACTED", result["source_url"])
        self.assertIn("part=2", result["download_url"])
        self.assertTrue(result["query_redacted"])

    def test_plain_urls_are_not_marked_redacted(self):
        result = self.download()
        self.assertFalse(result["query_redacted"])
        self.assertEqual(result["source_url"], self.arguments["url"])

    def test_user_selected_defaults_to_false(self):
        self.assertFalse(self.download()["user_selected"])
        (self.directory / "clip.mp4").unlink()
        (self.directory / "clip.mp4.cutbridge.json").unlink()
        self.assertTrue(self.download(arguments={**self.arguments, "user_selected": True})["user_selected"])

    def test_signed_url_secret_is_absent_from_a_job_reply(self):
        bridge = Bridge(self.directory / "bridge")
        arguments = {**self.arguments, "url": "https://assets.example.org/clip.mp4?token=SECRETTOKEN"}
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), FakeResponse())):
            receipt = bridge.call("cutbridge_download_asset", arguments)
            bridge._downloads[receipt["job_id"]].join(timeout=30)
        reply = (bridge.home / "responses" / f"{receipt['job_id']}.json").read_text(encoding="utf-8")
        self.assertIn("completed", reply)
        self.assertNotIn("SECRETTOKEN", reply)

    def test_ipv6_ranges_that_are_not_public_are_refused(self):
        refused = ("fec0::1", "::127.0.0.1", "::1", "::", "64:ff9b::a00:1", "64:ff9b::7f00:1", "::ffff:10.0.0.1", "::ffff:127.0.0.1",
                   "fe80::1", "fc00::1", "ff02::1", "2002:c0a8:101::1", "2001::1", "64:ff9b:1::1")
        allowed = ("2606:4700:4700::1111", "64:ff9b::808:808", "2a00:1450:4009:81b::200e", "93.184.216.34")
        for address in refused:
            literal = f"[{address}]" if ":" in address else address
            with self.subTest(address=address, via="url"), self.assertRaises(ToolError):
                validate_url(f"https://{literal}/file")
            entry = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, 443, 0, 0))]
            with self.subTest(address=address, via="dns"), patch("cutbridge.assets.socket.getaddrinfo", return_value=entry), self.assertRaises(ToolError):
                resolve_public("assets.example.org", 1)
        for address in allowed:
            literal = f"[{address}]" if ":" in address else address
            with self.subTest(address=address, via="url"):
                validate_url(f"https://{literal}/file")
            family = socket.AF_INET6 if ":" in address else socket.AF_INET
            with self.subTest(address=address, via="dns"), patch("cutbridge.assets.socket.getaddrinfo", return_value=[(family, socket.SOCK_STREAM, 6, "", (address, 443))]):
                self.assertEqual(resolve_public("assets.example.org", 1), [address])

    def test_non_ascii_url_is_percent_encoded_for_the_request_line(self):
        connection = Mock()
        connection.getresponse.return_value = "response"
        with patch("cutbridge.assets.resolve_public", return_value=["93.184.216.34"]), patch("cutbridge.assets.PublicHTTPSConnection", return_value=connection):
            open_public("https://assets.example.org/musique/été.mp3?titre=é&x=%20a", 5)
        target = connection.request.call_args.args[1]
        self.assertEqual(target, "/musique/%C3%A9t%C3%A9.mp3?titre=%C3%A9&x=%20a")
        self.assertTrue(target.isascii())

    def test_non_ascii_redirect_target_is_downloaded(self):
        first = FakeResponse(b"", status=302, headers={"Location": "/été.mp4"})
        with patch("cutbridge.assets.open_public", side_effect=[(fake_connection(), first), (fake_connection(), FakeResponse())]):
            result = download_asset(self.arguments)
        self.assertEqual(result["download_url"], "https://assets.example.org/été.mp4")

    def test_insufficient_disk_space_is_refused_before_writing(self):
        usage = Mock(free=1024)
        with patch("cutbridge.assets.shutil.disk_usage", return_value=usage), self.assertRaisesRegex(ToolError, "disk space"):
            self.download(headers={"Content-Length": str(50 * 1024 * 1024), "Content-Type": "video/mp4"}, body=b"x" * 10)
        self.assertEqual(self.names(), [])

    def test_partial_file_is_named_after_the_destination_and_stale_ones_are_replaced(self):
        partial = self.directory / ".clip.mp4.cutbridge-partial"
        partial.write_bytes(b"another download")
        with self.assertRaisesRegex(ToolError, "in progress"):
            self.download()
        self.assertEqual(partial.read_bytes(), b"another download")  # a running download is never disturbed
        os.utime(partial, (1000, 1000))
        seen = []
        original = FakeResponse().read1

        def peek(size):
            seen.extend(path.name for path in self.directory.iterdir() if path.name.endswith(".cutbridge-partial"))
            return original(size)

        response = FakeResponse()
        response.read1 = peek
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), response)):
            download_asset(self.arguments)
        self.assertIn(".clip.mp4.cutbridge-partial", seen)
        self.assertEqual(self.names(), ["clip.mp4", "clip.mp4.cutbridge.json"])

    def test_cleanup_failure_after_publication_does_not_fail_the_download(self):
        real, calls = Path.unlink, []

        def flaky(path, *args, **kwargs):
            calls.append(path.name)
            if len(calls) == 1:
                raise PermissionError("file still open")
            return real(path, *args, **kwargs)

        with patch.object(Path, "unlink", flaky):
            result = self.download()
        self.assertTrue(Path(result["metadata_path"]).is_file())
        self.assertEqual(Path(result["path"]).read_bytes(), b"media bytes")

    @unittest.skipUnless(os.name == "nt", "the rename fallback exists for Windows file systems without hard links")
    def test_file_systems_without_hard_links_fall_back_to_rename(self):
        with patch("cutbridge.assets.os.link", side_effect=OSError(0, "Incorrect function", None, 1)):
            result = self.download()
        self.assertEqual(Path(result["path"]).read_bytes(), b"media bytes")
        self.assertTrue(Path(result["metadata_path"]).is_file())
        self.assertEqual(self.names(), ["clip.mp4", "clip.mp4.cutbridge.json"])

    def test_existing_destination_is_still_refused_when_publishing(self):
        destination = self.directory / "clip.mp4"
        response = FakeResponse()
        original = response.read1

        def racing(size):
            destination.write_bytes(b"other writer")
            return original(size)

        response.read1 = racing
        with patch("cutbridge.assets.open_public", return_value=(fake_connection(), response)), self.assertRaises(ToolError):
            download_asset(self.arguments)
        self.assertEqual(destination.read_bytes(), b"other writer")

    def test_sidecar_failure_removes_the_unrecorded_asset(self):
        with patch("cutbridge.assets.write_sidecar", side_effect=OSError("disk full")), self.assertRaises(ToolError):
            self.download()
        self.assertEqual(self.names(), [])


class JobStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "job.json"
        self.job = "a" * 32

    def running(self, expires_in):
        now = utc_now()
        reply = {"id": self.job, "state": "running", "kind": "asset_download", "started_utc": timestamp(now),
                 "expires_utc": timestamp(now + timedelta(seconds=expires_in))}
        write_json(self.path, reply)
        return reply

    @staticmethod
    def thread(alive):
        return Mock(is_alive=Mock(return_value=alive))

    def test_live_thread_keeps_an_expired_job_running_until_the_grace_ends(self):
        reply = self.running(-30)
        self.assertEqual(download_job_state(reply, self.thread(True), self.path)["state"], "running")
        self.assertEqual(read_json(self.path)["state"], "running")
        late = self.running(-(JOB_GRACE + 30))
        failed = download_job_state(late, self.thread(True), self.path)
        self.assertEqual(failed["state"], "failed")

    def test_without_a_local_owner_the_expiry_decides(self):
        self.assertEqual(download_job_state(self.running(60), None, self.path)["state"], "running")
        self.assertEqual(download_job_state(self.running(-1), None, self.path)["state"], "failed")

    def test_every_background_kind_can_be_reported_lost(self):
        self.assertEqual(set(LOST), set(BACKGROUND_KINDS))
        for kind in BACKGROUND_KINDS:
            with self.subTest(kind=kind):
                reply = {**self.running(-1), "kind": kind}
                write_json(self.path, reply)
                served = download_job_state(reply, None, self.path)
                self.assertEqual((served["state"], served["error"]), ("failed", LOST[kind]))
                self.assertIn("not replayed", served["error"])
                self.assertEqual(read_json(self.path), served, "the failure is stored, not only served")

    def test_a_lost_render_check_is_failed_through_the_bridge(self):
        bridge = Bridge(Path(self.temp.name) / "bridge")
        job = "b" * 32
        write_json(bridge.home / "responses" / f"{job}.json", {"id": job, "state": "running", "kind": "render_check",
                   "started_utc": timestamp(utc_now() - timedelta(seconds=2000)), "expires_utc": timestamp(utc_now() - timedelta(seconds=1))})
        reply = bridge.job_status(job)
        self.assertEqual((reply["state"], reply["error"]), ("failed", LOST["render_check"]))
        self.assertEqual(read_json(bridge.home / "responses" / f"{job}.json")["state"], "failed")
        self.assertEqual(bridge._checks, {})
        self.assertEqual(list((bridge.home / "requests").iterdir()), [])

    def test_dead_thread_that_already_wrote_its_reply_is_not_called_lost(self):
        stale = self.running(60)
        finish_download(self.path, {"id": self.job, "state": "completed", "kind": "asset_download", "result": {}})
        self.assertEqual(download_job_state(stale, self.thread(False), self.path)["state"], "completed")

    def test_dead_thread_without_a_reply_is_failed(self):
        self.assertEqual(download_job_state(self.running(60), self.thread(False), self.path)["state"], "failed")

    def test_a_served_failure_is_never_replaced_by_a_late_completion(self):
        failed = download_job_state(self.running(-1), None, self.path)
        self.assertEqual(failed["state"], "failed")
        stored = finish_download(self.path, {"id": self.job, "state": "completed", "kind": "asset_download", "result": {}})
        self.assertEqual(stored, failed, "the late writer is told the outcome already stored")
        self.assertEqual(read_json(self.path)["state"], "failed")

    # CB-05
    def completed(self):
        return {"id": self.job, "state": "completed", "kind": "asset_download", "result": {"path": "x"}}

    def failure(self):
        return {"id": self.job, "state": "failed", "kind": "asset_download", "error": "lost"}

    def test_peer_poll_serves_a_completion_stored_after_its_snapshot(self):
        stale = self.running(-1)  # a peer process read this, then the owner stored its completion
        write_json(self.path, self.completed())
        self.assertEqual(download_job_state(stale, None, self.path), self.completed())
        self.assertEqual(read_json(self.path), self.completed())

    def test_a_finalizer_waiting_for_the_lock_returns_the_winner(self):
        for winner, loser in ((self.completed(), self.failure()), (self.failure(), self.completed())):
            with self.subTest(winner=winner["state"]):
                self.running(-1)
                results = []
                with file_lock(self.path.parent / "download.lock"):
                    waiting = threading.Thread(target=lambda: results.append(finish_download(self.path, loser)))
                    waiting.start()
                    time.sleep(0.1)
                    self.assertEqual(results, [], "the second finalizer waits for the lock")
                    write_json(self.path, winner)  # published by the lock holder
                waiting.join(10)
                self.assertEqual(results, [winner])
                self.assertEqual(read_json(self.path), winner)

    def test_simultaneous_opposite_finalizers_agree_on_one_stored_outcome(self):
        for _ in range(20):
            self.running(-1)
            start = threading.Barrier(2)
            results = {}

            def finalize(name, reply):
                start.wait(10)
                results[name] = finish_download(self.path, reply)

            threads = [threading.Thread(target=finalize, args=("owner", self.completed())),
                       threading.Thread(target=finalize, args=("poller", self.failure()))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
            stored = read_json(self.path)
            self.assertIn(stored["state"], ("completed", "failed"))
            self.assertEqual(results["owner"], stored)
            self.assertEqual(results["poller"], stored)

    def test_an_unreadable_current_reply_is_never_overwritten(self):
        write_json(self.path, self.completed())
        with patch("cutbridge.assets.read_json", side_effect=PermissionError("sharing violation")):
            self.assertIsNone(finish_download(self.path, self.failure()))
        self.assertEqual(read_json(self.path), self.completed())

    def test_a_poll_whose_failure_cannot_be_stored_stays_running_and_stores_nothing(self):
        running = self.running(-1)
        with patch("cutbridge.assets.write_json", side_effect=OSError("disk gone")):
            served = download_job_state(running, None, self.path)
        self.assertEqual(served["state"], "running", "a terminal state that is not on record could still change")
        self.assertIn("could not be recorded", served["settlement"])
        self.assertEqual(read_json(self.path)["state"], "running")
        with patch("cutbridge.assets.file_lock", side_effect=TimeoutError("download.lock is held")):
            self.assertEqual(download_job_state(running, None, self.path)["state"], "running")
        self.assertEqual(download_job_state(running, None, self.path)["state"], "failed", "the next poll that can store it serves the failure")

    def test_publishing_stores_the_completion_with_the_file(self):
        self.running(60)
        output = self.path.parent / "out.mp4"
        with publishing(self.path, self.completed(), output):
            output.write_bytes(b"video")
        self.assertEqual(read_json(self.path), self.completed())
        self.assertEqual(finish_download(self.path, self.failure()), self.completed(), "a later failure cannot replace it")

    def test_publishing_after_a_served_failure_publishes_nothing(self):
        self.running(-1)
        self.assertEqual(download_job_state(read_json(self.path), None, self.path)["state"], "failed")
        output = self.path.parent / "out.mp4"
        with self.assertRaisesRegex(ToolError, "already reported failed"):
            with publishing(self.path, self.completed(), output):
                output.write_bytes(b"video")
        self.assertFalse(output.exists())
        self.assertEqual(read_json(self.path)["state"], "failed")

    def test_publishing_removes_the_file_when_the_completion_cannot_be_stored(self):
        self.running(60)
        output = self.path.parent / "out.mp4"
        with patch("cutbridge.assets.write_json", side_effect=OSError("disk gone")), self.assertRaisesRegex(ToolError, "could not be recorded"):
            with publishing(self.path, self.completed(), output):
                output.write_bytes(b"video")
        self.assertFalse(output.exists())
        self.assertEqual(read_json(self.path)["state"], "running")

    def test_terminal_replies_pass_through_unchanged(self):
        done = {"id": self.job, "state": "completed", "kind": "asset_download", "result": {}}
        self.assertIs(download_job_state(done, None, self.path), done)

    def test_a_slow_finish_still_ends_completed(self):
        """A download whose final fsync outlives the expiry is reported running, then completed once."""
        self.running(-5)
        owner = Mock()
        owner.is_alive.return_value = True
        self.assertEqual(download_job_state(read_json(self.path), owner, self.path)["state"], "running")
        with patch("cutbridge.assets.download_asset", return_value={"path": "x"}):
            run_download(self.path, self.job, {})
        owner.is_alive.return_value = False
        self.assertEqual(download_job_state(read_json(self.path), owner, self.path)["state"], "completed")

    def test_run_download_records_failures_without_urls_and_never_raises(self):
        self.running(60)
        with patch("cutbridge.assets.download_asset", side_effect=RuntimeError("https://x.example/?token=SECRET")):
            run_download(self.path, self.job, {})
        reply = read_json(self.path)
        self.assertEqual(reply["state"], "failed")
        self.assertNotIn("SECRET", reply["error"])

    def test_final_write_is_retried_while_a_poller_holds_the_file(self):
        calls = []

        def flaky(path, value, **kwargs):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("held open")

        with patch("cutbridge.assets.write_json", side_effect=flaky), patch("cutbridge.assets.time.sleep"):
            self.assertEqual(finish_download(self.path, {"id": self.job, "state": "completed"}), {"id": self.job, "state": "completed"})
        self.assertEqual(len(calls), 3)

    def test_a_failing_final_write_is_swallowed(self):
        with patch("cutbridge.assets.write_json", side_effect=OSError("disk gone")):
            self.assertIsNone(finish_download(self.path, {"id": self.job, "state": "completed"}))


if __name__ == "__main__":
    unittest.main()
