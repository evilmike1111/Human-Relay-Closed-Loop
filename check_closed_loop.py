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
- 每次送審前：python check_closed_loop.py --prepare 001
- 執行日常檢查：python check_closed_loop.py
"""

import argparse
import hashlib
import json
import os
import re
import sys
import uuid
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


def package_issues(pkg_id, files):
    issues = []
    if len(files) > MAX_FILES_PER_PACKAGE:
        issues.append(f"超量！共 {len(files)} 檔（上限 {MAX_FILES_PER_PACKAGE} 檔，請拆成 {pkg_id}a / {pkg_id}b）")
    task = next((p for p in files if p.name == f"{pkg_id}_task.md"), None)
    if task is None:
        issues.append(f"缺少主任務檔 {pkg_id}_task.md")
    elif DRIVE_LINK_PATTERN.search(task.read_text(encoding="utf-8", errors="replace")):
        issues.append("偵測到 Google 雲端硬碟連結，請改用本機附件")
    return issues


def package_digest(files):
    """以檔名、內容建立可重算的指紋，不依賴檔案時間或所在目錄。"""
    manifest = []
    for path in sorted(files, key=lambda p: p.name):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        manifest.append([path.name, digest.hexdigest()])
    return hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode()).hexdigest()


def latest_attempt(history, pkg_id):
    """只承認最後一輪。歷史若損毀，不回退到先前的通過紀錄。"""
    if history.is_symlink():
        raise ValueError("送審紀錄不可使用符號連結")
    if not history.exists():
        return None
    current = None
    seen = set()
    with history.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            entry = json.loads(line)
            if (not isinstance(entry, dict) or type(entry.get("round")) is not int
                    or entry["round"] != number or entry.get("id") != pkg_id
                    or not isinstance(entry.get("attempt"), str)
                    or not re.fullmatch("[0-9a-f]{32}", entry["attempt"])
                    or not isinstance(entry.get("sha256"), str)
                    or not re.fullmatch("[0-9a-f]{64}", entry["sha256"])
                    or entry["attempt"] in seen or line != json.dumps(entry) + "\n"):
                raise ValueError("送審歷史欄位或順序有誤")
            seen.add(entry["attempt"])
            current = entry
    if current is None:
        raise ValueError("送審紀錄是空檔")
    return current


def version_line(entry):
    return f"送審版本：{entry['id']}/{entry['attempt']}"


def prepare(base_dir, pkg_id):
    if not re.fullmatch(r"[0-9]+[a-zA-Z]?", pkg_id):
        raise ValueError("請指定任務編號，例如 001 或 001a")
    queue = base_dir / "queue"
    if not queue.is_dir() or not (base_dir / "inbox").is_dir():
        raise ValueError("請先執行 python check_closed_loop.py --init")
    packages, invalid = scan_queue(queue)
    files = packages.get(pkg_id, [])
    issues = package_issues(pkg_id, files)
    if invalid:
        issues.append("queue/ 內有異常項目，請先執行一般檢查")
    if issues:
        raise ValueError("；".join(issues))
    history = queue / f".relay-{pkg_id}.jsonl"
    last = latest_attempt(history, pkg_id)
    entry = dict(id=pkg_id, round=last["round"] + 1 if last else 1,
                 attempt=uuid.uuid4().hex, sha256=package_digest(files))
    with history.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(entry) + "\n")
    print(f"[第 {entry['round']} 輪] 請連同任務與附件送出下一行，要求審核者原樣放在回覆第一行。")
    print(version_line(entry))
    return 0


def check_reply_file(reply_path: Path, attempt):
    """只取結論欄的唯一判定，同時確認三欄各有內容。"""
    text = reply_path.read_text(encoding="utf-8-sig", errors="replace")
    sections = {}
    current = None
    errors = []
    lines = text.splitlines()
    if not lines or not attempt or lines[0].strip() != version_line(attempt):
        errors.append("送審版本缺失或不符，請核對本輪原始回覆，不可沿用舊判")
    if any(re.search(r"送審版本\s*[：:]", line.replace("**", ""))
           for line in lines[1:]):
        errors.append("回覆含重複的送審版本")
    for line in lines:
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
        issues = package_issues(pkg_id, files)
        reply_md = inbox_dir / f"{pkg_id}_reply.md"
        attempt = None
        try:
            attempt = latest_attempt(queue_dir / f".relay-{pkg_id}.jsonl", pkg_id)
            if attempt and attempt["sha256"] != package_digest(files):
                issues.append(f"任務或附件已變更，請重新執行 --prepare {pkg_id} 並重審")
            elif not attempt and reply_md.is_file():
                issues.append(f"缺少送審紀錄，請執行 --prepare {pkg_id} 並重審")
        except (OSError, ValueError):
            issues.append("送審紀錄或原檔無法核實，請保留現況並查驗原件")
        verdict = None
        if reply_md.is_file() and not reply_md.is_symlink():
            errors, verdict = check_reply_file(reply_md, attempt)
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
        stage = f"第 {attempt['round']} 輪" if attempt else "無有效送審紀錄"
        print(f"  [{pkg_id}] {stage} | 檔案數：{file_count:2d}/{MAX_FILES_PER_PACKAGE} | 防呆：{flag} | 狀態：{status}")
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
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--init", action="store_true", help="建立標準資料夾（queue, inbox, done, prompts, rules）")
    actions.add_argument("--prepare", metavar="ID", help="為指定任務建立新一輪送審版本，即使內容相同也換版")
    parser.add_argument("--dir", type=str, default=".", help="指定專案根目錄（預設為目前資料夾）")
    args = parser.parse_args()

    base_dir = Path(args.dir)
    if args.init:
        init_folders(base_dir)
        return

    try:
        sys.exit(prepare(base_dir, args.prepare) if args.prepare is not None else run_check(base_dir))
    except (OSError, ValueError) as exc:
        print(f"[未閉環] {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
