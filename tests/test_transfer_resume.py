"""Exercise interrupted transfers without opening a radio or changing Mac networks."""
import asyncio
import json
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from notepin import audio, driver, wifi_transfer
from notepin.transfer import Progress, ResumeFile, resume_start
from dashboard import api, organize


class TransferTests(unittest.TestCase):
    def test_crash_keeps_only_whole_blocks_for_same_recording(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = ResumeFile(Path(folder), 7, 48000, "A")
            cache.save(b"a" * 16000, force=True)
            cache.save(b"a" * 24000, force=True)
            self.assertEqual(cache.path.stat().st_mode & 0o777, 0o600)
            self.assertFalse(ResumeFile(Path(folder), 7, 48000, "B").load())
            self.assertFalse(ResumeFile(Path(folder), 7, 40000, "A").load())
            with cache.path.open("r+b") as stream:
                stream.truncate(cache.path.stat().st_size - 1)
            self.assertEqual(cache.load(), b"a" * 16000)
            cache.save(b"a" * 16000 + b"b" * 100, force=True)
            self.assertEqual(cache.load(), b"a" * 16000 + b"b" * 100)
            self.assertEqual(resume_start(cache.load(), 48000), 8192)
            self.assertEqual(resume_start(b"a" * 48000, 48000), 0)

    def test_manual_ble_leaves_large_files_on_device(self):
        files = [{"session_id": 7, "size": 17_305_312}, {"session_id": 8, "size": 50_149_632}]
        with patch.object(driver, "_device_state", {"connected": True}), \
                patch.object(driver, "_sync_progress", {}), \
                patch.object(driver, "get_known_private_key_paths", return_value=[__file__]), \
                patch.object(driver, "load_pem_private_key"), patch.object(driver, "get_keys_dir"), \
                patch.object(driver, "load_device_state", return_value={}), \
                patch.object(driver, "_list_files_async", AsyncMock(return_value=files)), \
                patch.object(driver, "_existing_local_ogg_paths", return_value=None), \
                patch.object(driver, "Progress") as meter:
            result = asyncio.run(driver._sync_ble_files_async(max_bytes=10 * 1024 * 1024))
        meter.assert_not_called()
        self.assertEqual(result["deferred"], {7: 17_305_312, 8: 50_149_632})
        self.assertEqual(result["downloaded_count"], 0)

    def test_no_total_time_limit(self):
        def run(coro, timeout):
            coro.close()
            self.assertIsNone(timeout)
            return {"ok": True}

        with patch.object(driver, "_run_async", side_effect=run), patch.object(driver, "_keep_mac_awake"), \
                patch.object(driver, "_sync_progress", {}):
            self.assertTrue(driver.sync_notepin_ble()["ok"])
            self.assertFalse(driver.get_sync_progress()["active"])

    def test_totals_include_all_files_and_wait_for_validation(self):
        updates = []
        p = Progress("ble", [{"session_id": 1, "size": 1200}, {"session_id": 2, "size": 400}], updates.append)
        with patch("notepin.transfer.time.monotonic", side_effect=[10, 14, 20, 21, 22]):
            p.update(1, 0)
            p.update(1, 800)
            self.assertEqual(updates[-1]["speed"], 200)
            self.assertEqual(updates[-1]["percent"], 50)
            p.update(1, 1200, "verified")
            p.update(2, 400, "verifying")
            self.assertEqual(updates[-1]["percent"], 99)
            p.update(2, 400, "verified")
            self.assertEqual(updates[-1]["percent"], 100)
            self.assertEqual(updates[-1]["verified"], 2)
            self.assertEqual(updates[1]["files"][0]["received"], 800)

    def test_repair_progress_counts_only_the_current_transfer(self):
        updates = []
        p = Progress("ble", [{"session_id": 1, "size": 1200}, {"session_id": 2, "size": 400}], updates.append)
        p.update(1, 1200, "verifying")
        p.rows[1]["retrying"] = True
        p.update(1, 0, "restart")
        p.update(1, 200, "receiving")
        self.assertEqual([x["percent"] for x in updates], [75, 0, 12])
        self.assertIn("补传", updates[-1]["message"])
        self.assertEqual(updates[-1]["bytes_done"], 200)
        self.assertEqual(updates[-1]["verified"], 0)

    def test_wifi_requires_saved_network_before_pausing_ble(self):
        with patch.object(wifi_transfer, "_detect_wifi_interface", return_value="en0"), \
                patch.object(wifi_transfer, "_get_wifi_ip", return_value="10.0.0.8"), \
                patch.object(wifi_transfer, "_get_current_ssid", return_value=""), \
                patch.object(wifi_transfer, "_preferred", return_value=False) as preferred, \
                patch.object(api, "abort_ble_sync") as abort:
            for network in ("", "unknown"):
                with self.assertRaises(ValueError):
                    api.api_device_sync_start("wifi_manual", network)
            abort.assert_not_called()
            preferred.return_value = True
            self.assertEqual(wifi_transfer.return_network("Home"), ("en0", "10.0.0.8", "Home"))

    def test_restore_checks_return_to_original_network(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(wifi_transfer, "_preferred", return_value=False), \
                patch.object(wifi_transfer.time, "sleep"), patch.object(wifi_transfer.subprocess, "run") as run, \
                patch.object(wifi_transfer, "_get_current_ssid", return_value=""), \
                patch.object(wifi_transfer, "_get_wifi_ip", return_value="192.168.5.6") as ip:
            rec = Path(folder) / "restore.json"
            rec.write_text(json.dumps(dict(original_ip="10.0.0.8", hotspot_ip="192.168.5.6")))
            self.assertFalse(wifi_transfer._restore_original_wifi("en0", "Pin", "Home", rec)["restored"])
            self.assertTrue(rec.exists())
            self.assertGreater(run.call_count, 1)
            self.assertTrue(all(call.args[0][-1] == "Home" for call in run.call_args_list))
            run.reset_mock()
            ip.return_value = "10.0.0.24"
            self.assertFalse(wifi_transfer._restore_original_wifi("en0", "Pin", "Home", rec)["restored"])
            self.assertTrue(rec.exists())
            run.assert_not_called()
            ip.return_value = "10.0.0.8"
            self.assertTrue(wifi_transfer._restore_original_wifi("en0", "Pin", "Home", rec)["restored"])
            self.assertFalse(rec.exists())


class RadioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.content = bytes(range(251)) * 90
        self.offsets = []
        self.updates = []
        self.sid = 81
        self.cut = 13600
        self.meter = Progress("ble", [dict(session_id=self.sid, size=len(self.content))], self.updates.append)
        self.cache = ResumeFile(self.folder, self.sid, len(self.content), "Test")
        client = MagicMock()
        client.write_gatt_char = self.send
        cipher = MagicMock()
        cipher.encrypt.side_effect = lambda nonce, text, aad: text
        self.state = driver._device_state
        self.enterContext(patch.dict(self.state, connected=True, serial_number="Test", client=client, seq=0,
                                    cipher=cipher, session_keys=(None, b"", b""), file_meta={},
                                    file_data=bytearray(), file_done=asyncio.Event()))
        for name, value in (("_RECV_POLL_S", .005), ("_sync_abort", False),
                            ("_send_cmd_async", AsyncMock()), ("_active_recording_async", AsyncMock(return_value=False)),
                            ("get_staging_dir", lambda: self.folder)):
            self.enterContext(patch.object(driver, name, value))

    async def send(self, _char, packet, response):
        sid, start, size = struct.unpack_from("<III", packet, 7)
        self.assertEqual((sid, size), (self.sid, len(self.content)))
        self.offsets.append(start)
        meta = self.state["file_meta"]
        meta.update(start_sid=sid, start_status=0)
        for off in range(start, self.cut, 200):
            block = self.content[off:min(self.cut, off + 200)]
            packet = b"\x02" + struct.pack("<IIB", sid, off, len(block)) + block
            driver._on_file_data(packet, self.state["file_data"], self.state["file_done"], meta)
        if self.cut == size:
            meta.update(tail=True, tail_sid=sid)
            self.state["file_done"].set()
        else:
            self.state["connected"] = False

    async def receive(self):
        return await driver._receive_file(self.sid, len(self.content), self.meter)

    async def test_stray_packets_cannot_prefix_a_recording(self):
        meta = {"sid": self.sid, "size": 6}
        buf = bytearray()
        done = asyncio.Event()

        def push(sid, off, data):
            driver._on_file_data(b"\x02" + struct.pack("<IIB", sid, off, len(data)) + data, buf, done, meta)

        for n in range(23):
            push(90, n * 160, bytes(160))
        push(self.sid, 0, b"abc")
        push(self.sid, 0, b"abc")
        push(self.sid, 2, b"cdef")
        self.assertEqual(buf, b"abcdef")
        self.assertEqual(meta["discarded_before_start"], 23)
        self.assertFalse(done.is_set())
        push(self.sid, 3, b"bad")
        self.assertTrue(done.is_set())
        self.assertEqual(buf, b"abcdef")

    async def test_tail_first_does_not_hide_a_late_end_code(self):
        meta = {"sid": self.sid, "tail": True, "tail_sid": self.sid}
        packet = struct.pack("<BIIB", 2, self.sid, 0xffffffff, 7)
        driver._on_file_data(packet, bytearray(), asyncio.Event(), meta)
        self.assertEqual(meta["end_error"], 7)

    async def test_early_end_after_valid_resume_keeps_new_progress(self):
        self.cache.save(self.content[:self.cut], force=True)
        self.cut = 18000
        async def early_end(*args, **kwargs):
            await self.send(*args, **kwargs)
            self.state["connected"] = True
            self.state["file_meta"].update(tail=True, tail_sid=self.sid)
            self.state["file_done"].set()

        self.state["client"].write_gatt_char = early_end
        self.assertEqual((await self.receive())[2], "incomplete_transfer")
        self.assertEqual(self.offsets, [8192])
        self.assertEqual(self.cache.load(), self.content[:self.cut])

    async def test_disconnect_and_resume_with_checked_overlap(self):
        self.assertEqual((await self.receive())[2], "disconnected")
        self.assertEqual(self.cache.load(), self.content[:self.cut])
        self.cut = len(self.content)
        self.state["connected"] = True
        raw, flags, error = await self.receive()
        self.assertIsNone(error)
        self.assertTrue(flags["offset_check"])
        self.assertEqual(raw, self.content)
        self.assertEqual(self.offsets, [0, 8192])

    async def test_mismatched_overlap_restarts_from_zero(self):
        self.cache.save(b"x" * self.cut, force=True)
        self.cut = len(self.content)
        raw, _, error = await self.receive()
        self.assertIsNone(error)
        self.assertEqual(raw, self.content)
        self.assertEqual(self.offsets, [8192, 0])

    async def test_handoff_preserves_received_bytes(self):
        async def handoff(*args, **kwargs):
            await self.send(*args, **kwargs)
            self.state["connected"] = True
            driver._sync_abort = True

        self.state["client"].write_gatt_char = handoff
        self.assertEqual((await self.receive())[2], "aborted")
        self.assertEqual(self.cache.load(), self.content[:self.cut])

    async def test_only_a_stalled_stream_times_out(self):
        self.state["client"].write_gatt_char = AsyncMock()
        with patch.object(driver, "_STALL_TIMEOUT_S", .015):
            self.assertEqual((await self.receive())[2], "stalled")
        self.assertFalse(self.cache.path.exists())



class ProcessingTests(unittest.TestCase):
    def test_response_only_must_be_complete_json(self):
        value = dict(title="测试录音标题", category="闲谈与想法", summary="这是一条测试录音。", insights=[])
        self.assertEqual(organize._parse_result(dict(response=json.dumps(value))), value)
        self.assertEqual(organize._parse_result(dict(structured_output=value)), value)
        for result in ({}, dict(response="no result"), dict(structured_output={"category": "工作讨论"}),
                       dict(response=json.dumps(dict(value, summary=None)))):
            with self.assertRaises(ValueError):
                organize._parse_result(result)

    def test_live_progress_prefers_active_transport(self):
        ble = dict(mode="ble", active=False, finished_at=4)
        job = dict(kind="notepin_wifi_sync", status="running", percent=60, message="正在接收",
                   transfer=dict(verified=1, updated_at=7, percent=60))
        with patch.dict(api._jobs, {"a": job}, clear=True), patch.object(api, "get_sync_progress", return_value=ble):
            self.assertTrue(api._live_transfer()["active"])
            job["status"] = "done"
            self.assertFalse(api._live_transfer()["active"])
            self.assertEqual(api._live_transfer()["verified"], 1)
            ble["active"] = True
            self.assertEqual(api._live_transfer()["mode"], "ble")


class LocalVerificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        material = root / "test-key"
        material.touch()
        payload = b"x" * (512 + 80 * 100)
        flags = dict(end_error=160, end=True, tail=True, start_status=0,
                     sid_filter=True, offset_check=True, end_sid=42, tail_sid=42, start_sid=42)
        received = AsyncMock(return_value=(payload, flags, None))
        final = MagicMock(return_value=dict(status="new", session_id=42))
        self.enterContext(patch.dict(driver._device_state, connected=True, client=True, key_path=material))
        for key, mocked in dict(
            get_staging_dir=lambda: root, get_keys_dir=lambda: root, get_known_private_key_paths=lambda _: [],
            load_device_state=lambda: {}, load_pem_private_key=MagicMock(), _sync_progress={},
            _list_files_async=AsyncMock(return_value=[dict(session_id=42, size=len(payload))]),
            _existing_local_ogg_paths=lambda *_: None, _receive_file=received,
            _active_recording_async=AsyncMock(return_value=False), finalize_verified_recording=final,
        ).items():
            self.enterContext(patch.object(driver, key, mocked))
        self.root, self.received, self.final = root, received, final
        self.good = (payload, flags, None)
        self.send = self.enterContext(patch.object(driver, "_send_cmd_async", AsyncMock()))

    async def test_manual_checks_recording_and_space_before_downloading(self):
        for value in (42, None, ConnectionError()):
            driver._active_recording_async.side_effect = [value]
            result = await driver._sync_ble_files_async()
            self.assertFalse(result["ok"])
            self.received.assert_not_awaited()
        with patch.object(driver, "enough_space", return_value=False):
            result = await driver._sync_ble_files_async()
            self.assertFalse(result["ok"])
            self.assertEqual(result["files"][0]["reason"], "storage_low")
            self.received.assert_not_awaited()

    async def test_160_decodes_once_and_never_auto_deletes(self):
        result = await driver._sync_ble_files_async(auto_delete_from_device=True)
        self.assertEqual(self.received.await_count, 1)
        self.assertEqual(self.final.call_count, 1)
        self.assertEqual(self.final.call_args.kwargs["expected_duration"], 2)
        self.assertEqual(result["downloaded_count"], 1)
        self.assertEqual(result["files"][0]["verification"], "local")
        self.assertEqual(result["files"][0]["attempts"], 1)
        self.assertFalse((self.root / "42_partial.bin").exists())
        self.send.assert_not_awaited()

    async def test_failed_decode_discards_untrusted_checkpoint_before_retry(self):
        cache = self.root / "42.resume"
        cache.write_bytes(b"untrusted")

        async def receive(*args):
            if self.received.await_count == 2:
                self.assertFalse(cache.exists())
            return self.good
        self.received.side_effect = receive
        self.final.side_effect = [dict(status="quarantined_corrupt", session_id=42),
                                  dict(status="new", session_id=42)]
        result = await driver._sync_ble_files_async(auto_delete_from_device=True)
        self.assertFalse(cache.exists())
        self.assertEqual(self.received.await_count, 2)
        self.assertEqual(result["downloaded_count"], 1)
        self.assertEqual(result["files"][0]["retry_reason"], "quarantined_corrupt")
        self.assertEqual(result["files"][0]["attempts"], 2)
        self.send.assert_not_awaited()

    async def test_mismatched_tail_never_published_even_after_retry(self):
        raw, meta, _ = self.good
        self.received.return_value = raw, dict(meta, tail_sid=123), None
        result = await driver._sync_ble_files_async(auto_delete_from_device=True)
        self.assertEqual(self.received.await_count, 2)
        self.final.assert_not_called()
        self.assertEqual(result["downloaded_count"], 0)
        self.assertEqual(result["files"][0]["reason"], "invalid_tail")
        self.send.assert_not_awaited()

    async def test_disconnect_preserves_partial_bytes_until_reconnection(self):
        cache = self.root / "42.resume"
        cache.write_bytes(b"prefix")
        self.received.return_value = self.good[0][:500], {}, "disconnected"
        result = await driver._sync_ble_files_async()
        self.assertEqual(result["downloaded_count"], 0)
        self.assertEqual(cache.read_bytes(), b"prefix")
        self.received.assert_awaited_once()
        self.final.assert_not_called()

    async def test_unexpected_end_during_new_recording_defers_retry(self):
        raw, meta, _ = self.good
        self.received.return_value = raw, dict(meta, end_error=4), None
        driver._active_recording_async.side_effect = [0, 7]
        result = await driver._sync_ble_files_async()
        self.received.assert_awaited_once()
        self.assertEqual(result["downloaded_count"], 0)
        self.final.assert_not_called()

    async def test_local_decoder_failure_does_not_trigger_another_transfer(self):
        self.final.return_value = dict(status="verification_unavailable", session_id=42)
        result = await driver._sync_ble_files_async()
        self.received.assert_awaited_once()
        self.assertEqual(result["downloaded_count"], 0)
        self.send.assert_not_awaited()

    async def test_data_gap_can_be_repaired_before_decode(self):
        raw, flags, _ = self.good
        self.received.side_effect = [(raw[:4000], flags, "data_gap"), self.good]
        result = await driver._sync_ble_files_async()
        self.final.assert_called_once()
        self.assertEqual(result["files"][0]["attempts"], 2)
        self.assertEqual(result["files"][0]["retry_reason"], "data_gap")

    def test_truncated_final_page_rejected_before_decode(self):
        p = self.root / "cut.ogg"
        p.write_bytes(audio.wrap_opus_ogg(bytes(80 * 51))[:-1])
        with patch.object(audio.subprocess, "run") as run:
            self.assertFalse(audio.verify_decoded_ogg(p)[0])
            run.assert_not_called()

    def test_short_pcm_stream_rejected_even_if_container_duration_matches(self):
        p = self.root / "example.ogg"
        p.write_bytes(audio.wrap_opus_ogg(bytes(80 * 50)))
        for count, valid in ((96000, True), (95998, False), (96002, False)):
            probe = MagicMock(returncode=0, stdout='{"format":{"duration":"1.0"}}')
            dec = MagicMock(returncode=0, stderr="", stdout=f"total_size={count}\nprogress=end\n")
            with patch.object(audio.subprocess, "run", side_effect=[probe, dec]):
                self.assertEqual(audio.verify_decoded_ogg(p)[0], valid)



class WifiTransferTests(unittest.IsolatedAsyncioTestCase):
    """Simulate a hotspot locally. No credentials, network changes or device access."""

    async def test_wifi_retry_uses_same_paired_device_without_address_scan(self):
        first, second = AsyncMock(), AsyncMock()
        first.connect.side_effect = TimeoutError()
        second.is_connected = True
        a, b = object(), object()
        constructor = MagicMock(side_effect=[first,second])
        discovered = AsyncMock(side_effect=[dict(found=True,serial_number="test",address="a"),
                                             dict(found=True,serial_number="test",address="b")])
        with patch.dict(sys.modules, {"bleak": SimpleNamespace(BleakClient=constructor)}), \
                patch.object(wifi_transfer, "_find_target_device_async", discovered), \
                patch.object(wifi_transfer, "_fresh_ble_device", side_effect=[a,b]), \
                patch.object(asyncio, "sleep", AsyncMock()):
            client, sn = await wifi_transfer._connect_scanned(["test"], MagicMock())
        self.assertEqual(sn,"test")
        self.assertIs(client,second)
        self.assertEqual([call.args[0] for call in constructor.call_args_list], [a,b])
        first.disconnect.assert_awaited_once()

    async def test_wifi_will_not_retarget_another_recorder(self):
        discovered = AsyncMock(return_value=dict(found=True,serial_number="other",address="b"))
        constructor = MagicMock()
        with patch.dict(sys.modules, {"bleak": SimpleNamespace(BleakClient=constructor)}), \
                patch.object(wifi_transfer, "_find_target_device_async", discovered), \
                patch.object(asyncio, "sleep", AsyncMock()):
            client, _ = await wifi_transfer._connect_scanned(["test"], MagicMock())
        constructor.assert_not_called()
        self.assertIsNone(client)

    async def run_transfer(self, mismatch, multiple=False, restored=True):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = bytes(range(251)) * 80
        prefix = source[:14500]
        saved = ResumeFile(root, 17, len(source), "TestDevice")
        saved.save(prefix, force=True)
        updates = []
        client = AsyncMock()
        client.is_connected = True
        cipher = MagicMock()
        cipher.encrypt.side_effect = cipher.decrypt.side_effect = lambda nonce, raw, aad: raw

        async def reply(_char, packet, response):
            handler = client.start_notify.call_args.args[1]
            if handler.__name__ == "pre_h":
                handler(None, struct.pack("<HBB", 65042, 1, 0) + b"test")
            else:
                handler(None, packet[:7] + bytes(20))

        client.write_gatt_char = reply
        fake_server = MagicMock()
        fake_server.wait_closed = AsyncMock()
        serve = AsyncMock(return_value=fake_server)
        server = SimpleNamespace(serve=serve)
        sockets = SimpleNamespace(asyncio=SimpleNamespace(server=server))
        target = object()
        constructor = MagicMock(return_value=client)
        self.enterContext(patch.dict(sys.modules, {
            "bleak": SimpleNamespace(BleakClient=constructor),
            "websockets": sockets,
            "websockets.asyncio": sockets.asyncio,
            "websockets.asyncio.server": server,
        }))
        ws = AsyncMock()
        ws.local_address, ws.remote_address = ("192.168.3.2", 8081), ("192.168.3.1", 4012)
        packet = wifi_transfer._build_wifi_packet
        offset = resume_start(prefix, len(source))
        data = source[offset:] if not mismatch else b"!" + source[offset+1:]
        ids = [17, 18, 19, 20] if multiple else [17]
        listing = b"".join(struct.pack("<IIH", sid, len(source), 0) for sid in ids)
        messages = [bytes(4) + packet(11, dict(status=0, count=len(ids))) + listing,
                    bytes(4) + packet(13, dict(session=17, last=1)) + data]
        if multiple:
            messages.append(bytes(4) + packet(13, dict(session=20, last=1)) + source[::-1])
        ws.__aiter__.return_value = messages

        async def connect(*args, **kwargs):
            await serve.call_args.args[0](ws)
            return ws.local_address[0]

        restore = MagicMock(return_value=dict(restored=restored))
        final = MagicMock(side_effect=lambda **kw: dict(status="new", session_id=kw["sid"]))
        for name, replacement in dict(
            get_notepin_dir=lambda: root, get_staging_dir=lambda: root, get_keys_dir=lambda: root,
            return_network=lambda _: ("en0", "10.0.0.8", "Home"), recover_network=lambda: True,
            disconnect_notepin=MagicMock(), _acquire_process_ble_lock=lambda: True, _release_process_ble_lock=MagicMock(),
            _fresh_ble_device=lambda address: target,
            list_paired_serials=lambda: ["TestDevice"], _find_target_device_async=AsyncMock(return_value={
                "found": True, "address": "fake", "serial_number": "TestDevice"}),
            load_device_credentials=lambda _: dict(bind_token="test", sn_signature="YWJj"),
            open_session_blob=lambda _: (None, None, None, str(root / "none")),
            ChaCha20Poly1305=MagicMock(return_value=cipher), bind_handshake=AsyncMock(return_value=(0, None)),
            get_known_private_key_paths=lambda _: [], load_device_state=lambda: {"deleted_ids": ["19"]}, _preferred=MagicMock(return_value=False),
            _get_wifi_ip=lambda _: ws.local_address[0], _join_hotspot=connect,
            _existing_local_ogg_paths=lambda sid, *_: root / "18.ogg" if sid == 18 else None,
            _restore_original_wifi=restore, finalize_verified_recording=final, SN_SIG_SEND_REPEATS=1,
        ).items():
            self.enterContext(patch.object(wifi_transfer, name, replacement))

        result = await wifi_transfer._run_wifi_transfer_async(return_ssid="Home", on_bytes=updates.append)
        constructor.assert_called_once_with(target, timeout=15.0)
        restore.assert_called_once()
        self.assertEqual(restore.call_args.args[2], "Home")
        self.assertEqual(result["restored"], restored)
        self.assertEqual(bool(result.get("network_warning")), not restored)
        command, request = wifi_transfer._parse_wifi_packet(ws.send.call_args_list[0].args[0][4:])
        self.assertEqual((command, request["start"]), (12, offset))
        if mismatch:
            self.assertFalse(result["ok"])
            final.assert_not_called()
            self.assertEqual(saved.load(), prefix)
        else:
            self.assertTrue(result["ok"])
            self.assertEqual(final.call_args_list[0].kwargs["raw_encrypted"], source)
            if multiple:
                self.assertEqual(set(result["requested"]), {17, 20})
                self.assertEqual(ws.send.await_count, 2)
                self.assertEqual(result["downloaded_count"], 2)
                self.assertEqual(final.call_args.kwargs["raw_encrypted"], source[::-1])
                self.assertEqual(updates[-1]["bytes_total"], len(source) * 2)
            self.assertEqual(updates[-1]["percent"], 100)
            self.assertEqual(updates[-1]["verified"], 2 if multiple else 1)

    async def test_one_wifi_connection_for_all_missing_files_skips_deleted_and_saved(self):
        await self.run_transfer(False, multiple=True)

    async def test_wifi_continues_ble_checkpoint_and_restores_network(self):
        await self.run_transfer(False)

    async def test_verified_audio_survives_unconfirmed_network_recovery(self):
        await self.run_transfer(False, restored=False)

    async def test_incomplete_audio_stays_incomplete_with_network_warning(self):
        await self.run_transfer(True, restored=False)

    async def test_wifi_mismatch_keeps_ble_checkpoint_and_restores_network(self):
        await self.run_transfer(True)
