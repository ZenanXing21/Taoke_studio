"""Regression coverage for media requests and signed downloads."""
import base64
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import unittest
from unittest.mock import Mock, patch

import providers


TEST_ENV = {
    "BAILIAN_API_KEY": "test-token",
    "BAILIAN_WORKSPACE_ID": "test-workspace",
    "BAILIAN_TTS_MODEL": "test-tts",
    "BAILIAN_TTS_VOICE": "test-voice",
}


class SpeechTests(unittest.TestCase):
    def test_voice_override_reaches_bailian_and_changes_the_reuse_profile(self):
        env = {**TEST_ENV, "BAILIAN_TTS_MODEL": "qwen-audio-3.1-tts-flash",
               "BAILIAN_TTS_VOICE": "longanhuan_v3.1"}
        voice = "anmingyuan_v3.1"
        with patch.dict(os.environ, env, clear=True), patch.object(
                providers, "bailian_call", return_value={}) as synth, patch.object(
                providers, "bailian_audio_url", return_value="https://example.com/voice.mp3"), patch.object(
                providers, "request", return_value=b"audio"):
            self.assertNotEqual(providers.tts_profile(), providers.tts_profile(voice))
            self.assertEqual(providers.tts("试听文本。", voice=voice), b"audio")
            self.assertEqual(synth.call_args.args[1]["input"]["voice"], voice)
            self.assertEqual(os.environ["BAILIAN_TTS_VOICE"], "longanhuan_v3.1")

    def test_long_manuscript_is_synthesized_in_order_without_losing_words(self):
        script = ('第一段内容。' * 285) + ('第二段内容。' * 60)
        simultaneous, second_done = Barrier(2), Event()

        def chunk(text, callback):
            simultaneous.wait(timeout=3)
            if text.startswith("第一段"):
                self.assertTrue(second_done.wait(3))
            else:
                second_done.set()
            return text.encode()

        def join(command, **kwargs):
            playlist = Path(command[command.index("-i") + 1])
            names = [line.split("'")[1] for line in playlist.read_text(encoding="ascii").splitlines()]
            result = b"".join((playlist.parent / name).read_bytes() for name in names)
            return Mock(stdout=result)

        with patch.dict(os.environ, TEST_ENV, clear=True), patch.object(
                providers, "tts_chunk", side_effect=chunk) as synth, patch.object(
                providers, "ff", return_value="ffmpeg"), patch.object(providers.subprocess, "run", side_effect=join) as media:
            self.assertEqual(providers.tts(script).decode(), script)
        chunks = [call.args[0] for call in synth.call_args_list]
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(0 < len(chunk) <= 2000 for chunk in chunks))
        media.assert_called_once()

    def test_bailian_legacy_oss_url_is_downloaded_over_https(self):
        signed_path = "dashscope-result-bj.oss-cn-beijing.aliyuncs.com/result.mp3?Expires=123&Signature=a%2Bb%3D"
        response = {"output": {"audio": {"url": "http://" + signed_path}}}
        opener = Mock()
        opener.open.side_effect = [io.BytesIO(json.dumps(response).encode()), io.BytesIO(b"test audio")]
        with patch.dict(os.environ, TEST_ENV, clear=True), patch.object(
                providers.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(providers.tts("用于试听的旁白"), b"test audio")
        synthesis, download = [call.args[0] for call in opener.open.call_args_list]
        self.assertEqual(synthesis.get_method(), "POST")
        self.assertTrue(synthesis.full_url.endswith("/api/v1/services/audio/tts/SpeechSynthesizer"))
        self.assertEqual(download.full_url, "https://" + signed_path)
        self.assertEqual(download.get_method(), "GET")
        self.assertIsNone(download.get_header("Authorization"))

    def test_other_http_hosts_fail_with_download_context(self):
        response = {"output": {"audio": {"url": "http://example.test/result.mp3"}}}
        opener = Mock()
        opener.open.return_value = io.BytesIO(json.dumps(response).encode())
        with patch.dict(os.environ, TEST_ENV, clear=True), patch.object(
                providers.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(ValueError, "百炼已返回合成结果，配音下载失败"):
                providers.tts("用于试听的旁白")
        opener.open.assert_called_once()


class SubtitleTests(unittest.TestCase):
    def test_bailian_audio_uses_the_same_key_and_keeps_completed_timestamps(self):
        env = {**TEST_ENV, "BAILIAN_ASR_MODEL": "qwen-audio-3.1-asr-flash"}
        def packet(identity, start, end, text, complete):
            return b"data: " + json.dumps({"output": {"sentence": {
                "sentence_id": identity, "begin_time": start, "end_time": end,
                "text": text, "sentence_end": complete,
            }}}).encode() + b"\n\n"
        response = b"".join((packet(1, 140, None, "你好", False),
                             packet(1, 140, 950, "你好。", True), packet(2, 995, 1950, "再见。", True)))
        with TemporaryDirectory() as folder, patch.dict(os.environ, env, clear=True), patch.object(
                providers, "request", return_value=response) as request, patch.object(
                providers, "ff", return_value="ffmpeg"), patch.object(providers, "subprocess") as media:
            clip = Path(folder) / "讲解.wav"
            clip.write_bytes(b"WAV sample")
            def make_wav(args, **kwargs):
                Path(args[-1]).write_bytes(clip.read_bytes())
            media.run.side_effect = make_wav
            self.assertTrue(providers.capabilities()["asr"])
            self.assertEqual(providers.transcribe(clip, seconds=2), [
                {"start": .14, "end": .95, "text": "你好。"},
                {"start": .995, "end": 1.95, "text": "再见。"},
            ])
        url, key, payload, _ = request.call_args.args
        self.assertTrue(url.endswith("/api/v1/services/aigc/multimodal-generation/generation"))
        self.assertEqual(key, TEST_ENV["BAILIAN_API_KEY"])
        self.assertTrue(payload["input"]["messages"][0]["content"][0]["input_audio"]["data"].startswith("data:audio/wav;base64,"))

    def test_streaming_asr_strips_the_running_transcript_from_each_sentence(self):
        first = "先明确本次业务要交付的结果。"
        second = "再将必要事项拆解成可执行的步骤。"
        def packet(number, start, end, transcript):
            return b"data: " + json.dumps({"output": {"text": transcript, "sentence": {
                "sentence_id": number, "begin_time": start, "end_time": end,
                "text": transcript, "sentence_end": True,
            }}}).encode() + b"\n\n"
        frames = packet(1, 300, 4400, first) + packet(2, 4500, 8860, first + second)
        rows = providers.qwen_sentences(frames)
        self.assertEqual([(row["begin_time"], row["text"]) for row in rows], [(300, first), (4500, second)])


class ImageTests(unittest.TestCase):
    def test_bailian_generates_and_downloads_an_image_with_the_existing_key(self):
        signed = "dashscope-result-bj.oss-cn-beijing.aliyuncs.com/result.png?Expires=123&Signature=a%2Bb%3D"
        response = {"output": {"choices": [{"message": {"content": [
            {"type": "text", "text": "已生成"}, {"type": "image", "image": "http://" + signed}
        ]}}]}}
        png = b"\x89PNG\r\n\x1a\n"
        opener = Mock()
        opener.open.side_effect = [io.BytesIO(json.dumps(response).encode()), io.BytesIO(png)]
        env = {**TEST_ENV, "BAILIAN_IMAGE_MODEL": "wan2.7-image"}
        with TemporaryDirectory() as folder, patch.dict(os.environ, env, clear=True), patch.object(
                providers.urllib.request, "build_opener", return_value=opener):
            reference = Path(folder) / "角色参考.png"
            reference.write_bytes(png)
            self.assertTrue(providers.capabilities()["image"])
            self.assertEqual(providers.role_image("生成一张插图", reference), ("候选人物.png", png))
        generate, download = [call.args[0] for call in opener.open.call_args_list]
        self.assertEqual(generate.full_url, "https://test-workspace.cn-beijing.maas.aliyuncs.com"
                         "/api/v1/services/aigc/multimodal-generation/generation")
        self.assertEqual(generate.get_header("Authorization"), "Bearer test-token")
        self.assertEqual(json.loads(generate.data), {
            "model": "wan2.7-image",
            "input": {"messages": [{"role": "user", "content": [
                {"image": "data:image/png;base64," + base64.b64encode(png).decode()}, {"text": "生成一张插图"}
            ]}]},
            "parameters": {"size": "1K", "n": 1, "watermark": False},
        })
        self.assertEqual(download.full_url, "https://" + signed)
        self.assertEqual(download.get_method(), "GET")
        self.assertIsNone(download.get_header("Authorization"))

    def test_bailian_only_downloads_from_its_oss_hosts(self):
        response = {"choices": [{"message": {"content": [{"image": "https://other.example/image.png"}]}}]}
        env = {**TEST_ENV, "BAILIAN_IMAGE_MODEL": "wan2.7-image"}
        with patch.dict(os.environ, env, clear=True), patch.object(providers, "bailian_call", return_value=response), patch.object(
                providers, "request") as download:
            with self.assertRaisesRegex(ValueError, "图片地址不属于百炼"):
                providers.role_image("生成一张插图")
        download.assert_not_called()

    def test_existing_ark_image_config_works_when_wan_is_unset(self):
        png = b"\x89PNG\r\n\x1a\n"
        response = {"data": [{"b64_json": base64.b64encode(png).decode()}]}
        with patch.dict(os.environ, {**TEST_ENV, "ARK_API_KEY": "ark-token", "ARK_IMAGE_MODEL": "seedream"}, clear=True), patch.object(
                providers, "request", return_value=json.dumps(response).encode()) as request:
            self.assertTrue(providers.capabilities()["image"])
            self.assertEqual(providers.role_image("生成一张插图"), ("候选人物.png", png))
        self.assertTrue(request.call_args.args[0].startswith("https://ark.cn-beijing.volces.com/"))


if __name__ == "__main__":
    unittest.main()
