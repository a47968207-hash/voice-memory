"""安装可选的 macOS 控制台。常规更新沿用当前应用及其权限身份。"""
from __future__ import annotations

import argparse
import ctypes
import fcntl
import hashlib
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
APP = Path("/Applications/Voice Memory.app")
BUNDLE_ID = "com.antigravity.voice-memory"
ASSETS = ("index.html", "styles.css", "app.js")
CODESIGN = "/usr/bin/codesign"


def inputs(root, project_ui, identity):
    """兼容原有安装记录。仅当界面打包进应用时才把界面文件计入签名输入。"""
    src = root / "macos/VoiceMemory"
    files = ["main.swift", "Info.plist", "Entitlements.plist"]
    if not project_ui:
        files.extend("web/" + name for name in ASSETS)
    rows = [hashlib.sha256((src / name).read_bytes()).hexdigest() + "  " + name for name in files]
    rows.extend([str(root), identity, str(int(project_ui))])
    return hashlib.sha256(("\n".join(rows) + "\n").encode()).hexdigest()


def inspect(app, root):
    if app.is_symlink() or not app.is_dir():
        raise ValueError("应用路径无效，已停止安装。")
    subprocess.run([CODESIGN, "--verify", "--deep", "--strict", app], check=True)
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    resources = app / "Contents/Resources"
    if (info.get("CFBundleIdentifier") != BUNDLE_ID or info.get("CFBundleExecutable") != "VoiceMemory"
            or (resources / "vault_root.txt").read_text().strip() != str(root)):
        raise ValueError("应用标识或项目位置不匹配，已保留现有应用。")
    output = subprocess.check_output([CODESIGN, "-d", "-r-", "--verbose=4", app],
                                     stderr=subprocess.STDOUT, text=True)
    digest = re.search(r"^CDHash=([0-9a-f]+)$", output, re.M)
    requirement = re.search(r"^(?:# )?designated => (.+)$", output, re.M)
    if not digest or not requirement or f"Identifier={BUNDLE_ID}" not in output.splitlines():
        raise ValueError("无法确认应用的签名身份。")
    return digest[1], requirement[1], not (resources / "web/index.html").exists()


def compatible(app, requirement):
    return subprocess.run([CODESIGN, "--verify", "--deep", "--strict", "-R=" + requirement, app],
                          capture_output=True).returncode == 0


def atomic_move(src, dst, replace):
    # 同一卷内交换两个目录，首次安装时禁止覆盖并发出现的应用。
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    swap, exclusive = 0x02, 0x04  # macOS sys/stdio.h: RENAME_SWAP, RENAME_EXCL
    if rename(os.fsencode(src), os.fsencode(dst), swap if replace else exclusive):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(dst))


