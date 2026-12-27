"""Run the local models on synthetic Mandarin speech without reading personal recordings."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[1]
SCRIPT = BASE / "scripts"
TEXT = ("我在散步的时候想到了一个问题。为什么每次我一看到雨伞，就会想起昨天下午那场大雨？"
        "我想可能是因为雨停的时候，天边刚好出现了一道彩虹。明天早晨我要早点出门，再去河边看一看。")


def demo(directory: Path):
    root = directory / "project"
    root.mkdir()
    memos = directory / "memos"
    vault = directory / "vault"
    for folder in (memos, vault, root / "config"):
        folder.mkdir()
    (root / "models").symlink_to(BASE / "models", target_is_directory=True)
    settings = json.loads((BASE / "config/settings.example.json").read_text())
    inbox = vault / "voice-inbox"
    settings["obsidian_sync"].update(enabled=True, voice_inbox_dir=str(inbox))
    settings["openpin"]["enabled"] = False
    settings["notepin_driver"]["enabled"] = False
    settings["apple_voice_memos"]["recordings_dir"] = str(memos)
    (root / "config/settings.json").write_text(json.dumps(settings))
    (root / "config/pending_speakers.json").write_text(json.dumps({"pending": []}))
    for name in ("hotwords", "voiceprints"):
        shutil.copyfile(BASE / f"config/{name}.example.json", root / f"config/{name}.json")
    env = dict(os.environ, VOICE_MEMORY_HOME=str(root), VOICE_MEMOS_DIR=str(memos),
               OPENPIN_DATA_DIR=str(root / "disabled"), CALENDAR_PROVIDER_CMD="",
               EXTERNAL_AUDIO_SYNC_DIR="")
    def run(script, *args):
        return subprocess.check_output([sys.executable, str(SCRIPT / script), *args],
                                       env=env, text=True, cwd=root)

    print("1  在临时目录生成一段普通话测试录音")
    started = dt.datetime.now(ZoneInfo("Asia/Shanghai")) - dt.timedelta(minutes=1)
    memo = memos / (started.strftime("%Y%m%d %H%M%S") + "-demo.m4a")
    subprocess.run(["say", "-v", "Tingting", "-r", "192", "-o", str(root / "test.aiff"), TEXT], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(root / "test.aiff"),
                    "-c:a", "aac", "-b:a", "96k", str(memo)], check=True)
    os.utime(memo, (time.time() - 15,) * 2)
    enrolled = json.loads(run("speaker_cli.py", "enroll", "我", str(memo)))
    print(f"   时长 {enrolled['duration_sec']} 秒，已登记测试声纹。")
    print("\n2  在 Mac 上转写并写入临时 Obsidian 目录")
    run("run_batch.py")
    if not (inbox / "ramblings").is_dir():
        raise RuntimeError("没有生成每日笔记")
    note = next((inbox / "ramblings").glob("*.md"))
    content = note.read_text()
    print("   " + note.name)
    for line in content.splitlines():
        if line.startswith("- **["):
            print("   " + line.replace("**", "")[2:])
    if "雨伞" not in content or "明天" not in content:
        raise RuntimeError("转写未包含预期文字，请检查测试语音和模型。")

    print("\n3  按时间截取一段原音")
    point = (started + dt.timedelta(seconds=10)).strftime("%H:%M:%S")
    episode = next((root / "episodes").glob("*.md"))
    clip = json.loads(run("clip_audio.py", str(episode), point, "--duration", "6"))
    duration = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                        "format=duration", "-of", "csv=p=0", clip["clip_path"]], text=True)
    print(f"   定位到 {point}，音频片段长 {float(duration):.1f} 秒。")
    print("\n4  添加个人批注，再次同步")
    edited = content + "\n我的批注：明早带伞。\n"
    note.write_text(edited)
    run("run_batch.py")
    if abs(float(duration) - 6) > 0.2:
        raise RuntimeError("截取时长不符合预期。")
    if note.read_text() != edited:
        raise RuntimeError("批注发生变化。")
    print("   已保留批注「明早带伞」。")
    print("\n测试结束。个人录音和笔记未参与本次测试。")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="voice-memory-") as directory:
        demo(Path(directory))
