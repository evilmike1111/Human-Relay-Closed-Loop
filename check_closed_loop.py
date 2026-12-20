#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Human-Relay Closed-Loop 本地檢查與雙邊對帳腳本
免安裝任何外部套件（純 Python 標準函式庫），適用 Windows / macOS / Linux。

功能：
1. 檢查 queue/（待發區）每個任務包是否超過 10 個檔案（本工作流的單包上限）。
2. 檢查任務 .md 是否誤貼 Google 雲端硬碟連結（本工作流要求附上本機檔案）。
3. 雙邊對帳：比對 queue/ 與 inbox/（回收區）編號是否成對，並檢查回覆必填欄位是否齊全。
4. 辨識審核結論（通過／修改後通過／不通過），列出待補跑與未閉環清單。

使用方式：
- 初始化資料夾：python check_closed_loop.py --init
- 執行日常檢查：python check_closed_loop.py
"""

import argparse
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

# 規則常數
MAX_FILES_PER_PACKAGE = 10
REQUIRED_REPLY_SECTIONS = ["結論", "逐項判定", "瑕疵清單"]
PREFIX_PATTERN = re.compile(r"^([0-9]+[a-zA-Z]?)_(.+)$")
DRIVE_LINK_PATTERN = re.compile(r"https?://(drive|docs)\.google\.com/\S+", re.IGNORECASE)


def init_folders(base_dir: Path) -> None:
    """建立標準閉環資料夾結構。"""
    for folder in ["queue", "inbox", "done", "prompts", "rules"]:
        target = base_dir / folder
        target.mkdir(parents=True, exist_ok=True)
    print("[初始化完成] 已確認 queue、inbox、done、prompts、rules 資料夾存在。")


def scan_queue(queue_dir: Path):
    """掃描待發區，依前綴編號分組並檢查防呆規則。"""
    packages = defaultdict(list)
    unmatched_files = []

    if not queue_dir.exists():
        return packages, unmatched_files

    for item in sorted(queue_dir.iterdir()):
        if not item.is_file() or item.is_symlink():
            unmatched_files.append(f"{item.name}/（請在 queue/ 同一層放一般檔案）")
            continue
        if item.name.startswith("."):
            continue
        match = PREFIX_PATTERN.match(item.name)
        if not match:
            unmatched_files.append(f"{item.name}（命名不符：請改為 編號_名稱，如 001_task.md）")
            continue
        pkg_id = match.group(1)
        packages[pkg_id].append(item)

    return packages, unmatched_files


SECTION_HEADER = re.compile(
    r"^\s*(?:#{1,6}\s*|[-+]\s+|\d+[.)、]\s*)?"
    r"(結論|逐項判定|瑕疵清單)(?:[：:]\s*|\s+|$)(.*)$"
)


def check_reply_file(reply_path: Path):
    """只取結論欄的唯一判定，同時確認三欄各有內容。"""
    text = reply_path.read_text(encoding="utf-8-sig", errors="replace")
    sections = {}
    current = None
    errors = []
    for line in text.splitlines():
        line = line.replace("**", "").strip()
        header = SECTION_HEADER.match(line)
        if header:
            current, value = header.groups()
            if current in sections:
                errors.append(f"重複欄位 {current}")
            sections[current] = [value]
        elif current and line:
            sections[current].append(line)

    for key in REQUIRED_REPLY_SECTIONS:
        if not any(sections.get(key, [])):
            errors.append(f"缺少欄位或內容 {key}")
    verdict = " ".join(sections.get("結論", [])).strip().strip("*").rstrip("。")
    if verdict not in {"通過", "修改後通過", "不通過"}:
        errors.append("結論須單選通過、修改後通過或不通過")
    checks = " ".join(sections.get("逐項判定", []))
    if verdict == "通過" and re.search(r"(?<![a-z])FAIL(?![a-z])|不通過|未通過|修改後通過", checks, re.I):
        errors.append("結論與逐項判定矛盾")
    return errors, verdict


def unmatched_replies(inbox_dir: Path, packages):
    """回覆也要能反查到待發區的同編號任務。"""
    for path in sorted(inbox_dir.iterdir()):
        if path.name.startswith("."):
            continue
        match = re.fullmatch(r"([0-9]+[a-zA-Z]?)_reply\.md", path.name)
        if not match or not path.is_file() or path.is_symlink():
            yield f"{path.name}（預期為 編號_reply.md 一般檔案）"
        elif match.group(1) not in packages:
            yield f"{path.name}（缺少對應任務）"


def run_check(base_dir: Path) -> int:
    queue_dir = base_dir / "queue"
    inbox_dir = base_dir / "inbox"

    if not queue_dir.is_dir() or not inbox_dir.is_dir():
        print("[提示] 找不到 queue/ 或 inbox/ 資料夾。請先執行：python check_closed_loop.py --init")
        return 1

    packages, unmatched_files = scan_queue(queue_dir)

    print("=" * 60)
    print("  Human-Relay 閉環檢查與雙邊對帳報告")
    print("=" * 60)

    has_error = False

    # 1. 檢查待發區異常檔案
    if unmatched_files:
        has_error = True
        print("\n[警告] queue/ 內有不符合平鋪或命名規則的項目：")
        for u in unmatched_files:
            print(f"  - {u}")

    for message in unmatched_replies(inbox_dir, packages):
        has_error = True
        print(f"[未閉環] inbox/{message}")

    if not packages:
        print("\n[待發區] queue/ 目前沒有任何任務包。")
        return 1 if has_error else 0

    # 2. 逐包檢查 10 檔上限、雲端連結與雙邊對帳
    print(f"\n[檢查總數] 共掃描到 {len(packages)} 個任務包：\n")

    closed_pass = []
    closed_need_fix = []
    open_unclosed = []

    for pkg_id, files in sorted(packages.items()):
        file_count = len(files)
        issues = []

        # 檢查 A：單包檔案數量 <= 10
        if file_count > MAX_FILES_PER_PACKAGE:
            issues.append(f"超量！共 {file_count} 檔（上限 {MAX_FILES_PER_PACKAGE} 檔，請拆成 {pkg_id}a / {pkg_id}b）")

        # 檢查 B：是否有對應 task.md 與是否誤含雲端硬碟連結
        task_md = queue_dir / f"{pkg_id}_task.md"
        if not task_md.is_file() or task_md.is_symlink() or task_md not in files:
            issues.append(f"缺少主任務檔 {pkg_id}_task.md")
        else:
            content = task_md.read_text(encoding="utf-8", errors="replace")
            if DRIVE_LINK_PATTERN.search(content):
                issues.append("偵測到 Google 雲端硬碟連結，請改用本機附件")

        # 檢查 C：雙邊對帳（inbox/ 是否有對應 reply.md 且欄位齊全）
        reply_md = inbox_dir / f"{pkg_id}_reply.md"
        verdict = None
        if reply_md.is_file() and not reply_md.is_symlink():
            errors, verdict = check_reply_file(reply_md)
            issues.extend(errors)
        if issues or verdict is None:
            reason = "請修正下列問題" if issues else "待人工投遞或尚未存回 inbox/"
            status = f"未閉環（{reason}）"
            open_unclosed.append(pkg_id)
        else:
            status = f"已閉環｜結論：{verdict}"
            if verdict == "通過":
                closed_pass.append(pkg_id)
            else:
                closed_need_fix.append((pkg_id, verdict))

        # 印出單包結果
        flag = "FAIL" if issues else "OK"
        if issues:
            has_error = True
        print(f"  [{pkg_id}] 檔案數：{file_count:2d}/{MAX_FILES_PER_PACKAGE} | 防呆：{flag} | 狀態：{status}")
        for iss in issues:
            print(f"       - {iss}")

    # 3. 總結摘要
    print("\n" + "-" * 60)
    print(f"  可歸檔（通過）　　：{len(closed_pass)} 包 -> {closed_pass if closed_pass else '無'}")
    print(f"  需修訂（退回重跑）：{len(closed_need_fix)} 包 -> {closed_need_fix if closed_need_fix else '無'}")
    print(f"  未閉環（待處理）　：{len(open_unclosed)} 包 -> {open_unclosed if open_unclosed else '無'}")
    print("-" * 60)

    return 1 if has_error else 0


def main():
    if hasattr(sys.stdout, "reconfigure"):
        # Windows 下，管線與日誌預設採 UTF-8，保留呼叫端明確指定的編碼。
        if not sys.stdout.isatty() and not os.environ.get("PYTHONIOENCODING"):
            sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
        else:
            sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Human-Relay 閉環檢查與雙邊對帳腳本")
    parser.add_argument("--init", action="store_true", help="建立標準資料夾（queue, inbox, done, prompts, rules）")
    parser.add_argument("--dir", type=str, default=".", help="指定專案根目錄（預設為目前資料夾）")
    args = parser.parse_args()

    base_dir = Path(args.dir)
    if args.init:
        init_folders(base_dir)
        return

    exit_code = run_check(base_dir)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
