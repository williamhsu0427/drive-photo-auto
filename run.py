"""Google 雲端照片自動整理＋修圖。

流程：主資料夾/上傳區 的照片 →
  依拍攝日期建 主資料夾/2026-12-08/原圖、完成
  原圖搬到「原圖」，修好的 JPG（20261208-01.jpg）放「完成」。

需要的環境變數（存在 GitHub Secrets）：
  GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN, ROOT_FOLDER_ID
"""
import io
import os
import re
import sys
from datetime import datetime, timedelta, timezone

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload

import editor

TW = timezone(timedelta(hours=8))
UPLOAD_NAME = "上傳區"
ORIG_NAME = "原圖"
DONE_NAME = "完成"
LOGO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "watermark.png")
FOLDER_MIME = "application/vnd.google-apps.folder"
DOC_MIME = "application/vnd.google-apps.document"
SETTINGS_NAME = "設定"
IMAGE_EXT = (".jpg", ".jpeg", ".heic", ".heif", ".png")


def folder_id_from(value):
    """接受資料夾 ID 或整段網址。"""
    m = re.search(r"folders/([A-Za-z0-9_-]+)", value)
    return m.group(1) if m else value.strip()


def drive_service():
    creds = Credentials(
        None,
        refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"].strip(),
        client_id=os.environ["GOOGLE_CLIENT_ID"].strip(),
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"].strip(),
        token_uri="https://oauth2.googleapis.com/token",
        scopes=["https://www.googleapis.com/auth/drive"],
    )
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def q_escape(s):
    return s.replace("\\", "\\\\").replace("'", "\\'")


def list_children(svc, parent, extra=""):
    q = f"'{parent}' in parents and trashed = false" + extra
    items, token = [], None
    while True:
        res = svc.files().list(
            q=q, pageSize=1000, pageToken=token,
            fields="nextPageToken, files(id, name, mimeType, createdTime, imageMediaMetadata(time))",
            supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute(num_retries=4)
        items += res.get("files", [])
        token = res.get("nextPageToken")
        if not token:
            return items


def get_or_create_folder(svc, parent, name, cache={}):
    key = (parent, name)
    if key in cache:
        return cache[key]
    found = list_children(
        svc, parent, f" and mimeType = '{FOLDER_MIME}' and name = '{q_escape(name)}'")
    if found:
        fid = found[0]["id"]
    else:
        fid = svc.files().create(
            body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent]},
            fields="id", supportsAllDrives=True,
        ).execute(num_retries=4)["id"]
        print(f"建立資料夾：{name}")
    cache[key] = fid
    return fid


def download(svc, fid):
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, svc.files().get_media(fileId=fid, supportsAllDrives=True))
    done = False
    while not done:
        _, done = dl.next_chunk()
    return buf.getvalue()


def parse_drive_time(s):
    try:
        if re.match(r"\d{4}:\d{2}:\d{2} ", s):
            return datetime.strptime(s[:19], "%Y:%m:%d %H:%M:%S")
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(TW).replace(tzinfo=None)
    except Exception:
        return None


def next_number(svc, done_id, prefix):
    nums = [0]
    for f in list_children(svc, done_id):
        m = re.fullmatch(rf"{prefix}-(\d+)\.jpg", f["name"])
        if m:
            nums.append(int(m.group(1)))
    return max(nums) + 1


def load_settings(svc, root):
    """讀主資料夾的「設定」Google 文件；沒有就用預設值建一份。"""
    found = list_children(svc, root, f" and name = '{SETTINGS_NAME}' and mimeType = '{DOC_MIME}'")
    if not found:
        svc.files().create(
            body={"name": SETTINGS_NAME, "mimeType": DOC_MIME, "parents": [root]},
            media_body=MediaIoBaseUpload(
                io.BytesIO(editor.settings_text().encode("utf-8")), mimetype="text/plain"),
            fields="id", supportsAllDrives=True,
        ).execute(num_retries=4)
        print("建立「設定」文件（預設值）")
        return dict(editor.DEFAULTS)
    text = svc.files().export(fileId=found[0]["id"], mimeType="text/plain").execute(num_retries=4)
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig", "replace")
    values = editor.parse_settings(text)
    print("使用設定：" + "、".join(f"{k}={v:g}" for k, v in values.items()))
    return values


