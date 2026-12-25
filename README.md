# WooW Odoo Mail Workspace

Odoo 18 原生後台郵件工作區。將已存在 Odoo 中的業務郵件集中呈現，沿用原生寄件、附件與文件權限。

- Odoo 紫色主題、表格清單、右側閱讀區，支援手機單欄。
- 我的郵件／可存取郵件／管理員資料庫郵件三個獨立入口。
- 搜尋、星號、已讀、個人資料夾、封存、垃圾桶。
- 原生表單撰寫、儲存草稿、回覆、轉寄及附件。
- 信件 HTML 使用隔離 iframe 與 CSP；附件下載驗證郵件與附件權限。

**核心工作區呈現 Odoo 業務郵件；獨立 IMAP/SMTP 信箱由下方選用的 `woow_mail_personal` 延伸套件提供。**
寄件紀錄不等於收件者已收到；實際寄送時間取決於 Odoo 的郵件排程。

## 郵件管理與連線設定

同一郵件頁新增管理員「收信異常」，原 Incoming Mail Failures 獨立入口隱藏，歷史帳本與原始附件保留。
「設定 → 郵件」提供原生 SMTP／IMAP 表單入口、連線測試與跨部署 TLS 指引。
底層收信引擎仍為相依模組，使用者只看到一個應用。

詳見 [連線架構與 GUI 設定步驟](woow_mail_workspace/CONNECTIONS.md)。
此依賴為 IMAP 收信引擎，拒絕 POP3；既有 POP3 部署需先規劃改用 IMAP。

## 安裝

適用 Odoo **18**，模組版本 **18.0.1.2.1**，依賴 `mail`、`web`、`mail_fetchmail_durable`（本 repo 已包含）。

1. 將本 repo 放到主機，將 repo 根目錄加入 Odoo `addons_path`；或將 `woow_mail_workspace/` 與 `mail_fetchmail_durable/` 一起複製到既有 addons 目錄。
2. 更新應用程式清單，安裝 **WooW Mail Workspace**。
3. 從 Odoo 應用程式選單開啟「郵件」。

收信與寄信伺服器需由既有環境配置；本模組不代建 SMTP/IMAP 帳號或修改寄送排程。
正式環境請先備份並驗證於隔離資料庫。卸載會刪除模組的個人狀態、草稿、資料夾與對話，不能當作無損回滾。

## 介面語言

原始碼為英文，繁體中文由各模組 `i18n/zh_TW.po` 提供，依使用者的 Odoo 語言顯示。
個人信箱由排程寫入的同步／寄件狀態使用信箱本人的語言（見 `woow_mail_personal` 的 `_owner_env`）。

## 文件與測試

- [功能、權限與已知限制](woow_mail_workspace/README.md)
- [套件內 Odoo 測試](woow_mail_workspace/tests/test_workspace.py)
- [目前驗證紀錄摘要](VALIDATION.md)

套件 README 中的 `acceptance/` 路徑屬於原部署工作區，不隨 repo 發布；部署腳本、實際環境憑證、資料庫與原始測試紀錄均不收錄。

## 授權

LGPL-3.0。詳見 [COPYING.LESSER](COPYING.LESSER) 與其引用的 [COPYING](COPYING)。


## 開發版：寄件狀態與個人信箱

`woow_mail_workspace` 18.0.1.2.0 新增依原生通知與佇列證據呈現的寄件狀態。
選用延伸 [`woow_mail_personal`](woow_mail_personal/README.md) 18.0.1.0.0 提供標準 IMAP/SMTP 個人信箱、附件、搜尋、資料夾與已讀同步，整合於同一個郵件應用。

兩個郵件範圍分開授權；個人信箱不會接管業務 ingest。使用前需部署加密金鑰、管理員核准端點與本人設定獨立信箱。
此開發版已在專用 QA 連接真實 mailcow 與 Google Workspace 驗證原生設定、寄件、同步、附件、已讀與移動及本人權限。Google 驗收使用使用者授權的應用程式密碼，完成同帳號自寄與原生回覆，無須修改 Cloudflare。尚未部署客戶正式站；不包含 OAuth、完整 Gmail 標籤語意或長期容量驗收。