def save_receipt(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write((value + "\n").encode())
            stream.flush()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def write_archive(app, build):
    # 归档期间即使中断，也保留上一次完成的 ZIP。
    with tempfile.TemporaryDirectory(dir=build) as folder:
        dest = build / "Voice Memory.zip"
        tmp = Path(folder) / dest.name
        subprocess.run(["/usr/bin/ditto", "-c", "-k", "--keepParent", app, tmp], check=True)
        os.replace(tmp, dest)
    print(f"已生成 {dest}，未改动已安装的应用。")


def signing_identity(root, *, build_only=False):
    """安装时优先使用明确指定的签名，其次使用本机保存的证书指纹。"""
    override = os.getenv("VOICE_MEMORY_SIGN_IDENTITY")
    if override:
        return override
    path = root / "config/macos-signing-identity.txt"
    if build_only or not os.path.lexists(path):
        return "-"
    if path.is_symlink() or not path.is_file():
        raise ValueError("签名配置必须是本机普通文件，已停止更新。")
    fingerprint = path.read_text().strip()
    if not re.fullmatch(r"[A-Fa-f0-9]{40}", fingerprint):
        raise ValueError("签名证书指纹格式无效，已保留现有应用。")
    return fingerprint.upper()


def install(root, target, *, build_only=False, replace_native=False, allow_change=False,
            before_replace=None):
    build = root / "macos/build"
    build.mkdir(parents=True, exist_ok=True)
    project_ui = os.getenv("VOICE_MEMORY_PROJECT_UI", "0" if build_only else "1")
    if project_ui not in {"0", "1"}:
        raise ValueError("VOICE_MEMORY_PROJECT_UI 仅支持 0 或 1。")
    project_ui = project_ui == "1"
    identity = signing_identity(root, build_only=build_only)
    for name in ASSETS:
        path = root / "macos/VoiceMemory/web" / name
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"界面文件缺失或为空，请检查 {path}。")
    token = inputs(root, project_ui, identity)
    receipt = root / "config/installed-native.txt"
    old = None
    same_identity = True
    if not build_only and os.path.lexists(target):
        old = inspect(target, root)
        record = receipt if receipt.exists() else build / receipt.name
        if (not replace_native and old[2] == project_ui and record.is_file()
                and record.read_text().strip() == f"{token} {old[0]}"):
            if record != receipt:
                save_receipt(receipt, f"{token} {old[0]}")
            print("已沿用现有应用和签名。重新打开 Voice Memory 后载入更新。")
            return

    # 仅在编译期间创建临时应用。和正式版放在同一卷，便于原子替换。
    folder = Path(tempfile.mkdtemp(prefix=".VoiceMemory-", suffix=".noindex",
                                   dir=None if build_only else target.parent))
    stage = folder / target.name
    preserve = False
    try:
        subprocess.run(["/bin/bash", root / "macos/compile_app.sh", folder,
                        str(int(project_ui)), identity], check=True)
        new = inspect(stage, root)
        if new[2] != project_ui or inputs(root, project_ui, identity) != token:
            raise ValueError("编译期间源文件或界面配置发生变化，请重新运行更新。")
        if build_only:
            write_archive(stage, build)
            return
        if old:
            if inspect(target, root) != old:
                raise ValueError("安装期间应用已更新，请重新检查。")
            if old[0] == new[0]:
                save_receipt(receipt, f"{token} {old[0]}")
                print("原生程序未变，已保留原应用和签名。")
                return
            same_identity = compatible(stage, old[1]) and compatible(target, new[1])
            if not same_identity and not (allow_change and replace_native):
                raise ValueError("新版本签名身份不同，替换后 macOS 可能重新询问权限。"
                                 "已保留原应用，请查看 README 中的原生更新说明。")
            if not replace_native and project_ui != old[2]:
                raise ValueError("切换界面加载方式需要显式使用 --replace-native。")
            # 先完成签名与校验，调用方可在替换前最后确认任务空闲并正常退出应用。
            if before_replace is not None:
                before_replace(stage)
                if inspect(target, root) != old or inspect(stage, root) != new:
                    raise ValueError("准备更新时应用发生变化，已停止替换。")
                if inputs(root, project_ui, signing_identity(root)) != token:
                    raise ValueError("准备更新时源码或签名配置发生变化，已停止替换。")
            if subprocess.run(["/usr/bin/pgrep", "-x", "VoiceMemory"], capture_output=True).returncode != 1:
                raise ValueError("请在录音和处理结束后退出 Voice Memory，再更新原生组件。")
        atomic_move(stage, target, bool(old))
        try:
            if inspect(target, root) != new:
                raise ValueError("安装后签名不匹配。")
            save_receipt(receipt, f"{token} {new[0]}")
        except BaseException:
            try:
                if old:
                    atomic_move(stage, target, True)
                else:
                    atomic_move(target, stage, False)
            except BaseException:
                preserve = True
                print(f"自动恢复失败，原文件保存在 {folder}。", file=sys.stderr)
                raise
            raise
        if not same_identity:
            # macOS 可能继续显示旧签名的授权。由新应用自己验证读取能力。
            print("签名身份已更换。若 Apple 录音仍被拒绝，请在完全磁盘访问列表中移除旧条目，"
                  "重新添加当前应用并重开。")
            try:
                receipt.with_name("apple_verify.request").touch(exist_ok=False)
            except FileExistsError:
                pass
            except OSError:
                print("未能安排自动复查。请在更多中检查 Apple 本地录音读取权限。", file=sys.stderr)
        print(f"已安装到 {target}。")
    finally:
        if not preserve:
            shutil.rmtree(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--build-only", action="store_true", help="只生成 ZIP 文件")
    mode.add_argument("--replace-native", action="store_true", help="重新编译并检查原生组件")
    parser.add_argument("--allow-identity-change", action="store_true", help="允许改变签名身份，可能需要重新授权")
    args = parser.parse_args()
    if args.allow_identity_change and not args.replace_native:
        parser.error("--allow-identity-change 需与 --replace-native 一起使用")
    if sys.platform != "darwin":
        parser.error("可选控制台需要 macOS。")
    build = ROOT / "macos/build"
    build.mkdir(parents=True, exist_ok=True)
    with (build / ".install.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("另一个安装任务正在运行。")
        install(ROOT, APP, build_only=args.build_only, replace_native=args.replace_native,
                allow_change=args.allow_identity_change)


if __name__ == "__main__":
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupt)
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError, plistlib.InvalidFileException) as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        sys.exit("已中止安装。")