def cleanup(svc, subfolders, touched):
    """照片都搬走後，把這次有處理到照片、且已經空掉的子資料夾丟到垃圾桶（30 天內可還原）。
    還沒放照片的新資料夾不會動，方便先建好資料夾再把照片拖進去。由深到淺處理。"""
    for f in reversed(subfolders):
        if f["id"] in touched and not list_children(svc, f["id"]):
            svc.files().update(fileId=f["id"], body={"trashed": True},
                               supportsAllDrives=True).execute(num_retries=4)
            print(f"清掉空資料夾：{f['name']}")


def main():
    svc = drive_service()
    root = folder_id_from(os.environ["ROOT_FOLDER_ID"])
    upload_id = get_or_create_folder(svc, root, UPLOAD_NAME)
    settings = load_settings(svc, root)

    # 上傳區裡的照片，含子資料夾（可以整個資料夾丟進來）
    # 上傳區第一層子資料夾的名稱 = 成品分類（例：日期/洋派PIAAZ/完成）
    files, subfolders, stack = [], [], [(upload_id, None, [])]
    while stack:
        parent, label, chain = stack.pop()
        for f in list_children(svc, parent):
            if f["mimeType"] == FOLDER_MIME:
                subfolders.append(f)
                stack.append((f["id"], label or f["name"].strip(), chain + [f["id"]]))
            elif f["name"].lower().endswith(IMAGE_EXT):
                f["parent"], f["label"], f["chain"] = parent, label, chain
                files.append(f)
    if not files:
        print("上傳區沒有新照片。")
        return 0
    print(f"找到 {len(files)} 張照片")

    # 下載並判斷拍攝時間（用來排序）
    items = []
    for f in files:
        data = download(svc, f["id"])
        t = (editor.capture_time(data)
             or parse_drive_time((f.get("imageMediaMetadata") or {}).get("time", ""))
             or parse_drive_time(f["createdTime"]))
        up = parse_drive_time(f["createdTime"]) or datetime.now(TW).replace(tzinfo=None)  # 上傳時間（台灣時間）
        items.append((up.date(), t, f, data))
    # 資料夾依「上傳日期」；同一天內依拍攝時間排序編號
    items.sort(key=lambda x: (x[0], x[1], x[2]["name"]))

    counters, failed, touched = {}, 0, set()
    for up_day, t, f, data in items:
        day = up_day.strftime("%Y-%m-%d")
        prefix = up_day.strftime("%Y%m%d")
        day_id = get_or_create_folder(svc, root, day)
        base_id = get_or_create_folder(svc, day_id, f["label"]) if f["label"] else day_id
        where = f"{day}/{f['label']}" if f["label"] else day
        orig_id = get_or_create_folder(svc, base_id, ORIG_NAME)
        done_id = get_or_create_folder(svc, base_id, DONE_NAME)
        try:
            out = editor.process(data, LOGO, settings)
        except Exception as e:
            failed += 1
            print(f"⚠ 無法處理 {f['name']}：{e}（留在上傳區）")
            continue
        if where not in counters:
            counters[where] = next_number(svc, done_id, prefix)
        name = f"{prefix}-{counters[where]:02d}.jpg"
        counters[where] += 1

        svc.files().create(
            body={"name": name, "parents": [done_id]},
            media_body=MediaIoBaseUpload(io.BytesIO(out), mimetype="image/jpeg"),
            fields="id", supportsAllDrives=True,
        ).execute(num_retries=4)
        svc.files().update(
            fileId=f["id"], addParents=orig_id, removeParents=f["parent"],
            fields="id", supportsAllDrives=True,
        ).execute(num_retries=4)
        print(f"✓ {f['name']} → {where}/{DONE_NAME}/{name}")
        touched.update(f["chain"])

    cleanup(svc, subfolders, touched)
    print(f"完成 {len(items) - failed} 張，失敗 {failed} 張")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
