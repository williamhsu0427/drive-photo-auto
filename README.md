# 雲端照片自動修圖

把照片（或整個資料夾）傳到 Google 雲端「照片自動修圖／上傳區」，每週一早上 8 點（台灣時間）自動：

1. 依拍攝日期建資料夾（例：2026-12-08），原圖移到「原圖」
2. 自動調色（白平衡、亮度、對比、銳利）
3. 縮成寬 1200（高照比例）
4. 左下角壓 Logo（watermark.png）
5. 存 JPG 到「完成」，檔名 20261208-01.jpg

急用：Actions →「照片自動修圖」→ Run workflow。

調整：Logo 大小／邊距在 `editor.py` 的 `LOGO_WIDTH`、`LOGO_MARGIN`；排程在 `.github/workflows/photos.yml`。
