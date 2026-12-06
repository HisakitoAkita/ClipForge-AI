from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import time
import unittest
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from engine import pipeline, publishing, server, social, watermark


class SocialTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.service = social.SocialService(self.root)

    def configure(self, platform="youtube"):
        return self.service.save_app(platform, {"clientId": "test-client", "clientSecret": "private-client-secret"})

    def add_account(self, platform="youtube", expires=None):
        account = {"id": "account", "platform": platform, "remoteId": "channel" if platform == "youtube" else "creator", "name": "Test account", "handle": "@test",
                   "connectedAt": time.time(), "token": {"access_token": "access-secret", "refresh_token": "refresh-secret"}, "expiresAt": time.time() + 3600 if expires is None else expires}
        self.service.state["accounts"]["account"] = account
        return account

    def test_credentials_and_receipt_roundtrip_never_reach_public_response(self):
        self.configure()
        self.add_account()
        self.service.save_receipt("post", "https://www.googleapis.com/upload?token=receipt-secret")
        restored = social.SocialService(self.root)
        self.assertEqual(restored.access("account"), "access-secret")
        self.assertIn("receipt-secret", restored.receipt("post"))
        public = json.dumps(restored.public())
        for secret in ("private-client-secret", "access-secret", "refresh-secret", "receipt-secret"):
            self.assertNotIn(secret, public)
            if os.name == "nt":
                self.assertNotIn(secret.encode(), self.service.path.read_bytes())

    def test_oauth_pkce_state_expiry_and_single_use(self):
        for platform in ("youtube", "tiktok"):
            self.configure(platform)
            params = parse_qs(urlsplit(self.service.authorize(platform)["url"]).query)
            state = params["state"][0]
            verifier = self.service.sessions[state]["verifier"]
            digest = hashlib.sha256(verifier.encode()).digest()
            expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode() if platform == "youtube" else digest.hex()
            self.assertEqual(params["code_challenge"], [expected])
            self.assertIn("127.0.0.1:8788", params["redirect_uri"][0])
            with patch.object(social, "request") as request:
                with self.assertRaises(social.SocialError):
                    self.service.callback(platform, {"state": ["wrong"], "code": ["code"]})
                request.assert_not_called()
                self.service.sessions[state]["expires"] = 0
                with self.assertRaises(social.SocialError):
                    self.service.callback(platform, {"state": [state], "code": ["code"]})
                request.assert_not_called()
            params = parse_qs(urlsplit(self.service.authorize(platform)["url"]).query)
            state = params["state"][0]
            with self.assertRaises(social.SocialError):
                self.service.callback(platform, {"state": [state], "error": ["access_denied"]})
            with self.assertRaises(social.SocialError):
                self.service.callback(platform, {"state": [state], "code": ["code"]})

    def test_callback_requires_all_granted_scopes_before_account_is_connected(self):
        self.configure()
        state = parse_qs(urlsplit(self.service.authorize("youtube")["url"]).query)["state"]
        with patch.object(social, "request", return_value=(200, {}, {"access_token": "a", "refresh_token": "r", "scope": "https://www.googleapis.com/auth/youtube.readonly"})) as request:
            with self.assertRaisesRegex(social.SocialError, "Izin upload"):
                self.service.callback("youtube", {"state": state, "code": ["code"]})
            self.assertEqual(self.service.public()["accounts"], [])
            self.assertEqual(request.call_count, 1)

    def test_successful_oauth_callback_stores_only_the_authorized_channel(self):
        self.configure()
        params = parse_qs(urlsplit(self.service.authorize("youtube")["url"]).query)
        responses = [(200, {}, {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600, "scope": " ".join(social.SCOPES["youtube"])}),
                     (200, {}, {"items": [{"id": "authorized-channel", "snippet": {"title": "My channel", "customUrl": "@mychannel"}}]})]
        with patch.object(social, "request", side_effect=responses) as request:
            result = self.service.callback("youtube", {"state": params["state"], "code": ["one-time-code"]})
            self.assertEqual(request.call_args_list[0].kwargs["form"]["code"], "one-time-code")
            self.assertIn("code_verifier", request.call_args_list[0].kwargs["form"])
        self.assertEqual(result["accounts"][0]["name"], "My channel")
        account = self.service.account(result["accounts"][0]["id"])
        self.assertEqual(account["remoteId"], "authorized-channel")
        self.assertNotIn("new-refresh", json.dumps(result))

    def test_refresh_rotation_is_persisted_without_changing_account_identity(self):
        self.configure("tiktok")
        self.add_account("tiktok", expires=0)
        refreshed = {"access_token": "new-access", "refresh_token": "rotated-refresh", "open_id": "creator", "expires_in": 86400, "scope": "user.info.basic,video.publish"}
        with patch.object(social, "request", return_value=(200, {}, refreshed)) as request:
            self.assertEqual(self.service.access("account"), "new-access")
            self.assertEqual(request.call_args.kwargs["form"]["refresh_token"], "refresh-secret")
        self.assertEqual(social.SocialService(self.root).state["accounts"]["account"]["token"]["refresh_token"], "rotated-refresh")
        self.service.state["accounts"]["account"]["expiresAt"] = 0
        with patch.object(social, "request", return_value=(200, {}, {**refreshed, "open_id": "other-account"})):
            with self.assertRaisesRegex(social.SocialError, "Identitas"):
                self.service.access("account")

    def test_youtube_disconnect_can_revoke_without_refreshing_an_expired_access_token(self):
        self.configure()
        self.add_account(expires=0)
        with patch.object(social, "request", return_value=(200, {}, {})) as request:
            result = self.service.disconnect("account")
            request.assert_called_once_with("POST", "https://oauth2.googleapis.com/revoke", form={"token": "refresh-secret"})
        self.assertEqual(result["accounts"], [])
        self.assertEqual(social.SocialService(self.root).public()["accounts"], [])

    def test_unaudited_creator_options_are_private_and_permissions_come_from_tiktok(self):
        self.configure("tiktok")
        self.add_account("tiktok")
        info = {"creator_nickname": "Latest name", "privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"], "max_video_post_duration_sec": 60, "comment_disabled": True, "duet_disabled": False, "stitch_disabled": True}
        with patch.object(social, "request", return_value=(200, {}, {"data": info})):
            with self.assertRaisesRegex(social.SocialError, "Atur akun menjadi privat"):
                self.service.creator("account")
            info["privacy_level_options"] = ["FOLLOWER_OF_CREATOR", "SELF_ONLY"]
            result = self.service.creator("account")
            self.assertEqual(result["privacyOptions"], ["SELF_ONLY"])
            self.assertEqual(result["nickname"], "Latest name")
            self.assertTrue(result["commentDisabled"])
            self.assertEqual(result["maxDuration"], 60)

    def test_upload_urls_cannot_leak_tokens_to_another_host(self):
        for url in ("https://googleapis.com.evil.test/upload", "http://www.googleapis.com/upload", "https://user:pass@www.googleapis.com/upload", "https://example.com/upload"):
            with self.subTest(url=url), self.assertRaises(social.SocialError):
                social.validate_upload_url(url, "youtube")
        self.assertEqual(social.validate_upload_url("https://upload.us.tiktokapis.com/video/", "tiktok"), "https://upload.us.tiktokapis.com/video/")

    def test_platform_error_messages_never_echo_oauth_secrets(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 401
        response.read.return_value = b'{"error":"invalid_grant","error_description":"sensitive-one-time-code"}'
        response.headers = {}
        with patch.object(social.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = response
            with self.assertRaises(social.SocialError) as error:
                social.request("POST", social.TOKEN_URL["youtube"], form={"code": "sensitive-one-time-code"})
            self.assertNotIn("sensitive-one-time-code", str(error.exception))


class PublishingHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.accounts = social.SocialService(root)
        self.queue = publishing.PublishingService(root, self.accounts, MagicMock(), MagicMock())
        for name, value in (("SOCIAL", self.accounts), ("PUBLISHING", self.queue)):
            patcher = patch.object(server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.ClipForgeHandler)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_http)

    def close_http(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()

    def send(self, path="/api/social", method="GET", headers=None, payload=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.http.server_port}{path}", method=method, headers=headers or {}, data=json.dumps(payload).encode() if payload is not None else None)
        try:
            response = urllib.request.urlopen(request)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, response.read()

    def test_cross_origin_and_dns_rebinding_cannot_manage_social_accounts(self):
        self.assertEqual(self.send(headers={"Origin": "https://evil.test"})[0], 403)
        self.assertEqual(self.send(headers={"Host": "evil.test"})[0], 403)
        self.assertEqual(self.send("/api/social/apps/youtube", "POST", {"Content-Type": "text/plain"}, {"clientId": "test"})[0], 400)
        self.assertEqual(self.accounts.public()["apps"]["youtube"]["clientId"], "")

    def test_json_connection_config_returns_only_public_fields(self):
        status, body = self.send("/api/social/apps/youtube", "POST", {"Content-Type": "application/json", "Origin": "http://127.0.0.1:5173"}, {"clientId": "client", "clientSecret": "private-secret"})
        self.assertEqual(status, 200)
        self.assertNotIn(b"private-secret", body)
        self.assertEqual(json.loads(body)["apps"]["youtube"]["hasSecret"], True)

    def test_callback_codes_are_not_logged_and_forged_callback_does_not_contact_platform(self):
        with patch.object(social, "request") as request, patch.object(server.ClipForgeHandler, "log_message") as log:
            status, body = self.send("/api/social/callback/youtube?state=forged&code=sensitive-code")
            self.assertEqual(status, 400)
            request.assert_not_called()
            self.assertNotIn("sensitive-code", str(log.call_args_list))
            self.assertNotIn(b"sensitive-code", body)


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.creator = {"privacyOptions": ["private"], "maxDuration": 60}
        self.payload = {"consent": True, "title": "Judul sendiri", "description": "Deskripsi manual", "hashtags": "#cerita cerita, #video", "privacy": "private", "madeForKids": False}

    def test_manual_caption_hashtags_and_audience_are_preserved(self):
        value = publishing.post_metadata("youtube", self.payload, self.creator, 30)
        self.assertEqual(value["caption"], "Deskripsi manual\n\n#cerita #video")
        self.assertEqual(value["title"], "Judul sendiri")
        self.assertFalse(value["madeForKids"])

    def test_consent_privacy_duration_and_byte_limit_are_enforced(self):
        for changes in ({"consent": False}, {"privacy": "public"}, {"title": ""}, {"description": "😀" * 1300}, {"hashtags": "#dua-kata"}, {"madeForKids": None}):
            with self.subTest(changes=changes), self.assertRaises(social.SocialError):
                publishing.post_metadata("youtube", {**self.payload, **changes}, self.creator, 30)
        with self.assertRaises(social.SocialError):
            publishing.post_metadata("youtube", self.payload, self.creator, 61)

    def test_tiktok_utf16_interactions_music_and_brand_consent_are_enforced(self):
        creator = {"privacyOptions": ["SELF_ONLY", "PUBLIC_TO_EVERYONE"], "maxDuration": 60, "commentDisabled": True}
        payload = {"consent": True, "musicConsent": True, "privacy": "SELF_ONLY"}
        publishing.post_metadata("tiktok", payload, creator, 30)
        for changes in ({"musicConsent": False}, {"description": "😀" * 1101}, {"allowComment": True}, {"brandedContent": True}, {"privacy": "PUBLIC_TO_EVERYONE", "brandedContent": True, "brandConsent": False}):
            with self.subTest(changes=changes), self.assertRaises(social.SocialError):
                publishing.post_metadata("tiktok", {**payload, **changes}, creator, 30)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        patcher = patch.object(pipeline, "JOBS_DIR", self.root / "jobs")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.account = MagicMock()
        self.account.account.return_value = {"platform": "youtube", "name": "Manual channel", "handle": "@manual"}
        self.account.creator.return_value = {"privacyOptions": ["private"], "maxDuration": 180}
        self.account.access.return_value = "access-secret"
        self.executor = MagicMock()
        self.snapshot = MagicMock()
        self.service = publishing.PublishingService(self.root, self.account, self.snapshot, self.executor)
        folder = pipeline.JOBS_DIR / "job"
        folder.mkdir(parents=True)
        target = folder / "clip.mp4"
        target.write_bytes(b"reviewed-rendered-video")
        self.record = {"id": str(__import__("uuid").uuid4()), "jobId": "job", "clipId": 1, "clipTitle": "Original clip", "platform": "youtube",
                       "status": "ready", "createdAt": publishing.now_iso(), "duration": 30, "file": "clip.mp4", "sha256": publishing.file_hash(target),
                       "watermark": {"enabled": True, "text": "@manual", "style": "moving"}, "mediaUrl": "/media/job/clip.mp4"}
        self.service.records[self.record["id"]] = self.record
        self.payload = {"accountId": "account", "title": "My title", "description": "Manual caption", "hashtags": "#manual", "privacy": "private", "madeForKids": False, "consent": True}

    def queue(self, **changes):
        return self.service.queue(self.record["id"], {**self.payload, **changes})

    def test_only_one_scheduler_can_own_the_same_queue(self):
        self.service.acquire_scheduler()
        self.addCleanup(self.service.release_scheduler)
        second = publishing.PublishingService(self.root, self.account, self.snapshot, self.executor)
        self.addCleanup(second.release_scheduler)
        with self.assertRaisesRegex(social.SocialError, "Engine lain"):
            second.acquire_scheduler()
        self.service.release_scheduler()
        second.acquire_scheduler()
        second.release_scheduler()

    def test_queue_is_durable_idempotent_and_keeps_the_reviewed_file(self):
        result = self.queue()
        self.assertEqual(result["status"], "scheduled")
        self.assertNotIn("metadata", result)
        restored = publishing.PublishingService(self.root, self.account, self.snapshot, self.executor)
        restored.load()
        self.assertEqual(restored.records[self.record["id"]]["metadata"]["caption"], "Manual caption\n\n#manual")
        with self.assertRaisesRegex(social.SocialError, "tidak diulang"):
            self.queue()
        self.assertEqual(len(list(self.service.root.glob("*.json"))), 1)

    def test_schedule_requires_a_future_timestamp_with_timezone(self):
        for instant in ("2026-10-08T09:00", "invalid", "2000-01-01T09:00:00Z", datetime.fromtimestamp(time.time() + 400 * 86400, timezone.utc).isoformat()):
            with self.subTest(instant=instant), self.assertRaises(social.SocialError):
                self.queue(scheduledAt=instant)
        result = self.queue(scheduledAt=datetime.fromtimestamp(time.time() + 3600, timezone.utc).isoformat())
        self.assertEqual(result["status"], "scheduled")

    def test_cancel_wins_before_dispatch_and_late_jobs_are_not_sent(self):
        self.queue()
        self.service.cancel(self.record["id"])
        with patch.object(self.service, "publish") as publish:
            self.service.tick(time.time() + 60)
            publish.assert_not_called()
        self.record["status"] = "ready"
        self.queue()
        with patch.object(self.service, "publish") as publish:
            self.service.tick(time.time() + 1000)
            publish.assert_not_called()
        self.assertEqual(self.record["status"], "needs_review")

    def test_changed_file_or_account_never_reaches_upload(self):
        self.queue()
        (pipeline.JOBS_DIR / "job" / "clip.mp4").write_bytes(b"different-file")
        with patch.object(social, "request") as request:
            self.service.tick()
            request.assert_not_called()
        self.assertEqual(self.record["status"], "failed")
        self.assertIn("File preview berubah", self.record["error"])

    def test_permissions_are_checked_again_at_scheduled_dispatch(self):
        self.queue()
        self.account.creator.return_value = {"privacyOptions": [], "maxDuration": 180}
        with patch.object(social, "request") as request:
            self.service.tick()
            request.assert_not_called()
        self.assertEqual(self.record["status"], "failed")

    def test_crash_recovery_never_starts_a_second_upload(self):
        self.queue()
        self.record.update(status="publishing", sendStarted=True)
        self.service._save(self.record)
        restored = publishing.PublishingService(self.root, self.account, self.snapshot, self.executor)
        restored.load()
        with patch.object(social, "request") as request:
            restored.tick()
            request.assert_not_called()
        self.assertEqual(restored.records[self.record["id"]]["status"], "needs_review")
        self.record["remote"] = {"videoId": "already-uploaded"}
        self.service._save(self.record)
        restored = publishing.PublishingService(self.root, self.account, self.snapshot, self.executor)
        restored.load()
        with patch.object(social, "request", return_value=(200, {}, {"items": [{"status": {"uploadStatus": "processed", "privacyStatus": "private"}}]})) as request:
            restored.tick()
            self.assertEqual(request.call_args.args[0], "GET")
        self.assertEqual(restored.records[self.record["id"]]["status"], "completed")

    def test_youtube_upload_uses_manual_metadata_and_receipt_status_before_success(self):
        self.queue()
        responses = [(200, {"Location": "https://www.googleapis.com/upload/session?secret=private-receipt"}, {}), (201, {}, {"id": "video123"})]
        with patch.object(social, "request", side_effect=responses) as request:
            self.service.publish(self.record)
            body = request.call_args_list[0].kwargs["body"]
            self.assertEqual(body["snippet"]["description"], "Manual caption\n\n#manual")
            self.assertEqual(body["status"]["privacyStatus"], "private")
            self.assertFalse(body["status"]["selfDeclaredMadeForKids"])
        self.assertEqual(self.record["status"], "processing")
        self.assertNotIn("private-receipt", json.dumps(self.service.public(self.record)))
        self.assertNotIn("private-receipt", (self.service.root / f"{self.record['id']}.json").read_text())
        with patch.object(social, "request", return_value=(200, {}, {"items": [{"status": {"uploadStatus": "processed", "privacyStatus": "private"}}]})):
            self.service.reconcile(self.record)
        self.assertEqual(self.record["status"], "completed")
        self.assertEqual(self.record["outcome"], "Tersimpan privat di YouTube")

    def test_uncertain_put_is_reconciled_using_the_same_session_without_resending(self):
        self.queue()
        with patch.object(social, "request", side_effect=[(200, {"Location": "https://www.googleapis.com/upload/session"}, {}), social.SocialError("connection lost")]):
            self.service.publish(self.record)
        self.assertEqual(self.record["status"], "needs_review")
        self.account.receipt.return_value = "https://www.googleapis.com/upload/session"
        with patch.object(social, "request", side_effect=[(201, {}, {"id": "video123"}), (200, {}, {"items": [{"status": {"uploadStatus": "processed", "privacyStatus": "private"}}]})]) as request:
            self.service.reconcile(self.record)
            self.assertEqual(request.call_args_list[0].kwargs["body"], b"")
            self.assertEqual(request.call_args_list[0].kwargs["headers"]["Content-Range"], "bytes */23")
            self.assertEqual([call.args[0] for call in request.call_args_list], ["PUT", "GET"])
        self.assertEqual(self.record["status"], "completed")

    def test_tiktok_posts_clean_files_and_requires_platform_publish_complete(self):
        self.record.update(platform="tiktok", watermark={"enabled": False, "text": "", "style": "moving"})
        self.account.account.return_value["platform"] = "tiktok"
        self.account.creator.return_value = {"privacyOptions": ["SELF_ONLY"], "maxDuration": 60}
        self.queue(privacy="SELF_ONLY", musicConsent=True)
        with patch.object(social, "request", side_effect=[(200, {}, {"data": {"upload_url": "https://upload.us.tiktokapis.com/video/", "publish_id": "post123"}}), (201, {}, {})]) as request:
            self.service.publish(self.record)
            payload = request.call_args_list[0].kwargs["body"]
            self.assertEqual(payload["post_info"]["title"], "Manual caption\n\n#manual")
            self.assertTrue(payload["post_info"]["disable_comment"])
            self.assertEqual(payload["source_info"]["source"], "FILE_UPLOAD")
            self.assertEqual(request.call_args_list[1].kwargs["headers"]["Content-Range"], "bytes 0-22/23")
        self.assertEqual(self.record["status"], "processing")
        with patch.object(social, "request", return_value=(200, {}, {"data": {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": []}})):
            self.service.reconcile(self.record)
        self.assertEqual(self.record["status"], "completed")

    def test_tiktok_watermark_export_is_rejected_before_render(self):
        with self.assertRaisesRegex(social.SocialError, "watermark tambahan"):
            self.service.prepare({"jobId": "job", "clipId": 1, "platform": "tiktok", "watermark": {"enabled": True, "text": "@account"}})
        self.executor.submit.assert_not_called()

    def test_watermark_rejects_control_characters_and_cannot_inject_ass_tags(self):
        with self.assertRaises(ValueError):
            watermark.normalize_watermark({"enabled": True, "text": "@name\nnext"})
        with self.assertRaises(ValueError):
            watermark.normalize_watermark({"enabled": True, "text": ""})
        destination = self.root / "watermark.mp4"
        watermark.watermark_filter(destination, 720, 1280, 12, {"enabled": True, "text": r"@name{\pos(0,0)}", "style": "moving"})
        ass = destination.with_suffix(".watermark.ass").read_text(encoding="utf-8")
        self.assertNotIn(r"@name{\pos(0,0)}", ass)
        self.assertIn("Trace", ass)


if __name__ == "__main__":
    unittest.main()
