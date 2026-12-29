"""检查分块解码、增益处理与语音检测的边界。"""
import io
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import transcribe_engine as engine


class AudioMemoryTests(unittest.TestCase):
    def process(self, data, exit_code=0):
        proc = MagicMock()
        proc.__enter__.return_value = proc
        proc.stdout = io.BytesIO(data)
        proc.wait.return_value = proc.returncode = exit_code
        return patch.object(engine.subprocess, "Popen", return_value=proc)

    def test_decoder_preserves_samples_and_partial_last_block(self):
        original = np.arange(310123, dtype=np.float32)
        with self.process(original.tobytes()):
            decoded = engine.decode_audio_16k_mono(Path("sample.wav"))
        np.testing.assert_array_equal(decoded, original)
        self.assertFalse(decoded.flags.writeable)

    def test_partial_audio_is_rejected_on_decoder_error(self):
        with self.process(bytes(8192), 1), self.assertRaises(subprocess.CalledProcessError):
            engine.decode_audio_16k_mono(Path("sample.wav"))

    def test_detector_receives_exact_samples_across_blocks(self):
        worker = engine.LocalVoiceEngine.__new__(engine.LocalVoiceEngine)
        worker.settings = {"vad_and_slicing": {}}
        worker.vad_model_path = Path("unused")
        rng = np.random.default_rng(37)
        waveform = rng.uniform(-0.04, 0.04, 24 * engine.SAMPLE_RATE + 107).astype(np.float32)
        waveform[40000:100000] = 0
        waveform.setflags(write=False)
        expected = worker._prepare_vad_waveform(waveform)
        expected = np.pad(expected, (0, -len(expected) % 512))
        with patch.object(engine.sherpa_onnx, "VoiceActivityDetector") as factory, \
             patch.object(worker, "_prepare_vad_waveform", wraps=worker._prepare_vad_waveform) as prepare:
            detector = factory.return_value
            detector.empty.return_value = True
            frames = []
            detector.accept_waveform.side_effect = frames.append
            self.assertEqual(worker.run_vad(waveform), [])
        factory.assert_called_once()
        detector.flush.assert_called_once()
        self.assertEqual([len(call.args[0]) for call in prepare.call_args_list], [192000, 192000, 107])
        np.testing.assert_array_equal(np.asarray(frames).flatten(), expected)
